#!/usr/bin/env python3
"""Turn one image (PNG/JPG/ICO/...) into assets/switchyard.png and a multi-size assets/switchyard.ico.

    python tools/make_icon.py my-icon.png
"""
import sys
from pathlib import Path

from PIL import Image

ASSETS = Path(__file__).resolve().parent.parent / "assets"


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 1
    src = Path(argv[0])
    if not src.is_file():
        print(f"File not found: {src}")
        return 1
    im = Image.open(src).convert("RGBA")
    if im.width != im.height:                       # centre on a transparent square rather than stretching
        side = max(im.size)
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        canvas.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
        im = canvas
    if im.width < 256:
        print(f"Note: the image is only {im.width}px wide; 256px or more looks best.")
    big = im.resize((256, 256), Image.LANCZOS) if im.width != 256 else im
    ASSETS.mkdir(exist_ok=True)
    big.save(ASSETS / "switchyard.png")
    big.save(ASSETS / "switchyard.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"wrote {ASSETS / 'switchyard.png'} and {ASSETS / 'switchyard.ico'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
