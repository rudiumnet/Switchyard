# Known issues and limits (v0.4)

- **New look not yet seen on a real display (v0.4).** The window was restyled without being able to open it here. v0.2 was confirmed working on a real PC; the logic is unchanged and unit-tested,
  and the view is smoke-tested against a mocked Tkinter, but spacing, colours, font sizes and dark mode may need small tweaks after first sight. The restyle uses the `clam` ttk theme so it looks the same on every platform.
- **Standalone build untested.** `tools/build_exe.py` / `build_windows.bat` follow the standard PyInstaller recipe but have not been run here. A first build may need a hidden-import tweak.
- **Format list moved.** The desktop app no longer has a Format Explorer; the `?` button lists supported file types instead. The developer-oriented table (kinds, difficulty, support flags) remains available through `python switchyard.py formats`, `docs/FORMATS.md` and the optional browser interface.
- **Drag-and-drop** only works if `tkinterdnd2` is installed; otherwise use *Add files…*.

- **Format coverage.** 53 of 146 registry formats can be written and 56 read. The others are recognized or just listed. See `docs/FORMATS.md`.
- **Video:** subtitle tracks, attachments and cover art are not carried across (reported as lost). Only the first audio track of an audio-only conversion is used. Video verification checks stream presence and duration, not a full decode.
- **WebP/AVIF** availability depends on the Pillow build; routes appear only if the encoder exists.
- **Images:** layered files (PSD, XCF, KRA), RAW, HEIC/HEIF, JPEG XL, EXR, HDR, DDS are recognized but not converted yet. BMP is written without alpha (Pillow limitation), so transparency is flattened and reported. XMP metadata is not copied.
- **Subtitles:** only SRT, VTT and ASS. ASS → anything loses styling (reported). Bitmap subtitles (SUP, VobSub) need OCR – not implemented.
- **CSV:** encoding is detected as UTF-8/UTF-16 (BOM) or assumed Windows-1252 (reported). Delimiter is auto-detected for CSV → TSV.
- **Archives:** nothing is extracted to disk. Symbolic links, hard links, devices and unsafe paths are skipped and reported. Encrypted ZIPs are refused. ZIP ↔ TAR changes ownership/timestamp precision. RAR/7z/ISO etc. not implemented.
- **LibreOffice:** one conversion at a time; first run creates a profile (a few seconds). Layout can shift between formats; XLSX → CSV exports only the first sheet. Macro-enabled formats (DOCM/XLSM/PPTM) are not offered as sources.
- **Pandoc:** images referenced by documents are not embedded. On builds where `--sandbox` cannot write DOCX/ODT/EPUB (e.g. Debian/Ubuntu packages) the engine instead **refuses** Markdown/HTML/LaTeX sources that reference external files or images when targeting those formats. The official Pandoc release does not have this limitation.
- **Fonts:** only wrapper changes (TTF/OTF ↔ WOFF/WOFF2). TrueType ↔ CFF outline conversion, TTC/OTC, EOT, Type 1 and BDF are not implemented. WOFF2 needs the `brotli` package.
- **Self-test fixtures** are synthetic and small. A passing route means the pipeline works, not that every exotic file converts perfectly. Unusual input (huge files, odd codecs) can still fail – the error is shown and no output is written.
- **Platform:** developed and tested on Linux. Windows/macOS paths for tool discovery, process kill (`taskkill`) and the profile directory are implemented but not yet tested there.
- **Web UI:** single-user, local only. Uploading copies the file into a private staging folder (cleaned after 24 h); use the "file path" box to avoid the copy for very large files.
- **No presets, no cross-session queue**, and the history stores paths in plain text.
