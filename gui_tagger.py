import json, threading, tkinter as tk
from tkinter import ttk, scrolledtext
from pathlib import Path
from tkinterdnd2 import DND_FILES, TkinterDnD
from tagger_core import run_batch, TEMPLATE_VARS, format_template
from ui_theme import C, apply_theme, set_theme, make_card, DriveBrowser
import sys

CFG = Path(sys.executable).parent / "config.json" if getattr(sys, "frozen", False) else Path("config.json")

DEF_DIR = "{Series} ({Volume})"
DEF_FILE = "{Series} ({Volume}) {Number}"
SAMPLE_META = {"{Publisher}": "Marvel", "{Series}": "The Avengers", "{Volume}": "1998", "{Number}": "0501", "{RawNumber}": "501", "{Title}": "Avengers Disassembled", "{Year}": "2004", "{Month}": "08"}

class App(TkinterDnD.Tk):
    def __init__(self):
        super().__init__(); self.title("ComicVine Auto-Tagger"); self.geometry("760x720"); self.configure(bg=C["bg"])
        ico = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "app_icon.ico"
        if ico.exists(): self.iconbitmap(str(ico))
        self.busy = False; self.stop_ev = threading.Event(); apply_theme(self)
        hdr = ttk.Frame(self); hdr.pack(fill="x", padx=16, pady=(12, 6))
        tc = ttk.Frame(hdr); tc.pack(side="left")
        ttk.Label(tc, text="ComicVine Auto-Tagger", style="Hdr.TLabel").pack(anchor="w")
        ttk.Label(tc, text="AI cover scanner with automated ComicInfo.xml tagging", style="Sub.TLabel").pack(anchor="w")
        self.badge = tk.Label(hdr, text="IDLE", bg=C["inp"], fg=C["mut"], font=("Segoe UI", 8, "bold"), padx=10, pady=4); self.badge.pack(side="right")
        self.mode = "dark"
        self.thm_btn = ttk.Button(hdr, text="☀ Light", style="Sec.TButton", command=self.toggle_theme); self.thm_btn.pack(side="right", padx=(0, 8))
        kf = make_card(self, "API CREDENTIALS"); self.gk, self.ck = tk.StringVar(), tk.StringVar()
        for r, (lbl, var) in enumerate([("Gemini Key", self.gk), ("ComicVine Key", self.ck)], 1):
            ttk.Label(kf, text=lbl).grid(row=r, column=0, padx=(0, 8), pady=3, sticky="w")
            ttk.Entry(kf, textvariable=var, show="•").grid(row=r, column=1, padx=4, pady=3, sticky="ew")
        ttk.Button(kf, text="Save", style="Sec.TButton", command=self.save_cfg).grid(row=1, column=2, rowspan=2, padx=(8, 0), pady=3, sticky="ns"); kf.columnconfigure(1, weight=1)
        pf = make_card(self, "LIBRARY DIRECTORIES"); self.pv, self.ov = tk.StringVar(), tk.StringVar()
        for r, (lbl, var) in enumerate([("Source", self.pv), ("Output", self.ov)], 1):
            ttk.Label(pf, text=lbl).grid(row=r, column=0, padx=(0, 8), pady=3, sticky="w")
            ttk.Entry(pf, textvariable=var).grid(row=r, column=1, padx=4, pady=3, sticky="ew")
            ttk.Button(pf, text="Browse", style="Sec.TButton", command=lambda v=var: DriveBrowser(self, v.get().strip(), lambda p: (v.set(p), self.save_cfg()))).grid(row=r, column=2, padx=(6, 0), pady=3)
        bc = ttk.Frame(pf, style="Card.TFrame"); bc.grid(row=1, column=3, rowspan=2, padx=(8, 0), pady=3, sticky="ns")
        self.scan_btn = ttk.Button(bc, text="▶ Scan", style="Pri.TButton", command=lambda: self.queue([Path(self.pv.get().strip().strip('"'))]) if self.pv.get().strip() else None); self.scan_btn.pack(fill="x", expand=True, pady=(0, 3))
        self.stop_btn = ttk.Button(bc, text="■ Stop", style="Dng.TButton", state="disabled", command=self.req_stop); self.stop_btn.pack(fill="x", expand=True); pf.columnconfigure(1, weight=1)
        nf = make_card(self, "NAMING & ORGANIZATION")
        self.dtv, self.ftv = tk.StringVar(value=DEF_DIR), tk.StringVar(value=DEF_FILE)
        ttk.Label(nf, text="Folder Path").grid(row=1, column=0, padx=(0, 8), pady=3, sticky="w")
        self.dir_ent = ttk.Entry(nf, textvariable=self.dtv); self.dir_ent.grid(row=1, column=1, padx=4, pady=3, sticky="ew")
        ttk.Label(nf, text="File Name").grid(row=2, column=0, padx=(0, 8), pady=3, sticky="w")
        self.file_ent = ttk.Entry(nf, textvariable=self.ftv); self.file_ent.grid(row=2, column=1, padx=4, pady=3, sticky="ew")
        ttk.Button(nf, text="Reset", style="Sec.TButton", command=self.reset_tpl).grid(row=1, column=2, rowspan=2, padx=(8, 0), pady=3, sticky="ns")
        self.active_ent = self.file_ent
        for e in (self.dir_ent, self.file_ent): e.bind("<FocusIn>", lambda ev, w=e: setattr(self, "active_ent", w))
        tf = ttk.Frame(nf, style="Card.TFrame"); tf.grid(row=3, column=1, columnspan=2, padx=4, pady=(4, 2), sticky="w")
        # Inside __init__ where TEMPLATE_VARS buttons are created:
        self.tok_btns = []
        for tok in TEMPLATE_VARS:
            b = tk.Button(tf, text=f"+ {tok}", bg=C["inp"], fg=C["acc"], activebackground=C["acc"], activeforeground="#ffffff", relief="flat", font=("Consolas", 8, "bold"), padx=6, pady=2, cursor="hand2", command=lambda t=tok: self.ins_tok(t))
            b.pack(side="left", padx=(0, 4))
            self.tok_btns.append(b)
        self.prev_lbl = ttk.Label(nf, text="", style="Sub.TLabel"); self.prev_lbl.grid(row=4, column=1, columnspan=2, padx=4, pady=(2, 0), sticky="w")
        nf.columnconfigure(1, weight=1)
        for v in (self.dtv, self.ftv): v.trace_add("write", lambda *_: self.upd_prev())
        self.db = tk.Frame(self, bg=C["acc"], padx=1, pady=1); self.db.pack(fill="x", padx=16, pady=(2, 8))
        self.df = tk.Frame(self.db, bg=C["drop"], height=44); self.df.pack(fill="both", expand=True); self.df.pack_propagate(False)
        self.dl = tk.Label(self.df, text="⬇  Drag & Drop .CBZ / .CBR / .CB7 files or folders here", bg=C["drop"], fg=C["acc"], font=("Segoe UI", 9, "bold")); self.dl.pack(expand=True, fill="both")
        for w in (self.df, self.dl): w.drop_target_register(DND_FILES); w.dnd_bind("<<Drop>>", lambda e: self.queue([Path(p) for p in self.tk.splitlist(e.data)]))
        sb = ttk.Frame(self); sb.pack(fill="x", padx=16, pady=(0, 3))
        self.stat_lbl = ttk.Label(sb, text="Ready • 0 / 0 processed", style="Sub.TLabel"); self.stat_lbl.pack(side="left")
        self.cnt_lbl = ttk.Label(sb, text="Matched: 0  |  Errors: 0", style="Sub.TLabel"); self.cnt_lbl.pack(side="right")
        self.prog = ttk.Progressbar(self, mode="determinate", style="Mod.Horizontal.TProgressbar"); self.prog.pack(fill="x", padx=16, pady=(0, 8))
        lh = ttk.Frame(self); lh.pack(fill="x", padx=16, pady=(0, 3))
        ttk.Label(lh, text="ACTIVITY LOG", font=("Segoe UI", 8, "bold"), foreground=C["mut"]).pack(side="left")
        ttk.Button(lh, text="Clear", style="Sec.TButton", command=self.clear_log).pack(side="right")
        lw = tk.Frame(self, bg=C["brd"], padx=1, pady=1); lw.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        self.box = scrolledtext.ScrolledText(lw, state="disabled", bg="#0d0f14", fg=C["txt"], font=("Consolas", 9), wrap="word", borderwidth=0, padx=10, pady=8); self.box.pack(fill="both", expand=True)
        for t, col in [("ok", C["ok"]), ("err", C["dng"]), ("warn", C["wrn"]), ("info", "#60a5fa"), ("muted", C["mut"])]: self.box.tag_config(t, foreground=col)
        if CFG.exists():
            d = json.loads(CFG.read_text("utf-8"))
            self.gk.set(d.get("g", "")); self.ck.set(d.get("c", "")); self.pv.set(d.get("p", "")); self.ov.set(d.get("o", ""))
            self.dtv.set(d.get("dir_tpl", DEF_DIR)); self.ftv.set(d.get("file_tpl", DEF_FILE))
        self.upd_prev()
    def ins_tok(self, tok: str): self.active_ent.insert("insert", tok); self.active_ent.focus_set()
    def reset_tpl(self): self.dtv.set(DEF_DIR); self.ftv.set(DEF_FILE); self.save_cfg()
    def upd_prev(self):
        d = format_template(self.dtv.get(), SAMPLE_META, is_path=True)
        f = format_template(self.ftv.get(), SAMPLE_META, is_path=False)
        self.prev_lbl.configure(text=f"Preview: {Path(d) / f if d else f}.cbz")
    def clear_log(self): self.box.configure(state="normal"); self.box.delete("1.0", "end"); self.box.configure(state="disabled")
    def toggle_theme(self):
        self.mode = "light" if self.mode == "dark" else "dark"
        set_theme(self.mode); apply_theme(self); self.configure(bg=C["bg"])
        self.thm_btn.configure(text="☀ Light" if self.mode == "dark" else "🌙 Dark")
        for w in self.winfo_children():
            if isinstance(w, tk.Frame) and w not in (self.db,):
                w.configure(bg=C["brd"])
        self.db.configure(bg=C["acc"])
        self.df.configure(bg=C["drop"])
        self.dl.configure(bg=C["drop"], fg=C["acc"])
        for b in self.tok_btns:
            b.configure(bg=C["inp"], fg=C["acc"], activebackground=C["acc"], activeforeground="#ffffff")
        self.box.configure(bg=C["card"], fg=C["txt"])
        self.set_running(self.busy)
    def set_running(self, r: bool): self.busy = r; self.badge.configure(text="RUNNING" if r else "IDLE", bg="#1e3a8a" if r else C["inp"], fg="#93c5fd" if r else C["mut"]); self.scan_btn.configure(state="disabled" if r else "normal"); self.stop_btn.configure(state="normal" if r else "disabled")
    def req_stop(self): self.stop_ev.set(); self.stop_btn.configure(state="disabled"); self.log("[!] Stopping after current comic...", "warn")
    def save_cfg(self): CFG.write_text(json.dumps({"g": self.gk.get().strip(), "c": self.ck.get().strip(), "p": self.pv.get().strip(), "o": self.ov.get().strip(), "dir_tpl": self.dtv.get(), "file_tpl": self.ftv.get()}), "utf-8"); self.log("[System] Saved.", "muted")
    def log(self, m: str, tag=None):
        tag = tag or ("ok" if "[OK]" in m else "err" if any(k in m for k in ("[ERROR]", "[FATAL", "[Error]")) else "warn" if "[!]" in m else "info" if "-> Cover:" in m else "muted" if m.startswith(("[System]", "---")) else None)
        self.after(0, lambda: (self.box.configure(state="normal"), self.box.insert("end", m + "\n", tag or ()), self.box.see("end"), self.box.configure(state="disabled")))
    def on_prog(self, cur, tot, ok, err): self.after(0, lambda: (self.prog.configure(maximum=tot, value=cur), self.stat_lbl.configure(text=f"Processing • {cur} / {tot}"), self.cnt_lbl.configure(text=f"Matched: {ok}  |  Errors: {err}")))
    def queue(self, paths: list[Path]):
        if self.busy or not paths: return
        g, c, o = self.gk.get().strip(), self.ck.get().strip(), self.ov.get().strip().strip('"')
        if not g or not c or not o: return self.log("[Error] Enter API keys and Output folder.", "err")
        self.save_cfg(); self.stop_ev.clear(); self.set_running(True); self.prog["value"] = 0
        threading.Thread(target=run_batch, args=(paths, g, c, Path(o), self.stop_ev, self.log, self.on_prog, lambda: self.after(0, lambda: self.set_running(False)), self.dtv.get(), self.ftv.get()), daemon=True).start()
if __name__ == "__main__": App().mainloop()
