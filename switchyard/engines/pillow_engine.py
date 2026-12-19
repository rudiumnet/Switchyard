"""Images via Pillow (HPND licence, pure pip install, no external tools).

The interesting part is not calling save(): it is knowing what a conversion costs.
`_analyze` predicts exactly what is lost (transparency, animation, bit depth, colours,
metadata) and the same prediction drives both the pre-conversion warnings and the
conversion itself, so the UI never promises something the engine will not do.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..model import (Capability, ConversionError, EngineStatus, Finding, LOSSLESS, LOSSY, Option, Preflight,
                     STRUCTURAL, StepResult, worst_loss)
from .base import Engine, JobContext


@dataclass(frozen=True)
class Spec:
    pil: str
    alpha: bool = True        # real alpha channel
    anim: bool = False        # multiple frames
    exif: bool = False
    icc: bool = False
    lossy: bool = False       # codec is lossy by nature
    bits16: bool = False      # can store 16-bit samples


SPECS: dict[str, Spec] = {
    "png": Spec("PNG", anim=True, exif=True, icc=True, bits16=True),
    "jpg": Spec("JPEG", alpha=False, exif=True, icc=True, lossy=True),
    "webp": Spec("WEBP", anim=True, exif=True, icc=True),
    "bmp": Spec("BMP", alpha=False),   # Pillow writes BMP without a usable alpha channel
    "gif": Spec("GIF", alpha=True, anim=True),
    "tiff": Spec("TIFF", anim=True, icc=True, bits16=True),
    "tga": Spec("TGA"),
    "ico": Spec("ICO"),
    "pnm": Spec("PPM", alpha=False),
    "avif": Spec("AVIF", anim=True, exif=True, icc=True, lossy=True),
    "jpeg2000": Spec("JPEG2000", icc=True, bits16=True),
    "qoi": Spec("QOI"),
}
LOSSLESS_SOURCES = {"png", "bmp", "tiff", "tga", "qoi", "pnm", "jpeg2000", "ico", "gif"}


@dataclass
class SrcInfo:
    mode: str
    size: tuple[int, int]
    frames: int
    has_alpha: bool
    partial_alpha: bool
    has_exif: bool
    has_icc: bool
    bits16: bool
    palette: bool
    ico_sizes: int = 0


def _has_alpha(im) -> bool:
    return im.mode in ("RGBA", "LA", "PA", "RGBa", "La") or (im.mode in ("P", "L", "RGB", "1") and "transparency" in im.info)


class PillowEngine(Engine):
    name = "pillow"
    display_name = "Pillow (images)"
    license = "HPND (permissive)"

    def probe(self) -> EngineStatus:
        try:
            import PIL
            from PIL import Image, features
        except ImportError:
            return EngineStatus(False, detail="Pillow is not installed (pip install Pillow)")
        Image.init()
        Image.MAX_IMAGE_PIXELS = self.settings.max_image_pixels
        both = {s.pil for s in SPECS.values() if s.pil in Image.SAVE and s.pil in Image.OPEN}
        feats = {k: features.check(k) for k in ("webp", "avif", "jpg_2000", "libtiff")}
        return EngineStatus(True, version=PIL.__version__, detail="formats: " + ", ".join(sorted(both)),
                            features={"formats": sorted(both), **feats})

    def _ids(self) -> list[str]:
        have = set(self.status.features.get("formats", []))
        return [i for i, s in SPECS.items() if s.pil in have]

    def capabilities(self) -> list[Capability]:
        caps = []
        ids = self._ids()
        for s in ids:
            for d in ids:
                if s == d:
                    continue
                caps.append(Capability("pillow", s, d, loss=LOSSY if SPECS[d].lossy else LOSSLESS, cost=10,
                                       options=self._options(s, d)))
        return caps

    @staticmethod
    def _options(src: str, dst: str) -> tuple[Option, ...]:
        opts: list[Option] = []
        if dst in ("jpg", "avif"):
            opts.append(Option("quality", "Quality", "int", 90, 1, 100, help="Higher is better and larger."))
        if dst == "webp":
            opts.append(Option("lossless", "Lossless", "bool", src in LOSSLESS_SOURCES, help="Keep every pixel exactly."))
            opts.append(Option("quality", "Quality (if not lossless)", "int", 85, 1, 100))
        if dst == "jpeg2000":
            opts.append(Option("lossless", "Lossless", "bool", True))
        if dst in ("jpg", "pnm", "gif"):
            opts.append(Option("background", "Background for transparent areas", "choice", "white",
                               choices=(("white", "White"), ("black", "Black"))))
        opts.append(Option("max_dimension", "Limit longest side (px, 0 = original size)", "int", 0, 0, 20000))
        return tuple(opts)

    # ------------------------------------------------------------ analysis
    def _read_info(self, src: Path) -> SrcInfo:
        from PIL import Image
        try:
            with Image.open(src) as im:
                frames = getattr(im, "n_frames", 1) or 1
                ico_sizes = len(im.ico.sizes()) if hasattr(im, "ico") else 0
                exif = im.getexif()
                has_exif = any(k != 274 for k in exif.keys()) or bool(im.info.get("exif"))
                partial = False
                if _has_alpha(im) and im.mode in ("RGBA", "LA"):
                    lo, hi = im.getchannel("A").getextrema()
                    partial = lo < 255 and any(v not in (0, 255) for v in (lo, hi)) or (lo == 0 and hi == 255 and self._has_semi(im))
                return SrcInfo(im.mode, im.size, frames, _has_alpha(im), partial, has_exif, bool(im.info.get("icc_profile")),
                               im.mode.startswith("I;16") or im.mode in ("I", "F"), im.mode in ("P", "1", "L"), ico_sizes)
        except Image.DecompressionBombError:
            raise ConversionError(f"The image is larger than the safety limit of {self.settings.max_image_pixels:,} pixels.")
        except Exception as e:
            raise ConversionError(f"Could not read the image: {e}")

    @staticmethod
    def _has_semi(im) -> bool:
        a = im.getchannel("A").resize((64, 64))
        hist = a.histogram()
        return sum(hist[1:255]) > 0

    def _analyze(self, info: SrcInfo, src_id: str, dst_id: str, opts: dict) -> tuple[str, list[str], list[str]]:
        """-> (loss class, warnings, lost-information list)."""
        d = SPECS[dst_id]
        warns: list[str] = []
        lost: list[str] = []
        loss = LOSSY if d.lossy else LOSSLESS
        if dst_id == "webp" and not opts.get("lossless"):
            loss = LOSSY
        if dst_id == "jpeg2000" and not opts.get("lossless", True):
            loss = LOSSY
        if d.lossy or (dst_id == "webp" and not opts.get("lossless")):
            warns.append(f"{dst_id.upper()} compression is lossy: some detail is discarded.")
        if info.has_alpha and not d.alpha:
            warns.append(f"{dst_id.upper()} has no transparency: transparent areas are filled with {opts.get('background', 'white')}.")
            lost.append("transparency")
            loss = LOSSY
        elif info.has_alpha and dst_id == "gif" and info.partial_alpha:
            warns.append("GIF has only on/off transparency: soft edges become hard.")
            lost.append("partial transparency")
            loss = LOSSY
        if info.frames > 1 and src_id != "ico":
            if not d.anim:
                warns.append(f"{dst_id.upper()} cannot store animation or multiple pages: only the first frame is kept.")
                lost.append(f"{info.frames - 1} additional frame(s)")
                loss = LOSSY
        if src_id == "ico" and info.ico_sizes > 1 and dst_id != "ico":
            warns.append(f"The icon holds {info.ico_sizes} sizes; only the largest is converted.")
            lost.append("smaller icon sizes")
        if info.bits16 and not d.bits16:
            warns.append("Bit depth is reduced to 8 bits per channel.")
            lost.append("16-bit precision")
            loss = LOSSY
        if dst_id == "gif" and not info.palette:
            warns.append("GIF is limited to 256 colours: colours are reduced.")
            lost.append("colours beyond 256")
            loss = LOSSY
        if info.mode == "CMYK" and dst_id not in ("jpg", "tiff"):
            warns.append("Converted from CMYK to RGB: print colours may shift.")
            loss = worst_loss(loss, STRUCTURAL)
        if info.has_exif and not d.exif:
            warns.append(f"EXIF metadata (camera, date, GPS) is dropped: {dst_id.upper()} cannot store it.")
            lost.append("EXIF metadata")
            loss = worst_loss(loss, STRUCTURAL)
        if info.has_icc and not d.icc:
            warns.append("The embedded colour profile is dropped; colours may look slightly different.")
            lost.append("ICC colour profile")
            loss = worst_loss(loss, STRUCTURAL)
        if opts.get("max_dimension", 0) and max(info.size) > opts["max_dimension"]:
            warns.append(f"Image is scaled down to {opts['max_dimension']} px on the longest side.")
            lost.append("original resolution")
            loss = LOSSY
        if dst_id == "ico" and max(info.size) > 256:
            warns.append("ICO supports at most 256×256 pixels: the image is scaled down.")
            lost.append("original resolution")
            loss = LOSSY
        if dst_id == "ico" and info.size[0] != info.size[1]:
            warns.append("The image is not square; it is centred on a transparent square for the icon.")
        if src_id not in LOSSLESS_SOURCES and not d.lossy and not (dst_id == "webp" and not opts.get("lossless")):
            warns.append("The source was already lossy; the new file will be larger but will not regain detail.")
        return loss, warns, lost

    def preflight(self, cap, src, options):
        opts = self.merge_options(cap, options)
        info = self._read_info(src)
        loss, warns, _ = self._analyze(info, cap.src, cap.dst, opts)
        return Preflight(loss=loss, warnings=warns, notes=list(cap.notes))

    # ----------------------------------------------------------- conversion
    def convert(self, cap, src, dst, options, ctx: JobContext) -> StepResult:
        from PIL import Image, ImageOps, ImageSequence
        opts = self.merge_options(cap, options)
        spec = SPECS[cap.dst]
        info = self._read_info(src)
        loss, warns, lost = self._analyze(info, cap.src, cap.dst, opts)
        ctx.progress(0.1, "Reading image")
        try:
            with Image.open(src) as im:
                is_anim = info.frames > 1 and cap.src != "ico"
                keep_anim = is_anim and spec.anim
                durations: list[int] = []
                frames: list = []
                if keep_anim:
                    for fr in ImageSequence.Iterator(im):
                        ctx.check_cancel()
                        durations.append(int(fr.info.get("duration", im.info.get("duration", 100)) or 100))
                        frames.append(self._prepare(self._orient(fr.copy(), ImageOps), spec, cap.dst, opts))
                    loop = im.info.get("loop", 0)
                else:
                    im.seek(0)
                    frames = [self._prepare(self._orient(im.copy(), ImageOps), spec, cap.dst, opts)]
                    loop = 0
                exif = None
                try:
                    ex = ImageOps.exif_transpose(im).getexif() if im.getexif() else None
                    if ex is not None:
                        ex.pop(274, None)  # orientation was applied to the pixels
                        exif = ex.tobytes() if len(ex) else None
                except Exception:
                    exif = None
                icc = im.info.get("icc_profile")
        except Image.DecompressionBombError:
            raise ConversionError(f"The image is larger than the safety limit of {self.settings.max_image_pixels:,} pixels.")
        except ConversionError:
            raise
        except Exception as e:
            raise ConversionError(f"Could not read the image: {e}")
        ctx.check_cancel()
        ctx.progress(0.6, f"Writing {cap.dst.upper()}")
        kw: dict = {"format": spec.pil}
        if cap.dst == "jpg":
            kw.update(quality=opts["quality"], optimize=True)
        elif cap.dst == "webp":
            kw.update(lossless=opts["lossless"], quality=opts["quality"], method=4)
        elif cap.dst == "avif":
            kw.update(quality=opts["quality"])
        elif cap.dst == "png":
            kw.update(compress_level=6)
        elif cap.dst == "tiff":
            kw.update(compression="tiff_adobe_deflate")
        elif cap.dst == "jpeg2000":
            kw.update(irreversible=not opts["lossless"])
        elif cap.dst == "ico":
            kw.update(sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256) if s <= max(frames[0].size)] or [frames[0].size])
        if spec.exif and exif:
            kw["exif"] = exif
        if spec.icc and icc:
            kw["icc_profile"] = icc
        if keep_anim and len(frames) > 1:
            kw.update(save_all=True, append_images=frames[1:], duration=durations, loop=loop)
            if cap.dst == "gif":
                kw.update(disposal=2, optimize=False)
        try:
            frames[0].save(dst, **kw)
        except Exception as e:
            raise ConversionError(f"Could not write {cap.dst.upper()}: {e}")
        ctx.progress(1.0, "Done")
        return StepResult(str(dst), warnings=warns, lost=lost, details={"frames": len(frames), "color_mode": frames[0].mode})

    @staticmethod
    def _orient(im, ImageOps):
        try:
            return ImageOps.exif_transpose(im) or im
        except Exception:
            return im

    def _prepare(self, im, spec: Spec, dst_id: str, opts: dict):
        """Bring one frame into a mode the target can store."""
        from PIL import Image
        bg = (255, 255, 255) if opts.get("background", "white") == "white" else (0, 0, 0)
        max_dim = opts.get("max_dimension", 0)
        if max_dim and max(im.size) > max_dim:
            im.thumbnail((max_dim, max_dim), Image.LANCZOS)
        if dst_id == "ico":
            if max(im.size) > 256:
                im.thumbnail((256, 256), Image.LANCZOS)
        mode = im.mode
        alpha = _has_alpha(im)
        if mode in ("I;16", "I;16L", "I;16B", "I;16N", "I", "F") and not spec.bits16:
            im = im.point(lambda v: v / 256).convert("L") if mode.startswith("I") else im.convert("L")
            mode = im.mode
        elif mode in ("I;16L", "I;16B", "I;16N") and spec.bits16:
            im = im.convert("I;16")
            mode = im.mode
        if dst_id == "gif":
            if mode in ("P", "L", "1") and not alpha:
                return im
            rgba = im.convert("RGBA")
            a = rgba.getchannel("A")
            p = rgba.convert("RGB").convert("P", palette=Image.ADAPTIVE, colors=255 if alpha else 256)
            if alpha:
                p.paste(255, a.point(lambda v: 255 if v < 128 else 0))
                p.info["transparency"] = 255
            return p
        if mode == "P":
            im = im.convert("RGBA" if alpha else "RGB")
            mode = im.mode
        if mode in ("PA", "LA", "La", "RGBa"):
            im = im.convert("RGBA")
            mode = "RGBA"
        if mode == "RGBA" and not spec.alpha:
            flat = Image.new("RGB", im.size, bg)
            flat.paste(im, mask=im.getchannel("A"))
            im = flat
            mode = "RGB"
        elif mode in ("L", "RGB", "1") and "transparency" in im.info and not spec.alpha:
            im = im.convert("RGB")
            mode = "RGB"
        if mode in ("CMYK", "YCbCr", "LAB", "HSV") and not (mode == "CMYK" and dst_id in ("jpg", "tiff")):
            im = im.convert("RGB")
            mode = "RGB"
        if dst_id in ("webp", "avif", "qoi") and mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if alpha else "RGB")
        elif dst_id == "pnm" and mode not in ("RGB", "L", "1", "I;16"):
            im = im.convert("RGB")
        elif dst_id == "jpg" and mode not in ("RGB", "L", "CMYK"):
            im = im.convert("RGB")
        elif dst_id in ("png",) and mode not in ("1", "L", "LA", "RGB", "RGBA", "I;16", "I", "P"):
            im = im.convert("RGBA" if alpha else "RGB")
        elif dst_id == "ico" and mode != "RGBA":
            im = im.convert("RGBA")
        elif dst_id == "bmp" and mode not in ("1", "L", "P", "RGB"):
            im = im.convert("RGB")
        elif dst_id == "tga" and mode not in ("L", "LA", "P", "RGB", "RGBA"):
            im = im.convert("RGBA" if alpha else "RGB")
        elif dst_id == "jpeg2000" and mode not in ("L", "LA", "RGB", "RGBA", "I;16"):
            im = im.convert("RGBA" if alpha else "RGB")
        if dst_id == "ico" and im.size[0] != im.size[1]:
            side = max(im.size)
            canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            canvas.paste(im, ((side - im.size[0]) // 2, (side - im.size[1]) // 2))
            im = canvas
        return im

    # --------------------------------------------------------------- verify
    def verify(self, cap, src, dst, ctx) -> list[Finding]:
        from PIL import Image
        out: list[Finding] = []
        try:
            with Image.open(dst) as im:
                im.verify()
            with Image.open(dst) as im:
                im.load()
                size = im.size
                frames = getattr(im, "n_frames", 1)
                has_alpha = "A" in im.getbands() or "transparency" in im.info
            out.append(Finding("ok", f"Output decodes correctly ({size[0]}×{size[1]} px)."))
        except Exception as e:
            return [Finding("fail", f"Output image cannot be decoded: {e}")]
        info = self._read_info(src)
        opts = {}
        if info.frames > 1 and SPECS[cap.dst].anim and cap.src != "ico" and frames != info.frames:
            out.append(Finding("fail", f"Animation frame count changed ({info.frames} → {frames})."))
        if info.has_alpha and SPECS[cap.dst].alpha and cap.dst != "gif" and not has_alpha:
            out.append(Finding("fail", "Transparency was expected to be preserved but is missing in the output."))
        return out
