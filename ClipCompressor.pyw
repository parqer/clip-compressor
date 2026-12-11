"""Clip Compressor - drop clips in, get files under a size limit (e.g. Discord's) out."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from tkinterdnd2 import DND_FILES, TkinterDnD

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compress  # noqa: E402

FROZEN = getattr(sys, "frozen", False)
# Bundled resources (icon) live in PyInstaller's temp unpack folder when packaged.
APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
# That folder is wiped on exit, so the packaged exe keeps settings in %APPDATA%.
SETTINGS_FILE = (Path(os.environ.get("APPDATA", Path.home())) / "ClipCompressor" / "settings.json"
                 if FROZEN else APP_DIR / "settings.json")
DEFAULT_SETTINGS = {"target_mb": 20.0, "dest_dir": ""}
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".wmv", ".m4v", ".ts"}


def load_settings() -> dict:
    try:
        return {**DEFAULT_SETTINGS, **json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return dict(DEFAULT_SETTINGS)


def save_settings(s: dict) -> None:
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    except OSError:
        pass


def fmt_len(sec: float) -> str:
    m, s = divmod(int(round(sec)), 60)
    return f"{m}:{s:02d}"


class Item:
    def __init__(self, probe: compress.Probe) -> None:
        self.probe = probe
        self.plan: compress.Plan | None = None
        self.status = "Ready"
        self.output: Path | None = None


class App:
    COLUMNS = ("file", "length", "original", "output", "estimate", "quality", "status")
    HEADINGS = ("File", "Length", "Original", "Output res", "Est. size", "Quality", "Status")
    WIDTHS = (260, 55, 75, 95, 120, 65, 130)

    def __init__(self, root: TkinterDnD.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self.items: dict[str, Item] = {}
        self.events: queue.Queue = queue.Queue()
        self.encoder: compress.Encoder | None = None
        self.worker: threading.Thread | None = None

        root.title("Clip Compressor")
        root.geometry("900x460")
        root.minsize(720, 360)

        outer = ttk.Frame(root, padding=10)
        outer.pack(fill="both", expand=True)

        # Drop zone + list
        self.drop_hint = ttk.Label(
            outer, anchor="center", style="Hint.TLabel",
            text="Drop video clips anywhere in this window  -  or click Add clips")
        self.drop_hint.pack(fill="x", pady=(0, 6))

        tree_frame = ttk.Frame(outer)
        tree_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tree_frame, columns=self.COLUMNS, show="headings",
                                 selectmode="extended")
        for col, head, w in zip(self.COLUMNS, self.HEADINGS, self.WIDTHS):
            self.tree.heading(col, text=head)
            self.tree.column(col, width=w, anchor="w" if col == "file" else "center",
                             stretch=(col == "file"))
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda e: self.open_output())

        # Settings row
        opts = ttk.Frame(outer)
        opts.pack(fill="x", pady=(8, 0))
        ttk.Label(opts, text="Target size (MB):").pack(side="left")
        self.target_var = tk.StringVar(value=f"{self.settings['target_mb']:g}")
        tgt = ttk.Spinbox(opts, from_=1, to=500, increment=1, width=6,
                          textvariable=self.target_var, command=self.on_target_changed)
        tgt.pack(side="left", padx=(4, 16))
        tgt.bind("<FocusOut>", lambda e: self.on_target_changed())
        tgt.bind("<Return>", lambda e: self.on_target_changed())

        ttk.Label(opts, text="Save to:").pack(side="left")
        self.dest_var = tk.StringVar()
        ttk.Entry(opts, textvariable=self.dest_var, state="readonly").pack(
            side="left", fill="x", expand=True, padx=4)
        ttk.Button(opts, text="Browse...", command=self.pick_dest).pack(side="left")
        ttk.Button(opts, text="Same as clip", command=self.clear_dest).pack(side="left", padx=(4, 0))
        self.refresh_dest_label()

        # Buttons + progress
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="Add clips...", command=self.browse_files).pack(side="left")
        ttk.Button(bar, text="Remove", command=self.remove_selected).pack(side="left", padx=4)
        ttk.Button(bar, text="Clear", command=self.clear).pack(side="left")
        ttk.Button(bar, text="Open output", command=self.open_output).pack(side="left", padx=4)
        self.cancel_btn = ttk.Button(bar, text="Cancel", command=self.cancel, state="disabled")
        self.cancel_btn.pack(side="right")
        self.go_btn = ttk.Button(bar, text="Compress", command=self.start)
        self.go_btn.pack(side="right", padx=4)

        self.progress = ttk.Progressbar(outer, maximum=1.0)
        self.progress.pack(fill="x", pady=(8, 2))
        self.status_var = tk.StringVar(value="")
        ttk.Label(outer, textvariable=self.status_var, style="Hint.TLabel").pack(fill="x")

        root.drop_target_register(DND_FILES)
        root.dnd_bind("<<Drop>>", self.on_drop)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self.poll_events)

        # Files passed on the command line (e.g. dropped onto a desktop shortcut).
        if len(sys.argv) > 1:
            self.add_files(sys.argv[1:])

    # ---------- settings ----------
    def target_mb(self) -> float | None:
        try:
            v = float(self.target_var.get())
            return v if v > 0 else None
        except ValueError:
            return None

    def on_target_changed(self) -> None:
        v = self.target_mb()
        if v is None:
            self.target_var.set(f"{self.settings['target_mb']:g}")
            return
        self.settings["target_mb"] = v
        save_settings(self.settings)
        for iid, it in self.items.items():
            if it.status in ("Ready", "Skipped"):
                self.replan(iid)
        self.update_summary()

    def refresh_dest_label(self) -> None:
        self.dest_var.set(self.settings["dest_dir"] or "(same folder as each clip)")

    def pick_dest(self) -> None:
        d = filedialog.askdirectory(initialdir=self.settings["dest_dir"] or None)
        if d:
            self.settings["dest_dir"] = d
            save_settings(self.settings)
            self.refresh_dest_label()

    def clear_dest(self) -> None:
        self.settings["dest_dir"] = ""
        save_settings(self.settings)
        self.refresh_dest_label()

    # ---------- list ----------
    def on_drop(self, event) -> None:
        self.add_files(self.root.tk.splitlist(event.data))

    def browse_files(self) -> None:
        files = filedialog.askopenfilenames(
            filetypes=[("Video files", " ".join(f"*{e}" for e in sorted(VIDEO_EXTS))),
                       ("All files", "*.*")])
        self.add_files(files)

    def add_files(self, paths) -> None:
        errors = []
        existing = {str(it.probe.path) for it in self.items.values()}
        for raw in paths:
            path = Path(raw)
            if path.is_dir():
                errors.append(f"{path.name}: folders aren't supported, drop the clips")
                continue
            if str(path) in existing:
                continue
            try:
                p = compress.probe(path)
            except Exception as e:  # noqa: BLE001 - show any probe failure to the user
                errors.append(f"{path.name}: {e}")
                continue
            iid = self.tree.insert("", "end")
            self.items[iid] = Item(p)
            self.replan(iid)
        if errors:
            messagebox.showwarning("Some files were skipped", "\n".join(errors))
        self.update_summary()

    def replan(self, iid: str) -> None:
        it = self.items[iid]
        target = self.target_mb() or self.settings["target_mb"]
        it.plan = compress.plan(it.probe, target)
        it.status = "Skipped" if it.plan.skip_reason else "Ready"
        self.render(iid)

    def render(self, iid: str) -> None:
        it, p, pl = self.items[iid], self.items[iid].probe, self.items[iid].plan
        if pl.skip_reason:
            res, est, qual, status = "-", "-", "-", pl.skip_reason
        else:
            res = f"{pl.out_w}x{pl.out_h}"
            pct = (1 - pl.est_bytes / p.size) * 100
            est = f"~{compress.human(pl.est_bytes)} (-{pct:.0f}%)"
            qual, status = pl.quality, it.status
        if it.status not in ("Ready", "Skipped"):
            status = it.status
        self.tree.item(iid, values=(
            p.path.name, fmt_len(p.duration), compress.human(p.size), res, est, qual, status))

    def update_summary(self) -> None:
        ready = [it for it in self.items.values() if it.status == "Ready"]
        if not self.items:
            self.status_var.set("")
        elif ready:
            before = sum(it.probe.size for it in ready)
            after = sum(it.plan.est_bytes for it in ready)
            self.status_var.set(
                f"{len(ready)} clip(s) ready: {compress.human(before)} -> about "
                f"{compress.human(after)}. Two-pass encoding takes a while; "
                "quality column is a rough guide.")

    def remove_selected(self) -> None:
        if self.busy():
            return
        for iid in self.tree.selection():
            self.tree.delete(iid)
            self.items.pop(iid, None)
        self.update_summary()

    def clear(self) -> None:
        if self.busy():
            return
        self.tree.delete(*self.tree.get_children())
        self.items.clear()
        self.progress["value"] = 0
        self.update_summary()

    def open_output(self) -> None:
        sel = self.tree.selection() or tuple(
            iid for iid, it in self.items.items() if it.output)
        for iid in sel:
            it = self.items.get(iid)
            if it and it.output and it.output.exists():
                subprocess.Popen(["explorer", "/select,", str(it.output)])
                return
        if self.settings["dest_dir"] and os.path.isdir(self.settings["dest_dir"]):
            os.startfile(self.settings["dest_dir"])

    # ---------- encoding ----------
    def busy(self) -> bool:
        return self.worker is not None and self.worker.is_alive()

    def start(self) -> None:
        if self.busy():
            return
        self.on_target_changed()
        jobs = [iid for iid in self.tree.get_children() if self.items[iid].status == "Ready"]
        if not jobs:
            self.status_var.set("Nothing to compress.")
            return
        dest = Path(self.settings["dest_dir"]) if self.settings["dest_dir"] else None
        if dest and not dest.is_dir():
            messagebox.showerror("Save folder missing", f"{dest} doesn't exist.")
            return
        self.go_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.encoder = compress.Encoder()
        self.worker = threading.Thread(target=self.run_jobs, args=(jobs, dest), daemon=True)
        self.worker.start()

    def run_jobs(self, jobs: list[str], dest: Path | None) -> None:
        total = len(jobs)
        for n, iid in enumerate(jobs):
            it = self.items.get(iid)
            if it is None:
                continue
            out = compress.output_path(it.probe.path, dest)
            name = it.probe.path.name

            def prog(stage: str, frac: float, iid=iid, n=n, name=name) -> None:
                self.events.put(("progress", iid, stage, (n + frac) / total, name, n, total))

            try:
                size = self.encoder.encode(it.probe, it.plan, out, prog)
                self.events.put(("done", iid, out, size))
            except compress.Cancelled:
                self.events.put(("cancelled", iid))
                break
            except Exception as e:  # noqa: BLE001
                self.events.put(("error", iid, str(e)))
        self.events.put(("finished",))

    def poll_events(self) -> None:
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind == "progress":
                    _, iid, stage, overall, name, n, total = ev
                    self.items[iid].status = stage
                    self.render(iid)
                    self.progress["value"] = overall
                    self.status_var.set(f"[{n + 1}/{total}] {name} - {stage}")
                elif kind == "done":
                    _, iid, out, size = ev
                    it = self.items[iid]
                    it.output = out
                    over = size > it.plan.target_bytes
                    it.status = (f"OVER: {compress.human(size)}" if over
                                 else f"Done: {compress.human(size)}")
                    self.render(iid)
                elif kind == "cancelled":
                    self.items[ev[1]].status = "Ready"
                    self.render(ev[1])
                    self.status_var.set("Cancelled.")
                elif kind == "error":
                    _, iid, msg = ev
                    self.items[iid].status = "Error"
                    self.render(iid)
                    messagebox.showerror("Encode failed", f"{self.items[iid].probe.path.name}:\n\n{msg}")
                elif kind == "finished":
                    self.go_btn.configure(state="normal")
                    self.cancel_btn.configure(state="disabled")
                    if not self.status_var.get().startswith("Cancelled"):
                        self.progress["value"] = 1.0
                        self.status_var.set("All done. Double-click a row to show the file.")
        except queue.Empty:
            pass
        self.root.after(100, self.poll_events)

    def cancel(self) -> None:
        if self.encoder:
            self.encoder.cancel()

    def on_close(self) -> None:
        if self.busy():
            if not messagebox.askyesno("Still compressing", "Stop the current encode and quit?"):
                return
            self.cancel()
        self.root.destroy()


BG = "#1e1f22"        # window background
SURFACE = "#2b2d31"   # list / buttons
FIELD = "#383a40"     # inputs, hovered buttons
BORDER = "#3f4147"
FG = "#dbdee1"
MUTED = "#949ba4"
ACCENT = "#5865f2"


def apply_dark_theme(root: tk.Tk) -> None:
    st = ttk.Style(root)
    st.theme_use("clam")   # the native Windows themes can't be recoloured
    root.configure(bg=BG)
    st.configure(".", background=BG, foreground=FG, fieldbackground=FIELD,
                 bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                 troughcolor=SURFACE, focuscolor=ACCENT, insertcolor=FG,
                 selectbackground=ACCENT, selectforeground="#ffffff")
    st.configure("Hint.TLabel", foreground=MUTED)
    st.configure("TButton", background=SURFACE, padding=(10, 4))
    st.map("TButton",
           background=[("disabled", BG), ("pressed", ACCENT), ("active", FIELD)],
           foreground=[("disabled", "#5c5f66")])
    for widget in ("TEntry", "TSpinbox"):
        st.configure(widget, fieldbackground=FIELD, foreground=FG, arrowcolor=FG)
        st.map(widget, fieldbackground=[("readonly", FIELD)],
               foreground=[("readonly", FG)])
    st.configure("Treeview", background=SURFACE, fieldbackground=SURFACE,
                 foreground=FG, rowheight=24, borderwidth=0)
    st.map("Treeview", background=[("selected", ACCENT)],
           foreground=[("selected", "#ffffff")])
    st.configure("Treeview.Heading", background=FIELD, foreground=FG, relief="flat")
    st.map("Treeview.Heading", background=[("active", BORDER)])
    st.configure("Vertical.TScrollbar", background=FIELD, arrowcolor=FG,
                 troughcolor=SURFACE)
    # clam paints disabled (nothing to scroll) / hovered scrollbars light grey by default.
    st.map("Vertical.TScrollbar",
           background=[("disabled", SURFACE), ("active", BORDER)],
           arrowcolor=[("disabled", MUTED)])
    st.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=SURFACE)

    # Dark title bar (Windows 10 2004+ / 11). Ignored silently where unsupported.
    if sys.platform == "win32":
        try:
            import ctypes
            root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            on = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)
        except (OSError, AttributeError):
            pass


def main() -> None:
    root = TkinterDnD.Tk()
    icon = APP_DIR / "icon.ico"
    if icon.exists():
        root.iconbitmap(default=str(icon))   # window, taskbar button and dialogs
    apply_dark_theme(root)
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
