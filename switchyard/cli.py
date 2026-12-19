"""Command line interface. A thin layer over Service (the web UI uses the same API)."""
from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

from . import __version__
from .model import Cancelled, UCError
from .service import Service

LOSS_LABEL = {"lossless": "lossless", "structural": "structure may change", "lossy": "LOSSY"}


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _parse_sets(items: list[str]) -> dict:
    out = {}
    for it in items or []:
        if "=" not in it:
            raise UCError(f"--set expects key=value, got {it!r}")
        k, v = it.split("=", 1)
        out[k.strip()] = v
    return out


def cmd_formats(svc: Service, a) -> int:
    support = svc.format_support()
    q = (a.search or "").lower()
    for cat in svc.registry.categories:
        rows = [f for f in svc.registry.by_category(cat["id"]) if (not a.category or a.category == cat["id"])
                and (not q or q in f.id or q in f.name.lower() or any(q == e for e in f.extensions))]
        if not rows:
            continue
        print(f"\n{cat['name']}")
        for f in rows:
            s = support[f.id]
            flags = "".join(c if s[k] else "-" for c, k in (("R", "recognized"), ("r", "readable"), ("w", "writable"), ("V", "verified")))
            print(f"  {f.name:<14} {flags}  {f.tier:<15} {', '.join('.' + e for e in f.extensions[:4])}")
    print("\nFlags: R=recognized  r=readable (can be a source)  w=writable (can be a target)  V=verified by self-test on this machine")
    return 0


def cmd_detect(svc: Service, a) -> int:
    rc = 0
    for f in a.files:
        try:
            i = svc.inspect(f)
        except UCError as e:
            print(f"{f}: {e}")
            rc = 1
            continue
        print(f"{i['name']}: {i['format_name'] or 'unknown'} ({i['confidence']:.0%}, {i['method']}) {_size(i['size'])}")
        for ev in i["evidence"]:
            print(f"    evidence: {ev}")
        for w in i["warnings"]:
            print(f"    ! {w}")
        if not i["confident"] and i["candidates"]:
            print("    not certain; candidates: " + ", ".join(f"{c['name']} {c['confidence']:.0%}" for c in i["candidates"]))
    return rc


def cmd_targets(svc: Service, a) -> int:
    info = svc.inspect(a.file, a.format)
    if not info["format"]:
        print("Format could not be identified; pass --format to choose one.")
        return 1
    t = svc.targets(a.file, info["format"])
    print(f"{info['name']} is {info['format_name']}. Valid targets:")
    for it in t["targets"]:
        mark = {True: "verified", False: "FAILED", None: "unverified"}[it["verified"]]
        via = f"  via {' → '.join(x.upper() for x in it['via'])}" if it["indirect"] else ""
        print(f"  {it['name']:<10} {LOSS_LABEL[it['loss']]:<22} [{', '.join(it['engines'])}] {mark}{via}")
    for u in t["unavailable"]:
        print(f"  ({u['name']}: not available — {u['reason']})")
    return 0


def _convert_one(svc: Service, f: Path, a, out_dir: str | None, name: str | None) -> bool:
    info = svc.inspect(f, a.format)
    if not info["format"]:
        print(f"{f.name}: format not recognised; pass --from FORMAT")
        return False
    if not info["confident"] and not a.format:
        print(f"{f.name}: not sure about the format (best guess {info['format_name']}, {info['confidence']:.0%}); pass --from to confirm.")
        return False
    last = [0]

    def prog(frac, msg):
        pct = int(frac * 100)
        if pct != last[0] and sys.stderr.isatty():
            print(f"\r  {f.name}: {pct:3d}% {msg:<30}", end="", file=sys.stderr, flush=True)
            last[0] = pct

    try:
        r = svc.convert(f, info["format"], a.to, _parse_sets(a.set), out_dir, name, prog, None)
    except Cancelled:
        print(f"{f.name}: cancelled")
        return False
    except UCError as e:
        if sys.stderr.isatty():
            print(file=sys.stderr)
        print(f"{f.name}: FAILED — {e}")
        return False
    if sys.stderr.isatty():
        print(file=sys.stderr)
    print(f"{f.name} ({r['source']['format_name']}, {_size(r['source']['size'])}) → {r['output_path']} "
          f"({r['target']['format_name']}, {_size(r['target']['size'])}) in {r['seconds']} s [{LOSS_LABEL[r['loss']]}]")
    for w in r["warnings"]:
        print(f"    ! {w}")
    if r["lost"]:
        print("    not preserved: " + ", ".join(r["lost"]))
    if a.verbose:
        for v in r["verification"]:
            print(f"    check: {v['message']}")
    return True


def cmd_convert(svc: Service, a) -> int:
    ok = True
    for i, f in enumerate(a.files):
        ok &= _convert_one(svc, Path(f), a, a.output, a.name if len(a.files) == 1 else None)
    return 0 if ok else 1


