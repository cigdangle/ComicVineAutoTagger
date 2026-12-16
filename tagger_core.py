import os, re, time, winreg, ctypes, zipfile, rarfile, shutil, tempfile, subprocess
import xml.etree.ElementTree as ET
import traceback
import py7zr
import urllib.request, urllib.parse, json
from types import SimpleNamespace
from difflib import SequenceMatcher
from pathlib import Path
from pydantic import BaseModel
from google import genai
from google.genai import types
from google.genai.errors import APIError
from simyan.comicvine import Comicvine
from datetime import datetime
import sys

_BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
if (_7z := _BASE / "7z.exe").exists():
    rarfile.SEVENZIP_TOOL = str(_7z)
    rarfile.UNRAR_TOOL = str(_7z)

VOL_CACHE = {}
ISS_CACHE = {}

EXTS = (".jpg", ".jpeg", ".png", ".webp")
clean = lambda s: re.sub(r'[\\/:*?"<>|]', "", str(s or "Unknown")).strip().rstrip(".")
pad = lambda n: f"{int(m.group(1)):04d}{m.group(2)}" if (m := re.match(r"^(\d+)(.*)$", str(n or "0").strip())) else str(n or "0").strip().zfill(4)

TEMPLATE_VARS = ["{Publisher}", "{Series}", "{Volume}", "{Number}", "{RawNumber}", "{Title}", "{Year}", "{Month}"]

_LAST_CV_CALL = 0.0

