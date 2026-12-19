"""Route self-test.

A route is only called *verified* when it has really converted a fixture file on THIS machine with THESE tool versions
and the output passed verification. Fixtures are generated on the fly (nothing binary is shipped).
"""
from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable

from .engines.base import JobContext
from .engines.builtin_engine import Cue, write_ass, write_srt, write_vtt
from .engines.ffmpeg_engine import AUDIO, VIDEO
from .engines.pillow_engine import SPECS
from .model import Route, UCError
from .security import run_subprocess

log = logging.getLogger("switchyard.selftest")

SAMPLE_CUES = [Cue(1.0, 2.5, "Hello <i>world</i>"), Cue(3.0, 4.25, "Second line\nwith a break"), Cue(61.5, 63.0, "Over a minute & more")]
SAMPLE_MD = "# Title\n\nSome **bold** text, a [link](https://example.com) and a list:\n\n- one\n- two\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"
SAMPLE_HTML = "<!doctype html><html><head><title>t</title></head><body><h1>Heading</h1><p>Paragraph <b>bold</b>.</p><ul><li>x</li></ul></body></html>"
SAMPLE_TEX = "\\documentclass{article}\\begin{document}\\section{Intro}Hello \\textbf{world}.\\end{document}\n"
SAMPLE_CSV = "name,qty,note\nwidget,3,\"has, comma\"\ngadget,5,plain\n"
FODT = ('<?xml version="1.0" encoding="UTF-8"?><office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" office:version="1.2" '
        'office:mimetype="application/vnd.oasis.opendocument.text"><office:body><office:text>'
        '<text:h text:outline-level="1">Self-test document</text:h><text:p>Hello from Switchyard.</text:p></office:text></office:body></office:document>')
FODS = ('<?xml version="1.0" encoding="UTF-8"?><office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'office:version="1.2" office:mimetype="application/vnd.oasis.opendocument.spreadsheet"><office:body><office:spreadsheet>'
        '<table:table table:name="Sheet1"><table:table-row><table:table-cell office:value-type="string"><text:p>name</text:p></table:table-cell>'
        '<table:table-cell office:value-type="string"><text:p>qty</text:p></table:table-cell></table:table-row>'
        '<table:table-row><table:table-cell office:value-type="string"><text:p>widget</text:p></table:table-cell>'
        '<table:table-cell office:value-type="float" office:value="3"><text:p>3</text:p></table:table-cell></table:table-row>'
        '</table:table></office:spreadsheet></office:body></office:document>')
FODP = ('<?xml version="1.0" encoding="UTF-8"?><office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" office:version="1.2" '
        'office:mimetype="application/vnd.oasis.opendocument.presentation"><office:body><office:presentation>'
        '<draw:page draw:name="Slide 1"><draw:frame svg:width="20cm" svg:height="3cm" svg:x="2cm" svg:y="2cm"><draw:text-box>'
        '<text:p>Self-test slide</text:p></draw:text-box></draw:frame></draw:page></office:presentation></office:body></office:document>')


