"""Every conversion technology is wrapped in an Engine adapter with this interface.

The core never imports a converter library directly; it only talks to Engine objects.
That keeps FFmpeg, Pillow, LibreOffice... replaceable without touching the rest of the app.
"""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

from ..model import (Cancelled, Capability, EngineStatus, Finding, Preflight, ProgressFn, StepResult,
                     LOSSY)
from ..registry import Registry
from ..settings import Settings


@dataclass
class JobContext:
    workdir: Path
    cancel: threading.Event
    progress: ProgressFn
    settings: Settings
    registry: Registry
    timeout: int = 300

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled("Conversion cancelled.")


class Engine(ABC):
    name: str = "engine"
    display_name: str = "Engine"
    license: str = ""

    def __init__(self, registry: Registry, settings: Settings):
        self.registry = registry
        self.settings = settings
        self._status: EngineStatus | None = None

    # --- availability -------------------------------------------------------
    @abstractmethod
    def probe(self) -> EngineStatus:
        """Check that the engine can run here, and record which features this build has."""

    @property
    def status(self) -> EngineStatus:
        if self._status is None:
            try:
                self._status = self.probe()
            except Exception as e:  # a broken probe means "unavailable", never a crash
                self._status = EngineStatus(False, detail=f"probe failed: {e}")
        return self._status

    @abstractmethod
    def capabilities(self) -> list[Capability]:
        """All routes this engine can really perform on this machine (called only if available)."""

    # --- per-file decisions -------------------------------------------------
    def applicable(self, cap: Capability, src: Path, details: dict) -> str | None:
        """Return a reason string if this route cannot be used for this particular file, else None."""
        return None

    def preflight(self, cap: Capability, src: Path, options: dict) -> Preflight:
        """Predict loss and warnings for converting this file. Must be cheap and must not write files."""
        return Preflight(loss=cap.loss, notes=list(cap.notes))

    # --- work ---------------------------------------------------------------
    @abstractmethod
    def convert(self, cap: Capability, src: Path, dst: Path, options: dict, ctx: JobContext) -> StepResult:
        """Convert `src` to `dst` (a path inside the job's private work directory)."""

    def verify(self, cap: Capability, src: Path, dst: Path, ctx: JobContext) -> list[Finding]:
        """Engine-specific output checks, on top of the generic 'output is really the target format' check."""
        return []

    # --- helpers ------------------------------------------------------------
    def merge_options(self, cap: Capability, given: dict) -> dict:
        """Defaults + user values, validated and coerced. Unknown option names are rejected."""
        known = {o.id: o for o in cap.options}
        unknown = set(given) - set(known)
        if unknown:
            from ..model import UCError
            raise UCError(f"Unknown option(s) for {cap.src} → {cap.dst}: {', '.join(sorted(unknown))}")
        out = {o.id: o.default for o in cap.options}
        for k, v in given.items():
            out[k] = known[k].coerce(v)
        return out
