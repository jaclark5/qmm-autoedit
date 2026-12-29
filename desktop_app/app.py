"""AutoEdit: a small window around autoedit.py.

Pick a video, and optionally a logo, an end image and captions, then press the
button to get the edited video. FFmpeg and the caption model are bundled by build.spec.

Build check:  app --check VIDEO OUT LOG LOGO END_IMAGE COLOR MODE FORMAT
"""
from __future__ import annotations

import multiprocessing
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import colorchooser, filedialog, font, messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
FROZEN = getattr(sys, "frozen", False)
if not FROZEN:                                  # running from the source tree
    sys.path.insert(0, os.path.dirname(HERE))
import autoedit  # noqa: E402

TITLE = "AutoEdit"
MODEL = os.path.join(HERE, "model")
VIDEO_TYPES = [("Videos", "*.mov *.MOV *.mp4 *.MP4 *.m4v *.M4V *.avi *.AVI *.mkv *.MKV *.webm *.WEBM"),
               ("All files", "*.*")]
IMAGE_TYPES = [("Images", " ".join(f"*{e} *{e.upper()}" for e in autoedit.LOGO_EXTS)),
               ("All files", "*.*")]
AUTO_COLOR, CUSTOM_COLOR = "Automatic", "Custom..."
SHAPES = {"Vertical 9:16": "short", "Keep original shape": "longform"}   # -> autoedit's modes
FORMATS = {"Same as original": None,            # MP4 if the original is another type
           "MP4 (plays anywhere)": "mp4", "MOV (Apple, video editors)": "mov",
           "MP4 HEVC (smaller, slower)": "hevc"}
PAUSE, PAUSE_MIN, PAUSE_MAX = 0.5, 0.1, 10.0    # cut pauses at least this long (s)
STAGES = [                                      # autoedit's stages -> plain words
    ("pauses", "Find the pauses"),
    ("cut", "Cut out the pauses"),
    ("captions", "Write the captions"),
    ("finish", "Finish the video"),
]

# --- bundled tools --------------------------------------------------------
if FROZEN:
    os.environ["PATH"] = HERE + os.pathsep + os.environ.get("PATH", "")
if os.path.isdir(MODEL):
    autoedit.WHISPER_MODEL = MODEL              # never download at run time


class QuietPopen(subprocess.Popen):
    """Popen without a console window flashing up, killable when we close."""
    current: subprocess.Popen | None = None

    def __init__(self, *args, **kw):
        if os.name == "nt":
            kw["creationflags"] = kw.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        if kw.get("stdin") is None:
            kw["stdin"] = subprocess.DEVNULL
        super().__init__(*args, **kw)
        QuietPopen.current = self


subprocess.Popen = QuietPopen                   # subprocess.run() uses this too


# --- the job --------------------------------------------------------------
class LineWriter:
    """Stand-in for stdout (a windowed exe has none): sends lines to a function."""

    def __init__(self, send):
        self.send, self.buf = send, ""

    def write(self, text: str) -> int:
        self.buf += text
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self.send(line)
        return len(text)

    def flush(self) -> None:
        pass


def free_name(path: str) -> str:
    """path, or 'name (2).mp4' and so on, so an earlier edit is never replaced."""
    root, ext = os.path.splitext(path)
    n, candidate = 2, path
    while os.path.exists(candidate):
        candidate, n = f"{root} ({n}){ext}", n + 1
    return candidate


def edit(src: str, out: str, log, logo: str | None = None, end_image: str | None = None,
         captions: bool = True, color: str | None = None, progress=None,
         mode: str = "short", fmt: str = "mp4", pause: float = PAUSE) -> str | None:
    """Make the video. Returns None on success, else an error message."""
    old_out, old_err, old_tmp = sys.stdout, sys.stderr, tempfile.tempdir
    sys.stdout = sys.stderr = LineWriter(log)
    # autoedit leaves its working files behind; keep them in a folder we delete
    work = tempfile.mkdtemp(prefix="autoedit_")
    tempfile.tempdir = work
    try:
        done = os.path.join(work, "finished" + autoedit.FORMATS[fmt][0])
        autoedit.autoedit(src, done, mode, None, captions, logo=logo,
                          color=autoedit.parse_color(color) if color else None,
                          end_image=end_image, progress=progress, fmt=fmt, pause=pause)
        shutil.move(done, out)                  # only a finished video lands here
        return None
    except SystemExit as e:
        return str(e)
    except subprocess.CalledProcessError as e:
        err = e.stderr or ""
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        return f"The video could not be processed.\n\n{err.strip()[-800:]}"
    except Exception as e:                      # show it; there is no console
        return f"{type(e).__name__}: {e}"
    finally:
        sys.stdout, sys.stderr, tempfile.tempdir = old_out, old_err, old_tmp
        shutil.rmtree(work, ignore_errors=True)


