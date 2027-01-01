"""Core CPI year-on-year dashboard. No APIs.

Data is read from the JSON files in "Inflation Data History". A browser opens ONLY when an icon is clicked, for the
selected country: round arrow = Investing.com, TE = Trading Economics (its figures take priority). FRED and official-statistics values that may still be
stored in the files are kept there but not used.

Run:      streamlit run core_cpi_yoy.py
Install:  pip install streamlit beautifulsoup4 playwright
          playwright install chromium
"""
import json
import os
import re
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import streamlit as st
from bs4 import BeautifulSoup

TITLE = 'Core Consumer Price Index, Year on Year'
NAME = 'Core CPI'
TARGET = 2.0
ABOUT = 'Annual change excluding the most volatile items (YoY %). Values come from your saved files and Investing.com.'
HISTORY_START = date(2020, 1, 1)


def find_history_dir():
    """Use the folder that already holds the CPI files, wherever this script sits in the project."""
    here = Path(__file__).resolve().parent
    name = "Inflation Data History"
    places = [here / name, here.parent / name, *here.glob(f"*/{name}")]
    return next((d for d in places if any(d.glob("cpi_yoy_*.json"))), here / name)


HISTORY_DIR = find_history_dir()
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
PRIORITY = ["TradingView", "Trading Economics", "Investing.com", "RBNZ", "Saved history", "Investing.com previous"]   # saved readings
IGNORED = ("FRED", "Official")   # left in the files, never used
STAGED = PRIORITY[:3]          # sources that keep Flash and Final estimates apart
INV = "https://www.investing.com/economic-calendar/"
TE = "https://tradingeconomics.com/"
TE_SLUGS = {c: c.lower().replace(" ", "-") + "/core-inflation-rate" for c in (
    "United Kingdom", "Canada", "Euro Area", "New Zealand", "Australia", "Japan", "Switzerland")}
TE_SLUGS["USA"] = "united-states/core-inflation-rate"
_STAGE = r"(?: (flash|prel|final))?\s*"
TE_EVENT = re.compile(r"\s*core inflation rate yoy" + _STAGE, re.I)       # core only: no headline, MoM or Tokyo rows
TE_EVENTS = {"Canada": re.compile(r"\s*cpi trimmed[- ]mean yoy" + _STAGE, re.I),
             "Australia": re.compile(r"\s*(?:quarterly )?(?:rba )?trimmed mean (?:cpi|inflation rate) yoy" + _STAGE, re.I)}
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")

# Months the statistics office never published (no source can fill these).
NOT_PUBLISHED = {'USA': {'Oct 2025': 'not published by the BLS (US government shutdown)'}}

INDICATOR = 'core_cpi'

COUNTRIES = {
    "USA": {"code": "USD", "inv": [("core-cpi-736", False)]},
    "Canada": {"code": "CAD", "inv": []},
    "Euro Area": {"code": "EUR", "flash": True, "inv": [("european-core-consumer-price-index-(cpi)-yoy-317", False)]},
    "United Kingdom": {"code": "GBP", "inv": [("core-cpi-55", False)]},
    "New Zealand": {"code": "NZD", "quarterly": True, "inv": []},
    "Australia": {"code": "AUD", "mixed": True, "inv": [("trimmed-mean-cpi-1017", False)]},
    "Japan": {"code": "JPY", "inv": [("japan-national-core-consumer-price-index-(cpi)-yoy-344", False)]},
    "Switzerland": {"code": "CHF", "inv": []},
}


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
    prefix = prefix or f"{INDICATOR}_yoy"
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
    v2 = read_json(history_file(country, f"{INDICATOR}_yoy_v2"))      # files made by the last two versions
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
        seen = {s: r[lab][0] for s, r in rec["sources"].items()
                if s not in IGNORED and lab in r and r[lab][0] is not None}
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
    # as they are; other sources only fill quarters it does not cover.
    te_names = [source_key("Trading Economics", s) for s in ("Final", "Flash", None)]
    for lab in {l for n in te_names for l in sources.get(n, {})}:
        got = [(n, sources[n][lab]) for n in te_names if lab in sources.get(n, {})]
        hit = next(((n, r) for n, r in got if r[0] is not None), None)
        fc = next((r[1] for n, r in got if r[1] is not None and (hit is None or r[0] is not None)), None)
        cur = rows.setdefault(lab, [None, None])
        if hit:
            rows[lab] = [hit[1][0], hit[1][1] if hit[1][1] is not None else (fc if fc is not None else cur[1])]
            used[lab] = hit[0]
        elif fc is not None:
            cur[1] = fc
    return rows, used


