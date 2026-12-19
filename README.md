# Switchyard — v0.4
A modular universal file converter.
## What works

| Area | Conversions (all-pairs inside each group) | Engine |
|---|---|---|
| Images | PNG, JPG, WebP, BMP, GIF, TIFF, TGA, ICO, PNM, QOI, AVIF, JPEG 2000 | Pillow |
| Audio | MP3, WAV, FLAC, AAC, OGG, Opus, AIFF, WMA, AC3 | FFmpeg |
| Video | MP4, MKV, WebM, AVI, MOV (stream-copy when possible), plus audio extraction to every audio format | FFmpeg |
| Subtitles | SRT ↔ VTT ↔ ASS | built-in |
| Data | CSV ↔ TSV | built-in |
| Archives | ZIP ↔ TAR ↔ TAR.GZ ↔ TAR.BZ2 ↔ TAR.XZ, GZ ↔ BZ2 ↔ XZ | Python stdlib |
| Office | DOC/DOCX/ODT/RTF → DOCX/ODT/PDF, XLS/XLSX/ODS/CSV, PPT/PPTX/ODP → PDF/PPTX/ODP | LibreOffice |
| Markup | Markdown ↔ HTML, Markdown → DOCX/ODT/EPUB/RTF, DOCX/HTML ↔ Markdown, EPUB → Markdown, LaTeX → HTML | Pandoc |
| Fonts | TTF/OTF ↔ WOFF (and WOFF2 if `brotli` is installed) | fontTools |
| Indirect | e.g. Markdown → DOCX → PDF, chosen automatically and labelled as a 2-step route | planner |

Which of these are *actually* available depends on what is installed. Run `python switchyard.py doctor`.
All 143 formats from `filetypes.txt` are in the registry (plus 3 added archive composites such as TAR.GZ; see `docs/FORMATS.md`). Most of them are recognized or listed but not convertible yet.

### Command line

```
python switchyard.py formats --search webp                 # browse the format database (flags: recognized/readable/writable/verified)
python switchyard.py detect mystery.dat photo.png          # identify by content, report extension mismatches
python switchyard.py targets photo.png                     # valid targets for THIS file, with predicted loss
python switchyard.py convert photo.png --to jpg --set quality=80 -o out/
python switchyard.py convert movie.mp4 --to mkv            # remux: streams are copied, nothing is re-encoded
python switchyard.py convert movie.mp4 --to mp3 --set bitrate_kbps=192
python switchyard.py batch ./scans --to png -r -o ./converted --keep-tree
python switchyard.py history
```

## How it keeps its promises

1. **Detection by content.** Signatures, container inspection (ZIP members, OLE2 streams, ISO-BMFF brands, Ogg codecs…) and text sniffing come first; the extension only adds confidence. Uncertain files (e.g. plain text, `.csv` vs `.txt`) are **not guessed** – the UI asks you to confirm.
2. **Only valid targets are shown**, computed per file. Impossible ones are listed with the reason (e.g. *"This WOFF has CFF outlines; use OTF"*).
3. **Honest loss reporting.** Every route is classed *lossless*, *structure may change* or *lossy* and lists exactly what is dropped (transparency, animation frames, EXIF, ICC, bit depth, styling, sheets…). Nothing is dropped silently.
4. **Container ≠ codec.** MP4 → MKV copies streams. MP4 → WebM must re-encode and says so.
5. **Every output is verified** before it is saved: it must be detected as the requested format *by content*, plus engine-specific checks (image decodes and keeps frames/alpha, cue counts and timings match, archive entries match by SHA-256, duration preserved, fonts keep all tables). A failed check means no file is written.
6. **"Verified" is earned.** `selftest` converts a generated fixture through every route on your machine; the web UI runs it automatically on first start. Routes that fail are hidden.
7. **Originals are never touched and outputs never overwrite** anything (`name (1).ext`).

## Safety

Engines run as separate processes without a shell, with timeouts, cancellation and a private temp directory that is always removed.
Archives are never extracted to disk (members are streamed; `..`, absolute paths, links and special files are skipped and reported; size and file-count limits apply).
Images have a pixel limit. LibreOffice runs with macros disabled. Pandoc runs with `--sandbox` when its build supports it, otherwise inputs that reference outside files are refused.
The web UI listens on `127.0.0.1` only, checks the Host header and requires a random per-run token. Nothing is ever executed.

## Layout

```
data/filetypes.txt            the supplied list (source of truth for which formats exist)
tools/build_registry.py       filetypes.txt + curated metadata -> switchyard/data/formats.json
switchyard/
  registry.py detector.py router.py service.py selftest.py security.py history.py settings.py model.py
  engines/    one adapter per technology (pillow, ffmpeg, builtin, archive, libreoffice, pandoc, fonts)
  cli.py  gui/ (session.py = logic, app.py = Tk window)  server.py + web/ (optional browser mode)
tests/                        67 tests incl. every route; run: python -m unittest discover -s tests -t .
docs/                         ARCHITECTURE.md  DEPENDENCIES.md  KNOWN_ISSUES.md  FORMATS.md (generated)
```
