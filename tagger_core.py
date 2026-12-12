import os, re, time, winreg, ctypes, zipfile, rarfile, shutil, tempfile
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from pathlib import Path
from pydantic import BaseModel
from google import genai
from google.genai import types
from google.genai.errors import APIError
from simyan.comicvine import Comicvine
import traceback
from datetime import datetime

VOL_CACHE = {}
EXTS = (".jpg", ".jpeg", ".png", ".webp")
clean = lambda s: re.sub(r'[\\/:*?"<>|]', "", str(s or "Unknown")).strip().rstrip(".")
pad = lambda n: f"{int(m.group(1)):04d}{m.group(2)}" if (m := re.match(r"^(\d+)(.*)$", str(n or "0").strip())) else str(n or "0").strip().zfill(4)
open_arc = lambda p: zipfile.ZipFile(p, "r") if zipfile.is_zipfile(p) else rarfile.RarFile(p, "r")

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
        "Check any indicia/copyright text on Page 2 for the exact legal series title, publisher, and year. "
        "Do NOT add franchise prefixes (like 'Angel:' or 'Batman:') unless shown on the cover, indicia, or filename. "
        "Extract series_name, alternate_series_name, issue_number, publisher, cover_year, cover_month (1-12), creator_last_name, language_iso (2-letter ISO code like 'en'), and isbn (if printed)."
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

