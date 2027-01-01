"""Unemployment Rate dashboard with gap filling.

Each value (actual, forecast) is taken from the first source that has it:
    TradingView  ->  Investing.com  ->  FRED  ->  official statistics (ONS / DBnomics)
A browser opens ONLY when the refresh icon is clicked, for the selected country (Investing.com). Everything else is plain HTTP.

Run:      streamlit run unemployment_rate.py
Install:  pip install streamlit requests pandas beautifulsoup4 playwright streamlit-autorefresh
          playwright install chromium
"""
import io
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

try:
    from streamlit_autorefresh import st_autorefresh
except ImportError:
    st_autorefresh = None

TITLE = 'Unemployment Rate'
NAME = 'Unemployment Rate'
TARGET = None
ABOUT = 'Unemployment Rate. Gaps are filled value by value: TradingView, then Investing.com, then FRED.'
AUTO_REFRESH_SECONDS = 300    # page re-runs by itself
TV_EVERY = 300                # seconds between TradingView checks
OTHER_EVERY = 6 * 3600      # seconds between FRED / official checks
HISTORY_START = date(2020, 1, 1)


def find_history_dir():
    """Use the folder that already holds the CPI files, wherever this script sits in the project."""
    here = Path(__file__).resolve().parent
    name = "Labour Data History"
    places = [here / name, here.parent / name, *here.glob(f"*/{name}")]
    return next((d for d in places if any(d.glob("*.json"))), here / name)


HISTORY_DIR = find_history_dir()
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
PRIORITY = ["TradingView", "Investing.com", "FRED", "Official", "TradingView symbol", "RBNZ", "Saved history"]
INV = "https://www.investing.com/economic-calendar/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")

# Months the statistics office never published (no source can fill these).
NOT_PUBLISHED = {'USA': {'Oct 2025': 'not published by the BLS (US government shutdown)'}}

INDICATOR = 'unemployment_rate'

COUNTRIES = {'USA': {'code': 'USD', 'tvc': 'US', 'tv': [('unemployment rate', False)], 'inv': [('unemployment-rate-300', False)], 'fred': ('UNRATE', ('level', 1), False), 'off': None, 'flash': False}, 'Canada': {'code': 'CAD', 'tvc': 'CA', 'tv': [('unemployment rate', False)], 'inv': [('unemployment-rate-301', False)], 'fred': ('LRUNTTTTCAM156S', ('level', 1), False), 'off': None, 'flash': False}, 'Euro Area': {'code': 'EUR', 'tvc': 'EU', 'tv': [('unemployment rate', False)], 'inv': [('unemployment-rate-299', False)], 'fred': ('LRHUTTTTEZM156S', ('level', 1), False), 'off': None, 'flash': False}, 'United Kingdom': {'code': 'GBP', 'tvc': 'GB', 'tv': [('unemployment rate', False)], 'inv': [('unemployment-rate-297', False)], 'fred': ('LRHUTTTTGBM156S', ('level', 1), False), 'off': None, 'flash': False}, 'New Zealand': {'code': 'NZD', 'tvc': 'NZ', 'tv': [('unemployment rate', True)], 'inv': [('unemployment-rate-295', True)], 'fred': ('LRUNTTTTNZQ156S', ('level', 1), True), 'off': None, 'flash': False}, 'Australia': {'code': 'AUD', 'tvc': 'AU', 'tv': [('unemployment rate', False)], 'inv': [('unemployment-rate-302', False)], 'fred': ('LRUNTTTTAUM156S', ('level', 1), False), 'off': None, 'flash': False}, 'Japan': {'code': 'JPY', 'tvc': 'JP', 'tv': [('unemployment rate', False)], 'inv': [('unemployment-rate-298', False)], 'fred': ('LRHUTTTTJPM156S', ('level', 1), False), 'off': None, 'flash': False}, 'Switzerland': {'code': 'CHF', 'tvc': 'CH', 'tv': [('unemployment rate', False)], 'inv': [('unemployment-rate-sa-296', False)], 'fred': None, 'off': None, 'flash': False}}


def title_matches(title, wanted):
    if isinstance(wanted, str):
        return title == wanted
    include, exclude = wanted
    return all(w in title for w in include) and not any(w in title for w in exclude)


# ---------------------------------------------------------------- helpers
def label(y, m):
    return f"{MONTHS[m - 1]} {y}"


def ym(lab):
    m, y = lab.split()
    return int(y) * 12 + MONTHS.index(m)


