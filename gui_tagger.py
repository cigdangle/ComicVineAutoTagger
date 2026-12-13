import json, threading, tkinter as tk
from tkinter import ttk, scrolledtext
from pathlib import Path
from tkinterdnd2 import DND_FILES, TkinterDnD
from tagger_core import run_batch
from ui_theme import C, apply_theme, make_card, DriveBrowser

CFG = Path("config.json")

class App(TkinterDnD.Tk):
    def __init__(self):
        super().__init__(); self.title("ComicVine Auto-Tagger"); self.geometry("720x580"); self.configure(bg=C["bg"])
        self.busy = False; self.stop_ev = threading.Event(); apply_theme(self)

        hdr = ttk.Frame(self); hdr.pack(fill="x", padx=16, pady=(12, 6))
        tc = ttk.Frame(hdr); tc.pack(side="left")
        ttk.Label(tc, text="ComicVine Auto-Tagger", style="Hdr.TLabel").pack(anchor="w")
        ttk.Label(tc, text="AI cover scanner with automated ComicInfo.xml tagging", style="Sub.TLabel").pack(anchor="w")
        self.badge = tk.Label(hdr, text="IDLE", bg=C["inp"], fg=C["mut"], font=("Segoe UI", 8, "bold"), padx=10, pady=4); self.badge.pack(side="right")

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

        db = tk.Frame(self, bg=C["acc"], padx=1, pady=1); db.pack(fill="x", padx=16, pady=(2, 8))
        df = tk.Frame(db, bg=C["drop"], height=44); df.pack(fill="both", expand=True); df.pack_propagate(False)
        dl = tk.Label(df, text="⬇  Drag & Drop .CBZ / .CBR / .CB7 files or folders here", bg=C["drop"], fg="#93c5fd", font=("Segoe UI", 9, "bold")); dl.pack(expand=True, fill="both")
        for w in (df, dl): w.drop_target_register(DND_FILES); w.dnd_bind("<<Drop>>", lambda e: self.queue([Path(p) for p in self.tk.splitlist(e.data)]))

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
        if CFG.exists(): d = json.loads(CFG.read_text("utf-8")); self.gk.set(d.get("g", "")); self.ck.set(d.get("c", "")); self.pv.set(d.get("p", "")); self.ov.set(d.get("o", ""))

    def clear_log(self): self.box.configure(state="normal"); self.box.delete("1.0", "end"); self.box.configure(state="disabled")
    def set_running(self, r: bool): self.busy = r; self.badge.configure(text="RUNNING" if r else "IDLE", bg="#1e3a8a" if r else C["inp"], fg="#93c5fd" if r else C["mut"]); self.scan_btn.configure(state="disabled" if r else "normal"); self.stop_btn.configure(state="normal" if r else "disabled")
    def req_stop(self): self.stop_ev.set(); self.stop_btn.configure(state="disabled"); self.log("[!] Stopping after current comic...", "warn")
    def save_cfg(self): CFG.write_text(json.dumps({"g": self.gk.get().strip(), "c": self.ck.get().strip(), "p": self.pv.get().strip(), "o": self.ov.get().strip()}), "utf-8"); self.log("[System] Saved.", "muted")
    def log(self, m: str, tag=None):
        tag = tag or ("ok" if "[OK]" in m else "err" if any(k in m for k in ("[ERROR]", "[FATAL", "[Error]")) else "warn" if "[!]" in m else "info" if "-> Cover:" in m else "muted" if m.startswith(("[System]", "---")) else None)
        self.after(0, lambda: (self.box.configure(state="normal"), self.box.insert("end", m + "\n", tag or ()), self.box.see("end"), self.box.configure(state="disabled")))
    def on_prog(self, cur, tot, ok, err): self.after(0, lambda: (self.prog.configure(maximum=tot, value=cur), self.stat_lbl.configure(text=f"Processing • {cur} / {tot}"), self.cnt_lbl.configure(text=f"Matched: {ok}  |  Errors: {err}")))
    def queue(self, paths: list[Path]):
        if self.busy or not paths: return
        g, c, o = self.gk.get().strip(), self.ck.get().strip(), self.ov.get().strip().strip('"')
        if not g or not c or not o: return self.log("[Error] Enter API keys and Output folder.", "err")
        self.save_cfg(); self.stop_ev.clear(); self.set_running(True); self.prog["value"] = 0
        threading.Thread(target=run_batch, args=(paths, g, c, Path(o), self.stop_ev, self.log, self.on_prog, lambda: self.after(0, lambda: self.set_running(False))), daemon=True).start()

if __name__ == "__main__": App().mainloop()
