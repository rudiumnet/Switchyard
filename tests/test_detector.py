import gzip, io, tarfile, unittest, zipfile
from pathlib import Path

from PIL import Image

from switchyard.detector import Detector, RECOGNIZED_IDS
from switchyard.registry import load_registry
from .helpers import tmpdir

det = Detector()


class DetectorTests(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()

    def w(self, name, data):
        p = self.d / name
        p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return p

    def fmt(self, p):
        return det.detect(p)

    def test_images_by_signature_not_extension(self):
        for pil, fid in (("PNG", "png"), ("JPEG", "jpg"), ("GIF", "gif"), ("BMP", "bmp"), ("TIFF", "tiff"), ("WEBP", "webp")):
            b = io.BytesIO()
            Image.new("RGB", (8, 8), "red").save(b, pil)
            p = self.w("mystery.dat", b.getvalue())
            r = self.fmt(p)
            self.assertEqual(r.format_id, fid, pil)
            self.assertTrue(r.confident)

    def test_misleading_extension_is_reported_and_ignored(self):
        b = io.BytesIO(); Image.new("RGB", (8, 8)).save(b, "JPEG")
        r = self.fmt(self.w("photo.png", b.getvalue()))
        self.assertEqual(r.format_id, "jpg")
        self.assertIs(r.extension_matches, False)
        self.assertTrue(any("extension" in w for w in r.warnings))

    def test_missing_extension(self):
        b = io.BytesIO(); Image.new("RGB", (8, 8)).save(b, "PNG")
        r = self.fmt(self.w("noext", b.getvalue()))
        self.assertEqual(r.format_id, "png")
        self.assertIsNone(r.extension_matches)

    def test_unknown_data_is_not_guessed(self):
        r = self.fmt(self.w("random.bin", bytes(range(256)) * 4))
        self.assertIsNone(r.format_id)
        self.assertFalse(r.confident)

    def test_zip_family_by_container_inspection(self):
        def z(name, files):
            p = self.d / name
            with zipfile.ZipFile(p, "w") as zf:
                for n, c in files.items():
                    zf.writestr(n, c)
            return p
        self.assertEqual(self.fmt(z("a.zip", {"x.txt": "hi"})).format_id, "zip")
        self.assertEqual(self.fmt(z("a.bin", {"[Content_Types].xml": "<Types/>", "word/document.xml": "<x/>"})).format_id, "docx")
        self.assertEqual(self.fmt(z("a.bin", {"[Content_Types].xml": "<Types/>", "xl/workbook.xml": "<x/>"})).format_id, "xlsx")
        self.assertEqual(self.fmt(z("a.bin", {"[Content_Types].xml": "<Types/>", "ppt/presentation.xml": "<x/>"})).format_id, "pptx")
        self.assertEqual(self.fmt(z("a.bin", {"[Content_Types].xml": 'macroEnabled', "word/document.xml": "<x/>"})).format_id, "docm")
        self.assertEqual(self.fmt(z("a.bin", {"mimetype": "application/vnd.oasis.opendocument.text"})).format_id, "odt")
        self.assertEqual(self.fmt(z("a.bin", {"mimetype": "application/epub+zip"})).format_id, "epub")

    def test_gzip_with_tar_inside_is_targz(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            ti = tarfile.TarInfo("a.txt"); ti.size = 3; t.addfile(ti, io.BytesIO(b"abc"))
        p = self.w("x.bin", gzip.compress(buf.getvalue()))
        self.assertEqual(self.fmt(p).format_id, "targz")
        self.assertEqual(self.fmt(self.w("y.bin", gzip.compress(b"just text" * 100))).format_id, "gz")

    def test_text_formats(self):
        self.assertEqual(self.fmt(self.w("a.txt", "1\n00:00:01,000 --> 00:00:02,000\nHi\n")).format_id, "srt")
        self.assertEqual(self.fmt(self.w("b.txt", "WEBVTT\n\n00:01.000 --> 00:02.000\nHi\n")).format_id, "vtt")
        self.assertEqual(self.fmt(self.w("c.txt", "[Script Info]\nScriptType: v4.00+\n")).format_id, "ass")
        self.assertEqual(self.fmt(self.w("d.txt", "<!DOCTYPE html><html><body>x</body></html>")).format_id, "html")
        self.assertEqual(self.fmt(self.w("e.txt", '<svg xmlns="http://www.w3.org/2000/svg"></svg>')).format_id, "svg")
        r = self.fmt(self.w("f.csv", "a,b,c\n1,2,3\n4,5,6\n"))
        self.assertEqual(r.format_id, "csv"); self.assertTrue(r.confident)
        self.assertEqual(self.fmt(self.w("g.tsv", "a\tb\n1\t2\n3\t4\n")).format_id, "tsv")

    def test_plain_text_is_low_confidence_without_extension_hint(self):
        r = self.fmt(self.w("notes", "just some words here\nand more words\n"))
        self.assertEqual(r.format_id, "txt")
        self.assertFalse(r.confident, "plain text must be confirmed by the user, not silently assumed")

    def test_mp3_vs_aac_frame_sync_needs_extension_to_be_confident(self):
        r = self.fmt(self.w("s.aac", bytes([0xFF, 0xF1, 0x50, 0x80]) + bytes(200)))
        self.assertEqual(r.format_id, "aac")
        self.assertTrue(r.confident)
        r = self.fmt(self.w("noext", bytes([0xFF, 0xF1, 0x50, 0x80]) + bytes(200)))
        self.assertFalse(r.confident)

    def test_recognized_ids_exist_in_registry(self):
        reg = load_registry()
        self.assertEqual([i for i in RECOGNIZED_IDS if i not in reg], [])


if __name__ == "__main__":
    unittest.main()
