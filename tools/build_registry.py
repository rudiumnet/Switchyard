#!/usr/bin/env python3
"""Build switchyard/data/formats.json from data/filetypes.txt.

filetypes.txt is the source of truth for WHICH formats exist. The METADATA table
below adds what the txt file does not say: kind (container/codec/...), extensions,
MIME types, a provisional difficulty tier and notes. Nothing listed in the txt
file is ever dropped: every label is recorded in `label_index`, and the test
suite fails if a label has no registry record.

Run:  python tools/build_registry.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "filetypes.txt"
OUT = ROOT / "switchyard" / "data" / "formats.json"

CATEGORY_IDS = {
    "Images": "images", "Videos": "videos", "Audio": "audio", "Documents": "documents",
    "SpreadSheets": "spreadsheets", "Presentations": "presentations", "Archives": "archives",
    "Subtitles": "subtitles", "E-books": "ebooks", "Vector graphics": "vector", "Fonts": "fonts",
}
CATEGORY_NAMES = {"SpreadSheets": "Spreadsheets"}  # normalise display names

# Labels in the txt file that are the same format as another label.
LABEL_ALIAS = {"JPEG": "jpg"}
# Explicit ids where the automatic slug would be ugly.
ID_OVERRIDE = {"Zstandard": "zstd", "PDF/A": "pdfa", "PDF/X": "pdfx", "IDX/SUB": "idxsub",
               "Lotus 1-2-3": "lotus123", "JPEG 2000": "jpeg2000", "JPEG XL": "jpegxl",
               "H.265": "h265", "JPG": "jpg", "Markdown": "markdown"}

# id: (kind, extensions, mime, tier, note, parent)
# kind: spec | container | codec | profile | family | app_project | compressor | source | composite
# tier (provisional estimate, NOT a technical limit): easy | difficult | near_impossible
M = {}


def m(fid, kind, exts, mime="", tier="easy", note="", parent=None):
    M[fid] = dict(kind=kind, extensions=exts, mime=mime, tier=tier, note=note, parent=parent)


# --- Images ---------------------------------------------------------------
m("jpg", "spec", ["jpg", "jpeg", "jpe", "jfif"], "image/jpeg", note="'JPG' and 'JPEG' in filetypes.txt are the same format.")
m("png", "spec", ["png"], "image/png")
m("bmp", "spec", ["bmp", "dib"], "image/bmp")
m("gif", "spec", ["gif"], "image/gif", note="Animated GIF is common; 256-colour palette limit.")
m("webp", "container", ["webp"], "image/webp", note="RIFF container; lossy, lossless and animated variants.")
m("tiff", "container", ["tif", "tiff"], "image/tiff", note="Many compression variants; multi-page.")
m("tga", "spec", ["tga", "icb", "vda", "vst"], "image/x-tga", note="No reliable magic bytes at the start; footer signature on TGA 2.0.")
m("ico", "container", ["ico"], "image/vnd.microsoft.icon", note="Holds several sizes; max 256x256 per entry.")
m("pnm", "family", ["pnm", "pbm", "pgm", "ppm", "pam"], "image/x-portable-anymap", note="Family: PBM, PGM, PPM, PAM.")
m("qoi", "spec", ["qoi"], "image/qoi")
m("avif", "container", ["avif"], "image/avif", note="HEIF-family container with AV1 image data.")
m("heic", "container", ["heic", "heics"], "image/heic", tier="difficult", note="HEIF container with HEVC data; patent-encumbered encoder.")
m("heif", "container", ["heif", "hif"], "image/heif", tier="difficult", note="Generic HEIF container; HEIC and AVIF are brands of it.")
m("jpeg2000", "spec", ["jp2", "j2k", "jpf", "jpx", "j2c"], "image/jp2")
m("jpegxl", "spec", ["jxl"], "image/jxl", note="Needs libjxl; not in every build.")
m("raw", "family", ["cr2", "cr3", "nef", "arw", "dng", "raf", "orf", "rw2", "pef", "srw"], "image/x-raw", tier="difficult",
  note="Not one format: camera-specific raw files. Read-only in practice (demosaicing).")
m("dds", "spec", ["dds"], "image/vnd.ms-dds", note="GPU texture container; many pixel formats.")
m("exr", "spec", ["exr"], "image/x-exr", note="OpenEXR, floating-point HDR.")
m("hdr", "spec", ["hdr", "pic"], "image/vnd.radiance", note="Radiance RGBE. '.hdr' is also used by unrelated formats (e.g. ENVI headers).")
m("psd", "app_project", ["psd"], "image/vnd.adobe.photoshop", tier="difficult", note="Layered. Flattening is easy; layer-preserving write is hard.")
m("psb", "app_project", ["psb"], "image/vnd.adobe.photoshop", tier="difficult", note="Large-document variant of PSD.")
m("xcf", "app_project", ["xcf"], "image/x-xcf", tier="difficult", note="GIMP project; layers.")
m("kra", "app_project", ["kra"], "application/x-krita", tier="difficult", note="Krita project (ZIP with XML and layer PNGs).")

# --- Videos ---------------------------------------------------------------
m("mp4", "container", ["mp4", "m4v"], "video/mp4", note="ISO BMFF. Audio-only MP4 files use .m4a.")
m("mkv", "container", ["mkv", "mk3d"], "video/x-matroska")
m("avi", "container", ["avi"], "video/x-msvideo")
m("mov", "container", ["mov", "qt"], "video/quicktime")
m("webm", "container", ["webm"], "video/webm", note="Matroska subset (VP8/VP9/AV1 + Vorbis/Opus).")
m("mpeg", "container", ["mpg", "mpeg", "mpe", "m1v", "m2v"], "video/mpeg", note="MPEG-1/2 program streams and elementary streams.")
m("ts", "container", ["ts", "mts", "m2ts"], "video/mp2t", note="MPEG transport stream. '.ts' also means TypeScript / Qt translation files.")
m("ogv", "container", ["ogv"], "video/ogg", note="Ogg container, normally Theora video.")
m("wmv", "container", ["wmv", "asf"], "video/x-ms-wmv", note="ASF container.")
m("flv", "container", ["flv"], "video/x-flv")
m("3gp", "container", ["3gp", "3g2"], "video/3gpp", note="ISO BMFF brand.")
m("rm", "container", ["rm"], "application/vnd.rn-realmedia", tier="difficult", note="RealMedia; effectively decode-only.")
m("rmvb", "container", ["rmvb"], "application/vnd.rn-realmedia-vbr", tier="difficult", note="RealMedia variable bitrate; decode-only.")
m("mxf", "container", ["mxf"], "application/mxf", tier="difficult", note="Broadcast container with strict operational patterns.")
m("dv", "codec", ["dv", "dif"], "video/x-dv", note="DV codec; also a raw stream file.")
m("prores", "codec", [], "", tier="difficult", note="Codec normally stored in .mov (or .mxf). No extension of its own.")
m("dnxhd", "codec", [], "", tier="difficult", note="Codec normally stored in .mxf or .mov. No extension of its own.")
m("dnxhr", "codec", [], "", tier="difficult", note="Codec normally stored in .mxf or .mov. No extension of its own.")
m("av1", "codec", ["ivf", "obu", "av1"], "video/av1", note="Codec; lives inside MP4, MKV, WebM or raw OBU/IVF.")
m("h265", "codec", ["h265", "265", "hevc"], "video/hevc", note="HEVC codec; lives inside MP4, MKV, TS. Patent-encumbered.")

# --- Audio ----------------------------------------------------------------
m("mp3", "spec", ["mp3"], "audio/mpeg")
m("wav", "container", ["wav", "wave"], "audio/wav", note="RIFF container, usually PCM.")
m("flac", "spec", ["flac"], "audio/flac")
m("aac", "codec", ["aac", "adts"], "audio/aac", note="Raw ADTS stream. AAC inside MP4 is .m4a.")
m("ogg", "container", ["ogg", "oga"], "audio/ogg", note="Container: Vorbis, Opus, FLAC or Theora inside.")
m("opus", "codec", ["opus"], "audio/opus", note="Ogg Opus.")
m("aiff", "container", ["aiff", "aif", "aifc"], "audio/aiff")
m("au", "spec", ["au", "snd"], "audio/basic")
m("wma", "container", ["wma"], "audio/x-ms-wma", note="ASF container; Standard, Pro, Lossless variants.")
m("alac", "codec", ["m4a"], "audio/mp4", tier="difficult", note="Apple Lossless inside MP4/CAF. '.m4a' may equally hold AAC.")
m("ape", "spec", ["ape"], "audio/x-ape", tier="difficult", note="Monkey's Audio; FFmpeg can decode but not encode.")
m("wv", "spec", ["wv"], "audio/x-wavpack")
m("mpc", "spec", ["mpc", "mp+", "mpp"], "audio/x-musepack", tier="difficult", note="Musepack; no FFmpeg encoder.")
m("amr", "spec", ["amr", "awb"], "audio/amr", tier="difficult", note="NB and WB variants; encoder needs opencore (licence).")
m("dsd", "family", ["dsf", "dff"], "audio/x-dsf", tier="difficult", note="DSF and DFF containers; writing is limited.")
m("caf", "container", ["caf"], "audio/x-caf")
m("ac3", "spec", ["ac3"], "audio/ac3")
m("dts", "spec", ["dts", "dtshd"], "audio/vnd.dts", tier="difficult", note="Encoder is experimental in FFmpeg.")
m("midi", "spec", ["mid", "midi", "kar"], "audio/midi", tier="difficult",
  note="Note events, not audio. MIDI to audio needs a synthesiser + soundfont; audio to MIDI is transcription (near impossible).")

# --- Documents ------------------------------------------------------------
m("txt", "spec", ["txt", "text"], "text/plain", note="Encoding is not recorded in the file.")
m("markdown", "spec", ["md", "markdown", "mdown"], "text/markdown", note="Many dialects (CommonMark, GFM, Pandoc).")
m("html", "spec", ["html", "htm", "xhtml"], "text/html")
m("rtf", "spec", ["rtf"], "application/rtf")
m("docx", "container", ["docx"], "application/vnd.openxmlformats-officedocument.wordprocessingml.document", note="OOXML (ZIP).")
m("odt", "container", ["odt"], "application/vnd.oasis.opendocument.text", note="ODF (ZIP).")
m("pdf", "spec", ["pdf"], "application/pdf", note="Listed under Documents, Presentations and Vector graphics.")
m("pdfa", "profile", ["pdf"], "application/pdf", tier="difficult", note="Archival profile of PDF; same extension. Needs a validator to claim conformance.", parent="pdf")
m("pdfx", "profile", ["pdf"], "application/pdf", tier="difficult", note="Print-exchange profile of PDF; same extension. Open-source validation is limited.", parent="pdf")
m("doc", "container", ["doc"], "application/msword", note="OLE2 binary Word.")
m("docm", "container", ["docm"], "application/vnd.ms-word.document.macroEnabled.12", note="DOCX with macros. Macros are never executed.")
m("xps", "spec", ["xps", "oxps"], "application/vnd.ms-xpsdocument", tier="difficult")
m("djvu", "spec", ["djvu", "djv"], "image/vnd.djvu", tier="difficult")
m("chm", "container", ["chm"], "application/vnd.ms-htmlhelp", tier="difficult", note="Compiled HTML Help; read-only in open tooling. Listed under Documents and E-books.")
m("tex", "source", ["tex", "latex"], "application/x-tex", tier="difficult", note="Source; producing output needs a TeX distribution.")

# --- Spreadsheets ---------------------------------------------------------
m("csv", "spec", ["csv"], "text/csv", note="Delimiter, quoting and encoding are not fixed.")
m("tsv", "spec", ["tsv", "tab"], "text/tab-separated-values")
m("xlsx", "container", ["xlsx"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
m("ods", "container", ["ods"], "application/vnd.oasis.opendocument.spreadsheet")
m("xls", "container", ["xls"], "application/vnd.ms-excel", note="OLE2 binary Excel.")
m("xlsm", "container", ["xlsm"], "application/vnd.ms-excel.sheet.macroEnabled.12", note="XLSX with macros. Macros are never executed.")
m("xlsb", "container", ["xlsb"], "application/vnd.ms-excel.sheet.binary.macroEnabled.12", tier="difficult", note="Binary workbook; write support is limited.")
m("numbers", "app_project", ["numbers"], "application/vnd.apple.numbers", tier="difficult", note="Apple; read-only at best.")
m("gnumeric", "spec", ["gnumeric"], "application/x-gnumeric", note="Gzip-compressed XML.")
m("lotus123", "family", ["wk1", "wks", "wk3", "wk4", "123"], "application/vnd.lotus-1-2-3", tier="difficult", note="Several generations: WKS, WK1, WK3, WK4, 123.")

# --- Presentations --------------------------------------------------------
m("pptx", "container", ["pptx"], "application/vnd.openxmlformats-officedocument.presentationml.presentation")
m("odp", "container", ["odp"], "application/vnd.oasis.opendocument.presentation")
m("ppt", "container", ["ppt"], "application/vnd.ms-powerpoint", note="OLE2 binary PowerPoint.")
m("pptm", "container", ["pptm"], "application/vnd.ms-powerpoint.presentation.macroEnabled.12", note="PPTX with macros. Macros are never executed.")
m("ppsx", "container", ["ppsx"], "application/vnd.openxmlformats-officedocument.presentationml.slideshow", note="PPTX opened as a slide show.")
m("keynote", "app_project", ["key"], "application/vnd.apple.keynote", tier="difficult", note="Apple; read-only at best. '.key' also used for crypto keys.")
m("beamer", "source", [], "", tier="difficult", note="A LaTeX class, not a file format. Source is .tex; the output is PDF.", parent="tex")

# --- Archives -------------------------------------------------------------
m("zip", "container", ["zip"], "application/zip")
m("tar", "container", ["tar"], "application/x-tar")
m("gz", "compressor", ["gz"], "application/gzip", note="Single-stream compressor, not an archive. Usually wraps TAR.")
m("bz2", "compressor", ["bz2"], "application/x-bzip2", note="Single-stream compressor.")
m("xz", "compressor", ["xz"], "application/x-xz", note="Single-stream compressor.")
m("7z", "container", ["7z"], "application/x-7z-compressed", note="Needs py7zr or 7-Zip (not in v0.1).")
m("rar", "container", ["rar"], "application/vnd.rar", tier="difficult", note="Proprietary: creation is not possible with open tools. Extract-only at best.")
m("zipx", "container", ["zipx"], "application/zip", tier="difficult", note="WinZip extension of ZIP with extra compression methods.")
m("cab", "container", ["cab"], "application/vnd.ms-cab-compressed", tier="difficult")
m("ace", "container", ["ace"], "application/x-ace-compressed", tier="near_impossible", note="Proprietary; extract-only at best.")
m("arj", "container", ["arj"], "application/x-arj", tier="difficult")
m("wim", "container", ["wim"], "application/x-ms-wim", tier="difficult", note="Windows imaging format.")
m("iso", "container", ["iso"], "application/x-iso9660-image", tier="difficult", note="Disc image / file system, not just an archive.")
m("zstd", "compressor", ["zst", "zstd"], "application/zstd", note="Single-stream compressor.")

# --- Subtitles ------------------------------------------------------------
m("srt", "spec", ["srt"], "application/x-subrip")
m("ass", "spec", ["ass"], "text/x-ssa", note="Advanced SubStation Alpha; rich styling.")
m("ssa", "spec", ["ssa"], "text/x-ssa", note="SubStation Alpha (predecessor of ASS).")
m("vtt", "spec", ["vtt"], "text/vtt", note="WebVTT.")
m("lrc", "spec", ["lrc"], "text/x-lrc", note="Lyrics with line or word timing.")
m("sup", "spec", ["sup"], "application/x-pgs", tier="difficult", note="PGS bitmap subtitles; text needs OCR.")
m("idxsub", "family", ["idx", "sub"], "", tier="difficult", note="VobSub bitmap pair (.idx + .sub). '.sub' is also MicroDVD/SubViewer text.")
m("ttml", "spec", ["ttml", "dfxp"], "application/ttml+xml")
m("scc", "spec", ["scc"], "text/x-scc", note="CEA-608 captions.")
m("stl", "family", ["stl"], "", tier="difficult", note="EBU STL, Spruce STL and DVD Maestro STL. '.stl' is also the 3D STereoLithography format.")

# --- E-books --------------------------------------------------------------
m("epub", "container", ["epub"], "application/epub+zip")
m("fb2", "spec", ["fb2"], "application/x-fictionbook+xml")
m("mobi", "spec", ["mobi", "prc"], "application/x-mobipocket-ebook", tier="difficult")
m("azw3", "spec", ["azw3", "azw"], "application/vnd.amazon.ebook", tier="difficult", note="KF8; often DRM-protected (never circumvented).")
m("kfx", "spec", ["kfx"], "application/x-kfx-ebook", tier="difficult", note="Kindle; DRM-prone. Needs third-party Calibre plugin.")
m("lit", "spec", ["lit"], "application/x-ms-reader", tier="difficult", note="Microsoft Reader (legacy).")
m("lrf", "spec", ["lrf"], "application/x-sony-bbeb", tier="difficult", note="Sony BBeB (legacy).")

# --- Vector graphics ------------------------------------------------------
m("svg", "spec", ["svg", "svgz"], "image/svg+xml")
m("eps", "spec", ["eps", "epsf"], "application/postscript", note="PostScript; rendering needs Ghostscript (AGPL).")
m("ai", "app_project", ["ai"], "application/illustrator", tier="difficult", note="PDF-compatible in recent versions, PostScript in old ones.")
m("cdr", "app_project", ["cdr"], "application/vnd.corel-draw", tier="difficult", note="Proprietary; read-only at best.")
m("cmx", "app_project", ["cmx"], "application/x-cmx", tier="difficult", note="Corel Presentation Exchange.")
m("wmf", "spec", ["wmf"], "image/wmf")
m("emf", "spec", ["emf"], "image/emf")
m("dxf", "spec", ["dxf"], "image/vnd.dxf", note="CAD interchange; overlaps with the future CAD category.")

# --- Fonts ----------------------------------------------------------------
m("ttf", "spec", ["ttf"], "font/ttf", note="sfnt wrapper with TrueType (glyf) outlines.")
m("otf", "spec", ["otf"], "font/otf", note="sfnt wrapper, usually CFF outlines.")
m("woff", "container", ["woff"], "font/woff", note="Compressed wrapper around TTF/OTF; lossless.")
m("woff2", "container", ["woff2"], "font/woff2", note="Brotli-compressed wrapper around TTF/OTF; lossless.")
m("ttc", "container", ["ttc"], "font/collection", tier="difficult", note="Collection of several TTF fonts.")
m("otc", "container", ["otc"], "font/collection", tier="difficult", note="Collection of several OTF fonts.")
m("eot", "spec", ["eot"], "application/vnd.ms-fontobject", tier="difficult", note="Legacy IE; MTX compression.")
m("pfb", "spec", ["pfb"], "application/x-font-type1", tier="difficult", note="PostScript Type 1 (binary).")
m("pfa", "spec", ["pfa"], "application/x-font-type1", tier="difficult", note="PostScript Type 1 (ASCII).")
m("bdf", "spec", ["bdf"], "application/x-font-bdf", tier="difficult", note="Bitmap font; bitmap to outline is not a conversion.")

# Formats added by v0.1 that are NOT in filetypes.txt (provenance = "added").
ADDED = {
    "targz": dict(name="TAR.GZ", categories=["archives"], kind="composite", extensions=["tar.gz", "tgz"], mime="application/gzip",
                  tier="easy", note="TAR stream compressed with gzip. Added: 'GZ' alone is a single-stream compressor.", parent="tar"),
    "tarbz2": dict(name="TAR.BZ2", categories=["archives"], kind="composite", extensions=["tar.bz2", "tbz2", "tbz"], mime="application/x-bzip2",
                   tier="easy", note="TAR stream compressed with bzip2. Added.", parent="tar"),
    "tarxz": dict(name="TAR.XZ", categories=["archives"], kind="composite", extensions=["tar.xz", "txz"], mime="application/x-xz",
                  tier="easy", note="TAR stream compressed with xz. Added.", parent="tar"),
}


def slug(label: str) -> str:
    if label in ID_OVERRIDE:
        return ID_OVERRIDE[label]
    return re.sub(r"[^a-z0-9]+", "", label.lower())


def main() -> int:
    text = SRC.read_text(encoding="utf-8-sig")
    categories, formats, label_index = [], {}, {}
    problems = []
    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if ":" not in line:
            problems.append(f"line {line_no}: no 'Category:' prefix: {line!r}")
            continue
        cat_label, items = line.split(":", 1)
        cat_label = cat_label.strip()
        if cat_label not in CATEGORY_IDS:
            problems.append(f"line {line_no}: unknown category {cat_label!r}")
            continue
        cid = CATEGORY_IDS[cat_label]
        categories.append({"id": cid, "name": CATEGORY_NAMES.get(cat_label, cat_label), "source_label": cat_label})
        for label in [x.strip() for x in items.split(",")]:
            if not label:  # trailing comma in the file (Audio line)
                continue
            fid = LABEL_ALIAS.get(label) or slug(label)
            if fid not in M:
                problems.append(f"line {line_no}: no metadata for {label!r} (id {fid!r})")
                continue
            rec = formats.get(fid)
            if rec is None:
                meta = M[fid]
                rec = formats[fid] = {
                    "id": fid, "name": label if label != "JPEG" else "JPG", "categories": [], "kind": meta["kind"],
                    "extensions": meta["extensions"], "mime": meta["mime"], "tier": meta["tier"], "note": meta["note"],
                    "parent": meta["parent"], "labels": [], "provenance": "filetypes.txt",
                }
            if cid not in rec["categories"]:
                rec["categories"].append(cid)
            if label not in rec["labels"]:
                rec["labels"].append(label)
            label_index.setdefault(label, fid)
    for fid, rec in ADDED.items():
        formats[fid] = {"id": fid, "labels": [], "provenance": "added", **rec}
    unused = sorted(set(M) - set(formats))
    if unused:
        problems.append(f"metadata for ids that are not in filetypes.txt: {unused}")
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    # duplicate-extension report (never assume same extension == same format)
    ext_map = {}
    for rec in formats.values():
        for e in rec["extensions"]:
            ext_map.setdefault(e, []).append(rec["id"])
    shared = {e: ids for e, ids in sorted(ext_map.items()) if len(ids) > 1}
    doc = {
        "schema": 1,
        "generated_from": "data/filetypes.txt",
        "categories": categories,
        "formats": sorted(formats.values(), key=lambda r: (r["categories"][0], r["id"])),
        "label_index": label_index,
        "shared_extensions": shared,
    }
    OUT.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    n_labels = len(label_index)
    print(f"wrote {OUT.relative_to(ROOT)}: {len(formats)} formats ({len(ADDED)} added), "
          f"{n_labels} labels from filetypes.txt, {len(categories)} categories, {len(shared)} shared extensions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
