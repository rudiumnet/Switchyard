"""Conversion history (SQLite) and the per-machine record of which routes passed their self-test."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import closing

from .settings import app_home

_lock = threading.Lock()


class History:
    def __init__(self):
        self.path = app_home() / "history.db"
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS jobs(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, status TEXT, src_name TEXT, src_path TEXT, src_format TEXT,
                dst_format TEXT, out_path TEXT, size_in INTEGER, size_out INTEGER, seconds REAL, route TEXT,
                loss TEXT, warnings TEXT, error TEXT)""")

    def _conn(self):
        return closing(sqlite3.connect(self.path, timeout=10))

    def add(self, rec: dict) -> None:
        with _lock, self._conn() as c:
            c.execute("INSERT INTO jobs(ts,status,src_name,src_path,src_format,dst_format,out_path,size_in,size_out,seconds,route,loss,warnings,error)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (time.time(), rec.get("status"), rec.get("src_name"), rec.get("src_path"), rec.get("src_format"), rec.get("dst_format"),
                       rec.get("out_path"), rec.get("size_in"), rec.get("size_out"), rec.get("seconds"), rec.get("route"), rec.get("loss"),
                       json.dumps(rec.get("warnings", [])), rec.get("error")))
            c.commit()

    def list(self, limit: int = 200) -> list[dict]:
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            rows = c.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["warnings"] = json.loads(d.get("warnings") or "[]")
            out.append(d)
        return out

    def clear(self) -> None:
        with _lock, self._conn() as c:
            c.execute("DELETE FROM jobs")
            c.commit()


class VerifiedStore:
    """Which routes passed the self-test on THIS machine with THESE tool versions."""

    def __init__(self, fingerprint: str):
        self.path = app_home() / "verified_routes.json"
        self.fingerprint = fingerprint
        self.data: dict = {"fingerprint": "", "ts": 0, "routes": {}}
        self.load()

    def load(self):
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {"fingerprint": "", "ts": 0, "routes": {}}

    @property
    def current(self) -> bool:
        return self.data.get("fingerprint") == self.fingerprint and bool(self.data.get("routes"))

    def status(self, key: str) -> bool | None:
        """True = passed, False = failed, None = not tested here (or tools changed since)."""
        if self.data.get("fingerprint") != self.fingerprint:
            return None
        r = self.data["routes"].get(key)
        return None if r is None else bool(r.get("ok"))

    def error(self, key: str) -> str:
        return (self.data["routes"].get(key) or {}).get("error", "")

    def save(self, routes: dict) -> None:
        self.data = {"fingerprint": self.fingerprint, "ts": time.time(), "routes": routes}
        self.path.write_text(json.dumps(self.data, indent=1), encoding="utf-8")


def fingerprint(engine_versions: dict[str, str]) -> str:
    s = ";".join(f"{k}={v}" for k, v in sorted(engine_versions.items()))
    return hashlib.sha1(s.encode()).hexdigest()[:12]
