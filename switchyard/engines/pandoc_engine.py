"""Markup conversion via Pandoc (GPL, run as a separate process).

Pandoc runs with --sandbox, so a hostile Markdown/HTML file cannot make it read other local files or fetch URLs.
The price is that images referenced by the document are not embedded.

Some distribution builds of Pandoc (e.g. Debian) do not embed their template files and cannot write DOCX/ODT/EPUB in
sandbox mode. The probe detects that. In that case those writers run without --sandbox, and every source that could pull
in outside files (Markdown, HTML, LaTeX) is first scanned for image/include references and refused if it has any.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from ..model import (Capability, ConversionError, EngineStatus, LOSSLESS, LOSSY, Preflight, STRUCTURAL, StepResult)
from ..security import run_subprocess, tail
from .base import Engine, JobContext

# format id -> (pandoc reader, pandoc writer)
RW = {
    "markdown": ("markdown", "gfm"),
    "html": ("html", "html5"),
    "docx": ("docx", "docx"),
    "odt": ("odt", "odt"),
    "epub": ("epub", "epub3"),
    "rtf": ("rtf", "rtf"),
    "tex": ("latex", "latex"),
}
ROUTES = [
    ("markdown", "html"), ("html", "markdown"), ("markdown", "docx"), ("docx", "markdown"), ("markdown", "epub"),
    ("epub", "markdown"), ("markdown", "odt"), ("docx", "html"), ("html", "docx"), ("markdown", "rtf"), ("tex", "html"),
    ("html", "epub"),
]


class PandocEngine(Engine):
    name = "pandoc"
    display_name = "Pandoc (markup documents)"
    license = "GPL 2+ (run as a separate process)"
    exe = ""

    def probe(self) -> EngineStatus:
        from ..paths import find_tool
        self.exe = find_tool("pandoc", "SWITCHYARD_PANDOC")
        if not self.exe:
            return EngineStatus(False, detail="pandoc not found on PATH (install Pandoc or set SWITCHYARD_PANDOC)")
        try:
            first = subprocess.run([self.exe, "--version"], capture_output=True, text=True, timeout=20).stdout.splitlines()[0]
        except (OSError, subprocess.TimeoutExpired, IndexError) as e:
            return EngineStatus(False, detail=f"pandoc could not be run: {e}", path=self.exe)
        ver = first.split()[-1]
        try:
            major = int(ver.split(".")[0])
        except ValueError:
            major = 0
        if major < 2:
            return EngineStatus(False, version=ver, detail="Pandoc 2.15 or newer is required for --sandbox", path=self.exe)
        sandbox_binary = self._probe_sandbox_binary()
        detail = first + ("" if sandbox_binary else " (sandbox unavailable for DOCX/ODT/EPUB output: using reference scan instead)")
        return EngineStatus(True, version=ver, path=self.exe, detail=detail, features={"sandbox_binary": sandbox_binary})

    def _probe_sandbox_binary(self) -> bool:
        import tempfile
        with tempfile.TemporaryDirectory(prefix="switchyard-pp-") as d:
            for w in ("docx", "odt", "epub3"):
                try:
                    r = subprocess.run([self.exe, "--sandbox", "-f", "markdown", "-t", w, "-o", str(Path(d) / "o"), "-"], input="x",
                                       capture_output=True, text=True, timeout=30)
                except (OSError, subprocess.TimeoutExpired):
                    return False
                if r.returncode != 0:
                    return False
        return True

    def capabilities(self) -> list[Capability]:
        caps = []
        for s, d in ROUTES:
            notes = ["Images referenced by the document are not embedded (Pandoc is restricted from reading other files)."]
            loss = STRUCTURAL
            if s == "docx" and d == "markdown":
                notes.append("Complex layout, comments and tracked changes are simplified; embedded images are not included.")
                loss = LOSSY
            if s == "html" and d == "markdown":
                notes.append("Styling, scripts and complex layout are simplified.")
                loss = LOSSY
            if s == "tex":
                notes.append("Only simple LaTeX is understood; macros and packages are not expanded.")
                loss = LOSSY
            caps.append(Capability("pandoc", s, d, loss, 12, tuple(notes)))
        return caps

    def preflight(self, cap, src, options):
        self.merge_options(cap, options)
        return Preflight(loss=cap.loss, notes=list(cap.notes))

    def convert(self, cap, src, dst, options, ctx: JobContext) -> StepResult:
        self.merge_options(cap, options)
        r, _ = RW[cap.src]
        _, w = RW[cap.dst]
        sandbox = True
        if cap.dst in ("docx", "odt", "epub") and not self.status.features.get("sandbox_binary"):
            sandbox = False
            if cap.src in ("markdown", "html", "tex"):
                self._refuse_external_refs(Path(src))
        cmd = [self.exe] + (["--sandbox"] if sandbox else ["--resource-path", str(ctx.workdir)]) + ["-f", r, "-t", w, "-o", str(dst), str(src)]
        if cap.dst == "html":
            cmd[1:1] = ["-s", "-M", f"pagetitle={Path(src).stem}"]
        if cap.dst == "markdown":
            cmd[1:1] = ["--wrap=none"]
        if cap.dst == "rtf":
            cmd[1:1] = ["-s"]   # a complete RTF document, not a fragment
        ctx.progress(0.2, "Running Pandoc")
        rc, out, err = run_subprocess(cmd, timeout=ctx.timeout, cancel=ctx.cancel, cwd=ctx.workdir, label="Pandoc")
        if rc != 0 or not Path(dst).exists() or Path(dst).stat().st_size == 0:
            raise ConversionError("Pandoc could not convert this file: " + (tail(err, 400) or f"exit code {rc}"))
        ctx.progress(1.0, "Done")
        warns = [ln.strip() for ln in err.splitlines() if "[WARNING]" in ln][:5]
        return StepResult(str(dst), warns, [], {})

    _REF = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)|<img[^>]+src\s*=\s*[\"']?([^\"'\s>]+)|\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}|\\(?:input|include)\{([^}]+)\}|^\s*\[[^\]]+\]:\s*(\S+)", re.I | re.M)

    def _refuse_external_refs(self, src: Path) -> None:
        text = src.read_text(encoding="utf-8", errors="replace")
        for m in self._REF.finditer(text):
            target = next(g for g in m.groups() if g)
            if m.group(5) and not re.search(r"!\[[^\]]*\]\[", text):
                continue   # a plain link definition, not an image
            if not target.lower().startswith("data:"):
                raise ConversionError(
                    f"This document references an external file or image ({target[:60]!r}). This Pandoc build cannot restrict file access "
                    "for DOCX/ODT/EPUB output, so the conversion was refused. Remove the reference, or install the official Pandoc release.")
