import re
import unittest
from pathlib import Path

from switchyard.registry import load_registry

ROOT = Path(__file__).resolve().parent.parent


class RegistryTests(unittest.TestCase):
    reg = load_registry()

    def test_every_label_in_filetypes_txt_is_in_the_registry(self):
        """The database must never silently drop a format from the supplied list."""
        text = (ROOT / "data" / "filetypes.txt").read_text(encoding="utf-8-sig")
        labels = []
        for line in text.splitlines():
            if ":" in line:
                labels += [x.strip() for x in line.split(":", 1)[1].split(",") if x.strip()]
        self.assertEqual(len(labels), 149)
        missing = [l for l in labels if l not in self.reg.label_index]
        self.assertEqual(missing, [])
        for l in labels:
            self.assertIn(self.reg.label_index[l], self.reg)

    def test_categories_are_preserved(self):
        self.assertEqual([c["name"] for c in self.reg.categories],
                         ["Images", "Videos", "Audio", "Documents", "Spreadsheets", "Presentations", "Archives", "Subtitles", "E-books", "Vector graphics", "Fonts"])

    def test_cross_category_duplicates_are_one_format(self):
        pdf = self.reg.get("pdf")
        self.assertEqual(set(pdf.categories), {"documents", "presentations", "vector"})
        for fid in ("txt", "html", "chm"):
            self.assertEqual(set(self.reg.get(fid).categories), {"documents", "ebooks"})
        self.assertEqual(self.reg.label_index["JPG"], self.reg.label_index["JPEG"])

    def test_profiles_and_codecs_are_not_confused_with_files(self):
        self.assertEqual(self.reg.get("pdfa").parent, "pdf")
        self.assertEqual(self.reg.get("pdfx").kind, "profile")
        self.assertEqual(self.reg.get("beamer").kind, "source")
        for fid in ("prores", "dnxhd", "dnxhr", "h265", "av1"):
            self.assertEqual(self.reg.get(fid).kind, "codec")
        self.assertEqual(self.reg.get("mp4").kind, "container")

    def test_shared_extensions_are_reported_and_resolved_by_longest_suffix(self):
        self.assertIn("pdf", self.reg.shared_extensions)
        self.assertEqual(self.reg.match_extension("backup.tar.gz")[0].id, "targz")
        self.assertEqual(self.reg.match_extension("notes.txt.gz")[0].id, "gz")
        self.assertEqual(self.reg.base_name("backup.tar.gz", "targz"), "backup")
        self.assertEqual(self.reg.base_name("notes.txt.gz", "gz"), "notes.txt")

    def test_added_formats_are_marked(self):
        added = [f.id for f in self.reg.all() if f.provenance == "added"]
        self.assertEqual(sorted(added), sorted(["targz", "tarbz2", "tarxz"]))

    def test_difficulty_values(self):
        self.assertTrue({f.tier for f in self.reg.all()} <= {"easy", "difficult", "near_impossible"})


if __name__ == "__main__":
    unittest.main()
