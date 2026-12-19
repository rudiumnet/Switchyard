"""Format detection.

Layers, strongest first:
  1. signatures (magic bytes) and fixed-layout headers
  2. container inspection (ZIP members, OLE2 streams, ISO-BMFF brands, RIFF type, Ogg codec, EBML doctype)
  3. content sniffing for text formats (subtitles, CSV/TSV, HTML, SVG ...)
  4. the file extension - only a hint; it can raise confidence but never overrides stronger evidence.

A format is reported as *confident* only at >= 0.8. Below that the UI must ask the user.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path

from .model import Detection
from .registry import Registry, load_registry

HEAD = 64 * 1024

# Formats the detector can identify from content (signature, container or text sniffing). Kept explicit so the
# Format Explorer can honestly say "recognized"; tests check every id here really is detected.
RECOGNIZED_IDS = {
    "png", "jpg", "gif", "bmp", "tiff", "raw", "ico", "qoi", "dds", "exr", "hdr", "psd", "psb", "xcf", "jpeg2000", "jpegxl", "pnm", "tga",
    "avif", "heic", "heif", "webp", "pdf", "eps", "djvu", "chm", "rtf", "gz", "bz2", "xz", "7z", "rar", "zstd", "cab", "wim", "arj", "ace",
    "tar", "targz", "tarbz2", "tarxz", "zip", "iso", "flac", "ogg", "opus", "ogv", "midi", "au", "caf", "aiff", "wv", "ape", "mpc", "amr",
    "dsd", "ac3", "dts", "mp3", "aac", "wav", "avi", "flv", "wmv", "wma", "mxf", "rm", "mpeg", "webm", "mkv", "av1", "mp4", "mov", "3gp", "ts",
    "woff", "woff2", "otf", "ttc", "otc", "ttf", "pfb", "pfa", "bdf", "eot", "docx", "docm", "xlsx", "xlsm", "xlsb", "pptx", "pptm", "ppsx",
    "odt", "ods", "odp", "epub", "kra", "xps", "numbers", "keynote", "doc", "xls", "ppt", "vtt", "ass", "ssa", "srt", "scc", "lrc", "fb2",
    "ttml", "svg", "html", "tex", "dxf", "csv", "tsv", "markdown", "txt",
}
Hit = tuple[str, float, str, str]  # (format id, confidence, method, evidence)


def _is_texty(b: bytes) -> bool:
    if not b or b"\x00" in b[:8192]:
        return False
    sample = b[:8192]
    bad = sum(1 for c in sample if c < 9 or (13 < c < 32 and c != 27))
    return bad / len(sample) < 0.02


def _decode(b: bytes) -> tuple[str, str]:
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if b.startswith(bom):
            return b.decode(enc, errors="replace"), enc
    try:
        return b.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        try:
            return b[: len(b) - 3].decode("utf-8"), "utf-8"   # head cut mid-character
        except UnicodeDecodeError:
            return b.decode("cp1252", errors="replace"), "cp1252"


def _mpeg_audio_sync(b: bytes) -> str | None:
    """'mp3' / 'aac' for a frame header at the start of b, else None."""
    if len(b) >= 4 and b[0] == 0xFF and (b[1] & 0xF0) == 0xF0:
        layer = (b[1] >> 1) & 3
        if layer == 0:
            return "aac"
        if (b[1] & 0x18) != 0x08 and layer != 0 and (b[2] >> 4) != 0xF and (b[2] >> 2 & 3) != 3:
            return "mp3"
    return None


def _scan_ole(path: Path) -> list[str]:
    """Which well-known OLE2 stream names does the file contain (UTF-16LE in the directory)?"""
    needles = {"WordDocument": "doc", "Workbook": "xls", "Book": "xls", "PowerPoint Document": "ppt"}
    found = []
    try:
        with open(path, "rb") as f:
            data = f.read(24 * 1024 * 1024)
    except OSError:
        return found
    for name, fid in needles.items():
        if name.encode("utf-16-le") in data and fid not in found:
            found.append(fid)
    return found


class Detector:
    def __init__(self, registry: Registry | None = None):
        self.reg = registry or load_registry()

    # ------------------------------------------------------------------ public
    def detect(self, path: str | Path) -> Detection:
        p = Path(path)
        size = p.stat().st_size
        with open(p, "rb") as f:
            head = f.read(HEAD)
            tail = b""
            if size > 64:
                f.seek(max(0, size - 64))
                tail = f.read(64)
        hits: list[Hit] = []
        hits += self._signatures(head, tail, size, p)
        hits += self._containers(head, size, p, hits)
        if not hits or max(h[1] for h in hits) < 0.9:
            hits += self._text(head, p)
        ext_hits = self.reg.match_extension(p.name)
        return self._reconcile(hits, ext_hits, p)

    # ------------------------------------------------------------ signatures
    def _signatures(self, h: bytes, tail: bytes, size: int, p: Path) -> list[Hit]:
        out: list[Hit] = []

        def add(fid, conf, ev, method="signature"):
            out.append((fid, conf, method, ev))

        if h.startswith(b"\x89PNG\r\n\x1a\n"): add("png", 0.99, "PNG signature")
        elif h.startswith(b"\xff\xd8\xff"): add("jpg", 0.99, "JPEG SOI marker")
        elif h[:6] in (b"GIF87a", b"GIF89a"): add("gif", 0.99, "GIF header")
        elif h.startswith(b"BM") and len(h) > 14 and h[6:10] == b"\0\0\0\0": add("bmp", 0.9, "BMP header")
        elif h[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
            if h[8:10] == b"CR" and h[:2] == b"II": add("raw", 0.95, "Canon CR2 (TIFF-based)")
            elif p.suffix.lower().lstrip(".") in self.reg.get("raw").extensions: add("raw", 0.85, "TIFF-based camera raw (by extension)")
            else: add("tiff", 0.98, "TIFF header")
        elif h[:4] == b"\x00\x00\x01\x00" and len(h) >= 6 and 0 < int.from_bytes(h[4:6], "little") < 256: add("ico", 0.9, "ICO directory")
        elif h[:4] == b"qoif": add("qoi", 0.99, "QOI magic")
        elif h[:4] == b"DDS ": add("dds", 0.99, "DDS magic")
        elif h[:4] == b"v/1\x01": add("exr", 0.99, "OpenEXR magic")
        elif h.startswith(b"#?RADIANCE") or h.startswith(b"#?RGBE"): add("hdr", 0.98, "Radiance header")
        elif h[:4] == b"8BPS": add("psb" if h[4:6] == b"\x00\x02" else "psd", 0.99, "Photoshop signature")
        elif h.startswith(b"gimp xcf"): add("xcf", 0.99, "GIMP XCF magic")
        elif h[:4] == b"\x00\x00\x00\x0c" and h[4:8] == b"jP  ": add("jpeg2000", 0.99, "JP2 signature box")
        elif h[:2] == b"\xff\x4f": add("jpeg2000", 0.9, "JPEG 2000 codestream")
        elif h[:2] == b"\xff\x0a" or h[:12] == b"\x00\x00\x00\x0cJXL \r\n\x87\n": add("jpegxl", 0.97, "JPEG XL signature")
        elif re.match(rb"P[1-7]\s", h[:3]): add("pnm", 0.8, "Netpbm magic")
        elif h[:5] == b"%PDF-": add("pdf", 0.99, "PDF header")
        elif h[:4] == b"\xc5\xd0\xd3\xc6" or h[:11] == b"%!PS-Adobe-" and b"EPSF" in h[:64]: add("eps", 0.95, "EPS header")
        elif h[:4] == b"AT&T": add("djvu", 0.97, "DjVu magic")
        elif h[:4] == b"ITSF": add("chm", 0.99, "CHM header")
        elif h.startswith(b"{\\rtf"): add("rtf", 0.99, "RTF header")
        # --- archives / compressors
        elif h[:2] == b"\x1f\x8b": add("gz", 0.97, "gzip magic")
        elif h[:3] == b"BZh": add("bz2", 0.9, "bzip2 magic")
        elif h[:6] == b"\xfd7zXZ\x00": add("xz", 0.99, "xz magic")
        elif h[:6] == b"7z\xbc\xaf\x27\x1c": add("7z", 0.99, "7z signature")
        elif h[:4] == b"Rar!": add("rar", 0.99, "RAR signature")
        elif h[:4] == b"\x28\xb5\x2f\xfd": add("zstd", 0.97, "Zstandard magic")
        elif h[:4] == b"MSCF": add("cab", 0.99, "CAB header")
        elif h[:8] == b"MSWIM\x00\x00\x00": add("wim", 0.99, "WIM header")
        elif h[:2] == b"\x60\xea": add("arj", 0.85, "ARJ header")
        elif h[7:14] == b"**ACE**": add("ace", 0.99, "ACE signature")
        elif len(h) > 262 and h[257:262] == b"ustar": add("tar", 0.97, "tar 'ustar' header")
        # --- audio
        elif h[:4] == b"fLaC": add("flac", 0.99, "FLAC magic")
        elif h[:4] == b"OggS": out.append(self._ogg(h))
        elif h[:4] == b"MThd": add("midi", 0.99, "MIDI header")
        elif h[:4] == b".snd": add("au", 0.97, "Sun/NeXT audio magic")
        elif h[:4] == b"caff": add("caf", 0.99, "CAF magic")
        elif h[:4] == b"FORM" and h[8:12] in (b"AIFF", b"AIFC"): add("aiff", 0.99, "AIFF FORM")
        elif h[:4] == b"wvpk": add("wv", 0.99, "WavPack magic")
        elif h[:4] == b"MAC ": add("ape", 0.97, "Monkey's Audio magic")
        elif h[:4] == b"MPCK" or h[:3] == b"MP+": add("mpc", 0.97, "Musepack magic")
        elif h[:5] == b"#!AMR": add("amr", 0.99, "AMR header")
        elif h[:4] == b"DSD ": add("dsd", 0.99, "DSF header")
        elif h[:4] == b"FRM8": add("dsd", 0.95, "DFF header")
        elif h[:2] == b"\x0b\x77": add("ac3", 0.9, "AC-3 sync word")
        elif h[:4] in (b"\x7f\xfe\x80\x01", b"\xfe\x7f\x01\x80"): add("dts", 0.95, "DTS sync word")
        elif h[:3] == b"ID3": out.append(self._id3(h, p))
        elif _mpeg_audio_sync(h):
            fid = _mpeg_audio_sync(h)
            add(fid, 0.6, "MPEG audio frame sync (weak; many files start this way)", "signature")
        # --- video / containers
        elif h[:4] == b"RIFF" and h[8:12] == b"WAVE": add("wav", 0.99, "RIFF/WAVE")
        elif h[:4] == b"RIFF" and h[8:12] == b"AVI ": add("avi", 0.99, "RIFF/AVI")
        elif h[:4] == b"RIFF" and h[8:12] == b"WEBP": add("webp", 0.99, "RIFF/WEBP")
        elif h[:4] == b"FLV\x01": add("flv", 0.99, "FLV header")
        elif h[:16] == bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c"):
            add("wmv", 0.9, "ASF header GUID (WMV/WMA)")
            add("wma", 0.88, "ASF header GUID (WMV/WMA)")
        elif h[:4] == b"\x06\x0e\x2b\x34": add("mxf", 0.97, "MXF partition key")
        elif h[:4] == b".RMF": add("rm", 0.97, "RealMedia header")
        elif h[:4] == b"\x00\x00\x01\xba": add("mpeg", 0.9, "MPEG program stream pack header")
        elif h[:4] == b"\x1a\x45\xdf\xa3": add("webm" if b"webm" in h[:64] else "mkv", 0.97, "EBML header (Matroska/WebM)")
        elif h[:4] in (b"DKIF",): add("av1", 0.7, "IVF header (AV1/VP8/VP9)")
        elif len(h) > 8 and h[4:8] == b"ftyp": out.append(self._ftyp(h))
        elif self._is_ts(h): add("ts", 0.9, "MPEG-TS sync bytes every 188 bytes")
        # --- fonts
        elif h[:4] == b"wOFF": add("woff", 0.99, "WOFF magic")
        elif h[:4] == b"wOF2": add("woff2", 0.99, "WOFF2 magic")
        elif h[:4] == b"OTTO": add("otf", 0.95, "OpenType/CFF header")
        elif h[:4] == b"ttcf": add("otc" if p.suffix.lower() == ".otc" else "ttc", 0.95, "font collection header")
        elif h[:4] in (b"\x00\x01\x00\x00", b"true"): add("ttf", 0.9, "TrueType header")
        elif h[:2] == b"\x80\x01": add("pfb", 0.9, "PFB segment header")
        elif h[:14] in (b"%!PS-AdobeFont", b"%!FontType1-1.") or h[:11] == b"%!FontType1": add("pfa", 0.9, "Type 1 ASCII header")
        elif h[:10] == b"STARTFONT ": add("bdf", 0.99, "BDF header")
        elif len(h) > 36 and h[34:36] == b"LP": add("eot", 0.85, "EOT 'LP' magic")
        # --- fixed offsets elsewhere
        if size > 0x8006:  # ISO 9660 volume descriptor lives at 0x8001, beyond the head buffer
            try:
                with open(p, "rb") as f:
                    f.seek(0x8001)
                    if f.read(5) == b"CD001": add("iso", 0.95, "ISO 9660 volume descriptor")
            except OSError:
                pass
        if len(tail) >= 18 and b"TRUEVISION-XFILE" in tail: add("tga", 0.95, "TGA 2.0 footer")
        elif p.suffix.lower() == ".tga" and len(h) >= 18 and h[1] in (0, 1) and h[2] in (1, 2, 3, 9, 10, 11) and h[16] in (8, 15, 16, 24, 32):
            add("tga", 0.6, "plausible TGA header (no magic bytes exist)", "content")
        return out

    @staticmethod
    def _is_ts(h: bytes) -> bool:
        if len(h) >= 188 * 4 and all(h[i * 188] == 0x47 for i in range(4)):
            return True
        return len(h) >= 192 * 4 + 4 and all(h[4 + i * 192] == 0x47 for i in range(4))

    @staticmethod
    def _ogg(h: bytes) -> Hit:
        page = h[:400]
        if b"OpusHead" in page: return ("opus", 0.98, "signature", "Ogg page with OpusHead")
        if b"\x80theora" in page or b"\x01video" in page: return ("ogv", 0.98, "signature", "Ogg page with Theora")
        if b"\x01vorbis" in page: return ("ogg", 0.98, "signature", "Ogg page with Vorbis")
        if b"\x7fFLAC" in page: return ("ogg", 0.9, "signature", "Ogg page with FLAC")
        return ("ogg", 0.9, "signature", "Ogg page (codec not recognised)")

    @staticmethod
    def _id3(h: bytes, p: Path) -> Hit:
        # skip the ID3v2 tag, then look at what follows
        if len(h) >= 10:
            size = ((h[6] & 0x7F) << 21) | ((h[7] & 0x7F) << 14) | ((h[8] & 0x7F) << 7) | (h[9] & 0x7F)
            off = 10 + size
            try:
                with open(p, "rb") as f:
                    f.seek(off)
                    nxt = f.read(8)
            except OSError:
                nxt = b""
            if nxt[:4] == b"fLaC": return ("flac", 0.95, "signature", "FLAC after ID3 tag")
            if _mpeg_audio_sync(nxt) == "aac": return ("aac", 0.9, "signature", "ADTS after ID3 tag")
            if _mpeg_audio_sync(nxt) == "mp3": return ("mp3", 0.97, "signature", "MPEG audio after ID3 tag")
            if nxt[:4] == b"RIFF": return ("wav", 0.9, "signature", "RIFF after ID3 tag")
        return ("mp3", 0.7, "signature", "ID3 tag (stream after it not recognised)")

    @staticmethod
    def _ftyp(h: bytes) -> Hit:
        major = h[8:12]
        compat = {h[i:i + 4] for i in range(16, min(len(h), int.from_bytes(h[:4], "big") or 32), 4)}
        brands = {major} | compat
        ev = f"ISO-BMFF ftyp brand {major.decode('latin-1').strip()!r}"
        if brands & {b"avif", b"avis"}: return ("avif", 0.98, "container", ev)
        if brands & {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis"}: return ("heic", 0.97, "container", ev)
        if major in (b"mif1", b"msf1") : return ("heif", 0.9, "container", ev)
        if major == b"crx ": return ("raw", 0.9, "container", ev + " (Canon CR3)")
        if major == b"qt  ": return ("mov", 0.97, "container", ev)
        if major.startswith(b"3g"): return ("3gp", 0.97, "container", ev)
        if major in (b"M4A ", b"M4B ", b"M4P "): return ("mp4", 0.85, "container", ev + " (audio-only MP4)")
        return ("mp4", 0.95, "container", ev)

    # ------------------------------------------------------------ containers
    def _containers(self, h: bytes, size: int, p: Path, hits: list[Hit]) -> list[Hit]:
        out: list[Hit] = []
        if h[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
            out.append(self._zip(p))
        elif h[:8] == bytes.fromhex("d0cf11e0a1b11ae1"):
            found = _scan_ole(p)
            if len(found) == 1:
                out.append((found[0], 0.92, "container", "OLE2 compound file with stream for " + found[0].upper()))
            elif found:
                out.append((found[0], 0.7, "container", f"OLE2 compound file; several office streams {found}"))
        return out

    def _zip(self, p: Path) -> Hit:
        try:
            with zipfile.ZipFile(p) as z:
                names = z.namelist()
                nameset = set(names)
                if "mimetype" in nameset:
                    mt = z.read("mimetype")[:100].decode("ascii", "ignore").strip()
                    m = {"application/vnd.oasis.opendocument.text": "odt", "application/vnd.oasis.opendocument.spreadsheet": "ods",
                         "application/vnd.oasis.opendocument.presentation": "odp", "application/epub+zip": "epub",
                         "application/x-krita": "kra"}
                    if mt in m:
                        return (m[mt], 0.99, "container", f"ZIP with mimetype {mt}")
                if "[Content_Types].xml" in nameset:
                    ct = z.read("[Content_Types].xml")[:200000].decode("utf-8", "ignore")
                    macro = "macroEnabled" in ct or any(n.endswith("vbaProject.bin") for n in names)
                    if "word/document.xml" in nameset or "wordprocessingml" in ct:
                        return ("docm" if macro else "docx", 0.99, "container", "OOXML word/ part" + (" with macros" if macro else ""))
                    if "xl/workbook.bin" in nameset: return ("xlsb", 0.99, "container", "OOXML xl/workbook.bin")
                    if "xl/workbook.xml" in nameset or "spreadsheetml" in ct:
                        return ("xlsm" if macro else "xlsx", 0.99, "container", "OOXML xl/ part" + (" with macros" if macro else ""))
                    if "ppt/presentation.xml" in nameset or "presentationml" in ct:
                        if "slideshow" in ct: return ("ppsx", 0.97, "container", "OOXML slide show content type")
                        return ("pptm" if macro else "pptx", 0.99, "container", "OOXML ppt/ part" + (" with macros" if macro else ""))
                    if any(n.endswith(".fdseq") or "FixedDocument" in n for n in names):
                        return ("xps", 0.97, "container", "XPS fixed document parts")
                if any(n.startswith("Index/") and n.endswith(".iwa") for n in names):
                    return ("numbers" if p.suffix.lower() == ".numbers" else "keynote", 0.7, "container", "iWork .iwa archive (Keynote/Numbers)")
                if any(n.endswith("mergedimage.png") for n in names) and "maindoc.xml" in nameset:
                    return ("kra", 0.95, "container", "Krita maindoc.xml")
                return ("zip", 0.97, "container", "ZIP central directory")
        except (zipfile.BadZipFile, OSError, NotImplementedError):
            return ("zip", 0.5, "signature", "ZIP local header but the archive is damaged or unsupported")

    # -------------------------------------------------------------- text
    def _text(self, h: bytes, p: Path) -> list[Hit]:
        if not _is_texty(h) and not h.startswith((b"\xff\xfe", b"\xfe\xff")):
            return []
        text, enc = _decode(h)
        out: list[Hit] = []
        t = text.lstrip("\ufeff \t\r\n")
        low = t[:2000].lower()

        def add(fid, conf, ev):
            out.append((fid, conf, "content", ev))

        if t.startswith("WEBVTT"): add("vtt", 0.98, "WEBVTT header")
        if re.search(r"^\[script info\]", t[:200], re.I | re.M):
            add("ass" if re.search(r"v4\.00\+|scripttype:\s*v4\.00\+", low) else "ssa", 0.95, "[Script Info] header")
        if re.search(r"^\s*\d+\s*\r?\n\s*\d{1,2}:\d\d:\d\d[,.]\d{1,3}\s*-->\s*\d{1,2}:\d\d:\d\d", t[:6000], re.M):
            add("srt", 0.95, "numbered cues with --> timestamps")
        if "scenarist_scc" in low[:40]: add("scc", 0.98, "Scenarist_SCC header")
        lrc_lines = [ln for ln in t[:4000].splitlines() if ln.strip()]
        if lrc_lines and sum(bool(re.match(r"^\s*\[(\d+:\d\d(\.\d+)?|[a-z]+:[^\]]*)\]", ln)) for ln in lrc_lines) / len(lrc_lines) > 0.6:
            add("lrc", 0.85, "lines starting with [mm:ss.xx] tags")
        if "<fictionbook" in low: add("fb2", 0.97, "FictionBook root element")
        if re.search(r"<tt[\s:>]", low) and "ttml" in low or "http://www.w3.org/ns/ttml" in low: add("ttml", 0.9, "TTML namespace")
        if re.search(r"<svg[\s>]", low): add("svg", 0.95, "<svg> root element")
        if re.match(r"<!doctype html|<html", low) or ("<head" in low and "<body" in low): add("html", 0.92, "HTML document markup")
        if "\\documentclass" in low or "\\begin{document}" in low: add("tex", 0.9, "LaTeX preamble")
        if re.match(r"0\s*\r?\n\s*section\s*\r?\n", low): add("dxf", 0.85, "DXF section header")
        if low.startswith("%!ps"): add("eps", 0.6, "PostScript header")
        if out:
            return out
        # delimited data
        lines = [ln for ln in text.splitlines()[:50] if ln.strip()]
        if len(lines) >= 2:
            try:
                dialect = csv.Sniffer().sniff("\n".join(lines[:30]), delimiters=",;\t|")
                widths = {len(r) for r in csv.reader(io.StringIO("\n".join(lines[:30])), dialect)}
                if len(widths) == 1 and next(iter(widths)) >= 2:
                    delim = dialect.delimiter
                    add("tsv" if delim == "\t" else "csv", 0.7,
                        f"consistent {'tab' if delim == chr(9) else repr(delim)} delimiter, {next(iter(widths))} columns")
            except csv.Error:
                pass
        # markdown vs plain text
        md_score = sum(bool(re.search(pat, text[:8000], re.M)) for pat in
                       (r"^#{1,6}\s+\S", r"^\s*[-*+]\s+\S", r"\[[^\]]+\]\([^)]+\)", r"^```", r"\*\*[^*]+\*\*", r"^>\s+\S"))
        if md_score >= 2: add("markdown", 0.6 + 0.05 * md_score, f"{md_score} Markdown constructs")
        add("txt", 0.5, f"text ({enc})")
        return out

    # ------------------------------------------------------------ reconcile
    def _reconcile(self, hits: list[Hit], ext_hits, p: Path) -> Detection:
        ext_ids = [f.id for f in ext_hits]
        ext = p.suffix.lower().lstrip(".")
        scores: dict[str, tuple[float, str, list[str]]] = {}
        for fid, conf, method, ev in hits:
            cur = scores.get(fid)
            if cur is None or conf > cur[0]:
                scores[fid] = (conf, method, [ev])
            elif conf == cur[0]:
                cur[2].append(ev)
        # compressed tar: gzip/bzip2/xz wrapping a tar stream becomes the composite format
        for outer, comp in (("gz", "targz"), ("bz2", "tarbz2"), ("xz", "tarxz")):
            if outer in scores and self._wraps_tar(p, outer):
                conf, method, ev = scores.pop(outer)
                scores[comp] = (conf, "container", ev + ["compressed stream contains a tar archive"])
        warnings: list[str] = []
        for fid in list(scores):
            conf, method, ev = scores[fid]
            if fid in ext_ids:
                scores[fid] = (min(0.99, conf + (0.25 if conf < 0.8 else 0.05)), method, ev + [f"extension .{ext} agrees"])
        # extension-only fallback
        if not scores and ext_hits:
            for f in ext_hits:
                scores[f.id] = (0.4 if len(ext_hits) == 1 else 0.3, "extension", [f"only the extension .{ext} points to this"])
        if not scores:
            return Detection(None, 0.0, "none", ["no known signature, container or text pattern matched"],
                             extension_matches=None if not ext else False)
        ranked = sorted(scores.items(), key=lambda kv: kv[1][0], reverse=True)
        best_id, (best_conf, best_method, best_ev) = ranked[0]
        ext_matches = None if not ext else (best_id in ext_ids or not ext_ids)
        if ext and ext_ids and best_id not in ext_ids and best_conf >= 0.8:
            names = ", ".join(self.reg.get(i).name for i in ext_ids[:3])
            warnings.append(f"The extension .{ext} suggests {names}, but the contents are {self.reg.get(best_id).name}. "
                            "The contents are used.")
        if len(ext_ids) > 1 and ext_matches:
            warnings.append(f".{ext} is used by several formats ({', '.join(ext_ids)}).")
        # a weak result competing closely with another is ambiguous
        if best_conf < 0.8 and len(ranked) > 1 and ranked[1][1][0] >= best_conf - 0.05 and ranked[1][0] != best_id:
            warnings.append("Several formats fit equally well; please confirm the format.")
        cands = [(fid, round(v[0], 2)) for fid, v in ranked[:5]]
        return Detection(format_id=best_id, confidence=round(best_conf, 2), method=best_method, evidence=best_ev,
                         candidates=cands, extension_matches=ext_matches, warnings=warnings)

    @staticmethod
    def _wraps_tar(p: Path, outer: str) -> bool:
        import bz2, gzip, lzma
        opener = {"gz": gzip.open, "bz2": bz2.open, "xz": lzma.open}[outer]
        try:
            with opener(p, "rb") as f:
                blk = f.read(512)
            return len(blk) >= 262 and blk[257:262] == b"ustar" or (len(blk) == 512 and _tar_checksum_ok(blk))
        except (OSError, EOFError, ValueError):
            return False


def _tar_checksum_ok(blk: bytes) -> bool:
    """Old-style tar headers have no 'ustar' magic; validate the header checksum instead."""
    try:
        stored = int(blk[148:154].strip(b"\x00 ") or b"x", 8)
    except ValueError:
        return False
    calc = sum(blk[:148]) + 8 * 32 + sum(blk[156:512])
    return stored == calc and blk[:1] != b"\x00"
