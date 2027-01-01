"""Core Retail Sales YoY dashboard with gap filling (Economic Growth).

TradingView loads automatically; the refresh icon fetches the backup source for the selected country:
    USA              FRED RSFSXMV (retail and food services excluding motor vehicles and parts)
    Euro Area        Eurostat sts_trtu_m (retail volume excluding automotive fuel, calendar adjusted)
    United Kingdom   Investing.com (excluding fuel)
    Canada           Statistics Canada 20-10-0056 (excluding motor vehicle and parts dealers)
    Switzerland      Federal Statistical Office DF_KEU_M1 (excluding service stations, nominal, calendar adjusted)
    New Zealand      Stats NZ Retail Trade Survey (core industries, quarterly, YoY calculated from sales values)
    Australia        ABS Household Spending: total minus the whole Transport category (vehicles and fuel are inside
                     it, as are fares), seasonally adjusted, YoY calculated from spending levels
    Japan            METI Current Survey of Commerce: retail minus motor vehicles and fuel, calculated. If the
                     download fails, save the workbook as meti_commercial_sales.xlsx (or .xls) next to this script.
"Core" excludes different items in each country, as above.

Data files: one JSON per country, e.g. Economic Growth/core_retail_sales_yoy_usa.json

Run:      streamlit run Core_Retail_Sales_YoY.py
Install:  pip install streamlit requests beautifulsoup4 playwright streamlit-autorefresh pandas openpyxl xlrd
          playwright install chromium
"""
import csv
import io
import json
import os
import re
import time
import zipfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urljoin

import requests
import streamlit as st
from bs4 import BeautifulSoup

try:
    from streamlit_autorefresh import st_autorefresh
except ImportError:
    st_autorefresh = None

TITLE = 'Core Retail Sales YoY'
CARD_TITLE = 'Core Retail Sales, Year on Year'
ABOUT = ('Change in core retail sales compared with the same period a year earlier. "Core" excludes different items in '
         'each country (see the survey name). Gaps are filled value by value: TradingView first, then the backup source.')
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
PRIORITY = ["TradingView", "Investing.com", "StatCan", "FRED", "Eurostat", "BFS", "Stats NZ", "ABS", "METI"]
INV = "https://www.investing.com/economic-calendar/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")
INDICATOR = 'core_retail_sales_yoy'

#   tv     : TradingView title rule (lower case): words that must / must not be in the title (None = not used)
#   inv    : Investing.com event slug
#   flash  : the month has a Flash and a Final estimate
#   base   : neutral level the bars rise above / fall below
#   same_from : without a named month, a release on/after this day describes its own month, earlier the previous one
def country(code, tvc, inv, exclude=(), name='Retail Sales YoY', include=('retail sales', 'yoy'), **extra):
    return {'code': code, 'tvc': tvc, 'name': name, 'inv': inv, 'flash': False, 'base': 0,
            'unit': '% change from a year earlier', 'same_from': 32,
            'tv': {'include': list(include), 'exclude': list(exclude)}, **extra}


COUNTRIES = {
    'USA': country('USD', 'US', None, ['gas', 'control'], name='Retail Sales ex Autos YoY',
                   include=['retail sales ex autos', 'yoy'], official='FRED'),
    'Euro Area': country('EUR', 'EU', None, name='Retail Sales ex Fuel YoY',
                         include=['retail sales ex', 'fuel', 'yoy'], official='Eurostat'),
    'United Kingdom': country('GBP', 'GB', 'core-retail-sales-857', ['brc'], name='Retail Sales ex Fuel YoY',
                              include=['retail sales ex fuel', 'yoy']),
    'Canada': country('CAD', 'CA', None, name='Retail Sales ex Autos YoY',
                      include=['retail sales ex', 'yoy'], official='StatCan'),
    'Switzerland': country('CHF', 'CH', None, name='Retail Sales ex Service Stations YoY',
                           include=['retail sales ex', 'yoy'], official='BFS'),
    'New Zealand': country('NZD', 'NZ', None, name='Core Retail Sales YoY (quarterly)',
                           include=['retail sales ex', 'yoy'], official='Stats NZ', by_release=True),
    'Australia': country('AUD', 'AU', None, name='Household Spending ex Transport YoY',
                         include=['household spending ex', 'yoy'], official='ABS'),
    'Japan': country('JPY', 'JP', None, name='Retail Sales ex Motor Vehicles and Fuel YoY',
                     include=['retail sales ex', 'yoy'], official='METI'),
}


def expected(country, i):
    """NZ is quarterly (released Feb, May, Aug, Nov); the others are monthly."""
    return country != "New Zealand" or i % 12 + 1 in (2, 5, 8, 11)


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
    if isinstance(sync, dict) and sync.get("format") == "cr-1":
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
    ours = isinstance(current, dict) and (current.get("sync") or {}).get("format") == "cr-1"
    if path.exists() and not ours and not backup.exists():
        backup.write_bytes(path.read_bytes())               # untouched copy of an original file
    out = {**rec["keep"], "country": country, "match": match_table(country, rec), "sources": rec["sources"],
           "sync": {"format": "cr-1", "stamp": rec["stamp"], "errors": rec["errors"], "dates": rec["dates"]}}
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
    return [from_ym(i) for i in range(first, last + 1) if i in have or expected(country, i)]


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
    if cfg.get("official"):
        return refresh_official(country)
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
                    user_data_dir=str(HISTORY_DIR.parent / f"playwright_session_coreretail_{browser_name}"), headless=False,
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


# ---------------------------------------------------------------- official backups (USA, Euro Area, Canada; click only)
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=RSFSXMV"
EUROSTAT = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/sts_trtu_m"
STATCAN_ZIP = "https://www150.statcan.gc.ca/n1/tbl/csv/20100056-eng.zip"
ABS_PAGE = "https://www.abs.gov.au/statistics/economy/finance/monthly-household-spending-indicator/latest-release"


def yoy(levels):
    """{month index: level} -> {month: [YoY %, None]}"""
    return {from_ym(i): [round((v / levels[i - 12] - 1) * 100, 1), None] for i, v in levels.items()
            if i - 12 in levels and i >= month_index(HISTORY_START)}


