# Switchyard — v0.4 (native desktop app)

A modular universal file converter. v0.1 is the **foundation plus a working handful of conversions**: the architecture,
format database, detector, compatibility engine, verification, CLI and a local web UI are real and tested; the number of
formats is deliberately small. Nothing is advertised that cannot be performed on your machine.

## Desktop app (no browser)

The default interface is a native window (Tkinter, included with the normal Python installer for Windows and macOS), with a clean card-based
look and automatic light/dark mode (Settings → Appearance).

- **One screen:** add files (button, folder, or drag-and-drop with `tkinterdnd2`), pick the output format from the list of formats that are really possible,
  see in plain words whether quality or layout may change, adjust the few options that apply, press **Convert**, then open the file or its folder.
- **`?` button (top right):** what the app can convert on this computer right now, grouped by file category with the extensions it can read and write.
  It reflects what is actually installed, so it never promises more than works.
- **History** and **Settings** open as small windows. Technical details (installed components, self-test) are tucked under Settings → Advanced.

```
python switchyard.py                # opens the window   (Windows: double-click switchyard.pyw or run_windows.bat)
python switchyard.py serve          # optional: the older browser interface
```

**Icon:** the Switchyard icon is already in `assets/` (source artwork in `design/`). To use a different one, put it in `assets/` as `switchyard.png` (square, 256 px or larger; used for the window icon and the logo in the header) and `switchyard.ico`
(Windows icon and the icon of the built program). If you only have one image, run `python tools/make_icon.py your-icon.png` and it writes both.

**Coming from "Ultimate Converter"?** The first start copies your settings, history and verification results from the old data folder into the new `Switchyard` folder
(the old folder is left alone). Command line: `python switchyard.py ...` (it was `ucv.py`).

**Standalone program (no Python on the target PC):** `build_windows.bat` (or `python tools/build_exe.py`) uses PyInstaller to produce
`dist/Switchyard/Switchyard.exe`. Put `ffmpeg.exe`, `ffprobe.exe` and `pandoc.exe` in a `bin` folder first if you want them included;
LibreOffice is picked up from its normal install location.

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

## Quick start

Requires Python 3.10+.

```
pip install -r requirements.txt          # Pillow (required), fonttools + brotli (optional)
python switchyard.py doctor                     # what is installed, how many routes are available
python switchyard.py selftest                   # converts a real test file through every route and verifies it
python switchyard.py                            # opens the desktop window
```

Optional programs, found on `PATH` (or via `SWITCHYARD_FFMPEG`, `SWITCHYARD_SOFFICE`, `SWITCHYARD_PANDOC`): FFmpeg (+ffprobe), LibreOffice, Pandoc.
Without one of them, only the routes of that engine disappear — the rest keeps working.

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

## Extending

- **Add/adjust a format:** edit `data/filetypes.txt` + the metadata table in `tools/build_registry.py`, run it, then `python tools/gen_docs.py`.
- **Add a conversion technology:** subclass `Engine` (`probe`, `capabilities`, `convert`, optional `preflight`/`applicable`/`verify`) and list it in `engines/__init__.py`. The planner, UI, self-test and docs pick it up automatically.
- **Add routes to an engine:** return more `Capability` objects. A route without a passing test is not offered as verified.

## Tests

```
python -m unittest discover -s tests -t .
```

Covers registry completeness, detection (including lying extensions), path-traversal/zip-bomb/links, no-overwrite and cleanup, cancellation and timeouts,
fidelity behaviour (alpha, animation, EXIF orientation, stream copy vs re-encode), the HTTP API and **every available route end to end**.
