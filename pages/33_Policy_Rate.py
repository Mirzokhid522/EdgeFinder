"""Central bank Interest Rate decisions dashboard (Monetary).

One bar per decision month. TradingView loads automatically; the refresh icon fills gaps from Investing.com.
Euro Area is the ECB main refinancing rate (not the deposit rate). Bars start at 0: negative rates point down.

Data files: one JSON per country, e.g. Economic Growth/interest_rate_usa.json

Run:      streamlit run Interest_Rate.py
Install:  pip install streamlit requests beautifulsoup4 playwright streamlit-autorefresh
          playwright install chromium
"""
import json
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
import streamlit as st
from bs4 import BeautifulSoup

try:
    from streamlit_autorefresh import st_autorefresh
except ImportError:
    st_autorefresh = None

TITLE = 'Interest Rate'
CARD_TITLE = 'Central Bank Interest Rate'
AUTO_REFRESH_SECONDS = 300    # page re-runs by itself
TV_EVERY = 300                # seconds between TradingView checks
HISTORY_START = date(2020, 1, 1)
DEFAULT_MONTHS = 24           # months shown when the page opens


def find_history_dir():
    """Use the existing "Economic Growth" folder, wherever this script sits in the project."""
    here = Path(__file__).resolve().parent
    name = "Economic Growth"
    places = [here / name, here.parent / name, *here.glob(f"*/{name}"), *here.parent.glob(f"*/{name}")]
    return next((d for d in places if d.is_dir()), here.parent / name if here.name == "pages" else here / name)


HISTORY_DIR = find_history_dir()
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
PRIORITY = ["TradingView", "Investing.com"]
INV = "https://www.investing.com/economic-calendar/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")
INDICATOR = 'interest_rate'

#   tv     : TradingView title rule (lower case): words that must / must not be in the title (None = not used)
#   inv    : Investing.com event slug
#   flash  : the month has a Flash and a Final estimate
#   base   : neutral level the bars rise above / fall below
#   same_from : without a named month, a release on/after this day describes its own month, earlier the previous one
def country(code, tvc, bank, number, exclude=()):
    return {'code': code, 'tvc': tvc, 'name': bank + ' Interest Rate Decision', 'inv': f'interest-rate-decision-{number}',
            'tv': {'include': ['interest rate decision'], 'exclude': list(exclude)}, 'flash': False,
            'base': 0, 'unit': '% per year', 'by_release': True}


COUNTRIES = {
    'USA': country('USD', 'US', 'Federal Reserve', 168),
    'Euro Area': country('EUR', 'EU', 'ECB', 164, ['deposit', 'marginal']),
    'United Kingdom': country('GBP', 'GB', 'Bank of England', 170),
    'Japan': country('JPY', 'JP', 'Bank of Japan', 165),
    'Canada': country('CAD', 'CA', 'Bank of Canada', 166),
    'Australia': country('AUD', 'AU', 'RBA', 171),
    'New Zealand': country('NZD', 'NZ', 'RBNZ', 167),
    'Switzerland': country('CHF', 'CH', 'SNB', 169),
}


def expected(country, i):
    """Central banks do not meet every month, so a month without a decision is not a gap."""
    return False


# ---------------------------------------------------------------- helpers
def label(y, m):
    return f"{MONTHS[m - 1]} {y}"


def ym(lab):
    m, y = lab.split()
    return int(y) * 12 + MONTHS.index(m)


