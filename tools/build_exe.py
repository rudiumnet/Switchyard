#!/usr/bin/env python3
"""Build a standalone Windows/macOS/Linux program (no Python needed on the target computer) with PyInstaller.

    pip install -r requirements-build.txt
    python tools/build_exe.py            # folder build  -> dist/Switchyard/Switchyard(.exe)
    python tools/build_exe.py --onefile  # single file (slower to start)

Optional external tools can be shipped next to the program: put ffmpeg(.exe), ffprobe(.exe) and pandoc(.exe) in a folder
called `bin` in the project root before building and they are copied into the output. LibreOffice is large and is
found in its normal install location instead. Mind the licences in docs/DEPENDENCIES.md before redistributing them.
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--onefile", action="store_true")
    a = ap.parse_args()
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller is not installed: pip install -r requirements-build.txt")
        return 1
    sep = os.pathsep
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--name", "Switchyard",
           "--add-data", f"{ROOT / 'switchyard' / 'data'}{sep}switchyard/data",
           "--add-data", f"{ROOT / 'switchyard' / 'web'}{sep}switchyard/web",
           "--collect-submodules", "switchyard", "--hidden-import", "tkinter", "--hidden-import", "PIL._tkinter_finder"]
    assets = ROOT / "assets"
    if assets.is_dir():
        cmd += ["--add-data", f"{assets}{sep}assets"]
        if (assets / "switchyard.ico").exists():
            cmd += ["--icon", str(assets / "switchyard.ico")]
    else:
        print("(no assets folder: building without an icon; see assets/README.txt)")
    for opt in ("tkinterdnd2", "fontTools", "brotli"):
        try:
            __import__(opt)
            cmd += ["--collect-all", opt]
        except ImportError:
            print(f"(optional package {opt} not installed: its features will be missing from this build)")
    cmd += ["--onefile"] if a.onefile else ["--onedir"]
    cmd.append(str(ROOT / "switchyard.pyw"))
    print(" ".join(cmd))
    rc = subprocess.call(cmd, cwd=ROOT)
    if rc != 0:
        return rc
    out = ROOT / "dist" / ("Switchyard" if not a.onefile else "")
    bin_src = ROOT / "bin"
    if bin_src.is_dir():
        target = (ROOT / "dist" / "Switchyard" / "bin") if not a.onefile else (ROOT / "dist" / "bin")
        shutil.copytree(bin_src, target, dirs_exist_ok=True)
        print(f"copied external tools to {target}")
    shutil.copy(ROOT / "README.md", (ROOT / "dist" / ("Switchyard" if not a.onefile else "")) / "README.md")
    print(f"\nDone. Run: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
