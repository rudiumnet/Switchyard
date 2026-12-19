"""Toolkit-free controller for the desktop UI.

The view calls these methods from the UI thread and re-draws when `on_change` fires. Slow work (format detection,
route analysis, conversions) runs in background threads; their results are applied in `pump()`, which the view
calls every ~100 ms, so no widget is ever touched from a worker thread.
"""
from __future__ import annotations

import logging
import os
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..model import UCError

log = logging.getLogger("switchyard.gui")
FINAL = ("done", "failed", "cancelled")


@dataclass
class Item:
    id: int
    path: str
    name: str
    size: int = 0
    state: str = "inspecting"        # inspecting | ready | error | queued | running | done | failed | cancelled
    info: dict | None = None
    format: str | None = None
    error: str | None = None
    job: Any = None
    progress: float = 0.0
    message: str = ""
    result: dict | None = None

    @property
    def confident(self) -> bool:
        return bool(self.info and self.info.get("confident") and self.format)


@dataclass
class Group:
    fmt: str
    targets: list | None = None
    unavailable: list = field(default_factory=list)
    selected: str | None = None
    options: dict = field(default_factory=dict)
    pre: dict | None = None
    error: str | None = None
    pre_error: str | None = None
    loading: bool = False
    token: int = 0                   # discards stale preflight answers

    def target(self, tid: str | None = None) -> dict | None:
        tid = tid or self.selected
        return next((t for t in (self.targets or []) if t["id"] == tid), None)


class Session:
    def __init__(self, svc, on_change: Callable[[], None] | None = None):
        self.svc = svc
        self.on_change = on_change or (lambda: None)
        self.items: list[Item] = []
        self.groups: dict[str, Group] = {}
        self.output_dir: str | None = None
        self.output_name: str | None = None
        self.running = False
        self._seq = 0
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="switchyard-gui")
        self._pending: list[tuple[Future, Callable]] = []

    # ------------------------------------------------------------ plumbing
    def _bg(self, fn: Callable, done: Callable[[Any, Exception | None], None]) -> None:
        self._pending.append((self._pool.submit(fn), done))

    def pump(self) -> None:
        """Apply finished background results and refresh running jobs. Call from the UI thread."""
        changed = False
        still = []
        for fut, done in self._pending:
            if fut.done():
                try:
                    done(fut.result(), None)
                except Exception as e:  # noqa: BLE001 - delivered to the callback as data
                    done(None, e)
                changed = True
            else:
                still.append((fut, done))
        self._pending = still
        if self.running:
            for it in self.items:
                j = it.job
                if j is None or it.state in FINAL:
                    continue
                if (it.state, round(it.progress, 3), it.message) != (j.status, round(j.progress, 3), j.message):
                    it.state, it.progress, it.message = j.status, j.progress, j.message
                    changed = True
                if j.status in FINAL:
                    it.result, it.error = j.result, j.error
                    it.state = j.status
            if all(it.state in FINAL or it.job is None for it in self.items):
                self.running = False
                changed = True
        if changed:
            self.on_change()

    def busy(self) -> bool:
        return bool(self._pending) or self.running

    def shutdown(self) -> None:
        for it in self.items:
            if it.job is not None and it.state not in FINAL:
                it.job.cancel()
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------- adding
    def add_paths(self, paths: list[str]) -> int:
        known = {it.path for it in self.items}
        n = 0
        for raw in paths:
            p = str(Path(raw).expanduser())
            if p in known:
                continue
            known.add(p)
            self._seq += 1
            item = Item(self._seq, p, Path(p).name)
            self.items.append(item)
            self._bg(lambda p=p: self.svc.inspect(p), lambda res, err, item=item: self._inspected(item, res, err))
            n += 1
        self.on_change()
        return n

    def add_folder(self, folder: str, recursive: bool = False) -> int:
        root = Path(folder)
        it = root.rglob("*") if recursive else root.glob("*")
        return self.add_paths([str(p) for p in sorted(it) if p.is_file() and not p.name.startswith(".")])

    def _inspected(self, item: Item, res: dict | None, err: Exception | None) -> None:
        if err is not None:
            item.state, item.error = "error", str(err) if isinstance(err, UCError) else f"Unexpected error: {err}"
            return
        item.info, item.size, item.name = res, res["size"], res["name"]
        item.format = res["format"]
        item.state = "ready"
        if item.confident:
            self._load_targets(item.format)

    def confirm_format(self, item: Item, fmt: str) -> None:
        item.state = "inspecting"
        self._bg(lambda: self.svc.inspect(item.path, fmt), lambda res, err: self._inspected(item, res, err))
        self.on_change()

    def remove(self, items: list[Item]) -> None:
        for it in items:
            if it.job is not None and it.state not in FINAL:
                it.job.cancel()
            if it in self.items:
                self.items.remove(it)
        self.on_change()

    def clear(self) -> None:
        self.remove(list(self.items))
        self.groups.clear()

    # ------------------------------------------------------------- targets
    def group(self, fmt: str) -> Group:
        return self.groups.setdefault(fmt, Group(fmt))

    def items_of(self, fmt: str) -> list[Item]:
        return [i for i in self.items if i.format == fmt and i.confident]

    def _load_targets(self, fmt: str) -> None:
        g = self.group(fmt)
        rep = next(iter(self.items_of(fmt)), None)
        if rep is None or g.loading or g.targets is not None:
            return
        g.loading = True

        def done(res, err):
            g.loading = False
            if err is not None:
                g.error = str(err)
                return
            g.targets, g.unavailable, g.error = res["targets"], res["unavailable"], None
            if g.selected and g.target() is None:
                g.selected, g.pre = None, None
        self._bg(lambda: self.svc.targets(rep.path, fmt), done)

    def select_target(self, fmt: str, tid: str) -> None:
        g = self.group(fmt)
        g.selected, g.options, g.pre, g.pre_error = tid, {}, None, None
        self._refresh_pre(fmt)
        self.on_change()

    def set_option(self, fmt: str, option_id: str, value: Any) -> None:
        g = self.group(fmt)
        if g.options.get(option_id) == value:
            return
        g.options[option_id] = value
        self._refresh_pre(fmt)

    def _refresh_pre(self, fmt: str) -> None:
        g = self.group(fmt)
        rep = next(iter(self.items_of(fmt)), None)
        if rep is None or not g.selected:
            return
        g.token += 1
        token, tid, opts = g.token, g.selected, dict(g.options)

        def done(res, err):
            if token != g.token:
                return
            if err is not None:
                g.pre, g.pre_error = None, str(err)
            else:
                g.pre, g.pre_error = res, None
        self._bg(lambda: self.svc.preflight(rep.path, fmt, tid, opts), done)

    # ---------------------------------------------------------- converting
    def convertible(self) -> list[Item]:
        out = []
        for it in self.items:
            if it.state in ("ready", "done", "failed", "cancelled") and it.confident:
                g = self.groups.get(it.format)
                if g and g.selected and g.pre and not g.pre_error:
                    out.append(it)
        return out

    def start(self) -> int:
        if self.running:
            return 0
        n = 0
        todo = self.convertible()
        single = len(todo) == 1
        for it in todo:
            g = self.groups[it.format]
            name = (self.output_name or None) if single else None
            try:
                it.job = self.svc.submit(it.path, it.format, g.selected, dict(g.options), self.output_dir or None, name)
            except UCError as e:
                it.state, it.error, it.job = "failed", str(e), None
                continue
            it.state, it.progress, it.message, it.result, it.error = "queued", 0.0, "Waiting", None, None
            n += 1
        self.running = n > 0
        self.on_change()
        return n

    def reset_item(self, item: Item) -> None:
        """Let a finished (or failed) file be converted again."""
        if item.state in ("done", "failed", "cancelled"):
            item.state, item.progress, item.message, item.result, item.error, item.job = "ready", 0.0, "", None, None, None
            self.on_change()

    def cancel(self) -> None:
        for it in self.items:
            if it.job is not None and it.state not in FINAL:
                it.job.cancel()

    def overall_progress(self) -> float:
        jobs = [i for i in self.items if i.job is not None]
        return sum(1.0 if i.state in FINAL else i.progress for i in jobs) / len(jobs) if jobs else 0.0

    def summary(self) -> str:
        if not self.items:
            return "Add files to begin."
        done = sum(i.state == "done" for i in self.items)
        failed = sum(i.state == "failed" for i in self.items)
        if self.running:
            return f"Converting… {done + failed}/{sum(i.job is not None for i in self.items)} finished"
        if done or failed:
            return f"{done} converted" + (f", {failed} failed" if failed else "")
        return f"{len(self.items)} file(s) ready"


