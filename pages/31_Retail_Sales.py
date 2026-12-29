"""Retail Sales YoY dashboard with gap filling (Economic Growth).

Each value (actual, forecast) is taken from the first source that has it:
    Trading Economics -> TradingView -> Investing.com -> Statistics Canada / ABS -> history saved by an earlier version
A browser opens when a refresh icon is clicked, for the selected country:
    TE = Trading Economics (clicks 5Y, reads the calendar table)
    round arrow = the backup source:
        Investing.com        USA, Euro Area, UK, Japan, Switzerland, New Zealand (quarterly)
        Statistics Canada    Canada (table 20-10-0056, seasonally adjusted, YoY calculated from sales levels)
        ABS                  Australia (Household Spending YoY, series A130200588A)
TradingView is plain HTTP. Release dates (latest / next) and the "Previous" value come from Trading Economics.

Data files: one JSON per country, e.g. Economic Growth/retail_sales_yoy_usa.json

Run:      streamlit run Retail_Sales_YoY.py
Install:  pip install streamlit requests beautifulsoup4 playwright streamlit-autorefresh pandas openpyxl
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

TITLE = 'Retail Sales YoY'
NAME = 'Retail Sales'
CARD_TITLE = 'Retail Sales, Year on Year'
ABOUT = ('Change in retail sales compared with the same period a year earlier (Australia: household spending). Gaps are '
         'filled value by value: Trading Economics, then TradingView, then Investing.com (Canada: Statistics Canada, '
         'Australia: ABS).')
AUTO_REFRESH_SECONDS = 300    # page re-runs by itself
TV_EVERY = 300                # seconds between TradingView checks
HISTORY_START = date(2020, 1, 1)
DEFAULT_YEARS = 2             # years shown when the page opens


def find_history_dir():
    """Use the existing "Economic Growth" folder, wherever this script sits in the project."""
    here = Path(__file__).resolve().parent
    name = "Economic Growth"
    places = [here / name, here.parent / name, *here.glob(f"*/{name}"), *here.parent.glob(f"*/{name}")]
    return next((d for d in places if d.is_dir()), here.parent / name if here.name == "pages" else here / name)


HISTORY_DIR = find_history_dir()
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
PRIORITY = ["TradingView", "Trading Economics", "Investing.com", "StatCan", "ABS", "Saved history"]
STAGED = PRIORITY[:3]          # sources that keep Flash and Final estimates apart
INV = "https://www.investing.com/economic-calendar/"
TE = "https://tradingeconomics.com/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")

# Trading Economics page of each country (calendar table at the bottom of the page), and the series' name in it.
TE_SLUGS = {
    'USA': 'united-states/retail-sales-annual', 'Euro Area': 'euro-area/retail-sales-annual',
    'United Kingdom': 'united-kingdom/retail-sales-annual', 'Japan': 'japan/retail-sales-annual',
    'Canada': 'canada/retail-sales-annual', 'Australia': 'australia/household-spending',
    'New Zealand': 'new-zealand/retail-sales-annual', 'Switzerland': 'switzerland/retail-sales-annual',
}
YOY = r"^retail sales yoy( (flash|final|prel))?$"            # not MoM, ex autos / fuel or the BRC monitor
TE_EVENTS = {country: YOY for country in TE_SLUGS}
TE_EVENTS['Australia'] = r"^household spending yoy$"

INDICATOR = 'retail_sales_yoy'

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
    'USA': country('USD', 'US', 'retail-sales-1878', ['ex ', 'control']),
    'Euro Area': country('EUR', 'EU', 'retail-sales-936'),
    'United Kingdom': country('GBP', 'GB', 'retail-sales-731', ['ex fuel', 'ex-fuel', 'brc']),
    'Japan': country('JPY', 'JP', 'retail-sales-261', ['large']),
    'Canada': country('CAD', 'CA', None, ['ex auto', 'ex-auto', 'excl', 'core'], official='StatCan'),
    'Australia': country('AUD', 'AU', None, name='Household Spending YoY', include=['household spending', 'yoy'], official='ABS'),
    'New Zealand': country('NZD', 'NZ', 'retail-sales-quarterly-vs.-year-ago-1508', ['ex ', 'core'], name='Retail Sales YoY (quarterly)', by_release=True),
    'Switzerland': country('CHF', 'CH', 'retail-sales-259', ['real']),
}


def expected(country, i):
    """Should month index i have a reading? NZ is quarterly (released Feb, May, Aug, Nov)."""
    return country != 'New Zealand' or i % 12 + 1 in (2, 5, 8, 11)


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


def month_index(d):
    return d.year * 12 + d.month - 1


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


def source_key(source, stage):
    return f"{source} ({stage})" if stage else source


def put(rows, lab, actual, forecast):
    """Merge one reading; a blank never overwrites a number."""
    old = rows.get(lab, [None, None])
    rows[lab] = [actual if actual is not None else old[0], forecast if forecast is not None else old[1]]


def history_file(country):
    slug = re.sub(r"[^a-z0-9]+", "_", country.lower()).strip("_")
    return HISTORY_DIR / f"{INDICATOR}_{slug}.json"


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
            add(lab, pick(node, "actual", "value"), pick(node, "forecast"))
            return
        for key, v in node.items():
            lab = any_label(key)
            if not lab:
                old_values(v, rows)
            elif isinstance(v, dict):
                add(lab, pick(v, "actual", "value"), pick(v, "forecast"))
            elif isinstance(v, list):
                add(lab, v[0] if v else None, v[1] if len(v) > 1 else None)
            else:
                add(lab, v, None)


def load(country):
    raw = read_json(history_file(country))
    sync = raw.get("sync") if isinstance(raw, dict) else None
    if isinstance(sync, dict) and sync.get("format") == "rs-1":
        keep = {k: v for k, v in raw.items() if k not in ("country", "match", "sources", "sync")}
        return {"keep": keep, "sources": raw.get("sources", {}), "stamp": sync.get("stamp", {}),
                "errors": sync.get("errors", {}), "dates": sync.get("dates", {}), "prev": sync.get("prev", {}),
                "summary": sync.get("summary", "")}

    # First run on an existing file of another layout: keep its contents and read its values.
    rec = {"keep": {}, "sources": {}, "stamp": {}, "errors": {}, "dates": {}, "prev": {}, "summary": ""}
    if isinstance(raw, dict):
        rec["keep"] = {(f"original_{k}" if k in ("country", "match", "sources", "sync") else k): v
                       for k, v in raw.items()}
    elif raw is not None:
        rec["keep"] = {"original": raw}
    saved = {}
    old_values(raw, saved)
    if saved:
        rec["sources"]["Saved history"] = saved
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
    ours = isinstance(current, dict) and (current.get("sync") or {}).get("format") == "rs-1"
    if path.exists() and not ours and not backup.exists():
        backup.write_bytes(path.read_bytes())               # untouched copy of your original file
    out = {**rec["keep"], "country": country, "match": match_table(rec), "sources": rec["sources"],
           "sync": {"format": "rs-1", "stamp": rec["stamp"], "errors": rec["errors"], "dates": rec["dates"],
                    "prev": rec.get("prev", {}), "summary": rec.get("summary", "")}}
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
    """Trading Economics, then TradingView, then Investing.com, then the rest. Where there are Flash and Final
    estimates, a released Final replaces the Flash completely; actual and forecast of the two are never mixed."""
    sources = rec["sources"]
    final, flash = ({}, {}), ({}, {})
    for stage, (rows, used) in (("Final", final), ("Flash", flash)):
        fill(rows, used, sources, [source_key(s, stage) for s in STAGED])
    rows, used = final
    for lab, row in flash[0].items():
        cur = rows.get(lab)
        if cur is None or (cur[0] is None and row != [None, None]):
            rows[lab] = row
            used.pop(lab, None)
            if lab in flash[1]:
                used[lab] = flash[1][lab]
    fill(rows, used, sources, STAGED + [f"{s} (unstaged)" for s in STAGED] + PRIORITY[3:])
    # Trading Economics is authoritative: for every month it has an actual for, its actual and forecast (Consensus, else TEForecast) are used
    # as they are; other sources only fill months it does not cover.
    te_names = [source_key("Trading Economics", s) for s in ("Final", "Flash", None)]
    for lab in {l for n in te_names for l in sources.get(n, {})}:
        got = [(n, sources[n][lab]) for n in te_names if lab in sources.get(n, {})]
        hit = next(((n, r) for n, r in got if r[0] is not None), None)
        fc = next((r[1] for n, r in got if r[1] is not None), None)
        cur = rows.setdefault(lab, [None, None])
        if hit:
            rows[lab] = [hit[1][0], hit[1][1] if hit[1][1] is not None else (fc if fc is not None else cur[1])]
            used[lab] = hit[0]
        elif fc is not None:
            cur[1] = fc
    return rows, used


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


def refresh_investing(countries):
    """The round arrow. Canada / Australia download their official file; the others open ONE browser for
    Investing.com (Chromium, Chrome, then Edge if blocked), save."""
    return  # Investing.com removed
    official = [c for c in countries if COUNTRIES[c].get("official")]
    for country in official:
        refresh_official(country)
    countries = [c for c in countries if c not in official]
    if not countries:
        return
    if __import__("os").getenv("NO_BROWSER"):
        return
    from playwright.sync_api import sync_playwright

    pending = list(countries)
    problems = {}
    with sync_playwright() as p:
        for browser_name, kwargs in (("chromium", {}), ("chrome", {"channel": "chrome"}), ("edge", {"channel": "msedge"})):
            if not pending:
                break
            try:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(HISTORY_DIR.parent / f"playwright_session_retail_{browser_name}"), headless=False,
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
                    gaps = missing_months(combine(rec)[0], country)
                    names = [source_key("Investing.com", x) for x in (("Flash", "Final") if cfg.get("flash") else (None,))]
                    have = [n for n in names if rec["sources"].get(n)]
                    if not have:
                        need_from = HISTORY_START.year * 12            # first time: full history
                    else:
                        need_from = min([ym(g) for g in gaps] + [date.today().year * 12 + date.today().month - 4])
                    try:
                        scraped = {}
                        found = scrape_page(page, cfg, need_from)
                        fresh = {}                                     # {stage: rows}
                        for released in sorted(found):                 # oldest first, so the newest estimate wins
                            lab, a, f, stage = found[released]
                            if ym(lab) >= HISTORY_START.year * 12:
                                put(fresh.setdefault(stage, {}), lab, a, f)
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


# ---------------------------------------------------------------- official backups (Canada, Australia; click only)
STATCAN_ZIP = "https://www150.statcan.gc.ca/n1/tbl/csv/20100056-eng.zip"
ABS_PAGE = "https://www.abs.gov.au/statistics/economy/finance/monthly-household-spending-indicator/latest-release"


def fetch_statcan():
    """{month: [YoY %, None]} from seasonally adjusted total retail sales, Canada."""
    r = requests.get(STATCAN_ZIP, headers={"User-Agent": UA}, timeout=180)
    r.raise_for_status()
    levels = {}
    with zipfile.ZipFile(io.BytesIO(r.content)) as z, z.open("20100056.csv") as f:
        for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")):
            naics = next((v for k, v in row.items() if k.startswith("North American")), "").lower()
            if (row["GEO"] != "Canada" or not naics.startswith("retail trade [44-45]")
                    or row.get("Adjustments", "").lower() != "seasonally adjusted"
                    or row.get("Sales", "Total retail sales").lower() != "total retail sales"):
                continue
            value = num(row["VALUE"])
            if value:
                y, m = row["REF_DATE"].split("-")[:2]
                levels[int(y) * 12 + int(m) - 1] = value
    return {from_ym(i): [round((v / levels[i - 12] - 1) * 100, 1), None] for i, v in levels.items()
            if i - 12 in levels and i >= month_index(HISTORY_START)}


def download_abs():
    """The Table 1 workbook: plain request first, hidden browser if that is refused."""
    link = r"""href=["']([^"']*5682001[^"']*\.xlsx[^"']*)["']"""
    headers = {"User-Agent": UA, "Accept-Language": "en-AU,en;q=0.9"}
    try:
        page = requests.get(ABS_PAGE, headers=headers, timeout=30)
        page.raise_for_status()
        url = urljoin(ABS_PAGE, unescape(re.search(link, page.text, re.I)[1]))
        book = requests.get(url, headers=headers, timeout=90)
        book.raise_for_status()
        if book.content[:2] == b"PK":
            return book.content
    except Exception:
        pass
    if __import__("os").getenv("NO_BROWSER"):
        return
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
    """{month: [YoY %, None]} from series A130200588A on sheet Data1."""
    import pandas as pd

    raw = pd.read_excel(io.BytesIO(content or download_abs()), sheet_name="Data1", header=None)
    id_row = next(r for r in range(len(raw)) if str(raw.iat[r, 0]).strip().lower() == "series id")
    col = next(c for c in range(1, raw.shape[1]) if str(raw.iat[id_row, c]).strip() == "A130200588A")
    rows = {}
    for r in range(id_row + 1, len(raw)):
        day = pd.to_datetime(raw.iat[r, 0], errors="coerce")
        value = pd.to_numeric(raw.iat[r, col], errors="coerce")
        if not pd.isna(day) and not pd.isna(value) and day.date() >= HISTORY_START:
            rows[label(day.year, day.month)] = [round(float(value), 2), None]
    return rows


def refresh_official(country):
    name, rec = COUNTRIES[country]["official"], load(country)
    try:
        rows = fetch_statcan() if name == "StatCan" else fetch_abs()
        if not rows:
            raise RuntimeError("no matching rows in the download")
        rec["sources"][name] = rows
        rec["errors"].pop(name, None)
    except Exception as exc:
        rec["errors"][name] = f"{type(exc).__name__}: {exc}"[:160]
    save(country, rec)


# ---------------------------------------------------------------- Trading Economics (browser, click only)
PERIOD_CELL = re.compile(r"\s*(Q[1-4]|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s*", re.I)


def read_te_rows(html, found, country):
    """Parse the calendar table: Calendar | GMT | Reference | Actual | Previous | Consensus | TEForecast.
    found[(release date, month label)] = (actual, previous, forecast); Consensus wins, TEForecast is the fallback."""
    cfg, event = COUNTRIES[country], re.compile(TE_EVENTS[country], re.I)
    for table in BeautifulSoup(html or "", "html.parser").find_all("table"):
        heads = []
        for tr in table.find_all("tr"):
            hs = [c.get_text(" ", strip=True).lower().replace(" ", "") for c in tr.find_all(["th", "td"], recursive=False)]
            if "reference" in hs and "actual" in hs and "calendar" in hs:
                heads = hs
                break
        if not heads:
            continue
        col = {n: heads.index(n) for n in ("calendar", "reference", "actual", "previous", "consensus") if n in heads}
        tef = next((i for i, h in enumerate(heads) if h in ("teforecast", "tforecast")), None)
        if tef is not None:
            col["teforecast"] = tef
        off = {n: i - col["reference"] for n, i in col.items()}      # distance of each column from "Reference"
        for tr in table.find_all("tr"):
            cells = [c.get_text(" ", strip=True).replace("\u2212", "-") for c in tr.find_all(["td", "th"], recursive=False)]
            d = next((re.search(r"(20\d{2})-(\d{2})-(\d{2})", c) for c in cells if re.search(r"20\d{2}-\d{2}-\d{2}", c)), None)
            if not d or not any(event.search(c) for c in cells):
                continue
            # Rows can carry extra cells, so the numbers are read relative to the month ("Nov") or quarter ("Q3") cell, not by header position.
            ri = next((i for i, c in enumerate(cells) if PERIOD_CELL.fullmatch(c)), None)
            if ri is None:
                ri = col["reference"]
                if ri >= len(cells):
                    continue

            def cell(name):
                i = ri + off[name] if name in off else -1
                text = cells[i] if 0 <= i < len(cells) else ""
                return None if PERIOD_CELL.fullmatch(text) else num(text)

            released = date(int(d[1]), int(d[2]), int(d[3]))
            lab = ref_label(cells[ri] if ri < len(cells) else "", released, cfg)
            forecast = cell("consensus")                      # Consensus first, TEForecast only when Consensus is blank
            if forecast is None:
                forecast = cell("teforecast")
            found[(released, lab)] = (cell("actual"), cell("previous"), forecast)


def read_te_summary(html):
    """The description paragraph of the Summary tab, kept exactly as written, with its trailing
    'source: ...'."""
    soup = BeautifulSoup(html or "", "html.parser")
    topic = re.compile(r"\b(retail|household spending|sales)\b", re.I)
    verb = re.compile(r"\b(rose|fell|increased|decreased|expanded|contracted|climbed|dropped|slipped|eased|improved|"
                      r"declined|grew|stagnated|unchanged|shrank|jumped|edged|confirmed|revised)\b", re.I)
    node = soup.find(id="description")
    candidates = ([node] if node else []) + soup.find_all(["p", "div"])
    for el in candidates:
        if el is not node and el.find(["p", "div", "table"]):      # innermost text blocks only
            continue
        t = " ".join(el.get_text(" ", strip=True).split())
        t = re.sub(r"\s+([%.,;:])", r"\1", t)
        if not (80 <= len(t) <= 2500 and topic.search(t) and verb.search(t)):
            continue
        if el is node or re.search(r"source:", t, re.I):
            return t
    return ""


def expand_te_calendar(page, found, country):
    """Press the "+" under the calendar table until no older releases appear."""
    stale = 0
    for _ in range(30):
        before = len(found)
        clicked = False
        for btn in page.locator('button:text-is("+")').all():
            try:
                btn.scroll_into_view_if_needed(timeout=2000)
                btn.click(timeout=2500)
                clicked = True
            except Exception:
                continue
        if not clicked:
            break
        page.wait_for_timeout(1200)
        read_te_rows(page.content(), found, country)
        stale = stale + 1 if len(found) == before else 0
        if stale >= 2 or min(r for r, _ in found) <= HISTORY_START:
            break


def scrape_te_page(page, country):
    nav = page.goto(TE + TE_SLUGS[country], timeout=60000, wait_until="domcontentloaded")
    status = nav.status if nav else None
    for attempt in range(5):                                   # 403 / 429 / Cloudflare check usually clears
        if status not in (403, 429) and "just a moment" not in page.title().lower():
            break
        page.wait_for_timeout(1500 + attempt * 1500)
        nav = page.reload(timeout=60000, wait_until="domcontentloaded")
        status = nav.status if nav else None
    if status in (403, 429):
        raise RuntimeError(f"blocked (HTTP {status})")
    found = {}
    for _ in range(30):
        read_te_rows(page.content(), found, country)
        if found:
            break
        page.wait_for_timeout(700)
    if not found:
        raise RuntimeError("no calendar rows for this series on the page")
    summary = read_te_summary(page.content())
    clear_overlays(page)
    try:
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    except Exception:
        pass
    expand_te_calendar(page, found, country)
    for btn in page.get_by_text(re.compile(r"^\s*(5Y|5 years?)\s*$", re.I)).all():   # the 5-year range
        try:
            btn.click(timeout=3000)
            page.wait_for_timeout(1500)
            read_te_rows(page.content(), found, country)
        except Exception:
            pass
    expand_te_calendar(page, found, country)
    return found, summary or read_te_summary(page.content())


def te_rows(found, flash):
    """-> ({stage: {label: [actual, forecast]}}, {label: previous}, latest release, next release).
    With Flash + Final: of two releases for one month the older is the Flash and the newer the Final; a month with a
    single release is a Flash only when it came out inside its own month (15th-28th)."""
    by_label = {}
    for (released, lab), vals in sorted(found.items()):
        by_label.setdefault(lab, []).append((released, vals))
    stages, prev, has_actual = {}, {}, {}
    latest = upcoming = None
    today = date.today()
    for lab, items in by_label.items():
        for i, (released, (a, p, f)) in enumerate(items):
            if a is not None and released <= today:
                latest = max(latest or "", released.isoformat())
            elif a is None and released >= today:
                upcoming = min(upcoming or "9999", released.isoformat())
            if ym(lab) < month_index(HISTORY_START):
                continue
            if not flash:
                stage = None
            elif len(items) > 1:
                stage = "Flash" if i == 0 else "Final"
            else:
                stage = "Flash" if (ym(lab) == month_index(released) and 15 <= released.day <= 28) else "Final"
            put(stages.setdefault(stage, {}), lab, a, f)
            if p is not None and (a is not None or not has_actual.get(lab)):
                prev[lab], has_actual[lab] = p, a is not None
    return stages, prev, latest, upcoming


def refresh_tradingeconomics(countries):
    """Open ONE browser, read the Trading Economics calendar for the chosen countries, save. Chromium, Chrome, Edge."""
    if __import__("os").getenv("NO_BROWSER"):
        return
    from playwright.sync_api import sync_playwright

    pending, problems = list(countries), {}
    with sync_playwright() as p:
        for browser_name, kwargs in (("chromium", {}), ("chrome", {"channel": "chrome"}), ("edge", {"channel": "msedge"})):
            if not pending:
                break
            try:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(HISTORY_DIR.parent / f"playwright_session_te_{browser_name}"), headless=False,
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
                    try:
                        found, summary = scrape_te_page(page, country)
                        stages, prev, latest, upcoming = te_rows(found, cfg.get("flash"))
                        for k in [k for k in rec["sources"] if k.startswith("Trading Economics")]:
                            del rec["sources"][k]                      # drop earlier readings, then store the fresh ones
                        rec["prev"] = {}
                        for stage, rows in stages.items():
                            saved = rec["sources"].setdefault(source_key("Trading Economics", stage), {})
                            for lab, (a, f) in rows.items():
                                put(saved, lab, a, f)
                        rec.setdefault("prev", {}).update(prev)
                        rec["summary"] = summary or rec.get("summary", "")
                        rec["dates"]["te_latest"], rec["dates"]["te_next"] = latest, upcoming
                        rec["errors"].pop("Trading Economics", None)
                        rec["stamp"]["te_at"] = datetime.now().isoformat(timespec="minutes")
                        save(country, rec)
                        pending.remove(country)
                        problems.pop(country, None)
                    except Exception as exc:
                        problems[country] = f"{type(exc).__name__}: {exc}"[:160]
            finally:
                ctx.close()
    for country in pending:
        rec = load(country)
        rec["errors"]["Trading Economics"] = problems.get(country, "failed")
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
    rows, used = combine(rec)
    axis = axis_months(rows, country)
    seen = {s.split(" (")[0] for s in used.values()}
    sources = [s for s in PRIORITY if s in seen]
    d = rec["dates"]
    latest = d.get("te_latest") or d.get("latest")                 # Trading Economics release dates first
    nxt = d.get("te_next") if (d.get("te_next") or "") >= date.today().isoformat() else d.get("next")
    letters = {"Trading Economics": "E", "TradingView": "T", "TradingView symbol": "T", "Investing.com": "I", "StatCan": "S", "ABS": "A"}
    return {
        "src": [letters.get(used.get(l, "").split(" (")[0], "") for l in axis],
        "country": country, "code": cfg["code"],
        "scrape": True, "backup": cfg.get("official", "Investing.com"), "scrape_te": country in TE_SLUGS, "labels": axis,
        "values": [rows.get(l, [None, None])[0] for l in axis],
        "forecasts": [rows.get(l, [None, None])[1] for l in axis],
        "prev": rec.get("prev", {}), "summary": rec.get("summary", ""),
        "latest": fmt_date(latest), "next": fmt_date(nxt),
        "source": " | ".join(sources),
        "missing": missing_months(rows, country),
        "errors": [f"{k}: {v}" for k, v in rec["errors"].items()],
        "scraped": max(rec["stamp"].get("investing_at", ""), rec["stamp"].get("te_at", "")).replace("T", " "),
    }


CARD_BG = '#151517'
PAGE_BG = '#000000'   # one deep color for the whole page (top bar included); the card keeps CARD_BG

CARD = r"""
<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
  html, body.inf-body { background:__PAGE_BG__ !important; margin:0; padding:0; color:#e4e4ea;
      font-family:Roboto,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif; }
  html body.inf-body .inf-card { background:#151517 !important; padding:14px 16px 16px; border-radius:8px; position:relative; box-sizing:border-box; }
  .top { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; padding-bottom:10px; border-bottom:1px solid #222228; }
  .ttl { font-size:20px; font-weight:700; color:#fff; letter-spacing:.2px; }
  .ico { display:inline-block; position:relative; width:18px; height:18px; border-radius:50%; text-align:center; font-size:12px;
         line-height:18px; font-weight:700; margin-left:10px; color:#232428; vertical-align:middle; cursor:help; outline:none; }
  .i1 { background:#e5a11c; } .i2 { background:#f8605f; }
  .tip { display:none; position:absolute; top:18px; left:-10px; width:340px; padding-top:8px; z-index:60;
         text-align:left; font-weight:400; font-size:12.5px; line-height:1.5; color:#e5e7eb; cursor:default; }
  .tipbox { background:#18181c; border:1px solid #34343c; border-radius:6px; padding:12px 14px; max-height:340px; overflow:auto; color-scheme:dark; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .ico:hover .tip, .ico:focus .tip, .ico:focus-within .tip { display:block; }
  .tipbox h4 { margin:0 0 6px; font-size:13.5px; font-weight:700; color:#fff; }
  .tipbox p { margin:0 0 8px; color:#d1d5db; }
  .tipbox table { width:100%; border-collapse:collapse; margin:2px 0 6px; }
  .tipbox td { padding:2px 0; vertical-align:top; } .tipbox td:first-child { color:#9ca3af; width:42%; padding-right:8px; }
  .tipbox .sw { display:inline-block; width:12px; height:10px; margin-right:6px; border-radius:2px; vertical-align:middle; }
  .tip.ex { width:430px; }
  .tip.ex .tipbox { background:#18181c; border:1px solid #34343c; border-radius:6px; padding:14px 16px; max-height:380px; font-size:13px; line-height:1.6; color:#fff; }
  .tip.ex .tipbox p { color:#fff; margin:0 0 14px; } .tip.ex .tipbox p:last-child { margin-bottom:0; }
  .tip.ex .tipbox p.srcnote { font-size:11.5px; color:#b9b7bb; }
  .tip.ex .tipbox p.tesum { margin:0; text-align:justify; }
  .tipbox .srcin { font-size:11.5px; color:#b9b7bb; font-weight:400; }
  .tipbox .hl { color:#fff; font-weight:600; } .tipbox .up { color:#6f9bff; } .tipbox .dn { color:#ff6b6b; }
  .pills { display:flex; gap:8px; align-items:center; }
  .pill { background:#222227; color:#e5e7eb; font-size:11.5px; height:30px; box-sizing:border-box; padding:0 10px; border:1px solid #34343c; border-radius:4px; min-width:130px; display:flex; align-items:center; gap:6px; }
  .pill b { font-weight:700; color:#fff; } .pill small { font-size:11.5px; color:#d1d5db; }
  .rwrap { position:relative; }
  button.pill { font-family:inherit; cursor:pointer; text-align:left; display:flex; justify-content:space-between; gap:12px; align-items:center; }
  button.pill:hover, button.pill.open { background:#2f2f37; } .caret { font-size:10px; color:#d1d5db; }
  .rp { display:none; position:absolute; right:0; top:calc(100% + 6px); width:290px; background:#18181c; border:1px solid #34343c;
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
  .fetchbtn.bad { background:#f8605f; color:#232428; }
  .fetchbtn.te { font-size:8px; font-weight:700; letter-spacing:-.3px; margin-left:6px; }
  @keyframes fetchspin { to { transform:rotate(360deg); } }
  .pill select{color-scheme:dark;background:#222227;color:#fff;border:0;font:600 11.5px Roboto,sans-serif;cursor:pointer;outline:none}
  .pills{flex-wrap:wrap;justify-content:flex-end}

  .rel { text-align:right; font-size:11px; color:#9ca3af; line-height:1.5; white-space:nowrap; }
  .rel b { color:#e5e7eb; font-weight:600; }
  .src { text-align:right; font-size:10.5px; font-style:italic; color:#8e9099; margin:6px 0 2px; }
  .chart-container { position:relative; height:420px; width:100%; background:transparent; margin-top:4px; }
  .lgd { display:flex; gap:24px; align-items:center; margin:8px 0 4px 4px; font-size:12px; color:#e6e6e8; }
  .lgd span { display:inline-flex; align-items:center; gap:8px; }
  .lgd .kb { width:12px; height:12px; border-radius:1px; background:#3d4ccc; display:inline-block; }
  .lgd .kl { width:40px; height:12px; display:inline-block; position:relative; }
  .lgd .kl:before { content:''; position:absolute; left:0; right:0; top:5px; height:2px; background:#f8605f; }
  .lgd .kl:after { content:''; position:absolute; left:14px; top:0; width:12px; height:12px; border-radius:50%; background:#f8605f; }
</style></head>
<body class="inf-body"><div class="inf-card">
  <div class="top">
    <div><span class="ttl" id="ttl"></span><span class="ico i1" tabindex="0" id="i1">i<div class="tip"><div class="tipbox" id="tip1"></div></div></span><span class="ico i2" tabindex="0" id="i2">?<div class="tip"><div class="tipbox" id="tip2"></div></div></span><button type="button" class="fetchbtn" id="fetchBtn">&#8635;</button><button type="button" class="fetchbtn te" id="teBtn">TE</button></div>
    <div class="pills"><div class="rel">Latest Release: <b id="relL"></b><br>Next Release: <b id="relN"></b></div><div class="pill"><small>Country:</small> <select id="ctry"></select></div>
      <div class="rwrap">
        <button class="pill" id="rangeBtn" type="button"><span id="rangeTxt"></span><span class="caret">&#9660;</span></button>
        <div class="rp" id="rp">
          <div class="row"><div><label for="selFrom">From</label><select id="selFrom"></select></div>
                           <div><label for="selTo">To</label><select id="selTo"></select></div></div>
          <label>Quick ranges</label>
          <div class="presets" id="presets">
            <button type="button" data-y="1">1Y</button><button type="button" data-y="2">2Y</button>
            <button type="button" data-y="3">3Y</button><button type="button" data-y="5">5Y</button>
            <button type="button" data-y="0">All since 2020</button></div>
        </div>
      </div></div>
  </div>
  <div class="src" id="src"></div>
  <div class="lgd" id="lgd"></div>
  <div class="chart-container"><canvas id="c"></canvas></div>
</div>
<script>
 const D = __PAYLOAD__;
 const BLUE = '#3d4ccc', RED = '#f8605f';
 const $ = id => document.getElementById(id);
 const esc = x => String(x == null ? '' : x).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
 const SUFFIX = D.valueSuffix ?? '%', DECIMALS = (D.valueDecimals === undefined ? 1 : D.valueDecimals);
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
 const srcName = c => c === 'E' ? 'Trading Economics' : (c === 'I' ? 'Investing.com' : (c === 'T' ? 'TradingView' : (c === 'S' ? 'Statistics Canada' : (c === 'A' ? 'ABS' : ''))));
 const N = D.labels.length;
 let s = 0, e = N - 1;
 { const i = D.labels.indexOf(D.defaultFrom); s = i >= 0 ? i : Math.max(0, N - 12); }
 const view = { labels:[], actuals:[], forecasts:[], previous:[], src:[], many:false };

 $('ttl').textContent = D.title;
 $('lgd').innerHTML = '<span><i class="kb"></i>' + esc(BAR_LABEL) + '</span>' + (D.forecasts.some(v => v !== null && v !== undefined) ? '<span><i class="kl"></i>' + esc(LINE_LABEL) + '</span>' : '');
 (D.countries || []).forEach(c => $('ctry').add(new Option(c, c, false, c === D.country)));
 const parentBtn = k => window.parent.document.querySelector('.st-key-' + k + ' button');
 $('ctry').onchange = () => { const b = parentBtn('rssel_' + $('ctry').value); if (b) b.click(); };
 if (D.relLabels) { $('lblL').textContent = D.relLabels[0]; $('lblN').textContent = D.relLabels[1]; }
 $('relL').textContent = D.latestRelease || 'N/A'; $('relN').textContent = D.nextRelease || 'N/A';
 $('src').textContent = (D.unitText || '').replace(/^./, c => c.toUpperCase());

 // value labels sit on the end of each bar (above a positive bar, below a negative one), moved clear of the forecast dot
 const barLabels = { id:'barLabels', afterDatasetsDraw(ch) {
     if (ch.$bm || view.many) return;
     const ctx = ch.ctx; ctx.save();
     ctx.fillStyle = '#fff'; ctx.textAlign = 'center';
     ch.getDatasetMeta(0).data.forEach((bar, i) => {
         const v = view.actuals[i]; if (v === null || v === undefined) return;
         const f = view.forecasts[i], up = v >= 0;
         ctx.textBaseline = up ? 'bottom' : 'top';
         let y = up ? bar.y - 4 : bar.y + 4;
         if (f !== null && f !== undefined) {
             const fy = ch.scales.y.getPixelForValue(f);
             if (up) { if (fy - 7 < y && fy > y - 20) y = fy - 7; }
             else { if (fy + 7 > y && fy < y + 20) y = fy + 7; }
         }
         ctx.font = '600 ' + Math.max(10, Math.min(12, bar.width * 0.3)) + 'px Roboto, sans-serif';
         const t = Number(Number(v).toFixed(DECIMALS)) + SUFFIX;
         ctx.fillText(t, bar.x, y);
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
     barPercentage:0.7, categoryPercentage:1.0, maxBarThickness:56 };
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
       x:{ grid:{ display:false }, border:{ color:'#a9a7ae' },
           ticks:{ color:'#9ca3af', font:{ size:11.5 }, autoSkip:true, maxRotation:0 } },
       y:{ beginAtZero:true, grace:'8%', grid:{ display:false }, border:{ display:false },
           ticks:{ color:'#9ca3af', font:{ size:11.5 }, padding:8, callback:v => Number(v).toLocaleString(undefined, {maximumFractionDigits:DECIMALS}) + SUFFIX } }
     },
     plugins:{
       legend:{ display:false },
       tooltip:{ backgroundColor:'#141418', borderColor:'#2f2f38', borderWidth:1, cornerRadius:4, padding:12,
           titleColor:'#ffffff', titleFont:{ size:12, weight:'700' }, titleMarginBottom:10,
           bodyColor:'#e5e7eb', bodyFont:{ size:11 }, bodySpacing:8, footerColor:'#e5e7eb', footerFont:{ size:11, weight:'400' }, footerMarginTop:12,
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
       : '<tr><td>Forecasts</td><td>' + D.nForecast + ' of ' + N + ' ' + PERIOD_LABEL + 's have a forecast</td></tr>') +
     '<tr><td>Coverage</td><td>' + esc(D.labels[0]) + ' &ndash; ' + esc(D.labels[N - 1]) + ' (' + N + ' ' + PERIOD_LABEL + 's)</td></tr>' +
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
     'Hover any ' + PERIOD_LABEL + ' to ' + (D.comparisonLabel ? 'compare both estimates and the previous reading.' : 'see Actual, Forecast and Previous.') + '</p>';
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
   h += '</table><p style="margin:0;font-size:11.5px;color:#9ca3af">Stats cover the ' + PERIOD_LABEL + 's currently selected in the date range.</p>';
   {  // automated summary: rebuilt from the chart data every time the card loads / refreshes
     const CN = { USD:'the United States', CAD:'Canada', EUR:'Euro Area', GBP:'the United Kingdom', NZD:'New Zealand', AUD:'Australia', JPY:'Japan', CHF:'Switzerland' };
     const ctry = CN[D.country] || D.country || '';
     const nm = String(D.title).replace(/, ([^,]+)$/, ' ($1)');
     const A = D.actuals, F = D.forecasts, P = D.previous, LB = D.labels, has = v => v !== null && v !== undefined;
     const R = v => Number(Number(v).toFixed(DECIMALS));
     let k = -1; for (let i = A.length - 1; i >= 0; i--) if (has(A[i])) { k = i; break; }
     let out = '';
     if (D.teSummary) {   // Trading Economics summary, shown exactly as published (source inline, smaller)
       const m = String(D.teSummary).match(/^([\s\S]*?)\s*source:\s*(.+?)\s*$/i);
       const body = m ? m[1] : String(D.teSummary), src = m ? m[2] : 'Trading Economics';
       $('tip2').innerHTML = '<p class="tesum">' + esc(body) + ' <span class="srcin">source: ' + esc(src) + '</span></p>';
       $('tip2').parentNode.classList.add('ex');
       return;
     }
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
     } else out += '<p>No readings are available for this series yet.</p>';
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
   const k = +b.dataset.y * D.perYear; e = N - 1; s = k ? Math.max(0, N - k) : 0; apply();
 });
 $('rangeBtn').addEventListener('click', ev => { ev.stopPropagation();
   $('rp').classList.toggle('open'); $('rangeBtn').classList.toggle('open'); });
 document.addEventListener('click', ev => { if (!ev.target.closest('.rwrap')) { $('rp').classList.remove('open'); $('rangeBtn').classList.remove('open'); } });
 document.addEventListener('keydown', ev => { if (ev.key === 'Escape') { $('rp').classList.remove('open'); $('rangeBtn').classList.remove('open'); } });
 apply();
 const fit = () => { const f = window.frameElement; if (!f) return;
   f.style.height = Math.max(560, document.querySelector('.inf-card').offsetHeight + 4) + 'px'; };
 new ResizeObserver(fit).observe(document.querySelector('.inf-card'));
 if (!D.scrape) $('fetchBtn').style.display = 'none';
 $('fetchBtn').title = 'Fetch the latest ' + D.country + ' data from ' + D.backup;
 $('fetchBtn').onclick = () => { const b = parentBtn('rsref_' + D.country); if (b) { $('fetchBtn').classList.add('spin'); b.click(); } };
 if (!D.scrapeTE) $('teBtn').style.display = 'none';
 $('teBtn').title = 'Fetch the latest ' + D.country + ' data from Trading Economics';
 $('teBtn').onclick = () => { const b = parentBtn('rste_' + D.country); if (b) { $('teBtn').classList.add('spin'); b.click(); } };
</script></body></html>
"""

def qlabel(lab):
    """Release month -> the quarter it describes (quarterly New Zealand): 'Nov 2025' -> 'Q3 2025'."""
    q = (ym(lab) - 2) // 3                      # Feb, May, Aug, Nov releases follow the quarter that just ended
    return f"Q{q % 4 + 1} {q // 4}"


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
    [class*='st-key-rsref_'], [class*='st-key-rssel_'], [class*='st-key-rste_'] {{ display:none !important; }}
    html body [data-testid='stMainBlockContainer'] {{ max-width:1500px !important; width:calc(100% - 3rem) !important;
        margin:3rem auto 1rem auto !important; padding:0 !important; }}
    html body [data-testid='stHeader'] {{ display:none !important; }}
    html body [data-testid='stMainBlockContainer'] [data-testid='stVerticalBlock'] {{ gap:0 !important; }}
    </style>""", unsafe_allow_html=True)

    clicked = [name for name, cfg in COUNTRIES.items() if st.button(cfg["code"], key=f"rsref_{cfg['code']}")]
    te_clicked = [name for name, cfg in COUNTRIES.items() if st.button(cfg["code"], key=f"rste_{cfg['code']}")]

    picked = [name for name, cfg in COUNTRIES.items() if st.button(cfg["code"], key=f"rssel_{cfg['code']}")]
    if picked or clicked or te_clicked:
        st.session_state[f"{INDICATOR}_country"] = (picked or clicked or te_clicked)[0]
    selected = st.session_state.get(f"{INDICATOR}_country", next(iter(COUNTRIES)))

    timer = st.empty()      # left empty during a scrape so the timer cannot restart the script halfway
    if AUTO_REFRESH_SECONDS and st_autorefresh is not None and not clicked and not te_clicked:
        with timer:
            st_autorefresh(interval=AUTO_REFRESH_SECONDS * 1000, key="rs_autorefresh")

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
                refresh_investing(clicked)
            except Exception as exc:
                st.error(f"Refresh failed: {type(exc).__name__}: {exc}")
        for name in clicked:
            datasets[name] = view(name, load(name))
            for problem in datasets[name]["errors"]:
                if not problem.startswith(("TradingView", "Trading Economics")):
                    st.error(f"{name} - {problem}")

    if te_clicked:
        with dot_spinner():
            try:
                refresh_tradingeconomics(te_clicked)
            except Exception as exc:
                st.error(f"Trading Economics refresh failed: {type(exc).__name__}: {exc}")
        for name in te_clicked:
            datasets[name] = view(name, load(name))
            for problem in datasets[name]["errors"]:
                if problem.startswith("Trading Economics"):
                    st.error(f"{name} - {problem}")

    D = datasets[selected]
    n = len(D["labels"])
    while n and D["values"][n - 1] is None and D["forecasts"][n - 1] is None:
        n -= 1
    quarterly = bool(COUNTRIES[selected].get("by_release"))
    show, per_year = (qlabel, 4) if quarterly else (str, 12)
    labels = [show(l) for l in D["labels"][:n]] or [show(label(date.today().year, date.today().month))]
    actuals, forecasts = D["values"][:n] or [None], D["forecasts"][:n] or [None]
    code = D["code"]
    shifted = [None] + actuals[:-1]
    previous = [D["prev"].get(l) if D["prev"].get(l) is not None else s_
                for l, s_ in zip(D["labels"][:n] or [""], shifted)]     # Trading Economics "Previous" first
    payload = {
        "title": CARD_TITLE, "name": NAME, "about": ABOUT, "labels": labels, "actuals": actuals,
        "forecasts": forecasts, "previous": previous, "src": D["src"][:n] or [""],
        "target": None, "valueSuffix": "%",
        "valueDecimals": 1, "periodLabel": "quarter" if quarterly else "month", "perYear": per_year,
        "defaultFrom": labels[max(0, len(labels) - DEFAULT_YEARS * per_year)],
        "country": code, "countries": [c["code"] for c in COUNTRIES.values()], "scrape": D["scrape"],
        "scrapeTE": D["scrape_te"], "backup": D["backup"], "teSummary": D["summary"],
        "latestRelease": D["latest"] or "N/A", "nextRelease": D["next"] or "N/A",
        "unitText": COUNTRIES[selected]["unit"], "mainSource": D["source"] or "No data saved yet", "noGap": True,
        "sourceLine": D["source"], "nForecast": sum(v is not None for v in forecasts), "fetchedAt": D["scraped"],
        "note": f"Values are read from {HISTORY_DIR.name}/{INDICATOR}_*.json.",
    }
    st.components.v1.html(CARD.replace("__PAGE_BG__", PAGE_BG).replace("__PAYLOAD__", json.dumps(payload).replace("</", "<\\/")),
                          height=580, scrolling=False)


main()