def write_and_organize(p: Path, xml_str: str, out_root: Path) -> Path:
    root = ET.fromstring(xml_str); series = clean(root.findtext("Series") or "Unknown Series")
    issue_year = clean(root.findtext("Year") or "Unknown"); vol_year = clean(root.findtext("Volume") or issue_year)
    base = f"{series} ({vol_year})"; dest_dir = out_root / base; dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / f"{base} {clean(pad(root.findtext('Number') or '0'))}.cbz"
    fd, tmp_s = tempfile.mkstemp(suffix=".cbz"); os.close(fd); tmp = Path(tmp_s)
    try:
        with open_arc(p) as ain, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in ain.infolist():
                n = getattr(item, "filename", str(item))
                if not n.endswith("/") and Path(n).name.lower() != "comicinfo.xml": zout.writestr(n, ain.read(n))
            zout.writestr("ComicInfo.xml", xml_str.encode("utf-8"))
        shutil.copyfile(str(tmp), str(dest_file)); return dest_file
    finally:
        if tmp.exists(): tmp.unlink()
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
        client, cv = genai.Client(api_key=g), Comicvine(api_key=c, timeout=60)
        try:
            for i, f in enumerate(files, 1):
                if stop_ev.is_set():
                    log("\n[!] Stopped by user.", "warn")
                    break
                log(f"\n[{i}/{tot}] {f.name}")
                try:
                    guess = id_cover(get_pages(f), client, f)
                    log(f"  -> Cover: {guess.series_name} #{guess.issue_number} ({guess.publisher or '?'}, {guess.cover_year or '?'})")
                except Exception as e:
                    err_cnt += 1
                    msg = str(e)
                    log(f"  -> [ERROR] {msg}")
                    err_log.open("a", encoding="utf-8").write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {f} | ERROR: {msg}\n")
                    if any(k in msg.lower() for k in ("402", "depleted", "per day", "generate_content_free_tier_requests")):
                        log("\n[!] API credits exhausted. Stopping!", "warn")
                        break
                    on_prog(i, tot, ok, err_cnt)
                    continue

                for attempt in range(3):
                    try:
                        if (match := get_cv_issue(guess, cv, log)):
                            dest = write_and_organize(f, make_xml(*match), out_root)
                            ok += 1
                            log(f"  -> [OK] Saved: {dest.parent.name}\\{dest.name}")
                            done_f.open("a", encoding="utf-8").write(f"{f}\n")
                        else:
                            err_cnt += 1
                            err_log.open("a", encoding="utf-8").write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {f} | Unmatched ({guess.series_name} #{guess.issue_number})\n")
                        break
                    except Exception as e:
                        msg = str(e)
                        if attempt < 2 and any(k in msg.lower() for k in ("too long", "timeout", "timed out", "502", "503", "504", "connection")):
                            log(f"  -> [!] ComicVine timeout, retrying ({attempt + 2}/3)...", "warn")
                            time.sleep(5 * (attempt + 1))
                            continue
                        err_cnt += 1
                        log(f"  -> [ERROR] {msg}")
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

def cv_call(fn, log, stop_ev, *args, **kwargs):
    for attempt in range(4):
        if stop_ev.is_set():
            return []
        try:
            time.sleep(1.5)
            return fn(*args, **kwargs)
        except Exception as e:
            msg = str(e).lower()
            if any(k in msg for k in ("rate limit", "slow down", "420", "429")):
                wait = 65 * (attempt + 1)
                log(f"  -> [!] ComicVine rate limit hit, cooling down {wait}s...", "warn")
                for _ in range(wait):
                    if stop_ev.is_set():
                        return []
                    time.sleep(1)
                continue
            if attempt < 2 and any(k in msg for k in ("too long", "timeout", "timed out", "502", "503", "504", "connection")):
                log(f"  -> [!] ComicVine timeout, retrying ({attempt + 2}/3)...", "warn")
                time.sleep(5 * (attempt + 1))
                continue
            raise
    return fn(*args, **kwargs)

def get_cv_issue(g: CoverGuess, cv: Comicvine, log, stop_ev):
    cache_key = (g.series_name.lower(), (g.publisher or "").lower(), g.cover_year)
    if cache_key in VOL_CACHE:
        vol_cands = VOL_CACHE[cache_key]
    else:
        w = [x for x in g.series_name.replace(":", " ").split() if len(x) > 2]
        short_q = " ".join(w[:4]) if len(w) > 4 else g.series_name
        qs = list(dict.fromkeys(x for x in [short_q, g.alternate_series_name, " ".join(w[-3:]), " ".join(w[-2:])] if x))
        seen, vol_cands = set(), []
        for q in qs:
            if stop_ev.is_set(): return None
            try:
                vols = cv_call(cv.list_volumes, log, stop_ev, params={"filter": f"name:{q}", "limit": 25})
            except Exception as e:
                if "too long" in str(e).lower() or "timeout" in str(e).lower():
                    continue
                raise
            for v in vols:
                if v.id not in seen:
                    seen.add(v.id)
                    sc = SequenceMatcher(None, g.series_name.lower(), v.name.lower()).ratio()
                    if v.name.lower() == g.series_name.lower(): sc += 0.6
                    if g.publisher and v.publisher and g.publisher.lower() in v.publisher.name.lower(): sc += 0.3
                    if g.cover_year and getattr(v, "start_year", None) and abs(int(v.start_year) - g.cover_year) <= 5: sc += 0.2
                    vol_cands.append((sc, v))
            if any(sc >= 1.1 for sc, _ in vol_cands):
                break
        vol_cands.sort(key=lambda x: x[0], reverse=True)
        VOL_CACHE[cache_key] = vol_cands
    if not vol_cands: return log(f"  [!] No volume for '{g.series_name}'")
    best_match, best_score = None, -1.0
    for v_score, v in vol_cands[:5]:
        if stop_ev.is_set(): return None
        for iss in cv_call(cv.list_issues, log, stop_ev, params={"filter": f"volume:{v.id},issue_number:{g.issue_number}"}):
            sc = v_score
            if g.cover_year and iss.cover_date:
                diff = abs(iss.cover_date.year - g.cover_year)
                if diff == 0: sc += 0.8
                elif diff == 1: sc += 0.3
                else: continue
            if g.cover_month and iss.cover_date and iss.cover_date.month == g.cover_month: sc += 0.3
            if sc > best_score:
                best_score, best_match = sc, (iss.id, v.id)
        if best_score >= 1.8:
            break
    if best_match:
        return cv_call(cv.get_issue, log, stop_ev, issue_id=best_match[0]), cv_call(cv.get_volume, log, stop_ev, volume_id=best_match[1])
    log(f"  [!] Issue #{g.issue_number} ({g.cover_year}) not matched")

def run_batch(paths: list[Path], g: str, c: str, out_root: Path, stop_ev, log, on_prog, on_done):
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
                        if (match := get_cv_issue(guess, cv, log, stop_ev)):
                            dest = write_and_organize(f, make_xml(*match, guess=guess, page_count=page_count), out_root)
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
