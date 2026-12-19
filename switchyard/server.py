"""Local web interface server (standard library only).

Security: it listens on 127.0.0.1 only, rejects requests whose Host header is not localhost (DNS-rebinding defence),
and requires a random per-run token on every API call (cross-site request defence). Uploaded files live in a private
staging folder and are never executed.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import shutil
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__
from .model import UCError
from .security import sanitize_filename
from .service import Service
from .settings import app_home

log = logging.getLogger("switchyard.server")
WEB = Path(__file__).resolve().parent / "web"


class UCServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, addr, svc: Service):
        super().__init__(addr, Handler)
        self.svc = svc
        self.token = secrets.token_urlsafe(18)
        self.port = addr[1]
        self.uploads = app_home() / "uploads"
        self.uploads.mkdir(exist_ok=True)
        self._cleanup_uploads()

    def _cleanup_uploads(self, max_age=24 * 3600):
        now = time.time()
        for d in self.uploads.iterdir():
            try:
                if now - d.stat().st_mtime > max_age or not d.is_dir():
                    shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink()
            except OSError:
                pass

    def upload_path(self, file_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", file_id or ""):
            raise UCError("Invalid file reference.")
        d = self.uploads / file_id
        files = [p for p in d.iterdir() if p.is_file()] if d.is_dir() else []
        if not files:
            raise UCError("The uploaded file is no longer available; please add it again.")
        return files[0]


class Handler(BaseHTTPRequestHandler):
    server: UCServer
    server_version = "Switchyard/" + __version__
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.debug("%s - %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------ helpers
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.server.port}", f"localhost:{self.server.port}")

    def _send(self, status: int, body: bytes, ctype: str = "application/json", extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status: int = 200):
        self._send(status, json.dumps(obj).encode("utf-8"))

    def _error(self, status: int, msg: str):
        self._json({"error": msg}, status)

    def _body_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 2_000_000:
            raise UCError("Request too large.")
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            raise UCError("Invalid JSON.")

    def _authorized(self, qs: dict) -> bool:
        tok = self.headers.get("X-Switchyard-Token") or (qs.get("t") or [""])[0]
        return secrets.compare_digest(tok, self.server.token)

    def _file_ref(self, body: dict) -> Path:
        if body.get("file_id"):
            return self.server.upload_path(body["file_id"])
        if body.get("path"):
            return Path(str(body["path"]))
        raise UCError("No file given.")

    def _dispatch(self, method: str):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if not self._host_ok():
            return self._error(403, "Forbidden host.")
        path = unquote(u.path)
        try:
            if method == "GET" and path == "/":
                if not self._authorized(qs):
                    return self._send(403, b"Open the address printed by 'switchyard serve' (it contains a private token).", "text/plain")
                html = (WEB / "index.html").read_text(encoding="utf-8").replace("__SY_TOKEN__", self.server.token).replace("__SY_VERSION__", __version__)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8",
                                  {"Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:"})
            if not path.startswith("/api/"):
                return self._error(404, "Not found.")
            if not self._authorized(qs):
                return self._error(401, "Missing or wrong token.")
            return self._api(method, path[5:], qs)
        except UCError as e:
            return self._error(400, str(e))
        except BrokenPipeError:
            return
        except Exception as e:
            log.exception("unhandled error in %s %s", method, path)
            return self._error(500, f"Internal error: {e}")

    do_GET = lambda self: self._dispatch("GET")
    do_POST = lambda self: self._dispatch("POST")
    do_PUT = lambda self: self._dispatch("PUT")
    do_DELETE = lambda self: self._dispatch("DELETE")

    # ---------------------------------------------------------------- API
    def _api(self, method: str, route: str, qs: dict):
        svc = self.server.svc
        if method == "GET" and route == "status":
            return self._json({
                "version": __version__, "engines": svc.doctor(), "routes": len(svc.caps),
                "verified_routes": sum(1 for c in svc.caps if svc.verified.status(c.key) is True),
                "failed_routes": sum(1 for c in svc.caps if svc.verified.status(c.key) is False),
                "selftest": svc.selftest_state, "output_dir": svc.settings.output_dir, "settings": self._settings_dict()})
        if method == "GET" and route == "formats":
            support = svc.format_support()
            cats = [{"id": c["id"], "name": c["name"]} for c in svc.registry.categories]
            fmts = [{**f.to_dict(), "support": support[f.id]} for f in svc.registry.all()]
            return self._json({"categories": cats, "formats": fmts, "shared_extensions": svc.registry.shared_extensions})
        m = re.fullmatch(r"formats/([a-z0-9]+)", route)
        if method == "GET" and m:
            fid = m.group(1)
            if fid not in svc.registry:
                return self._error(404, "Unknown format.")
            f = svc.registry.get(fid).to_dict()
            outs = svc.router.routes_from(fid)
            ins = [d for d, r in ((s, svc.router.best(s, fid)) for s in svc.router.sources()) if r is not None and d != fid]
            return self._json({**f, "support": svc.format_support()[fid],
                               "convert_to": sorted(outs), "convert_from": sorted(ins)})
        if method == "POST" and route == "upload":
            name = sanitize_filename((qs.get("name") or ["upload"])[0], "upload")
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                raise UCError("Empty upload.")
            if n > svc.settings.max_upload_bytes:
                raise UCError("The file is larger than the upload limit.")
            fid = secrets.token_hex(16)
            d = self.server.uploads / fid
            d.mkdir()
            dest = d / name
            left = n
            with open(dest, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            if left:
                shutil.rmtree(d, ignore_errors=True)
                raise UCError("Upload was interrupted.")
            info = svc.inspect(dest)
            info.pop("path", None)
            return self._json({"file_id": fid, **info})
        if method == "POST" and route == "inspect":
            b = self._body_json()
            info = svc.inspect(self._file_ref(b), b.get("format"))
            if b.get("file_id"):
                info.pop("path", None)
            return self._json({k: v for k, v in info.items()})
        if method == "POST" and route == "targets":
            b = self._body_json()
            return self._json(svc.targets(self._file_ref(b), b["format"]))
        if method == "POST" and route == "preflight":
            b = self._body_json()
            return self._json(svc.preflight(self._file_ref(b), b["format"], b["target"], b.get("options")))
        if method == "POST" and route == "convert":
            b = self._body_json()
            job = svc.submit(self._file_ref(b), b["format"], b["target"], b.get("options"), b.get("output_dir") or None, b.get("name") or None)
            return self._json(job.to_dict(), 202)
        m = re.fullmatch(r"jobs/([0-9a-f]{12})(?:/(cancel|download))?", route)
        if m:
            job = svc.job(m.group(1))
            if job is None:
                return self._error(404, "Unknown job.")
            if m.group(2) == "cancel" and method == "POST":
                job.cancel()
                return self._json(job.to_dict())
            if m.group(2) == "download" and method == "GET":
                if job.status != "done" or not job.result:
                    return self._error(409, "The job has no output.")
                out = Path(job.result["output_path"])
                if not out.is_file():
                    return self._error(404, "The output file no longer exists.")
                size = out.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + __import__("urllib.parse").parse.quote(out.name))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                with open(out, "rb") as f:
                    shutil.copyfileobj(f, self.wfile, 1 << 20)
                return
            if method == "GET" and not m.group(2):
                return self._json(job.to_dict())
        if method == "GET" and route == "history":
            return self._json({"items": svc.history.list(200)})
        if method == "DELETE" and route == "history":
            svc.history.clear()
            return self._json({"ok": True})
        if route == "settings":
            if method == "PUT":
                svc.settings.update(self._body_json())
            return self._json(self._settings_dict())
        if method == "POST" and route == "selftest":
            return self._json(svc.start_selftest(), 202)
        return self._error(404, "Unknown API route.")

    def _settings_dict(self) -> dict:
        s = self.server.svc.settings
        return {"output_dir": s.output_dir, "max_parallel_jobs": s.max_parallel_jobs, "auto_selftest": s.auto_selftest,
                "show_unverified_routes": s.show_unverified_routes}


def serve(svc: Service, port: int = 8765, open_browser: bool = True) -> int:
    server = None
    for p in range(port, port + 30):
        try:
            server = UCServer(("127.0.0.1", p), svc)
            break
        except OSError:
            continue
    if server is None:
        print("Could not find a free port.")
        return 1
    url = f"http://127.0.0.1:{server.port}/?t={server.token}"
    print(f"Switchyard {__version__} is running at:\n  {url}\nPress Ctrl+C to stop.")
    if svc.settings.auto_selftest and not svc.verified.current:
        print("Verifying conversion routes in the background (first run on this machine)...")
        svc.start_selftest()
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        server.server_close()
        svc.shutdown()
    return 0