class FixtureFactory:
    """Creates one small valid file per source format. Returns None when the needed tool is missing."""

    def __init__(self, svc, workdir: Path):
        self.svc, self.dir = svc, workdir
        self.cache: dict[str, Path | None] = {}
        self.ctx = JobContext(workdir, threading.Event(), lambda f, m: None, svc.settings, svc.registry, 180)

    def get(self, fid: str) -> Path | None:
        if fid not in self.cache:
            try:
                self.cache[fid] = self._make(fid)
            except Exception as e:  # a failed fixture means "untested", not a crash
                log.warning("fixture for %s failed: %s", fid, e)
                self.cache[fid] = None
        return self.cache[fid]

    def get_for(self, cap) -> Path | None:
        """Fixture for a capability; WOFF -> OTF needs a font that really has CFF outlines inside."""
        if cap.engine == "fonttools" and cap.src in ("woff", "woff2") and cap.dst == "otf":
            key = f"{cap.src}-cff"
            if key not in self.cache:
                self.cache[key] = None
                otf = self.get("otf")
                if otf:
                    from fontTools.ttLib import TTFont
                    out = self.dir / f"fixture-cff.{cap.src}"
                    f = TTFont(otf); f.flavor = cap.src; f.save(out)
                    self.cache[key] = out
            return self.cache[key]
        return self.get(cap.src)

    def path(self, fid: str) -> Path:
        ext = self.svc.registry.get(fid).primary_ext or "bin"
        return self.dir / f"fixture-{fid}.{ext}"

    def _make(self, fid: str) -> Path | None:
        p = self.path(fid)
        eng = self.svc.engines.engines
        if fid in SPECS and eng["pillow"].status.available:
            return self._image(fid, p)
        if fid in AUDIO and eng["ffmpeg"].status.available:
            return self._ffmpeg(p, ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1"], AUDIO[fid].mux,
                                [eng["ffmpeg"]._first(AUDIO[fid].encoders)], audio=True)
        if fid in VIDEO and eng["ffmpeg"].status.available:
            f = VIDEO[fid]
            return self._ffmpeg(p, ["-f", "lavfi", "-i", "testsrc=size=160x120:rate=15:duration=1", "-f", "lavfi", "-i", "sine=duration=1"],
                                f.mux, [eng["ffmpeg"]._first(f.vencoders), eng["ffmpeg"]._first(f.aencoders)], audio=False)
        if fid == "srt":
            p.write_text(write_srt(SAMPLE_CUES), encoding="utf-8"); return p
        if fid == "vtt":
            p.write_text(write_vtt(SAMPLE_CUES), encoding="utf-8"); return p
        if fid == "ass":
            p.write_text(write_ass(SAMPLE_CUES), encoding="utf-8"); return p
        if fid == "csv":
            p.write_text(SAMPLE_CSV, encoding="utf-8"); return p
        if fid == "tsv":
            p.write_text("name\tqty\nwidget\t3\ngadget\t5\n", encoding="utf-8"); return p
        if fid == "markdown":
            p.write_text(SAMPLE_MD, encoding="utf-8"); return p
        if fid == "html":
            p.write_text(SAMPLE_HTML, encoding="utf-8"); return p
        if fid == "tex":
            p.write_text(SAMPLE_TEX, encoding="utf-8"); return p
        if fid in ("zip", "tar", "targz", "tarbz2", "tarxz"):
            return self._archive(fid, p)
        if fid in ("gz", "bz2", "xz"):
            import bz2, gzip, lzma
            op = {"gz": gzip.open, "bz2": bz2.open, "xz": lzma.open}[fid]
            with op(p, "wb") as f:
                f.write(b"hello archive stream\n" * 500)
            return p
        if fid in ("odt", "docx", "doc", "rtf", "ods", "xlsx", "xls", "odp", "pptx", "ppt") and eng["libreoffice"].status.available:
            return self._office(fid, p)
        if fid in ("epub", "docx", "odt", "rtf") and eng["pandoc"].status.available:
            return self._pandoc(fid, p)
        if fid in ("ttf", "otf", "woff", "woff2"):
            return self._font(fid, p)
        return None

    # -- builders
    def _image(self, fid: str, p: Path) -> Path:
        from PIL import Image, ImageDraw
        w, h = 64, 48
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        for x in range(w):
            d.line([(x, 0), (x, h)], fill=(int(255 * x / w), 80, 200 - int(150 * x / w), 255))
        d.ellipse([4, 4, 20, 20], fill=(255, 255, 0, 255))
        d.rectangle([w - 20, h - 20, w - 2, h - 2], fill=(0, 0, 0, 0))    # transparent hole
        spec = SPECS[fid]
        if not spec.alpha:
            bg = Image.new("RGB", im.size, (255, 255, 255)); bg.paste(im, mask=im.getchannel("A")); im = bg
        if fid == "ico":
            im = im.resize((64, 64))
        im.save(p, format=spec.pil)
        return p

    def _ffmpeg(self, p: Path, inputs: list[str], mux: str, encoders: list[str], audio: bool) -> Path:
        ff = self.svc.engines.engines["ffmpeg"].ffmpeg
        cmd = [ff, "-nostdin", "-loglevel", "error", "-y", *inputs]
        if audio:
            cmd += ["-c:a", encoders[0]]
        else:
            cmd += ["-c:v", encoders[0], "-c:a", encoders[1], "-shortest"]
        cmd += ["-f", mux, str(p)]
        rc, out, err = run_subprocess(cmd, timeout=120, label="fixture")
        if rc != 0 or not p.exists():
            raise UCError(err[-200:])
        return p

    def _archive(self, fid: str, p: Path) -> Path:
        files = {"a.txt": b"alpha\n" * 100, "dir/b.bin": bytes(range(256)) * 10, "dir/sub/c.txt": b"nested"}
        if fid == "zip":
            with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(zipfile.ZipInfo("dir/"), b"")
                for n, d in files.items():
                    z.writestr(n, d)
        else:
            mode = {"tar": "w", "targz": "w:gz", "tarbz2": "w:bz2", "tarxz": "w:xz"}[fid]
            with tarfile.open(p, mode) as t:
                di = tarfile.TarInfo("dir"); di.type = tarfile.DIRTYPE; di.mode = 0o755; t.addfile(di)
                for n, d in files.items():
                    ti = tarfile.TarInfo(n); ti.size = len(d); ti.mode = 0o644; ti.mtime = 1_700_000_000
                    t.addfile(ti, io.BytesIO(d))
        return p

    def _office(self, fid: str, p: Path) -> Path:
        eng = self.svc.engines.engines["libreoffice"]
        flat = {"odt": ("fodt", FODT), "docx": ("fodt", FODT), "doc": ("fodt", FODT), "rtf": ("fodt", FODT),
                "ods": ("fods", FODS), "xlsx": ("fods", FODS), "xls": ("fods", FODS),
                "odp": ("fodp", FODP), "pptx": ("fodp", FODP), "ppt": ("fodp", FODP)}[fid]
        work = self.dir / f"mk-{fid}"
        work.mkdir(exist_ok=True)
        src = work / f"seed.{flat[0]}"
        src.write_text(flat[1], encoding="utf-8")
        out = work / "out"
        out.mkdir(exist_ok=True)
        produced = eng.run_lo(src, fid, out, self.ctx, None, fid)
        shutil.copyfile(produced, p)
        return p

    def _pandoc(self, fid: str, p: Path) -> Path:
        eng = self.svc.engines.engines["pandoc"]
        writer = {"epub": "epub3", "docx": "docx", "odt": "odt", "rtf": "rtf"}[fid]
        md = self.dir / "seed.md"
        md.write_text(SAMPLE_MD, encoding="utf-8")
        sb = ["--sandbox"] if eng.status.features.get("sandbox_binary") else []
        rc, out, err = run_subprocess([eng.exe, *sb, "-f", "markdown", "-t", writer, "-o", str(p), str(md)], timeout=60, label="fixture")
        if rc != 0 or not p.exists():
            raise UCError(err[-200:])
        return p

    def _font(self, fid: str, p: Path) -> Path | None:
        try:
            from fontTools.fontBuilder import FontBuilder
            from fontTools.pens.ttGlyphPen import TTGlyphPen
            from fontTools.pens.t2CharStringPen import T2CharStringPen
        except ImportError:
            return None
        if fid == "woff2" and not self.svc.engines.engines["fonttools"].status.features.get("brotli"):
            return None
        is_tt = fid in ("ttf", "woff", "woff2")
        # woff/woff2 fixtures hold TrueType outlines; a CFF font is covered by the otf fixture
        fb = FontBuilder(1000, isTTF=is_tt)
        names = [".notdef", "A"]
        fb.setupGlyphOrder(names)
        fb.setupCharacterMap({65: "A"})
        if is_tt:
            def box():
                pen = TTGlyphPen(None); pen.moveTo((100, 0)); pen.lineTo((100, 700)); pen.lineTo((500, 700)); pen.lineTo((500, 0)); pen.closePath()
                return pen.glyph()
            fb.setupGlyf({n: box() for n in names})
        else:
            def box():
                pen = T2CharStringPen(600, None); pen.moveTo((100, 0)); pen.lineTo((100, 700)); pen.lineTo((500, 700)); pen.lineTo((500, 0)); pen.closePath()
                return pen.getCharString()
            fb.setupCFF("UcvTest", {"FullName": "UcvTest"}, {n: box() for n in names}, {})
        fb.setupHorizontalMetrics({n: (600, 100) for n in names})
        fb.setupHorizontalHeader(ascent=800, descent=-200)
        fb.setupNameTable({"familyName": "UcvTest", "styleName": "Regular"})
        fb.setupOS2(sTypoAscender=800, usWinAscent=800, usWinDescent=200)
        fb.setupPost()
        if fid in ("woff", "woff2"):
            fb.font.flavor = fid
        fb.save(str(p))
        return p


