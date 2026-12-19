"""Office formats via headless LibreOffice (MPL 2.0, run as a separate process).

Hardening: macros are disabled in a dedicated profile, the input is copied to a neutral file name with the *detected*
format's extension (so a misleading extension cannot pick the wrong import filter), and one LibreOffice instance runs
at a time (it cannot share a profile between processes).
"""
from __future__ import annotations

import os
import shutil
import sys
import threading
from pathlib import Path

from ..model import (Capability, ConversionError, EngineStatus, LOSSLESS, LOSSY, Option, Preflight, STRUCTURAL, StepResult)
from ..security import run_subprocess, tail
from ..settings import app_home
from .base import Engine, JobContext

_LOCK = threading.Lock()

# src -> destinations. Loss notes are per destination family.
ROUTES: dict[str, list[str]] = {
    "doc": ["docx", "odt", "pdf"],
    "docx": ["odt", "pdf"],
    "odt": ["docx", "pdf"],
    "rtf": ["docx", "odt", "pdf"],
    "xls": ["xlsx", "ods", "csv"],
    "xlsx": ["ods", "csv"],
    "ods": ["xlsx", "csv"],
    "csv": ["xlsx", "ods"],
    "ppt": ["pptx", "odp", "pdf"],
    "pptx": ["odp", "pdf"],
    "odp": ["pptx", "pdf"],
}
EXT = {"doc": "doc", "docx": "docx", "odt": "odt", "rtf": "rtf", "xls": "xls", "xlsx": "xlsx", "ods": "ods", "csv": "csv",
       "ppt": "ppt", "pptx": "pptx", "odp": "odp", "pdf": "pdf"}

MACRO_OFF = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
"""


def find_soffice() -> str:
    from ..paths import find_tool
    for name in ("soffice", "libreoffice"):
        p = find_tool(name, "SWITCHYARD_SOFFICE" if name == "soffice" else None)
        if p:
            return p
    candidates = []
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            candidates.append(Path(base) / "LibreOffice" / "program" / "soffice.exe")
    elif sys.platform == "darwin":
        candidates.append(Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"))
    for c in candidates:
        if c.exists():
            return str(c)
    return ""


class LibreOfficeEngine(Engine):
    name = "libreoffice"
    display_name = "LibreOffice (Office files)"
    license = "MPL 2.0 (run as a separate process)"
    soffice = ""

    def probe(self) -> EngineStatus:
        self.soffice = find_soffice()
        if not self.soffice:
            return EngineStatus(False, detail="LibreOffice not found (install it or set SWITCHYARD_SOFFICE to soffice[.exe])")
        import subprocess
        try:
            out = subprocess.run([self.soffice, "--version"], capture_output=True, text=True, timeout=60).stdout.strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            return EngineStatus(False, detail=f"LibreOffice could not be started: {e}", path=self.soffice)
        return EngineStatus(True, version=out.replace("LibreOffice", "").strip().split(" ")[0], path=self.soffice, detail=out)

    def capabilities(self) -> list[Capability]:
        caps = []
        for s, dsts in ROUTES.items():
            for d in dsts:
                loss, notes = self._class(s, d)
                caps.append(Capability("libreoffice", s, d, loss, 20, notes, self._options(s, d)))
        return caps

    @staticmethod
    def _class(s: str, d: str):
        if d == "pdf":
            return STRUCTURAL, ("The result is a fixed-layout PDF: it is no longer editable as a document.",)
        if d == "csv":
            return LOSSY, ("Only the first sheet is exported. Formulas become their values; formatting, charts and other sheets are lost.",)
        if s == "csv":
            return STRUCTURAL, ("CSV has no types: numbers and dates are guessed on import.",)
        return STRUCTURAL, ("Layout, fonts and some advanced features can change between office formats.",)

    @staticmethod
    def _options(s: str, d: str) -> tuple[Option, ...]:
        if s == "csv":
            return (Option("delimiter", "CSV delimiter", "choice", ",", choices=((",", "Comma"), (";", "Semicolon"), ("\t", "Tab"))),)
        return ()

    def preflight(self, cap, src, options):
        self.merge_options(cap, options)
        loss, notes = self._class(cap.src, cap.dst)
        warns = []
        if cap.src in ("doc", "xls", "ppt"):
            warns.append("Legacy binary format: some formatting may not survive the import.")
        return Preflight(loss=loss, warnings=warns, notes=list(notes))

    def _profile(self) -> Path:
        prof = app_home() / "lo-profile"
        user = prof / "user"
        user.mkdir(parents=True, exist_ok=True)
        xcu = user / "registrymodifications.xcu"
        if not xcu.exists():
            xcu.write_text(MACRO_OFF, encoding="utf-8")
        return prof

    def run_lo(self, local: Path, target: str, outdir: Path, ctx: JobContext, infilter: str | None = None, out_ext: str = "") -> Path:
        """Run one LibreOffice conversion. `local` must already have the right extension. Returns the produced file."""
        profile = self._profile()
        cmd = [self.soffice, f"-env:UserInstallation={profile.resolve().as_uri()}", "--headless", "--norestore", "--nolockcheck",
               "--nodefault", "--nologo", "--invisible"]
        if infilter:
            cmd.append(f"--infilter={infilter}")
        cmd += ["--convert-to", target, "--outdir", str(outdir), str(local)]
        ctx.progress(0.1, "Waiting for LibreOffice")
        with _LOCK:
            ctx.check_cancel()
            ctx.progress(0.2, "Converting with LibreOffice")
            rc, out, err = run_subprocess(cmd, timeout=ctx.timeout, cancel=ctx.cancel, cwd=local.parent, label="LibreOffice")
        produced = outdir / f"{local.stem}.{out_ext or target.split(':')[0]}"
        if not produced.exists() or produced.stat().st_size == 0:
            raise ConversionError("LibreOffice could not convert this file: " + (tail(err or out, 400) or f"exit code {rc}"))
        return produced

    def convert(self, cap, src, dst, options, ctx: JobContext) -> StepResult:
        opts = self.merge_options(cap, options)
        work = Path(ctx.workdir) / f"lo-{cap.src}-{cap.dst}"
        work.mkdir(exist_ok=True)
        local = work / f"input.{EXT[cap.src]}"
        shutil.copyfile(src, local)
        outdir = work / "out"
        outdir.mkdir(exist_ok=True)
        infilter = None
        if cap.src == "csv":
            sep = {",": "44", ";": "59", "\t": "9"}[opts["delimiter"]]
            infilter = f"Text - txt - csv (StarCalc):{sep},34,76,1"
        target = "csv:Text - txt - csv (StarCalc):44,34,76,1" if cap.dst == "csv" else cap.dst
        produced = self.run_lo(local, target, outdir, ctx, infilter, EXT[cap.dst])
        shutil.move(str(produced), str(dst))
        ctx.progress(1.0, "Done")
        warns, lost = [], []
        if cap.dst == "csv":
            warns.append("Only the first sheet was exported; formulas were replaced by their values.")
            lost += ["other sheets", "formulas", "formatting"]
        if cap.dst == "pdf":
            lost.append("editable structure")
        return StepResult(str(dst), warns, lost, {})
