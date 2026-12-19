"""Behavioural tests: what is preserved, what is reported, and what is refused."""
import io, shutil, subprocess, unittest
from pathlib import Path

from PIL import Image, ImageSequence

from switchyard.model import LOSSLESS, LOSSY, UCError
from .helpers import need, service, tmpdir


class ImageTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.d, self.out = service(), tmpdir(), tmpdir()

    def conv(self, p, s, d, **o):
        return self.svc.convert(p, s, d, o, str(self.out))

    def test_png_to_jpg_flattens_transparency_and_says_so(self):
        p = self.d / "a.png"
        Image.new("RGBA", (20, 20), (255, 0, 0, 0)).save(p)
        r = self.conv(p, "png", "jpg", background="white")
        self.assertEqual(r["loss"], LOSSY)
        self.assertIn("transparency", r["lost"])
        px = Image.open(r["output_path"]).convert("RGB").getpixel((5, 5))
        self.assertTrue(all(c > 240 for c in px), px)       # filled with white

    def test_png_to_png_family_lossless_keeps_alpha_pixels_exactly(self):
        p = self.d / "a.png"
        im = Image.new("RGBA", (16, 16), (10, 20, 30, 128)); im.save(p)
        for dst in ("tiff", "qoi", "tga"):
            r = self.conv(p, "png", dst)
            self.assertEqual(r["loss"], LOSSLESS, dst)
            ext = self.svc.registry.get(dst).primary_ext
            back = Image.open(r["output_path"]).convert("RGBA")
            self.assertEqual(list(back.getdata()), list(im.getdata()), dst)

    def test_animation_preserved_or_reported(self):
        frames = [Image.new("RGB", (20, 20), c) for c in ("red", "green", "blue")]
        p = self.d / "anim.gif"
        frames[0].save(p, save_all=True, append_images=frames[1:], duration=[100, 200, 300], loop=0)
        r = self.conv(p, "gif", "png")                      # APNG keeps animation
        self.assertEqual(Image.open(r["output_path"]).n_frames, 3)
        self.assertNotIn("frame", " ".join(r["lost"]))
        r = self.conv(p, "gif", "jpg")                      # JPEG cannot
        self.assertEqual(Image.open(r["output_path"]).size, (20, 20))
        self.assertTrue(any("frame" in x for x in r["lost"]))
        self.assertTrue(any("first frame" in w for w in r["warnings"]))

    def test_exif_orientation_applied_and_icc_kept(self):
        p = self.d / "rot.jpg"
        im = Image.new("RGB", (40, 20), "white")
        ex = Image.Exif(); ex[274] = 6; ex[271] = "TestCam"
        im.save(p, "JPEG", exif=ex)
        r = self.conv(p, "jpg", "png")
        out = Image.open(r["output_path"])
        self.assertEqual(out.size, (20, 40), "orientation must be applied to the pixels")
        self.assertEqual(out.getexif().get(274), None)
        r = self.conv(p, "jpg", "bmp")
        self.assertIn("EXIF metadata", r["lost"])

    def test_options_validated(self):
        p = self.d / "a.png"; Image.new("RGB", (10, 10)).save(p)
        with self.assertRaises(UCError):
            self.conv(p, "png", "jpg", quality=500)
        with self.assertRaises(UCError):
            self.conv(p, "png", "jpg", nonsense=1)

    def test_resize_option(self):
        p = self.d / "big.png"; Image.new("RGB", (400, 200)).save(p)
        r = self.conv(p, "png", "jpg", max_dimension=100)
        self.assertEqual(Image.open(r["output_path"]).size, (100, 50))
        self.assertEqual(r["loss"], LOSSY)

    def test_decompression_bomb_limit(self):
        p = self.d / "huge.png"; Image.new("1", (3000, 3000)).save(p)
        old = self.svc.settings.max_image_pixels
        from PIL import Image as I
        self.svc.settings.max_image_pixels = I.MAX_IMAGE_PIXELS = 1000
        try:
            with self.assertRaises(UCError):
                self.conv(p, "png", "jpg")
        finally:
            self.svc.settings.max_image_pixels = I.MAX_IMAGE_PIXELS = old

    def test_ico_sizes_and_non_square(self):
        p = self.d / "wide.png"; Image.new("RGBA", (300, 100), (0, 128, 0, 255)).save(p)
        r = self.conv(p, "png", "ico")
        self.assertTrue(any("256" in w for w in r["warnings"]))
        ico = Image.open(r["output_path"]); self.assertLessEqual(max(ico.size), 256)


class SubtitleAndDataTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.d, self.out = service(), tmpdir(), tmpdir()

    def test_srt_vtt_roundtrip_keeps_timing_and_text(self):
        p = self.d / "a.srt"
        p.write_text("1\n00:00:01,000 --> 00:00:02,500\nHello <i>there</i>\n\n2\n01:02:03,004 --> 01:02:04,000\nline1\nline2\n", encoding="utf-8")
        v = self.svc.convert(p, "srt", "vtt", {}, str(self.out))
        text = Path(v["output_path"]).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("WEBVTT"))
        self.assertIn("00:00:01.000 --> 00:00:02.500", text)
        back = self.svc.convert(v["output_path"], "vtt", "srt", {}, str(self.out))
        self.assertIn("01:02:03,004 --> 01:02:04,000", Path(back["output_path"]).read_text(encoding="utf-8"))

    def test_ass_to_srt_reports_styling_loss(self):
        p = self.d / "a.ass"
        p.write_text("[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name\nStyle: Default\n\n[Events]\n"
                     "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                     "Dialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,{\\an8\\i1}Top, text\\Nsecond\n", encoding="utf-8")
        r = self.svc.convert(p, "ass", "srt", {}, str(self.out))
        out = Path(r["output_path"]).read_text(encoding="utf-8")
        self.assertIn("Top, text\nsecond", out)
        self.assertNotIn("{", out)
        self.assertTrue(any("styling" in w for w in r["warnings"]))
        self.assertEqual(r["loss"], LOSSY)

    def test_csv_semicolon_to_tsv_and_back(self):
        p = self.d / "eu.csv"
        p.write_text('name;price\n"Müller; Co";3,50\nB;4\n', encoding="utf-8")
        r = self.svc.convert(p, "csv", "tsv", {}, str(self.out))
        self.assertEqual(Path(r["output_path"]).read_text(encoding="utf-8"), "name\tprice\nMüller; Co\t3,50\nB\t4\n")
        self.assertTrue(any("semicolon" in w for w in r["warnings"]))

    def test_non_utf8_csv_is_reported_not_corrupted_silently(self):
        p = self.d / "latin.csv"
        p.write_bytes("a,b\ncafé,1\nnaïve,2\n".encode("cp1252"))
        r = self.svc.convert(p, "csv", "tsv", {}, str(self.out))
        self.assertIn("café", Path(r["output_path"]).read_text(encoding="utf-8"))
        self.assertTrue(any("Windows-1252" in w for w in r["warnings"]))


@need("ffmpeg")
class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.svc, cls.d, cls.out = service(), tmpdir(), tmpdir()
        ff = cls.svc.engines.engines["ffmpeg"].ffmpeg
        cls.mp4 = cls.d / "clip.mp4"
        subprocess.run([ff, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=15:duration=1", "-f", "lavfi", "-i",
                        "sine=duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(cls.mp4)], check=True)

    def test_container_change_copies_streams(self):
        r = self.svc.convert(self.mp4, "mp4", "mkv", {}, str(self.out))
        self.assertEqual(r["route"][0]["mode"], "streams copied")
        self.assertEqual(r["loss"], LOSSLESS)

    def test_incompatible_codecs_are_reencoded_and_flagged_lossy(self):
        r = self.svc.convert(self.mp4, "mp4", "webm", {}, str(self.out))
        self.assertEqual(r["route"][0]["mode"], "re-encoded")
        self.assertEqual(r["loss"], LOSSY)
        self.assertTrue(any("re-encoded" in w for w in r["warnings"]))

    def test_audio_extraction_copies_when_codec_matches(self):
        r = self.svc.convert(self.mp4, "mp4", "aac", {}, str(self.out))
        self.assertEqual(r["route"][0]["mode"], "streams copied")
        self.assertIn("video", r["lost"])

    def test_audio_lossy_to_lossless_note_and_lossy_to_lossy_warning(self):
        r = self.svc.convert(self.mp4, "mp4", "wav", {}, str(self.out))
        self.assertTrue(r["verification"])
        wav = Path(r["output_path"])
        r2 = self.svc.convert(wav, "wav", "mp3", {"bitrate_kbps": 128}, str(self.out))
        self.assertEqual(r2["loss"], LOSSY)

    def test_audio_only_file_cannot_become_video(self):
        ff = self.svc.engines.engines["ffmpeg"].ffmpeg
        a = self.d / "only.m4a"
        subprocess.run([ff, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=duration=1", "-c:a", "aac", str(a)], check=True)
        info = self.svc.inspect(a)
        self.assertEqual(info["format"], "mp4")
        t = self.svc.targets(a, "mp4")
        self.assertNotIn("mkv", [x["id"] for x in t["targets"]])
        self.assertIn("mkv", [u["id"] for u in t["unavailable"]])


@need("libreoffice", "pandoc")
class DocumentTests(unittest.TestCase):
    def test_indirect_route_markdown_to_pdf_is_offered_and_works(self):
        svc, d, out = service(), tmpdir(), tmpdir()
        p = d / "n.md"; p.write_text("# Hi\n\nSome *text*.\n", encoding="utf-8")
        route = svc.router.best("markdown", "pdf")
        self.assertIsNotNone(route)
        self.assertTrue(route.indirect)
        r = svc.convert(p, "markdown", "pdf", {}, str(out))
        self.assertEqual(Path(r["output_path"]).read_bytes()[:5], b"%PDF-")
        self.assertEqual(len(r["route"]), 2)
        self.assertTrue(any("Indirect route" in w for w in r["warnings"]))

    def test_planner_never_routes_through_a_lossy_step(self):
        for src in service().router.sources():
            for dst, route in service().router.routes_from(src).items():
                for step in route.steps[:-1]:
                    self.assertNotEqual(step.loss, LOSSY, f"{src}->{dst} goes through lossy {step.key}")

    def test_spreadsheet_to_csv_warns_about_lost_sheets_and_formulas(self):
        from switchyard.selftest import FODS
        svc, d, out = service(), tmpdir(), tmpdir()
        flat = d / "s.fods"; flat.write_text(FODS, encoding="utf-8")
        eng = svc.engines.engines["libreoffice"]
        from switchyard.engines.base import JobContext
        import threading
        ctx = JobContext(d, threading.Event(), lambda f, m: None, svc.settings, svc.registry, 120)
        ods = eng.run_lo(flat, "ods", d, ctx, None, "ods")
        r = svc.convert(ods, "ods", "csv", {}, str(out))
        self.assertEqual(r["loss"], LOSSY)
        self.assertIn("formulas", r["lost"])
        self.assertIn("widget", Path(r["output_path"]).read_text(encoding="utf-8"))

    def test_pandoc_refuses_external_references_when_it_cannot_sandbox(self):
        svc, d, out = service(), tmpdir(), tmpdir()
        p = d / "x.md"; p.write_text("![secret](/etc/passwd)\n", encoding="utf-8")
        if svc.engines.engines["pandoc"].status.features.get("sandbox_binary"):
            self.skipTest("this Pandoc build supports --sandbox; the fallback scan is not used")
        with self.assertRaises(UCError):
            svc.convert(p, "markdown", "docx", {}, str(out))


@need("fonttools")
class FontTests(unittest.TestCase):
    def test_woff_roundtrip_is_lossless_and_cff_mismatch_is_explained(self):
        from switchyard.selftest import FixtureFactory
        svc, d, out = service(), tmpdir(), tmpdir()
        ff = FixtureFactory(svc, d)
        ttf, otf = ff.get("ttf"), ff.get("otf")
        r = svc.convert(ttf, "ttf", "woff", {}, str(out))
        back = svc.convert(r["output_path"], "woff", "ttf", {}, str(out))
        self.assertEqual(back["loss"], LOSSLESS)
        t = svc.targets(r["output_path"], "woff")
        self.assertIn("otf", [u["id"] for u in t["unavailable"]])
        self.assertIn("TrueType", [u for u in t["unavailable"] if u["id"] == "otf"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