def axis_months(cfg, rows):
    """Every month (or quarter) that SHOULD have a value, so gaps are visible and countable."""
    first = ym(label(HISTORY_START.year, HISTORY_START.month))
    today = date.today()
    now = today.year * 12 + today.month - 1
    have = [ym(l) for l, v in rows.items() if v != [None, None]]
    quarterly_only = cfg.get("quarterly", False)
    mixed = cfg.get("mixed", False)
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


def previous_values(rec, rows, axis):
    """Previous reading per month: the month before on the chart, otherwise Investing.com's Previous column."""
    saved = rec["keep"].get("investing_previous", {})
    te = rec["keep"].get("te_previous", {})          # Trading Economics "Previous" first
    out, before = [], None
    for lab in axis:
        out.append(te[lab] if te.get(lab) is not None else before if before is not None else saved.get(lab))
        before = rows.get(lab, [None, None])[0]
    return out


def save_previous(country, rec, seen, quarterly):
    """Keep Investing.com's Previous values. They also stand in for an earlier month that no source has."""
    rec["keep"]["investing_previous"] = {**rec["keep"].get("investing_previous", {}), **seen}
    step = 3 if quarterly else 1
    earlier = rec["sources"].setdefault("Investing.com previous", {})
    for lab, value in seen.items():
        month = from_ym(ym(lab) - step)
        if ym(month) >= HISTORY_START.year * 12 and month not in NOT_PUBLISHED.get(country, {}):
            earlier[month] = [value, None]


# ---------------------------------------------------------------- Investing.com (browser, click only)
def read_investing_rows(html, quarterly, found):
    """Parse 'Release date | Time | Actual | Forecast | Previous' tables into {release date: (month, actual, forecast, stage, previous)}."""
    for table in BeautifulSoup(html or "", "html.parser").find_all("table"):
        act_i, fc_i, pv_i = 2, 3, 4
        for tr in table.find_all("tr"):
            heads = [c.get_text(" ", strip=True).lower() for c in tr.find_all(["th", "td"], recursive=False)]
            if "actual" in heads and "forecast" in heads:
                act_i, fc_i = heads.index("actual"), heads.index("forecast")
                pv_i = heads.index("previous") if "previous" in heads else pv_i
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
            found[released] = (lab, num(cells[act_i]), num(cells[fc_i]), stage_of(" ".join(cells), released),
                               num(cells[pv_i]) if pv_i < len(cells) else None)


def clear_overlays(page):
    try:
        page.keyboard.press("Escape")
        page.evaluate("""() => document.querySelectorAll('*').forEach(e => {
            if (getComputedStyle(e).position === 'fixed' && e.offsetWidth > 250 && e.offsetHeight > 150
                && !e.querySelector('table')) e.remove(); })""")
    except Exception:
        pass


SHOW_MORE_JS = """() => {
  const hits = [...document.querySelectorAll('button, a, div, span')].filter(e =>
      /^\\s*(show|load) more\\s*$/i.test(e.textContent) && e.getClientRects().length);
  const target = hits[hits.length - 1];          // the innermost match of the lowest button on the page
  if (!target) return false;
  target.scrollIntoView({block: 'center'}); target.click(); return true; }"""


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

    misses = 0
    for _ in range(150):                                       # click "Show More" until 2020 is reached
        if oldest() <= need_from or misses >= 3:
            break
        before = len(found)
        try:
            clear_overlays(page)
            if not page.evaluate(SHOW_MORE_JS):
                misses += 1
        except Exception:
            misses += 1
        for _ in range(20):                                    # up to 10 seconds for the new rows
            page.wait_for_timeout(500)
            read_investing_rows(page.content(), quarterly, found)
            if len(found) > before:
                break
        misses = 0 if len(found) > before else misses + 1
    return found