def iso_month(text):
    y, m = text.split("-")[:2]
    return int(y) * 12 + int(m) - 1


def fetch_statcan():
    """Seasonally adjusted total retail sales minus motor vehicle and parts dealers, Canada."""
    r = requests.get(STATCAN_ZIP, headers={"User-Agent": UA}, timeout=180)
    r.raise_for_status()
    total, autos = {}, {}
    with zipfile.ZipFile(io.BytesIO(r.content)) as z, z.open("20100056.csv") as f:
        for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")):
            naics = next((v for k, v in row.items() if k.startswith("North American")), "").lower()
            if (row["GEO"] != "Canada" or row.get("Adjustments", "").lower() != "seasonally adjusted"
                    or row.get("Sales", "Total retail sales").lower() != "total retail sales"):
                continue
            target = (total if naics.startswith("retail trade [44-45]")
                      else autos if naics.startswith("motor vehicle and parts dealers [441]") else None)
            value = num(row["VALUE"])
            if target is not None and value:
                target[iso_month(row["REF_DATE"])] = value
    return yoy({i: v - autos[i] for i, v in total.items() if i in autos})


def fetch_fred():
    r = requests.get(FRED_CSV, timeout=60)
    r.raise_for_status()
    rows = list(csv.reader(io.StringIO(r.text)))[1:]
    return yoy({iso_month(d): num(v) for d, v in rows if num(v)})


def fetch_eurostat():
    """Eurostat publishes the YoY % directly. EA21 is the current euro area; EA20 is tried if that is empty."""
    for geo in ("EA21", "EA20"):
        r = requests.get(EUROSTAT, timeout=60, params={
            "geo": geo, "indic_bt": "VOL_SLS", "nace_r2": "G47_X_G473", "s_adj": "CA", "unit": "PCH_SM",
            "sinceTimePeriod": f"{HISTORY_START:%Y-%m}"})
        r.raise_for_status()
        data = r.json()
        times, values = data["dimension"]["time"]["category"]["index"], data["value"]
        rows = {from_ym(iso_month(t)): [values[str(i)], None] for t, i in times.items() if str(i) in values}
        if rows:
            return rows
    return {}


BFS_API = "https://disseminate.stats.swiss/rest/data/CH1.KEU,DF_KEU_M1,1.0.0/.W.UTOT.VARM-12.M"
NZ_DOWNLOADS = "https://www.stats.govt.nz/large-datasets/csv-files-for-download/"


def fetch_bfs():
    """YoY % for retail trade without service stations (NOGA 47 excluding 473)."""
    r = requests.get(BFS_API, timeout=90, params={"startPeriod": f"{HISTORY_START:%Y-%m}"},
                     headers={"Accept": "application/vnd.sdmx.data+csv", "User-Agent": UA})
    r.raise_for_status()
    data = list(csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))))
    codes = {d["NOGA"] for d in data}
    wanted = [c for c in codes if c.startswith("47") and "473" in c and c != "473"]
    if len(wanted) != 1:                      # never guess which series is "core"
        raise RuntimeError(f"ex-fuel code not identified among {sorted(c for c in codes if c.startswith('47'))}")
    return {from_ym(iso_month(d["TIME_PERIOD"])): [num(d["OBS_VALUE"]), None]
            for d in data if d["NOGA"] == wanted[0] and num(d["OBS_VALUE"]) is not None}


def fetch_statsnz():
    """Core industries, actual sales values; stored under the release month (quarter end + 2 months)."""
    headers = {"User-Agent": UA}
    page = requests.get(NZ_DOWNLOADS, headers=headers, timeout=60)
    page.raise_for_status()
    link = re.search(r'href="([^"]*[Rr]etail-trade-survey[^"]*\.zip)"', page.text)
    if not link:
        raise RuntimeError("retail trade CSV link not found on the Stats NZ download page")
    r = requests.get(urljoin(NZ_DOWNLOADS, link[1]), headers=headers, timeout=90)
    r.raise_for_status()
    series = {}
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        for name in (n for n in z.namelist() if n.lower().endswith(".csv")):
            with z.open(name) as f:
                for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")):
                    text = " ".join(v for k, v in row.items() if k and (k == "Group" or k.startswith("Series_title"))).lower()
                    if ("core" not in text or "sales" not in text or row.get("UNITS", "").lower() != "dollars"
                            or re.search(r"season|trend|volume|deflat|stock|region", text) or not num(row["Data_value"])):
                        continue
                    y, m = row["Period"].split(".")[:2]
                    series.setdefault(row["Series_reference"], {})[int(y) * 12 + int(m) - 1] = num(row["Data_value"])
    if len(series) != 1:                      # never guess which series is "core"
        raise RuntimeError(f"expected one core sales series, found {sorted(series)[:6]}")
    levels = next(iter(series.values()))
    return {from_ym(i + 2): [round((v / levels[i - 12] - 1) * 100, 1), None] for i, v in levels.items()
            if i - 12 in levels and i + 2 >= month_index(HISTORY_START)}


ABS_PAGE = "https://www.abs.gov.au/statistics/economy/finance/monthly-household-spending-indicator/latest-release"
METI_PAGE = "https://www.meti.go.jp/english/statistics/tyo/syoudou_kakuho/index.html"


def download_abs():
    """The Table 1 workbook: plain request first, hidden browser if that is refused."""
    headers = {"User-Agent": UA, "Accept-Language": "en-AU,en;q=0.9"}
    try:
        page = requests.get(ABS_PAGE, headers=headers, timeout=30)
        page.raise_for_status()
        link = re.search(r"""href=["']([^"']*5682001[^"']*\.xlsx[^"']*)["']""", page.text, re.I)
        book = requests.get(urljoin(ABS_PAGE, unescape(link[1])), headers=headers, timeout=90)
        book.raise_for_status()
        if book.content[:2] == b"PK":
            return book.content
    except Exception:
        pass
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            tab = browser.new_context(accept_downloads=True, user_agent=UA).new_page()
            tab.goto(ABS_PAGE, wait_until="domcontentloaded", timeout=120000)
            with tab.expect_download(timeout=120000) as info:
                tab.locator("a[href*='5682001'][href*='.xlsx']").first.click(timeout=30000)
            return Path(info.value.path()).read_bytes()
        finally:
            browser.close()


