import hashlib, io, os, sys, tarfile, threading, time, unittest, zipfile
from pathlib import Path

from switchyard.model import Cancelled, ConversionError, UCError
from switchyard.security import (reserve_unique_path, run_subprocess, safe_member_path, sanitize_filename)
from .helpers import leftover_job_dirs, service, tmpdir


class PathSafetyTests(unittest.TestCase):
    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename("../../etc/passwd"), "passwd")
        self.assertEqual(sanitize_filename("C:\\Windows\\evil.exe"), "evil.exe")
        self.assertEqual(sanitize_filename("a<b>:c|d?.txt"), "a_b__c_d_.txt")
        self.assertNotIn(sanitize_filename("con.txt").lower(), ("con.txt",))
        self.assertTrue(sanitize_filename("").startswith("file"))

    def test_safe_member_path(self):
        for bad in ("../x", "a/../../x", "/etc/passwd", "C:/x", "C:\\x", "a\x00b", "", "..", "dir/../../x"):
            self.assertIsNone(safe_member_path(bad), bad)
        self.assertEqual(str(safe_member_path("a/b/./c.txt")), "a/b/c.txt")
        self.assertEqual(str(safe_member_path("a\\b\\c.txt")), "a/b/c.txt")

    def test_reserve_never_overwrites(self):
        d = tmpdir()
        (d / "out.png").write_bytes(b"original")
        a = reserve_unique_path(d, "out.png")
        b = reserve_unique_path(d, "out.png")
        self.assertEqual((d / "out.png").read_bytes(), b"original")
        self.assertEqual({a.name, b.name}, {"out (1).png", "out (2).png"})
        self.assertEqual(reserve_unique_path(d, "x.tar.gz").name, "x.tar.gz")
        self.assertEqual(reserve_unique_path(d, "x.tar.gz").name, "x (1).tar.gz")

    def test_subprocess_timeout_and_cancel(self):
        t0 = time.time()
        with self.assertRaises(ConversionError):
            run_subprocess([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)
        self.assertLess(time.time() - t0, 10)
        ev = threading.Event()
        threading.Timer(0.5, ev.set).start()
        with self.assertRaises(Cancelled):
            run_subprocess([sys.executable, "-c", "import time; time.sleep(30)"], timeout=60, cancel=ev)


class ArchiveSafetyTests(unittest.TestCase):
    def setUp(self):
        self.svc = service()
        self.d = tmpdir()
        self.out = tmpdir()

    def convert(self, p, src, dst):
        return self.svc.convert(p, src, dst, {}, str(self.out))

    def test_zip_slip_entries_are_skipped_not_extracted(self):
        p = self.d / "evil.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("ok.txt", "fine")
            z.writestr("../../escaped.txt", "bad")
            z.writestr("/abs/path.txt", "bad")
            z.writestr("dir/../../x.txt", "bad")
        r = self.convert(p, "zip", "targz")
        self.assertTrue(any("unsafe" in w for w in r["warnings"]))
        with tarfile.open(r["output_path"]) as t:
            self.assertEqual(t.getnames(), ["ok.txt"])
        self.assertFalse((self.out.parent / "escaped.txt").exists())

    def test_tar_links_and_traversal_are_skipped(self):
        p = self.d / "evil.tar"
        with tarfile.open(p, "w") as t:
            ti = tarfile.TarInfo("good.txt"); ti.size = 2; t.addfile(ti, io.BytesIO(b"hi"))
            sl = tarfile.TarInfo("link"); sl.type = tarfile.SYMTYPE; sl.linkname = "/etc/passwd"; t.addfile(sl)
            tr = tarfile.TarInfo("../../evil.txt"); tr.size = 1; t.addfile(tr, io.BytesIO(b"x"))
        r = self.convert(p, "tar", "zip")
        with zipfile.ZipFile(r["output_path"]) as z:
            self.assertEqual(z.namelist(), ["good.txt"])
        self.assertTrue(r["warnings"])

    def test_archive_size_limit(self):
        s = self.svc.settings
        old = s.max_archive_bytes
        s.max_archive_bytes = 1000
        try:
            p = self.d / "big.zip"
            with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("zeros.bin", b"\0" * 100_000)
            with self.assertRaises(ConversionError) as cm:
                self.convert(p, "zip", "tar")
            self.assertIn("refusing", str(cm.exception))
        finally:
            s.max_archive_bytes = old

    def test_damaged_archive_reports_error_and_creates_nothing(self):
        p = self.d / "broken.zip"
        p.write_bytes(b"PK\x03\x04" + b"garbage" * 20)
        before = set(self.out.iterdir())
        with self.assertRaises(UCError):
            self.convert(p, "zip", "tar")
        self.assertEqual(set(self.out.iterdir()), before)


class OriginalsAndCleanupTests(unittest.TestCase):
    def test_original_untouched_output_never_overwrites_and_temp_cleaned(self):
        from PIL import Image
        svc = service()
        d, out = tmpdir(), tmpdir()
        src = d / "pic.png"
        Image.new("RGBA", (30, 30), (1, 2, 3, 255)).save(src)
        h = hashlib.sha256(src.read_bytes()).hexdigest()
        before = leftover_job_dirs()
        r1 = svc.convert(src, "png", "jpg", {}, str(out))
        r2 = svc.convert(src, "png", "jpg", {}, str(out))
        self.assertNotEqual(r1["output_path"], r2["output_path"])
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["pic (1).jpg", "pic.jpg"])
        self.assertEqual(hashlib.sha256(src.read_bytes()).hexdigest(), h)
        # converting into the folder that holds the original with the same extension must not clobber it either
        r3 = svc.convert(src, "png", "tiff", {}, str(d))
        self.assertTrue(src.exists() and hashlib.sha256(src.read_bytes()).hexdigest() == h)
        self.assertEqual(leftover_job_dirs(), before, "work directories were not cleaned up")

    def test_failed_conversion_leaves_no_output_and_cleans_up(self):
        svc = service()
        d, out = tmpdir(), tmpdir()
        bad = d / "trunc.png"
        from PIL import Image
        b = io.BytesIO(); Image.new("RGB", (64, 64), "red").save(b, "PNG")
        bad.write_bytes(b.getvalue()[:60])        # valid signature, truncated body
        before = leftover_job_dirs()
        with self.assertRaises(UCError):
            svc.convert(bad, "png", "jpg", {}, str(out))
        self.assertEqual(list(out.iterdir()), [])
        self.assertEqual(leftover_job_dirs(), before)

    def test_cancel_before_start(self):
        from PIL import Image
        svc = service()
        d, out = tmpdir(), tmpdir()
        src = d / "p.png"; Image.new("RGB", (10, 10)).save(src)
        ev = threading.Event(); ev.set()
        with self.assertRaises(Cancelled):
            svc.convert(src, "png", "jpg", {}, str(out), None, None, ev)
        self.assertEqual(list(out.iterdir()), [])

    def test_empty_and_missing_input(self):
        svc = service()
        d = tmpdir()
        (d / "empty.png").write_bytes(b"")
        with self.assertRaises(UCError):
            svc.inspect(d / "empty.png")
        with self.assertRaises(UCError):
            svc.inspect(d / "nope.png")
        with self.assertRaises(UCError):
            svc.inspect(d)


