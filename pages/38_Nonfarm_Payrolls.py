"""USA Nonfarm Payrolls dashboard (Labor Market), with gap filling.

Each value (actual, forecast) is taken from the first source that has it:
    Trading Economics  ->  TradingView  ->  Investing.com
TradingView loads automatically (plain HTTP, no browser). Trading Economics and Investing.com are read by a browser that
opens ONLY when their icon on the chart is clicked:
    TE = Trading Economics (NFP page: release table + Summary text)      round arrow = Investing.com
Values are in thousands of jobs (K). Forecast = Consensus when Trading Economics has it, otherwise TEForecast.
"Revised to" is the figure shown as "previous" at the following release.

Data file: Labor Market/nonfarm_payrolls_usa.json

Run:      streamlit run Nonfarm_Payrolls.py
Install:  pip install streamlit requests beautifulsoup4 playwright streamlit-autorefresh
          playwright install chromium
"""
import json
import os
import re
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
import streamlit as st
from bs4 import BeautifulSoup

try:
    from streamlit_autorefresh import st_autorefresh
except ImportError:
    st_autorefresh = None

TITLE = 'Nonfarm Payrolls'
CARD_TITLE = 'United States Nonfarm Payrolls (NFP)'
ABOUT = ('Monthly change in the number of paid US workers outside farming: above 0 = jobs added, below 0 = jobs lost. '
         'Gaps are filled value by value: Trading Economics, then TradingView, then Investing.com.')
AUTO_REFRESH_SECONDS = 300    # page re-runs by itself
TV_EVERY = 300                # seconds between TradingView checks
HISTORY_START = date(2020, 1, 1)
DEFAULT_MONTHS = 24           # months shown when the page opens


def find_history_dir():
    """Use the existing "Labor Market" folder, wherever this script sits in the project."""
    here = Path(__file__).resolve().parent
    name = "Labor Market"
    places = [here / name, here.parent / name, *here.glob(f"*/{name}"), *here.parent.glob(f"*/{name}")]
    return next((d for d in places if d.is_dir()), here.parent / name if here.name == "pages" else here / name)


HISTORY_DIR = find_history_dir()
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
MONTH_RE = re.compile(r"\s*(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s*", re.I)
PRIORITY = ["TradingView", "Trading Economics", "Investing.com"]
INV = "https://www.investing.com/economic-calendar/"
TE = "https://tradingeconomics.com/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")
INDICATOR = 'nonfarm_payrolls'

#   tv       : the TradingView title must match this (private / ADP / government payrolls are other series)
#   inv      : Investing.com event slug
#   te       : Trading Economics page (calendar table at the bottom, Summary text at the top)
#   te_event : regex; only calendar rows whose text matches it are read
COUNTRIES = {
    'USA': {'code': 'USD', 'tvc': 'US', 'name': 'Nonfarm Payrolls',
            'tv': r'(us )?non[- ]?farm payrolls', 'inv': 'nonfarm-payrolls-227', 'flash': False,
            'te': 'united-states/non-farm-payrolls', 'te_event': r'non[- ]?farm payrolls(?!\s*(private|annual))'},
}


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
    """A payrolls figure in thousands: "119K" -> 119, "-20.5M" -> -20500."""
    try:
        if v in (None, ""):
            return None
        m = re.search(r"([-+]?\d+(?:\.\d+)?)\s*([KkMm])?", str(v).replace(",", "").replace("\u2212", "-"))
        if not m:
            return None
        x = float(m.group(1)) * (1000 if (m.group(2) or "").upper() == "M" else 1)
        return round(x, 2)
    except (TypeError, ValueError):
        return None


class BlockedError(RuntimeError):
    """The site refused this browser (HTTP 403 / 429). Only then is another browser worth opening."""


def stages_of(cfg):
    return ("Flash", "Final") if cfg["flash"] else (None,)


def source_key(source, stage):
    return f"{source} ({stage})" if stage else source


def put(rows, lab, actual, forecast):
    """Merge one reading; a blank never overwrites a number."""
    old = rows.get(lab, [None, None])
    rows[lab] = [actual if actual is not None else old[0], forecast if forecast is not None else old[1]]