def open_path(path: str) -> None:
    """Open a file or folder with the operating system's default handler."""
    import subprocess
    import sys
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


# ---------------------------------------------------------------- plain-language overview for the help window
FEATURE_NAMES = {
    "pillow": ("Images", "the Pillow package"),
    "ffmpeg": ("Audio and video", "FFmpeg"),
    "libreoffice": ("Word, Excel and PowerPoint files", "LibreOffice"),
    "pandoc": ("Markdown, HTML and e-book text", "Pandoc"),
    "fonttools": ("Fonts", "the fontTools package"),
}


def supported_overview(svc) -> list[dict]:
    """Per category: the file extensions this computer can convert FROM and TO right now."""
    readable, writable = svc.router.sources(), svc.router.destinations()
    out = []
    for cat in svc.registry.categories:
        frm, to = [], []
        for f in svc.registry.by_category(cat["id"]):
            if f.categories[0] != cat["id"] or not f.extensions:      # list shared formats (PDF, TXT…) once
                continue
            label = " ".join("." + e for e in f.extensions[:2])
            if f.id in readable:
                frm.append(label)
            if f.id in writable:
                to.append(label)
        if frm or to:
            out.append({"category": cat["name"], "from": frm, "to": to})
    return out


def missing_features(svc) -> list[tuple[str, str]]:
    """(what is unavailable, what it needs) for optional components that were not found."""
    return [FEATURE_NAMES[e["name"]] for e in svc.doctor() if not e["available"] and e["name"] in FEATURE_NAMES]