def refresh_investing(countries):
    """Open ONE browser, scrape the chosen countries, save. Tries Chromium, Chrome, then Edge if blocked."""
    return  # Investing.com removed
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
                    user_data_dir=str(HISTORY_DIR.parent / f"playwright_session_cpi_{browser_name}"), headless=False,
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
                    need_from = HISTORY_START.year * 12                # always the whole history since 2020
                    try:
                        scraped, previous, short = {}, {}, None
                        latest, upcoming = None, None
                        for slug, quarterly in cfg["inv"]:
                            found = scrape_page(page, slug, quarterly, need_from)
                            reached = min(ym(v[0]) for v in found.values())
                            if reached > need_from:
                                short = f"history only loaded back to {from_ym(reached)}; click refresh to try again"
                            out = [d for d, v in found.items() if v[1] is not None]
                            ahead = [d for d, v in found.items() if v[1] is None and d >= date.today()]
                            latest = max(out).isoformat() if out else None
                            upcoming = min(ahead).isoformat() if ahead else None
                            fresh = {}                                 # {stage: rows}
                            for released in sorted(found):             # newest release of a month wins
                                lab, a, f, stage, before = found[released]
                                if ym(lab) >= HISTORY_START.year * 12:
                                    if before is not None:
                                        previous[lab] = before
                                    put(fresh.setdefault(stage if cfg.get("flash") else None, {}), lab, a, f)
                            for stage, rows in fresh.items():
                                scraped.setdefault(source_key("Investing.com", stage), {}).update(rows)
                        for name, rows in scraped.items():
                            rec["sources"][name] = {**rec["sources"].get(name, {}), **rows}
                        save_previous(country, rec, previous, cfg["inv"][0][1])
                        rec["dates"] = {"latest": latest or rec["dates"].get("latest"), "next": upcoming}
                        rec["errors"].pop("Investing.com", None)
                        if short:
                            rec["errors"]["Investing.com"] = short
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


# ---------------------------------------------------------------- Trading Economics (browser, click only)
REF = re.compile(r"\s*(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*(?:/\d{1,2})?|q[1-4])\s*", re.I)


def read_te_rows(html, found, wanted=TE_EVENT):
    """Parse the calendar table: Calendar | GMT | Reference | Actual | Previous | Consensus | TEForecast.
    Only the country's core YoY rows are kept. found[(release date, month label)] =
    (actual, previous, forecast, stage word); Consensus wins, TEForecast is the fallback."""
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
            event = next((m for m in map(wanted.fullmatch, cells) if m), None)
            if not d or not event:
                continue
            # Rows can carry extra cells, so the numbers are read relative to the "Q1".."Q4" cell, not by header position.
            ri = next((i for i, c in enumerate(cells) if REF.fullmatch(c)), None)
            if ri is None:
                ri = col["reference"]
                if ri >= len(cells):
                    continue

            def cell(name):
                i = ri + off[name] if name in off else -1
                text = cells[i] if 0 <= i < len(cells) else ""
                return None if REF.fullmatch(text) else num(text)

            released = date(int(d[1]), int(d[2]), int(d[3]))
            ref = cells[ri].strip() if ri < len(cells) else ""
            lab = ref_label(ref.upper() if ref[:1].lower() == "q" else ref, released, ref[:1].lower() == "q")
            forecast = cell("consensus")                      # Consensus first, TEForecast only when Consensus is blank
            if forecast is None:
                forecast = cell("teforecast")
            if "quarterly" in event[0].lower() and (released, lab) in found:
                continue                                      # the monthly figure of the same day wins
            found[(released, lab)] = (cell("actual"), cell("previous"), forecast, event[1] or "")


def read_te_summary(html):
    """The inflation description paragraph of the page, as written."""
    soup = BeautifulSoup(html or "", "html.parser")
    topic = re.compile(r"inflation|consumer price", re.I)
    verb = re.compile(r"\b(increased|decreased|eased|accelerated|rose|fell|slowed|unchanged|steady|held|declined)\b", re.I)
    node = soup.find(id="description")
    for el in ([node] if node else []) + soup.find_all(["p", "div"]):
        if el is not node and el.find(["p", "div", "table"]):      # innermost text blocks only
            continue
        t = re.sub(r"\s+([%.,;:])", r"\1", " ".join(el.get_text(" ", strip=True).split()))
        if 60 <= len(t) <= 2500 and topic.search(t) and verb.search(t):
            return t
    return ""


def expand_te_calendar(page, found, wanted):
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
        read_te_rows(page.content(), found, wanted)
        stale = stale + 1 if len(found) == before else 0
        if stale >= 2 or min(r for r, _ in found) <= HISTORY_START:
            break


def scrape_te_page(page, slug, wanted):
    nav = page.goto(TE + slug, timeout=60000, wait_until="domcontentloaded")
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
        read_te_rows(page.content(), found, wanted)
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
    expand_te_calendar(page, found, wanted)
    for btn in page.get_by_text(re.compile(r"^\s*(5Y|5 years?)\s*$", re.I)).all():   # the 5-year range
        try:
            btn.click(timeout=3000)
            page.wait_for_timeout(1500)
            read_te_rows(page.content(), found, wanted)
        except Exception:
            pass
    expand_te_calendar(page, found, wanted)
    return found, summary or read_te_summary(page.content())