def ref_label(text, released, flash_day=False):
    """Month a release describes. A bracket such as "(Nov)" or a period such as "Nov" names it; otherwise a flash
    estimate (published late in its own month) describes the release month, anything else the previous month."""
    hit = re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", str(text or ""), re.I)
    if hit:
        m = MONTHS.index(hit.group(1).title()) + 1
    elif flash_day and released.day >= 15:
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
    if isinstance(sync, dict) and sync.get("format") == "pmi-1":
        keep = {k: v for k, v in raw.items() if k not in ("country", "match", "sources", "sync")}
        return {"keep": keep, "sources": raw.get("sources", {}), "stamp": sync.get("stamp", {}),
                "errors": sync.get("errors", {}), "dates": sync.get("dates", {}),
                "prev": sync.get("prev", {}), "tvprev": sync.get("tvprev", {}), "summary": sync.get("summary", "")}
    rec = {"keep": {}, "sources": {}, "stamp": {}, "errors": {}, "dates": {}, "prev": {}, "tvprev": {}, "summary": ""}
    if isinstance(raw, dict):        # an existing file of another layout: keep its contents untouched
        rec["keep"] = {(f"original_{k}" if k in ("country", "match", "sources", "sync") else k): v
                       for k, v in raw.items()}
    return rec


