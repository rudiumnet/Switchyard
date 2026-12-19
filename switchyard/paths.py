"""Where to find the app's own files and the external tools (also works when frozen into an .exe)."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Folder that holds the program: the .exe's folder when frozen, the project root otherwise."""
    return Path(sys.executable).resolve().parent if frozen() else Path(__file__).resolve().parents[1]


def tool_dirs() -> list[str]:
    dirs = [app_dir() / "bin"]
    if frozen() and getattr(sys, "_MEIPASS", None):
        dirs.append(Path(sys._MEIPASS) / "bin")  # type: ignore[attr-defined]
    return [str(d) for d in dirs if d.is_dir()]


def find_tool(name: str, env_var: str | None = None) -> str:
    """Order: explicit environment variable, a ./bin folder next to the program, then PATH."""
    if env_var:
        p = os.environ.get(env_var)
        if p and Path(p).exists():
            return p
    search = os.pathsep.join(tool_dirs() + [os.environ.get("PATH", "")])
    return shutil.which(name, path=search) or ""


def asset(name: str) -> str:
    """Path of a bundled asset such as the app icon, or '' if it is not there."""
    candidates = [app_dir() / "assets" / name, Path(__file__).resolve().parents[1] / "assets" / name]
    if frozen() and getattr(sys, "_MEIPASS", None):
        candidates.insert(0, Path(sys._MEIPASS) / "assets" / name)  # type: ignore[attr-defined]
    for c in candidates:
        if c.is_file():
            return str(c)
    return ""