def run_selftest(svc, only_engines: set[str] | None = None, progress: Callable[[int, int, str], None] | None = None,
                 caps=None) -> dict:
    """Run every available capability once. Returns {route key: {ok, ms, error}} and stores it as the verified record."""
    caps = [c for c in (caps or svc.caps) if not only_engines or c.engine in only_engines]
    results: dict = {}
    tmp = Path(tempfile.mkdtemp(prefix="switchyard-selftest-"))
    out_dir = tmp / "out"
    try:
        factory = FixtureFactory(svc, tmp)
        total = len(caps)
        for i, cap in enumerate(sorted(caps, key=lambda c: (c.engine, c.src, c.dst)), 1):
            if progress:
                progress(i, total, cap.key)
            src = factory.get_for(cap)
            t0 = time.time()
            if src is None:
                results[cap.key] = {"ok": None, "ms": 0, "error": "no fixture available for this source format"}
                continue
            try:
                res = svc.convert(src, cap.src, cap.dst, {}, str(out_dir), None, None, None, Route([cap]), False)
                results[cap.key] = {"ok": bool(res["ok"]), "ms": int((time.time() - t0) * 1000), "error": ""}
            except UCError as e:
                results[cap.key] = {"ok": False, "ms": int((time.time() - t0) * 1000), "error": str(e)[:400]}
            except Exception as e:
                results[cap.key] = {"ok": False, "ms": int((time.time() - t0) * 1000), "error": f"internal error: {e}"[:400]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # merge with earlier results when only a subset ran; keep only entries with a definite pass/fail
    merged = dict(svc.verified.data["routes"]) if (only_engines and svc.verified.data.get("fingerprint") == svc.verified.fingerprint) else {}
    merged.update({k: v for k, v in results.items() if v["ok"] is not None})
    svc.verified.save(merged)
    return results