def combine(country, rec):
    """Per month: Trading Economics first, TradingView second, Investing.com third (value by value). Where there are
    Flash and Final estimates, a released Final replaces the Flash completely.
    Returns ({label: [actual, forecast]}, {label: (source, stage)})."""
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
        # Trading Economics' forecast comes first: for the estimate shown, else for the month's other estimate
        other = "Flash" if stage == "Final" else "Final"
        for s in (stage, other):
            te = src.get(source_key("Trading Economics", s), {}).get(lab, [None, None])[1]
            if te is not None:
                rows[lab][1] = te
                break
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
    ours = isinstance(current, dict) and (current.get("sync") or {}).get("format") == "pmi-1"
    if path.exists() and not ours and not backup.exists():
        backup.write_bytes(path.read_bytes())               # untouched copy of an original file
    out = {**rec["keep"], "country": country, "match": match_table(country, rec), "sources": rec["sources"],
           "sync": {"format": "pmi-1", "stamp": rec["stamp"], "errors": rec["errors"], "dates": rec["dates"],
                    "prev": rec.get("prev", {}), "tvprev": rec.get("tvprev", {}),
                    "summary": rec.get("summary", "")}}
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(out, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    print("Saved", path)


def axis_months(rows):
    """Every month that SHOULD have a value, so gaps are visible and countable."""
    first = ym(label(HISTORY_START.year, HISTORY_START.month))
    now = month_index(date.today())
    have = [ym(l) for l, v in rows.items() if v != [None, None]]
    last = max(have + [now - 1])
    return [from_ym(i) for i in range(first, last + 1)]


def missing_months(rows):
    """Past months with no actual (the newest, not-yet-released month is not counted)."""
    axis = axis_months(rows)
    released = [ym(l) for l in axis if rows.get(l, [None])[0] is not None]
    newest = max(released) if released else ym(axis[-1])
    return [l for l in axis if ym(l) <= newest and rows.get(l, [None])[0] is None]


# ---------------------------------------------------------------- TradingView (automatic, plain HTTP)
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

    rule = cfg["tv"]
    stages, prev, latest, upcoming = {}, {}, None, None
    events.sort(key=lambda e: str(e.get("date")))       # a later revision of the same estimate wins
    for ev in events:
        title = " ".join(str(ev.get("title") or ev.get("indicator") or "").lower().split())
        if not re.fullmatch(rule, title):
            continue
        released = date.fromisoformat(str(ev["date"])[:10])
        scale = str(ev.get("scale") or "").upper()

        def thousands(v):
            x = num(v)
            if x is None:
                return None
            if scale == "M":
                return x * 1000
            return x / 1000 if abs(x) >= 50000 else x          # a plain head count instead of thousands

        a, f, p = thousands(ev.get("actual")), thousands(ev.get("forecast")), thousands(ev.get("previous"))
        lab = ref_label(ev.get("period"), released)
        stage = None
        if ym(lab) >= month_index(HISTORY_START):
            put(stages.setdefault(stage, {}), lab, a, f)
            if p is not None and a is not None:
                prev[lab] = p
        if a is not None:
            latest = max(latest or "", released.isoformat())
        elif released >= date.today():
            upcoming = min(upcoming or "9999", released.isoformat())
    return stages, prev, latest, upcoming


# ---------------------------------------------------------------- Investing.com (browser, click only)
def read_investing_rows(html, flash, found):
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
            lab = ref_label(bracket[1] if bracket else "", released)
            stage = None
            if flash:       # a flash is published inside the month it describes; a final the month after
                flagged = re.search(r"\b(flash|prel|preliminary)\b", " ".join(cells), re.I)
                stage = "Flash" if (flagged or ym(lab) == month_index(released)) else "Final"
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


def scrape_page(page, slug, flash, need_from):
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
        raise BlockedError(f"blocked (HTTP {status})")

    found = {}
    for _ in range(30):
        read_investing_rows(page.content(), flash, found)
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
        read_investing_rows("<table>" + str((data or {}).get("historyRows") or "") + "</table>", flash, found)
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
        read_investing_rows(page.content(), flash, found)
        if len(found) == before:
            break
    return found


def refresh_investing(country):
    """Open ONE browser for this country, scrape Investing.com, save. Tries Chromium, Chrome, then Edge if blocked."""
    return  # Investing.com removed
    if __import__("os").getenv("NO_BROWSER"):
        return
    from playwright.sync_api import sync_playwright

    cfg, rec = COUNTRIES[country], load(country)
    if not cfg.get("inv"):
        rec["errors"]["Investing.com"] = "no Investing.com page for this series"
        save(country, rec)
        return
    rows, _ = combine(country, rec)
    have = any(rec["sources"].get(source_key("Investing.com", s)) for s in stages_of(cfg))
    if not have:
        need_from = month_index(HISTORY_START)                 # first time: full history
    else:
        need_from = min([ym(g) for g in missing_months(rows)] + [month_index(date.today()) - 4])
    error = None
    with sync_playwright() as p:
        for browser_name, kwargs in (("chromium", {}), ("chrome", {"channel": "chrome"}), ("edge", {"channel": "msedge"})):
            try:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(HISTORY_DIR.parent / f"playwright_session_nfp_{browser_name}"), headless=False,
                    args=["--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1600, "height": 900}, user_agent=UA, **kwargs)
            except Exception as exc:
                error = f"{browser_name} could not start: {exc}"[:160]
                continue
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                found = scrape_page(page, cfg["inv"], cfg["flash"], need_from)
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
            except BlockedError as exc:                        # blocked: the next browser may get through
                error = f"{type(exc).__name__}: {exc}"[:160]
            except Exception as exc:                           # page opened: keep what was found, no more browsers
                error = f"{type(exc).__name__}: {exc}"[:160]
                break
            finally:
                ctx.close()
    if error:
        rec["errors"]["Investing.com"] = error
    else:
        rec["errors"].pop("Investing.com", None)
    save(country, rec)


# ---------------------------------------------------------------- Trading Economics (browser, click only)
def read_te_rows(html, found, event=None):
    """Parse the calendar table: Calendar | GMT | (event) | Reference | Actual | Previous | Consensus | TEForecast.
    found[(release date, month label)] = (actual, previous, forecast); Consensus wins, TEForecast is the fallback.
    `event`: when given, only rows containing that text are read."""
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
            if not d:
                continue
            if event and not re.search(event, " ".join(cells), re.I):
                continue
            # Rows can carry extra cells (an event name), so numbers are read relative to the month cell ("Aug").
            ri = next((i for i, c in enumerate(cells) if MONTH_RE.fullmatch(c)), None)
            if ri is None:
                ri = col["reference"]
                if ri >= len(cells):
                    continue

            def cell(name):
                i = ri + off[name] if name in off else -1
                text = cells[i] if 0 <= i < len(cells) else ""
                return None if MONTH_RE.fullmatch(text) else num(text)

            released = date(int(d[1]), int(d[2]), int(d[3]))
            lab = ref_label(cells[ri] if ri < len(cells) else "", released)
            forecast = cell("consensus")                      # Consensus first, TEForecast only when it is blank
            if forecast is None:
                forecast = cell("teforecast")
            found[(released, lab)] = (cell("actual"), cell("previous"), forecast)


def read_te_summary(html):
    """The description paragraph of the Summary tab, kept exactly as written, with its trailing
    'source: S&P Global' (e.g. 'Switzerland's procure.ch-UBS Services PMI rose to 54.5 in April 2026 ...')."""
    soup = BeautifulSoup(html or "", "html.parser")
    topic = re.compile(r"\b(non[- ]?farm|payrolls?|employment|jobs)\b", re.I)
    verb = re.compile(r"\b(rose|fell|increased|decreased|added|lost|cut|shed|gained|climbed|dropped|slipped|eased|"
                      r"declined|grew|unchanged|jumped|edged|revised)\b", re.I)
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


def expand_te_calendar(page, found, event):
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
        read_te_rows(page.content(), found, event)
        stale = stale + 1 if len(found) == before else 0
        if stale >= 2 or min(r for r, _ in found) <= HISTORY_START:
            break


def scrape_te_page(page, slug, event):
    nav = page.goto(TE + slug, timeout=60000, wait_until="domcontentloaded")
    status = nav.status if nav else None
    for attempt in range(5):                                   # 403 / 429 / Cloudflare check usually clears
        if status not in (403, 429) and "just a moment" not in page.title().lower():
            break
        page.wait_for_timeout(1500 + attempt * 1500)
        nav = page.reload(timeout=60000, wait_until="domcontentloaded")
        status = nav.status if nav else None
    if status in (403, 429):
        raise BlockedError(f"blocked (HTTP {status})")
    found = {}
    for _ in range(30):
        read_te_rows(page.content(), found, event)
        if found:
            break
        page.wait_for_timeout(700)
    if not found:
        raise RuntimeError("no calendar table on the page")
    summary = read_te_summary(page.content())
    clear_overlays(page)
    try:
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    except Exception:
        pass
    expand_te_calendar(page, found, event)
    for btn in page.get_by_text(re.compile(r"^\s*(5Y|5 years?)\s*$", re.I)).all():   # the 5-year range
        try:
            btn.click(timeout=3000)
            page.wait_for_timeout(1500)
            read_te_rows(page.content(), found, event)
        except Exception:
            pass
    expand_te_calendar(page, found, event)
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


def refresh_tradingeconomics(country):
    """Open ONE browser for this country, read the Trading Economics calendar + summary, save. Chromium, Chrome, Edge."""
    if __import__("os").getenv("NO_BROWSER"):
        return
    from playwright.sync_api import sync_playwright

    cfg, rec = COUNTRIES[country], load(country)
    error = None
    with sync_playwright() as p:
        for browser_name, kwargs in (("chromium", {}), ("chrome", {"channel": "chrome"}), ("edge", {"channel": "msedge"})):
            try:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(HISTORY_DIR.parent / f"playwright_session_nfp_te_{browser_name}"), headless=False,
                    args=["--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1600, "height": 900}, user_agent=UA, **kwargs)
            except Exception as exc:
                error = f"{browser_name} could not start: {exc}"[:160]
                continue
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                found, summary = scrape_te_page(page, cfg["te"], cfg.get("te_event"))
                stages, prev, latest, upcoming = te_rows(found, cfg["flash"])
                for stage, rows in stages.items():
                    saved = rec["sources"].setdefault(source_key("Trading Economics", stage), {})
                    for lab, (a, f) in rows.items():
                        put(saved, lab, a, f)
                rec["prev"] = {**rec.get("prev", {}), **prev}      # older months stay as saved
                rec["summary"] = summary or rec.get("summary", "")
                rec["dates"]["te_latest"], rec["dates"]["te_next"] = latest, upcoming
                rec["stamp"]["te_at"] = datetime.now().isoformat(timespec="minutes")
                error = None
                break
            except BlockedError as exc:                        # blocked: the next browser may get through
                error = f"{type(exc).__name__}: {exc}"[:160]
            except Exception as exc:                           # page opened: keep what was found, no more browsers
                error = f"{type(exc).__name__}: {exc}"[:160]
                break
            finally:
                ctx.close()
    if error:
        rec["errors"]["Trading Economics"] = error
    else:
        rec["errors"].pop("Trading Economics", None)
    save(country, rec)


# ---------------------------------------------------------------- sync (no browser)
def sync_country(country, check_tv=False):
    cfg, rec = COUNTRIES[country], load(country)
    now = time.time()
    if check_tv or now - rec["stamp"].get("tv", 0) >= TV_EVERY:
        full = not rec["stamp"].get("tv_full")
        try:
            stages, prev, latest, upcoming = fetch_tradingview(cfg, HISTORY_START if full else date.today() - timedelta(days=150))
            rec["tvprev"] = {**rec.get("tvprev", {}), **prev}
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
    axis = axis_months(rows)
    letter = {"Trading Economics": "E", "TradingView": "T", "Investing.com": "I"}
    seen = {w for w, _ in info.values() if w}
    d = rec["dates"]
    latest = d.get("te_latest") or d.get("latest") or d.get("inv_latest")          # Trading Economics dates first
    nxt = d.get("te_next") if (d.get("te_next") or "") >= date.today().isoformat() else (d.get("next") or d.get("inv_next"))
    return {
        "country": country, "code": cfg["code"], "name": cfg["name"], "labels": axis,
        "values": [rows.get(l, [None, None])[0] for l in axis],
        "forecasts": [rows.get(l, [None, None])[1] for l in axis],
        "src": [letter.get(info.get(l, ("", None))[0], "") for l in axis],
        "stages": [info.get(l, ("", None))[1] or "" for l in axis],
        "prev": {**rec.get("tvprev", {}), **rec.get("prev", {})}, "summary": rec.get("summary", ""),
        "latest": fmt_date(latest), "next": fmt_date(nxt),
        "source": " | ".join(s for s in PRIORITY if s in seen),
        "missing": missing_months(rows),
        "errors": [f"{k}: {v}" for k, v in rec["errors"].items()],
        "scraped": max(rec["stamp"].get("investing_at", ""), rec["stamp"].get("te_at", "")).replace("T", " "),
        "flash": cfg["flash"],
    }


PAGE_BG = '#000000'   # one deep color for the whole page (top bar included); the card keeps its own #151517


CARD = r"""
<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
  html, body.inf-body { background:__PAGE_BG__ !important; margin:0; padding:0; color:#e4e4ea;
      font-family:Roboto,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif; }
  html body.inf-body .inf-card { background:#151517 !important; padding:14px 16px 16px; border-radius:8px; position:relative; box-sizing:border-box; }
  .top { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; padding-bottom:10px; border-bottom:1px solid #45444b; }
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
  .tipbox .hl { color:#fff; font-weight:600; } .tipbox .up { color:#6f9bff; } .tipbox .dn { color:#ff6b6b; }
  .tip.ex { width:430px; }
  .tip.ex .tipbox { background:#18181c; border:1px solid #34343c; border-radius:6px; padding:14px 16px; max-height:380px; font-size:13px; line-height:1.6; color:#fff; }
  .tip.ex .tipbox p { color:#fff; margin:0 0 14px; } .tip.ex .tipbox p:last-child { margin-bottom:0; }
  .tip.ex .tipbox p.tesum { margin:0; text-align:justify; }
  .tipbox .srcin { font-size:11.5px; color:#b9b7bb; font-weight:400; }
  .pills { display:flex; gap:8px; align-items:center; flex-wrap:wrap; justify-content:flex-end; }
  .pill { background:#222227; color:#e5e7eb; font-size:11.5px; height:30px; box-sizing:border-box; padding:0 10px; border:1px solid #34343c; border-radius:4px; min-width:130px; display:flex; align-items:center; gap:6px; }
  .pill small { font-size:11.5px; color:#d1d5db; }
  .pill b { font-weight:600; }
  .pill select { color-scheme:dark; background:#222227; color:#fff; border:0; font:600 11.5px Roboto,sans-serif; cursor:pointer; outline:none; }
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
  .fetchbtn.te { font-size:8px; font-weight:700; letter-spacing:-.3px; margin-left:6px; }
  @keyframes fetchspin { to { transform:rotate(360deg); } }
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
  .lgd .kd { width:40px; height:0; display:inline-block; border-top:1px dashed #fff; }
</style></head>
<body class="inf-body"><div class="inf-card">
  <div class="top">
    <div><span class="ttl" id="ttl"></span><span class="ico i1" tabindex="0">i<div class="tip"><div class="tipbox" id="tip1"></div></div></span><span class="ico i2" tabindex="0" id="i2">?<div class="tip"><div class="tipbox" id="tip2"></div></div></span><button type="button" class="fetchbtn" id="fetchBtn">&#8635;</button><button type="button" class="fetchbtn te" id="teBtn">TE</button></div>
    <div class="pills"><div class="rel">Latest Release: <b id="relL"></b><br>Next Release: <b id="relN"></b></div><div class="pill"><small>Country:</small> <b>USD</b></div>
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
 const BLUE = '#3d4ccc', RED = '#f8605f';
 const $ = id => document.getElementById(id);
 const esc = x => String(x == null ? '' : x).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
 const has = v => v !== null && v !== undefined;
 const SRC = {E:'Trading Economics', T:'TradingView', I:'Investing.com'};
 const fk = v => Math.round(v).toLocaleString('en-US') + 'K';
 const f1 = v => has(v) ? fk(v) : '\u2013';
 const BAR = D.barLabel || 'NFP';
 const N = D.labels.length;
 let s = 0, e = N - 1;
 { const i = D.labels.indexOf(D.defaultFrom); s = i >= 0 ? i : Math.max(0, N - 24); }
 const view = { labels:[], actuals:[], forecasts:[], previous:[], src:[], stages:[], many:false };
 const parentBtn = k => window.parent.document.querySelector('.st-key-' + k + ' button');
 const hasF = D.forecasts.some(has);

 $('ttl').textContent = D.title;
 $('relL').textContent = D.latestRelease || 'N/A'; $('relN').textContent = D.nextRelease || 'N/A';
 $('src').textContent = D.name + ' \u00b7 ' + D.unitText;
 $('lgd').innerHTML = '<span><i class="kb"></i>' + esc(BAR) + ' (actual)</span>' +
   (hasF ? '<span><i class="kl"></i>Forecast (consensus)</span>' : '') + '<span><i class="kd"></i>0 = no change</span>';
 if (!D.scrape) $('fetchBtn').style.display = 'none';
 $('fetchBtn').title = 'Fetch the latest ' + D.country + ' data from Investing.com (opens a browser)';
 $('fetchBtn').onclick = () => { const b = parentBtn('nfpref_' + D.country); if (b) { $('fetchBtn').classList.add('spin'); b.click(); } };
 if (!D.scrapeTE) $('teBtn').style.display = 'none';
 $('teBtn').title = 'Fetch the latest ' + D.country + ' data from the Trading Economics calendar (opens a browser, then closes it)';
 $('teBtn').onclick = () => { const b = parentBtn('nfpte_' + D.country); if (b) { $('teBtn').classList.add('spin'); b.click(); } };

 // bars grow from zero; the 2020 swings are cut at the axis edge (labels and tooltip keep the true figure)
 let clip = { lo:-1e9, hi:1e9 };
 const T = v => !has(v) ? null : Math.min(clip.hi, Math.max(clip.lo, v));
 const barLabels = { id:'barLabels', afterDatasetsDraw(ch) {
     if (view.many) return;
     const ctx = ch.ctx; ctx.save(); ctx.fillStyle = '#fff'; ctx.textAlign = 'center';
     ch.getDatasetMeta(0).data.forEach((bar, i) => {
         const v = view.actuals[i]; if (!has(v)) return;
         const f = view.forecasts[i], down = v < 0;
         let y = down ? bar.y + 4 : bar.y - 4;
         if (has(f)) { const fy = ch.scales.y.getPixelForValue(T(f));
           if (!down && fy - 7 < y && fy > y - 20) y = fy - 7;
           if (down && fy + 7 > y && fy < y + 30) y = fy + 7; }
         ctx.textBaseline = down ? 'top' : 'bottom';
         ctx.font = '600 ' + Math.max(10, Math.min(12, bar.width * 0.3)) + 'px Roboto, sans-serif';
         ctx.fillText(Math.round(v).toLocaleString('en-US'), bar.x, y);
     }); ctx.restore(); } };

 const dsActual = { role:'a', type:'bar', label:BAR, data:[], backgroundColor:[], borderWidth:0, order:2, barPercentage:0.7, categoryPercentage:1.0, maxBarThickness:56 };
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
       y:{ grid:{ display:false }, border:{ display:false },
           ticks:{ color:'#9ca3af', font:{ size:11.5 }, padding:8, callback:v => Number(v).toLocaleString('en-US') + 'K' } }
     },
     plugins:{
       legend:{ display:false },
       tooltip:{ backgroundColor:'#141418', borderColor:'#2f2f38', borderWidth:1, cornerRadius:4, padding:12,
           titleColor:'#ffffff', titleFont:{ size:12, weight:'700' }, titleMarginBottom:10,
           bodyColor:'#e5e7eb', bodyFont:{ size:11 }, bodySpacing:8, footerColor:'#e5e7eb', footerFont:{ size:11, weight:'400' }, footerMarginTop:12,
           boxWidth:6, boxHeight:6, boxPadding:6, usePointStyle:false, caretSize:0,
           filter:i => i.dataset.label !== 'Mid' && has(i.raw),
           callbacks:{ title:i => view.labels[i[0].dataIndex],
                       label:c => c.dataset.role === 'a' ? BAR + ': ' + fk(view.actuals[c.dataIndex]) : 'Forecast: ' + fk(view.forecasts[c.dataIndex]),
                       labelColor:c => { const col = c.dataset.role === 'f' ? RED : BLUE;
                                        return { borderColor:col, backgroundColor:col, borderWidth:0 }; },
                       footer:items => { const i = items[0].dataIndex, out = ['Previous: ' + f1(view.previous[i])];
                         if (has(view.revised[i]) && view.revised[i] !== view.actuals[i]) out.push('Revised to: ' + fk(view.revised[i]));
                         if (SRC[view.src[i]]) out.push('Actual from ' + SRC[view.src[i]]);
                         return out; } } }
     } },
   plugins:[barLabels]
 });

 function buildTips() {
   const n = view.labels.length;
   // ---------- "i": what the data is ----------
   $('tip1').innerHTML = '<h4>' + esc(D.title) + '</h4><p>' + esc(D.about) + '</p><table>' +
     '<tr><td>Series</td><td>' + esc(D.name) + '</td></tr>' +
     '<tr><td>Unit</td><td>' + esc(D.unitText) + '</td></tr>' +
     '<tr><td>Latest release</td><td>' + esc(D.latestRelease) + '</td></tr>' +
     '<tr><td>Next release</td><td>' + esc(D.nextRelease) + '</td></tr>' +
     '<tr><td>Sources</td><td>' + esc(D.sourceLine || 'No data saved yet') + '</td></tr>' +
     '<tr><td>Forecasts</td><td>' + D.forecasts.filter(has).length + ' of ' + N + ' months have a forecast</td></tr>' +
     '<tr><td>Coverage</td><td>' + esc(D.labels[0]) + ' &ndash; ' + esc(D.labels[N - 1]) + ' (' + N + ' months)</td></tr>' +
     '<tr><td>Browser data refreshed</td><td>' + esc(D.fetchedAt || 'n/a') + '</td></tr></table>' +
     '<p style="margin:0;font-size:11.5px;color:#9ca3af">' + esc(D.note) + '</p>';

   // ---------- "?": how to read it + live stats for the selected range ----------
   let li = -1; for (let i = n - 1; i >= 0; i--) if (has(view.actuals[i])) { li = i; break; }
   let ni = -1; for (let i = 0; i < n; i++) if (!has(view.actuals[i]) && has(view.forecasts[i])) { ni = i; break; }
   let h = '<h4>How to read this chart</h4><p>Bars above the 0 line are months where jobs were added, bars below it months where jobs were lost. ' +
     'The red line is the consensus forecast. Figures are thousands of jobs. Hover any month to see the actual, forecast, previous and revision.</p>';
   if (li >= 0) {
     const a = view.actuals[li], f = view.forecasts[li], pv = view.previous[li];
     let vs = '', dir = '';
     if (has(f)) { const d = Math.round((a - f) * 100) / 100;
       vs = d > 0 ? '<span class="up">' + fk(d) + ' above forecast</span>' : (d < 0 ? '<span class="dn">' + fk(Math.abs(d)) + ' below forecast</span>' : 'in line with forecast'); }
     if (has(pv)) { const d = Math.round((a - pv) * 100) / 100;
       dir = d > 0 ? '<span class="up">up ' + fk(d) + '</span> from previous' : (d < 0 ? '<span class="dn">down ' + fk(Math.abs(d)) + '</span> from previous' : 'unchanged from previous'); }
     h += '<table><tr><td>Latest in range</td><td class="hl">' + esc(view.labels[li]) + ': ' + f1(a) + '</td></tr>' +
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
          '<tr><td>Months with job gains</td><td>' + vals.filter(x => x[0] > 0).length + ' of ' + vals.length + ' months</td></tr>';
   }
   h += '</table><p style="margin:0;font-size:11.5px;color:#9ca3af">Stats cover the months currently selected in the date range.</p>';
   $('tip2').innerHTML = h;
   if (D.teSummary) {   // Trading Economics summary, shown exactly as published (source inline, smaller)
     const m = String(D.teSummary).match(/^([\s\S]*?)\s*source:\s*(.+?)\s*$/i);
     const body = m ? m[1] : String(D.teSummary), src = m ? m[2] : 'Trading Economics';
     $('tip2').innerHTML = '<p class="tesum">' + esc(body) + ' <span class="srcin">source: ' + esc(src) + '</span></p>';
     $('tip2').parentNode.classList.add('ex');
   }
 }

 function apply() {
   view.labels = D.labels.slice(s, e + 1); view.actuals = D.actuals.slice(s, e + 1);
   view.forecasts = D.forecasts.slice(s, e + 1); view.previous = D.previous.slice(s, e + 1);
   view.src = D.src.slice(s, e + 1); view.revised = D.revised.slice(s, e + 1);
   const n = view.labels.length; view.many = n > 30;
   chart.data.labels = view.many ? view.labels : view.labels.map((l, i) => i % 2 ? ['', l] : l);
   const all = view.actuals.concat(view.forecasts).filter(has);
   const size = all.map(Math.abs).sort((a, b) => a - b);
   const typical = size.length ? size[Math.floor(size.length * 0.9)] : 100;
   const cap = size.length && size[size.length - 1] > typical * 3 ? Math.ceil(typical * 2 / 100) * 100 : 1e9;
   clip = { lo:-cap, hi:cap };
   const lo = Math.min(0, Math.min.apply(null, all.map(T))), hi = Math.max(0, Math.max.apply(null, all.map(T)));
   const raw = (hi - lo || 100) / 6, unit = Math.pow(10, Math.floor(Math.log10(raw)));
   const step = [1, 2, 2.5, 5, 10].map(m => m * unit).find(x => x >= raw);
   dsActual.data = view.actuals.map(T);
   dsActual.backgroundColor = BLUE;
   dsMid.data = view.labels.map(() => 0);
   if (hasF) { dsForecast.data = view.forecasts.map(T); dsForecast.pointRadius = view.many ? 3 : 5; dsForecast.pointHoverRadius = view.many ? 5 : 6; }
   const y = chart.options.scales.y;
   y.min = lo < 0 ? Math.floor(lo * 1.12 / step) * step : 0;
   y.max = Math.ceil(hi * 1.12 / step) * step || step; y.ticks.stepSize = step;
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
   f.style.height = Math.max(560, document.querySelector('.inf-card').offsetHeight + 4) + 'px'; };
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
    [class*='st-key-nfpref_'], [class*='st-key-nfpte_'] {{ display:none !important; }}
    html body [data-testid='stMainBlockContainer'] {{ max-width:1500px !important; width:calc(100% - 3rem) !important;
        margin:3rem auto 1rem auto !important; padding:0 !important; }}
    html body [data-testid='stHeader'] {{ display:none !important; }}
    html body [data-testid='stMainBlockContainer'] [data-testid='stVerticalBlock'] {{ gap:0 !important; }}
    </style>""", unsafe_allow_html=True)

    clicked = [n for n, c in COUNTRIES.items() if st.button(c["code"], key=f"nfpref_{c['code']}")]
    te_clicked = [n for n, c in COUNTRIES.items() if st.button(c["code"], key=f"nfpte_{c['code']}")]
    selected = "USA"

    timer = st.empty()      # left empty during a scrape so the timer cannot restart the script halfway
    if AUTO_REFRESH_SECONDS and st_autorefresh is not None and not clicked and not te_clicked:
        with timer:
            st_autorefresh(interval=AUTO_REFRESH_SECONDS * 1000, key="nfp_autorefresh")

    datasets = {}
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
                st.error(f"Investing.com refresh failed: {type(exc).__name__}: {exc}")
        datasets[clicked[0]] = view(clicked[0], load(clicked[0]))
        for problem in datasets[clicked[0]]["errors"]:
            if problem.startswith("Investing.com"):
                st.error(f"{clicked[0]} - {problem}")

    te_targets = te_clicked      # only the TE button reads the Trading Economics calendar
    if te_targets:
        with dot_spinner():
            try:
                refresh_tradingeconomics(te_targets[0])
            except Exception as exc:
                st.error(f"Trading Economics refresh failed: {type(exc).__name__}: {exc}")
        datasets[te_targets[0]] = view(te_targets[0], load(te_targets[0]))
        for problem in datasets[te_targets[0]]["errors"]:
            if problem.startswith("Trading Economics"):
                st.error(f"{te_targets[0]} - {problem}")

    D = datasets[selected]
    n = len(D["labels"])
    while n and D["values"][n - 1] is None and D["forecasts"][n - 1] is None:
        n -= 1
    n = max(n, 1)
    labels = D["labels"][:n]
    actuals, forecasts = D["values"][:n], D["forecasts"][:n]
    revised = [D["prev"].get(from_ym(ym(lab) + 1)) for lab in labels]      # next release's "previous" = this month revised
    prev, last = [], None
    for lab, v in zip(labels, actuals):       # previous = Trading Economics "Previous", else the earlier month's reading
        p = D["prev"].get(lab)
        prev.append(p if p is not None else last)
        last = v if v is not None else last
    payload = {
        "title": CARD_TITLE, "name": D["name"], "about": ABOUT, "labels": labels, "actuals": actuals,
        "forecasts": forecasts, "previous": prev, "src": D["src"][:n], "revised": revised,
        "unitText": "thousands of jobs, monthly change (seasonally adjusted)", "country": D["code"],
        "barLabel": "NFP",
        "scrape": bool(COUNTRIES[selected].get("inv")), "scrapeTE": True,
        "teSummary": D["summary"],
        "latestRelease": D["latest"] or "N/A", "nextRelease": D["next"] or "N/A",
        "sourceLine": D["source"], "fetchedAt": D["scraped"],
        "defaultFrom": labels[max(0, len(labels) - DEFAULT_MONTHS)],
        "note": f"Values are read from {HISTORY_DIR.name}/{INDICATOR}_*.json.",
    }
    html = CARD.replace("__PAGE_BG__", PAGE_BG).replace("__PAYLOAD__", json.dumps(payload).replace("</", "<\\/"))
    # frame height; the card also resizes it to fit its content
    st.components.v1.html(html, height=580, scrolling=False)
    if D["errors"]:
        st.caption(" | ".join(D["errors"]))


main()