if __name__ == "__main__":
    unittest.main()


class RenameAndIconTests(unittest.TestCase):
    def test_old_app_data_is_copied_once_to_the_new_folder(self):
        import json
        import tempfile
        from unittest import mock
        from switchyard import settings
        base = Path(tempfile.mkdtemp(prefix="switchyard-test-base-"))
        old = base / "UltimateConverter"
        old.mkdir()
        (old / "settings.json").write_text(json.dumps({"output_dir": str(Path.home() / "UltimateConverter" / "Converted"), "theme": "dark"}))
        (old / "history.db").write_bytes(b"history")
        (old / "uploads").mkdir()
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(settings, "_base_dir", return_value=base):
            os.environ.pop("SWITCHYARD_HOME", None)
            home = settings.app_home()
            self.assertEqual(home, base / "Switchyard")
            self.assertEqual((home / "history.db").read_bytes(), b"history")
            cfg = json.loads((home / "settings.json").read_text())
            self.assertEqual(cfg["theme"], "dark")
            self.assertIn("Switchyard", cfg["output_dir"])
            self.assertNotIn("UltimateConverter", cfg["output_dir"])
            self.assertFalse((home / "uploads").exists())
            self.assertTrue(old.exists(), "the old folder must be left untouched")
            (home / "history.db").write_bytes(b"newer")
            self.assertEqual(settings.app_home(), home)          # second call must not migrate again
            self.assertEqual((home / "history.db").read_bytes(), b"newer")

    def test_missing_icon_is_not_an_error(self):
        from switchyard.paths import asset
        self.assertEqual(asset("does-not-exist.ico"), "")