def fetch_abs(content=None):
    """(total spending - transport) by month, then YoY."""
    import pandas as pd

    found = {"total": [], "transport": []}
    for name, raw in pd.read_excel(io.BytesIO(content or download_abs()), sheet_name=None, header=None).items():
        if not name.startswith("Data"):
            continue
        heads = {str(raw.iat[r, 0]).strip().lower(): r for r in range(min(15, len(raw)))}
        for c in range(1, raw.shape[1]):
            text = str(raw.iat[0, c]).lower()
            if ("$" not in str(raw.iat[heads["unit"], c])
                    or str(raw.iat[heads["series type"], c]).strip().lower() != "seasonally adjusted"):
                continue
            parts = [x.strip() for x in text.split(";") if x.strip()]
            key = ("transport" if "transport" in parts else
                   "total" if any(x in ("total", "total (household spending categories)") for x in parts) else None)
            if key:
                found[key].append((raw, c, heads["series id"]))
    if any(len(v) != 1 for v in found.values()):          # never guess a column
        raise RuntimeError(f"ABS columns not identified: {len(found['total'])} total, "
                           f"{len(found['transport'])} transport")

    def series(item):
        raw, c, start = item
        out = {}
        for r in range(start + 1, len(raw)):
            day = pd.to_datetime(raw.iat[r, 0], errors="coerce")
            value = pd.to_numeric(raw.iat[r, c], errors="coerce")
            if not pd.isna(day) and not pd.isna(value):
                out[day.year * 12 + day.month - 1] = float(value)
        return out

    total, transport = series(found["total"][0]), series(found["transport"][0])
    return yoy({i: v - transport[i] for i, v in total.items() if i in transport})


def download_meti():
    here = Path(__file__).resolve().parent
    for saved in (here / "meti_commercial_sales.xlsx", here / "meti_commercial_sales.xls"):
        if saved.exists():
            return saved.read_bytes()
    headers = {"User-Agent": UA}
    page = requests.get(METI_PAGE, headers=headers, timeout=60)
    page.raise_for_status()
    for a in BeautifulSoup(page.content, "html.parser").find_all("a", href=True):
        if "commercial sales value by type of business" in " ".join(a.get_text(" ").split()).lower():
            r = requests.get(urljoin(METI_PAGE, a["href"]), headers=headers, timeout=90)
            r.raise_for_status()
            return r.content
    raise RuntimeError("METI workbook link not found; save it as meti_commercial_sales.xlsx next to the script")


