# Dependencies and licences

Only Pillow is required. Everything else is optional and enables its own routes.
**Not legal advice** – check the licence terms before redistributing a bundle that includes any of these.

| Component | Used for | Licence | How it is used | Watch out for |
|---|---|---|---|---|
| Python ≥ 3.10 | everything | PSF | runtime | – |
| Pillow | images | HPND (permissive) | imported library | AVIF/HEIC codecs have patent/licence notes of their own |
| fontTools (+ brotli) | fonts | MIT | imported library | – |
| FFmpeg / ffprobe | audio, video | LGPL 2.1+, or GPL if built with x264/x265 etc. | separate process | codec patents (H.264/H.265/AAC) when **distributing** builds |
| LibreOffice | Office formats | MPL 2.0 | separate process, macros disabled, own profile | one instance at a time; slow start |
| Pandoc | markup | GPL 2+ | separate process, `--sandbox` | Debian-style builds lack sandbox for DOCX/ODT/EPUB (handled, see KNOWN_ISSUES) |
| Planned: Poppler (GPL), MuPDF (AGPL), Ghostscript (AGPL) | PDF work | – | – | AGPL tools need a commercial licence if you ship them in a closed product |
| Planned: libarchive (BSD), 7-Zip (LGPL + unRAR restriction) | more archive formats | – | – | RAR can be read, never created |
| Planned: Calibre (GPL 3) | e-books | – | – | DRM-protected books are never circumvented |

Applications that merely *run* these tools as separate programs generally do not become derivative works of them, but redistributing the tools
themselves does bring their licences with it.
