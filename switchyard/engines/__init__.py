"""Engine manager: discovers adapters, probes them and exposes only what really works on this machine."""
from __future__ import annotations

import logging

from ..model import Capability
from ..registry import Registry
from ..settings import Settings
from .base import Engine
from .archive_engine import ArchiveEngine
from .builtin_engine import BuiltinEngine
from .ffmpeg_engine import FFmpegEngine
from .fonts_engine import FontsEngine
from .libreoffice_engine import LibreOfficeEngine
from .pandoc_engine import PandocEngine
from .pillow_engine import PillowEngine

log = logging.getLogger("switchyard.engines")
ENGINE_CLASSES = [PillowEngine, FFmpegEngine, BuiltinEngine, ArchiveEngine, LibreOfficeEngine, PandocEngine, FontsEngine]


class EngineManager:
    def __init__(self, registry: Registry, settings: Settings):
        self.engines: dict[str, Engine] = {c.name: c(registry, settings) for c in ENGINE_CLASSES}
        self.registry = registry

    def available(self) -> list[Engine]:
        return [e for e in self.engines.values() if e.status.available]

    def capabilities(self) -> list[Capability]:
        caps: list[Capability] = []
        for e in self.available():
            try:
                for c in e.capabilities():
                    if c.src in self.registry and c.dst in self.registry:
                        caps.append(c)
                    else:
                        log.warning("engine %s declares unknown format in %s", e.name, c.key)
            except Exception as ex:
                log.exception("engine %s failed to list capabilities: %s", e.name, ex)
        return caps

    def doctor(self) -> list[dict]:
        out = []
        for e in self.engines.values():
            st = e.status
            out.append({"name": e.name, "display_name": e.display_name, "license": e.license, "available": st.available,
                        "version": st.version, "detail": st.detail, "path": st.path})
        return out
