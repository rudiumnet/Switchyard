"""The desktop UI's logic, tested without any window."""
import time
import unittest
from pathlib import Path

from PIL import Image

from switchyard.gui.session import Session
from .helpers import service, tmpdir


def wait(session, cond, timeout=20.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        session.pump()
        if cond():
            return True
        time.sleep(0.02)
    return False


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.s = Session(service())
        self.d, self.out = tmpdir(), tmpdir()
        self.s.output_dir = str(self.out)

    def tearDown(self):
        self.s.shutdown()

    def make_png(self, name="a.png", size=(20, 20)):
        p = self.d / name
        Image.new("RGBA", size, (5, 6, 7, 255)).save(p)
        return str(p)

    def test_add_detect_choose_convert(self):
        p1, p2 = self.make_png("a.png"), self.make_png("b.png")
        self.assertEqual(self.s.add_paths([p1, p2, p1]), 2)          # duplicate ignored
        self.assertTrue(wait(self.s, lambda: all(i.state == "ready" for i in self.s.items) and self.s.group("png").targets))
        self.assertTrue(all(i.format == "png" and i.confident for i in self.s.items))
        self.assertIn("jpg", [t["id"] for t in self.s.group("png").targets])
        self.assertEqual(self.s.convertible(), [])
        self.s.select_target("png", "jpg")
        self.assertTrue(wait(self.s, lambda: self.s.group("png").pre is not None))
        self.s.set_option("png", "quality", 50)
        self.assertTrue(wait(self.s, lambda: self.s.group("png").options == {"quality": 50}))
        self.assertEqual(self.s.start(), 2)
        self.assertTrue(wait(self.s, lambda: not self.s.running and not self.s._pending))
        self.assertEqual([i.state for i in self.s.items], ["done", "done"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["a.jpg", "b.jpg"])
        self.assertEqual(self.s.summary(), "2 converted")
        self.assertEqual(self.s.overall_progress(), 1.0)

    def test_stale_preflight_answers_are_discarded(self):
        p = self.make_png()
        self.s.add_paths([p])
        wait(self.s, lambda: self.s.group("png").targets)
        self.s.select_target("png", "jpg")
        self.s.select_target("png", "bmp")
        wait(self.s, lambda: not self.s._pending)
        self.assertEqual(self.s.group("png").pre["id"], "bmp")

    def test_uncertain_file_needs_confirmation(self):
        p = self.d / "notes"
        p.write_text("just some words\nand more words\n")
        self.s.add_paths([str(p)])
        self.assertTrue(wait(self.s, lambda: self.s.items[0].state == "ready"))
        it = self.s.items[0]
        self.assertFalse(it.confident)
        self.assertEqual(self.s.convertible(), [])
        self.s.confirm_format(it, "markdown")
        self.assertTrue(wait(self.s, lambda: it.state == "ready" and it.confident))
        self.assertTrue(wait(self.s, lambda: self.s.group("markdown").targets is not None))

    def test_errors_are_reported_per_file(self):
        self.s.add_paths([str(self.d / "missing.png")])
        self.assertTrue(wait(self.s, lambda: self.s.items[0].state == "error"))
        self.assertIn("not found", self.s.items[0].error.lower())

    def test_convert_again_after_done(self):
        self.s.add_paths([self.make_png()])
        wait(self.s, lambda: self.s.group("png").targets)
        self.s.select_target("png", "bmp")
        wait(self.s, lambda: self.s.group("png").pre)
        self.s.start()
        self.assertTrue(wait(self.s, lambda: not self.s.running))
        it = self.s.items[0]
        self.assertEqual(it.state, "done")
        self.s.reset_item(it)
        self.assertEqual((it.state, it.result, it.job), ("ready", None, None))
        self.assertEqual(len(self.s.convertible()), 1)
        self.s.start()
        self.assertTrue(wait(self.s, lambda: not self.s.running))
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["a (1).bmp", "a.bmp"])

    def test_plain_language_overview_matches_what_really_converts(self):
        from switchyard.gui.session import missing_features, supported_overview
        ov = {r["category"]: r for r in supported_overview(service())}
        self.assertIn(".png", " ".join(ov["Images"]["from"]))
        self.assertIn(".jpg .jpeg", ov["Images"]["to"])
        self.assertNotIn("Vector graphics", ov)                      # nothing converts there yet: not advertised
        all_ext = " ".join(" ".join(r["from"] + r["to"]) for r in ov.values())
        for never in (".raw", ".cr2", ".psd", ".heic", ".rar", ".7z"):
            self.assertNotIn(never + " ", all_ext + " ")
        self.assertIsInstance(missing_features(service()), list)

    def test_folder_add_and_cancel(self):
        for i in range(3):
            self.make_png(f"f{i}.png")
        self.assertEqual(self.s.add_folder(str(self.d)), 3)
        wait(self.s, lambda: self.s.group("png").targets)
        self.s.select_target("png", "tiff")
        wait(self.s, lambda: self.s.group("png").pre)
        self.s.start()
        self.s.cancel()
        self.assertTrue(wait(self.s, lambda: not self.s.running))
        self.assertTrue(all(i.state in ("done", "cancelled") for i in self.s.items))


if __name__ == "__main__":
    unittest.main()
