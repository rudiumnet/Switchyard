"""The desktop window. All logic lives in session.py; this file only builds widgets and draws state.

Design: one calm screen. A header with History / Settings / ? buttons, a drop area that becomes a two-card workspace
(files on the left, "Convert to" on the right) and an action bar at the bottom. Technical details (components, self-test,
verification) are hidden under Settings -> Advanced.

Tkinter ships with the standard Python installer on Windows and macOS, so there is nothing extra to install.
Drag-and-drop works if the optional `tkinterdnd2` package is installed.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from ..model import UCError
from ..paths import asset
from ..service import Service
from .session import Item, Session, missing_features, open_path, supported_overview

log = logging.getLogger("switchyard.gui")

LIGHT = dict(bg="#F3F5F8", card="#FFFFFF", border="#E3E7ED", text="#101828", sub="#667085", accent="#2F5BEA", accent_hover="#2447C4",
             accent_fg="#FFFFFF", accent_soft="#E8EEFE", btn="#EDF0F5", btn_hover="#E1E6EE", field="#F6F8FA", ok="#127A3E", warn="#A15C00",
             bad="#C0372B", ok_bg="#E3F5EA", warn_bg="#FDF1DC", bad_bg="#FCE8E5", disabled="#A8B0BD")
DARK = dict(bg="#0E1217", card="#171D25", border="#27303B", text="#E8ECF1", sub="#93A0AE", accent="#7B97FF", accent_hover="#9BB0FF",
            accent_fg="#0B1020", accent_soft="#1E2A4D", btn="#222A35", btn_hover="#2C3643", field="#10151B", ok="#5CCB88", warn="#F0B24E",
            bad="#FF8A7D", ok_bg="#133022", warn_bg="#36270F", bad_bg="#3A1A16", disabled="#566170")

QUALITY = {"lossless": "No quality loss", "structural": "Layout may change", "lossy": "Some quality loss"}


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def system_is_dark() -> bool:
    try:
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
        if sys.platform == "darwin":
            r = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True, timeout=2)
            return "dark" in r.stdout.lower()
    except Exception:  # noqa: BLE001 - fall back to light
        pass
    return False


try:  # optional drag-and-drop
    from tkinterdnd2 import DND_FILES, TkinterDnD  # type: ignore
except Exception:  # noqa: BLE001
    DND_FILES, TkinterDnD = None, None


class App:
    def __init__(self, svc: Service):
        self.svc = svc
        self.dnd = TkinterDnD is not None
        self.root = TkinterDnD.Tk() if self.dnd else tk.Tk()
        self.root.title("Switchyard")
        self.root.geometry("1120x760")
        self.root.minsize(960, 640)
        self.root.report_callback_exception = self._on_error
        mode = svc.settings.theme
        self.dark = system_is_dark() if mode == "auto" else mode == "dark"
        self.c = DARK if self.dark else LIGHT
        self.session = Session(svc, on_change=self._mark)
        self._dirty = True
        self._updating = False
        self._has_items: bool | None = None
        self._tsig = self._dsig = self._osig = None
        self._last_status = 0.0
        self.cur_item: Item | None = None
        self._confirm_map: dict[str, str] = {}
        self._win: dict[str, tk.Toplevel] = {}
        self._set_icon()
        self._init_style()
        self._build_header()
        self._build_footer()
        self._build_body()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.bind("<Control-o>", lambda e: self.add_files())
        if svc.settings.auto_selftest and not svc.verified.current:
            svc.start_selftest()
        self.root.after(100, self._tick)

    # ------------------------------------------------------------ plumbing
    def _mark(self):
        self._dirty = True

    def _on_error(self, exc, val, tb):
        log.error("UI error", exc_info=(exc, val, tb))
        messagebox.showerror("Something went wrong", f"{val}\n\nDetails were written to the log file.")

    def _tick(self):
        try:
            self.session.pump()
            if self._dirty:
                self._dirty = False
                self.refresh()
            if time.time() - self._last_status > 1.0:
                self._last_status = time.time()
                self._refresh_status()
        finally:
            self.root.after(100, self._tick)

    def _close(self):
        if self.session.running and not messagebox.askyesno("Quit", "Conversions are still running. Stop them and quit?"):
            return
        self.session.shutdown()
        self.svc.shutdown()
        self.root.destroy()

    def run(self) -> int:
        self.root.mainloop()
        return 0

    def _set_icon(self):
        """Window/taskbar icon from assets/switchyard.ico (Windows) or switchyard.png. Missing files are simply skipped."""
        try:
            ico = asset("switchyard.ico") if sys.platform == "win32" else ""
            if ico:
                self.root.iconbitmap(default=ico)
                return
            png = asset("switchyard.png")
            if png:
                self._icon_img = tk.PhotoImage(file=png)
                self.root.iconphoto(True, self._icon_img)
        except Exception:  # noqa: BLE001 - a broken icon must never stop the app
            log.debug("could not set the window icon", exc_info=True)

    def _logo(self, size: int = 40):
        """Small logo for the header, or None if there is no icon file (or Pillow's Tk support is missing)."""
        png = asset("switchyard.png")
        if not png:
            return None
        try:
            from PIL import Image, ImageTk
            im = Image.open(png).convert("RGBA").resize((size, size), Image.LANCZOS)
            self._logo_img = ImageTk.PhotoImage(im)
            return self._logo_img
        except Exception:  # noqa: BLE001
            return None

    # --------------------------------------------------------------- style
    def _init_style(self):
        c = self.c
        base = tkfont.nametofont("TkDefaultFont")
        fam = base.actual("family")
        base.configure(family=fam, size=10)
        for n in ("TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont"):
            try:
                tkfont.nametofont(n).configure(family=fam)
            except tk.TclError:
                pass
        self.f_title = tkfont.Font(family=fam, size=20, weight="bold")
        self.f_h = tkfont.Font(family=fam, size=12, weight="bold")
        self.f_big = tkfont.Font(family=fam, size=15, weight="bold")
        self.f_small = tkfont.Font(family=fam, size=9)
        self.f_bold = tkfont.Font(family=fam, size=10, weight="bold")
        self.f_icon = tkfont.Font(family=fam, size=40)
        self.root.configure(bg=c["bg"])
        st = ttk.Style()
        try:
            st.theme_use("clam")                     # the built-in theme that lets us restyle every widget
        except tk.TclError:
            pass
        row = max(30, self.f_bold.metrics("linespace") + 14)
        st.configure(".", background=c["bg"], foreground=c["text"], fieldbackground=c["field"], bordercolor=c["border"],
                     lightcolor=c["border"], darkcolor=c["border"], troughcolor=c["btn"], focuscolor=c["accent"], font=base)
        st.configure("TFrame", background=c["bg"])
        st.configure("Card.TFrame", background=c["card"])
        st.configure("TLabel", background=c["bg"], foreground=c["text"])
        st.configure("Card.TLabel", background=c["card"], foreground=c["text"])
        st.configure("CardSub.TLabel", background=c["card"], foreground=c["sub"], font=self.f_small)
        st.configure("H.TLabel", background=c["card"], foreground=c["text"], font=self.f_h)
        st.configure("Bold.TLabel", background=c["card"], foreground=c["text"], font=self.f_bold)
        st.configure("TButton", background=c["btn"], foreground=c["text"], borderwidth=0, focusthickness=0, padding=(14, 8), relief="flat")
        st.map("TButton", background=[("disabled", c["btn"]), ("pressed", c["btn_hover"]), ("active", c["btn_hover"])],
               foreground=[("disabled", c["disabled"])])
        st.configure("Accent.TButton", background=c["accent"], foreground=c["accent_fg"], font=self.f_bold, padding=(22, 10))
        st.map("Accent.TButton", background=[("disabled", c["btn"]), ("pressed", c["accent_hover"]), ("active", c["accent_hover"])],
               foreground=[("disabled", c["disabled"])])
        st.configure("Ghost.TButton", background=c["bg"], foreground=c["text"], padding=(12, 7))
        st.map("Ghost.TButton", background=[("active", c["btn_hover"])])
        st.configure("Round.TButton", background=c["accent_soft"], foreground=c["accent"], font=self.f_bold, padding=(10, 5))
        st.map("Round.TButton", background=[("active", c["accent"])], foreground=[("active", c["accent_fg"])])
        st.configure("Link.TButton", background=c["card"], foreground=c["accent"], padding=(0, 4))
        st.map("Link.TButton", background=[("active", c["card"])], foreground=[("active", c["accent_hover"])])
        st.configure("Small.TButton", padding=(10, 5))
        st.configure("TEntry", fieldbackground=c["field"], foreground=c["text"], padding=6, bordercolor=c["border"],
                     lightcolor=c["border"], darkcolor=c["border"])
        st.configure("TCombobox", fieldbackground=c["field"], background=c["btn"], foreground=c["text"], arrowcolor=c["sub"], padding=5,
                     bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"])
        st.map("TCombobox", fieldbackground=[("readonly", c["field"])], foreground=[("readonly", c["text"])])
        st.configure("TSpinbox", fieldbackground=c["field"], foreground=c["text"], arrowcolor=c["sub"], padding=4, bordercolor=c["border"],
                     lightcolor=c["border"], darkcolor=c["border"])
        st.configure("TCheckbutton", background=c["card"], foreground=c["text"])
        st.map("TCheckbutton", background=[("active", c["card"])])
        st.configure("Treeview", background=c["card"], fieldbackground=c["card"], foreground=c["text"], rowheight=row, borderwidth=0, relief="flat")
        st.map("Treeview", background=[("selected", c["accent_soft"])], foreground=[("selected", c["text"])])
        st.configure("Treeview.Heading", background=c["card"], foreground=c["sub"], relief="flat", borderwidth=0, padding=(6, 6), font=self.f_small)
        st.map("Treeview.Heading", background=[("active", c["card"])])
        st.configure("Horizontal.TProgressbar", background=c["accent"], troughcolor=c["border"], borderwidth=0, thickness=6,
                     lightcolor=c["accent"], darkcolor=c["accent"])
        st.configure("Vertical.TScrollbar", background=c["btn"], troughcolor=c["card"], borderwidth=0, arrowsize=0, relief="flat")
        st.map("Vertical.TScrollbar", background=[("active", c["btn_hover"])])
        try:  # hide the scrollbar arrows: a slim modern thumb only
            st.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        except tk.TclError:
            pass
        self.root.option_add("*TCombobox*Listbox.background", c["card"])
        self.root.option_add("*TCombobox*Listbox.foreground", c["text"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", c["accent"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", c["accent_fg"])
        self.root.option_add("*TCombobox*Listbox.font", base)

    def _card(self, parent, **kw) -> tk.Frame:
        return tk.Frame(parent, bg=self.c["card"], highlightbackground=self.c["border"], highlightcolor=self.c["border"], highlightthickness=1, **kw)

    def _text(self, parent, height: int) -> tk.Text:
        t = tk.Text(parent, height=height, wrap="word", state="disabled", relief="flat", borderwidth=0, highlightthickness=0,
                    bg=self.c["card"], fg=self.c["text"], padx=0, pady=2, cursor="arrow", spacing3=3)
        t.tag_configure("warn", foreground=self.c["warn"])
        t.tag_configure("note", foreground=self.c["sub"])
        t.tag_configure("bad", foreground=self.c["bad"])
        t.tag_configure("ok", foreground=self.c["ok"])
        return t

    @staticmethod
    def _set_text(widget: tk.Text, parts: list[tuple[str, str]]):
        widget.config(state="normal")
        widget.delete("1.0", "end")
        for text, tag in parts:
            if tag:
                widget.insert("end", text, tag)
            else:
                widget.insert("end", text)
        widget.config(state="disabled")

    # -------------------------------------------------------------- header
    def _build_header(self):
        c = self.c
        hdr = tk.Frame(self.root, bg=c["bg"])
        hdr.pack(fill="x", padx=28, pady=(20, 10))
        logo = self._logo()
        if logo is not None:
            tk.Label(hdr, image=logo, bg=c["bg"]).pack(side="left", padx=(0, 12))
        left = tk.Frame(hdr, bg=c["bg"])
        left.pack(side="left")
        tk.Label(left, text="Switchyard", font=self.f_title, bg=c["bg"], fg=c["text"]).pack(anchor="w")
        tk.Label(left, text="Convert almost anything. Your files stay on this computer.", font=self.f_small, bg=c["bg"], fg=c["sub"]).pack(anchor="w")
        right = tk.Frame(hdr, bg=c["bg"])
        right.pack(side="right")
        ttk.Button(right, text="History", style="Ghost.TButton", command=self._open_history).pack(side="left", padx=2)
        ttk.Button(right, text="Settings", style="Ghost.TButton", command=self._open_settings).pack(side="left", padx=2)
        ttk.Button(right, text="?", style="Round.TButton", width=3, command=self._open_help).pack(side="left", padx=(8, 0))

    def _build_footer(self):
        self.status = tk.Label(self.root, text="", anchor="w", bg=self.c["bg"], fg=self.c["sub"], font=self.f_small)
        self.status.pack(fill="x", side="bottom", padx=28, pady=(0, 8))

    # ---------------------------------------------------------------- body
    def _build_body(self):
        c = self.c
        self.body = tk.Frame(self.root, bg=c["bg"])
        self.body.pack(fill="both", expand=True, padx=28)

        self.empty = self._card(self.body)                       # empty state
        inner = tk.Frame(self.empty, bg=c["card"])
        inner.place(relx=0.5, rely=0.46, anchor="center")
        tk.Label(inner, text="⇪", font=self.f_icon, bg=c["card"], fg=c["accent"]).pack()
        tk.Label(inner, text="Drop files here" if self.dnd else "Add files to get started", font=self.f_big, bg=c["card"], fg=c["text"]).pack(pady=(4, 2))
        tk.Label(inner, text="The real file type is detected from the contents,\nso a wrong file extension is not a problem.", font=self.f_small,
                 bg=c["card"], fg=c["sub"], justify="center").pack()
        row = tk.Frame(inner, bg=c["card"])
        row.pack(pady=18)
        ttk.Button(row, text="Add files…", style="Accent.TButton", command=self.add_files).pack(side="left", padx=4)
        ttk.Button(row, text="Add folder…", command=self.add_folder).pack(side="left", padx=4)
        if not self.dnd:
            tk.Label(inner, text="Tip: install the optional 'tkinterdnd2' package to drag and drop files here.", font=self.f_small,
                     bg=c["card"], fg=c["sub"]).pack()

        self.work = tk.Frame(self.body, bg=c["bg"])             # workspace
        self.work.columnconfigure(0, weight=3, uniform="col")
        self.work.columnconfigure(1, weight=2, uniform="col")
        self.work.rowconfigure(0, weight=1)
        self._build_files_card()
        self._build_right_card()
        self._build_action_bar()
        if self.dnd:
            for w in (self.empty, self.files, self.work, self.root):
                try:
                    w.drop_target_register(DND_FILES)
                    w.dnd_bind("<<Drop>>", self._on_drop)
                except Exception:  # noqa: BLE001 - some widgets cannot be drop targets
                    pass

    def _build_files_card(self):
        card = self._card(self.work)
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        top = tk.Frame(card, bg=self.c["card"])
        top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=16, pady=(14, 4))
        ttk.Label(top, text="Your files", style="H.TLabel").pack(side="left")
        for text, cmd in (("Clear", self.clear_all), ("Remove", self.remove_selected), ("Add folder…", self.add_folder), ("+ Add files", self.add_files)):
            ttk.Button(top, text=text, style="Small.TButton", command=cmd).pack(side="right", padx=(6, 0))
        cols = ("type", "to", "size", "status")
        self.files = ttk.Treeview(card, columns=cols, show="tree headings", selectmode="extended")
        self.files.heading("#0", text="File", anchor="w")
        self.files.column("#0", width=230, anchor="w", stretch=True)
        for cid, w, txt in (("type", 100, "Type"), ("to", 80, "Convert to"), ("size", 80, "Size"), ("status", 170, "Status")):
            self.files.heading(cid, text=txt, anchor="w")
            self.files.column(cid, width=w, anchor="w", stretch=(cid == "status"))
        self.files.tag_configure("done", foreground=self.c["ok"])
        self.files.tag_configure("failed", foreground=self.c["bad"])
        self.files.tag_configure("muted", foreground=self.c["sub"])
        sb = ttk.Scrollbar(card, orient="vertical", command=self.files.yview)
        self.files.configure(yscrollcommand=sb.set)
        self.files.grid(row=1, column=0, sticky="nsew", padx=(10, 0), pady=(0, 10))
        sb.grid(row=1, column=1, sticky="ns", pady=(0, 10), padx=(0, 4))
        self.files.bind("<<TreeviewSelect>>", lambda e: self._mark())
        self.files.bind("<Double-1>", lambda e: self.open_output())

    def _build_right_card(self):
        c = self.c
        card = self._card(self.work)
        card.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)

        self.pick = tk.Frame(card, bg=c["card"])                 # choose the output format
        self.pick.grid(row=0, column=0, sticky="nsew", padx=16, pady=14)
        ttk.Label(self.pick, text="Convert to", style="H.TLabel").pack(anchor="w")
        self.pick_sub = ttk.Label(self.pick, text="", style="CardSub.TLabel")
        self.pick_sub.pack(anchor="w", pady=(0, 6))
        tf = tk.Frame(self.pick, bg=c["card"])
        tf.pack(fill="both", expand=True)
        tf.columnconfigure(0, weight=1)
        tf.rowconfigure(0, weight=1)
        self.targets = ttk.Treeview(tf, columns=("q",), show="tree", selectmode="browse", height=7)
        self.targets.column("#0", width=150, anchor="w", stretch=True)
        self.targets.column("q", width=140, anchor="w", stretch=False)
        self.targets.tag_configure("cat", foreground=c["sub"], font=self.f_small)
        tsb = ttk.Scrollbar(tf, orient="vertical", command=self.targets.yview)
        self.targets.configure(yscrollcommand=tsb.set)
        self.targets.grid(row=0, column=0, sticky="nsew")
        tsb.grid(row=0, column=1, sticky="ns")
        self.targets.bind("<<TreeviewSelect>>", self._on_target)
        self.unavail_btn = ttk.Button(self.pick, text="", style="Link.TButton", command=self._show_unavailable)
        self.unavail_btn.pack(anchor="w")
        self.route_label = ttk.Label(self.pick, text="", style="Bold.TLabel")
        self.route_label.pack(anchor="w", pady=(6, 2))
        self.pill = tk.Label(self.pick, text="", font=self.f_bold, padx=10, pady=3, bg=c["card"], fg=c["text"])
        self.pill.pack(anchor="w")
        self.warn = self._text(self.pick, 4)
        self.warn.pack(fill="x", pady=(6, 0))
        self.opts_frame = tk.Frame(self.pick, bg=c["card"])
        self.opts_frame.pack(fill="x", pady=(4, 0))

        self.confirm = tk.Frame(card, bg=c["card"])              # unsure about the type
        self.confirm.grid(row=0, column=0, sticky="nsew", padx=16, pady=14)
        ttk.Label(self.confirm, text="What kind of file is this?", style="H.TLabel").pack(anchor="w")
        self.confirm_msg = ttk.Label(self.confirm, text="", style="CardSub.TLabel", wraplength=360, justify="left")
        self.confirm_msg.pack(anchor="w", pady=(4, 10))
        self.confirm_var = tk.StringVar()
        self.confirm_box = ttk.Combobox(self.confirm, textvariable=self.confirm_var, state="readonly", width=34)
        self.confirm_box.pack(anchor="w")
        ttk.Button(self.confirm, text="Use this format", style="Accent.TButton", command=self._confirm).pack(anchor="w", pady=12)

        self.done = tk.Frame(card, bg=c["card"])                 # finished
        self.done.grid(row=0, column=0, sticky="nsew", padx=16, pady=14)
        tk.Label(self.done, text="✓  Converted", font=self.f_big, bg=c["card"], fg=c["ok"]).pack(anchor="w")
        self.done_name = ttk.Label(self.done, text="", style="Bold.TLabel", wraplength=360)
        self.done_name.pack(anchor="w", pady=(6, 0))
        self.done_info = ttk.Label(self.done, text="", style="CardSub.TLabel", wraplength=360, justify="left")
        self.done_info.pack(anchor="w", pady=(2, 8))
        self.done_text = self._text(self.done, 6)
        self.done_text.pack(fill="x")
        brow = tk.Frame(self.done, bg=c["card"])
        brow.pack(anchor="w", pady=12)
        ttk.Button(brow, text="Open file", style="Accent.TButton", command=self.open_output).pack(side="left")
        ttk.Button(brow, text="Show in folder", command=lambda: self.open_output(folder=True)).pack(side="left", padx=8)
        ttk.Button(brow, text="Convert again", command=self._again).pack(side="left")

        self.hint = tk.Frame(card, bg=c["card"])                 # nothing selected / error
        self.hint.grid(row=0, column=0, sticky="nsew", padx=16, pady=14)
        self.hint_label = tk.Label(self.hint, text="Select a file on the left\nto choose how to convert it.", bg=c["card"], fg=c["sub"],
                                   justify="center", wraplength=340)
        self.hint_label.place(relx=0.5, rely=0.4, anchor="center")

    def _build_action_bar(self):
        c = self.c
        self.prog = ttk.Progressbar(self.work, maximum=100)
        self.prog.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        bar = self._card(self.work)
        bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 14))
        bar.columnconfigure(1, weight=1)
        left = tk.Frame(bar, bg=c["card"])
        left.grid(row=0, column=0, sticky="w", padx=16, pady=12)
        ttk.Label(left, text="Save to", style="CardSub.TLabel").grid(row=0, column=0, sticky="w")
        self.outdir = tk.StringVar(value=self.svc.settings.output_dir)
        ttk.Entry(left, textvariable=self.outdir, width=38).grid(row=1, column=0, sticky="w", pady=(2, 0))
        ttk.Button(left, text="Change…", style="Small.TButton", command=self._browse_out).grid(row=1, column=1, padx=(8, 0), pady=(2, 0))
        ttk.Label(left, text="File name (optional)", style="CardSub.TLabel").grid(row=0, column=2, sticky="w", padx=(20, 0))
        self.outname = tk.StringVar()
        self.name_entry = ttk.Entry(left, textvariable=self.outname, width=22)
        self.name_entry.grid(row=1, column=2, sticky="w", padx=(20, 0), pady=(2, 0))
        right = tk.Frame(bar, bg=c["card"])
        right.grid(row=0, column=2, sticky="e", padx=16)
        self.sum_label = ttk.Label(right, text="", style="CardSub.TLabel")
        self.sum_label.pack(side="left", padx=(0, 12))
        self.cancel_btn = ttk.Button(right, text="Cancel", command=self.session.cancel)
        self.cancel_btn.pack(side="left", padx=(0, 8))
        self.go_btn = ttk.Button(right, text="Convert", style="Accent.TButton", command=self.start)
        self.go_btn.pack(side="left")

    # ------------------------------------------------------------- actions
    def add_files(self):
        paths = filedialog.askopenfilenames(title="Choose files to convert")
        if paths:
            self.session.add_paths(list(paths))

    def add_folder(self):
        d = filedialog.askdirectory(title="Choose a folder")
        if d:
            rec = messagebox.askyesno("Include subfolders?", "Also add files from subfolders?")
            if self.session.add_folder(d, rec) == 0:
                messagebox.showinfo("Nothing added", "No new files were found in that folder.")

    def _on_drop(self, event):
        self.session.add_paths(list(self.root.tk.splitlist(event.data)))

    def remove_selected(self):
        ids = {int(i) for i in self.files.selection()}
        self.session.remove([i for i in self.session.items if i.id in ids])

    def clear_all(self):
        if self.session.running:
            messagebox.showinfo("Busy", "Cancel the running conversions first.")
            return
        self.session.clear()

    def _browse_out(self):
        d = filedialog.askdirectory(title="Choose the output folder", initialdir=self.outdir.get() or None)
        if d:
            self.outdir.set(d)

    def start(self):
        self.session.output_dir = self.outdir.get().strip() or None
        self.session.output_name = self.outname.get().strip() or None
        if self.session.start() == 0:
            messagebox.showinfo("Nothing to convert", "Select a file, then choose an output format for it.")

    def open_output(self, folder: bool = False):
        it = self.cur_item
        if it and it.state == "done" and it.result:
            try:
                open_path(it.result["output_dir"] if folder else it.result["output_path"])
            except Exception as e:  # noqa: BLE001
                messagebox.showerror("Cannot open", str(e))

    def _again(self):
        if self.cur_item:
            self.session.reset_item(self.cur_item)

    def _on_target(self, _e=None):
        if self._updating or not self.cur_item or not self.cur_item.confident:
            return
        sel = self.targets.selection()
        if sel and sel[0].startswith("t:"):
            tid = sel[0][2:]
            if tid != self.session.group(self.cur_item.format).selected:
                self.session.select_target(self.cur_item.format, tid)
                self._mark()

    def _confirm(self):
        fid = self._confirm_map.get(self.confirm_var.get())
        if self.cur_item and fid:
            self.session.confirm_format(self.cur_item, fid)

    def _show_unavailable(self):
        it = self.cur_item
        if it and it.confident:
            g = self.session.group(it.format)
            messagebox.showinfo("Not possible for this file", "\n\n".join(f"{u['name']}: {u['reason']}" for u in g.unavailable) or "None.")

    # ------------------------------------------------------------- drawing
    def refresh(self):
        s = self.session
        has = bool(s.items)
        if has != self._has_items:
            self._has_items = has
            if has:
                self.empty.pack_forget()
                self.work.pack(fill="both", expand=True)
            else:
                self.work.pack_forget()
                self.empty.pack(fill="both", expand=True, pady=(0, 20))
        self._refresh_files()
        sel = list(self.files.selection())
        self.cur_item = next((i for i in s.items if str(i.id) == sel[0]), None) if sel else (s.items[0] if s.items else None)
        self._refresh_right()
        conv = s.convertible()
        self.go_btn.state(["!disabled"] if conv and not s.running else ["disabled"])
        self.go_btn.config(text=f"Convert {len(conv)} files" if len(conv) > 1 else "Convert")
        self.cancel_btn.state(["!disabled"] if s.running else ["disabled"])
        self.name_entry.state(["!disabled"] if len(conv) == 1 else ["disabled"])
        self.prog["value"] = s.overall_progress() * 100
        self.sum_label.config(text=s.summary() if has else "")

    def _file_row(self, it: Item):
        fmt = (it.info or {}).get("format_name") or ""
        if it.info and not it.confident:
            fmt = f"{fmt}?" if it.format else "Unknown"
        g = self.session.groups.get(it.format) if it.format else None
        tgt = (g.target() or {}).get("name", "") if g and g.selected else ""
        st = {"inspecting": "Reading…", "ready": "Ready" if it.confident else "Please confirm type", "error": f"Can't read: {it.error}",
              "queued": "Waiting…", "running": f"{int(it.progress * 100)}%", "done": "Done ✓",
              "failed": f"Failed: {it.error}", "cancelled": "Cancelled"}[it.state]
        tag = "done" if it.state == "done" else "failed" if it.state in ("failed", "error") else "muted" if it.state in ("inspecting", "queued") else ""
        return it.name, (fmt, ("→ " + tgt) if tgt else "", _size(it.size) if it.size else "", st), tag

    def _refresh_files(self):
        have = set(self.files.get_children())
        want = {str(i.id) for i in self.session.items}
        for iid in have - want:
            self.files.delete(iid)
        for it in self.session.items:
            iid = str(it.id)
            name, vals, tag = self._file_row(it)
            if iid in have:
                self.files.item(iid, text=name, values=vals, tags=(tag,) if tag else ())
            else:
                self.files.insert("", "end", iid=iid, text=name, values=vals, tags=(tag,) if tag else ())

    def _show_panel(self, which: str):
        for name, f in (("pick", self.pick), ("confirm", self.confirm), ("done", self.done), ("hint", self.hint)):
            if name == which:
                f.grid()
            else:
                f.grid_remove()

    def _refresh_right(self):
        it = self.cur_item
        if it is None:
            self._show_panel("hint")
            return
        if it.state == "done" and it.result:
            self._show_panel("done")
            r = it.result
            self.done_name.config(text=r["output_name"])
            self.done_info.config(text=f"{r['source']['format_name']} {_size(r['source']['size'])}  →  {r['target']['format_name']} {_size(r['target']['size'])}"
                                       f"   ·   {QUALITY[r['loss']]}   ·   {r['seconds']} s\nSaved in {r['output_dir']}")
            parts: list[tuple[str, str]] = [(f"⚠ {w}\n", "warn") for w in r["warnings"]]
            if r["lost"]:
                parts.append(("Not kept: " + ", ".join(r["lost"]) + "\n", "warn"))
            parts.append(("Checked: " + "; ".join(v["message"] for v in r["verification"]), "note"))
            self._set_text(self.done_text, parts)
            return
        if it.state in ("failed", "error"):
            self._show_panel("hint")
            self.hint_label.config(text=(it.error or "This file could not be converted.") +
                                   ("\n\nChoose a format and press Convert to try again." if it.state == "failed" else ""), fg=self.c["bad"])
            return
        self.hint_label.config(text="Select a file on the left\nto choose how to convert it.", fg=self.c["sub"])
        if not it.confident:
            self._show_panel("confirm")
            if it.state == "inspecting":
                self.confirm_msg.config(text="Reading the file…")
                return
            info = it.info or {}
            guess = f"Best guess: {info.get('format_name')} ({round(info.get('confidence', 0) * 100)}% sure). " if it.format else "We couldn't tell what this is. "
            self.confirm_msg.config(text=guess + "If you know the type, choose it below. Nothing is assumed without your say-so.")
            cands = [(x["name"], x["id"]) for x in info.get("candidates", [])]
            readable = sorted((f.name, f.id) for f in self.svc.registry.all() if f.id in self.svc.router.sources() and f.id not in {x[1] for x in cands})
            self._confirm_map = dict(cands + readable)
            self.confirm_box.config(values=[n for n, _ in cands] + [n for n, _ in readable])
            return
        self._show_panel("pick")
        g = self.session.group(it.format)
        n = len(self.session.items_of(it.format))
        self.pick_sub.config(text=f"{n} {it.info['format_name']} file{'s' if n != 1 else ''}" + ("  ·  looking for options…" if g.loading else ""))
        sig = (it.format, tuple(t["id"] for t in (g.targets or [])), g.selected)
        if sig != self._tsig:
            self._tsig = sig
            self._updating = True
            try:
                self.targets.delete(*self.targets.get_children())
                cats = {x["id"]: x["name"] for x in self.svc.registry.categories}
                seen: set[str] = set()
                for t in g.targets or []:
                    cid = "c:" + t["category"]
                    if cid not in seen:
                        seen.add(cid)
                        self.targets.insert("", "end", iid=cid, text=cats.get(t["category"], t["category"]).upper(), values=("",), open=True, tags=("cat",))
                    q = QUALITY[t["loss"]] + (" · 2 steps" if t["indirect"] else "")
                    self.targets.insert(cid, "end", iid="t:" + t["id"], text=t["name"], values=(q,))
                if g.selected and self.targets.exists("t:" + g.selected):
                    self.targets.selection_set("t:" + g.selected)
                    self.targets.see("t:" + g.selected)
            finally:
                self._updating = False
        self.unavail_btn.config(text=f"{len(g.unavailable)} other format(s) can't be used for this file — why?" if g.unavailable else "")
        dsig = (it.format, g.selected, id(g.pre), g.pre_error, g.loading)
        if dsig != self._dsig:
            self._dsig = dsig
            self._draw_detail(g)

    def _draw_detail(self, g):
        c = self.c
        if not g.selected:
            self.route_label.config(text="")
            self.pill.config(text="", bg=c["card"])
            self._set_text(self.warn, [("Choose the format you want from the list.", "note")])
            self._clear_opts()
            return
        if g.pre_error:
            self.route_label.config(text="This conversion isn't possible")
            self.pill.config(text="", bg=c["card"])
            self._set_text(self.warn, [(g.pre_error, "bad")])
            self._clear_opts()
            return
        if g.pre is None:
            self.route_label.config(text="Checking…")
            return
        pre = g.pre
        steps = pre["route"]
        self.route_label.config(text="  →  ".join([steps[0]["src"].upper()] + [s["dst"].upper() for s in steps]))
        bg, fg = {"lossless": (c["ok_bg"], c["ok"]), "structural": (c["warn_bg"], c["warn"]), "lossy": (c["bad_bg"], c["bad"])}[pre["loss"]]
        self.pill.config(text="●  " + QUALITY[pre["loss"]], bg=bg, fg=fg)
        parts: list[tuple[str, str]] = [(f"⚠ {w}\n", "warn") for w in pre["warnings"]] + [(f"{n}\n", "note") for n in pre["notes"]]
        if self.cur_item is not None and len(self.session.items_of(self.cur_item.format)) > 1:
            parts.append(("Each file is checked again when converted.", "note"))
        if not parts:
            parts = [("Nothing to worry about: everything is kept as is.", "ok")]
        self._set_text(self.warn, parts)
        osig = (self.cur_item.format if self.cur_item else None, g.selected, tuple(o["id"] for o in pre["options"]))
        if osig != self._osig:
            self._osig = osig
            self._build_opts(g, pre["options"])

    def _clear_opts(self):
        for w in self.opts_frame.winfo_children():
            w.destroy()
        self._osig = None

    def _build_opts(self, g, opts):
        for w in self.opts_frame.winfo_children():
            w.destroy()
        fmt = self.cur_item.format
        self.opts_frame.columnconfigure(1, weight=1)
        for r, o in enumerate(opts):
            cur = g.options.get(o["id"], o["default"])
            if o["type"] == "bool":
                var = tk.BooleanVar(value=bool(cur))
                ttk.Checkbutton(self.opts_frame, text=o["label"], variable=var,
                                command=lambda o=o, v=var: self.session.set_option(fmt, o["id"], bool(v.get()))).grid(row=r, column=0, columnspan=2, sticky="w", pady=2)
                continue
            ttk.Label(self.opts_frame, text=o["label"], style="CardSub.TLabel", wraplength=230, justify="left").grid(row=r, column=0, sticky="w", padx=(0, 10), pady=3)
            if o["type"] == "choice":
                labels = [x[1] for x in o["choices"]]
                var = tk.StringVar(value=next((x[1] for x in o["choices"] if str(x[0]) == str(cur)), labels[0]))
                cb = ttk.Combobox(self.opts_frame, textvariable=var, values=labels, state="readonly", width=16)
                cb.grid(row=r, column=1, sticky="e")
                cb.bind("<<ComboboxSelected>>", lambda e, o=o, v=var: self.session.set_option(fmt, o["id"], next(x[0] for x in o["choices"] if x[1] == v.get())))
            else:
                var = tk.StringVar(value=str(cur))
                sp = ttk.Spinbox(self.opts_frame, from_=o["min"] if o["min"] is not None else 0, to=o["max"] if o["max"] is not None else 100000,
                                 textvariable=var, width=7, command=lambda o=o, v=var: self._set_num(fmt, o, v))
                sp.grid(row=r, column=1, sticky="e")
                sp.bind("<Return>", lambda e, o=o, v=var: self._set_num(fmt, o, v))
                sp.bind("<FocusOut>", lambda e, o=o, v=var: self._set_num(fmt, o, v))

    def _set_num(self, fmt, o, var):
        try:
            val = int(float(var.get()))
        except ValueError:
            return
        lo, hi = o["min"], o["max"]
        val = min(max(val, lo if lo is not None else val), hi if hi is not None else val)
        var.set(str(val))
        self.session.set_option(fmt, o["id"], val)

    # ---------------------------------------------------------- status line
    def _refresh_status(self):
        s = self.svc
        st = s.selftest_state
        self.status.config(text=f"Getting ready: checking conversions on this computer… {st['done']}/{st['total']}" if st["running"] else "")
        win = self._win.get("settings")
        if win is not None and win.winfo_exists():
            self._draw_adv(light=True)
        if st.get("finished") and st.get("finished") != getattr(self, "_seen_finish", None):
            self._seen_finish = st["finished"]
            for g in self.session.groups.values():       # verification state changed: refresh target lists
                g.targets = None
            for fmt in list(self.session.groups):
                self.session._load_targets(fmt)
            self._tsig = None
            self._mark()

    # -------------------------------------------------------------- windows
    def _toplevel(self, key: str, title: str, size: str) -> tk.Toplevel | None:
        existing = self._win.get(key)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            existing.focus_force()
            return None
        w = tk.Toplevel(self.root)
        w.title(title)
        w.geometry(size)
        w.configure(bg=self.c["bg"])
        w.transient(self.root)
        self._win[key] = w
        return w

    # ---- Help: what can I convert?
    def _open_help(self):
        w = self._toplevel("help", "What can I convert?", "700x640")
        if w is None:
            return
        c = self.c
        hdr = tk.Frame(w, bg=c["bg"])
        hdr.pack(fill="x", padx=24, pady=(20, 6))
        tk.Label(hdr, text="What can I convert?", font=self.f_title, bg=c["bg"], fg=c["text"]).pack(anchor="w")
        tk.Label(hdr, text="This is what works on this computer right now.", font=self.f_small, bg=c["bg"], fg=c["sub"]).pack(anchor="w")
        ttk.Button(w, text="Close", command=w.destroy).pack(side="bottom", pady=(0, 16))
        card = self._card(w)
        card.pack(fill="both", expand=True, padx=24, pady=(8, 12))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        txt = tk.Text(card, wrap="word", relief="flat", borderwidth=0, highlightthickness=0, bg=c["card"], fg=c["text"], padx=18, pady=12,
                      cursor="arrow", spacing1=2, spacing3=2)
        sb = ttk.Scrollbar(card, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns", pady=6, padx=(0, 4))
        txt.tag_configure("cat", font=self.f_h, spacing1=14)
        txt.tag_configure("lab", font=self.f_bold, foreground=c["accent"])
        txt.tag_configure("ext", foreground=c["text"])
        txt.tag_configure("note", foreground=c["sub"], font=self.f_small)
        txt.insert("end", "How it works\n", "cat")
        txt.insert("end", "Add your files, pick the format you want, and press Convert. Your original files are never changed, and nothing is "
                          "overwritten (a number is added to the name instead). The type of each file is detected from its contents, so a "
                          "wrong extension is fine.\n", "ext")
        for row in supported_overview(self.svc):
            txt.insert("end", row["category"] + "\n", "cat")
            if row["from"]:
                txt.insert("end", "Convert from   ", "lab")
                txt.insert("end", "   ".join(row["from"]) + "\n", "ext")
            if row["to"]:
                txt.insert("end", "Convert to   ", "lab")
                txt.insert("end", "   ".join(row["to"]) + "\n", "ext")
        missing = missing_features(self.svc)
        if missing:
            txt.insert("end", "Want more?\n", "cat")
            for what, needs in missing:
                txt.insert("end", f"{what} are switched off because {needs} wasn't found on this computer. Install it to enable them.\n", "ext")
        txt.insert("end", "\nMore file types are planned. Formats that are not listed here can't be converted yet.\n", "note")
        txt.config(state="disabled")

    # ---- History
    def _open_history(self):
        w = self._toplevel("history", "History", "780x480")
        if w is None:
            return
        c = self.c
        top = tk.Frame(w, bg=c["bg"])
        top.pack(fill="x", padx=24, pady=(18, 6))
        tk.Label(top, text="History", font=self.f_title, bg=c["bg"], fg=c["text"]).pack(side="left")
        ttk.Button(top, text="Clear history", command=lambda: self._clear_history(w)).pack(side="right")
        tk.Label(w, text="Double-click an entry to show its folder.", font=self.f_small, bg=c["bg"], fg=c["sub"]).pack(side="bottom", pady=(0, 12))
        card = self._card(w)
        card.pack(fill="both", expand=True, padx=24, pady=(6, 6))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        self.htree = ttk.Treeview(card, columns=("when", "result", "where"), show="tree headings")
        self.htree.heading("#0", text="File", anchor="w")
        self.htree.column("#0", width=210, anchor="w")
        for cid, wd, txt in (("when", 110, "When"), ("result", 220, "Result"), ("where", 200, "Saved to")):
            self.htree.heading(cid, text=txt, anchor="w")
            self.htree.column(cid, width=wd, anchor="w")
        self.htree.tag_configure("bad", foreground=c["bad"])
        sb = ttk.Scrollbar(card, orient="vertical", command=self.htree.yview)
        self.htree.configure(yscrollcommand=sb.set)
        self.htree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        sb.grid(row=0, column=1, sticky="ns", pady=8, padx=(0, 4))
        self.htree.bind("<Double-1>", self._open_history_item)
        self._draw_history()

    def _draw_history(self):
        self.htree.delete(*self.htree.get_children())
        for i, r in enumerate(self.svc.history.list(300)):
            ok = r["status"] == "done"
            res = f"{r.get('route') or ''}  ·  {_size(r['size_in'] or 0)} → {_size(r['size_out'] or 0)}" if ok else f"{r['status'].capitalize()}: {r.get('error') or ''}"
            self.htree.insert("", "end", iid=str(i), text=r["src_name"], tags=() if ok else ("bad",),
                              values=(time.strftime("%d %b %H:%M", time.localtime(r["ts"])), res, r.get("out_path") or ""))

    def _open_history_item(self, _e=None):
        sel = self.htree.selection()
        if sel:
            out = self.htree.item(sel[0], "values")[2]
            if out and Path(out).exists():
                open_path(str(Path(out).parent))

    def _clear_history(self, parent):
        if messagebox.askyesno("Clear history", "Delete the history list? Converted files are not deleted.", parent=parent):
            self.svc.history.clear()
            self._draw_history()

    # ---- Settings
    def _open_settings(self):
        w = self._toplevel("settings", "Settings", "720x640")
        if w is None:
            return
        c = self.c
        s = self.svc.settings
        tk.Label(w, text="Settings", font=self.f_title, bg=c["bg"], fg=c["text"]).pack(anchor="w", padx=24, pady=(18, 6))
        bottom = tk.Frame(w, bg=c["bg"])
        bottom.pack(side="bottom", fill="x", padx=24, pady=16)
        self.s_msg = tk.Label(bottom, text="", bg=c["bg"], fg=c["sub"], font=self.f_small)
        self.s_msg.pack(side="left")
        ttk.Button(bottom, text="Save", style="Accent.TButton", command=self._save_settings).pack(side="right")
        ttk.Button(bottom, text="Close", command=w.destroy).pack(side="right", padx=8)
        card = self._card(w)
        card.pack(fill="x", padx=24, pady=6)
        card.columnconfigure(1, weight=1)
        self.s_out = tk.StringVar(value=s.output_dir)
        self.s_theme = tk.StringVar(value={"auto": "Match system", "light": "Light", "dark": "Dark"}.get(s.theme, "Match system"))
        ttk.Label(card, text="Default save folder", style="Card.TLabel").grid(row=0, column=0, sticky="w", padx=16, pady=(14, 6))
        ttk.Entry(card, textvariable=self.s_out).grid(row=0, column=1, sticky="ew", padx=6, pady=(14, 6))
        ttk.Button(card, text="Change…", style="Small.TButton",
                   command=lambda: self.s_out.set(filedialog.askdirectory(parent=w) or self.s_out.get())).grid(row=0, column=2, padx=(0, 16), pady=(14, 6))
        ttk.Label(card, text="Appearance", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=16, pady=(6, 14))
        ttk.Combobox(card, textvariable=self.s_theme, values=["Match system", "Light", "Dark"], state="readonly", width=16).grid(row=1, column=1, sticky="w", padx=6, pady=(6, 14))
        ttk.Label(card, text="Applies after restart", style="CardSub.TLabel").grid(row=1, column=2, padx=(0, 16), pady=(6, 14))

        self.adv_btn = ttk.Button(w, text="Advanced ▸", style="Ghost.TButton", command=self._toggle_adv)
        self.adv_btn.pack(anchor="w", padx=20, pady=(10, 0))
        self.adv = self._card(w)
        self.s_par = tk.StringVar(value=str(s.max_parallel_jobs))
        self.s_unv, self.s_auto = tk.BooleanVar(value=s.show_unverified_routes), tk.BooleanVar(value=s.auto_selftest)
        ttk.Label(self.adv, text="Conversions at the same time (after restart)", style="Card.TLabel").grid(row=0, column=0, sticky="w", padx=16, pady=(12, 4))
        ttk.Spinbox(self.adv, from_=1, to=8, textvariable=self.s_par, width=5).grid(row=0, column=1, sticky="w", pady=(12, 4))
        ttk.Checkbutton(self.adv, text="Offer conversions that haven't been checked yet", variable=self.s_unv).grid(row=1, column=0, columnspan=2, sticky="w", padx=16, pady=2)
        ttk.Checkbutton(self.adv, text="Check conversions automatically when the app first starts", variable=self.s_auto).grid(row=2, column=0, columnspan=2, sticky="w", padx=16, pady=2)
        ttk.Label(self.adv, text="Components found on this computer", style="Bold.TLabel").grid(row=3, column=0, columnspan=2, sticky="w", padx=16, pady=(12, 4))
        self.etree = ttk.Treeview(self.adv, columns=("status", "version"), show="tree", height=7)
        self.etree.column("#0", width=300, anchor="w")
        self.etree.column("status", width=90, anchor="w")
        self.etree.column("version", width=120, anchor="w")
        self.etree.grid(row=4, column=0, columnspan=3, sticky="ew", padx=16)
        self.ver_text = ttk.Label(self.adv, text="", style="CardSub.TLabel", wraplength=600, justify="left")
        self.ver_text.grid(row=5, column=0, columnspan=3, sticky="w", padx=16, pady=(8, 2))
        row = tk.Frame(self.adv, bg=c["card"])
        row.grid(row=6, column=0, columnspan=3, sticky="ew", padx=16, pady=(2, 14))
        self.st_btn = ttk.Button(row, text="Check conversions now", style="Small.TButton",
                                 command=lambda: (self.svc.start_selftest(), self._draw_adv(light=True)))
        self.st_btn.pack(side="left")
        self.st_msg = ttk.Label(row, text="", style="CardSub.TLabel")
        self.st_msg.pack(side="left", padx=10)
        self._draw_adv()

    def _toggle_adv(self):
        if self.adv.winfo_ismapped():
            self.adv.pack_forget()
            self.adv_btn.config(text="Advanced ▸")
        else:
            self.adv.pack(fill="x", padx=24, pady=6)
            self.adv_btn.config(text="Advanced ▾")

    def _draw_adv(self, light: bool = False):
        s = self.svc
        if not light:
            self.etree.delete(*self.etree.get_children())
            for i, e in enumerate(s.doctor()):
                self.etree.insert("", "end", iid=str(i), text=e["display_name"], values=("Found" if e["available"] else "Missing", e["version"] or ""))
        st = s.selftest_state
        ver = sum(1 for x in s.caps if s.verified.status(x.key) is True)
        bad = sum(1 for x in s.caps if s.verified.status(x.key) is False)
        self.ver_text.config(text=f"{len(s.caps)} conversions are possible here; {ver} have been checked with a real test file"
                                  + (f", {bad} failed and are hidden" if bad else "") + ".")
        self.st_btn.state(["disabled"] if st["running"] else ["!disabled"])
        self.st_msg.config(text=(f"Checking… {st['done']}/{st['total']}" if st["running"] else st.get("message", "")))

    def _save_settings(self):
        try:
            theme = {"Match system": "auto", "Light": "light", "Dark": "dark"}[self.s_theme.get()]
            self.svc.settings.update({"output_dir": self.s_out.get(), "max_parallel_jobs": int(self.s_par.get()),
                                      "show_unverified_routes": self.s_unv.get(), "auto_selftest": self.s_auto.get(), "theme": theme})
            self.outdir.set(self.svc.settings.output_dir)
            self.s_msg.config(text="Saved.")
        except (ValueError, UCError, KeyError) as e:
            self.s_msg.config(text=str(e))


def run_gui(svc: Service | None = None) -> int:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
        except Exception:  # noqa: BLE001
            pass
        try:  # own taskbar identity so the icon is shown even when started through python
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Switchyard.App")
        except Exception:  # noqa: BLE001
            pass
    svc = svc or Service()
    return App(svc).run()