def from_ym(i):
    return label(i // 12, i % 12 + 1)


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


def ref_label(text, released, quarterly):
    """Month a release describes. Quarterly figures are labelled by the quarter's last month."""
    text = str(text or "")
    if quarterly:
        q = re.search(r"\bQ([1-4])\b", text)
        if q:
            m = int(q.group(1)) * 3
        else:
            m = ((released.month - 1) // 3) * 3 or 12
        return label(released.year - 1 if m > released.month else released.year, m)
    hit = re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", text, re.I)
    if hit:
        m = MONTHS.index(hit.group(1).title()) + 1
    elif released.day >= 25:          # flash estimate released at the end of its own month
        m = released.month
    else:
        m = released.month - 1 or 12
    return label(released.year - 1 if m > released.month else released.year, m)


def stage_of(text, released):
    """Flash or Final: the wording decides, otherwise the release day (flash comes around month end)."""
    if re.search(r"\b(flash|prel|preliminary|adv|advance)\b", text, re.I):
        return "Flash"
    if re.search(r"\bfinal\b", text, re.I):
        return "Final"
    return "Flash" if released.day <= 8 or released.day >= 25 else "Final"


def source_key(source, stage):
    return f"{source} ({stage})" if stage else source


def put(rows, lab, actual, forecast):
    """Merge one reading; a blank never overwrites a number."""
    old = rows.get(lab, [None, None])
    rows[lab] = [actual if actual is not None else old[0], forecast if forecast is not None else old[1]]


def history_file(country, prefix=None):
    prefix = prefix or INDICATOR
    slug = re.sub(r"[^a-z0-9]+", "_", country.lower()).strip("_")
    return HISTORY_DIR / f"{prefix}_{slug}.json"


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def any_label(text):
    """'Jan 2025', 'January 2025', '2025-01' or '2025-01-01' -> 'Jan 2025'."""
    text = str(text).strip()
    iso = re.match(r"^(20\d{2})-(0[1-9]|1[0-2])(?:-\d{2})?(?:[T ].*)?$", text)
    if iso:
        return label(int(iso[1]), int(iso[2]))
    word = re.match(r"^([A-Za-z]{3,9})[ -](20\d{2})$", text)
    if word and word[1][:3].title() in MONTHS:
        return f"{word[1][:3].title()} {word[2]}"
    return None


def old_values(node, rows):
    """Pick month / actual / forecast out of a file written by an earlier version of the app."""
    def pick(d, *names):
        low = {str(k).lower(): v for k, v in d.items()}
        return next((low[n] for n in names if low.get(n) is not None), None)

    def add(lab, a, f):
        if lab and ym(lab) >= HISTORY_START.year * 12 and (num(a) is not None or num(f) is not None):
            put(rows, lab, num(a), num(f))

    if isinstance(node, list):
        for item in node:
            old_values(item, rows)
    elif isinstance(node, dict):
        labels, values = pick(node, "labels", "months"), pick(node, "values", "actuals", "actual")
        if isinstance(labels, list) and isinstance(values, list):
            fcs = pick(node, "forecasts", "forecast")
            fcs = fcs if isinstance(fcs, list) else []
            for i, (l, v) in enumerate(zip(labels, values)):
                add(any_label(l), v, fcs[i] if i < len(fcs) else None)
            return
        lab = any_label(pick(node, "month", "label", "period", "date") or "")
        if lab:
            add(lab, pick(node, "actual", "value", "cpi"), pick(node, "forecast"))
            return
        for key, v in node.items():
            lab = any_label(key)
            if not lab:
                old_values(v, rows)
            elif isinstance(v, dict):
                add(lab, pick(v, "actual", "value", "cpi"), pick(v, "forecast"))
            elif isinstance(v, list):
                add(lab, v[0] if v else None, v[1] if len(v) > 1 else None)
            else:
                add(lab, v, None)


def unmix(country, rec):
    """Readings saved before Flash and Final were kept apart become fallback only, and TradingView is re-read."""
    if COUNTRIES[country].get("flash"):
        for src in ("TradingView", "Investing.com"):
            if src in rec["sources"]:
                rec["sources"][f"{src} (unstaged)"] = rec["sources"].pop(src)
                if src == "TradingView":
                    rec["stamp"].pop("tv", None)
                    rec["stamp"].pop("tv_full", None)
    return rec


def load(country):
    return unmix(country, read_record(country))


def read_record(country):
    raw = read_json(history_file(country))
    sync = raw.get("sync") if isinstance(raw, dict) else None
    if isinstance(sync, dict) and sync.get("format") == "match-1":
        keep = {k: v for k, v in raw.items() if k not in ("country", "match", "sources", "sync")}
        return {"keep": keep, "sources": raw.get("sources", {}), "stamp": sync.get("stamp", {}),
                "errors": sync.get("errors", {}), "dates": sync.get("dates", {})}

    # First run on an existing file: keep its contents and read its values.
    rec = {"keep": {}, "sources": {}, "stamp": {}, "errors": {}, "dates": {}}
    if isinstance(raw, dict):
        rec["keep"] = {(f"original_{k}" if k in ("country", "match", "sources", "sync") else k): v
                       for k, v in raw.items()}
    elif raw is not None:
        rec["keep"] = {"original": raw}
    saved = {}
    old_values(raw, saved)
    if saved:
        rec["sources"]["Saved history"] = saved
    v2 = read_json(history_file(country, f"{INDICATOR}_v2"))      # files made by the last two versions
    if isinstance(v2, dict):
        rec["sources"].update(v2.get("data", {}))
        for key in ("stamp", "errors", "dates"):
            rec[key] = v2.get(key, {})
    return rec


def match_table(rec):
    """Month by month: what every source reports, which one the chart uses, and whether they agree."""
    rows, used = combine(rec)
    table = {}
    for lab in sorted(rows, key=ym):
        seen = {s: r[lab][0] for s, r in rec["sources"].items() if lab in r and r[lab][0] is not None}
        if not seen:
            continue
        stage = next((x for x in ("Flash", "Final") if used[lab].endswith(f"({x})")), None)
        other = {"Flash": "(Final)", "Final": "(Flash)", None: "(Flash)"}[stage]
        same = [v for s, v in seen.items() if not s.endswith(other)]   # a Flash may rightly differ from its Final
        spread = max(same) - min(same)
        status = "single source" if len(same) == 1 else "match" if spread <= 0.051 else "differ"
        table[lab] = {**seen, "used": rows[lab][0], "used_from": used[lab], "status": status}
        if stage:
            table[lab]["stage"] = stage
    return table


def save(country, rec):
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    path = history_file(country)
    backup = path.with_name(path.stem + ".backup.json")
    current = read_json(path)
    ours = isinstance(current, dict) and (current.get("sync") or {}).get("format") == "match-1"
    if path.exists() and not ours and not backup.exists():
        backup.write_bytes(path.read_bytes())               # untouched copy of your original file
    out = {**rec["keep"], "country": country, "match": match_table(rec), "sources": rec["sources"],
           "sync": {"format": "match-1", "stamp": rec["stamp"], "errors": rec["errors"], "dates": rec["dates"]}}
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(out, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    print("Saved", path)                                     # shows in the terminal


def fill(rows, used, sources, names):
    """Value by value: the first source in `names` that has a number supplies it."""
    for src in names:
        for lab, (a, f) in sources.get(src, {}).items():
            row = rows.setdefault(lab, [None, None])
            if row[0] is None and a is not None:
                row[0], used[lab] = a, src
            if row[1] is None:
                row[1] = f


def combine(rec):
    """TradingView, then Investing.com, then the rest. Where there are Flash and Final estimates, a released Final
    replaces the Flash completely; actual and forecast of the two estimates are never mixed."""
    sources = rec["sources"]
    final, flash = ({}, {}), ({}, {})
    for stage, (rows, used) in (("Final", final), ("Flash", flash)):
        fill(rows, used, sources, [source_key(s, stage) for s in PRIORITY[:2]])
    rows, used = final
    for lab, row in flash[0].items():
        cur = rows.get(lab)
        if cur is None or (cur[0] is None and row != [None, None]):
            rows[lab] = row
            used.pop(lab, None)
            if lab in flash[1]:
                used[lab] = flash[1][lab]
    fill(rows, used, sources, PRIORITY[:2] + [f"{s} (unstaged)" for s in PRIORITY[:2]] + PRIORITY[2:])
    return rows, used


def axis_months(cfg, rows):
    """Every month (or quarter) that SHOULD have a value, so gaps are visible and countable."""
    first = ym(label(HISTORY_START.year, HISTORY_START.month))
    today = date.today()
    now = today.year * 12 + today.month - 1
    have = [ym(l) for l, v in rows.items() if v != [None, None]]
    quarterly_only = all(q for _, q in cfg["tv"])
    mixed = any(q for _, q in cfg["tv"]) and not quarterly_only
    if quarterly_only:
        last = max(have + [now - 4])
        return [from_ym(i) for i in range(first, last + 1) if i % 3 == 2]
    last = max(have + [now - 2])
    if mixed:   # quarterly history until the monthly series begins
        monthly = [i for i in have if i % 3 != 2]
        start = min(monthly) if monthly else last + 1
        return [from_ym(i) for i in range(first, last + 1) if i % 3 == 2 or i >= start]
    return [from_ym(i) for i in range(first, last + 1)]


def missing_months(country, cfg, rows):
    """Past months with no actual (the newest, not-yet-released month is not counted)."""
    axis = axis_months(cfg, rows)
    released = [ym(l) for l in axis if rows.get(l, [None])[0] is not None]
    newest = max(released) if released else ym(axis[-1])
    return [l for l in axis
            if ym(l) <= newest and rows.get(l, [None])[0] is None and l not in NOT_PUBLISHED.get(country, {})]


# ---------------------------------------------------------------- TradingView
def fetch_tradingview(cfg, start):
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

    stages, latest, upcoming = {}, None, None
    events.sort(key=lambda e: str(e.get("date")))       # a later revision of the same estimate wins
    for wanted, quarterly in cfg["tv"]:
        for ev in events:
            title = str(ev.get("title") or ev.get("indicator") or "").lower()
            full, title = title, " ".join(re.sub(r"\b(flash|final|prel|adv)\b", " ", title).split())
            if not title_matches(title, wanted):
                continue
            released = date.fromisoformat(str(ev["date"])[:10])
            a, f = num(ev.get("actual")), num(ev.get("forecast"))
            lab = ref_label(ev.get("period"), released, quarterly)
            if ym(lab) >= HISTORY_START.year * 12:
                put(stages.setdefault(stage_of(full, released) if cfg.get("flash") else None, {}), lab, a, f)
            if a is not None:
                latest = max(latest or "", released.isoformat())
            elif released >= date.today():
                upcoming = min(upcoming or "9999", released.isoformat())
    return stages, latest, upcoming


# ---------------------------------------------------------------- FRED and official statistics
def yoy_from_index(points):
    """{(year, month): index} -> YoY %, matched by date so a hole never shifts the comparison."""
    out = {}
    for (y, m), v in points.items():
        prev = points.get((y - 1, m))
        if prev and y >= HISTORY_START.year:
            out[label(y, m)] = round((v / prev - 1) * 100, 2)
    return out


def as_rows(points, kind):
    if not points:
        return {}
    values = sorted(points.values())
    if kind == "index" and values[len(values) // 2] > 30:      # real index levels are ~100+
        yoy = yoy_from_index(points)
    else:
        yoy = {label(y, m): round(v, 2) for (y, m), v in points.items() if y >= HISTORY_START.year}
    return {k: [v, None] for k, v in yoy.items()}


def fetch_fred(cfg):
    if not cfg["fred"]:
        return {}
    series, kind, quarterly = cfg["fred"]
    r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", timeout=30,
                     params={"id": series, "cosd": "2018-12-01"})     # no API key needed
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    points = {}
    for d, v in zip(df.iloc[:, 0], pd.to_numeric(df.iloc[:, 1], errors="coerce")):
        if pd.notna(v):
            d = date.fromisoformat(str(d))
            points[(d.year, d.month + 2 if quarterly else d.month)] = float(v)
    return as_rows(points, kind)


def fetch_official(cfg):
    if not cfg["off"]:
        return {}
    series, quarterly = cfg["off"]
    points = {}
    if series == "ONS":
        r = requests.get("https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/d7g7/mm23/data",
                         headers={"User-Agent": UA}, timeout=25)
        r.raise_for_status()
        for item in r.json().get("months") or []:
            mon, val = str(item.get("month") or "")[:3].title(), num(item.get("value"))
            if mon in MONTHS and val is not None:
                points[(int(item["year"]), MONTHS.index(mon) + 1)] = val
        return as_rows(points, "rate")
    r = requests.get(f"https://api.db.nomics.world/v22/series/{series}", params={"observations": 1}, timeout=30)
    r.raise_for_status()
    docs = (r.json().get("series") or {}).get("docs") or []
    if not docs:
        raise ValueError("series not found on DBnomics")
    for p, v in zip(docs[0].get("period") or [], docs[0].get("value") or []):
        val = num(v)
        m = re.match(r"^(\d{4})-(\d{2})$", str(p))
        q = re.match(r"^(\d{4})-Q([1-4])$", str(p))
        if val is not None and m:
            points[(int(m[1]), int(m[2]))] = val
        elif val is not None and q:
            points[(int(q[1]), int(q[2]) * 3)] = val
    return as_rows(points, "rate" if series.startswith("Eurostat") else "index")


# ---------------------------------------------------------------- Investing.com (browser, click only)
def read_investing_rows(html, quarterly, found):
    """Parse 'Release date | Time | Actual | Forecast | Previous' tables into {release date: (month, actual, forecast)}."""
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
            lab = ref_label(bracket[1] if bracket else "", released, quarterly)
            found[released] = (lab, num(cells[act_i]), num(cells[fc_i]), stage_of(" ".join(cells), released))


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


def scrape_page(page, slug, quarterly, need_from):
    """Rows of one Investing.com event, expanded back to the month index `need_from`."""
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
        read_investing_rows(page.content(), quarterly, found)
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
        read_investing_rows("<table>" + str((data or {}).get("historyRows") or "") + "</table>", quarterly, found)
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
        read_investing_rows(page.content(), quarterly, found)
        if len(found) == before:
            break
    return found


def refresh_investing(countries):
    """Open ONE browser, scrape the chosen countries, save. Tries Chromium, Chrome, then Edge if blocked."""
    return  # Investing.com removed
    from playwright.sync_api import sync_playwright

    pending = list(countries)
    problems = {}
    with sync_playwright() as p:
        for browser_name, kwargs in (("chromium", {}), ("chrome", {"channel": "chrome"}), ("edge", {"channel": "msedge"})):
            if not pending:
                break
            try:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(HISTORY_DIR.parent / f"playwright_session_labour_{browser_name}"), headless=False,
                    args=["--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1600, "height": 900}, user_agent=UA, **kwargs)
            except Exception as exc:
                for c in pending:
                    problems.setdefault(c, f"{browser_name} could not start: {exc}"[:160])
                continue
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                for country in list(pending):
                    cfg, rec = COUNTRIES[country], load(country)
                    gaps = missing_months(country, cfg, combine(rec)[0])
                    names = [source_key("Investing.com", x) for x in (("Flash", "Final") if cfg.get("flash") else (None,))]
                    have = [n for n in names if rec["sources"].get(n)]
                    if not have:
                        need_from = HISTORY_START.year * 12            # first time: full history
                    else:
                        need_from = min([ym(g) for g in gaps] + [date.today().year * 12 + date.today().month - 4])
                    try:
                        scraped = {}
                        for slug, quarterly in cfg["inv"]:
                            found = scrape_page(page, slug, quarterly, need_from)
                            fresh = {}                                 # {stage: rows}
                            for released in sorted(found):             # newest release of a month wins
                                lab, a, f, stage = found[released]
                                if ym(lab) >= HISTORY_START.year * 12:
                                    put(fresh.setdefault(stage if cfg.get("flash") else None, {}), lab, a, f)
                            for stage, rows in fresh.items():
                                scraped.setdefault(source_key("Investing.com", stage), {}).update(rows)
                        for name, rows in scraped.items():
                            rec["sources"][name] = {**rec["sources"].get(name, {}), **rows}
                        rec["errors"].pop("Investing.com", None)
                        rec["stamp"]["investing_at"] = datetime.now().isoformat(timespec="minutes")
                        save(country, rec)
                        pending.remove(country)
                        problems.pop(country, None)
                    except Exception as exc:
                        problems[country] = f"{type(exc).__name__}: {exc}"[:160]
            finally:
                ctx.close()
    for country in pending:
        rec = load(country)
        rec["errors"]["Investing.com"] = problems.get(country, "failed")
        save(country, rec)


# ---------------------------------------------------------------- extra sources for series the calendar lacks
EXTRA = {"core_cpi": {"New Zealand": ("ECONOMICS:NZCIR", True, "sectoral factor"),
                      "Switzerland": ("ECONOMICS:CHCIR", False, None)},
         "ppi": {"New Zealand": (None, True, "ppi")}}.get(INDICATOR, {})
RBNZ_FILE = Path(__file__).resolve().parent / "nz-prices-m1-latest.xlsx"
RBNZ_PAGE = "https://www.rbnz.govt.nz/statistics/series/economic-indicators/prices"


def fetch_tv_symbol(symbol, quarterly):
    """History of a TradingView ECONOMICS symbol from the chart data socket."""
    import websocket                                     # pip install websocket-client

    def send(method, params):
        body = json.dumps({"m": method, "p": params}, separators=(",", ":"))
        ws.send(f"~m~{len(body)}~m~{body}")

    ws = websocket.create_connection("wss://data.tradingview.com/socket.io/websocket",
                                     origin="https://www.tradingview.com", timeout=15)
    rows, end = {}, time.time() + 20
    try:
        send("set_auth_token", ["unauthorized_user_token"])
        send("chart_create_session", ["cs_cpi", ""])
        send("resolve_symbol", ["cs_cpi", "sym", "=" + json.dumps({"symbol": symbol})])
        send("create_series", ["cs_cpi", "s1", "s1", "sym", "3M" if quarterly else "1M", 120, ""])
        done = False
        while not done and time.time() < end:
            for chunk in re.split(r"~m~\d+~m~", ws.recv()):
                if chunk.startswith("~h~"):
                    ws.send(f"~m~{len(chunk)}~m~{chunk}")
                    continue
                try:
                    msg = json.loads(chunk)
                except ValueError:
                    continue
                if msg.get("m") in ("symbol_error", "series_error", "critical_error"):
                    raise ValueError(f"TradingView has no data for {symbol}")
                if msg.get("m") in ("timescale_update", "du"):
                    for blk in msg["p"][1].values():
                        for bar in blk.get("s", []) if isinstance(blk, dict) else []:
                            d = datetime.utcfromtimestamp(bar["v"][0])
                            m = ((d.month - 1) // 3 + 1) * 3 if quarterly else d.month
                            if d.year >= HISTORY_START.year:
                                rows[label(d.year, m)] = [round(bar["v"][4], 2), None]
                done = done or msg.get("m") == "series_completed"
    finally:
        ws.close()
    return rows


def read_rbnz(kind):
    """Year-on-year series from the RBNZ Prices (M1) workbook: sectoral factor model, or PPI outputs."""
    for raw in pd.read_excel(RBNZ_FILE, sheet_name=None, header=None, engine="openpyxl").values():
        dates = [v if isinstance(v, datetime) else None for v in raw.iloc[:, 0]]
        first = next((i for i, d in enumerate(dates) if d), None)
        if first is None:
            continue
        for col in range(1, raw.shape[1]):
            head = " ".join(str(v) for v in raw.iloc[:first, col] if pd.notna(v)).lower()
            if kind == "ppi":
                ok = "ppi" in head and "output" in head and "input" not in head
            else:
                ok = kind in head and "tradable" not in head
            if ok and re.search(r"y/y|annual", head):
                values = pd.to_numeric(raw.iloc[:, col], errors="coerce")
                return {label(d.year, d.month): [round(float(v), 2), None]
                        for d, v in zip(dates, values) if d and pd.notna(v) and d.year >= HISTORY_START.year}
    raise ValueError("series not found in the RBNZ workbook")


def download_rbnz():
    """Opens a browser (refresh icon only) and saves the Prices M1 workbook."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            page = browser.new_context(accept_downloads=True).new_page()
            page.goto(RBNZ_PAGE, wait_until="commit", timeout=120000)
            link = page.get_by_role("link", name=re.compile(r"Prices\s*-?\s*M1\s*\(?1988", re.I)).first
            link.wait_for(timeout=90000)
            with page.expect_download(timeout=120000) as info:
                link.click()
            info.value.save_as(str(RBNZ_FILE))
        finally:
            browser.close()


def sync_extra(country, rec, now):
    symbol, quarterly, kind = EXTRA.get(country, (None, None, None))
    jobs = []
    if symbol and now - rec["stamp"].get("TradingView symbol", 0) >= OTHER_EVERY:
        jobs.append(("TradingView symbol", lambda: fetch_tv_symbol(symbol, quarterly)))
        rec["stamp"]["TradingView symbol"] = now
    if kind and RBNZ_FILE.exists():
        jobs.append(("RBNZ", lambda: read_rbnz(kind)))
    for source, job in jobs:
        try:
            rec["sources"][source] = job()
            rec["errors"].pop(source, None)
        except Exception as exc:
            rec["errors"][source] = f"{type(exc).__name__}: {exc}"[:160]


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

    for source, fetch in (("FRED", fetch_fred), ("Official", fetch_official)):
        # always checked, so every month can be compared across sources
        if now - rec["stamp"].get(source, 0) >= OTHER_EVERY:
            try:
                rec["sources"][source] = fetch(cfg)
                rec["errors"].pop(source, None)
            except Exception as exc:
                rec["errors"][source] = f"{type(exc).__name__}: {exc}"[:160]
            rec["stamp"][source] = now

    sync_extra(country, rec, now)
    save(country, rec)
    return view(country, rec)


def is_due(country):
    """True when opening this country would actually go online."""
    stamp, now = load(country)["stamp"], time.time()
    return (now - stamp.get("tv", 0) >= TV_EVERY
            or (EXTRA.get(country, (None,))[0] and now - stamp.get("TradingView symbol", 0) >= OTHER_EVERY)
            or any(now - stamp.get(s, 0) >= OTHER_EVERY for s in ("FRED", "Official")))


def view(country, rec):
    cfg = COUNTRIES[country]
    rows, used = combine(rec)
    axis = axis_months(cfg, rows)
    skipped = NOT_PUBLISHED.get(country, {})
    seen = {s.split(" (")[0] for s in used.values()}
    sources = [s for s in PRIORITY if s in seen]
    return {
        "src": [{"TradingView": "T", "TradingView symbol": "T", "Investing.com": "I", "FRED": "F", "Official": "O",
                 "RBNZ": "O"}.get(used.get(l, "").split(" (")[0], "") for l in axis],
        "country": country, "code": cfg["code"],
        "scrape": False or bool(EXTRA.get(country, (None, None, None))[2]), "labels": axis,
        "values": [rows.get(l, [None, None])[0] for l in axis],
        "forecasts": [rows.get(l, [None, None])[1] for l in axis],
        "latest": fmt_date(rec["dates"].get("latest")), "next": fmt_date(rec["dates"].get("next")),
        "source": " | ".join(sources),
        "missing": missing_months(country, cfg, rows),
        "notes": [f"{m}: {why}" for m, why in skipped.items() if m in axis and rows.get(m, [None])[0] is None],
        "errors": [f"{k}: {v}" for k, v in rec["errors"].items()],
        "scraped": rec["stamp"].get("investing_at", "").replace("T", " "),
    }


CARD_TITLE = 'Unemployment Rate'
CARD_BG = '#101010'
PAGE_BG = '#101010'   # one deep color for the whole page (top bar included); the card keeps CARD_BG

CARD = r"""
<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
  html, body.inf-body { background:__PAGE_BG__ !important; margin:0; padding:0; color:#e6e6e8;
      font-family:Roboto,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif; }
  html body.inf-body .inf-card { background:#101010 !important; padding:24px 32px 22px; border-radius:0; position:relative; box-sizing:border-box; }
  .top { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; }
  .ttl { font-size:22px; font-weight:400; color:#fff; letter-spacing:-.01em; }
  .ico { display:inline-block; position:relative; width:18px; height:18px; border-radius:50%; text-align:center; font-size:12px;
         line-height:18px; font-weight:700; margin-left:10px; color:#232428; vertical-align:middle; cursor:help; outline:none; }
  .i1 { background:#e5a11c; } .i2 { background:#ef5b66; }
  .tip { display:none; position:absolute; top:18px; left:-10px; width:340px; padding-top:8px; z-index:60;
         text-align:left; font-weight:400; font-size:12.5px; line-height:1.5; color:#e5e7eb; cursor:default; }
  .tipbox { background:#1f1f23; border:1px solid #47464d; border-radius:6px; padding:12px 14px; max-height:340px; overflow:auto;
            box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .ico:hover .tip, .ico:focus .tip, .ico:focus-within .tip { display:block; }
  .tipbox h4 { margin:0 0 6px; font-size:13.5px; font-weight:700; color:#fff; }
  .tipbox p { margin:0 0 8px; color:#d1d5db; }
  .tipbox table { width:100%; border-collapse:collapse; margin:2px 0 6px; }
  .tipbox td { padding:2px 0; vertical-align:top; } .tipbox td:first-child { color:#9ca3af; width:42%; padding-right:8px; }
  .tipbox .sw { display:inline-block; width:12px; height:10px; margin-right:6px; border-radius:2px; vertical-align:middle; }
  .tip.ex { width:430px; }
  .tip.ex .tipbox { background:#242124; border:0; border-radius:8px; padding:16px 18px; max-height:400px; font-size:14px; line-height:1.6; color:#fff; }
  .tip.ex .tipbox p { color:#fff; margin:0 0 14px; } .tip.ex .tipbox p:last-child { margin-bottom:0; }
  .tip.ex .tipbox p.srcnote { font-size:11.5px; color:#b9b7bb; }
  .tipbox .hl { color:#fff; font-weight:600; } .tipbox .up { color:#5db4ff; } .tipbox .dn { color:#ff8a93; }
  .pills { display:flex; gap:14px; align-items:stretch; }
  .pill { background:#4b4951; color:#e6e6e8; font-size:13px; padding:10px 14px; border-radius:4px; min-width:130px; }
  .pill b { font-weight:700; color:#fff; } .pill small { font-size:11px; color:#d1d5db; }
  .rwrap { position:relative; }
  button.pill { border:0; font-family:inherit; cursor:pointer; text-align:left; display:flex; justify-content:space-between; gap:12px; align-items:center; }
  button.pill:hover, button.pill.open { background:#57555d; } .caret { font-size:10px; color:#d1d5db; }
  .rp { display:none; position:absolute; right:0; top:calc(100% + 6px); width:290px; background:#1f1f23; border:1px solid #47464d;
        border-radius:6px; padding:14px; z-index:70; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .rp.open { display:block; }
  .rp label { display:block; font-size:11px; color:#9ca3af; margin:0 0 4px; text-transform:uppercase; letter-spacing:.04em; }
  .rp .row { display:flex; gap:10px; margin-bottom:12px; } .rp .row > div { flex:1; }
  .rp select { width:100%; background:#2e2d33; color:#fff; border:1px solid #55545c; border-radius:3px; padding:7px 6px; font-size:13px; font-family:inherit; }
  .presets { display:flex; flex-wrap:wrap; gap:6px; }
  .presets button { background:#2e2d33; color:#e5e7eb; border:1px solid #55545c; border-radius:12px; padding:4px 11px; font-size:12px; cursor:pointer; font-family:inherit; }
  .presets button:hover { background:#0088ff; border-color:#0088ff; color:#fff; }
  
  .fetchbtn { display:inline-block; width:18px; height:18px; border-radius:50%; border:0; padding:0; margin-left:10px;
              background:#3d3f45; color:#e6e6e8; font-size:13px; line-height:18px; text-align:center; cursor:pointer;
              vertical-align:middle; font-family:inherit; }
  .fetchbtn:hover { background:#0088ff; color:#fff; }
  .fetchbtn.spin { animation:fetchspin 1s linear infinite; background:#0088ff; color:#fff; }
  .fetchbtn.bad { background:#ef5b66; color:#232428; }
  @keyframes fetchspin { to { transform:rotate(360deg); } }
  .pill select{background:#4b4951;color:#fff;border:0;font:700 12px Roboto,sans-serif;cursor:pointer;outline:none}
  .pills{flex-wrap:wrap;justify-content:flex-end}

  .rel { text-align:right; font-size:11px; color:#9ca3af; line-height:1.5; white-space:nowrap; }
  .rel b { color:#e5e7eb; font-weight:600; }
  .src { text-align:right; font-size:10.5px; font-style:italic; color:#8e9099; margin:6px 0 2px; }
  .chart-container { position:relative; height:440px; width:100%; background:transparent; margin-top:4px; }
  .lgd { display:flex; gap:28px; align-items:center; margin:14px 0 0 4px; font-size:15px; color:#e6e6e8; }
  .lgd span { display:inline-flex; align-items:center; gap:8px; }
  .lgd .kb { width:40px; height:18px; background:#0189ff; display:inline-block; }
  .lgd .kl { width:40px; height:12px; display:inline-block; position:relative; }
  .lgd .kl:before { content:''; position:absolute; left:0; right:0; top:5px; height:2px; background:#ef5b66; }
  .lgd .kl:after { content:''; position:absolute; left:14px; top:0; width:12px; height:12px; border-radius:50%; background:#ef5b66; }
</style></head>
<body class="inf-body"><div class="inf-card">
  <div class="top">
    <div><span class="ttl" id="ttl"></span><span class="ico i1" tabindex="0" id="i1">i<div class="tip"><div class="tipbox" id="tip1"></div></div></span><span class="ico i2" tabindex="0" id="i2">?<div class="tip"><div class="tipbox" id="tip2"></div></div></span><button type="button" class="fetchbtn" id="fetchBtn">&#8635;</button></div>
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
 const BLUE = '#0189ff', RED = '#ef5b66';
 const $ = id => document.getElementById(id);
 const esc = x => String(x == null ? '' : x).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
 const SUFFIX = D.valueSuffix || '%', DECIMALS = (D.valueDecimals === undefined ? 1 : D.valueDecimals);
 const BAR_LABEL = D.barLabel || D.name;
 const LINE_LABEL = D.comparisonLabel || (D.name + ' Forecast');
 const BAR_LEGEND = D.barLegendLabel || 'actual';
 const LINE_LEGEND = D.lineLegendLabel || 'forecast (consensus)';
 const PERIOD_LABEL = D.periodLabel || 'month';
 const fmt = v => (v === null || v === undefined) ? '' : Number(v).toFixed(DECIMALS) + SUFFIX;
 const DOT_IMG = new Image(8, 8); DOT_IMG.width = 8; DOT_IMG.height = 8;   // same 8px footprint as the square 'actual' legend key
 DOT_IMG.onload = () => { try { chart.update('none'); } catch (e) {} };
 DOT_IMG.src = 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8" viewBox="0 0 8 8"><circle cx="4" cy="4" r="4" fill="#f7ab2e"/></svg>');
 const p2 = v => (v === null || v === undefined) ? '&ndash;' : Number(v).toFixed(DECIMALS) + SUFFIX;
 const srcName = c => c === 'I' ? 'Investing.com' : (c === 'T' ? 'TradingView' : (c === 'F' ? 'FRED' : (c === 'O' ? 'official statistics' : '')));
 const N = D.labels.length;
 let s = 0, e = N - 1;
 { const i = D.labels.indexOf(D.defaultFrom); s = i >= 0 ? i : Math.max(0, N - 21); }
 const view = { labels:[], actuals:[], forecasts:[], previous:[], src:[], many:false };

 $('ttl').textContent = D.title;
 $('lgd').innerHTML = '<span><i class="kb"></i>' + esc(BAR_LABEL) + '</span>' + (D.forecasts.some(v => v !== null && v !== undefined) ? '<span><i class="kl"></i>' + esc(LINE_LABEL) + '</span>' : '');
 (D.countries || []).forEach(c => $('ctry').add(new Option(c, c, false, c === D.country)));
 const parentBtn = k => window.parent.document.querySelector('.st-key-' + k + ' button');
 $('ctry').onchange = () => { const b = parentBtn('cpisel_' + $('ctry').value); if (b) b.click(); };
 if (D.relLabels) { $('lblL').textContent = D.relLabels[0]; $('lblN').textContent = D.relLabels[1]; }
 $('relL').textContent = D.latestRelease || 'N/A'; $('relN').textContent = D.nextRelease || 'N/A';
 $('src').textContent = (D.unitText || '').replace(/^./, c => c.toUpperCase());

 const barLabels = { id:'barLabels', afterDatasetsDraw(ch) {
     if (ch.$bm || view.many) return;
     const ctx = ch.ctx; ctx.save();
     ctx.fillStyle = '#fff'; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
     ch.getDatasetMeta(0).data.forEach((bar, i) => {
         const v = view.actuals[i]; if (v === null || v === undefined) return;
         ctx.font = '500 ' + Math.max(10, Math.min(17, bar.width * 0.28)) + 'px Roboto, sans-serif';
         const t = Number(Number(v).toFixed(DECIMALS)) + SUFFIX;
         ctx.fillText(t, bar.x, v >= 0 ? bar.y + 5 : bar.y - 20);
     }); ctx.restore(); } };

 const targetLabel = { id:'targetLabel', afterDatasetsDraw(ch) {
     if (!hasT) return;
     const ys = ch.scales.y, xs = ch.chartArea; const y = ys.getPixelForValue(D.target);
     if (y < xs.top || y > xs.bottom) return;
     const text = (D.targetLabel || 'Target Inflation Rate'), ctx = ch.ctx; ctx.save(); ctx.font = '15px Roboto, sans-serif';
     const w = ctx.measureText(text).width + 8;
     ctx.fillStyle = 'rgba(225,225,228,.92)'; ctx.fillRect(xs.left, y - 21, w, 20);
     ctx.fillStyle = '#1f1f23'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
     ctx.fillText(text, xs.left + 4, y - 11); ctx.restore(); } };

 const dsActual = { role: D.comparisonLabel ? '' : 'a', type:'bar', label:BAR_LABEL, data:[], backgroundColor:BLUE, borderWidth:0, order:2,
     barPercentage:0.82, categoryPercentage:1.0 };
 const dsForecast = { role: D.comparisonLabel ? '' : 'f', type:'line', label:LINE_LABEL, data:[], borderColor:RED, backgroundColor:RED,
     borderWidth:2, pointRadius:5, pointHoverRadius:6, pointBackgroundColor:RED, pointBorderWidth:0, tension:0, spanGaps:true, order:1 };
 const dsTarget = { type:'line', label:'Target', data:[], borderColor:'#ffffff',
     borderWidth:1, borderDash:[6,4], pointRadius:0, pointHoverRadius:4, pointHoverBackgroundColor:'#fff', order:0 };
 const hasF = D.forecasts.some(v => v !== null && v !== undefined);
 const hasT = D.target !== null && D.target !== undefined;
 const datasets = [dsActual].concat(hasF ? [dsForecast] : []).concat(hasT ? [dsTarget] : []);

 const chart = new Chart($('c'), {
   data:{ labels:[], datasets },
   options:{ responsive:true, maintainAspectRatio:false, animation:false,
     layout:{ padding:{ top:8, right:6 } },
     interaction:{ mode:'index', intersect:false },
     scales:{
       x:{ grid:{ display:false }, border:{ color:'#9a9aa0' },
           ticks:{ color:'#e6e6e8', font:{ size:13 }, autoSkip:true, maxRotation:0 } },
       y:{ beginAtZero:true, grid:{display:false}, border:{ display:false },
           ticks:{ color:'#e6e6e8', font:{ size:15 }, padding:10, callback:v => Number(v).toLocaleString(undefined, {maximumFractionDigits:DECIMALS}) + SUFFIX } }
     },
     plugins:{
       legend:{ display:false },
       tooltip:{ backgroundColor:'#ffffff', borderColor:'#d0d0d0', borderWidth:1, cornerRadius:2, padding:12,
           titleColor:'#333', titleFont:{ size:12, weight:'700' }, titleMarginBottom:10,
           bodyColor:'#333', bodyFont:{ size:11 }, bodySpacing:8, footerColor:'#333', footerFont:{ size:11, weight:'400' }, footerMarginTop:12,
           boxWidth:6, boxHeight:6, boxPadding:6, usePointStyle:false, caretSize:0,
           filter:i => i.dataset.label !== 'Target' && i.raw !== null && i.raw !== undefined,
           callbacks:{ title:i => view.labels[i[0].dataIndex],
                       label:c => c.dataset.label + ': ' + Number(c.raw).toFixed(2) + SUFFIX,
                       labelColor:c => ({ borderColor:c.dataset.borderColor || c.dataset.backgroundColor, backgroundColor:c.dataset.role === 'f' || c.dataset.type === 'line' ? RED : BLUE, borderWidth:0 }),
                       footer:() => hasT ? (D.targetLabel || 'Target Inflation Rate') + ': ' + (D.target / 100) : '' } }
     } },
   plugins:[barLabels, targetLabel]
 });

 function buildTips() {
   const n = view.labels.length;
   // ---------- "i": what the data is ----------
   $('tip1').innerHTML =
     '<h4>' + esc(D.title) + '</h4><p>' + esc(D.about) + '</p><table>' +
     '<tr><td>Unit</td><td>' + esc(D.unitText) + '</td></tr>' +
     (hasT ? '<tr><td>Target</td><td>' + D.target + '%' + (D.targetNote ? ' (' + esc(D.targetNote) + ')' : '') + '</td></tr>' : '') +
     '<tr><td>Latest release</td><td>' + esc(D.latestRelease) + '</td></tr>' +
     '<tr><td>Next release</td><td>' + esc(D.nextRelease) + '</td></tr>' +
     '<tr><td>' + (D.comparisonLabel ? esc(BAR_LABEL + ' / ' + LINE_LABEL) : 'Actual / Forecast / Previous') + '</td><td>' + esc(D.mainSource) + '</td></tr>' +
     (D.noGap ? '' : D.comparisonLabel
       ? '<tr><td>' + esc(D.gapLabel || 'FRED series') + '</td><td><span class="hl">' + esc(D.fredId) + '</span></td></tr>'
       : '<tr><td>Gap-fill</td><td>' + esc(D.gapLabel || 'FRED series') + ' <span class="hl">' + esc(D.fredId) + '</span>' +
         (D.nFred ? ' &mdash; used for ' + D.nFred + ' month' + (D.nFred === 1 ? '' : 's') + ' Investing.com did not have' : ' (no months needed it)') + '</td></tr>') +
     (D.comparisonLabel
       ? '<tr><td>' + esc(D.comparisonCountLabel || 'Comparison observations') + '</td><td>' + D.nForecast + ' of ' + N + ' observations</td></tr>'
       : '<tr><td>Forecasts</td><td>' + D.nForecast + ' of ' + N + ' months have an Investing.com forecast</td></tr>') +
     '<tr><td>Coverage</td><td>' + esc(D.labels[0]) + ' &ndash; ' + esc(D.labels[N - 1]) + ' (' + N + ' months)</td></tr>' +
     '<tr><td>Data refreshed</td><td>' + esc(D.fetchedAt || 'n/a') + '</td></tr></table>' +
     '<p style="margin:0;font-size:11.5px;color:#9ca3af">' + esc(D.note) + '</p>';
   if (D.explain && D.explain.length) {   // hardcoded per-indicator explanation: white text on Raisin Black
     let x = '';
     D.explain.forEach(b => { (b.p || []).concat(b.li || []).forEach(t => { x += '<p>' + esc(t) + '</p>'; }); });
     $('tip1').innerHTML = x; $('tip1').parentNode.classList.add('ex');
   }

   // ---------- "?": how to read it + live stats for the selected range ----------
   let li = -1; for (let i = n - 1; i >= 0; i--) if (view.actuals[i] !== null && view.actuals[i] !== undefined) { li = i; break; }
   let ni = -1; for (let i = 0; i < n; i++) if ((view.actuals[i] === null || view.actuals[i] === undefined) && view.forecasts[i] !== null && view.forecasts[i] !== undefined) { ni = i; break; }
   let h = '<h4>How to read this chart</h4><p>' +
     (D.comparisonLabel ? 'Bars = <b>' + esc(BAR_LEGEND) + '</b>, line = <b>' + esc(LINE_LEGEND) + '</b>. '
       : 'Blue bars = actual, red line = forecast (consensus). ') +
     (hasT ? '<span class="sw" style="background:#e5e7eb;height:2px"></span>Dashed = target. ' : '') +
     'Hover any ' + PERIOD_LABEL + ' to ' + (D.comparisonLabel ? 'compare both GDP estimates and the previous reading.' : 'see Actual, Forecast and Previous.') + '</p>';
   if (li >= 0) {
     const a = view.actuals[li], f = view.forecasts[li], pv = view.previous[li];
     let vs = '', dir = '';
     if (f !== null && f !== undefined) { const d = Math.round((a - f) * 100) / 100;
       vs = d > 0 ? '<span class="up">' + d.toFixed(2) + (SUFFIX === '%' ? ' pp' : SUFFIX) + ' above forecast</span>' : (d < 0 ? '<span class="dn">' + Math.abs(d).toFixed(2) + (SUFFIX === '%' ? ' pp' : SUFFIX) + ' below forecast</span>' : 'in line with forecast'); }
     if (pv !== null && pv !== undefined) { const d = Math.round((a - pv) * 100) / 100;
       dir = d > 0 ? '<span class="up">up ' + d.toFixed(2) + ' difference</span> from previous' : (d < 0 ? '<span class="dn">down ' + Math.abs(d).toFixed(2) + ' difference</span> from previous' : 'unchanged from previous'); }
     h += '<table><tr><td>Latest in range</td><td class="hl">' + esc(view.labels[li]) + ': ' + p2(a) + '</td></tr>' +
          '<tr><td>' + (D.comparisonLabel ? esc(LINE_LABEL) : 'Forecast') + '</td><td>' + p2(f) + (vs ? ' &mdash; ' + vs : '') + '</td></tr>' +
          '<tr><td>Previous</td><td>' + p2(pv) + (dir ? ' &mdash; ' + dir : '') + '</td></tr>';
   } else { h += '<table>'; }
   if (ni >= 0) h += '<tr><td>' + (D.comparisonLabel ? 'Next ' + esc(LINE_LABEL) : 'Next forecast') + '</td><td>' + esc(view.labels[ni]) + ': <span class="hl">' + p2(view.forecasts[ni]) + '</span></td></tr>';
   const vals = view.actuals.map((v, i) => [v, i]).filter(x => x[0] !== null && x[0] !== undefined);
   if (vals.length) {
     const avg = vals.reduce((t, x) => t + x[0], 0) / vals.length;
     const hi = vals.reduce((m, x) => x[0] > m[0] ? x : m), lo = vals.reduce((m, x) => x[0] < m[0] ? x : m);
     const above = hasT ? vals.filter(x => x[0] > D.target).length : 0;
     h += '<tr><td>Range average</td><td>' + p2(avg) + '</td></tr>' +
          '<tr><td>High</td><td>' + p2(hi[0]) + ' (' + esc(view.labels[hi[1]]) + ')</td></tr>' +
          '<tr><td>Low</td><td>' + p2(lo[0]) + ' (' + esc(view.labels[lo[1]]) + ')</td></tr>' +
          (hasT ? '<tr><td>Above target</td><td>' + above + ' of ' + vals.length + ' months</td></tr>' : '');
   }
   h += '</table><p style="margin:0;font-size:11.5px;color:#9ca3af">Stats cover the months currently selected in the date range.</p>';
   {  // automated summary: rebuilt from the chart data every time the card loads / refreshes
     const CN = { USD:'the United States', CAD:'Canada', EUR:'Euro Area', GBP:'the United Kingdom', NZD:'New Zealand', AUD:'Australia', JPY:'Japan', SWISS:'Switzerland' };
     const ctry = CN[D.country] || D.country || '';
     const nm = String(D.title).replace(/, ([^,]+)$/, ' ($1)');
     const A = D.actuals, F = D.forecasts, P = D.previous, LB = D.labels, has = v => v !== null && v !== undefined;
     const R = v => Number(Number(v).toFixed(DECIMALS));
     let k = -1; for (let i = A.length - 1; i >= 0; i--) if (has(A[i])) { k = i; break; }
     let out = '';
     if (k >= 0) {
       const pv = has(P[k]) ? P[k] : ((k > 0 && has(A[k - 1])) ? A[k - 1] : null);
       const pl = (k > 0 && has(A[k - 1])) ? ' in ' + LB[k - 1] : '';
       let t = 'The ' + nm + (ctry ? ' in ' + ctry : '') + ' ';
       if (pv === null) t += 'was ' + fmt(A[k]) + ' in ' + LB[k] + '.';
       else { const d = R(A[k]) - R(pv);
         t += d > 0 ? 'rose to ' + fmt(A[k]) + ' in ' + LB[k] + ' from ' + fmt(pv) + pl + '.'
            : d < 0 ? 'fell to ' + fmt(A[k]) + ' in ' + LB[k] + ' from ' + fmt(pv) + pl + '.'
            : 'was unchanged at ' + fmt(A[k]) + ' in ' + LB[k] + '.'; }
       if (has(F[k])) { const d = R(A[k]) - R(F[k]);
         t += ' That was ' + (d > 0 ? 'above' : d < 0 ? 'below' : 'in line with') + ' the market forecast of ' + fmt(F[k]) + '.'; }
       let nx = -1; for (let i = k + 1; i < A.length; i++) if (has(F[i]) && !has(A[i])) { nx = i; break; }
       if (nx >= 0) t += ' The next reading, for ' + LB[nx] + ', is forecast at ' + fmt(F[nx]) + '.';
       out += '<p>' + esc(t) + '</p>';
       const vs = []; A.forEach((v, i) => { if (has(v)) vs.push([v, i]); });
       const avg = vs.reduce((m, x) => m + x[0], 0) / vs.length;
       const hi = vs.reduce((m, x) => x[0] > m[0] ? x : m), lo = vs.reduce((m, x) => x[0] < m[0] ? x : m);
       let t2 = 'Over the ' + vs.length + ' ' + PERIOD_LABEL + 's of data on this chart (' + LB[vs[0][1]] + ' to ' + LB[k] + '), the ' + nm +
         ' averaged ' + fmt(avg) + ', reaching a high of ' + fmt(hi[0]) + ' in ' + LB[hi[1]] + ' and a low of ' + fmt(lo[0]) + ' in ' + LB[lo[1]] + '.';
       if (hasT) t2 += ' It was above the ' + D.target + '% target in ' + vs.filter(x => x[0] > D.target).length + ' of those ' + vs.length + ' ' + PERIOD_LABEL + 's.';
       out += '<p>' + esc(t2) + '</p>';
     } else out = '<p>No readings are available for this series yet.</p>';
     out += '<p class="srcnote">source: ' + esc(D.sourceLine || D.mainSource || '') + '</p>';
     $('tip2').innerHTML = out; $('tip2').parentNode.classList.add('ex');
   }
 }

 function apply() {
   view.labels = D.labels.slice(s, e + 1); view.actuals = D.actuals.slice(s, e + 1);
   view.forecasts = D.forecasts.slice(s, e + 1); view.previous = D.previous.slice(s, e + 1);
   view.src = D.src.slice(s, e + 1);
   const n = view.labels.length; view.many = n > 30;
   chart.data.labels = view.many ? view.labels : view.labels.map((l, i) => i % 2 ? ['', l] : l);
   dsActual.data = view.actuals; dsTarget.data = view.labels.map(() => D.target);
   if (hasF) { dsForecast.data = view.forecasts; dsForecast.pointRadius = view.many ? 3 : 5; dsForecast.pointHoverRadius = view.many ? 5 : 6; }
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
 if (!D.scrape) $('fetchBtn').style.display = 'none';
 $('fetchBtn').title = 'Fetch the latest ' + D.country + ' data';
 $('fetchBtn').onclick = () => { const b = parentBtn('cpiref_' + D.country); if (b) { $('fetchBtn').classList.add('spin'); b.click(); } };
</script></body></html>
"""

PERIOD = 'period'

def as_rows(points, kind):
    """FRED series -> the unit the calendar reports: level, monthly change, or YoY %."""
    if not points:
        return {}
    how, scale = kind
    if how == "yoy":
        return {k: [v, None] for k, v in yoy_from_index(points).items()}
    out = {}
    for (y, m), v in points.items():
        if how == "diff":
            prev = points.get((y, m - 1) if m > 1 else (y - 1, 12))
            if prev is None:
                continue
            v -= prev
        if y >= HISTORY_START.year:
            out[label(y, m)] = [round(v * scale, 2), None]
    return out

NOT_PUBLISHED = {}

NOT_PUBLISHED = {"USA": {"Oct 2025": "US government shutdown"}}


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
    [class*='st-key-cpiref_'], [class*='st-key-cpisel_'] {{ display:none !important; }}
    html body [data-testid='stMainBlockContainer'] {{ max-width:1500px !important; width:calc(100% - 3rem) !important;
        margin:3rem auto 1rem auto !important; padding:0 !important; }}
    html body [data-testid='stHeader'] {{ display:none !important; }}
    html body [data-testid='stMainBlockContainer'] [data-testid='stVerticalBlock'] {{ gap:0 !important; }}
    </style>""", unsafe_allow_html=True)

    clicked = [name for name, cfg in COUNTRIES.items() if st.button(cfg["code"], key=f"cpiref_{cfg['code']}")]

    picked = [name for name, cfg in COUNTRIES.items() if st.button(cfg["code"], key=f"cpisel_{cfg['code']}")]
    if picked or clicked:
        st.session_state[f"{INDICATOR}_country"] = (picked or clicked)[0]
    selected = st.session_state.get(f"{INDICATOR}_country", next(iter(COUNTRIES)))

    timer = st.empty()      # left empty during a scrape so the timer cannot restart the script halfway
    if AUTO_REFRESH_SECONDS and st_autorefresh is not None and not clicked:
        with timer:
            st_autorefresh(interval=AUTO_REFRESH_SECONDS * 1000, key="unemployment_rate_autorefresh")

    # Only the selected currency goes online; the others show what is already in their files.
    datasets = {name: view(name, load(name)) for name in COUNTRIES if name != selected}
    # A page reload starts a new session, so this set is empty again and TradingView is re-read.
    tv_checked = st.session_state.setdefault(f"{INDICATOR}_tv_checked", set())
    reloaded = selected not in tv_checked
    if reloaded or is_due(selected):
        with dot_spinner():
            datasets[selected] = sync_country(selected, check_tv=reloaded)
        tv_checked.add(selected)
    else:
        datasets[selected] = view(selected, load(selected))
    datasets = {name: datasets[name] for name in COUNTRIES}   # keep the dropdown order

    if clicked:
        with dot_spinner():
            try:
                if COUNTRIES[clicked[0]]["inv"]:
                    refresh_investing(clicked)
                else:
                    download_rbnz()
                    sync_country(clicked[0])
            except Exception as exc:
                st.error(f"Investing.com refresh failed: {type(exc).__name__}: {exc}")
        for name in clicked:
            datasets[name] = view(name, load(name))
            for problem in datasets[name]["errors"]:
                if problem.startswith("Investing.com"):
                    st.error(f"{name} - {problem}")

    D = datasets[selected]
    n = len(D["labels"])
    while n and D["values"][n - 1] is None and D["forecasts"][n - 1] is None:
        n -= 1
    labels = D["labels"][:n] or [label(date.today().year, date.today().month)]
    actuals, forecasts = D["values"][:n] or [None], D["forecasts"][:n] or [None]
    code = D["code"]
    payload = {
        "title": CARD_TITLE, "name": NAME, "about": ABOUT, "labels": labels, "actuals": actuals,
        "forecasts": forecasts, "previous": [None] + actuals[:-1], "src": D["src"][:n] or [""],
        "target": None, "valueSuffix": COUNTRIES[selected].get("suffix", '%'),
        "valueDecimals": COUNTRIES[selected].get("dec", 1), "periodLabel": PERIOD, "defaultFrom": "Jan 2025",
        "country": code, "countries": [c["code"] for c in COUNTRIES.values()], "scrape": D["scrape"],
        "latestRelease": D["latest"] or "N/A", "nextRelease": D["next"] or "N/A",
        "unitText": COUNTRIES[selected].get("unit", 'per cent'), "mainSource": D["source"] or "No data saved yet", "noGap": True,
        "sourceLine": D["source"], "nForecast": sum(v is not None for v in forecasts), "fetchedAt": D["scraped"],
        "note": "Values are read from the files in Labour Data History.",
    }
    st.components.v1.html(CARD.replace("__PAGE_BG__", PAGE_BG).replace("__PAYLOAD__", json.dumps(payload).replace("</", "<\\/")),
                          height=660, scrolling=False)


if __name__ in ("__main__", "inflation_page"):
    main()