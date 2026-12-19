"""The application core. UIs (CLI, web) talk only to this class.

  inspect()   detect the real format of a file
  targets()   which output formats are valid for it, with predicted loss and warnings
  preflight() the same for one chosen target and set of options
  convert()   run the route, verify every step, move the result into place without overwriting anything
  submit()    the same, in a background thread with progress and cancellation
"""
from __future__ import annotations

import itertools
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .detector import Detector
from .engines import EngineManager
from .engines.base import JobContext
from .engines.ffmpeg_engine import AUDIO, VIDEO, FFmpegEngine
from .history import History, VerifiedStore, fingerprint
from .model import (Cancelled, Capability, Detection, LOSS_ORDER, LOSSLESS, ConversionError, Route, UCError, worst_loss)
from .registry import load_registry
from .router import Router
from .security import job_tempdir, move_into_place, reserve_unique_path, sanitize_filename
from .settings import Settings, setup_logging

log = logging.getLogger("switchyard.service")
TEXT_AMBIGUOUS = {"csv", "tsv", "txt", "markdown"}
MEDIA_IDS = set(AUDIO) | set(VIDEO) | {"wmv", "flv", "ts", "3gp", "mpeg", "ogv", "wma"}


def _dedupe(items):
    seen, out = set(), []
    for i in items:
        if i and i not in seen:
            seen.add(i)
            out.append(i)
    return out


class Job:
    def __init__(self, src_name: str, dst: str):
        self.id = uuid.uuid4().hex[:12]
        self.src_name, self.dst = src_name, dst
        self.status = "queued"          # queued | running | done | failed | cancelled
        self.progress = 0.0
        self.message = "Waiting"
        self.result: dict | None = None
        self.error: str | None = None
        self.cancel_event = threading.Event()
        self.created = time.time()

    def cancel(self):
        self.cancel_event.set()

    def to_dict(self) -> dict:
        return {"id": self.id, "src_name": self.src_name, "dst": self.dst, "status": self.status,
                "progress": round(self.progress, 3), "message": self.message, "result": self.result, "error": self.error}


