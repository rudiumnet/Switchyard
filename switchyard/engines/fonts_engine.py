"""Fonts via fontTools (MIT). Only *wrapper* conversions are offered: TTF/OTF <-> WOFF/WOFF2.

These are lossless because the font tables are unchanged. Converting outlines (TrueType <-> CFF) is a different,
lossy problem and is deliberately not offered in v0.1.
"""
from __future__ import annotations

from pathlib import Path

from ..model import Capability, ConversionError, EngineStatus, Finding, LOSSLESS, Preflight, StepResult
from .base import Engine, JobContext

FLAVOR = {"ttf": None, "otf": None, "woff": "woff", "woff2": "woff2"}


class FontsEngine(Engine):
    name = "fonttools"
    display_name = "fontTools (fonts)"
    license = "MIT"

    def probe(self) -> EngineStatus:
        try:
            import fontTools
        except ImportError:
            return EngineStatus(False, detail="fontTools is not installed (pip install fonttools)")
        try:
            import brotli  # noqa: F401
            br = True
        except ImportError:
            try:
                import brotlicffi  # noqa: F401
                br = True
            except ImportError:
                br = False
        return EngineStatus(True, version=fontTools.version, detail="WOFF2 " + ("enabled" if br else "disabled (pip install brotli)"),
                            features={"brotli": br})

    def _ids(self):
        ids = ["ttf", "otf", "woff"]
        if self.status.features.get("brotli"):
            ids.append("woff2")
        return ids

    def capabilities(self):
        ids = self._ids()
        caps = []
        for s in ids:
            for d in ids:
                if s == d or (s in ("ttf", "otf") and d in ("ttf", "otf")):
                    continue
                caps.append(Capability("fonttools", s, d, LOSSLESS, 5, ("Only the wrapper changes; all font tables are kept.",)))
        return caps

    @staticmethod
    def _outline(path: Path) -> str:
        from fontTools.ttLib import TTFont
        with TTFont(path, lazy=True) as f:
            return "ttf" if "glyf" in f else ("otf" if "CFF " in f or "CFF2" in f else "unknown")

    def applicable(self, cap, src, details):
        # a WOFF holds either TrueType or CFF outlines; the .ttf/.otf target must match what is inside
        if cap.src in ("woff", "woff2") and cap.dst in ("ttf", "otf"):
            try:
                kind = self._outline(src)
            except Exception:
                return "The font file could not be read."
            if kind != cap.dst:
                return (f"This font has {'TrueType' if kind == 'ttf' else 'CFF'} outlines; "
                        f"use {kind.upper()} (changing outline type is not supported in v0.1).")
        return None

    def preflight(self, cap, src, options):
        self.merge_options(cap, options)
        warns = []
        try:
            from fontTools.ttLib import TTFont
            with TTFont(src, lazy=True) as f:
                fs = f["OS/2"].fsType if "OS/2" in f else 0
            if fs & 0x0002:
                warns.append("This font's licence flags forbid embedding (OS/2 fsType = restricted). Check you may convert and redistribute it.")
        except Exception:
            pass
        return Preflight(loss=LOSSLESS, warnings=warns, notes=list(cap.notes))

    def convert(self, cap, src, dst, options, ctx: JobContext) -> StepResult:
        from fontTools.ttLib import TTFont, TTLibError
        self.merge_options(cap, options)
        try:
            font = TTFont(src)
            font.flavor = FLAVOR[cap.dst]
            font.save(dst)
        except (TTLibError, OSError, KeyError, AssertionError) as e:
            raise ConversionError(f"The font could not be converted: {e}")
        return StepResult(str(dst), [], [], {"glyphs": len(font.getGlyphOrder())})

    def verify(self, cap, src, dst, ctx):
        from fontTools.ttLib import TTFont
        try:
            with TTFont(src) as a, TTFont(dst) as b:
                if sorted(a.keys()) != sorted(b.keys()):
                    return [Finding("fail", "Font tables differ between input and output.")]
                if a.getGlyphOrder() != b.getGlyphOrder():
                    return [Finding("fail", "Glyph order differs between input and output.")]
                return [Finding("ok", f"All {len(a.keys())} font tables and {len(a.getGlyphOrder())} glyphs are present.")]
        except Exception as e:
            return [Finding("fail", f"Could not verify font: {e}")]
