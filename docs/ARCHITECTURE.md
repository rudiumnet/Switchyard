# Architecture (v0.4)

```
   Desktop window (gui/app.py)    CLI (cli.py)    Browser UI (server.py + web/)
            |  (gui/session.py)         |                  |
             \\                         |                 /
              v                        v                v
                 Service  (service.py)   <- the only API the UIs use
   inspect · targets · preflight · convert · submit(job) · format_support
      |            |           |                 |
 Detector      Router      EngineManager     History / VerifiedStore
 (detector)  (router.py)   (engines/)        (history.py, SQLite + JSON)
      |            |           |
 Registry <--------+           +--> Engine adapters: pillow, ffmpeg, builtin, archive, libreoffice, pandoc, fonttools
 (formats.json)                         each = probe() + capabilities() + preflight() + convert() + verify()
```

## Key decisions

| Decision | Why |
|---|---|
| Format ≠ extension. A format record has an id, kind (container/codec/profile/family/source/…), extensions, MIME, parent. | `.ts`, `.sub`, `.m4a`, PDF/A vs PDF, WMA vs WMV all collide. Detection uses content first. |
| Capabilities are probed at start-up, not hard-coded. | If Pillow has no AVIF or ffmpeg no libx264, those routes simply do not exist. |
| Engines are subprocesses (FFmpeg, LibreOffice, Pandoc) or libraries behind an interface (Pillow, fontTools). | Replaceable without touching the core; keeps GPL/AGPL tools at arm's length. |
| Route = list of Capabilities. Planner allows ≤ 2 steps and never passes THROUGH a lossy step. | Multi-step routes (Markdown → DOCX → PDF) without surprise degradation. |
| `preflight()` predicts loss for the real file; `convert()` uses the same analysis. | Warnings shown before converting match what actually happens. |
| Every step's output is re-detected by content and checked by the engine, else the job fails and nothing is saved. | "Never fake conversions", "never change an extension without converting". |
| "Verified" comes from a self-test on the user's machine, fingerprinted by engine versions. | Support claims cannot drift away from reality. |
| UI is a local web page on the standard library only. | Zero dependencies, testable headlessly. Core has no UI imports, so a PySide6 or Tauri UI can replace it. |

## Job life-cycle

validate input → detect/confirm format → plan route → preflight (loss, warnings) → for each step: engine.convert into a private temp dir,
detect output by content, engine.verify → reserve a unique output name (O_EXCL) → move into place → record history → remove temp dir.
Failure or cancellation at any point removes the temp dir and any reserved empty output.

## Not yet built (by design for v0.1)

Format-specific engines for the remaining registry entries (RAW, HEIC, layered images, 3D/CAD/GIS…), password-protected archives, subtitle OCR,
PDF/A and PDF/X validation, conversion presets, a PySide6 desktop shell, signed installers.