def meti_months(raw, width):
    """{row number: month index} for monthly rows; the year carries down until the next one."""
    year, out = None, {}
    for r in range(len(raw)):
        cells = [str(v).strip() for v in raw.iloc[r, :width] if str(v) != "nan"]
        text = " ".join(cells)
        y = re.search(r"\b(19|20)\d{2}", text)
        if y:
            year = int(y[0])
        if re.search(r"Q|quarter|\d\s*-\s*\d|C\.Y|F\.Y|FY|CY", text):
            continue
        month = None
        for cell in cells:
            named = re.match(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", cell, re.I)
            plain = re.fullmatch(r"(?:(?:19|20)\d{2}\s*[./Y年]\s*)?(1[0-2]|0?[1-9])\s*(?:M|月|\.0)?", cell)
            if named:
                month = MONTHS.index(named[1].title()) + 1
            elif plain:
                month = int(plain[1])
        if year and month:
            out[r] = year * 12 + month - 1
    return out


def fetch_meti(content=None, headline=None):
    """(retail - motor vehicles - fuel) by month, then YoY. The retail total is checked against the published
    headline YoY from TradingView, so a misread column or date is rejected instead of charted."""
    import pandas as pd

    result = None
    for raw in pd.read_excel(io.BytesIO(content or download_meti()), sheet_name=None, header=None).values():
        head = raw.iloc[:15]                                    # the column titles sit near the top
        columns = {}
        for c in range(raw.shape[1]):
            for v in head.iloc[:, c]:
                t = " ".join(str(v).lower().split())
                key = ("motor" if "motor vehicle" in t else "fuel" if t.startswith("fuel") else
                       "retail" if t in ("retail", "retail trade", "retail sales") else None)
                if key:
                    columns.setdefault(key, c)                  # first column = sales value
        if len(columns) < 3:
            continue
        months = meti_months(raw, min(columns.values()))        # date cells are left of the first sales column
        data = {k: {i: float(v) for r, i in months.items()
                    if not pd.isna(v := pd.to_numeric(raw.iat[r, c], errors="coerce"))} for k, c in columns.items()}
        if data["retail"] and min(data["retail"].values()) > 1000:     # levels, not % changes
            result = data
            break
    if not result:
        raise RuntimeError("retail, motor vehicle and fuel sales columns not found in the METI workbook")
    if headline is None:
        cfg = {**COUNTRIES["Japan"], "tv": {"include": ["retail sales", "yoy"], "exclude": ["large", " ex"]}}
        stages = fetch_tradingview(cfg, date.today() - timedelta(days=500))[0]
        headline = {lab: v[0] for lab, v in stages.get(None, {}).items() if v[0] is not None}
    own = yoy(result["retail"])
    gaps = sorted(abs(own[l][0] - v) for l, v in headline.items() if l in own)
    if len(gaps) < 6 or gaps[len(gaps) // 2] > 0.5:
        raise RuntimeError(f"METI totals did not match the published retail YoY ({len(gaps)} months compared)")
    return yoy({i: v - result["motor"][i] - result["fuel"][i] for i, v in result["retail"].items()
                if i in result["motor"] and i in result["fuel"]})


def refresh_official(country):
    name, rec = COUNTRIES[country]["official"], load(country)
    try:
        rows = {"StatCan": fetch_statcan, "FRED": fetch_fred, "Eurostat": fetch_eurostat,
                "BFS": fetch_bfs, "Stats NZ": fetch_statsnz,
                "ABS": fetch_abs, "METI": fetch_meti}[name]()
        if not rows:
            raise RuntimeError("no matching rows in the download")
        rec["sources"][name] = rows
        rec["errors"].pop(name, None)
    except Exception as exc:
        rec["errors"][name] = f"{type(exc).__name__}: {exc}"[:160]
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
    letter = {"TradingView": "T", "Investing.com": "I", "StatCan": "S", "FRED": "F", "Eurostat": "E", "BFS": "B", "Stats NZ": "N", "ABS": "A", "METI": "J"}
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
        "tv": bool(cfg["tv"]), "backup": cfg.get("official", "Investing.com"),
        "errors": [f"{k}: {v}" for k, v in rec["errors"].items()],
        "scraped": rec["stamp"].get("investing_at", "").replace("T", " "),
        "flash": cfg["flash"],
    }


PAGE_BG = '#101010'   # one deep color for the whole page (top bar included); the card keeps its own #101010


CARD = r"""
<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
  html, body.inf-body { background:__PAGE_BG__ !important; margin:0; padding:0; color:#e4e4ea;
      font-family:Roboto,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif; }
  html body.inf-body .inf-card { background:#101010 !important; padding:14px 16px 16px; border-radius:8px; position:relative; box-sizing:border-box; }
  .top { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; padding-bottom:10px; border-bottom:1px solid #222228; }
  .ttl { font-size:20px; font-weight:700; color:#fff; letter-spacing:.2px; }
  .ico { display:inline-block; position:relative; width:18px; height:18px; border-radius:50%; text-align:center; font-size:12px;
         line-height:18px; font-weight:700; margin-left:10px; color:#232428; vertical-align:middle; cursor:help; outline:none; }
  .i1 { background:#e5a11c; } .i2 { background:#f8605f; }
  .tip { display:none; position:absolute; top:18px; left:-10px; width:340px; padding-top:8px; z-index:60;
         text-align:left; font-weight:400; font-size:12.5px; line-height:1.5; color:#e5e7eb; cursor:default; }
  .tipbox { background:#101010; border:1px solid #34343c; border-radius:6px; padding:12px 14px; max-height:340px; overflow:auto; color-scheme:dark; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .ico:hover .tip, .ico:focus .tip, .ico:focus-within .tip { display:block; }
  .tipbox h4 { margin:0 0 6px; font-size:13.5px; font-weight:700; color:#fff; }
  .tipbox p { margin:0 0 8px; color:#d1d5db; }
  .tipbox table { width:100%; border-collapse:collapse; margin:2px 0 6px; }
  .tipbox td { padding:2px 0; vertical-align:top; } .tipbox td:first-child { color:#9ca3af; width:42%; padding-right:8px; }
  .tipbox .hl { color:#fff; font-weight:600; } .tipbox .up { color:#6f9bff; } .tipbox .dn { color:#ff6b6b; }
  .pills { display:flex; gap:8px; align-items:center; flex-wrap:wrap; justify-content:flex-end; }
  .pill { background:#222227; color:#e5e7eb; font-size:11.5px; height:30px; box-sizing:border-box; padding:0 10px; border:1px solid #34343c; border-radius:4px; min-width:130px; display:flex; align-items:center; gap:6px; }
  .pill small { font-size:11.5px; color:#d1d5db; }
  .pill select { color-scheme:dark; background:#222227; color:#fff; border:0; font:600 11.5px Roboto,sans-serif; cursor:pointer; outline:none; }
  .rwrap { position:relative; }
  button.pill { font-family:inherit; cursor:pointer; text-align:left; display:flex; justify-content:space-between; gap:12px; align-items:center; }
  button.pill:hover, button.pill.open { background:#2f2f37; } .caret { font-size:10px; color:#d1d5db; }
  .rp { display:none; position:absolute; right:0; top:calc(100% + 6px); width:290px; background:#101010; border:1px solid #34343c;
        border-radius:6px; padding:14px; z-index:70; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .rp.open { display:block; }
  .rp label { display:block; font-size:11px; color:#9ca3af; margin:0 0 4px; text-transform:uppercase; letter-spacing:.04em; }
  .rp .row { display:flex; gap:10px; margin-bottom:12px; } .rp .row > div { flex:1; }
  .rp select { color-scheme:dark; width:100%; background:#222227; color:#fff; border:1px solid #34343c; border-radius:3px; padding:7px 6px; font-size:13px; font-family:inherit; }
  .presets { display:flex; flex-wrap:wrap; gap:6px; }
  .presets button { background:#222227; color:#e5e7eb; border:1px solid #34343c; border-radius:4px; padding:4px 11px; font-size:12px; cursor:pointer; font-family:inherit; }
  .presets button:hover { background:#3d4ccc; border-color:#3d4ccc; color:#fff; }
  .fetchbtn { display:inline-block; width:18px; height:18px; border-radius:50%; border:0; padding:0; margin-left:10px;
              background:#222227; color:#e6e6e8; font-size:13px; line-height:18px; text-align:center; cursor:pointer;
              vertical-align:middle; font-family:inherit; }
  .fetchbtn:hover { background:#3d4ccc; color:#fff; }
  .fetchbtn.spin { animation:fetchspin 1s linear infinite; background:#3d4ccc; color:#fff; }
  @keyframes fetchspin { to { transform:rotate(360deg); } }
  .rel { text-align:right; font-size:11px; color:#9ca3af; line-height:1.5; white-space:nowrap; }
  .rel b { color:#e5e7eb; font-weight:600; }
  .src { text-align:right; font-size:10.5px; font-style:italic; color:#8e9099; margin:6px 0 2px; }
  .chart-container { position:relative; height:320px; width:100%; background:transparent; margin-top:4px; }
  .lgd { display:flex; gap:24px; align-items:center; margin:8px 0 4px 4px; font-size:12px; color:#e6e6e8; }
  .lgd span { display:inline-flex; align-items:center; gap:8px; }
  .lgd .kb { width:12px; height:12px; border-radius:1px; background:#3d4ccc; display:inline-block; }
  .lgd .kb.fl { background:#8a96ee; }
  .lgd .kl { width:40px; height:12px; display:inline-block; position:relative; }
  .lgd .kl:before { content:''; position:absolute; left:0; right:0; top:5px; height:2px; background:#f8605f; }
  .lgd .kl:after { content:''; position:absolute; left:14px; top:0; width:12px; height:12px; border-radius:50%; background:#f8605f; }
  .lgd .kd { width:40px; height:0; display:inline-block; border-top:1px dashed #fff; }
</style></head>
<body class="inf-body"><div class="inf-card">
  <div class="top">
    <div><span class="ttl" id="ttl"></span><span class="ico i1" tabindex="0">i<div class="tip"><div class="tipbox" id="tip1"></div></div></span><span class="ico i2" tabindex="0">?<div class="tip"><div class="tipbox" id="tip2"></div></div></span><button type="button" class="fetchbtn" id="fetchBtn">&#8635;</button></div>
    <div class="pills"><div class="rel">Latest Release: <b id="relL"></b><br>Next Release: <b id="relN"></b></div><div class="pill"><small>Country:</small> <select id="ctry"></select></div>
      <div class="rwrap">
        <button class="pill" id="rangeBtn" type="button"><span id="rangeTxt"></span><span class="caret">&#9660;</span></button>
        <div class="rp" id="rp">
          <div class="row"><div><label for="selFrom">From</label><select id="selFrom"></select></div>
                           <div><label for="selTo">To</label><select id="selTo"></select></div></div>
          <label>Quick ranges</label>
          <div class="presets" id="presets">
            <button type="button" data-n="12">1Y</button><button type="button" data-n="24">2Y</button>
            <button type="button" data-n="36">3Y</button><button type="button" data-n="60">5Y</button>
            <button type="button" data-n="0">All since 2020</button></div>
        </div>
      </div></div>
  </div>
  <div class="src" id="src"></div>
  <div class="lgd" id="lgd"></div>
  <div class="chart-container"><canvas id="c"></canvas></div>
</div>
<script>
 const D = __PAYLOAD__;
 const BLUE = '#3d4ccc', LIGHT = '#8a96ee', RED = '#f8605f';
 const $ = id => document.getElementById(id);
 const esc = x => String(x == null ? '' : x).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
 const has = v => v !== null && v !== undefined;
 const SRC = {T:'TradingView', I:'Investing.com', S:'Statistics Canada', F:'FRED', E:'Eurostat', B:'Swiss FSO', N:'Stats NZ', A:'ABS', J:'METI'};
 const f1 = v => has(v) ? Number(v).toFixed(1) : '\u2013';
 const BASE = D.base;
 const N = D.labels.length;
 let s = 0, e = N - 1;
 { const i = D.labels.indexOf(D.defaultFrom); s = i >= 0 ? i : Math.max(0, N - 24); }
 const view = { labels:[], actuals:[], forecasts:[], previous:[], src:[], stages:[], many:false };
 const parentBtn = k => window.parent.document.querySelector('.st-key-' + k + ' button');
 const hasF = D.forecasts.some(has);

 $('ttl').textContent = D.title;
 $('relL').textContent = D.latestRelease || 'N/A'; $('relN').textContent = D.nextRelease || 'N/A';
 $('src').textContent = D.name + ' \u00b7 ' + D.unitText;
 $('lgd').innerHTML = '<span><i class="kb"></i>Actual</span>' +
   (D.flash ? '<span><i class="kb fl"></i>Flash estimate</span>' : '') +
   (hasF ? '<span><i class="kl"></i>Forecast (consensus)</span>' : '') + '<span><i class="kd"></i>' + BASE + ' = neutral line</span>';
 (D.countries || []).forEach(c => $('ctry').add(new Option(c, c, false, c === D.country)));
 $('ctry').onchange = () => { const b = parentBtn('crsel_' + $('ctry').value); if (b) b.click(); };
 if (!D.scrape) $('fetchBtn').style.display = 'none';
 $('fetchBtn').title = 'Fetch the latest ' + D.country + ' data from ' + D.backup + (D.missingNote ? '. ' + D.missingNote : '');
 $('fetchBtn').onclick = () => { const b = parentBtn('crref_' + D.country); if (b) { $('fetchBtn').classList.add('spin'); b.click(); } };

 // bars start at zero; the value label sits inside the bar end (outside it when the bar is too short to hold the text)
 const barLabels = { id:'barLabels', afterDatasetsDraw(ch) {
     if (view.many) return;
     const ctx = ch.ctx; ctx.save(); ctx.fillStyle = '#fff'; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
     ch.getDatasetMeta(0).data.forEach((bar, i) => {
         const v = view.actuals[i]; if (!has(v)) return;
         ctx.font = '500 ' + Math.max(10, Math.min(12, bar.width * 0.28)) + 'px Roboto, sans-serif';
         const t = Number(v).toFixed(1), h = Math.abs(bar.base - bar.y), up = v >= 0;
         if (h < 26) ctx.fillText(t, bar.x, up ? bar.y - 16 : bar.y + 4);
         else ctx.fillText(t, bar.x, up ? bar.y + 5 : bar.y - 20);
     }); ctx.restore(); } };

 const midLabel = { id:'midLabel', afterDatasetsDraw(ch) {
     if (!BASE) return;                                     // a neutral line at 0 is the axis itself
     const ys = ch.scales.y, xs = ch.chartArea, y = ys.getPixelForValue(BASE);
     if (y < xs.top || y > xs.bottom) return;
     const text = 'Neutral (' + BASE + ')', ctx = ch.ctx; ctx.save(); ctx.font = '13px Roboto, sans-serif';
     const w = ctx.measureText(text).width + 8;
     ctx.fillStyle = 'rgba(225,225,228,.92)'; ctx.fillRect(xs.left, y - 21, w, 20);
     ctx.fillStyle = '#1f1f23'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
     ctx.fillText(text, xs.left + 4, y - 11); ctx.restore(); } };

 const dsActual = { role:'a', type:'bar', label:'Actual', data:[], backgroundColor:BLUE, borderWidth:0, order:2, barPercentage:0.82, categoryPercentage:1.0 };
 const dsForecast = { role:'f', type:'line', label:'Forecast', data:[], borderColor:RED, backgroundColor:RED, borderWidth:2, pointRadius:5,
     pointHoverRadius:6, pointBackgroundColor:RED, pointBorderWidth:0, tension:0, spanGaps:true, order:1 };
 const dsMid = { type:'line', label:'Mid', data:[], borderColor:'#ffffff', borderWidth:1, borderDash:[6,4], pointRadius:0, pointHoverRadius:0, order:0 };

 const chart = new Chart($('c'), {
   data:{ labels:[], datasets:[dsActual].concat(hasF ? [dsForecast] : []).concat([dsMid]) },
   options:{ responsive:true, maintainAspectRatio:false, animation:false,
     layout:{ padding:{ top:8, right:6 } },
     interaction:{ mode:'index', intersect:false },
     scales:{
       x:{ grid:{ display:false }, border:{ color:'#a9a7ae' }, ticks:{ color:'#9ca3af', font:{ size:11.5 }, autoSkip:true, maxRotation:0 } },
       y:{ beginAtZero:true, grid:{ display:false }, border:{ display:false },
           ticks:{ color:'#9ca3af', font:{ size:11.5 }, padding:8, callback:v => Number(v).toFixed(0) } }
     },
     plugins:{
       legend:{ display:false },
       tooltip:{ backgroundColor:'#101010', borderColor:'#2f2f38', borderWidth:1, cornerRadius:4, padding:12,
           titleColor:'#ffffff', titleFont:{ size:12, weight:'700' }, titleMarginBottom:10,
           bodyColor:'#e5e7eb', bodyFont:{ size:11 }, bodySpacing:8, footerColor:'#e5e7eb', footerFont:{ size:11, weight:'400' }, footerMarginTop:12,
           boxWidth:6, boxHeight:6, boxPadding:6, usePointStyle:false, caretSize:0,
           filter:i => i.dataset.label !== 'Mid' && has(i.raw),
           callbacks:{ title:i => view.labels[i[0].dataIndex],
                       label:c => c.dataset.role === 'a' ? 'Actual: ' + Number(c.raw).toFixed(1) : 'Forecast: ' + Number(c.raw).toFixed(1),
                       labelColor:c => ({ borderColor:c.dataset.role === 'f' ? RED : BLUE, backgroundColor:c.dataset.role === 'f' ? RED : (view.stages[c.dataIndex] === 'Flash' ? LIGHT : BLUE), borderWidth:0 }),
                       footer:items => { const i = items[0].dataIndex, out = ['Previous: ' + f1(view.previous[i]), 'Neutral line: ' + BASE];
                         if (view.stages[i]) out.push('Estimate: ' + view.stages[i]);
                         if (SRC[view.src[i]]) out.push('Actual from ' + SRC[view.src[i]]);
                         return out; } } }
     } },
   plugins:[barLabels, midLabel]
 });

 function buildTips() {
   const n = view.labels.length;
   // ---------- "i": what the data is ----------
   $('tip1').innerHTML = '<h4>' + esc(D.title) + '</h4><p>' + esc(D.about) + '</p><table>' +
     '<tr><td>Survey</td><td>' + esc(D.name) + '</td></tr>' +
     '<tr><td>Unit</td><td>' + esc(D.unitText) + '</td></tr>' +
     '<tr><td>Neutral line</td><td>' + BASE + '</td></tr>' +
     '<tr><td>Latest release</td><td>' + esc(D.latestRelease) + '</td></tr>' +
     '<tr><td>Next release</td><td>' + esc(D.nextRelease) + '</td></tr>' +
     '<tr><td>Sources</td><td>' + esc(D.sourceLine || 'No data saved yet') + '</td></tr>' +
     '<tr><td>Forecasts</td><td>' + D.forecasts.filter(has).length + ' of ' + N + ' readings have a forecast</td></tr>' +
     '<tr><td>Coverage</td><td>' + esc(D.labels[0]) + ' &ndash; ' + esc(D.labels[N - 1]) + ' (' + N + ' readings)</td></tr>' +
     (D.backup === 'Investing.com' ? '<tr><td>Investing.com refreshed</td><td>' + esc(D.fetchedAt || 'n/a') + '</td></tr>' : '') + '</table>' +
     '<p style="margin:0;font-size:11.5px;color:#9ca3af">' + esc(D.note) + '</p>';

   // ---------- "?": how to read it + live stats for the selected range ----------
   let li = -1; for (let i = n - 1; i >= 0; i--) if (has(view.actuals[i])) { li = i; break; }
   let ni = -1; for (let i = 0; i < n; i++) if (!has(view.actuals[i]) && has(view.forecasts[i])) { ni = i; break; }
   let h = '<h4>How to read this chart</h4><p>Bars start from zero (the neutral line): increases point up, decreases point down. ' +
     'The red line is the consensus forecast. Hover any month to see the actual, forecast and previous reading.</p>';
   if (li >= 0) {
     const a = view.actuals[li], f = view.forecasts[li], pv = view.previous[li];
     let vs = '', dir = '';
     if (has(f)) { const d = Math.round((a - f) * 100) / 100;
       vs = d > 0 ? '<span class="up">' + d.toFixed(1) + ' above forecast</span>' : (d < 0 ? '<span class="dn">' + Math.abs(d).toFixed(1) + ' below forecast</span>' : 'in line with forecast'); }
     if (has(pv)) { const d = Math.round((a - pv) * 100) / 100;
       dir = d > 0 ? '<span class="up">up ' + d.toFixed(1) + '</span> from previous' : (d < 0 ? '<span class="dn">down ' + Math.abs(d).toFixed(1) + '</span> from previous' : 'unchanged from previous'); }
     h += '<table><tr><td>Latest in range</td><td class="hl">' + esc(view.labels[li]) + ': ' + f1(a) + (a > BASE ? ' (above neutral)' : a < BASE ? ' (below neutral)' : ' (neutral)') + '</td></tr>' +
          '<tr><td>Forecast</td><td>' + f1(f) + (vs ? ' &mdash; ' + vs : '') + '</td></tr>' +
          '<tr><td>Previous</td><td>' + f1(pv) + (dir ? ' &mdash; ' + dir : '') + '</td></tr>';
   } else { h += '<table>'; }
   if (ni >= 0) h += '<tr><td>Next forecast</td><td>' + esc(view.labels[ni]) + ': <span class="hl">' + f1(view.forecasts[ni]) + '</span></td></tr>';
   const vals = view.actuals.map((v, i) => [v, i]).filter(x => has(x[0]));
   if (vals.length) {
     const avg = vals.reduce((t, x) => t + x[0], 0) / vals.length;
     const hi = vals.reduce((m, x) => x[0] > m[0] ? x : m), lo = vals.reduce((m, x) => x[0] < m[0] ? x : m);
     h += '<tr><td>Range average</td><td>' + f1(avg) + '</td></tr>' +
          '<tr><td>High</td><td>' + f1(hi[0]) + ' (' + esc(view.labels[hi[1]]) + ')</td></tr>' +
          '<tr><td>Low</td><td>' + f1(lo[0]) + ' (' + esc(view.labels[lo[1]]) + ')</td></tr>' +
          '<tr><td>Above ' + BASE + '</td><td>' + vals.filter(x => x[0] > BASE).length + ' of ' + vals.length + ' readings</td></tr>';
   }
   h += '</table><p style="margin:0;font-size:11.5px;color:#9ca3af">Stats cover the readings currently selected in the date range.</p>';
   $('tip2').innerHTML = h;
 }

 function apply() {
   view.labels = D.labels.slice(s, e + 1); view.actuals = D.actuals.slice(s, e + 1);
   view.forecasts = D.forecasts.slice(s, e + 1); view.previous = D.previous.slice(s, e + 1);
   view.src = D.src.slice(s, e + 1); view.stages = D.stages.slice(s, e + 1);
   const n = view.labels.length; view.many = n > 30;
   chart.data.labels = view.many ? view.labels : view.labels.map((l, i) => i % 2 ? ['', l] : l);
   dsActual.data = view.actuals;                                           // plain values: every bar starts from zero
   dsActual.backgroundColor = view.stages.map(t => t === 'Flash' ? LIGHT : BLUE);
   dsMid.data = view.labels.map(() => BASE);
   if (hasF) { dsForecast.data = view.forecasts; dsForecast.pointRadius = view.many ? 3 : 5; dsForecast.pointHoverRadius = view.many ? 5 : 6; }
   const all = view.actuals.concat(view.forecasts, [BASE, 0]).filter(has);
   const lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), pad = Math.max(1, (hi - lo) * 0.08);
   chart.options.scales.y.min = lo < 0 ? Math.floor(lo - pad) : 0;       // the axis always includes zero
   chart.options.scales.y.max = hi > 0 ? Math.ceil(hi + pad) : 0;
   const t = chart.options.scales.x.ticks; t.autoSkip = view.many; t.maxTicksLimit = 16; t.maxRotation = 0;
   chart.update('none');
   $('selFrom').value = s; $('selTo').value = e;
   $('rangeTxt').textContent = D.labels[s] + ' - ' + D.labels[e];
   buildTips();
 }

 D.labels.forEach((l, i) => { $('selFrom').add(new Option(l, i)); $('selTo').add(new Option(l, i)); });
 $('selFrom').addEventListener('change', ev => { s = +ev.target.value; if (s > e) e = s; apply(); });
 $('selTo').addEventListener('change', ev => { e = +ev.target.value; if (e < s) s = e; apply(); });
 $('presets').addEventListener('click', ev => {
   const b = ev.target.closest('button'); if (!b) return;
   const k = +b.dataset.n; e = N - 1; s = k ? Math.max(0, N - k) : 0; apply();
 });
 $('rangeBtn').addEventListener('click', ev => { ev.stopPropagation();
   $('rp').classList.toggle('open'); $('rangeBtn').classList.toggle('open'); });
 document.addEventListener('click', ev => { if (!ev.target.closest('.rwrap')) { $('rp').classList.remove('open'); $('rangeBtn').classList.remove('open'); } });
 document.addEventListener('keydown', ev => { if (ev.key === 'Escape') { $('rp').classList.remove('open'); $('rangeBtn').classList.remove('open'); } });
 apply();
 const fit = () => { const f = window.frameElement; if (!f) return;
   f.style.height = Math.max(480, document.querySelector('.inf-card').offsetHeight + 4) + 'px'; };
 new ResizeObserver(fit).observe(document.querySelector('.inf-card'));
</script></body></html>
"""


def _spinner_html():
    """Small ring of 8 segments that fade round, fixed in the middle of the page (no dimmed overlay)."""
    import math
    segs, gap, ro, ri = [], 6, 46, 28
    for i in range(8):
        a0, a1 = math.radians(i * 45 + gap / 2 - 90), math.radians((i + 1) * 45 - gap / 2 - 90)
        pts = [(50 + ro * math.cos(a0), 50 + ro * math.sin(a0)), (50 + ro * math.cos(a1), 50 + ro * math.sin(a1)),
               (50 + ri * math.cos(a1), 50 + ri * math.sin(a1)), (50 + ri * math.cos(a0), 50 + ri * math.sin(a0))]
        path = (f"M{pts[0][0]:.1f},{pts[0][1]:.1f}A{ro},{ro} 0 0 1 {pts[1][0]:.1f},{pts[1][1]:.1f}"
                f"L{pts[2][0]:.1f},{pts[2][1]:.1f}A{ri},{ri} 0 0 0 {pts[3][0]:.1f},{pts[3][1]:.1f}Z")
        segs.append(f'<path d="{path}" style="animation-delay:{-1 + i / 8:.3f}s"/>')
    return ("<style>"
            ".ringspin{position:fixed;top:50%;left:50%;margin:-15px 0 0 -15px;z-index:99999;width:30px;height:30px;pointer-events:none}"
            ".ringspin svg{width:30px;height:30px;display:block}"
            ".ringspin path{fill:#e8890c;opacity:.15;animation:ringfade 1s linear infinite}"
            "@keyframes ringfade{0%{opacity:1}100%{opacity:.15}}"
            "</style>"
            f'<div class="ringspin"><svg viewBox="0 0 100 100">{"".join(segs)}</svg></div>')


@contextmanager
def dot_spinner():
    """Show the small ring loader at the top while the block runs, then remove it."""
    holder = st.empty()
    holder.markdown(_spinner_html(), unsafe_allow_html=True)
    try:
        yield
    finally:
        holder.empty()


def main():
    st.set_page_config(page_title=TITLE, layout="wide")
    st.markdown(f"""<style>
    :root {{ --page-bg:{PAGE_BG}; }}
    html, body, #root, .stApp, .stApp > header, .stMain, .main, .block-container,
    html body [data-testid='stApp'], html body [data-testid='stAppViewContainer'], html body [data-testid='stHeader'],
    html body [data-testid='stToolbar'], html body [data-testid='stDecoration'], html body [data-testid='stMain'],
    html body [data-testid='stMainBlockContainer'], html body [data-testid='stBottom'], html body [data-testid='stBottomBlockContainer'],
    html body [data-testid='stAppViewBlockContainer'] {{
        background:{PAGE_BG} !important; background-color:{PAGE_BG} !important; background-image:none !important; }}
    /* layout wrappers around the card stay see-through so only the page color shows */
    html body [data-testid='stVerticalBlock'], html body [data-testid='stVerticalBlockBorderWrapper'],
    html body [data-testid='stHorizontalBlock'], html body [data-testid='stColumn'], html body [data-testid='stLayoutWrapper'],
    html body [data-testid='stElementContainer'], html body [data-testid='element-container'],
    html body [data-testid='stIFrame'], html body [data-testid='stCustomComponentV1'] {{
        background:transparent !important; background-image:none !important; border:0 !important; box-shadow:none !important; }}
    html body iframe {{ background:{PAGE_BG} !important; border:0 !important; border-radius:0 !important; box-shadow:none !important; color-scheme:dark; }}
    [class*='st-key-crref_'], [class*='st-key-crsel_'] {{ display:none !important; }}
    html body [data-testid='stMainBlockContainer'] {{ max-width:1500px !important; width:calc(100% - 3rem) !important;
        margin:3rem auto 2rem auto !important; padding:0 !important; }}
    html body [data-testid='stHeader'] {{ display:none !important; }}
    </style>""", unsafe_allow_html=True)

    clicked = [n for n, c in COUNTRIES.items() if st.button(c["code"], key=f"crref_{c['code']}")]
    # hidden buttons, both keyed by currency code (no spaces, so the CSS class is predictable)
    picked = [n for n, c in COUNTRIES.items() if st.button(c["code"], key=f"crsel_{c['code']}")]
    if picked or clicked:
        st.session_state[f"{INDICATOR}_country"] = (clicked or picked)[0]
    selected = st.session_state.get(f"{INDICATOR}_country") or next(iter(COUNTRIES))

    timer = st.empty()      # left empty during a scrape so the timer cannot restart the script halfway
    if AUTO_REFRESH_SECONDS and st_autorefresh is not None and not clicked:
        with timer:
            st_autorefresh(interval=AUTO_REFRESH_SECONDS * 1000, key="cr_autorefresh")

    # Only the selected country goes online (TradingView); the others show what is already in their files.
    datasets = {n: view(n, load(n)) for n in COUNTRIES if n != selected}
    tv_checked = st.session_state.setdefault(f"{INDICATOR}_tv_checked", set())
    reloaded = selected not in tv_checked
    if reloaded or is_due(selected):
        with dot_spinner():
            datasets[selected] = sync_country(selected, check_tv=reloaded)
        tv_checked.add(selected)
    else:
        datasets[selected] = view(selected, load(selected))

    if clicked:
        with dot_spinner():
            try:
                refresh_investing(clicked[0])
            except Exception as exc:
                st.error(f"Refresh failed: {type(exc).__name__}: {exc}")
        datasets[clicked[0]] = view(clicked[0], load(clicked[0]))
        for problem in datasets[clicked[0]]["errors"]:
            if not problem.startswith("TradingView"):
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
        "title": CARD_TITLE, "name": D["name"], "about": ABOUT, "labels": labels, "actuals": actuals,
        "forecasts": forecasts, "previous": prev, "src": D["src"][:n], "stages": D["stages"][:n], "flash": D["flash"],
        "unitText": D["unit"], "base": D["base"], "country": D["code"],
        "countries": [c["code"] for c in COUNTRIES.values()], "scrape": True, "backup": D["backup"],
        "latestRelease": D["latest"] or "N/A", "nextRelease": D["next"] or "N/A",
        "sourceLine": D["source"], "fetchedAt": D["scraped"],
        "defaultFrom": labels[max(0, len(labels) - DEFAULT_MONTHS)],
        "note": f"Values are read from {HISTORY_DIR.name}/{INDICATOR}_*.json.",
        "missingNote": (f"{len(missing)} period(s) have no actual yet" if missing else ""),
    }
    html = CARD.replace("__PAGE_BG__", PAGE_BG).replace("__PAYLOAD__", json.dumps(payload).replace("</", "<\\/"))
    # frame height; the card also resizes it to fit its content
    st.components.v1.html(html, height=480, scrolling=False)
    if D["errors"]:
        st.caption(" | ".join(D["errors"]))
    if missing:
        st.caption(f"{len(missing)} period(s) have no actual{' from TradingView' if D['tv'] else ''}; click the refresh icon to fill them from "
                   f"{D['backup']} (latest gap: {missing[-1]}).")


main()