def te_rows(found, flash):
    """-> ({stage: {label: [actual, forecast]}}, {label: previous}, latest release, next release)."""
    stages, prev, latest, upcoming = {}, {}, None, None
    today = date.today()
    for (released, lab), (a, p, f, word) in sorted(found.items()):      # oldest first, so a later estimate wins
        stage = stage_of(word, released) if flash else None
        if ym(lab) >= HISTORY_START.year * 12:
            put(stages.setdefault(stage, {}), lab, a, f)
            if p is not None and (a is not None or lab not in prev):
                prev[lab] = p
        if a is not None and released <= today:
            latest = released.isoformat()
        elif a is None and released >= today:
            upcoming = min(upcoming or "9999", released.isoformat())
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
                        found, summary = scrape_te_page(page, TE_SLUGS[country], TE_EVENTS.get(country, TE_EVENT))
                        stages, prev, latest, upcoming = te_rows(found, cfg.get("flash"))
                        for k in [k for k in rec["sources"] if k.startswith("Trading Economics")]:
                            del rec["sources"][k]                      # drop earlier readings, then store the fresh ones
                        for stage, rows in stages.items():
                            saved = rec["sources"].setdefault(source_key("Trading Economics", stage), {})
                            for lab, (a, f) in rows.items():
                                put(saved, lab, a, f)
                        rec["keep"]["te_previous"] = {**rec["keep"].get("te_previous", {}), **prev}
                        rec["keep"]["te_summary"] = summary or rec["keep"].get("te_summary", "")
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


def view(country, rec):
    cfg = COUNTRIES[country]
    rows, used = combine(rec)
    axis = axis_months(cfg, rows)
    skipped = NOT_PUBLISHED.get(country, {})
    seen = {s.split(" (")[0].replace(" previous", "") for s in used.values()}
    sources = [s for s in PRIORITY if s in seen]
    d = rec["dates"]
    today = date.today().isoformat()
    nxt = next((x for x in (d.get("te_next"), d.get("next")) if x and x >= today), None)
    return {
        "src": [{"Trading Economics": "E", "TradingView": "T", "TradingView symbol": "T", "Investing.com": "I", "Investing.com previous": "I",
                 "FRED": "F", "Official": "O",
                 "RBNZ": "O"}.get(used.get(l, "").split(" (")[0], "") for l in axis],
        "country": country, "code": cfg["code"],
        "scrape": False, "labels": axis,
        "values": [rows.get(l, [None, None])[0] for l in axis],
        "forecasts": [rows.get(l, [None, None])[1] for l in axis],
        "previous": previous_values(rec, rows, axis),
        "latest": fmt_date(d.get("te_latest") or d.get("latest")), "next": fmt_date(nxt),
        "summary": rec["keep"].get("te_summary", ""),
        "source": " | ".join(sources),
        "missing": missing_months(country, cfg, rows),
        "notes": [f"{m}: {why}" for m, why in skipped.items() if m in axis and rows.get(m, [None])[0] is None],
        "errors": [f"{k}: {v}" for k, v in rec["errors"].items()],
        "scraped": max(rec["stamp"].get("investing_at", ""), rec["stamp"].get("te_at", "")).replace("T", " "),
    }


CARD_TITLE = 'Core Consumer Price Index (Core CPI)'
PAGE_BG = '#101010'   # same background as the Asset Scorecard

