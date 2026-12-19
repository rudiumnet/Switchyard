"""Configuration. Stored as JSON in the app home directory (override with SWITCHYARD_HOME)."""
from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, field, asdict, fields
from pathlib import Path

APP_NAME = "Switchyard"
log = logging.getLogger("switchyard")


LEGACY_NAME = "UltimateConverter"        # the app's name before it became Switchyard


def _base_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))


def _migrate_legacy(old: Path, new: Path) -> None:
    """One-time copy of settings, history and verification data from the old app folder (the old folder is left untouched)."""
    import shutil
    try:
        shutil.copytree(old, new, ignore=shutil.ignore_patterns("uploads", "lo-profile", "*.log"))
        cfg = new / "settings.json"
        if cfg.exists():
            data = json.loads(cfg.read_text(encoding="utf-8"))
            out = str(data.get("output_dir", ""))
            if LEGACY_NAME in out:                       # still pointing at the old default folder
                data["output_dir"] = out.replace(LEGACY_NAME, APP_NAME)
                cfg.write_text(json.dumps(data, indent=1), encoding="utf-8")
        log.info("migrated data from %s", old)
    except (OSError, ValueError) as e:
        log.warning("could not migrate old data (%s); starting fresh", e)


def app_home() -> Path:
    env = os.environ.get("SWITCHYARD_HOME")
    if env:
        p = Path(env)
    else:
        base = _base_dir()
        p, legacy = base / APP_NAME, base / LEGACY_NAME
        if not p.exists() and legacy.is_dir():
            _migrate_legacy(legacy, p)
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_output_dir() -> str:
    return str(Path.home() / "Switchyard" / "Converted")


@dataclass
class Settings:
    output_dir: str = field(default_factory=default_output_dir)
    max_parallel_jobs: int = 2
    timeout_seconds: dict = field(default_factory=lambda: {
        "ffmpeg": 6 * 3600, "libreoffice": 300, "pandoc": 120, "pillow": 300, "archive": 1800, "builtin": 120, "fonttools": 120})
    max_image_pixels: int = 200_000_000
    max_archive_bytes: int = 16 * 1024 ** 3        # total uncompressed bytes allowed when repacking archives
    max_archive_files: int = 250_000
    max_upload_bytes: int = 8 * 1024 ** 3
    theme: str = "auto"                            # auto | light | dark (applied at start)
    auto_selftest: bool = True                     # verify routes on this machine in the background
    show_unverified_routes: bool = True            # if False, only routes that passed selftest are offered
    # Never overwrite originals or existing outputs: this is not configurable on purpose.

    @classmethod
    def load(cls) -> "Settings":
        path = app_home() / "settings.json"
        s = cls()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                known = {f.name for f in fields(cls)}
                for k, v in data.items():
                    if k in known:
                        setattr(s, k, v)
            except (OSError, ValueError) as e:
                log.warning("could not read settings (%s); using defaults", e)
        return s

    def save(self) -> None:
        (app_home() / "settings.json").write_text(json.dumps(asdict(self), indent=1), encoding="utf-8")

    def update(self, data: dict) -> None:
        known = {f.name: f for f in fields(self)}
        for k, v in data.items():
            if k not in known:
                continue
            cur = getattr(self, k)
            if isinstance(cur, bool):
                v = bool(v)
            elif isinstance(cur, int):
                v = int(v)
            elif isinstance(cur, dict):
                v = {**cur, **{str(a): int(b) for a, b in dict(v).items()}}
            else:
                v = str(v)
            setattr(self, k, v)
        self.max_parallel_jobs = max(1, min(8, self.max_parallel_jobs))
        self.save()

    def timeout_for(self, engine: str) -> int:
        return int(self.timeout_seconds.get(engine, 300))


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        h = logging.FileHandler(app_home() / "switchyard.log", encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger("switchyard").addHandler(h)
    except OSError:
        pass
