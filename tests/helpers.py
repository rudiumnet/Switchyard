"""Shared test setup: an isolated app home, one Service for the whole run, small fixture builders."""
import os
import tempfile
import unittest
from pathlib import Path

_HOME = tempfile.mkdtemp(prefix="switchyard-test-home-")
os.environ["SWITCHYARD_HOME"] = _HOME

from switchyard.service import Service  # noqa: E402

_svc = None


def service() -> Service:
    global _svc
    if _svc is None:
        _svc = Service()
        _svc.settings.output_dir = tempfile.mkdtemp(prefix="switchyard-test-out-")
    return _svc


def engine_ok(name: str) -> bool:
    return service().engines.engines[name].status.available


def need(*names):
    missing = [n for n in names if not engine_ok(n)]
    return unittest.skipIf(bool(missing), f"engine(s) not available: {', '.join(missing)}")


def tmpdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="switchyard-test-"))


def leftover_job_dirs() -> set:
    return {p.name for p in Path(tempfile.gettempdir()).glob("switchyard-*") if p.name.startswith(("switchyard-",)) and not p.name.startswith(("switchyard-test", "switchyard-selftest", "switchyard-pp"))}