class _Rar7zArc:
    def __init__(self, p):
        self._tmp = tempfile.TemporaryDirectory()
        subprocess.run(
            [str(_7z), "x", "-y", f"-o{self._tmp.name}", str(p)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._root = Path(self._tmp.name)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self._tmp.cleanup()

    def namelist(self):
        return [f.relative_to(self._root).as_posix() for f in self._root.rglob("*") if f.is_file()]

    def infolist(self):
        return self.namelist()

    def read(self, n):
        return (self._root / n).read_bytes()

class CoverGuess(BaseModel):
    series_name: str
    alternate_series_name: str | None = None
    issue_number: str
    publisher: str | None = None
    cover_year: int | None = None
    cover_month: int | None = None
    creator_last_name: str | None = None
    language_iso: str = "en"
    isbn: str | None = None

def cv_search_vols(q: str, api_key: str) -> list:
    url = f"https://comicvine.gamespot.com/api/search/?api_key={api_key}&format=json&resources=volume&query={urllib.parse.quote(q)}&limit=15"
    req = urllib.request.Request(url, headers={"User-Agent": "ComicTaggerApp/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode("utf-8")).get("results", [])
    return [SimpleNamespace(id=x["id"], name=x.get("name", ""), start_year=x.get("start_year"), publisher=SimpleNamespace(name=x["publisher"]["name"]) if x.get("publisher") else None) for x in data if x.get("id")]

def open_arc(p: Path):
    if zipfile.is_zipfile(p): return zipfile.ZipFile(p, "r")
    if py7zr.is_7zfile(p): return _7zArc(p)
    return _Rar7zArc(p) if _7z.exists() else rarfile.RarFile(p, "r")

def get_drives():
    m = ctypes.windll.kernel32.GetLogicalDrives()
    drvs = {f"{chr(65+i)}:": f"{chr(65+i)}:\\" for i in range(26) if m & (1<<i)}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Network") as nk:
            for i in range(winreg.QueryInfoKey(nk)[0]):
                ltr = winreg.EnumKey(nk, i).upper()
                with winreg.OpenKey(nk, ltr) as sub: drvs[f"{ltr}:"] = f"{ltr}:\\ -> {winreg.QueryValueEx(sub, 'RemotePath')[0]}"
    except OSError: pass
    return [drvs[k] for k in sorted(drvs)]

def get_pages(p: Path) -> tuple[list[tuple[bytes, str]], int]:
    with open_arc(p) as a:
        imgs = sorted(f for f in a.namelist() if f.lower().endswith(EXTS) and not f.startswith("__MACOSX"))
        if not imgs: raise ValueError("No images in archive")
        pages = [(a.read(fn), "image/png" if fn.lower().endswith(".png") else "image/jpeg") for fn in imgs[:2]]
        return pages, len(imgs)

def id_cover(pages: list[tuple[bytes, str]], client: genai.Client, filepath: Path) -> CoverGuess:
    prompt = (
        f"Identify this comic book using Page 1 (cover), Page 2 (indicia/credits if present), and file context.\n"
        f"Filename: '{filepath.name}' | Folder: '{filepath.parent.name}'\n"
        "Check any indicia/copyright text on Page 2 for the exact legal series title, volume/issue number, publisher, year, language (2-letter ISO code like 'en'), and ISBN if present. "
        "If the cover shows a temporary story-arc banner (e.g. 'War Machine: Weapon of S.H.I.E.L.D.' on an 'Iron Man' issue), use the true legal series title from Page 2 indicia or the filename as series_name, and put the cover banner in alternate_series_name. "
        "Keep 'Annual', 'Special', 'Giant-Size', or the year (e.g. 'Annual 2021') in series_name if part of the title. "
        "For issue_number: NEVER return 'Unknown'. If it is a collected trade paperback (TPB) with a volume number (e.g. Vol. 1, Vol. 2), use that number; if it is an unnumbered one-shot, annual, or TPB, use '1'. "
        "Do NOT add franchise prefixes (like 'Angel:' or 'Batman:') unless shown on the cover, indicia, or filename. "
        "Extract series_name, alternate_series_name, issue_number, publisher, cover_year, cover_month (1-12), creator_last_name, language_iso, and isbn."
        "For 'Epic Collection', 'Omnibus', or 'Masterworks' books, extract the full book subtitle and volume number (e.g. 'Star Wars Legends Epic Collection: The Empire', issue '4') rather than a checklist/spine number. "
    )
    parts = [types.Part.from_bytes(data=b, mime_type=m) for b, m in pages] + [prompt]
    for attempt in range(4):
        try:
            time.sleep(0.5)
            res = client.models.generate_content(
                model="gemini-3.5-flash-lite", contents=parts,
                config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=CoverGuess, temperature=0.0),
            )
            return CoverGuess.model_validate_json(res.text)
        except APIError as e:
            if e.code == 429 and attempt < 3: time.sleep(15 * (attempt + 1))
            else: raise

def make_xml(issue, vol, guess: CoverGuess | None = None, page_count: int = 0) -> str:
    root = ET.Element("ComicInfo")
    add = lambda t, v: setattr(ET.SubElement(root, t), "text", str(v).strip()) if v and str(v).strip() else None
    vol_name = vol.name if vol else (issue.volume.name if issue.volume else None)
    pub = vol.publisher.name if getattr(vol, "publisher", None) else getattr(guess, "publisher", None)
    isbn = getattr(issue, "isbn", None) or getattr(guess, "isbn", None)
    if not isbn and getattr(issue, "description", None):
        if m := re.search(r"ISBN(?:-1[03])?:?\s*([0-9X-]{10,17})", issue.description, re.I): isbn = m.group(1).replace("-", "")
    for k, v in [("Title", issue.name), ("Series", vol_name), ("Volume", getattr(vol, "start_year", None)), ("Number", issue.number), ("Summary", issue.description), ("Web", issue.site_url), ("Publisher", pub), ("LanguageISO", getattr(guess, "language_iso", "en") or "en"), ("ISBN", isbn)]: add(k, v)
    if page_count > 0: add("PageCount", page_count)
    if issue.cover_date: add("Year", issue.cover_date.year); add("Month", issue.cover_date.month); add("Day", issue.cover_date.day)
    roles = {k: [] for k in ("writer", "penciller", "inker", "colorist", "letterer", "cover")}
    for p in getattr(issue, "creators", []):
        for k in roles:
            if k in (p.roles or "").lower(): roles[k].append(p.name)
    for k, t in [("writer","Writer"),("penciller","Penciller"),("inker","Inker"),("colorist","Colorist"),("letterer","Letterer"),("cover","CoverArtist")]: add(t, ", ".join(roles[k]))
    ET.indent(root, space="  "); return ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8")

def clean_part(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "", str(s or "")).strip()

def format_template(tpl: str, meta: dict[str, str], is_path: bool = False) -> str:
    def repl(m):
        return clean_part(meta.get(m.group(0), ""))
    out = re.sub(r"\{[A-Za-z]+\}", repl, tpl)
    if is_path:
        parts = [clean_part(p) for p in re.split(r"[\\/]+", out) if clean_part(p)]
        return str(Path(*parts)) if parts else ""
    out = re.sub(r"\(\s*\)|\[\s*\]", "", out)
    out = re.sub(r"\s{2,}", " ", out).strip(" -_.")
    return clean_part(out) or "Unknown_Comic"

def write_and_organize(src: Path, xml: str, out_root: Path, dir_tpl: str = "{Series} ({Volume})", file_tpl: str = "{Series} ({Volume}) {Number}") -> Path:
    root = ET.fromstring(xml)
    get_t = lambda tag: (root.findtext(tag) or "").strip()
    raw_num = get_t("Number") or "0"
    pad_num = f"{int(m.group(1)):04d}{m.group(2)}" if (m := re.match(r"^(\d+)(.*)$", raw_num)) else raw_num
    meta = {
        "{Publisher}": get_t("Publisher") or "Unknown Publisher",
        "{Series}": get_t("Series") or "Unknown Series",
        "{Volume}": get_t("Volume") or get_t("Year") or "0000",
        "{Number}": pad_num,
        "{RawNumber}": raw_num,
        "{Title}": get_t("Title"),
        "{Year}": get_t("Year") or "0000",
        "{Month}": f"{int(get_t('Month')):02d}" if get_t("Month").isdigit() else "00",
    }
    sub_dir = format_template(dir_tpl, meta, is_path=True)
    dest_dir = out_root / sub_dir if sub_dir else out_root
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{format_template(file_tpl, meta, is_path=False)}.cbz"
    with open_arc(src) as zin, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            fn = item.filename if hasattr(item, "filename") else item
            if not fn.endswith("/") and Path(fn).name.lower() != "comicinfo.xml":
                zout.writestr(fn, zin.read(fn))
        zout.writestr("ComicInfo.xml", xml.encode("utf-8"))
    return dest

def cv_call(fn, log, stop_ev, *args, **kwargs):
    global _LAST_CV_CALL
    for attempt in range(5):
        if stop_ev.is_set(): raise InterruptedError("Stopped")
        wait = 4.5 - (time.monotonic() - _LAST_CV_CALL)
        if wait > 0:
            stop_ev.wait(wait)
            if stop_ev.is_set(): raise InterruptedError("Stopped")
        try:
            t0 = time.monotonic()
            res = fn(*args, **kwargs)
            if time.monotonic() - t0 >= 0.15:
                _LAST_CV_CALL = time.monotonic()
            return res
        except Exception as e:
            msg = str(e).lower()
            if any(k in msg for k in ("420", "429", "rate limit", "too many requests")):
                cool = 900 if attempt >= 1 else 120
                log(f"  -> [!] ComicVine rate limit hit, cooling down {cool}s...", "warn")
                stop_ev.wait(cool)
            elif any(k in msg for k in ("timeout", "timed out", "connection", "502", "503", "504")):
                if attempt == 4: raise
                log(f"  -> [!] ComicVine timeout, retrying ({attempt + 2}/5)...", "warn")
                stop_ev.wait(5 * (attempt + 1))
            else:
                raise

def get_cv_issue(g: CoverGuess, filepath: Path, cv: Comicvine, api_key: str, log, stop_ev):
    norm_name = re.sub(r"\s*&\s*", " and ", g.series_name).strip()
    raw_num = str(g.issue_number or "").strip()
    if raw_num.lower() in ("", "unknown", "none", "n/a", "?"):
        raw_num = "1"
    fn_m = re.search(r"#\s*0*(\d+[a-zA-Z]?)", filepath.stem)
    fn_num = fn_m.group(1) if fn_m else None
    year_num_q = f"{g.series_name} {raw_num}" if re.match(r"^(19|20)\d{2}$", raw_num) else None
    cache_key = (g.series_name.lower(), (g.publisher or "").lower(), g.cover_year)
    if cache_key in VOL_CACHE:
        vol_cands = VOL_CACHE[cache_key]
    else:
        file_series = re.split(r"\s*#|\s*\(\d{4}", filepath.stem)[0].replace("_", " ").strip()
        if file_series.lower() == norm_name.lower(): file_series = None
        no_the_q = re.sub(r"^the\s+", "", norm_name, flags=re.I).strip()
        if no_the_q.lower() == norm_name.lower(): no_the_q = None
        prefix_q = g.series_name.split(":")[0].strip() if ":" in g.series_name else None
        after_dash_q = re.sub(r"\s*&\s*", " and ", g.series_name.split("-")[-1]).strip() if "-" in g.series_name else None
        stripped_q = re.sub(r"^[^:]+?'s\s+", "", norm_name, flags=re.I).strip()
        if stripped_q.lower() == norm_name.lower(): stripped_q = None
        w = [x for x in norm_name.replace(":", " ").replace("-", " ").split() if len(x) > 2]
        longest_q = max(w, key=len) if w and len(max(w, key=len)) >= 6 else None
        short_q = " ".join(w[:4]) if len(w) > 4 else norm_name
        annual_q = f"{norm_name} Annual" if "annual" not in norm_name.lower() else None
        qs = list(dict.fromkeys(x for x in [g.series_name, norm_name, file_series, no_the_q, stripped_q, short_q, prefix_q, after_dash_q, longest_q, g.alternate_series_name, annual_q, year_num_q, " ".join(w[-3:]), " ".join(w[-2:])] if x))
        seen, vol_cands = set(), []
        for q in qs:
            if stop_ev.is_set(): return None
            try:
                vols = cv_call(cv.list_volumes, log, stop_ev, params={"filter": f"name:{q}"}, max_results=500)
            except Exception as e:
                if "too long" in str(e).lower() or "timeout" in str(e).lower():
                    continue
                raise
            for v in vols:
                if v.id not in seen:
                    seen.add(v.id)
                    v_norm = re.sub(r"\s*&\s*", " and ", v.name).strip().lower()
                    sc = SequenceMatcher(None, norm_name.lower(), v_norm).ratio()
                    if v_norm == norm_name.lower(): sc += 0.6
                    elif no_the_q and v_norm == no_the_q.lower(): sc += 0.55
                    elif stripped_q and v_norm == stripped_q.lower(): sc += 0.55
                    elif prefix_q and v_norm == prefix_q.lower(): sc += 0.45
                    if g.publisher and v.publisher and g.publisher.lower() in v.publisher.name.lower(): sc += 0.3
                    if g.cover_year and getattr(v, "start_year", None):
                        ydiff = g.cover_year - int(v.start_year)
                        iss_n = int(m.group(1)) if (m := re.match(r"^(\d+)", raw_num)) else 1
                        if ydiff < -1: sc -= 0.5
                        elif ydiff == 0: sc += 0.35
                        elif 1 <= ydiff <= 4: sc += 0.25
                        elif iss_n > 50 and ydiff > 4: sc += 0.35
                        elif abs(ydiff) <= 2: sc += 0.15
                    vol_cands.append((sc, v))
            if any(sc >= 1.35 for sc, _ in vol_cands):
                break
        if len(vol_cands) >= 20 or len(vol_cands) < 3 or prefix_q or no_the_q or " and " in norm_name.lower() or "&" in g.series_name:
            search_q = (g.alternate_series_name if "epic collection" in norm_name.lower() and g.alternate_series_name else (prefix_q or no_the_q or norm_name))
            try:
                for v in cv_call(cv_search_vols, log, stop_ev, search_q, api_key):
                    if v.id not in seen:
                        seen.add(v.id)
                        v_norm = re.sub(r"\s*&\s*", " and ", v.name).strip().lower()
                        sc = SequenceMatcher(None, norm_name.lower(), v_norm).ratio()
                        if v_norm == norm_name.lower(): sc += 0.6
                        elif no_the_q and v_norm == no_the_q.lower(): sc += 0.55
                        elif prefix_q and v_norm == prefix_q.lower(): sc += 0.50
                        if g.publisher and v.publisher and g.publisher.lower() in v.publisher.name.lower(): sc += 0.3
                        if g.cover_year and getattr(v, "start_year", None):
                            ydiff = g.cover_year - int(v.start_year)
                            iss_n = int(m.group(1)) if (m := re.match(r"^(\d+)", raw_num)) else 1
                            if ydiff < -1: sc -= 0.5
                            elif ydiff == 0: sc += 0.35
                            elif 1 <= ydiff <= 4: sc += 0.25
                            elif iss_n > 50 and ydiff > 4: sc += 0.35
                            elif abs(ydiff) <= 2: sc += 0.15
                        vol_cands.append((sc, v))
            except Exception as e:
                log(f"  [!] Search fallback error: {e}", "warn")
        vol_cands.sort(key=lambda x: x[0], reverse=True)
        VOL_CACHE[cache_key] = vol_cands
    if not vol_cands: return log(f"  [!] No volume for '{g.series_name}'")
    best_match, best_score = None, -1.0
    iss_n = int(m.group(1)) if (m := re.match(r"^(\d+)", raw_num)) else 1
    for v_score, v in vol_cands[:(25 if iss_n > 50 else 8)]:
        if stop_ev.is_set(): return None
        issues = cv_call(cv.list_issues, log, stop_ev, params={"filter": f"volume:{v.id},issue_number:{raw_num}"})
        if not issues and fn_num and fn_num != raw_num:
            issues = cv_call(cv.list_issues, log, stop_ev, params={"filter": f"volume:{v.id},issue_number:{fn_num}"})        
        if not issues and v_score >= 1.25 and (raw_num in ("1", "0", "") or "epic collection" in norm_name.lower()):
            all_iss = cv_call(cv.list_issues, log, stop_ev, params={"filter": f"volume:{v.id}"})
            if len(all_iss) == 1:
                issues = all_iss
        for iss in issues:
            sc = v_score
            if g.cover_year and iss.cover_date:
                diff = abs(iss.cover_date.year - g.cover_year)
                if diff == 0: sc += 0.8
                elif diff == 1: sc += 0.3
                elif v_score >= 1.25: sc -= 0.2
                else: continue
            if g.cover_month and iss.cover_date and iss.cover_date.month == g.cover_month: sc += 0.3
            if sc > best_score:
                best_score, best_match = sc, (iss.id, v.id)
        if best_score >= 1.5:
            break
    if best_match:
        return cv_call(cv.get_issue, log, stop_ev, issue_id=best_match[0]), cv_call(cv.get_volume, log, stop_ev, volume_id=best_match[1])
    if not best_match and g.cover_year and not stop_ev.is_set():
        target_v = re.sub(r"^the\s+", "", re.sub(r"\s*&\s*", " and ", g.series_name).strip(), flags=re.I).lower()
        y0, y1 = g.cover_year - 1, g.cover_year + 1
        for iss in cv_call(cv.list_issues, log, stop_ev, params={"filter": f"issue_number:{raw_num},cover_date:{y0}-01-01|{y1}-12-31"}):
            vname = re.sub(r"\s*&\s*", " and ", getattr(getattr(iss, "volume", None), "name", "")).strip().lower()
            vname_no_the = re.sub(r"^the\s+", "", vname)
            if target_v not in vname and target_v not in vname_no_the:
                continue
            best_match = (iss.id, iss.volume.id)
            break
    log(f"  [!] Issue #{g.issue_number} ({g.cover_year}) not matched")

def run_batch(paths: list[Path], g: str, c: str, out_root: Path, stop_ev, log, on_prog, on_done, dir_tpl: str = "{Series} ({Volume})", file_tpl: str = "{Series} ({Volume}) {Number}"):
    ok = err_cnt = 0
    err_log = Path("error_log.txt")
    try:
        log("Scanning...", "muted")
        out_root.mkdir(parents=True, exist_ok=True)
        done_f = out_root / ".processed_log.txt"
        done = set(done_f.read_text("utf-8").splitlines()) if done_f.exists() else set()
        files = [
            Path(r) / f for p in paths
            for r, ds, fs in (os.walk(p, onerror=lambda _: None) if p.is_dir() else [(p.parent, [], [p.name])])
            for f in sorted(fs)
            if not ds.__setitem__(slice(None), [d for d in ds if not d.startswith(("#", "@", "."))])
            and f.lower().endswith((".cbz", ".cbr")) and str(Path(r) / f) not in done
        ]
        if not files:
            return log("[!] No new comics to process.", "warn")
        tot = len(files)
        on_prog(0, tot, ok, err_cnt)
        import requests_cache.serializers as rcs
        rcs.SERIALIZERS["json"] = rcs.SERIALIZERS["pickle"]
        client, cv = genai.Client(api_key=g), Comicvine(api_key=c, timeout=60)
        try:
            for i, f in enumerate(files, 1):
                if stop_ev.is_set():
                    log("\n[!] Stopped by user.", "warn")
                    break
                t0 = time.perf_counter()
                log(f"\n[{i}/{tot}] {f.name}")
                try:
                    pages, page_count = get_pages(f)
                    guess = id_cover(pages, client, f)
                    log(f"  -> Cover: {guess.series_name} #{guess.issue_number} ({guess.publisher or '?'}, {guess.cover_year or '?'}) [{time.perf_counter() - t0:.1f}s]")
                except Exception as e:
                    err_cnt += 1
                    msg = str(e)
                    log(f"  -> [ERROR] {msg} ({time.perf_counter() - t0:.1f}s)")
                    err_log.open("a", encoding="utf-8").write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {f} | ERROR: {msg}\n")
                    if any(k in msg.lower() for k in ("402", "depleted", "per day", "generate_content_free_tier_requests")):
                        log("\n[!] API credits exhausted. Stopping!", "warn")
                        break
                    on_prog(i, tot, ok, err_cnt)
                    continue
                for attempt in range(3):
                    try:
                        if (match := get_cv_issue(guess, f, cv, c, log, stop_ev)):
                            dest = write_and_organize(f, make_xml(*match, guess=guess, page_count=page_count), out_root, dir_tpl, file_tpl)
                            ok += 1
                            log(f"  -> [OK] Saved: {dest.parent.name}\\{dest.name} (Total: {time.perf_counter() - t0:.1f}s)")
                            done_f.open("a", encoding="utf-8").write(f"{f}\n")
                        else:
                            err_cnt += 1
                            log(f"  -> [!] Unmatched ({time.perf_counter() - t0:.1f}s)", "warn")
                            err_log.open("a", encoding="utf-8").write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {f} | Unmatched ({guess.series_name} #{guess.issue_number})\n")
                        break
                    except Exception as e:
                        msg = str(e)
                        if attempt < 2 and any(k in msg.lower() for k in ("too long", "timeout", "timed out", "502", "503", "504", "connection")):
                            log(f"  -> [!] ComicVine timeout, retrying ({attempt + 2}/3)...", "warn")
                            time.sleep(5 * (attempt + 1))
                            continue
                        err_cnt += 1
                        log(f"  -> [ERROR] {msg} (Total: {time.perf_counter() - t0:.1f}s)")
                        err_log.open("a", encoding="utf-8").write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {f} | ERROR: {msg}\n")
                        break
                on_prog(i, tot, ok, err_cnt)
        finally:
            client.close()
    except Exception as fatal:
        tb = traceback.format_exc()
        log(f"\n[FATAL ERROR] {fatal}\n{tb}")
    finally:
        log("\n--- Done! ---", "muted")
        on_done()