def from_ym(i):
    return label(i // 12, i % 12 + 1)


def month_index(d):
    return d.year * 12 + d.month - 1


def fmt_date(iso):
    if not iso:
        return None
    d = date.fromisoformat(iso)
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def num(v):
    try:
        if v in (None, ""):
            return None
        m = re.search(r"[-+]?\d+(?:\.\d+)?", str(v).replace(",", ""))
        return round(float(m.group(0)), 2) if m else None
    except (TypeError, ValueError):
        return None


def stages_of(cfg):
    return ("Flash", "Final") if cfg["flash"] else (None,)


def source_key(source, stage):
    return f"{source} ({stage})" if stage else source


def put(rows, lab, actual, forecast):
    """Merge one reading; a blank never overwrites a number."""
    old = rows.get(lab, [None, None])
    rows[lab] = [actual if actual is not None else old[0], forecast if forecast is not None else old[1]]


def ref_label(text, released, cfg):
    """Month a release describes: the bracket / period such as "(Nov)" if there is one, otherwise by release day.
    Quarterly NZ is labelled by its release month."""
    hit = re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", str(text or ""), re.I)
    if cfg.get("by_release"):
        return label(released.year, released.month)
    if hit:
        m = MONTHS.index(hit.group(1).title()) + 1
    elif released.day >= cfg.get("same_from", 15):
        m = released.month
    else:
        m = released.month - 1 or 12
    return label(released.year - 1 if m > released.month else released.year, m)


def history_file(country):
    slug = re.sub(r"[^a-z0-9]+", "_", country.lower()).strip("_")
    return HISTORY_DIR / f"{INDICATOR}_{slug}.json"


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def load(country):
    raw = read_json(history_file(country))
    sync = raw.get("sync") if isinstance(raw, dict) else None
    if isinstance(sync, dict) and sync.get("format") == "ir-1":
        keep = {k: v for k, v in raw.items() if k not in ("country", "match", "sources", "sync")}
        return {"keep": keep, "sources": raw.get("sources", {}), "stamp": sync.get("stamp", {}),
                "errors": sync.get("errors", {}), "dates": sync.get("dates", {})}
    rec = {"keep": {}, "sources": {}, "stamp": {}, "errors": {}, "dates": {}}
    if isinstance(raw, dict):        # an existing file of another layout: keep its contents untouched
        rec["keep"] = {(f"original_{k}" if k in ("country", "match", "sources", "sync") else k): v
                       for k, v in raw.items()}
    return rec


def combine(country, rec):
    """Per month: TradingView first, Investing.com second (value by value). Where there are Flash and Final estimates,
    a released Final replaces the Flash completely. Returns ({label: [actual, forecast]}, {label: (source, stage)})."""
    cfg, src = COUNTRIES[country], rec["sources"]

    def one_stage(stage):
        rows, used = {}, {}
        for s in PRIORITY:
            for lab, (a, f) in src.get(source_key(s, stage), {}).items():
                row = rows.setdefault(lab, [None, None])
                if row[0] is None and a is not None:
                    row[0], used[lab] = a, s
                if row[1] is None and f is not None:
                    row[1] = f
        return rows, used

    if not cfg["flash"]:
        rows, used = one_stage(None)
        return rows, {l: (used.get(l, ""), None) for l in rows}
    final, fused = one_stage("Final")
    flash, lused = one_stage("Flash")
    rows, info = {}, {}
    for lab in set(final) | set(flash):
        fin, fl = final.get(lab, [None, None]), flash.get(lab, [None, None])
        if fin[0] is not None:
            pick, stage, who = fin, "Final", fused.get(lab, "")
        elif fl[0] is not None:
            pick, stage, who = fl, "Flash", lused.get(lab, "")
        elif fin[1] is not None:
            pick, stage, who = fin, "Final", ""
        else:
            pick, stage, who = fl, "Flash", ""
        rows[lab], info[lab] = list(pick), (who, stage)
    return rows, info


def match_table(country, rec):
    """Month by month: what each source reports and which one the chart uses."""
    rows, info = combine(country, rec)
    table = {}
    for lab in sorted(rows, key=ym):
        seen = {s: r[lab][0] for s, r in rec["sources"].items() if lab in r and r[lab][0] is not None}
        if rows[lab][0] is None and rows[lab][1] is None:
            continue
        table[lab] = {**seen, "used": rows[lab][0], "forecast": rows[lab][1],
                      "used_from": info[lab][0], "stage": info[lab][1]}
    return table


def save(country, rec):
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    path = history_file(country)
    backup = path.with_name(path.stem + ".backup.json")
    current = read_json(path)
    ours = isinstance(current, dict) and (current.get("sync") or {}).get("format") == "ir-1"
    if path.exists() and not ours and not backup.exists():
        backup.write_bytes(path.read_bytes())               # untouched copy of an original file
    out = {**rec["keep"], "country": country, "match": match_table(country, rec), "sources": rec["sources"],
           "sync": {"format": "ir-1", "stamp": rec["stamp"], "errors": rec["errors"], "dates": rec["dates"]}}
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(out, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    print("Saved", path)


def axis_months(rows, country):
    """Every month that SHOULD have a value, so gaps are visible and countable."""
    first = ym(label(HISTORY_START.year, HISTORY_START.month))
    now = month_index(date.today())
    have = [ym(l) for l, v in rows.items() if v != [None, None]]
    last = max(have + [now - 1])
    return [from_ym(i) for i in range(first, last + 1) if i in have or expected(country, i)] or [from_ym(now)]


def missing_months(rows, country):
    """Past months with no actual (the newest, not-yet-released month is not counted)."""
    axis = axis_months(rows, country)
    released = [ym(l) for l in axis if rows.get(l, [None])[0] is not None]
    newest = max(released) if released else ym(axis[-1])
    return [l for l in axis if ym(l) <= newest and rows.get(l, [None])[0] is None]


# ---------------------------------------------------------------- TradingView (automatic, plain HTTP)
def fetch_tradingview(cfg, start):
    if not cfg["tv"]:
        return {}, None, None
    headers = {"Origin": "https://www.tradingview.com", "Referer": "https://www.tradingview.com/",
               "User-Agent": UA, "Accept": "application/json"}
    stop = date.today() + timedelta(days=75)
    events, cur = [], start
    while cur <= stop:
        end = min(cur + timedelta(days=89), stop)
        r = requests.get("https://economic-calendar.tradingview.com/events", headers=headers, timeout=25,
                         params={"from": f"{cur}T00:00:00.000Z", "to": f"{end}T23:59:59.000Z", "countries": cfg["tvc"]})
        r.raise_for_status()
        events.extend(r.json().get("result") or [])
        cur = end + timedelta(days=1)

    rule = cfg["tv"]
    stages, latest, upcoming = {}, None, None
    events.sort(key=lambda e: str(e.get("date")))       # a later revision of the same estimate wins
    for ev in events:
        full = str(ev.get("title") or ev.get("indicator") or "").lower()
        title = " ".join(re.sub(r"\b(flash|final|prel|preliminary)\b", " ", full).split())
        if not all(w in title for w in rule["include"]) or any(w in title for w in rule["exclude"]):
            continue
        if rule.get("any_of") and not any(w in title for w in rule["any_of"]):
            continue
        released = date.fromisoformat(str(ev["date"])[:10])
        a, f = num(ev.get("actual")), num(ev.get("forecast"))
        is_flash = bool(re.search(r"\b(flash|prel|preliminary)\b", full))
        stage = ("Flash" if is_flash else "Final") if cfg["flash"] else None
        lab = ref_label(ev.get("period"), released, cfg)
        if ym(lab) >= month_index(HISTORY_START):
            put(stages.setdefault(stage, {}), lab, a, f)
        if a is not None:
            latest = max(latest or "", released.isoformat())
        elif released >= date.today():
            upcoming = min(upcoming or "9999", released.isoformat())
    return stages, latest, upcoming


# ---------------------------------------------------------------- Investing.com (browser, click only)
def read_investing_rows(html, cfg, found):
    """Parse 'Release date | Time | Actual | Forecast | Previous' tables into {release date: (month, actual, forecast, stage)}."""
    for table in BeautifulSoup(html or "", "html.parser").find_all("table"):
        act_i, fc_i = 2, 3
        for tr in table.find_all("tr"):
            heads = [c.get_text(" ", strip=True).lower() for c in tr.find_all(["th", "td"], recursive=False)]
            if "actual" in heads and "forecast" in heads:
                act_i, fc_i = heads.index("actual"), heads.index("forecast")
                break
        for tr in table.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"], recursive=False)]
            if len(cells) <= max(act_i, fc_i):
                continue
            d = re.search(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{1,2}),?\s+(20\d{2})", cells[0])
            if not d:
                continue
            released = date(int(d[3]), MONTHS.index(d[1]) + 1, int(d[2]))
            bracket = re.search(r"\(([^)]*)\)", cells[0])
            lab = ref_label(bracket[1] if bracket else "", released, cfg)
            stage = None
            if cfg["flash"]:    # flash: about the 20th of its own month; final: end of that month or later
                flagged = re.search(r"\b(flash|prel|preliminary)\b", " ".join(cells), re.I)
                stage = "Flash" if (flagged or (ym(lab) == month_index(released) and released.day < 25)) else "Final"
            if act_i < len(cells) and fc_i < len(cells):
                found[released] = (lab, num(cells[act_i]), num(cells[fc_i]), stage)


def clear_overlays(page):
    try:
        page.keyboard.press("Escape")
        page.evaluate("""() => document.querySelectorAll('*').forEach(e => {
            if (getComputedStyle(e).position === 'fixed' && e.offsetWidth > 250 && e.offsetHeight > 150
                && !e.querySelector('table')) e.remove(); })""")
    except Exception:
        pass


MORE_HISTORY_JS = """async (p) => {
  try { const r = await fetch('/economic-calendar/more-history', {method:'POST', credentials:'include',
      headers:{'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8','X-Requested-With':'XMLHttpRequest'},
      body:new URLSearchParams(p).toString()});
    return await r.json(); } catch (e) { return {error:String(e)}; } }"""


def scrape_page(page, cfg, need_from):
    """Rows of one Investing.com event, expanded back to the month index `need_from`."""
    slug = cfg["inv"]
    nav = page.goto(INV + slug, timeout=60000, wait_until="domcontentloaded")
    status = nav.status if nav else None
    for attempt in range(5):                                   # 403 / 429 usually clears on reload
        if status not in (403, 429) and "just a moment" not in page.title().lower():
            break
        page.wait_for_timeout(1500 + attempt * 1500)
        nav = page.reload(timeout=60000, wait_until="domcontentloaded")
        status = nav.status if nav else None
    if status in (403, 429):
        raise RuntimeError(f"blocked (HTTP {status})")

    found = {}
    for _ in range(30):
        read_investing_rows(page.content(), cfg, found)
        if found:
            break
        page.wait_for_timeout(700)
    if not found:
        raise RuntimeError("no release table on the page")

    def oldest():
        return min(ym(v[0]) for v in found.values())

    clear_overlays(page)
    html = page.content()
    attr = re.search(r'event_attr_ID["\']?\s*[:=]\s*["\']?(\d+)', html, re.I)
    event = re.search(r'["\']?event_ID["\']?\s*[:=]\s*["\']?(\d+)', html) or re.search(r'data-event-id=["\'](\d+)', html)
    ids = {"eventID": event[1] if event else "1", "is_speech": "0",
           "event_attr_ID": attr[1] if attr else re.search(r"-(\d+)$", slug)[1]}
    for _ in range(40):                                        # the site's own history request
        if oldest() <= need_from:
            return found
        before = len(found)
        for stamp in (f"{min(found)} 00:00:00", str(min(found))):
            data = page.evaluate(MORE_HISTORY_JS, {**ids, "event_timestamp": stamp})
            if (data or {}).get("historyRows"):
                break
        read_investing_rows("<table>" + str((data or {}).get("historyRows") or "") + "</table>", cfg, found)
        if len(found) == before:
            break
        page.wait_for_timeout(1200)
    for _ in range(40):                                        # fallback: click "Show More"
        if oldest() <= need_from:
            break
        before = len(found)
        try:
            clear_overlays(page)
            page.get_by_text(re.compile(r"^\s*show more\s*$", re.I)).first.click(timeout=3000)
        except Exception:
            break
        page.wait_for_timeout(1800)
        read_investing_rows(page.content(), cfg, found)
        if len(found) == before:
            break
    return found


def refresh_investing(country):
    """Open ONE browser for this country, scrape Investing.com, save. Tries Chromium, Chrome, then Edge if blocked."""
    return  # Investing.com removed
    from playwright.sync_api import sync_playwright

    cfg, rec = COUNTRIES[country], load(country)
    rows, _ = combine(country, rec)
    have = any(rec["sources"].get(source_key("Investing.com", s)) for s in stages_of(cfg))
    if not have:
        need_from = month_index(HISTORY_START)                 # first time: full history
    else:
        need_from = min([ym(g) for g in missing_months(rows, country)] + [month_index(date.today()) - 4])
    error = None
    with sync_playwright() as p:
        for browser_name, kwargs in (("chromium", {}), ("chrome", {"channel": "chrome"}), ("edge", {"channel": "msedge"})):
            try:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(HISTORY_DIR.parent / f"playwright_session_rate_{browser_name}"), headless=False,
                    args=["--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1600, "height": 900}, user_agent=UA, **kwargs)
            except Exception as exc:
                error = f"{browser_name} could not start: {exc}"[:160]
                continue
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                found = scrape_page(page, cfg, need_from)
                fresh = {}
                for released in sorted(found):                 # oldest first, so the newest estimate wins
                    lab, a, f, stage = found[released]
                    if ym(lab) >= month_index(HISTORY_START):
                        put(fresh.setdefault(stage, {}), lab, a, f)
                for stage, r in fresh.items():
                    name = source_key("Investing.com", stage)
                    rec["sources"][name] = {**rec["sources"].get(name, {}), **r}
                today = date.today()
                past = [d for d, v in found.items() if d <= today and v[1] is not None]
                future = [d for d in found if d > today]
                rec["dates"]["inv_latest"] = max(past).isoformat() if past else rec["dates"].get("inv_latest")
                rec["dates"]["inv_next"] = min(future).isoformat() if future else None
                rec["stamp"]["investing_at"] = datetime.now().isoformat(timespec="minutes")
                error = None
                break
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"[:160]
            finally:
                ctx.close()
    if error:
        rec["errors"]["Investing.com"] = error
    else:
        rec["errors"].pop("Investing.com", None)
    save(country, rec)


# ---------------------------------------------------------------- sync (no browser)
def sync_country(country, check_tv=False):
    cfg, rec = COUNTRIES[country], load(country)
    now = time.time()
    if check_tv or now - rec["stamp"].get("tv", 0) >= TV_EVERY:
        full = not rec["stamp"].get("tv_full")
        try:
            stages, latest, upcoming = fetch_tradingview(cfg, HISTORY_START if full else date.today() - timedelta(days=150))
            for stage, rows in stages.items():
                saved = rec["sources"].setdefault(source_key("TradingView", stage), {})
                for lab, (a, f) in rows.items():
                    put(saved, lab, a, f)
            rec["dates"]["latest"] = latest or rec["dates"].get("latest")
            rec["dates"]["next"] = upcoming
            rec["stamp"]["tv_full"] = True
            rec["errors"].pop("TradingView", None)
        except Exception as exc:
            rec["errors"]["TradingView"] = f"{type(exc).__name__}: {exc}"[:160]
        rec["stamp"]["tv"] = now
    save(country, rec)
    return view(country, rec)


def is_due(country):
    """True when opening this country would actually go online."""
    return time.time() - load(country)["stamp"].get("tv", 0) >= TV_EVERY


def view(country, rec):
    cfg = COUNTRIES[country]
    rows, info = combine(country, rec)
    axis = axis_months(rows, country)
    letter = {"TradingView": "T", "Investing.com": "I"}
    seen = {w for w, _ in info.values() if w}
    return {
        "country": country, "code": cfg["code"], "name": cfg["name"], "labels": axis,
        "values": [rows.get(l, [None, None])[0] for l in axis],
        "forecasts": [rows.get(l, [None, None])[1] for l in axis],
        "src": [letter.get(info.get(l, ("", None))[0], "") for l in axis],
        "stages": [info.get(l, ("", None))[1] or "" for l in axis],
        "latest": fmt_date(rec["dates"].get("latest") or rec["dates"].get("inv_latest")),
        "next": fmt_date(rec["dates"].get("next") or rec["dates"].get("inv_next")),
        "source": " | ".join(s for s in PRIORITY if s in seen),
        "missing": missing_months(rows, country), "base": cfg["base"], "unit": cfg["unit"],
        "tv": bool(cfg["tv"]),
        "errors": [f"{k}: {v}" for k, v in rec["errors"].items()],
        "scraped": rec["stamp"].get("investing_at", "").replace("T", " "),
        "flash": cfg["flash"],
    }


PAGE_BG = '#101010'

CARD = r"""
<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
  html, body { background:__PAGE_BG__; margin:0; padding:0; color:#e6e6e8;
      font-family:Roboto,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif; }
  .card { background:#2f2e33; padding:24px 32px 22px; box-sizing:border-box; }
  .top { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; }
  .ttl { font-size:22px; font-weight:400; color:#fff; letter-spacing:-.01em; }
  .fetchbtn { display:inline-block; width:18px; height:18px; border-radius:50%; border:0; padding:0; margin-left:10px;
              background:#3d3f45; color:#e6e6e8; font-size:13px; line-height:18px; text-align:center; cursor:pointer; vertical-align:middle; }
  .fetchbtn:hover { background:#0088ff; color:#fff; }
  .fetchbtn.spin { animation:sp 1s linear infinite; background:#0088ff; color:#fff; }
  @keyframes sp { to { transform:rotate(360deg); } }
  .pills { display:flex; gap:14px; align-items:stretch; flex-wrap:wrap; justify-content:flex-end; }
  .pill { background:#4b4951; color:#e6e6e8; font-size:13px; padding:10px 14px; border-radius:4px; min-width:130px; }
  .pill small { font-size:11px; color:#d1d5db; }
  .pill select { background:#4b4951; color:#fff; border:0; font:700 12px Roboto,sans-serif; cursor:pointer; outline:none; }
  .rel { text-align:right; font-size:11px; color:#9ca3af; line-height:1.5; white-space:nowrap; }
  .rel b { color:#e5e7eb; font-weight:600; }
  .rwrap { position:relative; }
  button.pill { border:0; font-family:inherit; cursor:pointer; text-align:left; display:flex; justify-content:space-between; gap:12px; align-items:center; }
  button.pill:hover { background:#57555d; } .caret { font-size:10px; color:#d1d5db; }
  .rp { display:none; position:absolute; right:0; top:calc(100% + 6px); width:290px; background:#1f1f23; border:1px solid #47464d;
        border-radius:6px; padding:14px; z-index:70; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .rp.open { display:block; }
  .rp label { display:block; font-size:11px; color:#9ca3af; margin:0 0 4px; text-transform:uppercase; letter-spacing:.04em; }
  .rp .row { display:flex; gap:10px; margin-bottom:12px; } .rp .row > div { flex:1; }
  .rp select { width:100%; background:#2e2d33; color:#fff; border:1px solid #55545c; border-radius:3px; padding:7px 6px; font-size:13px; }
  .presets { display:flex; flex-wrap:wrap; gap:6px; }
  .presets button { background:#2e2d33; color:#e5e7eb; border:1px solid #55545c; border-radius:12px; padding:4px 11px; font-size:12px; cursor:pointer; }
  .presets button:hover { background:#0088ff; border-color:#0088ff; color:#fff; }
  .src { text-align:right; font-size:10.5px; font-style:italic; color:#8e9099; margin:6px 0 2px; }
  .lgd { display:flex; gap:26px; align-items:center; margin:12px 0 0 4px; font-size:14px; flex-wrap:wrap; }
  .lgd span { display:inline-flex; align-items:center; gap:8px; }
  .kb { width:30px; height:14px; display:inline-block; } .kd { width:10px; height:10px; border-radius:50%; background:#f7ab2e; display:inline-block; }
  .kl { width:30px; border-top:2px dashed #e5e7eb; display:inline-block; }
  .chart-container { position:relative; height:440px; width:100%; margin-top:4px; }
</style></head>
<body><div class="card">
  <div class="top">
    <div><span class="ttl" id="ttl"></span><button type="button" class="fetchbtn" id="fetchBtn">&#8635;</button></div>
    <div class="pills"><div class="rel">Latest Release: <b id="relL"></b><br>Next Release: <b id="relN"></b></div>
      <div class="pill"><small>Country:</small> <select id="ctry"></select></div>
      <div class="rwrap"><button class="pill" id="rangeBtn" type="button"><span id="rangeTxt"></span><span class="caret">&#9660;</span></button>
        <div class="rp" id="rp">
          <div class="row"><div><label for="selFrom">From</label><select id="selFrom"></select></div>
                           <div><label for="selTo">To</label><select id="selTo"></select></div></div>
          <label>Quick ranges</label>
          <div class="presets" id="presets"><button type="button" data-n="12">1Y</button><button type="button" data-n="24">2Y</button>
            <button type="button" data-n="36">3Y</button><button type="button" data-n="60">5Y</button>
            <button type="button" data-n="0">All since 2020</button></div>
        </div></div></div>
  </div>
  <div class="src" id="src"></div>
  <div class="lgd" id="lgd"></div>
  <div class="chart-container"><canvas id="c"></canvas></div>
</div>
<script>
 const D = __PAYLOAD__;
 const $ = id => document.getElementById(id);
 const SRC = {T:'TradingView', I:'Investing.com'};
 const has = v => v !== null && v !== undefined;
 const N = D.labels.length;
 let s = 0, e = N - 1;
 { const i = D.labels.indexOf(D.defaultFrom); s = i >= 0 ? i : Math.max(0, N - 24); }
 const view = {labels:[], actuals:[], forecasts:[], previous:[], src:[], stages:[]};
 const parentBtn = k => window.parent.document.querySelector('.st-key-' + k + ' button');

 $('ttl').textContent = D.title; $('relL').textContent = D.latestRelease; $('relN').textContent = D.nextRelease;
 $('src').textContent = D.name + ' \u00b7 ' + D.unitText + (D.sourceLine ? ' \u00b7 ' + D.sourceLine : '');
 $('lgd').innerHTML = '<span><i class="kb" style="background:#0189ff"></i>Actual</span>' +
   (D.flash ? '<span><i class="kb" style="background:#6cb6ff"></i>Flash estimate</span>' : '') +
   '<span><i class="kd"></i>Forecast (consensus)</span><span><i class="kl"></i>' + D.base + ' = neutral line</span>';
 (D.countries || []).forEach(c => $('ctry').add(new Option(c, c, false, c === D.country)));
 $('ctry').onchange = () => { const b = parentBtn('irsel_' + $('ctry').value); if (b) b.click(); };
 if (!D.scrape) $('fetchBtn').style.display = 'none';
 $('fetchBtn').title = 'Fetch the latest ' + D.country + ' data from Investing.com (opens a browser)' + (D.missingNote ? '. ' + D.missingNote : '');
 $('fetchBtn').onclick = () => { const b = parentBtn('irref_' + D.country); if (b) { $('fetchBtn').classList.add('spin'); b.click(); } };

 const labelsPlugin = { id:'lab', afterDatasetsDraw(ch) {
   if (view.labels.length > 30) return;
   const ctx = ch.ctx; ctx.save(); ctx.fillStyle = '#fff'; ctx.textAlign = 'center';
   ch.getDatasetMeta(0).data.forEach((bar, i) => { const v = view.actuals[i]; if (!has(v)) return;
     ctx.font = '500 ' + Math.max(10, Math.min(15, bar.width * 0.3)) + 'px Roboto, sans-serif';
     if (v >= D.base) { ctx.textBaseline = 'bottom'; ctx.fillText(Number(v).toFixed(2), bar.x, bar.y - 4); }
     else { ctx.textBaseline = 'top'; ctx.fillText(Number(v).toFixed(2), bar.x, bar.y + 4); } });
   ctx.restore(); } };

 const dsA = { type:'bar', label:'Actual', data:[], backgroundColor:[], borderWidth:0, order:2, barPercentage:0.8, categoryPercentage:1.0 };
 const dsF = { type:'line', label:'Forecast', data:[], showLine:false, pointStyle:'circle', pointRadius:4, pointHoverRadius:6,
   backgroundColor:'#f7ab2e', borderColor:'#f7ab2e', order:1 };
 const dsL = { type:'line', label:'Base', data:[], borderColor:'#e5e7eb', borderWidth:1, borderDash:[6,4], pointRadius:0, order:0 };
 const chart = new Chart($('c'), { data:{labels:[], datasets:[dsA, dsF, dsL]},
   options:{ responsive:true, maintainAspectRatio:false, animation:false, interaction:{mode:'index', intersect:false},
     scales:{ x:{grid:{display:false}, border:{color:'#9a9aa0'}, ticks:{color:'#e6e6e8', font:{size:12}, autoSkip:true, maxRotation:0}},
              y:{grid:{display:false}, border:{display:false}, ticks:{color:'#e6e6e8', font:{size:13}, callback:v => Number(v).toFixed(1)}} },
     plugins:{ legend:{display:false}, tooltip:{ backgroundColor:'#fff', titleColor:'#333', bodyColor:'#333', footerColor:'#333', caretSize:0,
       filter:i => i.dataset.label !== 'Base' && has(i.raw),
       callbacks:{ title:i => view.labels[i[0].dataIndex],
         label:c => (c.dataset.label === 'Actual' ? 'Actual: ' + Number(view.actuals[c.dataIndex]).toFixed(2) : 'Forecast: ' + Number(c.raw).toFixed(2)),
         footer:items => { const i = items[0].dataIndex, pv = view.previous[i], out = ['Previous: ' + (has(pv) ? Number(pv).toFixed(2) : '-')];
           if (view.stages[i]) out.push('Estimate: ' + view.stages[i]);
           if (SRC[view.src[i]]) out.push('Actual from ' + SRC[view.src[i]]);
           return out; } } } } },
   plugins:[labelsPlugin] });

 function apply() {
   view.labels = D.labels.slice(s, e + 1); view.actuals = D.actuals.slice(s, e + 1); view.forecasts = D.forecasts.slice(s, e + 1);
   view.previous = D.previous.slice(s, e + 1); view.src = D.src.slice(s, e + 1); view.stages = D.stages.slice(s, e + 1);
   chart.data.labels = view.labels.length > 30 ? view.labels : view.labels.map((l, i) => i % 2 ? ['', l] : l);
   dsA.data = view.actuals.map(v => has(v) ? [D.base, v] : null);      // bars rise above / fall below the neutral line
   dsA.backgroundColor = view.stages.map(t => t === 'Flash' ? '#6cb6ff' : '#0189ff');
   dsF.data = view.forecasts; dsL.data = view.labels.map(() => D.base);
   const all = view.actuals.concat(view.forecasts, [D.base]).filter(has);
   const lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), pad = Math.max(1, (hi - lo) * 0.1);
   chart.options.scales.y.min = Math.floor(lo - pad); chart.options.scales.y.max = Math.ceil(hi + pad);
   chart.options.scales.x.ticks.autoSkip = view.labels.length > 30; chart.update('none');
   $('selFrom').value = s; $('selTo').value = e; $('rangeTxt').textContent = D.labels[s] + ' - ' + D.labels[e];
 }
 D.labels.forEach((l, i) => { $('selFrom').add(new Option(l, i)); $('selTo').add(new Option(l, i)); });
 $('selFrom').onchange = ev => { s = +ev.target.value; if (s > e) e = s; apply(); };
 $('selTo').onchange = ev => { e = +ev.target.value; if (e < s) s = e; apply(); };
 $('presets').onclick = ev => { const b = ev.target.closest('button'); if (!b) return; const k = +b.dataset.n; e = N - 1; s = k ? Math.max(0, N - k) : 0; apply(); };
 $('rangeBtn').onclick = ev => { ev.stopPropagation(); $('rp').classList.toggle('open'); };
 document.addEventListener('click', ev => { if (!ev.target.closest('.rwrap')) $('rp').classList.remove('open'); });
 apply();
</script></body></html>
"""


def main():
    st.set_page_config(page_title=TITLE, layout="wide")
    st.markdown(f"""<style>
    html, body, .stApp, .stApp > header, .stMain, .block-container, [data-testid='stAppViewContainer'],
    [data-testid='stHeader'], [data-testid='stMain'] {{ background:{PAGE_BG} !important; }}
    [data-testid='stVerticalBlock'], [data-testid='stElementContainer'], [data-testid='stIFrame'] {{
        background:transparent !important; border:0 !important; }}
    iframe {{ border:0 !important; color-scheme:dark; }}
    [class*='st-key-irref_'], [class*='st-key-irsel_'] {{ display:none !important; }}
    </style>""", unsafe_allow_html=True)

    clicked = [n for n, c in COUNTRIES.items() if st.button(c["code"], key=f"irref_{c['code']}")]
    # hidden buttons, both keyed by currency code (no spaces, so the CSS class is predictable)
    picked = [n for n, c in COUNTRIES.items() if st.button(c["code"], key=f"irsel_{c['code']}")]
    if picked or clicked:
        st.session_state[f"{INDICATOR}_country"] = (clicked or picked)[0]
    selected = st.session_state.get(f"{INDICATOR}_country") or next(iter(COUNTRIES))

    timer = st.empty()      # left empty during a scrape so the timer cannot restart the script halfway
    if AUTO_REFRESH_SECONDS and st_autorefresh is not None and not clicked:
        with timer:
            st_autorefresh(interval=AUTO_REFRESH_SECONDS * 1000, key="ir_autorefresh")

    # Only the selected country goes online (TradingView); the others show what is already in their files.
    datasets = {n: view(n, load(n)) for n in COUNTRIES if n != selected}
    tv_checked = st.session_state.setdefault(f"{INDICATOR}_tv_checked", set())
    reloaded = selected not in tv_checked
    if reloaded or is_due(selected):
        with st.spinner(f"Loading {selected} from TradingView..."):
            datasets[selected] = sync_country(selected, check_tv=reloaded)
        tv_checked.add(selected)
    else:
        datasets[selected] = view(selected, load(selected))

    if clicked:
        with st.spinner(f"Fetching {clicked[0]} from Investing.com..."):
            try:
                refresh_investing(clicked[0])
            except Exception as exc:
                st.error(f"Investing.com refresh failed: {type(exc).__name__}: {exc}")
        datasets[clicked[0]] = view(clicked[0], load(clicked[0]))
        for problem in datasets[clicked[0]]["errors"]:
            if problem.startswith("Investing.com"):
                st.error(f"{clicked[0]} - {problem}")

    D = datasets[selected]
    n = len(D["labels"])
    while n and D["values"][n - 1] is None and D["forecasts"][n - 1] is None:
        n -= 1
    n = max(n, 1)
    labels = D["labels"][:n]
    actuals, forecasts = D["values"][:n], D["forecasts"][:n]
    prev = [None] * n
    last = None
    for i, v in enumerate(actuals):           # previous = the earlier month's reading
        prev[i] = last
        last = v if v is not None else last
    missing = D["missing"]
    payload = {
        "title": CARD_TITLE, "name": D["name"], "labels": labels, "actuals": actuals, "forecasts": forecasts,
        "previous": prev, "src": D["src"][:n], "stages": D["stages"][:n], "flash": D["flash"],
        "unitText": D["unit"], "base": D["base"], "country": D["code"],
        "countries": [c["code"] for c in COUNTRIES.values()], "scrape": True,
        "latestRelease": D["latest"] or "N/A", "nextRelease": D["next"] or "N/A",
        "sourceLine": D["source"],
        "defaultFrom": labels[max(0, len(labels) - DEFAULT_MONTHS)],
        "missingNote": (f"{len(missing)} period(s) have no actual yet" if missing else ""),
    }
    html = CARD.replace("__PAGE_BG__", PAGE_BG).replace("__PAYLOAD__", json.dumps(payload).replace("</", "<\\/"))
    st.components.v1.html(html, height=660, scrolling=False)
    if D["errors"]:
        st.caption(" | ".join(D["errors"]))
    if missing:
        st.caption(f"{len(missing)} period(s) have no actual{' from TradingView' if D['tv'] else ''}; click the refresh icon to fill them from "
                   f"Investing.com (latest gap: {missing[-1]}).")


main()