# --- the window -----------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk):
        self.root, self.out, self.busy = root, None, False
        self.stage: str | None = None           # the active one, "done", or None
        self.fraction = 0.0                     # how much of it is finished
        self.paths: dict[str, str | None] = {"video": None, "logo": None, "end": None}
        self.events: queue.Queue = queue.Queue()
        root.title(TITLE)
        root.resizable(False, False)

        box = ttk.Frame(root, padding=24)
        box.grid()
        self.title_font = font.nametofont("TkDefaultFont").copy()
        self.title_font.configure(size=16, weight="bold")
        ttk.Label(box, text=TITLE, font=self.title_font).grid(columnspan=4, sticky="w")
        ttk.Label(box, wraplength=520, justify="left",
                  text="Cuts the long pauses out of a video, ready to upload. "
                       "Your original is not changed."
                  ).grid(columnspan=4, sticky="w", pady=(4, 16))

        self.inputs: list[ttk.Widget] = []      # switched off while working
        self.file_lbls: dict[str, ttk.Label] = {}
        self.clear_btns: dict[str, ttk.Button] = {}
        self.file_row(box, 2, "video", "Video", VIDEO_TYPES)
        self.file_row(box, 3, "logo", "Logo (optional)", IMAGE_TYPES)
        self.file_row(box, 4, "end", "End image (optional)", IMAGE_TYPES)

        self.captions = tk.BooleanVar(value=True)
        cap_box = ttk.Checkbutton(box, text="Add captions", variable=self.captions,
                                  command=self.reset)
        cap_box.grid(row=5, column=0, columnspan=4, sticky="w", pady=(16, 4))
        self.inputs.append(cap_box)
        ttk.Label(box, text="Caption color").grid(row=6, column=0, sticky="w")
        row = ttk.Frame(box)
        row.grid(row=6, column=1, columnspan=3, sticky="w")
        self.color: str | None = None           # "#RRGGBB", or None for automatic
        self.color_box = ttk.Combobox(
            row, state="readonly", width=14,
            values=[AUTO_COLOR, *(n.title() for n in autoedit.COLOR_NAMES), CUSTOM_COLOR])
        self.color_box.set(AUTO_COLOR)
        self.color_box.bind("<<ComboboxSelected>>", self.pick_color)
        self.color_box.grid(row=0, column=0)
        self.swatch = tk.Label(row, width=3, relief="solid", borderwidth=1)
        self.no_color = self.swatch["background"]
        self.swatch.grid(row=0, column=1, padx=8)
        ttk.Label(box, wraplength=520, justify="left",
                  text="Colors the word being spoken; the others stay white. Automatic "
                       "uses the logo's main color, or teal."
                  ).grid(row=7, column=0, columnspan=4, sticky="w", pady=(4, 16))

        ttk.Label(box, text="Cut pauses longer than").grid(row=8, column=0, sticky="w",
                                                           padx=(0, 12), pady=3)
        row = ttk.Frame(box)
        row.grid(row=8, column=1, columnspan=3, sticky="w")
        self.pause = tk.StringVar(value=str(PAUSE))
        spin = ttk.Spinbox(row, textvariable=self.pause, width=6, format="%.1f",
                           from_=PAUSE_MIN, to=PAUSE_MAX, increment=0.1)
        spin.grid(row=0, column=0)
        self.inputs.append(spin)
        ttk.Label(row, text="seconds").grid(row=0, column=1, padx=6)
        self.shape_box = self.menu_row(box, 9, "Video shape", SHAPES)
        self.format_box = self.menu_row(box, 10, "Export format", FORMATS)
        ttk.Label(box, wraplength=520, justify="left",
                  text="Videos that are not MP4 or MOV are saved as MP4 unless you choose a "
                       "format."
                  ).grid(row=11, column=0, columnspan=4, sticky="w", pady=(4, 16))

        self.go_btn = ttk.Button(box, text="Make my video", command=self.start)
        self.go_btn.grid(row=12, column=0, columnspan=4, sticky="ew", ipady=6)
        self.status = ttk.Label(box, text="", wraplength=520, justify="left")
        self.status.grid(row=13, column=0, columnspan=4, sticky="w", pady=(16, 4))
        self.bar = ttk.Progressbar(box, mode="determinate", maximum=100)
        self.bar.grid(row=14, column=0, columnspan=4, sticky="ew", pady=(0, 8))
        steps = ttk.Frame(box)
        steps.grid(row=15, column=0, columnspan=4, sticky="w")
        self.bold = font.nametofont("TkDefaultFont").copy()
        self.bold.configure(weight="bold")
        self.steps: dict[str, tuple[ttk.Label, ttk.Label]] = {}
        for i, (key, words) in enumerate(STAGES):
            name, state = ttk.Label(steps, text=words, width=24), ttk.Label(steps, width=10)
            name.grid(row=i, column=0, sticky="w")
            state.grid(row=i, column=1, sticky="w")
            self.steps[key] = (name, state)
        row = ttk.Frame(box)
        row.grid(row=16, column=0, columnspan=4, sticky="w", pady=(12, 0))
        self.play_btn = ttk.Button(row, text="Play it", state="disabled",
                                   command=lambda: self.open(self.out))
        self.play_btn.grid(row=0, column=0, padx=(0, 8))
        self.show_btn = ttk.Button(row, text="Open folder", state="disabled",
                                   command=lambda: self.open(os.path.dirname(self.out)))
        self.show_btn.grid(row=0, column=1)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    def file_row(self, box: ttk.Frame, row: int, key: str, label: str, types: list) -> None:
        """One 'label | file name | Choose | Clear' line."""
        ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=3)
        self.file_lbls[key] = ttk.Label(box, width=34)
        self.file_lbls[key].grid(row=row, column=1, sticky="w")

        def pick() -> None:
            path = filedialog.askopenfilename(parent=self.root, title=f"Choose: {label}",
                                              filetypes=types)
            if path:
                self.choose(key, path)

        choose = ttk.Button(box, text="Choose...", command=pick)
        choose.grid(row=row, column=2, padx=(8, 4))
        self.inputs.append(choose)
        if key != "video":
            clear = ttk.Button(box, text="Clear", command=lambda: self.choose(key, None))
            clear.grid(row=row, column=3)
            self.clear_btns[key] = clear

    def menu_row(self, box: ttk.Frame, row: int, label: str, choices: dict) -> ttk.Combobox:
        """One 'label | menu' line, starting on the first choice."""
        ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", pady=3)
        menu = ttk.Combobox(box, state="readonly", width=26, values=list(choices))
        menu.current(0)
        menu.grid(row=row, column=1, columnspan=3, sticky="w")

        def picked(_event) -> None:
            menu.selection_clear()
            self.reset()

        menu.bind("<<ComboboxSelected>>", picked)
        return menu

    def choose(self, key: str, path: str | None) -> None:
        self.paths[key] = os.path.normpath(path) if path else None
        self.reset()

    def reset(self) -> None:
        """A choice changed, so the last run's progress no longer applies."""
        self.stage = None
        self.status["text"] = ""
        self.refresh()

    def pick_color(self, _event=None) -> None:
        name = self.color_box.get()
        if name == CUSTOM_COLOR:
            picked = colorchooser.askcolor(self.color, parent=self.root, title="Caption color")[1]
            self.color = picked or self.color   # cancelled: keep what was there
        else:
            code = autoedit.COLOR_NAMES.get(name.lower())
            self.color = f"#{code}" if code else None
        self.color_box.set(self.color_name())
        self.color_box.selection_clear()
        self.refresh()

    def color_name(self) -> str:
        if not self.color:
            return AUTO_COLOR
        code = self.color.lstrip("#").upper()
        names = {v: k.title() for k, v in autoedit.COLOR_NAMES.items()}
        return names.get(code, f"#{code}")

    def refresh(self) -> None:
        """Make every control match the current choices."""
        for key, lbl in self.file_lbls.items():
            name = os.path.basename(self.paths[key] or "") or "None chosen"
            lbl["text"] = name if len(name) <= 34 else f"{name[:16]}...{name[-15:]}"
        for w in self.inputs:
            w["state"] = "disabled" if self.busy else "normal"
        for key, btn in self.clear_btns.items():
            btn["state"] = "normal" if self.paths[key] and not self.busy else "disabled"
        for menu in (self.shape_box, self.format_box):
            menu["state"] = "disabled" if self.busy else "readonly"
        colors = self.captions.get() and not self.busy
        self.color_box["state"] = "readonly" if colors else "disabled"
        self.swatch["background"] = self.color or self.no_color
        self.go_btn["state"] = "normal" if self.paths["video"] and not self.busy else "disabled"
        self.show_progress()

    def show_progress(self) -> None:
        """Draw the bar and the stage list from self.stage and self.fraction."""
        keys = [k for k, _ in STAGES if k != "captions" or self.captions.get()]
        at = {None: -1, "done": len(keys)}.get(self.stage)
        if at is None:
            at = keys.index(self.stage)
        percent = int(self.fraction * 100)
        for key, (name, state) in self.steps.items():
            active = key == self.stage
            if key not in keys:
                state["text"] = "Off"
            elif active:
                state["text"] = f"{percent}%" if self.busy else "Stopped"
            else:
                state["text"] = "Done" if keys.index(key) < at else "Waiting" if self.busy else ""
            name["font"] = state["font"] = self.bold if active else "TkDefaultFont"
        self.bar["value"] = {None: 0, "done": 100}.get(self.stage, percent)
        if self.busy and self.stage:
            self.status["text"] = (f"Stage {at + 1} of {len(keys)}: "
                                   f"{dict(STAGES)[self.stage]} - {percent}%")

    def pause_seconds(self) -> float | None:
        """The typed pause length, or None if it is not usable."""
        try:
            value = float(self.pause.get().replace(",", "."))
        except ValueError:
            return None
        return value if PAUSE_MIN <= value <= PAUSE_MAX else None

    def start(self) -> None:
        pause = self.pause_seconds()
        if pause is None:
            messagebox.showerror(TITLE, "The pause length must be a number of seconds from "
                                        f"{PAUSE_MIN} to {PAUSE_MAX:g}, such as {PAUSE}.")
            return
        src = self.paths["video"]
        fmt = FORMATS[self.format_box.get()] or autoedit.format_like(src)
        self.out = free_name(os.path.splitext(src)[0] + "_edited" + autoedit.FORMATS[fmt][0])
        self.busy, self.stage, self.fraction = True, None, 0.0
        self.refresh()
        self.play_btn["state"] = self.show_btn["state"] = "disabled"
        self.status["text"] = "Starting..."
        options = {"logo": self.paths["logo"], "end_image": self.paths["end"],
                   "captions": self.captions.get(), "color": self.color,
                   "mode": SHAPES[self.shape_box.get()], "fmt": fmt, "pause": pause}
        self.worker = threading.Thread(target=self.work, args=(src, self.out, options),
                                       daemon=True)
        self.worker.start()
        self.root.after(100, self.poll)

    def work(self, src: str, out: str, options: dict) -> None:
        error = edit(src, out, lambda line: None, **options,
                     progress=lambda stage, done: self.events.put(("progress", (stage, done))))
        self.events.put(("done", error))

    def poll(self) -> None:
        while not self.events.empty():
            kind, value = self.events.get()
            if kind == "done":
                self.finish(value)
                return
            self.stage, self.fraction = value
            self.show_progress()
        self.root.after(100, self.poll)

    def finish(self, error: str | None) -> None:
        self.busy = False
        if not error:
            self.stage = "done"
        self.refresh()
        if error:
            self.status["text"] = "That did not work."
            messagebox.showerror(TITLE, error)
        else:
            self.status["text"] = f"Done! Saved as {os.path.basename(self.out)}, next to the original."
            self.play_btn["state"] = self.show_btn["state"] = "normal"

    def open(self, path: str) -> None:
        if os.name == "nt":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.run(["open", path])
        else:
            # the packed app looks in its own libraries first; the player must not
            env = dict(os.environ)
            env.pop("LD_LIBRARY_PATH", None)
            if "LD_LIBRARY_PATH_ORIG" in env:
                env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
            subprocess.Popen(["xdg-open", path], env=env)

    def close(self) -> None:
        if self.busy:
            if not messagebox.askokcancel(TITLE, "Your video is not finished. Stop and close?"):
                return
            child = QuietPopen.current
            if child and child.poll() is None:
                child.kill()
            self.worker.join(5)                 # let it delete its working files
        self.root.destroy()


def main() -> None:
    # captioning starts a helper copy of the packed app; without this line that
    # copy would open a second window
    multiprocessing.freeze_support()
    if len(sys.argv) == 10 and sys.argv[1] == "--check":
        root = tk.Tk()                          # proves the window can open here
        App(root)
        root.update()
        root.destroy()
        src, out, log, logo, end_image, color, mode, fmt = sys.argv[2:]
        lines: list[str] = []
        error = edit(src, out, lines.append, logo, end_image, color=color, mode=mode, fmt=fmt)
        with open(log, "w", encoding="utf-8") as f:
            f.write("\n".join(lines + [f"ERROR {error}" if error else "OK"]) + "\n")
        sys.exit(1 if error else 0)
    root = tk.Tk()
    app = App(root)
    if len(sys.argv) == 2 and os.path.isfile(sys.argv[1]):   # video dropped on the exe
        app.choose("video", sys.argv[1])
    root.mainloop()


if __name__ == "__main__":
    main()