class Service:
    def __init__(self, settings: Settings | None = None, verbose: bool = False):
        setup_logging(verbose)
        self.settings = settings or Settings.load()
        self.registry = load_registry()
        self.detector = Detector(self.registry)
        self.engines = EngineManager(self.registry, self.settings)
        self.history = History()
        self.refresh()
        self._pool = ThreadPoolExecutor(max_workers=self.settings.max_parallel_jobs, thread_name_prefix="switchyard-job")
        self.jobs: dict[str, Job] = {}
        self._jobs_lock = threading.Lock()
        self.selftest_state: dict = {"running": False, "done": 0, "total": 0, "message": ""}

    # ------------------------------------------------------------- setup
    def refresh(self) -> None:
        self.caps = self.engines.capabilities()
        self.router = Router(self.caps)
        versions = {e.name: e.status.version for e in self.engines.available()}
        self.verified = VerifiedStore(fingerprint(versions))

    def doctor(self) -> list[dict]:
        return self.engines.doctor()

    def format_support(self) -> dict[str, dict]:
        """Per-format support levels: recognized / readable / writable / verified (all computed, never declared)."""
        readable = self.router.sources()
        writable = self.router.destinations()
        out = {}
        for f in self.registry.all():
            in_caps = [c for c in self.caps if c.src == f.id]
            out_caps = [c for c in self.caps if c.dst == f.id]
            ver_out = [self.verified.status(c.key) for c in out_caps]
            ver_in = [self.verified.status(c.key) for c in in_caps]
            out[f.id] = {
                "recognized": f.id in self.detector_ids(),
                "readable": f.id in readable,
                "writable": f.id in writable,
                "verified": bool(in_caps or out_caps) and all(v is True for v in ver_in + ver_out),
                "routes_in": len(out_caps), "routes_out": len(in_caps),
                "engines": sorted({c.engine for c in in_caps + out_caps}),
            }
        return out

    def detector_ids(self) -> set[str]:
        from .detector import RECOGNIZED_IDS
        return {i for i in RECOGNIZED_IDS if i in self.registry}

    # ----------------------------------------------------------- inspect
    def inspect(self, path: str | Path, forced_format: str | None = None) -> dict:
        p = self._validate_input(path)
        det = self.detector.detect(p)
        details: dict = dict(det.details)
        if forced_format:
            if forced_format not in self.registry:
                raise UCError(f"Unknown format {forced_format!r}.")
            det = Detection(forced_format, 1.0, "user", ["format chosen by the user"], [(forced_format, 1.0)], None, [])
        self._refine_media(p, det, details)
        fmt = self.registry.get(det.format_id) if det.format_id else None
        return {
            "path": str(p), "name": p.name, "size": p.stat().st_size,
            "format": det.format_id, "format_name": fmt.name if fmt else None,
            "categories": list(fmt.categories) if fmt else [],
            "confidence": det.confidence, "confident": det.confident or det.method == "user", "method": det.method,
            "evidence": det.evidence, "warnings": det.warnings, "extension_matches": det.extension_matches,
            "candidates": [{"id": c, "name": self.registry.get(c).name, "confidence": s} for c, s in det.candidates],
            "details": details,
        }

    def _refine_media(self, p: Path, det: Detection, details: dict) -> None:
        eng = self.engines.engines.get("ffmpeg")
        if not (eng and eng.status.available and det.format_id in MEDIA_IDS):
            return
        try:
            s = FFmpegEngine.summarize(eng.ffprobe_json(p))  # type: ignore[attr-defined]
        except UCError:
            return
        details.update({"video_codecs": s["vcodecs"], "audio_codecs": s["acodecs"], "duration": round(s["duration"], 2),
                        "audio_only": bool(s["audio"]) and not s["video"], "has_audio": bool(s["audio"])})
        if det.format_id == "wmv" and details["audio_only"]:
            det.format_id = "wma"
            det.evidence.append("ASF container with only audio streams")
        if det.format_id in VIDEO and details["audio_only"]:
            det.warnings.append("This file contains only audio (an audio-only MP4/MKV/etc.): it can be converted to audio formats.")

    def _validate_input(self, path) -> Path:
        p = Path(path).expanduser()
        try:
            p = p.resolve(strict=True)
        except (OSError, RuntimeError):
            raise UCError(f"File not found: {path}")
        if not p.is_file():
            raise UCError(f"Not a regular file: {p}")
        if p.stat().st_size == 0:
            raise UCError("The file is empty.")
        try:
            with open(p, "rb") as f:
                f.read(1)
        except OSError as e:
            raise UCError(f"The file cannot be read: {e.strerror or e}")
        return p

    # ----------------------------------------------------------- targets
    def targets(self, path: str | Path, src_format: str) -> dict:
        p = self._validate_input(path)
        if src_format not in self.registry:
            raise UCError(f"Unknown format {src_format!r}.")
        details = self.inspect(p, src_format)["details"]
        items, unavailable = [], []
        for dst, route in sorted(self.router.routes_from(src_format).items(), key=lambda kv: (self.registry.get(kv[0]).categories[0], kv[0])):
            item = self._route_info(p, route, details, {})
            if "unavailable" in item:
                unavailable.append({"id": dst, "name": self.registry.get(dst).name, "reason": item["unavailable"]})
            elif item["verified"] is False:
                unavailable.append({"id": dst, "name": self.registry.get(dst).name,
                                    "reason": "This route failed its self-test on this machine: " + self.verified.error(route.steps[0].key)[:200]})
            elif item["verified"] is None and not self.settings.show_unverified_routes:
                continue
            else:
                items.append(item)
        return {"source": src_format, "targets": items, "unavailable": unavailable}

    def _route_info(self, p: Path, route: Route, details: dict, options: dict) -> dict:
        reg = self.registry
        cap0 = route.steps[0]
        eng0 = self.engines.engines[cap0.engine]
        dst = route.dst
        base = {"id": dst, "name": reg.get(dst).name, "category": reg.get(dst).categories[0]}
        reason = eng0.applicable(cap0, p, details)
        if reason:
            return {**base, "unavailable": reason}
        try:
            pre = eng0.preflight(cap0, p, self._opts_for(cap0, options))
        except UCError as e:
            return {**base, "unavailable": str(e)}
        warnings = list(pre.warnings)
        notes = list(pre.notes)
        loss = pre.loss
        for c in route.steps[1:]:
            loss = worst_loss(loss, c.loss)
            notes += [f"Step {c.src.upper()} → {c.dst.upper()}: {n}" for n in c.notes]
        if route.indirect:
            warnings.insert(0, "Indirect route via " + " → ".join(x.upper() for x in route.via) + "; each step can change the content.")
        states = [self.verified.status(c.key) for c in route.steps]
        verified = False if any(s is False for s in states) else (True if all(s is True for s in states) else None)
        opts = {}
        for c in route.steps:
            for o in c.options:
                opts.setdefault(o.id, o.to_dict())
        return {**base, "route": [{"engine": c.engine, "src": c.src, "dst": c.dst, "loss": c.loss} for c in route.steps],
                "engines": _dedupe([c.engine for c in route.steps]), "indirect": route.indirect, "via": route.via, "loss": loss,
                "warnings": _dedupe(warnings), "notes": _dedupe(notes), "options": list(opts.values()), "verified": verified,
                "extension": reg.get(dst).primary_ext}

    def preflight(self, path, src_format: str, dst_format: str, options: dict | None = None) -> dict:
        p = self._validate_input(path)
        route = self.router.best(src_format, dst_format)
        if route is None:
            raise UCError(f"No conversion route from {src_format} to {dst_format} is available on this machine.")
        details = self.inspect(p, src_format)["details"]
        return self._route_info(p, route, details, options or {})

    @staticmethod
    def _opts_for(cap: Capability, options: dict) -> dict:
        ids = {o.id for o in cap.options}
        return {k: v for k, v in (options or {}).items() if k in ids}

    # ----------------------------------------------------------- convert
    def convert(self, path, src_format: str, dst_format: str, options: dict | None = None, output_dir: str | None = None,
                output_name: str | None = None, progress=None, cancel: threading.Event | None = None, route: Route | None = None, record_history: bool = True) -> dict:
        t0 = time.time()
        cancel = cancel or threading.Event()
        progress = progress or (lambda f, m: None)
        p = self._validate_input(path)
        options = dict(options or {})
        route = route or self.router.best(src_format, dst_format)
        if route is None:
            raise UCError(f"No conversion route from {src_format} to {dst_format} is available on this machine.")
        known = {o.id for c in route.steps for o in c.options}
        unknown = set(options) - known
        if unknown:
            raise UCError(f"Unknown option(s): {', '.join(sorted(unknown))}")
        out_dir = Path(output_dir or self.settings.output_dir).expanduser()
        size_in = p.stat().st_size
        rec = {"src_name": p.name, "src_path": str(p), "src_format": src_format, "dst_format": dst_format, "size_in": size_in,
               "route": " → ".join([route.src.upper()] + [c.dst.upper() for c in route.steps])}
        reserved: Path | None = None
        try:
            details = self.inspect(p, src_format)["details"]
            first_reason = self.engines.engines[route.steps[0].engine].applicable(route.steps[0], p, details)
            if first_reason:
                raise ConversionError(first_reason)
            pre = self._route_info(p, route, details, options)
            if "unavailable" in pre:
                raise ConversionError(pre["unavailable"])
            warnings, lost, findings, step_info = list(pre["warnings"]), [], [], []
            with job_tempdir() as work:
                cur = p
                n = len(route.steps)
                for i, cap in enumerate(route.steps):
                    if cancel.is_set():
                        raise Cancelled("Conversion cancelled.")
                    eng = self.engines.engines[cap.engine]
                    dst_fmt = self.registry.get(cap.dst)
                    step_dst = work / f"step{i}.{dst_fmt.primary_ext or 'out'}"

                    def prog(frac, msg, i=i, n=n):
                        progress((i + max(0.0, min(1.0, frac))) / n, msg)

                    ctx = JobContext(work, cancel, prog, self.settings, self.registry, self.settings.timeout_for(cap.engine))
                    log.debug("step %d/%d %s: %s -> %s", i + 1, n, cap.engine, cap.src, cap.dst)
                    res = eng.convert(cap, cur, step_dst, self._opts_for(cap, options), ctx)
                    out_path = Path(res.output)
                    self._verify_step(eng, cap, cur, out_path, ctx, findings)
                    warnings += res.warnings
                    lost += res.lost
                    step_info.append({"engine": cap.engine, "src": cap.src, "dst": cap.dst, **{k: v for k, v in res.details.items() if k in ("mode", "frames", "cues", "rows", "files")}})
                    cur = out_path
                final_fmt = self.registry.get(dst_format)
                name = self._output_name(p, src_format, final_fmt, output_name)
                free = shutil.disk_usage(out_dir if out_dir.exists() else out_dir.anchor or ".").free if (out_dir.exists() or out_dir.anchor) else 1 << 40
                if free < cur.stat().st_size + 16 * 1024 * 1024:
                    raise ConversionError("Not enough free disk space in the output folder.")
                reserved = reserve_unique_path(out_dir, name)
                move_into_place(cur, reserved)
            size_out = reserved.stat().st_size
            result = {
                "ok": True, "output_path": str(reserved), "output_name": reserved.name, "output_dir": str(reserved.parent),
                "source": {"path": str(p), "name": p.name, "size": size_in, "format": src_format, "format_name": self.registry.get(src_format).name},
                "target": {"size": size_out, "format": dst_format, "format_name": self.registry.get(dst_format).name},
                "route": step_info, "loss": pre["loss"], "warnings": _dedupe(warnings), "lost": _dedupe(lost), "notes": pre["notes"],
                "verification": [{"level": f.level, "message": f.message} for f in findings], "seconds": round(time.time() - t0, 2),
            }
            self._record(record_history, {**rec, "status": "done", "out_path": str(reserved), "size_out": size_out, "seconds": result["seconds"],
                              "loss": result["loss"], "warnings": result["warnings"]})
            progress(1.0, "Done")
            return result
        except Cancelled:
            self._discard(reserved)
            self._record(record_history, {**rec, "status": "cancelled", "seconds": round(time.time() - t0, 2)})
            raise
        except UCError as e:
            self._discard(reserved)
            self._record(record_history, {**rec, "status": "failed", "error": str(e), "seconds": round(time.time() - t0, 2)})
            raise
        except Exception as e:  # unexpected: never leak a traceback to the user, but log it
            self._discard(reserved)
            log.exception("unexpected error converting %s", p)
            self._record(record_history, {**rec, "status": "failed", "error": f"internal error: {e}", "seconds": round(time.time() - t0, 2)})
            raise ConversionError(f"Unexpected internal error: {e}") from e

    def _record(self, enabled: bool, rec: dict) -> None:
        if enabled:
            try:
                self.history.add(rec)
            except Exception:
                log.exception("could not write history")

    @staticmethod
    def _discard(reserved: Path | None) -> None:
        if reserved is not None:
            try:
                if reserved.exists() and reserved.stat().st_size == 0:
                    reserved.unlink()
            except OSError:
                pass

    def _verify_step(self, eng, cap: Capability, src: Path, out: Path, ctx, findings: list) -> None:
        if not out.exists() or out.stat().st_size == 0:
            raise ConversionError(f"{eng.display_name} produced no output.")
        det = self.detector.detect(out)
        self._refine_media(out, det, {})
        ok = det.format_id == cap.dst or (det.format_id in TEXT_AMBIGUOUS and cap.dst in TEXT_AMBIGUOUS)
        if cap.dst in ("wma", "wmv", "mp4", "mkv") and det.format_id in ("wma", "wmv"):
            ok = ok or det.format_id in ("wma", "wmv") and cap.dst in ("wma", "wmv")
        if not ok:
            got = det.format_id or "unknown"
            raise ConversionError(f"Output verification failed: the result was expected to be {cap.dst.upper()} but looks like {got.upper()}. "
                                  "The file was not saved.")
        from .model import Finding
        findings.append(Finding("ok", f"Output is a valid {self.registry.get(cap.dst).name} file (checked by content, not by extension)."))
        for f in eng.verify(cap, src, out, ctx):
            findings.append(f)
            if f.level == "fail":
                raise ConversionError("Output verification failed: " + f.message + " The file was not saved.")

    def _output_name(self, src: Path, src_format: str, dst_fmt, requested: str | None) -> str:
        ext = dst_fmt.primary_ext
        if requested:
            name = sanitize_filename(requested)
            if ext and not any(name.lower().endswith("." + e.lower()) for e in dst_fmt.extensions):
                name += "." + ext
            return name
        base = self.registry.base_name(src.name, src_format)
        return sanitize_filename(f"{base}.{ext}" if ext else base)

    # -------------------------------------------------------------- jobs
    def submit(self, path, src_format, dst_format, options=None, output_dir=None, output_name=None) -> Job:
        if self.router.best(src_format, dst_format) is None:
            raise UCError(f"No conversion route from {src_format} to {dst_format} is available on this machine.")
        job = Job(Path(path).name, dst_format)
        with self._jobs_lock:
            if len(self.jobs) > 300:
                for k in [k for k, j in self.jobs.items() if j.status in ("done", "failed", "cancelled")][:100]:
                    self.jobs.pop(k, None)
            self.jobs[job.id] = job

        def run():
            if job.cancel_event.is_set():
                job.status, job.message = "cancelled", "Cancelled"
                return
            job.status, job.message = "running", "Starting"

            def prog(f, m):
                job.progress, job.message = f, m

            try:
                job.result = self.convert(path, src_format, dst_format, options, output_dir, output_name, prog, job.cancel_event)
                job.status, job.progress, job.message = "done", 1.0, "Done"
            except Cancelled:
                job.status, job.message = "cancelled", "Cancelled"
            except UCError as e:
                job.status, job.error, job.message = "failed", str(e), "Failed"
            except Exception as e:
                job.status, job.error, job.message = "failed", f"Unexpected error: {e}", "Failed"

        self._pool.submit(run)
        return job

    def start_selftest(self) -> dict:
        """Verify every route on this machine in a background thread. Progress is in self.selftest_state."""
        from .selftest import run_selftest
        st = self.selftest_state
        if st["running"]:
            return st
        st.update(running=True, done=0, total=len(self.caps), message="Starting", finished=None)

        def prog(i, n, key):
            st.update(done=i, total=n, message=key)

        def run():
            try:
                res = run_selftest(self, None, prog)
                st.update(message=f"{sum(1 for v in res.values() if v['ok'])} passed, {sum(1 for v in res.values() if v['ok'] is False)} failed")
            except Exception as e:
                log.exception("selftest crashed")
                st.update(message=f"Self-test crashed: {e}")
            finally:
                st.update(running=False, finished=time.time())

        threading.Thread(target=run, daemon=True, name="switchyard-selftest").start()
        return st

    def job(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def shutdown(self) -> None:
        for j in list(self.jobs.values()):
            j.cancel()
        self._pool.shutdown(wait=False, cancel_futures=True)
