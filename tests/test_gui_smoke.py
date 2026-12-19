"""Smoke test of the Tk view WITHOUT a display: tkinter is replaced by a mock, so this only proves that the view's own code
(names, keys, branches) runs for every state. It cannot prove how the widgets look or that real Tk accepts the calls."""
import sys
import time
import unittest
from unittest import mock

from PIL import Image

from .helpers import service, tmpdir


class GuiSmoke(unittest.TestCase):
    def test_view_code_paths(self):
        fake = mock.MagicMock()
        fake.font.Font.return_value.metrics.return_value = 18
        mods = {"tkinter": fake, "tkinter.font": fake.font, "tkinter.ttk": fake.ttk, "tkinter.filedialog": fake.filedialog, "tkinter.messagebox": fake.messagebox}
        for name in [m for m in sys.modules if m.startswith("switchyard.gui")]:
            del sys.modules[name]
        with mock.patch.dict(sys.modules, mods):
            from switchyard.gui.app import App
            from PIL import Image as _I
            from pathlib import Path as _P
            icon = _P(__file__).resolve().parent.parent / "assets" / "switchyard.png"
            made_icon = not icon.exists()
            if made_icon:                                            # exercise the icon/logo code path too
                icon.parent.mkdir(exist_ok=True)
                _I.new("RGBA", (64, 64), (47, 91, 234, 255)).save(icon)
            try:
                app = App(service())
            finally:
                if made_icon:
                    icon.unlink()
            d = tmpdir()
            Image.new("RGBA", (30, 30), (1, 2, 3, 255)).save(d / "a.png")
            (d / "notes").write_text("some words\nmore words\n")
            app.session.output_dir = str(tmpdir())
            app.session.add_paths([str(d / "a.png"), str(d / "notes")])
            app.refresh()                                           # inspecting state
            t0 = time.time()
            while time.time() - t0 < 15 and (app.session._pending or any(i.state == "inspecting" for i in app.session.items)):
                app.session.pump(); time.sleep(0.02)
            png = next(i for i in app.session.items if i.name == "a.png")
            txt = next(i for i in app.session.items if i.name == "notes")
            for item in (txt, png):                                 # unconfident file, then confident one
                app.files.selection.return_value = (str(item.id),)
                app.refresh()
            app.session.select_target("png", "jpg")
            t0 = time.time()
            while time.time() - t0 < 10 and app.session.group("png").pre is None:
                app.session.pump(); time.sleep(0.02)
            app.targets.selection.return_value = ("t:jpg",)
            app.refresh(); app.refresh()
            app.session.set_option("png", "quality", 40)
            app.session.start()
            t0 = time.time()
            while time.time() - t0 < 15 and app.session.running:
                app.session.pump(); app.refresh(); time.sleep(0.02)
            app.files.selection.return_value = (str(png.id),)
            app.refresh()
            self.assertEqual(png.state, "done")
            self.assertIsNotNone(png.result)
            app.session.reset_item(png)                              # "Convert again" shows the picker again
            app.refresh()
            self.assertEqual(png.state, "ready")
            for opener in (app._open_help, app._open_history, app._open_settings):
                opener()
            app._toggle_adv(); app._draw_adv(); app._draw_adv(light=True); app._refresh_status()
            app._save_settings()
            app.session.clear(); app.refresh()                       # back to the empty state
            app.session.shutdown()


if __name__ == "__main__":
    unittest.main()
