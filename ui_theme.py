import tkinter as tk
from tkinter import ttk
from pathlib import Path
from tagger_core import get_drives

THEMES = {
    "dark": {"bg": "#12141a", "card": "#1b1f29", "inp": "#252a37", "drop": "#182232", "brd": "#2e3546",
             "acc": "#3b82f6", "acc_h": "#2563eb", "dng": "#ef4444", "dng_h": "#dc2626", "ok": "#10b981",
             "wrn": "#f59e0b", "txt": "#f1f5f9", "mut": "#94a3b8", "btn_h": "#32394b"},
    "light": {"bg": "#f1f5f9", "card": "#ffffff", "inp": "#e2e8f0", "drop": "#dbeafe", "brd": "#cbd5e1",
              "acc": "#2563eb", "acc_h": "#1d4ed8", "dng": "#dc2626", "dng_h": "#b91c1c", "ok": "#059669",
              "wrn": "#d97706", "txt": "#0f172a", "mut": "#475569", "btn_h": "#cbd5e1"},
}
C = dict(THEMES["dark"])

def set_theme(mode: str): C.clear(); C.update(THEMES.get(mode, THEMES["dark"]))

def apply_theme(root: tk.Misc):
    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=C["bg"], foreground=C["txt"], font=("Segoe UI", 9))
    s.configure("TFrame", background=C["bg"])
    s.configure("Card.TFrame", background=C["card"])
    s.configure("TLabel", background=C["card"], foreground=C["txt"])
    s.configure("Hdr.TLabel", background=C["bg"], foreground=C["txt"], font=("Segoe UI", 13, "bold"))
    s.configure("Sub.TLabel", background=C["bg"], foreground=C["mut"], font=("Segoe UI", 9))
    s.configure("Sec.TLabel", background=C["card"], foreground=C["mut"], font=("Segoe UI", 8, "bold"))
    s.configure("TEntry", fieldbackground=C["inp"], foreground=C["txt"], insertcolor=C["txt"], bordercolor=C["brd"], padding=(8, 5))
    s.map("TEntry", bordercolor=[("focus", C["acc"])])
    s.configure("TCombobox", fieldbackground=C["inp"], background=C["inp"], foreground=C["txt"], arrowcolor=C["txt"], bordercolor=C["brd"])
    s.configure("Sec.TButton", background=C["inp"], foreground=C["txt"], borderwidth=0, padding=(10, 5))
    s.map("Sec.TButton", background=[("active", C["btn_h"]), ("disabled", C["inp"])], foreground=[("disabled", C["mut"])])
    s.configure("Pri.TButton", background=C["acc"], foreground="#fff", borderwidth=0, padding=(12, 5), font=("Segoe UI", 9, "bold"))
    s.map("Pri.TButton", background=[("active", C["acc_h"]), ("disabled", C["inp"])], foreground=[("disabled", C["mut"])])
    s.configure("Dng.TButton", background=C["dng"], foreground="#fff", borderwidth=0, padding=(10, 5), font=("Segoe UI", 9, "bold"))
    s.map("Dng.TButton", background=[("active", C["dng_h"]), ("disabled", C["inp"])], foreground=[("disabled", C["mut"])])
    s.configure("Mod.Horizontal.TProgressbar", troughcolor=C["inp"], background=C["acc"], borderwidth=0, thickness=8)

def make_card(parent: tk.Misc, title: str) -> ttk.Frame:
    outer = tk.Frame(parent, bg=C["brd"], padx=1, pady=1)
    outer.pack(fill="x", padx=16, pady=(0, 8))
    card = ttk.Frame(outer, style="Card.TFrame", padding=(12, 8))
    card.pack(fill="both", expand=True)
    ttk.Label(card, text=title, style="Sec.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 4))
    return card

class DriveBrowser(tk.Toplevel):
    def __init__(self, parent, init_p: str, cb):
        super().__init__(parent)
        self.title("Select Folder"); self.geometry("480x350"); self.configure(bg=C["bg"])
        self.transient(parent); self.grab_set(); self.cb = cb; drvs = get_drives()
        top = tk.Frame(self, bg=C["bg"]); top.pack(fill="x", padx=12, pady=(12, 6))
        self.dv = tk.StringVar(value=drvs[-1] if drvs else "C:\\")
        c = ttk.Combobox(top, textvariable=self.dv, values=drvs, state="readonly", width=20); c.pack(side="left")
        c.bind("<<ComboboxSelected>>", lambda _: self.load(Path(self.dv.get()[:3]) if Path(self.dv.get()[:3]).exists() else Path(self.dv.get().split("-> ")[1])))
        ttk.Button(top, text="Up", style="Sec.TButton", width=4, command=lambda: self.load(self.cur.parent)).pack(side="left", padx=5)
        self.cv = tk.StringVar(); e = ttk.Entry(top, textvariable=self.cv); e.pack(side="left", expand=True, fill="x")
        e.bind("<Return>", lambda _: self.load(Path(self.cv.get().strip())))
        wrap = tk.Frame(self, bg=C["brd"], padx=1, pady=1); wrap.pack(fill="both", expand=True, padx=12, pady=4)
        self.lb = tk.Listbox(wrap, bg=C["card"], fg=C["txt"], selectbackground=C["acc"], highlightthickness=0, borderwidth=0); self.lb.pack(fill="both", expand=True)
        self.lb.bind("<Double-1>", lambda _: self.load(self.cur / self.lb.get(self.lb.curselection()[0]).strip()) if self.lb.curselection() else None)
        bot = tk.Frame(self, bg=C["bg"]); bot.pack(fill="x", padx=12, pady=(6, 12))
        ttk.Button(bot, text="Cancel", style="Sec.TButton", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(bot, text="Select", style="Pri.TButton", command=lambda: (self.cb(str(self.cur)), self.destroy())).pack(side="right")
        self.load(Path(init_p) if init_p and Path(init_p).exists() else Path("C:\\"))

    def load(self, p: Path):
        self.cur = p; self.cv.set(str(p)); self.lb.delete(0, "end")
        try: [self.lb.insert("end", f"  {d.name}") for d in sorted(p.iterdir(), key=lambda x: x.name.lower()) if d.is_dir() and not d.name.startswith(("#", "@", "$", "."))]
        except Exception as e: self.lb.insert("end", f"  [Error: {e}]")