def cmd_batch(svc: Service, a) -> int:
    root = Path(a.folder)
    if not root.is_dir():
        print(f"Not a folder: {root}")
        return 1
    files = [p for p in (root.rglob("*") if a.recursive else root.glob("*")) if p.is_file() and not p.name.startswith(".")]
    if a.output and Path(a.output).resolve().is_relative_to(root.resolve()):
        files = [p for p in files if not p.resolve().is_relative_to(Path(a.output).resolve())]
    done = failed = skipped = 0
    for f in sorted(files):
        try:
            info = svc.inspect(f)
        except UCError:
            skipped += 1
            continue
        if a.format_filter and info["format"] != a.format_filter:
            skipped += 1
            continue
        if info["format"] == a.to or not info["format"]:
            skipped += 1
            continue
        if svc.router.best(info["format"], a.to) is None:
            skipped += 1
            continue
        out = a.output
        if out and a.keep_tree:
            out = str(Path(out) / f.parent.relative_to(root))
        if _convert_one(svc, f, a, out, None):
            done += 1
        else:
            failed += 1
    print(f"\nBatch finished: {done} converted, {failed} failed, {skipped} skipped (other format, not convertible, or unreadable).")
    return 0 if not failed else 1


def cmd_doctor(svc: Service, a) -> int:
    print(f"Switchyard {__version__}\n")
    for d in svc.doctor():
        print(f"  {'OK     ' if d['available'] else 'MISSING'} {d['display_name']:<34} {d['version']:<12} {d['detail'][:90]}")
    print(f"\n{len(svc.caps)} conversion routes available on this machine.")
    n = sum(1 for c in svc.caps if svc.verified.status(c.key) is True)
    print(f"{n} verified by self-test" + ("" if svc.verified.current else " (run 'switchyard selftest' to verify the rest)"))
    return 0


def cmd_selftest(svc: Service, a) -> int:
    from .selftest import run_selftest

    def prog(i, n, k):
        if sys.stderr.isatty():
            print(f"\r  {i}/{n} {k:<45}", end="", file=sys.stderr, flush=True)

    res = run_selftest(svc, set(a.engine) if a.engine else None, prog)
    if sys.stderr.isatty():
        print(file=sys.stderr)
    bad = {k: v for k, v in res.items() if v["ok"] is False}
    none = [k for k, v in res.items() if v["ok"] is None]
    print(f"{sum(1 for v in res.values() if v['ok'])} routes passed, {len(bad)} failed, {len(none)} not testable.")
    for k, v in bad.items():
        print(f"  FAIL {k}: {v['error']}")
    return 1 if bad else 0


def cmd_history(svc: Service, a) -> int:
    if a.clear:
        svc.history.clear()
        print("History cleared.")
        return 0
    for r in svc.history.list(a.limit):
        print(f"{r['status']:<9} {r['src_name']} → {r['dst_format']}  {r.get('route') or ''}  {r.get('error') or r.get('out_path') or ''}")
    return 0


def cmd_gui(svc: Service, a) -> int:
    try:
        from .gui.app import run_gui
    except ImportError as e:
        print(f"The desktop window needs Tkinter, which is missing here ({e}).\n"
              "On Windows/macOS reinstall Python from python.org (tick 'tcl/tk'); on Debian/Ubuntu: sudo apt install python3-tk.\n"
              "Meanwhile 'switchyard serve' offers the same interface in a browser.")
        return 1
    return run_gui(svc)


def cmd_serve(svc: Service, a) -> int:
    from .server import serve
    return serve(svc, a.port, not a.no_browser)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="switchyard", description="Switchyard — universal file converter")
    ap.add_argument("-V", "--version", action="version", version=__version__)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("formats", help="browse the format database"); p.add_argument("--category"); p.add_argument("--search"); p.set_defaults(fn=cmd_formats)
    p = sub.add_parser("detect", help="identify files by content"); p.add_argument("files", nargs="+"); p.set_defaults(fn=cmd_detect)
    p = sub.add_parser("targets", help="list valid output formats for a file"); p.add_argument("file"); p.add_argument("--format"); p.set_defaults(fn=cmd_targets)
    p = sub.add_parser("convert", help="convert one or more files")
    p.add_argument("files", nargs="+"); p.add_argument("--to", required=True, help="target format id (see 'switchyard formats')")
    p.add_argument("--from", dest="format", help="source format id if detection is uncertain"); p.add_argument("-o", "--output", help="output folder")
    p.add_argument("--name", help="output file name (single file only)"); p.add_argument("--set", action="append", metavar="KEY=VALUE", help="route option, e.g. quality=80")
    p.set_defaults(fn=cmd_convert)
    p = sub.add_parser("batch", help="convert every convertible file in a folder")
    p.add_argument("folder"); p.add_argument("--to", required=True); p.add_argument("--from", dest="format_filter", help="only files of this format")
    p.add_argument("-o", "--output"); p.add_argument("-r", "--recursive", action="store_true"); p.add_argument("--keep-tree", action="store_true")
    p.add_argument("--set", action="append", metavar="KEY=VALUE"); p.set_defaults(fn=cmd_batch, format=None, name=None)
    p = sub.add_parser("doctor", help="check dependencies and available routes"); p.set_defaults(fn=cmd_doctor)
    p = sub.add_parser("selftest", help="verify every route on this machine"); p.add_argument("--engine", action="append"); p.set_defaults(fn=cmd_selftest)
    p = sub.add_parser("history"); p.add_argument("--limit", type=int, default=30); p.add_argument("--clear", action="store_true"); p.set_defaults(fn=cmd_history)
    p = sub.add_parser("gui", help="open the desktop window (default)"); p.set_defaults(fn=cmd_gui)
    p = sub.add_parser("serve", help="start the local web interface (browser)"); p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true"); p.set_defaults(fn=cmd_serve)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    svc = Service(verbose=a.verbose)
    try:
        return a.fn(svc, a)
    except UCError as e:
        print(f"Error: {e}")
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        svc.shutdown()


if __name__ == "__main__":
    sys.exit(main())
