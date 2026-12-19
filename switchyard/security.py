"""Safety helpers. Everything that touches paths, temp files or child processes goes through here."""
from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator

from .model import Cancelled, ConversionError

_WIN_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def sanitize_filename(name: str, fallback: str = "file") -> str:
    """A safe single path component: no separators, control chars or Windows-reserved names."""
    name = os.path.basename(name.replace("\\", "/"))
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip(" .")
    if not name or name.lower().split(".")[0] in _WIN_RESERVED:
        name = fallback + ("_" + name if name else "")
    return name[:180]


@contextmanager
def job_tempdir(parent: str | None = None) -> Iterator[Path]:
    """Private working directory that is always removed, even on errors."""
    d = Path(tempfile.mkdtemp(prefix="switchyard-", dir=parent))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _split_name(filename: str) -> tuple[str, str]:
    """Split off the extension, keeping compound ones like .tar.gz together."""
    for compound in (".tar.gz", ".tar.bz2", ".tar.xz"):
        if filename.lower().endswith(compound):
            return filename[: -len(compound)], filename[-len(compound):]
    return os.path.splitext(filename)


def reserve_unique_path(directory: Path, filename: str) -> Path:
    """Atomically claim a file name in `directory`, adding ' (1)', ' (2)'... if taken.

    Uses O_EXCL, so an existing file (an original, or another output) is never overwritten.
    """
    directory.mkdir(parents=True, exist_ok=True)
    filename = sanitize_filename(filename)
    stem, ext = _split_name(filename)
    n = 0
    while True:
        candidate = directory / (filename if n == 0 else f"{stem} ({n}){ext}")
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            n += 1
            if n > 10_000:
                raise ConversionError("Could not find a free output file name.")
            continue
        os.close(fd)
        return candidate


def move_into_place(src: Path, reserved: Path) -> None:
    """Move a finished file onto a path we reserved with reserve_unique_path."""
    tmp = reserved.with_name(f".switchyard-{secrets.token_hex(4)}.part")
    try:
        shutil.move(str(src), str(tmp))   # may copy across drives
        os.replace(tmp, reserved)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def safe_member_path(name: str) -> PurePosixPath | None:
    """Normalise an archive member name. Returns None if it is unsafe (traversal, absolute, drive letter)."""
    if not name or "\x00" in name:
        return None
    n = name.replace("\\", "/")
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        return None
    parts = [p for p in PurePosixPath(n).parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if any(re.match(r"^[A-Za-z]:$", p) for p in parts):
        return None
    return PurePosixPath(*parts)


def within(root: Path, candidate: Path) -> bool:
    root_r = root.resolve()
    try:
        return os.path.commonpath([root_r, candidate.resolve()]) == str(root_r)
    except ValueError:
        return False


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except (subprocess.TimeoutExpired, OSError):
        pass


def run_subprocess(cmd: list[str], *, timeout: int, cancel: threading.Event | None = None, cwd: str | Path | None = None,
                   on_stdout_line: Callable[[str], None] | None = None, env_extra: dict | None = None,
                   label: str = "process") -> tuple[int, str, str]:
    """Run a tool without a shell, with timeout and cooperative cancellation.

    Returns (returncode, stdout, stderr). Raises Cancelled or ConversionError(timeout).
    stdout is streamed line by line to `on_stdout_line` (used for progress).
    """
    env = {k: v for k, v in os.environ.items()}
    env.update(env_extra or {})
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                            env=env, text=True, encoding="utf-8", errors="replace", **kwargs)
    out_lines: list[str] = []
    err_chunks: list[str] = []

    def pump_out():
        for line in proc.stdout:  # type: ignore[union-attr]
            out_lines.append(line)
            if on_stdout_line:
                try:
                    on_stdout_line(line.rstrip("\n"))
                except Exception:  # progress parsing must never break a conversion
                    pass

    def pump_err():
        for chunk in proc.stderr:  # type: ignore[union-attr]
            if sum(map(len, err_chunks)) < 200_000:
                err_chunks.append(chunk)

    threads = [threading.Thread(target=pump_out, daemon=True), threading.Thread(target=pump_err, daemon=True)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + timeout
    try:
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                _kill_tree(proc)
                raise Cancelled("Conversion cancelled.")
            if time.monotonic() > deadline:
                _kill_tree(proc)
                raise ConversionError(f"{label} timed out after {timeout} s and was stopped.")
            time.sleep(0.05)
    finally:
        if proc.poll() is None:
            _kill_tree(proc)
        for t in threads:
            t.join(timeout=2)
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()  # type: ignore[union-attr]
            except Exception:
                pass
    return proc.returncode, "".join(out_lines), "".join(err_chunks)


def tail(text: str, n: int = 600) -> str:
    text = (text or "").strip()
    return text[-n:] if len(text) > n else text