CARD = r"""
<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
  html, body.inf-body { background:__PAGE_BG__ !important; margin:0; padding:0; color:#e4e5e9;
      font:15px Inter,"Segoe UI",Roboto,sans-serif; font-variant-numeric:tabular-nums; }
  .inf-card { background:__PAGE_BG__; border:2px solid #45444c; border-radius:2px; position:relative; box-sizing:border-box; padding-bottom:8px; }
  .top { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; padding:6px 10px; background:#3a3940; }
  .ttl { font-size:18px; font-weight:700; color:#fff; }
  .ico { display:inline-block; position:relative; width:18px; height:18px; border-radius:50%; text-align:center; font-size:12px;
         line-height:18px; font-weight:700; margin-left:10px; color:#101010; vertical-align:middle; cursor:help; outline:none; }
  .i1 { background:#e5a11c; } .i2 { background:#f05f5e; }
  .tip { display:none; position:absolute; top:18px; left:-10px; width:340px; padding-top:8px; z-index:60;
         text-align:left; font-weight:400; font-size:14px; line-height:1.5; color:#fff; cursor:default; }
  .tipbox { background:#101010; border:1px solid #555; padding:10px 12px; max-height:340px; overflow:auto; color-scheme:dark; }
  .ico:hover .tip, .ico:focus .tip, .ico:focus-within .tip { display:block; }
  .tipbox h4 { margin:0 0 6px; font-size:14.5px; }
  .tipbox p { margin:0 0 8px; }
  .tipbox table { width:100%; border-collapse:collapse; margin:2px 0 6px; }
  .tipbox td { padding:2px 0; vertical-align:top; } .tipbox td:first-child { color:#8b8f98; width:42%; padding-right:8px; }
  .tipbox .sw { display:inline-block; width:12px; height:10px; margin-right:6px; vertical-align:middle; }
  .tip.ex { width:430px; }
  .tipbox .srcnote, .tipbox .srcin { font-size:12.5px; color:#8b8f98; }
  .tip.ex .tipbox p.tesum { margin:0; text-align:justify; }
  .tipbox .hl { font-weight:600; } .tipbox .up { color:#4cb8f5; } .tipbox .dn { color:#f0565b; }
  .pills { display:flex; gap:8px; align-items:center; flex-wrap:wrap; justify-content:flex-end; }
  .pill { background:#1f1f22; color:#e4e5e9; font-size:14.5px; height:32px; box-sizing:border-box; padding:0 10px; border:1px solid #2a2a2e; border-radius:8px; min-width:140px; display:flex; align-items:center; gap:6px; }
  .pill.cur { background:#f05f5e; border-color:#f05f5e; color:#fff; }
  .pill.cur select { background:#f05f5e; color:#fff; border:0; font:600 14.5px Inter,"Segoe UI",sans-serif; cursor:pointer; outline:none; flex:1; }
  .pill.cur option { background:#1f1f22; }
  .rwrap { position:relative; }
  button.pill { font-family:inherit; cursor:pointer; justify-content:space-between; gap:12px; }
  button.pill:hover, button.pill.open { background:#2a2a2e; } .caret { font-size:10px; }
  .rp { display:none; position:absolute; right:0; top:calc(100% + 6px); width:290px; background:#1f1f22; border:1px solid #2a2a2e;
        border-radius:8px; padding:14px; z-index:70; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .rp.open { display:block; }
  .rp label { display:block; font-size:12px; color:#8c97ab; margin:0 0 4px; text-transform:uppercase; letter-spacing:.08em; }
  .rp .row { display:flex; gap:10px; margin-bottom:12px; } .rp .row > div { flex:1; }
  .rp select { color-scheme:dark; width:100%; background:#101010; color:#fff; border:1px solid #2a2a2e; border-radius:4px; padding:6px; font:14.5px Inter,"Segoe UI",sans-serif; }
  .presets { display:flex; flex-wrap:wrap; gap:6px; }
  .presets button { background:#48474f; color:#fff; border:0; border-radius:999px; padding:3px 11px; font:600 12.5px Inter,"Segoe UI",sans-serif; cursor:pointer; }
  .presets button:hover { background:#3d46d1; }
  .fetchbtn { display:inline-block; width:20px; height:20px; border-radius:50%; border:0; padding:0; margin-left:10px;
              background:#1f1f22; color:#e4e5e9; font-size:14px; line-height:20px; text-align:center; cursor:pointer; vertical-align:middle; }
  .fetchbtn:hover { background:#3d46d1; }
  .fetchbtn.spin { animation:fetchspin 1s linear infinite; background:#3d46d1; }
  .fetchbtn.te { font-size:9px; font-weight:700; margin-left:6px; }
  @keyframes fetchspin { to { transform:rotate(360deg); } }
  .rel { text-align:right; font-size:12.5px; color:#8b8f98; line-height:1.4; white-space:nowrap; }
  .rel b { color:#e4e5e9; font-weight:600; }
  .lgd { display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px 20px; padding:10px 14px 4px; font-size:14.5px; }
  .keys { display:flex; flex-wrap:wrap; gap:20px; }
  .keys span { display:inline-flex; align-items:center; gap:7px; }
  .keys i { width:13px; height:13px; display:inline-block; }
  .note { color:#d4d4da; font-style:italic; }
  .chart-container { position:relative; height:420px; margin:0 10px; }
  .src { text-align:right; font-size:12.5px; color:#8b8f98; padding:4px 12px 0; }
</style></head>
<body class="inf-body"><div class="inf-card">
  <div class="top">
    <div><span class="ttl" id="ttl"></span><span class="ico i1" tabindex="0" id="i1">i<div class="tip"><div class="tipbox" id="tip1"></div></div></span><span class="ico i2" tabindex="0" id="i2">?<div class="tip"><div class="tipbox" id="tip2"></div></div></span><button type="button" class="fetchbtn" id="fetchBtn">&#8635;</button><button type="button" class="fetchbtn te" id="teBtn">TE</button></div>
    <div class="pills"><div class="rel">Latest Release: <b id="relL"></b><br>Next Release: <b id="relN"></b></div><div class="pill cur"><span>Currency:</span><select id="ctry"></select></div>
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
  <div class="lgd" id="lgd"></div>
  <div class="chart-container"><canvas id="c"></canvas></div>
  <div class="src" id="src"></div>
</div>
<script>
 const D = __PAYLOAD__;
 const BLUE = '#3d46d1', RED = '#f05f5e', WHITE = '#ffffff', GREY = '#48474f', ORANGE = '#f7ab2e';
 Chart.defaults.font.family = 'Inter, "Segoe UI", Roboto, sans-serif';
 const has = v => v !== null && v !== undefined;
 // same precision as the printed labels, so a bar's colour never contradicts its numbers
 const barColour = (a, f) => !has(a) || !has(f) ? GREY : +a.toFixed(DECIMALS) > +f.toFixed(DECIMALS) ? BLUE : +a.toFixed(DECIMALS) < +f.toFixed(DECIMALS) ? RED : WHITE;
 const short = v => Number(v).toFixed(DECIMALS).replace(/(\.\d)0$/, '$1') + SUFFIX;
 const $ = id => document.getElementById(id);
 const esc = x => String(x == null ? '' : x).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
 const SUFFIX = D.valueSuffix || '%', DECIMALS = (D.valueDecimals === undefined ? 1 : D.valueDecimals);
 const BAR_LABEL = D.name + ' Actual', LINE_LABEL = 'Forecast';
 const PERIOD_LABEL = D.periodLabel || 'month';
 const fmt = v => (v === null || v === undefined) ? '' : Number(v).toFixed(DECIMALS) + SUFFIX;
 const p2 = v => (v === null || v === undefined) ? '&ndash;' : Number(v).toFixed(DECIMALS) + SUFFIX;
 const srcName = c => c === 'E' ? 'Trading Economics' : (c === 'I' ? 'Investing.com' : (c === 'T' ? 'TradingView' : (c === 'F' ? 'FRED' : (c === 'O' ? 'official statistics' : ''))));
 const N = D.labels.length;
 let s = 0, e = N - 1;
 { const i = D.labels.indexOf(D.defaultFrom); s = i >= 0 ? i : Math.max(0, N - 12); }
 const view = { labels:[], actuals:[], forecasts:[], previous:[], src:[], many:false };

 $('ttl').textContent = D.title;
 const noFc = D.actuals.some((a, i) => has(a) && !has(D.forecasts[i]));
 const key = (colour, text, round) => '<span><i style="background:' + colour + (round ? ';border-radius:50%' : '') + '"></i>' + text + '</span>';
 $('lgd').innerHTML = '<div class="keys">' + key(WHITE, 'As expected') + key(ORANGE, 'Forecast', true) + key(RED, 'Missed forecast') +
     key(BLUE, 'Beat forecast') +
     (has(D.target) ? '<span><i style="height:0;width:28px;border-top:2px dashed #fff"></i>Target ' + D.target + '%</span>' : '') + (noFc ? key(GREY, 'No forecast') : '') + '</div><div class="note">Red bar = missed forecast, blue bar = beat forecast</div>';
 (D.countries || []).forEach(c => $('ctry').add(new Option(c, c, false, c === D.country)));
 const parentBtn = k => window.parent.document.querySelector('.st-key-' + k + ' button');
 $('ctry').onchange = () => { const b = parentBtn('cpisel_' + $('ctry').value); if (b) b.click(); };
 if (D.relLabels) { $('lblL').textContent = D.relLabels[0]; $('lblN').textContent = D.relLabels[1]; }
 $('relL').textContent = D.latestRelease || 'N/A'; $('relN').textContent = D.nextRelease || 'N/A';
 $('src').textContent = (D.unitText || '').replace(/^./, c => c.toUpperCase()) + ' \u00b7 Source: ' + D.mainSource;

 // actual inside the end of each bar, forecast beside its dot
 const barLabels = { id:'barLabels', afterDatasetsDraw(ch) {
     if (view.many) return;
     const ctx = ch.ctx, ys = ch.scales.y; ctx.save(); ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
     ch.getDatasetMeta(0).data.forEach((bar, i) => {
         const a = view.actuals[i], f = view.forecasts[i];
         const fy = has(f) ? ys.getPixelForValue(f) : null;
         // white text, or dark where it sits on a white bar
         const ink = y => barColour(a, f) === WHITE && y > Math.min(bar.y, bar.base) && y < Math.max(bar.y, bar.base) ? '#101010' : WHITE;
         if (has(a)) {
             const up = a >= 0, tall = Math.abs(bar.y - ys.getPixelForValue(0)) >= 20;
             let y = tall ? bar.y + (up ? 11 : -11) : bar.y + (up ? -10 : 10);
             if (fy !== null && y > fy - 22 && y < fy + 13) y = fy + 15;      // keep clear of the dot and its label
             ctx.font = '600 12.5px Inter, "Segoe UI", sans-serif'; ctx.fillStyle = ink(y);
             ctx.fillText(short(a), bar.x, y);
         }
         if (fy !== null) {
             ctx.font = '500 12.5px Inter, "Segoe UI", sans-serif'; ctx.fillStyle = ink(fy - 13);
             ctx.fillText(short(f), bar.x, fy - 13);
         }
     }); ctx.restore(); } };

 const dsActual = { role: D.comparisonLabel ? '' : 'a', type:'bar', label:BAR_LABEL, data:[], backgroundColor:BLUE, borderWidth:0, order:2,
     barPercentage:0.7, categoryPercentage:1.0, maxBarThickness:56 };
 const dsForecast = { role: D.comparisonLabel ? '' : 'f', type:'line', label:LINE_LABEL, data:[], showLine:false, borderColor:ORANGE,
     backgroundColor:ORANGE, pointRadius:5, pointHoverRadius:6, pointBackgroundColor:ORANGE, pointBorderWidth:0, order:1 };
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
       x:{ grid:{ display:false }, border:{ color:'#45444c' },
           ticks:{ color:'#9d9da5', font:{ size:13 }, autoSkip:true, maxRotation:0 } },
       y:{ beginAtZero:true, grace:'12%', grid:{ color:c => c.tick.value === 0 ? '#45444c' : '#262626' }, border:{ display:false },
           title:{ display:true, text:'Core inflation, year on year', color:'#9d9da5', font:{ size:13, style:'italic' } },
           ticks:{ color:'#9d9da5', font:{ size:13 }, padding:8, callback:v => Number(v).toLocaleString(undefined, {maximumFractionDigits:DECIMALS}) + SUFFIX } }
     },
     plugins:{
       legend:{ display:false },
       tooltip:{ backgroundColor:'#101010', borderColor:'#555555', borderWidth:1, cornerRadius:0, padding:11,
           titleColor:'#ffffff', titleFont:{ size:14, weight:'700' }, titleMarginBottom:10,
           bodyColor:'#e5e7eb', bodyFont:{ size:14 }, bodySpacing:8, footerColor:'#e5e7eb', footerFont:{ size:14, weight:'400' }, footerMarginTop:12,
           boxWidth:6, boxHeight:6, boxPadding:6, usePointStyle:false, caretSize:0,
           filter:i => i.dataset.label !== 'Target' && i.raw !== null && i.raw !== undefined,
           callbacks:{ title:i => view.labels[i[0].dataIndex],
                       label:c => c.dataset.label + ': ' + Number(c.raw).toFixed(2) + SUFFIX,
                       labelColor:c => { const k = c.dataset.type === 'line' ? ORANGE : barColour(view.actuals[c.dataIndex], view.forecasts[c.dataIndex]); return { borderColor:k, backgroundColor:k, borderWidth:0 }; },
                       footer:i => i.length && has(view.previous[i[0].dataIndex]) ? 'Previous: ' + view.previous[i[0].dataIndex].toFixed(DECIMALS) + SUFFIX : '' } }
     } },
   plugins:[barLabels]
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
       : 'Bars = actual (blue beat, red missed, white as expected). Orange dots = forecast. ') +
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
   h += '</table><p style="margin:0;font-size:11.5px;color:#9ca3af">Stats cover the ' + PERIOD_LABEL + 's currently selected in the date range.</p>';
   {  // automated summary: rebuilt from the chart data every time the card loads / refreshes
     const CN = { USD:'the United States', CAD:'Canada', EUR:'Euro Area', GBP:'the United Kingdom', NZD:'New Zealand', AUD:'Australia', JPY:'Japan', CHF:'Switzerland' };
     const ctry = CN[D.country] || D.country || '';
     const nm = String(D.title).replace(/, ([^,]+)$/, ' ($1)');
     const A = D.actuals, F = D.forecasts, P = D.previous, LB = D.labels;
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
   chart.data.labels = view.labels;
   dsActual.backgroundColor = view.actuals.map((a, i) => barColour(a, view.forecasts[i]));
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
 const fit = () => { const f = window.frameElement; if (!f) return;
   f.style.height = Math.max(540, document.querySelector('.inf-card').offsetHeight + 4) + 'px'; };
 new ResizeObserver(fit).observe(document.querySelector('.inf-card'));
 if (!D.scrape) $('fetchBtn').style.display = 'none';
 $('fetchBtn').title = 'Fetch the latest ' + D.country + ' data from Investing.com';
 $('fetchBtn').onclick = () => { const b = parentBtn('cpiref_' + D.country); if (b) { $('fetchBtn').classList.add('spin'); b.click(); } };
 if (!D.scrapeTE) $('teBtn').style.display = 'none';
 $('teBtn').title = 'Fetch the latest ' + D.country + ' data from Trading Economics';
 $('teBtn').onclick = () => { const b = parentBtn('cpiteref_' + D.country); if (b) { $('teBtn').classList.add('spin'); b.click(); } };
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
    st.set_page_config(page_title=f"{NAME} YoY", layout="wide")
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
    [class*='st-key-cpiref_'], [class*='st-key-cpiteref_'], [class*='st-key-cpisel_'] {{ display:none !important; }}
    html body [data-testid='stMainBlockContainer'] {{ max-width:1500px !important; width:calc(100% - 3rem) !important;
        margin:3rem auto 2rem auto !important; padding:0 !important; }}
    html body [data-testid='stHeader'] {{ display:none !important; }}
    </style>""", unsafe_allow_html=True)

    clicked = [name for name, cfg in COUNTRIES.items() if st.button(cfg["code"], key=f"cpiref_{cfg['code']}")]

    te_clicked = [name for name, cfg in COUNTRIES.items() if st.button(cfg["code"], key=f"cpiteref_{cfg['code']}")]
    picked = [name for name, cfg in COUNTRIES.items() if st.button(cfg["code"], key=f"cpisel_{cfg['code']}")]
    if picked or clicked or te_clicked:
        st.session_state[f"{INDICATOR}_country"] = (picked or clicked or te_clicked)[0]
    selected = st.session_state.get(f"{INDICATOR}_country", "USA")
    datasets = {name: view(name, load(name)) for name in COUNTRIES}

    if clicked:
        with dot_spinner():
            try:
                refresh_investing(clicked)
            except Exception as exc:
                st.error(f"Investing.com refresh failed: {type(exc).__name__}: {exc}")
        for name in clicked:
            datasets[name] = view(name, load(name))
            for problem in datasets[name]["errors"]:
                if problem.startswith("Investing.com"):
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
    labels = D["labels"][:n] or [label(date.today().year, date.today().month)]
    actuals, forecasts = D["values"][:n] or [None], D["forecasts"][:n] or [None]
    code = D["code"]
    payload = {
        "title": CARD_TITLE, "name": NAME, "about": ABOUT, "labels": labels, "actuals": actuals,
        "forecasts": forecasts, "previous": D["previous"][:n] or [None], "src": D["src"][:n] or [""],
        "target": 2.5 if TARGET and code == "AUD" else TARGET, "valueDecimals": 2, "defaultFrom": "Jan 2025",
        "scrapeTE": D["country"] in TE_SLUGS, "teSummary": D["summary"],
        "country": code, "countries": [c["code"] for c in COUNTRIES.values()], "scrape": D["scrape"],
        "latestRelease": D["latest"] or "N/A", "nextRelease": D["next"] or "N/A",
        "unitText": "% change, year on year", "mainSource": D["source"] or "No data saved yet", "noGap": True,
        "sourceLine": D["source"], "nForecast": sum(v is not None for v in forecasts), "fetchedAt": D["scraped"],
        "note": "Values are read from the files in Inflation Data History.",
    }
    st.components.v1.html(CARD.replace("__PAGE_BG__", PAGE_BG).replace("__PAYLOAD__", json.dumps(payload).replace("</", "<\\/")),
                          height=580, scrolling=False)


if __name__ in ("__main__", "inflation_page"):
    main()