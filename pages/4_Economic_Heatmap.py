"""Asset Scorecard: one symbol broken down.

Standalone page. It does not import top_setups.py, so either page can be moved, edited or deleted without touching
the other. It carries its own copy of the Top Setups scoring rules: if you change a rule in top_setups.py, make the
same change in the scoring section below.

Data:
  Prices ........... Yahoo (charts and seasonality)
  Macro ............ your macro JSON files, updated from the Trading Economics calendar
  2-year yields .... the files in the "2 Year Yield History" folder (21-day SMA)
  Positioning ...... CFTC COT, Dukascopy and FXBankForecast sentiment

Run:      streamlit run asset_scorecard.py
Install:  pip install streamlit requests pandas numpy yfinance selenium
          (selenium and Chrome are needed for the Dukascopy sentiment and the Trading Economics calendar)
"""
import atexit
import importlib.util
import json
import math
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import streamlit as st

try:
    from streamlit.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx
except ImportError:                                # older Streamlit: threads still work, just without the context
    add_script_run_ctx = get_script_run_ctx = None

# ================================================================== data + scoring (own copy of the Top Setups logic)
COT_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"   # legacy report, futures only
YIELD_FOLDER = "2 Year Yield History"      # holds yield_2y_<country>.json, e.g. yield_2y_australia.json
YIELD_SMA_DAYS = 21                        # the interest-rate signal: 2-year yield against its 21-day average
MAX_AGE_MONTHS = 7            # an older reading is treated as stale and scores 0
SCORE_VERSION = 3            # same as top_setups.py: bump whenever scoring rules change
COT_FLAT = 0.5               # weekly change in speculator long% below this counts as no change (0)
COT_STRONG = 2.0             # weekly change at or above this counts as a strong move (+-2)
CROWD_MILD = 60              # retail long% above 60 scores -1, below 40 scores +1: contrarian (max score is 1)
DELTA_DAYS = 30               # look-back for the 1 Month Change column
COT_LAG_DAYS = 3              # Tuesday positions are published on Friday
WEEKLY_LAG_DAYS = 5           # weekly claims: week ending -> release
# days from the start of the period to the release, same table as the ANV Bias Monitor
RELEASE_LAG_DAYS = {"gdp": 60, "mpmi": 32, "spmi": 34, "retail": 46, "conf": 28, "cpi": 44, "ppi": 45,
                    "pce": 58, "rate": 14, "nfp": 35, "unemp": 35, "claims": 35, "adp": 33, "jolts": 63}

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
HERE = Path(__file__).resolve().parent


def env_value(name):
    """A setting from the environment, else from a NAME=value line in the .env file beside this script, else ""."""
    if os.getenv(name):
        return os.environ[name]
    try:
        lines = (HERE / ".env").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return ""
    for line in lines:
        key, found, value = line.partition("=")
        if found and key.strip() == name:
            return value.strip().strip("\"'")
    return ""


API_TOKEN = env_value("COT_API_TOKEN")      # optional; kept in .env, not in this file

# ------------------------------------------------------------------ symbols
CCY_COUNTRY = {"USD": "usa", "EUR": "euro_area", "GBP": "united_kingdom", "JPY": "japan",
               "AUD": "australia", "NZD": "new_zealand", "CAD": "canada", "CHF": "switzerland"}
ORDER = ["EUR", "GBP", "AUD", "NZD", "USD", "CAD", "CHF", "JPY"]      # market quoting convention
PAIRS = [a + b for i, a in enumerate(ORDER) for b in ORDER[i + 1:]]

# symbol: (group, Yahoo ticker, CFTC contract code or None)
# groups: us_index / foreign_index / energy (strong data = bullish), precious (strong US data = bearish)
ASSETS = {"DOW": ("us_index", "^DJI", "124603"), "SPX500": ("us_index", "^GSPC", "13874A"),
          "NASDAQ": ("us_index", "^NDX", "209742"), "RUSSELL": ("us_index", "^RUT", "239742"),
          "NIKKEI": ("foreign_index", "^N225", "240743"), "DAX": ("foreign_index", "^GDAXI", None),
          "FTSE100": ("foreign_index", "^FTSE", None),
          "GOLD": ("precious", "GC=F", "088691"), "SILVER": ("precious", "SI=F", "084691"),
          "UKOIL": ("energy", "BZ=F", "06765T")}
INDEX_CCY = {"NIKKEI": "JPY", "DAX": "EUR", "FTSE100": "GBP"}
CATEGORY = {"fx": "Forex", "ccy": "Currencies", "us_index": "Indices", "foreign_index": "Indices",
            "precious": "Commodities", "energy": "Commodities"}
CURRENCIES = ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"]   # solo currency rows
# Price used for USD's own Trend and Seasonality: "basket" = USD against all 7 dollar pairs (equal weight),
# or one pair such as "USDCAD" to follow that pair alone.
USD_TECH = "basket"
RETAIL_URL = "https://fxbankforecast.com/retail-positioning"           # scraped live on every page load
RETAIL_NAME = {"XAUUSD": "GOLD", "XAGUSD": "SILVER", "BRENT": "UKOIL"}   # FXBankForecast name -> our symbol
DUKASCOPY_URL = "https://www.dukascopy.com/swiss/english/marketwatch/sentiment/"   # primary retail source
DUKASCOPY_DEBUG = Path(__file__).resolve().parent / "dukascopy_debug.txt"           # what Chrome saw on the last read
DUKASCOPY_NAME = {"XAUUSD": "GOLD", "XAGUSD": "SILVER", "BRENT.CMDUSD": "UKOIL", "USA30.IDXUSD": "DOW",
                  "USA500.IDXUSD": "SPX500", "USATECH.IDXUSD": "NASDAQ", "USSC2000.IDXUSD": "RUSSELL",
                  "JPN.IDXJPY": "NIKKEI", "DEU.IDXEUR": "DAX", "GBR.IDXGBP": "FTSE100"}
SHOW_BROWSER = False         # False: Chrome runs hidden. True: a window opens so you can watch the clicks
BROWSER_PAUSE_SECONDS = 1    # how long each step stays on screen when the window is visible
REVERSE_PROVIDERS = True     # True: currency rows are reversed like pairs. False: they follow the providers' direction
CCY_COT = {"USD": "098662", "EUR": "099741", "GBP": "096742", "JPY": "097741",
           "AUD": "232741", "NZD": "112741", "CAD": "090741", "CHF": "092741"}

COLUMNS = [("trend", "Trend", "Technical"), ("season", "Seasonality", "Technical"),
           ("cot", "COT", "Sentiment"), ("crowd", "Crowd Sentiment", "Sentiment"),
           ("gdp", "GDP", "Economic Growth"), ("mpmi", "mPMI", "Economic Growth"),
           ("spmi", "sPMI", "Economic Growth"), ("retail", "Retail Sales", "Economic Growth"),
           ("conf", "Cnsmr Conf", "Economic Growth"),
           ("cpi", "CPI YoY", "Inflation"), ("ppi", "PPI YoY", "Inflation"), ("pce", "PCE YoY", "Inflation"),
           ("rate", "Interest Rates", "Inflation"),
           ("nfp", "NFP", "Jobs Market"), ("unemp", "Unemploy. Rate", "Jobs Market"),
           ("claims", "Unemploy. Claims", "Jobs Market"), ("adp", "ADP", "Jobs Market"),
           ("jolts", "JOLTS", "Jobs Market")]

# column -> (preferred file prefixes, must match, must not match). File name = <prefix>_<country>.json
FILE_RULES = {
    "gdp": (["gdp_growth_rate_qoq"], r"gdp", r"yoy|annual|deflator|price"),
    "mpmi": (["manufacturing_pmi"], r"manufacturing|mpmi|mfg", r"non_?manufacturing|production|sales"),
    "spmi": (["services_pmi"], r"service|spmi|non_?manufacturing", r"inflation|cpi"),
    "retail": (["retail_sales_yoy", "retail_sales"], r"retail", r"core|ex_|mom"),
    "conf": (["consumer_confidence"], r"confidence|consumer_sentiment", r"business"),
    "cpi": (["cpi_yoy"], r"cpi", r"core|mom|trimmed"),
    "ppi": (["ppi_yoy", "ppi"], r"ppi", r"core|mom|input"),
    "pce": (["pce_yoy", "core_pce_yoy", "core_pce", "pce"], r"pce", r"mom|spending"),
    "rate": (["interest_rate"], r"interest_rate|rate_decision", r"inflation|unemployment"),
    "nfp": (["nfp", "non_farm_payrolls", "nonfarm_payrolls"], r"nfp|non_?farm|payroll|employment_change", r"adp"),
    "unemp": (["unemployment_rate"], r"unemployment_rate", r"claims"),
    "claims": (["unemployment_claims", "initial_jobless_claims", "jobless_claims"], r"claims", r"continuing"),
    "adp": (["adp", "adp_employment_change"], r"adp", r"$^"),
    "jolts": (["jolts", "jolts_job_openings", "job_openings"], r"jolt|job_opening", r"$^"),
}
US_ONLY = ("pce", "nfp", "claims", "adp", "jolts")
RETAIL_YOY = tuple(c for c in CCY_COUNTRY if c not in ("USD", "AUD", "CAD", "GBP", "NZD", "JPY", "EUR", "CHF"))   # these would score YoY (none now); NZD scores QoQ, the others MoM
# score history uses MoM from these releases on, and YoY before them
RETAIL_MOM_FROM = {"USD": date(2026, 12, 17), "AUD": date(2026, 11, 30), "CAD": date(2026, 12, 18), "GBP": date(2026, 12, 18), "NZD": date(2026, 11, 22), "JPY": date(2026, 11, 29), "EUR": date(2026, 12, 4), "CHF": date(2026, 12, 1)}
# scores saved before these days were still worked out on YoY
RETAIL_CHANGED = {"USD": date(2026, 12, 25), "AUD": date(2026, 12, 25), "CAD": date(2026, 12, 25),
                  "GBP": date(2026, 12, 26), "NZD": date(2026, 12, 26), "JPY": date(2026, 12, 26), "EUR": date(2026, 12, 26), "CHF": date(2026, 12, 26)}
INFLATION = ("cpi", "ppi", "pce")
LOWER_IS_STRONG = ("unemp", "claims")
FOLDERS = ["Economic Growth", "Inflation Data History", "Labour Data History", "Labor Data History"]


def sign(x):
    return int(x > 0) - int(x < 0)              # int() so numpy numbers work too


def date_key(lab):
    """(year, month, day) for a monthly 'Nov 2026' or a weekly 'Dec 05 2026' label."""
    parts = lab.split()
    return int(parts[-1]), MONTHS.index(parts[0]), int(parts[1]) if len(parts) == 3 else 0


def ym(lab):
    y, m, _ = date_key(lab)
    return y * 12 + m


# ------------------------------------------------------------------ macro files
@st.cache_resource(show_spinner=False)
def find_files():
    """{(file prefix, country slug): [paths]} for every data file in the history folders."""
    countries = "|".join(CCY_COUNTRY.values())
    found = {}
    for name in FOLDERS:
        for folder in [HERE / name, HERE.parent / name, *HERE.glob(f"*/{name}"), *HERE.parent.glob(f"*/{name}")]:
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("*.json")):
                hit = re.match(rf"^(.+?)_({countries})\.json$", path.name.lower())
                if hit and not hit[1].endswith("_v2"):
                    paths = found.setdefault((hit[1], hit[2]), [])
                    if path.resolve() not in paths:
                        paths.append(path.resolve())
    return found


# Initial jobless claims: TradingView only, from the file of the Initial Unemployment Claims page
CLAIMS_FILE = HERE.parent / "Labor Market" / "initial_jobless_claims_usa.json"


def tradingview_only(raw):
    return {"sources": {"TradingView": (raw.get("sources") or {}).get("TradingView", {})}}


USD_ISM_FILES = {"mpmi": ["ism_manufacturing_pmi", "ism_manufacturing", "manufacturing_pmi_ism", "ism_mpmi"],
                 "spmi": ["ism_services_pmi", "ism_services", "ism_non_manufacturing_pmi", "ism_non_manufacturing",
                          "services_pmi_ism", "ism_spmi"]}


USD_ISM_NAME = {"mpmi": r"ism.*manufactur|manufactur.*ism", "spmi": r"ism.*(service|non_?manufactur)|(service|non_?manufactur).*ism"}


USD_GENERIC_PMI = {"mpmi": "manufacturing_pmi", "spmi": "services_pmi"}     # the Economics page's generic file names


def _is_sp_global(path):
    """True when a USD PMI file holds S&P Global data. S&P figures are saved as staged Flash / Final releases; the ISM
    series has no stages. Unreadable files count as S&P, so they are never used by mistake."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return True
    if not isinstance(raw, dict):
        return True
    if re.search(r"flash|final|s&p|spglobal|markit", " ".join(raw.get("sources") or {}), re.I):
        return True
    match = raw.get("match")
    return isinstance(match, dict) and any(v.get("stage") for v in match.values() if isinstance(v, dict))


def pick_file(files, column, country, day=None):
    preferred, must, must_not = FILE_RULES[column]
    if column == "claims" and CLAIMS_FILE.is_file():
        return [CLAIMS_FILE]
    mom_ccy = next((c for c in RETAIL_MOM_FROM if column == "retail" and country == CCY_COUNTRY[c]), None)
    old_mom = mom_ccy is not None and day is not None and day < RETAIL_MOM_FROM[mom_ccy]
    if mom_ccy and not old_mom:                                     # now: the MoM file, never the YoY one
        options = [p for p, c in files if c == country and re.search(r"retail", p)
                   and re.search(r"qoq" if mom_ccy == "NZD" else r"mom", p) and not re.search(r"core|ex_|control", p)]
        if options:
            return files[(min(options, key=len), country)]
        return files.get(("retail_sales", country)) if mom_ccy == "USD" else None
    if old_mom or (column == "retail" and country in {CCY_COUNTRY[c] for c in RETAIL_YOY}):   # YoY file only
        options = [p for p, c in files if c == country and re.search(r"retail", p) and re.search(r"yoy", p)
                   and not re.search(r"core|ex_", p)]
        return files[(min(options, key=len), country)] if options else None
    if country == CCY_COUNTRY["USD"]:                        # USD PMIs: the ISM series, never S&P Global
        for prefix in USD_ISM_FILES.get(column, []):
            if (prefix, country) in files:
                return files[(prefix, country)]
        if column in USD_ISM_FILES:                          # any other file named for ISM ...
            named = [p for p, c in files if c == country and re.search(USD_ISM_NAME[column], p)]
            if named:
                return files[(min(named, key=len), country)]
            # ... else the generic <manufacturing|services>_pmi_usa.json, but only when it is not S&P Global data
            generic = [p for p in files.get((USD_GENERIC_PMI[column], country), []) if not _is_sp_global(p)]
            return generic or None
    for prefix in preferred:
        if (prefix, country) in files:
            return files[(prefix, country)]
    options = [p for p, c in files if c == country and re.search(must, p) and not re.search(must_not, p)]
    return files[(min(options, key=len), country)] if options else None


def released_by(lab, column, day):
    """True when the release for period `lab` was already out on `day` (estimated from its usual lag)."""
    y, m, d = date_key(lab)
    lag = WEEKLY_LAG_DAYS if d else RELEASE_LAG_DAYS[column]
    return date(y, m + 1, d or 1) + timedelta(days=lag) <= day


def newest_copy(paths, column=None, as_of=None):
    """(path, reading) of the copy with the newest value, when a file exists in more than one folder."""
    best = paths[0], latest_reading(paths[0], column, as_of)
    for path in paths[1:]:
        reading = latest_reading(path, column, as_of)
        if reading and (not best[1] or date_key(reading["label"]) > date_key(best[1]["label"])):
            best = path, reading
    return best


def combine(raw):
    """{'Mon YYYY': [actual, forecast]} with the same source priority your pages use."""
    sources = raw.get("sources") or {}
    rows = {}

    def fill(target, names):
        for name in names:
            for lab, pair in sources.get(name, {}).items():
                row = target.setdefault(lab, [None, None])
                for i in (0, 1):
                    if row[i] is None:
                        row[i] = pair[i]

    final, flash = {}, {}
    fill(final, ["TradingView (Final)", "Investing.com (Final)"])
    fill(flash, ["TradingView (Flash)", "Investing.com (Flash)"])
    rows.update(final)
    for lab, row in flash.items():              # a released Final replaces the Flash completely
        if lab not in rows or rows[lab][0] is None:
            rows[lab] = row
    fill(rows, ["TradingView", "Investing.com", "TradingView (unstaged)", "Investing.com (unstaged)",
                "FRED", "Official", "TradingView symbol", "RBNZ", "Saved history"])
    fill(rows, list(sources))                   # any other source (ABS, ...) fills what is still empty
    match = raw.get("match")                    # the file's own chosen actual wins, as in the ANV Bias Monitor
    for lab, val in (match.items() if isinstance(match, dict) else []):
        if isinstance(val, dict):
            val = next((val[f] for f in ("used", "actual", "value", "close") if val.get(f) is not None), None)
        elif isinstance(val, (list, tuple)):
            val = val[0] if val else None
        try:
            date_key(lab)
            val = float(re.sub(r"[^0-9.\-+]", "", str(val)))
        except (ValueError, IndexError):
            continue
        rows.setdefault(lab, [None, None])[0] = val
    for lab, pair in sources.get("Revised release", {}).items():   # a 2nd / Final estimate replaces older ones
        row = rows.setdefault(lab, [None, None])
        row[0] = pair[0]
        if pair[1] is not None:
            row[1] = pair[1]
    return rows


@st.cache_resource(ttl=3600, show_spinner=False)
def _file_rows(path, mtime):
    """Parsed rows of one macro file. Keyed on the file's modified time, so an edited file is read again."""
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return combine(tradingview_only(raw) if Path(path).name == CLAIMS_FILE.name else raw)


@st.cache_resource(ttl=3600, show_spinner=False)
def _file_dates(path, mtime):
    """{label: release day} when the JSON file itself records it. Looks in a top-level block such as "release_dates"
    ({"Nov 2026": "2026-12-16"}) and in a third value of any source entry ([actual, forecast, "2026-12-16"])."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    out = {}

    def put(lab, val):
        try:
            date_key(lab)
            out.setdefault(lab, date.fromisoformat(str(val)[:10]))
        except (ValueError, IndexError, TypeError):
            pass

    if isinstance(raw, dict):
        for key in ("release_dates", "release_date", "released", "release_days", "dates"):
            block = raw.get(key)
            if isinstance(block, dict):
                for lab, val in block.items():
                    put(lab, val)
        for block in (raw.get("sources") or {}).values():
            if isinstance(block, dict):
                for lab, pair in block.items():
                    if isinstance(pair, (list, tuple)) and len(pair) > 2 and pair[2]:
                        put(lab, pair[2])
    return out


@st.cache_resource(ttl=3600, show_spinner=False)
def _file_release_days(path, mtime):
    """(latest, next) release days from the file's own "dates" block ({"latest": "2026-12-01", "next": "2027-01-05"}),
    at the top level or under "sync". "latest" is the day the newest actual came out, "next" the next release."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None, None
    blocks = [raw.get("dates"), (raw.get("sync") or {}).get("dates")] if isinstance(raw, dict) else []
    out = {}
    for block in blocks:
        for key in ("latest", "next"):
            try:
                if isinstance(block, dict) and block.get(key) and key not in out:
                    out[key] = date.fromisoformat(str(block[key])[:10])
            except ValueError:
                pass
    return out.get("latest"), out.get("next")


def latest_reading(path, column=None, as_of=None):
    """Newest released value in a file: {'label', 'actual', 'forecast', 'rows'} or None."""
    try:
        rows = _file_rows(str(path), path.stat().st_mtime)
        released = sorted((lab for lab, v in rows.items() if v[0] is not None
                           and (as_of is None or released_by(lab, column, as_of))), key=date_key)
    except Exception:
        return None
    if not released:
        return None
    lab = released[-1]
    values = [rows[l][0] for l in released]
    reading = {"label": lab, "actual": rows[lab][0], "forecast": rows[lab][1],
               "previous": values[-2] if len(values) > 1 else None, "rows": values}
    try:
        day = _file_dates(str(path), path.stat().st_mtime).get(lab)
    except OSError:
        day = None
    latest_day, next_day = _file_release_days(str(path), path.stat().st_mtime) if path.exists() else (None, None)
    if not day and latest_day and column in RELEASE_LAG_DAYS:
        first, last = release_window(column, lab)         # the file's "latest" day counts only if it fits this period
        if first <= latest_day <= last:
            day = latest_day
    if day:
        reading["released"] = (day, "file")
    if next_day and next_day > (day or date.min):
        reading["next"] = next_day
    return reading


def benchmark(reading):
    """What the actual is compared with: the forecast, or the previous release when there is no forecast."""
    if reading["forecast"] is not None:
        return reading["forecast"], "forecast"
    return reading["previous"], "previous"


# Used only while no calendar release is saved: currency -> reading taken from the Trading Economics page
RETAIL_FALLBACK = {"JPY": {"label": "Oct 2026", "actual": 1.8, "forecast": 0.5, "previous": -0.6, "rows": [-0.6, 1.8],
                           "released": (date(2026, 11, 29), "Trading Economics"), "name": "Retail Sales MoM"},
                   "EUR": {"label": "Oct 2026", "actual": 0.4, "forecast": 0.4, "previous": -0.7, "rows": [-0.7, 0.4],
                           "released": (date(2026, 12, 4), "Trading Economics"), "name": "Retail Sales MoM"},
                   "CHF": {"label": "Oct 2026", "actual": 1.2, "forecast": -0.4, "previous": -0.3, "rows": [-0.3, 1.2],
                           "released": (date(2026, 12, 1), "Trading Economics"), "name": "Retail Sales MoM"}}


def retail_mom(ccy, day):
    """The MoM (NZD: QoQ) retail reading known on `day`, from the saved Trading Economics releases, or None."""
    events = [e for e in saved_te_events([ccy]).get(ccy, [])
              if PREFER_TE[("retail", ccy)].search(e["title"]) and e.get("actual") is not None
              and e.get("refdate") and str(e.get("time"))[:10] <= day.isoformat()]
    if not events:
        saved = RETAIL_FALLBACK.get(ccy)
        return dict(saved) if saved and saved["released"][0] <= day else None
    e = max(events, key=lambda x: str(x["time"]))
    period = date.fromisoformat(str(e["refdate"])[:10])
    return {"label": _period_label("retail", period), "actual": e["actual"], "forecast": e.get("forecast"),
            "previous": e.get("previous"), "rows": [v for v in (e.get("previous"), e["actual"]) if v is not None],
            "released": (date.fromisoformat(str(e["time"])[:10]), TE_SOURCE), "name": e["title"]}


def chart_claims():
    """Latest release exactly as the Initial Unemployment Claims chart shows it, using that page's own code."""
    page = HERE / "37_Initial_Unemployment_Claims.py"
    ns = {"__name__": "claims_chart", "__file__": str(page)}
    code = page.read_text(encoding="utf-8-sig").rsplit("main()", 1)[0]      # everything except drawing the page
    exec(compile(code, str(page), "exec"), ns)
    view = ns["sync_country"]("USA")                    # the chart's data; asks TradingView when 5 minutes old
    shown = [(lab, a, f) for lab, a, f in zip(view["labels"], view["values"], view["forecasts"]) if a is not None]
    label, actual, forecast = shown[-1]
    previous = view["prev"].get(label, shown[-2][1])
    reading = {"label": label, "actual": actual, "forecast": forecast, "previous": previous,
               "rows": [a for _, a, _ in shown]}
    dates = ns["load"]("USA")["dates"]
    if dates.get("latest"):
        reading["released"] = (date.fromisoformat(dates["latest"]), "TradingView")
    if dates.get("next"):
        reading["next"] = date.fromisoformat(dates["next"])
    return reading


def load_macro(today=None):
    """{(column, currency): reading} plus a report of what was found.
    With `today` set, only releases already out on that day are used."""
    as_of, today = today, today or date.today()
    now = today.year * 12 + today.month - 1
    files = find_files()
    data, report = {}, []
    for column in FILE_RULES:
        for ccy, country in CCY_COUNTRY.items():
            if column in US_ONLY and ccy != "USD":
                continue
            paths = pick_file(files, column, country, as_of)
            path, reading = newest_copy(paths, column, as_of) if paths else (None, None)
            status = "ok"
            if not path:
                status = "NO FILE"
            elif not reading:
                status = "NO VALUES"
            elif column != "rate" and now - ym(reading["label"]) > MAX_AGE_MONTHS:
                status = "STALE (scores 0)"
            elif column != "rate" and benchmark(reading)[0] is None:
                status = "NO FORECAST OR PREVIOUS (scores 0)"
            if reading and not status.startswith("STALE"):
                if column == "retail" and ccy in RETAIL_YOY:
                    reading["name"] = "Retail Sales YoY"
                data[(column, ccy)] = reading
            if column == "retail" and ccy in ("AUD", "CAD", "GBP", "NZD", "JPY", "EUR", "CHF") and today >= RETAIL_MOM_FROM[ccy]:
                mom = retail_mom(ccy, today)                  # Trading Economics release (live page and history)
                have = data.get((column, ccy))
                if mom and (not have or date_key(mom["label"]) >= date_key(have["label"])):
                    data[(column, ccy)] = mom
            report.append({"Column": column, "Currency": ccy, "Status": status,
                           "Period": reading["label"] if reading else "",
                           "Actual": reading["actual"] if reading else None,
                           "Forecast": reading["forecast"] if reading else None,
                           "Previous": reading["previous"] if reading else None,
                           "Compared with": benchmark(reading)[1] if reading and column != "rate" else "",
                           "File": f"{path.parent.name}/{path.name}" if path else ""})
    if as_of is None:                                    # claims: the same figures as the claims chart
        try:
            data[("claims", "USD")] = chart_claims()
        except Exception as exc:
            st.warning(f"Jobless claims chart data could not be read: {type(exc).__name__}: {str(exc)[:100]}")
    return data, report


def surprise(data, column, ccy):
    """+1 if the release is good for that currency, -1 if bad, 0 if in line or unknown; and an explanation."""
    r = data.get((column, ccy))
    value, kind = benchmark(r) if r else (None, "")
    if value is None:
        return 0, f"{ccy}: no data to compare"
    s = sign(round(r["actual"] - value, 4))
    if column in LOWER_IS_STRONG:
        s = -s
    return s, f"{ccy} {r['label']}: actual {r['actual']:g} vs {kind} {value:g} ({s:+d})"


def rate_trend(data, ccy):
    """+1 if the central bank's last move was a hike, -1 if a cut."""
    r = data.get(("rate", ccy))
    if not r:
        return 0, f"{ccy}: no rate file"
    values = r["rows"]
    for i in range(len(values) - 1, 0, -1):
        if values[i] != values[i - 1]:
            s = sign(values[i] - values[i - 1])
            return s, f"{ccy} {r['actual']:g}%, last move {'hike' if s > 0 else 'cut'}"
    return 0, f"{ccy} {r['actual']:g}%, no change on file"


def real_rate(data, ccy):
    """(policy rate - CPI YoY, explanation), or (None, why) when either number is missing."""
    r, c = data.get(("rate", ccy)), data.get(("cpi", ccy))
    if not r or not c:
        return None, f"{ccy}: no {'rate' if not r else 'CPI'} data for real rate"
    real = r["actual"] - c["actual"]
    return real, f"{ccy} real rate {real:+.2f}% (rate {r['actual']:g}% - CPI {c['actual']:g}% {c['label']})"


# ------------------------------------------------------------------ release dates (TradingView, then Investing.com)
# The data files hold the period and the figures but not the day they were published, so that day is looked up in the
# economic calendars. TradingView is asked first, then Investing.com, each only for what the one before it did not have.
# (The Trading Economics API is no longer used here: it answers 410 Gone.)
# Dates found are kept in release_dates_cache.json, so each release is looked up only once.
TE_COUNTRY = {"USD": "united states", "EUR": "euro area", "GBP": "united kingdom", "JPY": "japan",
              "AUD": "australia", "NZD": "new zealand", "CAD": "canada", "CHF": "switzerland"}
TV_CALENDAR_URL = "https://economic-calendar.tradingview.com/events"
INV_CALENDAR_URL = "https://endpoints.investing.com/pd-instruments/v1/calendars/economic/events/occurrences"
TV_COUNTRY = {"USD": "US", "EUR": "EU", "GBP": "GB", "JPY": "JP", "AUD": "AU", "NZD": "NZ", "CAD": "CA", "CHF": "CH"}
INV_COUNTRY = {"USD": 5, "EUR": 72, "GBP": 4, "JPY": 35, "AUD": 25, "NZD": 43, "CAD": 6, "CHF": 12}
DATE_CACHE = HERE / "release_dates_cache.json"
BROWSER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                 "Chrome/131.0.0.0 Safari/537.36")
# column -> (title must match, title must not match). Titles are compared in lower case without punctuation.
CALENDAR_TITLES = {
    "gdp": (r"\bgdp\b.*\bqoq\b", r"yoy|price|deflator|sales|capital|consumption|demand"),
    "mpmi": (r"manufacturing pmi|business ?nz pmi|manufacturing index pmi", r"non manufacturing|services|caixin"),
    "spmi": (r"services pmi|non manufacturing pmi|\bpsi\b|services index", r"caixin"),
    "retail": (r"retail sales", r"core|\bex\b|yoy|control"),
    "conf": (r"consumer confidence|consumer sentiment|\bgfk\b", r"expectations|conditions"),
    "cpi": (r"inflation rate.*yoy|\bcpi\b.*\byoy\b", r"core|trimmed|median|tokyo|harmoni|\bex\b"),
    "ppi": (r"\bppi\b|producer price|producer and import", r"core|input|\bmom\b|\bex\b|^ppi$"),
    "pce": (r"\bpce price.*\byoy\b", r"spending"),
    "nfp": (r"non ?farm payrolls|employment change", r"\badp\b|private|government|manufacturing"),
    "unemp": (r"unemployment rate", r"youth|\bu ?6\b|harmoni"),
    "claims": (r"initial jobless claims", r"average|continuing|4 week"),
    "adp": (r"\badp\b", r"weekly"),
    "jolts": (r"\bjolts?\b", r"quits"),
}


def _number(value):
    try:
        return float(re.sub(r"[,%$£€¥\s]", "", str(value)).rstrip("KMBT"))
    except (TypeError, ValueError):
        return None


def _local_day(stamp):
    """Calendar times are UTC; show the day on this computer's clock."""
    moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    if moment.tzinfo is None:                      # Trading Economics gives UTC without a zone mark
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().date()


def _month_of(text):
    """Month number from a reference period such as '2026-11-30T..', 'Nov' or 'Dec/05'; None when not given."""
    text = str(text or "")
    iso = re.match(r"\d{4}-(\d{2})", text)
    if iso:
        return int(iso[1])
    for i, name in enumerate(MONTHS, 1):
        if name.lower() in text.lower():
            return i
    q = re.search(r"q([1-4])", text.lower())
    return int(q[1]) * 3 if q else None


@st.cache_data(show_spinner=False)
def fetch_tv_events(currency, start, end):
    r = requests.get(TV_CALENDAR_URL, timeout=15,
                     params={"from": f"{start}T00:00:00.000Z", "to": f"{end}T23:59:59.000Z",
                             "countries": TV_COUNTRY[currency]},
                     headers={"User-Agent": BROWSER_AGENT, "Origin": "https://www.tradingview.com",
                              "Referer": "https://www.tradingview.com/"})
    r.raise_for_status()
    return [{"title": e.get("title") or e.get("indicator") or "", "time": e.get("date"),
             "actual": _number(e.get("actual")), "month": _month_of(e.get("referenceDate") or e.get("period"))}
            for e in r.json()["result"]]


@st.cache_data(show_spinner=False)
def fetch_inv_events(currency, start, end):
    r = requests.get(INV_CALENDAR_URL, timeout=15,
                     params={"domain_id": 1, "limit": 500, "country_ids": INV_COUNTRY[currency],
                             "start_date": f"{start}T00:00:00.000Z", "end_date": f"{end}T23:59:59.000Z"},
                     headers={"User-Agent": BROWSER_AGENT, "Accept": "application/json"})
    r.raise_for_status()
    body = r.json()
    names = {}
    for e in body["events"]:                      # the name can be split over several fields, so join them
        names[e.get("event_id")] = " ".join(str(v) for k, v in e.items() if isinstance(v, str)
                                            and re.search(r"name|title|suffix|translated|link", k))
    return [{"title": names.get(o.get("event_id"), ""), "time": o.get("occurrence_time"),
             "actual": _number(o.get("actual")), "month": _month_of(o.get("reference_period"))}
            for o in body["occurrences"]]


def release_window(column, label):
    """(first day, last day) between which the figure for period `label` can have been published."""
    y, m, d = date_key(label)
    if d:                                          # weekly: the label is the week ending
        start = date(y, m + 1, d)
        return start + timedelta(days=1), start + timedelta(days=13)
    start = date(y, m + 1, 1)
    return start + timedelta(days=10), start + timedelta(days=RELEASE_LAG_DAYS[column] + 75)


USD_CALENDAR = {"mpmi": (r"\bism\b.*manufacturing", r"non manufacturing|services"),
                "spmi": (r"\bism\b.*(services|non manufacturing)", r"^$")}


def match_release(events, column, reading, ccy=None):
    """Release day of this reading among calendar events, or None. An equal actual wins over the period alone."""
    must, must_not = USD_CALENDAR.get(column, CALENDAR_TITLES[column]) if ccy == "USD" else CALENDAR_TITLES[column]
    first, last = release_window(column, reading["label"])
    _, month, weekly = date_key(reading["label"])
    month += 1
    equal, same_period = [], []
    for e in events:
        title = " ".join(re.sub(r"[^a-z0-9]+", " ", e["title"].lower()).split())
        if e["actual"] is None or not e["time"] or not re.search(must, title) or re.search(must_not, title):
            continue
        day = _local_day(e["time"])
        if not first <= day <= min(last, date.today()):
            continue
        if not weekly and e["month"]:
            wrong = ((e["month"] - 1) // 3 != (month - 1) // 3) if column == "gdp" else e["month"] != month
            if wrong:
                continue
        # claims, payrolls and openings are stored in different units from one source to another
        if any(abs(e["actual"] * k - reading["actual"]) <= 1e-6 * max(1.0, abs(reading["actual"]))
               for k in (1, 1e3, 1e6, 1e-3, 1e-6)):
            equal.append(day)
        elif e["month"] or weekly:
            same_period.append(day)
    found = equal or same_period
    return max(found) if found else None


def add_release_dates(data):
    """Sets reading['released'] = (day, source) on every macro reading. Returns the problems met, if any."""
    try:
        cache = json.loads(DATE_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    todo = []
    for (column, ccy), reading in data.items():
        if column not in CALENDAR_TITLES or reading.get("released"):
            continue
        key = f"{column}|{ccy}|{reading['label']}|{reading['actual']:g}"
        if key in cache:
            reading["released"] = (date.fromisoformat(cache[key][0]), cache[key][1])
        else:
            todo.append((key, column, ccy, reading))

    errors, changed = {}, False
    for source, fetch in (("TradingView", fetch_tv_events), ("Investing.com", fetch_inv_events)):
        left = []
        for key, column, ccy, reading in todo:
            day = None
            if source not in errors:               # a source that refused once is not asked again this run
                try:
                    first, last = release_window(column, reading["label"])
                    events = []
                    start = first
                    while start <= min(last, date.today()):        # short spans keep each answer complete
                        end = start + timedelta(days=30)
                        events += fetch(ccy, start.isoformat(), min(end, date.today()).isoformat())
                        start = end + timedelta(days=1)
                    day = match_release(events, column, reading, ccy)
                except Exception as exc:
                    errors[source] = f"{type(exc).__name__}: {str(exc)[:120]}"
            if day:
                reading["released"] = (day, source)
                cache[key] = [day.isoformat(), source]
                changed = True
            else:
                left.append((key, column, ccy, reading))
        todo = left
    if changed:
        try:
            DATE_CACHE.write_text(json.dumps(cache, indent=1), encoding="utf-8")
        except OSError:
            pass
    return [f"{name} calendar: {text}" for name, text in errors.items()]


def estimate_release(label, column):
    """Usual release day of period `label`, from the same lag table the scoring uses."""
    y, m, d = date_key(label)
    lag = WEEKLY_LAG_DAYS if d else RELEASE_LAG_DAYS.get(column, 45)
    return date(y, m + 1, d or 1) + timedelta(days=lag)


def _nb(day):
    """'Dec 15' with a non-breaking space, so a date never splits over two lines."""
    return f"{day:%b %d}".replace(" ", "\u00a0")


def date_label(reading, column=None):
    """'Dec 04' from the JSON file, else from the calendar; '~Dec 04' when only estimated; '-' when unknown."""
    found = reading.get("released") if reading else None
    if found:
        return f"{found[0]:%b %d}".replace(" ", "\u00a0")
    if reading and column:
        try:
            return f"~{estimate_release(reading['label'], column):%b %d}".replace(" ", "\u00a0")
        except (ValueError, IndexError, KeyError):
            pass
    return "-"


# ------------------------------------------------------------------ new releases -> your macro files (Trading Economics)
# When a symbol is clicked, the Trading Economics calendar is read. Each new actual and its
# forecast is written into the matching data file (e.g. unemployment_rate_united_kingdom.json) as an extra block called
# "Trading Economics" under "sources". Your other sources keep priority: this block only fills what they leave empty,
# so nothing already in a file is ever replaced.
TE_SOURCE = "Trading Economics"
UNIT_SCALED = ("nfp", "claims", "adp", "jolts")      # sources disagree on units (500 / 500K / 500000) for these


def _column_of(title):
    """Which scorecard column a calendar title belongs to, or None."""
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", str(title).lower()).split())
    for column, (must, must_not) in CALENDAR_TITLES.items():
        if re.search(must, text) and not re.search(must_not, text):
            return column
    return None


def _label_for(column, refdate, existing):
    """Label of the period a release covers, in the file's own style: 'Oct 2026', or 'Dec 05 2026' for weekly claims.
    Quarterly GDP reuses the label the file already has for that quarter, else uses the quarter's last month."""
    try:
        ref = date.fromisoformat(str(refdate)[:10])
    except ValueError:
        return None, None
    if ref > date.today():
        return None, None
    if column == "claims":
        return f"{MONTHS[ref.month - 1]} {ref.day:02d} {ref.year}", ref
    if column == "gdp":
        for lab in existing:
            try:
                y, m, d = date_key(lab)
            except (ValueError, IndexError):
                continue
            if not d and y == ref.year and m // 3 == (ref.month - 1) // 3:
                return lab, ref
    return f"{MONTHS[ref.month - 1]} {ref.year}", ref


def _unit_scale(column, number, history):
    """Factor that puts a new figure in the same unit as the file's latest values."""
    ref = next((abs(v) for v in reversed(history) if v), None)
    if column not in UNIT_SCALED or not number or not ref:
        return 1
    return min((1, 1e3, 1e6, 1e-3, 1e-6), key=lambda k: abs(math.log10(abs(number) * k / ref)))


def _same(a, b):
    return len(a) == len(b) and all((x is None) == (y is None) and (x is None or abs(x - y) < 1e-9)
                                    for x, y in zip(a, b))


# ---- reading the Trading Economics calendar (tradingeconomics.com/calendar) in a hidden Chrome window
# One Chrome window stays open between clicks. When you click a symbol, it opens the calendar, reads every row (country, event, period, Actual, Previous, Consensus,
# Forecast) and keeps the rows of the 8 currencies. It runs hidden (TE_SHOW_BROWSER = False); set it True to watch it or solve a bot check by hand.
TE_CALENDAR_PAGE = "https://tradingeconomics.com/calendar"
TE_PICK_RANGE = True                                 # True: the window clicks TE_RANGE once when it opens (nothing else)
TE_RANGE = "This Week"                               # the date range clicked on the page, so the week's releases are listed
TE_DEBUG = HERE / "te_calendar_debug.html"           # the page Chrome saw when no rows could be read from it
TE_STATE = HERE / "te_scrape_state.json"             # when each currency was last read
TE_REFRESH_MINUTES = 1440    # otherwise only after a release
TE_RETRY_MINUTES = 5                                 # after a release time, look again this often until the figure shows
TE_RETRY_HOURS = 2                                   # ... for this long
TE_DAYS_BACK, TE_DAYS_AHEAD = 7, 14                  # calendar range: last week through the next two weeks
TE_PROFILE = HERE / "chrome_profile_te"              # keeps the browser's cookies, so a bot check is passed only once
TE_MANUAL = False                                    # False: clicking a symbol opens Chrome, scrolls, saves and closes it by itself
TE_CLOSE_AFTER = True                                # True: the Chrome window is closed as soon as the rows are read
TE_HOLD_SECONDS = 0     # close as soon as the rows are read
TE_WAIT_SECONDS = 120                                 # how long to wait for a bot check / the table to appear
TE_SHOW_BROWSER = False                              # False: Chrome, when needed at all, runs hidden. True: always a visible window
TE_COUNTRY_SLUG = {"USD": "united-states", "EUR": "euro-area", "GBP": "united-kingdom", "JPY": "japan",
                   "AUD": "australia", "NZD": "new-zealand", "CAD": "canada", "CHF": "switzerland"}
TE_OWN_PAGE = ("NZD", "EUR", "USD")   # these currencies always get their own country page opened (tradingeconomics.com/<country>/calendar)
                                # as well, because the main calendar does not list their releases. Any other currency with
                                # no rows on the main calendar gets its own page too.
TE_CODES = {"USD": ("US",), "EUR": ("EU", "EA"), "GBP": ("GB", "UK"), "JPY": ("JP",), "AUD": ("AU",),
            "NZD": ("NZ",), "CAD": ("CA",), "CHF": ("CH",)}                      # country shown beside each event
_DAY_HEAD = re.compile(r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s+([a-z]+)\s+(\d{1,2})\s+(\d{4})", re.I)
_PERIOD_END = re.compile(r"\s((?:[A-Z][a-z]{2}|Q[1-4])(?:/\d{1,2})?)$")
_PERIOD_GLUED = re.compile(r"(?<=[A-Za-z0-9)])((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|Q[1-4])(?:/\d{1,2})?)$")


def _figure(text):
    """The number in a cell such as '-2.2%', '230K' or '37.3% ®'; None when there is none."""
    found = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(text or "").replace("−", "-"))
    return float(found[0].replace(",", "")) if found else None


def _te_period(ref, released):
    """ISO date inside the period a calendar 'Reference' cell names ('Oct', 'Q3', 'Dec/05'), given the release day."""
    text = str(ref or "").strip()
    quarter = re.fullmatch(r"Q([1-4])", text, re.I)
    day = 1
    if quarter:
        month = int(quarter[1]) * 3
    else:
        hit = re.match(r"([A-Za-z]{3})[A-Za-z]*(?:/(\d{1,2}))?", text)
        if not hit or hit[1].title() not in MONTHS:
            return None
        month, day = MONTHS.index(hit[1].title()) + 1, int(hit[2] or 1)
    year = released.year - (1 if date(released.year, month, 1) > released else 0)
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


# every visible row of the page as a list of its cells' text (cells that are not displayed are left out)
_ROWS_JS = r"""return [...document.querySelectorAll('tr')].map(tr =>
    [...tr.children].filter(c => c.getClientRects().length)
                    .map(c => (c.innerText || '').replace(/\s+/g, ' ').trim()));"""


# The same rows read from the page's own markup. Trading Economics' table has one row per release (class calendar-row)
# with the country flag (class flag-xx), the event link (a.calendar-event-link), the period (.calendar-reference) and the
# visible cells Actual / Previous / Consensus / Forecast. The day of each row comes from the date header rows, which carry
# their day as data-date-header (the bar that floats at the top of the page shows only the day being scrolled past).
# The result is a list of rows in the form parse_te_rows reads: ['DAY=2026-12-15'] or [time, country, 'name period', ...].
_DOM_JS = r"""const clean = t => (t || '').replace(/\s+/g, ' ').trim();
const vis = e => e.getClientRects().length > 0;
const out = [];
for (const tr of document.querySelectorAll('tr')) {
  const iso = tr.getAttribute('data-date-header');
  if (iso) { out.push(['DAY=' + iso]); continue; }
  const link = tr.querySelector('a.calendar-event-link');
  if (!link) continue;
  const cells = [...tr.children].filter(vis).map(c => clean(c.innerText));
  if (cells.length < 3) continue;
  const flag = tr.querySelector('[class*="flag-"]');
  const hit = flag ? String(flag.className).match(/flag-([a-z]{2})\b/) : null;
  let code = hit ? hit[1].toUpperCase() : '';
  if (!code) { const m = (cells[1] || '').match(/^([A-Z]{2})\s/); code = m ? m[1] : ''; }
  if (!code) continue;
  const ref = tr.querySelector('.calendar-reference');
  out.push([cells[0], code, clean(link.innerText) + ' ' + clean(ref ? ref.innerText : '')].concat(cells.slice(2, 6)));
}
return out;"""


def parse_te_rows(rows):
    """Events from the rows of the calendar, each a list of cell texts. A row reads: time, country (two letters),
    event name with its period beside it ('Export Prices YoY Nov'), then Actual, Previous, Consensus, Forecast.
    A row naming a day ('Tuesday December 15 2026') sets the day of the rows under it."""
    events, current = [], None
    for cells in rows:
        cells = [" ".join(str(c).split()) for c in cells]
        marked = re.fullmatch(r"DAY=(\d{4})-(\d{2})-(\d{2})", cells[0]) if cells else None
        if marked:                                            # a date header read from the page's markup
            current = date(int(marked[1]), int(marked[2]), int(marked[3]))
            continue
        at = next((i for i, t in enumerate(cells[:5]) if re.fullmatch(r"[A-Z]{2}", t)), None)    # the country cell
        if at is None:                                        # country and event in one cell: 'KR Export Prices YoYNov'
            both = next((i for i, t in enumerate(cells[:3]) if re.match(r"[A-Z]{2} \S", t)), None)
            if both is not None:
                cells[both:both + 1] = [cells[both][:2], cells[both][3:]]
                at = both
        if at is None:
            head = _DAY_HEAD.search(" ".join(cells))
            if head and head[1].title()[:3] in MONTHS:
                current = date(int(head[3]), MONTHS.index(head[1].title()[:3]) + 1, int(head[2]))
            continue
        if at + 1 >= len(cells):
            continue
        title, ref = cells[at + 1], ""
        title = _PERIOD_GLUED.sub(r" \1", title)               # 'YoYNov' -> 'YoY Nov'
        tail = _PERIOD_END.search(title)
        if tail and _te_period(tail[1], date.today()):        # the period sits at the end of the name
            ref, title = tail[1], title[:tail.start()].strip()
        if not title:
            continue
        day = current or date.today()
        clock = re.search(r"(\d{1,2}):(\d{2})\s*([AP]M)?", cells[0] if at else "", re.I)
        hour = minute = 0
        if clock:
            hour, minute = int(clock[1]), int(clock[2])
            if clock[3]:
                hour = hour % 12 + (12 if clock[3].upper() == "PM" else 0)
            hour %= 24
        actual, previous, consensus, forecast = [c.replace("®", "").strip()
                                                 for c in (cells[at + 2: at + 6] + [""] * 4)[:4]]
        shown = consensus or forecast                         # Consensus first, Trading Economics' own forecast if none
        refdate = _te_period(ref, day)
        events.append({"title": title, "time": f"{day.isoformat()}T{hour:02d}:{minute:02d}:00", "country": cells[at],
                       "actual": _figure(actual), "month": _month_of(refdate), "forecast": _figure(shown),
                       "refdate": refdate, "previous": _figure(previous),
                       "texts": [actual, shown, previous]})   # as the page shows them ('5.1%', '230K')
    return events


def _te_click(driver, label):
    """Click a link/button whose text is exactly `label` (e.g. the 'This Week' range). False when it is not there."""
    return bool(driver.execute_script(
        "const want = arguments[0].toLowerCase();"
        "const el = [...document.querySelectorAll('a,button,li,span')]"
        ".find(e => (e.textContent || '').trim().toLowerCase() === want && e.getClientRects().length);"
        "if (!el) return false; el.click(); return true;", label))


def _close_te(store):
    driver, store["driver"] = store["driver"], None
    if driver is not None:
        try:
            driver.quit()
        except Exception:
            pass


@st.cache_resource(show_spinner=False)
def te_store():
    """Kept between clicks: the open Chrome window."""
    store = {"driver": None, "lock": threading.Lock()}
    atexit.register(_close_te, store)
    return store


def _te_driver(store, visible=False):
    visible = visible or TE_SHOW_BROWSER
    if store["driver"] is not None:
        try:
            if store.get("visible") != visible:
                raise RuntimeError("other window mode wanted")
            store["driver"].title                             # still alive?
            return store["driver"]
        except Exception:
            _close_te(store)
    from selenium import webdriver
    options = webdriver.ChromeOptions()
    for arg in ("--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled",
                "--window-size=1500,1000", f"--user-data-dir={TE_PROFILE}"):
        options.add_argument(arg)
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    if not visible:
        options.add_argument("--headless=new")
        options.add_argument("user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
    options.page_load_strategy = "eager"
    try:
        driver = webdriver.Chrome(options=options)
    except Exception as exc:
        raise RuntimeError("Chrome did not start. Close any other copy of this app and any Chrome window it left "
                           f"open, then try again ({type(exc).__name__})") from exc
    driver.set_page_load_timeout(60)
    store["driver"], store["visible"] = driver, visible
    return driver


def _te_cookies():
    """The calendar's own settings: the date range to list, and times in GMT."""
    today = date.today()
    return {"cal-custom-range": f"{today - timedelta(days=TE_DAYS_BACK)}|{today + timedelta(days=TE_DAYS_AHEAD)}",
            "cal-timezone-offset": "0"}


class _TECalendarHTML(HTMLParser):
    """Reads the calendar from the page's HTML, without a browser, into the rows parse_te_rows understands."""
    IDS = ("actual", "previous", "consensus", "forecast")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.stack, self.open = [], [], []      # open: [tag, key, depth] text captures
        self.day = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        css = a.get("class") or ""
        for cap in self.open:
            if cap[0] == tag:
                cap[2] += 1
        if tag == "tr":
            self.stack.append({"cells": [], "text": {}, "code": "", "day": None, "event": False,
                               "header": a.get("data-date-header")})
            return
        if not self.stack:
            return
        row = self.stack[-1]
        flag = re.search(r"\bflag-([a-z]{2})\b", css)
        if flag:
            for r in self.stack:
                r["code"] = r["code"] or flag[1].upper()
        if tag in ("td", "th"):
            row["cells"].append([])
            stamp = re.search(r"\b\d{4}-\d{2}-\d{2}\b", css)
            if stamp:
                row["day"] = stamp[0]
        key = None
        if tag == "a" and re.search(r"\bcalendar-event", css):
            key, row["event"] = "title", True
        elif "calendar-reference" in css:
            key = "ref"
        elif "calendar-iso" in css:
            key = "iso"
        elif a.get("id") in self.IDS:
            key = a["id"]
        if key:
            row["text"].setdefault(key, "")
            self.open.append([tag, key, 1, row])

    def handle_data(self, data):
        for r in self.stack:
            if r["cells"]:
                r["cells"][-1].append(data)
        for cap in self.open:
            cap[3]["text"][cap[1]] += data

    def handle_endtag(self, tag):
        for cap in list(self.open):
            if cap[0] == tag:
                cap[2] -= 1
                if not cap[2]:
                    self.open.remove(cap)
        if tag != "tr" or not self.stack:
            return
        row = self.stack.pop()
        clean = lambda t: " ".join(str(t).split())
        cells = [clean(" ".join(c)) for c in row["cells"]]
        text = {k: clean(v) for k, v in row["text"].items()}
        code = row["code"] or text.get("iso", "")
        if code and not row["event"]:                      # the small flag table inside a release row
            for r in self.stack:
                r["code"] = r["code"] or code
        if not row["event"]:
            head = _DAY_HEAD.search(" ".join(cells))
            if row["header"]:
                self.day = row["header"][:10]
            elif head and head[1].title()[:3] in MONTHS:
                self.day = f"{head[3]}-{MONTHS.index(head[1].title()[:3]) + 1:02d}-{int(head[2]):02d}"
            return
        day = row["day"] or self.day
        if not day or not re.fullmatch(r"[A-Z]{2}", code):
            return                                         # never guess the day of a release
        if any(k in text for k in self.IDS):
            values = [text.get(k, "") for k in self.IDS]
        else:
            at = next((i for i, c in enumerate(cells) if text.get("title") and text["title"] in c), None)
            values = (cells[at + 1:at + 5] + [""] * 4)[:4] if at is not None else [""] * 4
        self.rows.append([f"DAY={day}"])
        self.rows.append([cells[0] if cells else "", code,
                          f'{text.get("title", "")} {text.get("ref", "")}'.strip()] + values)


def _read_te_http(url):
    """The calendar rows fetched directly, with no browser. Raises when the site refuses or the page has none."""
    r = requests.get(url, timeout=25, cookies=_te_cookies(),
                     headers={"User-Agent": BROWSER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    r.raise_for_status()
    reader = _TECalendarHTML()
    reader.feed(r.text)
    events = parse_te_rows(reader.rows)
    if not events:
        raise RuntimeError("no calendar rows in the page")
    return events


def _read_te_calendar(driver, navigate=True, wait=40, url=None):
    """The calendar rows of the open window. With navigate=True the calendar is opened first, its date range picked and
    the page scrolled until every row has loaded; with navigate=False the window is read as you have left it."""
    if navigate:
        try:
            driver.get(url or TE_CALENDAR_PAGE)
            for name, value in _te_cookies().items():
                driver.add_cookie({"name": name, "value": value, "path": "/"})
            driver.get(url or TE_CALENDAR_PAGE)               # again, now with the range and GMT set
        except Exception:
            pass                                              # a slow advert must not end the read
    end = time.time() + wait
    while True:
        title = (driver.title or "").lower()
        if "just a moment" not in title and "attention required" not in title:    # not a bot check
            if navigate:
                last, stable = -1, 0
                for _ in range(60):
                    driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
                    _te_click(driver, "show more")
                    time.sleep(1.0)
                    rows = driver.execute_script("return document.querySelectorAll('table tr').length")
                    stable = stable + 1 if rows == last else 0
                    if stable >= 3:                           # no new rows after three scrolls: the end of the calendar
                        break
                    last = rows
                driver.execute_script("window.scrollTo(0, 0);")
            events, seen = [], []
            try:                                              # first way: the page's own markup (exact days and periods)
                dom = driver.execute_script(_DOM_JS)
                seen = dom
                events = parse_te_rows(dom)
            except Exception:
                pass
            if not events:                                    # second way: the text of each visible cell
                seen = driver.execute_script(_ROWS_JS)
                events = parse_te_rows(seen)
            if events:
                return events
        if time.time() >= end:
            break
        time.sleep(2)
    try:                                                      # keep what the window showed, so the reader can be fixed
        TE_DEBUG.write_text(driver.page_source, encoding="utf-8")
        TE_DEBUG.with_suffix(".txt").write_text(
            f"title: {driver.title}\nurl: {driver.current_url}\nrows on the page: {len(seen) if 'seen' in locals() else '?'}\n\n"
            + "\n".join(" | ".join(r) for r in (seen if 'seen' in locals() else [])[:80])
            + "\n\n===== first rows as HTML =====\n"
            + "\n\n".join(driver.execute_script(
                "return [...document.querySelectorAll('tr')].slice(0, 12).map(t => t.outerHTML.slice(0, 1500));")),
            encoding="utf-8")
    except Exception:
        pass
    raise RuntimeError(f"no calendar rows could be read from the window (page title: '{(driver.title or '')[:50]}'). "
                       f"Make sure the calendar table is showing and scrolled, then press the button again. What the "
                       f"window showed was saved to {TE_DEBUG.name} and {TE_DEBUG.with_suffix('.txt').name}")


def te_window_open():
    store = te_store()
    if store["driver"] is None:
        return False
    try:
        store["driver"].title
        return True
    except Exception:
        _close_te(store)
        return False


def open_te_window():
    """Open (or bring back) the Chrome window on the calendar, for you to solve any check and scroll."""
    store = te_store()
    with store["lock"]:
        driver = _te_driver(store, visible=True)
        try:
            driver.get(TE_CALENDAR_PAGE)
        except Exception:
            pass
        if TE_PICK_RANGE:                                     # best effort: choose the week's range, never scroll
            end = time.time() + 8
            while time.time() < end:
                try:
                    title = (driver.title or "").lower()
                    if "just a moment" not in title and "attention required" not in title and _te_click(driver, TE_RANGE):
                        break
                except Exception:
                    break
                time.sleep(1)
    return driver


def scrape_te_events(currencies, manual=False, visible=False):
    """({currency: events}, problems) read from the Trading Economics calendar.
    Each page is first fetched directly (no browser). Only if that fails is Chrome used, hidden unless visible=True.
    manual=True reads an already open window as it is."""
    store, rows, problems = te_store(), [], []
    direct = not (manual or visible)

    def read(url):
        nonlocal direct
        if direct:
            try:
                return _read_te_http(url)
            except Exception:
                direct = False                        # refused once: use the browser for the rest of this read
        for attempt in (1, 2):
            try:
                driver = _te_driver(store, visible or manual)
                got = _read_te_calendar(driver, navigate=not manual, url=url,
                                        wait=0 if manual else TE_WAIT_SECONDS if store["visible"] else 25)
                if store["visible"] and not manual:
                    time.sleep(TE_HOLD_SECONDS)
                return got
            except RuntimeError:
                raise                                 # an unreadable page: no point retrying
            except Exception:
                _close_te(store)                      # the window may have been closed: one fresh try
                if attempt == 2 or manual:
                    raise

    with store["lock"]:
        if manual and not te_window_open():
            raise RuntimeError("the Trading Economics window had been closed")
        try:
            rows = read(TE_CALENDAR_PAGE)             # raises when nothing can be read at all

            def has_rows(ccy):
                return any(str(e.get("country") or "").upper() in TE_CODES[ccy] for e in rows)
            if not manual:                            # countries the main calendar does not list
                for ccy in currencies:
                    ahead = any(str(e.get("country") or "").upper() in TE_CODES[ccy]
                                and str(e.get("time"))[:10] > date.today().isoformat()
                                and (e.get("forecast") is not None or e.get("previous") is not None) for e in rows)
                    if ccy in TE_OWN_PAGE or not has_rows(ccy) or not ahead:
                        try:
                            rows = rows + read(f"https://tradingeconomics.com/{TE_COUNTRY_SLUG[ccy]}/calendar")
                        except Exception as exc:
                            problems.append(f"{ccy} country page: {(str(exc).splitlines() or [type(exc).__name__])[0][:120]}")
        finally:
            if TE_CLOSE_AFTER and not manual:
                _close_te(store)
    out = {}
    for ccy in currencies:
        mine = [e for e in rows if str(e.get("country") or "").upper() in TE_CODES[ccy]
                or str(e.get("country") or "").lower() == TE_COUNTRY[ccy]]
        if mine:
            out[ccy] = mine
        else:
            problems.append(f"{ccy}: no rows for it on the calendar page")
    return out, problems


# ---- every labor / inflation / growth indicator, not only the scored ones
# Each release found is also kept in te_indicators.json, grouped by currency and section, so the scorecard can list
# the full set (e.g. every UK labor release) under the scored rows. They are shown for information and not scored.
TE_INDICATORS = HERE / "te_indicators.json"
TE_KEEP_DAYS = 400                                   # an indicator not released again within this long is dropped
_NOT_DATA = r"speech|speaks|auction|minutes|testifies|testimony|meeting|holiday|press conference"   # events, not indicators
OTHER_GROUP = "Other indicators"                     # housing, trade, lending and anything else that fits no group below
INDICATOR_GROUPS = [   # checked in this order, so 'wage price index' lands under jobs, not inflation
    ("Jobs market", r"unemploy|employ|jobless|claimant|claims|payroll|wage|earnings|labou?r|jolts|job openings|"
                    r"vacanc|participation|hours worked|\badp\b|redundanc|job ads|job postings|employment cost|"
                    r"labour cost|unit labor|productivity|non farm|nonfarm|challenger|\bnfib\b"),
    ("Inflation", r"inflation|\bcpi\b|\bppi\b|\bpce\b|producer price|consumer price|import price|export price|"
                  r"\brpi\b|price index|deflator|inflation expectations|trimmed mean|wholesale price|cpi core|"
                  r"core cpi|core pce|core inflation|cost index|tokyo cpi|harmonised|harmonized|\bhicp\b"),
    ("Economic growth", r"\bgdp\b|\bpmi\b|retail sales|confidence|sentiment|industrial production|"
                        r"manufacturing production|factory orders|durable goods|business activity|\bpsi\b|tankan|"
                        r"\bzew\b|\bifo\b|ivey|consumer spending|personal spending|personal income|services index|"
                        r"manufacturing index|business climate|\bgfk\b|\bsentix\b|business survey|economic activity|"
                        r"\bism\b|michigan|empire state|philadelphia fed|chicago pmi|cb consumer|"
                        r"business confidence|capacity utilization|trade balance|current account|"
                        r"core retail|retail sales ex|industrial output|leading index|coincident index|"
                        r"nab business|westpac|anz business|\bzew\b|\bkof\b|consumer expectations")]


def _group_of(title):
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", str(title).lower()).split())
    if re.search(_NOT_DATA, text):
        return None
    return next((name for name, pattern in INDICATOR_GROUPS if re.search(pattern, text)), OTHER_GROUP)


def te_indicators():
    try:
        return json.loads(TE_INDICATORS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_indicators(got, used=frozenset()):
    """Merge the releases just read ({currency: events}) into te_indicators.json. Returns how many changed."""
    store, changed = te_indicators(), 0
    cutoff = (date.today() - timedelta(days=TE_KEEP_DAYS)).isoformat()
    for ccy, events in got.items():
        mine = store.setdefault(ccy, {})
        for e in events:
            group = _group_of(e["title"])
            if not group or e["actual"] is None or not e["time"] or not e.get("refdate"):
                continue
            items = mine.setdefault(group, [])
            old = next((i for i in items if i["title"].lower() == e["title"].lower()), None)
            flag = (ccy, e["title"].lower()) in used
            if old and str(old["time"]) >= str(e["time"]):
                if old.get("scored") != flag:
                    old["scored"], changed = flag, changed + 1
                continue
            texts = (e.get("texts") or ["", "", ""]) + ["", "", ""]
            item = {"title": e["title"], "time": e["time"], "period": str(e["refdate"])[:10],
                    "actual": e["actual"], "forecast": e["forecast"], "previous": e.get("previous"),
                    "actual_text": texts[0], "forecast_text": texts[1], "previous_text": texts[2], "scored": flag}
            if old:
                items[items.index(old)] = item
            else:
                items.append(item)
            changed += 1
        for group in mine:
            mine[group] = [i for i in mine[group] if str(i["time"])[:10] >= cutoff]
    if changed:
        tmp = TE_INDICATORS.with_suffix(".json.part")
        tmp.write_text(json.dumps(store, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, TE_INDICATORS)
    return changed


TE_UPCOMING = HERE / "te_upcoming.json"      # {currency: [releases still to come this week]}, from the 'This Week' calendar


def save_upcoming(got):
    """Keep the releases of the calendar that have no actual yet (today or later) with their forecast and previous.
    A release that now has its actual, or whose day has passed, is dropped."""
    keep_from = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    try:
        store = json.loads(TE_UPCOMING.read_text(encoding="utf-8"))
        store = store if isinstance(store, dict) else {}
    except (OSError, ValueError):
        store = {}
    for ccy, events in got.items():
        seen = {e["title"].lower() for e in events}          # this read replaces what was known about these titles
        mine = {f'{i["title"].lower()}|{str(i["time"])[:10]}': i for i in store.get(ccy, [])
                if isinstance(i, dict) and str(i.get("time"))[:10] >= keep_from and i["title"].lower() not in seen}
        for e in events:
            if not e.get("time") or str(e["time"])[:10] < keep_from or e.get("actual") is not None:
                continue
            texts = (e.get("texts") or ["", "", ""]) + ["", "", ""]
            mine[f'{e["title"].lower()}|{str(e["time"])[:10]}'] = {
                "title": e["title"], "time": e["time"], "period": str(e.get("refdate") or "")[:10],
                "forecast": e.get("forecast"), "previous": e.get("previous"),
                "forecast_text": texts[1], "previous_text": texts[2]}
        store[ccy] = sorted(mine.values(), key=lambda i: str(i["time"]))
    try:
        tmp = TE_UPCOMING.with_suffix(".json.part")
        tmp.write_text(json.dumps(store, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, TE_UPCOMING)
    except OSError:
        pass


def te_upcoming():
    try:
        data = json.loads(TE_UPCOMING.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _compatible(column, actual, history):
    """False when a figure is clearly another series than the file's own history (an index level of 83 against a file of
    monthly % changes around 3, say), so the wrong one of two similarly named releases is never written."""
    recent = sorted(abs(v) for v in history[-12:] if v)
    if len(recent) < 3 or not actual:
        return True
    value = abs(actual * _unit_scale(column, actual, history))
    ratio = value / recent[len(recent) // 2]
    return not (ratio > 8 or (ratio < 1 / 8 and value >= 1))


def _save_json(path, raw):
    tmp = Path(path).with_suffix(".json.part")
    tmp.write_text(json.dumps(raw, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _keep_snapshot(got):
    """te_calendar_snapshot.json keeps every release ever read (newest read wins), so each week adds to it."""
    path = HERE / "te_calendar_snapshot.json"
    try:
        snap = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        snap = {}
    if not isinstance(snap, dict):                         # an older file may hold a list: start it again
        snap = {}
    store = snap.get("events")
    if not isinstance(store, dict):
        store = snap["events"] = {}
    cutoff = (date.today() - timedelta(days=400)).isoformat()
    for ccy, events in got.items():
        mine = store.get(ccy)
        if isinstance(mine, list):                         # list of events from an older version -> keyed dict
            mine = {f'{e.get("title")}|{e.get("refdate")}': e for e in mine if isinstance(e, dict)}
        elif not isinstance(mine, dict):
            mine = {}
        for e in events:
            mine[f'{e["title"]}|{e.get("refdate")}'] = e
        store[ccy] = {k: e for k, e in mine.items() if isinstance(e, dict) and str(e.get("time"))[:10] >= cutoff}
    snap["read"] = datetime.now().isoformat(timespec="seconds")
    path.write_text(json.dumps(snap, indent=1, ensure_ascii=False, default=str), encoding="utf-8")


def saved_te_events(currencies):
    """{currency: events} from te_calendar_snapshot.json: every release read so far, kept until a newer one replaces it."""
    try:
        store = json.loads((HERE / "te_calendar_snapshot.json").read_text(encoding="utf-8")).get("events") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for ccy in currencies:
        mine = store.get(ccy)
        events = list(mine.values()) if isinstance(mine, dict) else mine if isinstance(mine, list) else []
        events = [e for e in events if isinstance(e, dict) and e.get("title")]
        if events:
            out[ccy] = events
    return out


def te_read_times():
    """{currency: time of its last successful calendar read}"""
    try:
        times = json.loads(TE_STATE.read_text(encoding="utf-8"))
        return times if isinstance(times, dict) else {}
    except (OSError, ValueError):
        return {}


def _utc_epoch(stamp):
    return datetime.fromisoformat(str(stamp)[:19]).replace(tzinfo=timezone.utc).timestamp()


def te_due(currencies, now=None):
    """The currencies to read now: not read for TE_REFRESH_MINUTES, or a release time has passed and its figure is
    still missing."""
    now = now or time.time()
    times, upcoming, due = te_read_times(), te_upcoming(), []
    for c in currencies:
        last = times.get(c, 0)
        late = False
        for e in upcoming.get(c, []):
            if e.get("forecast") is None and e.get("previous") is None:
                continue                                   # a speech or meeting: there is no figure to wait for
            try:
                when = _utc_epoch(e["time"]) + 60          # give the page a minute to show the figure
            except (ValueError, KeyError):
                continue
            if when <= now <= when + TE_RETRY_HOURS * 3600 and (last < when or now - last >= TE_RETRY_MINUTES * 60):
                late = True
        if late or now - last >= TE_REFRESH_MINUTES * 60:
            due.append(c)
    return due


def create_retail_files():
    """Make retail_sales_mom_<country>.json (NZD: _qoq_) where a currency scored on MoM / QoQ has no such file yet.
    An existing file is never touched. The figures are filled in from the Trading Economics releases."""
    files = find_files()
    existing = [p for (name, _), paths in files.items() if name.startswith("retail") for p in paths]
    folder = existing[0].parent if existing else HERE / "Economic Growth"
    made = []
    for ccy in RETAIL_MOM_FROM:
        country = CCY_COUNTRY[ccy]
        if pick_file(files, "retail", country):
            continue
        path = folder / f"retail_sales_{'qoq' if ccy == 'NZD' else 'mom'}_{country}.json"
        if path.exists():
            continue
        saved, block = RETAIL_FALLBACK.get(ccy), {}
        if saved:                                             # start with the figure already known
            block[saved["label"]] = [saved["actual"], saved["forecast"]]
        try:
            folder.mkdir(parents=True, exist_ok=True)
            _save_json(path, {"sources": {TE_SOURCE: block}})
            made.append(f"created {path.name}")
        except OSError:
            pass
    if made:
        find_files.clear()
    return made


def update_macro_files(manual=False, currencies=None, use_saved=False, visible=False):
    """Read the Trading Economics calendar for `currencies` (default: all eight) and put what it shows into the macro
    data files and the indicator list. Returns (what was written, problems met)."""
    currencies = [c for c in (currencies or CCY_COUNTRY) if c in CCY_COUNTRY]
    created = create_retail_files()
    files = find_files()
    written, used = created, set()
    if use_saved:                                                    # no browser: re-apply every release read before
        got, problems = saved_te_events(currencies), []
    else:
        got, problems = scrape_te_events(currencies, manual, visible)  # raises when nothing could be read at all
        try:
            TE_STATE.write_text(json.dumps({**te_read_times(), **{c: time.time() for c in got}}), encoding="utf-8")
        except OSError:
            pass
        try:
            _keep_snapshot(got)
        except Exception as exc:
            problems.append(f"snapshot: {type(exc).__name__}: {str(exc)[:100]}")
    for ccy in currencies:
        country, events = CCY_COUNTRY[ccy], got.get(ccy)
        if events is None:
            continue
        groups = {}                                        # (column, ref date) -> every event that could be it
        for e in events:
            column = _column_of(e["title"])
            if ccy == "AUD" and PREFER_TE[("retail", "AUD")].search(e["title"]):
                column = "retail"
            if (not column or e["actual"] is None or not e.get("refdate") or not e["time"] or str(e["time"])[:10] < "2026-12-29"  # TE_SINCE
                    or column == "pce" or (column in US_ONLY and ccy != "USD")
                    or (column == "retail" and ccy in RETAIL_YOY)
                    or ((ccy == "USD" or (column == "retail" and ccy in RETAIL_MOM_FROM)) and (column, ccy) in PREFER_TE
                        and not PREFER_TE[(column, ccy)].search(e["title"]))):
                continue
            groups.setdefault((column, str(e["refdate"])[:10]), []).append(e)
        for (column, refdate), candidates in groups.items():
            if column == "claims":        # TradingView only: nothing is written into the claims file
                continue
            paths = pick_file(files, column, country) or []
            if not paths and column == "retail" and ccy == "NZD":     # say so instead of skipping silently
                problems.append(f"NZD Retail Sales QoQ: read, but not written to a file because there is no "
                                f"retail_sales_qoq_{country}.json (the board uses the calendar figure)")
            for path in paths:
                try:
                    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
                    sources = raw.get("sources") if isinstance(raw, dict) else None
                    if not isinstance(sources, dict):
                        continue
                    others = combine({**raw, "sources": {k: v for k, v in sources.items()
                                                       if k not in (TE_SOURCE, "Revised release")}})
                    label, _ = _label_for(column, refdate, others)
                    if not label:
                        continue
                    history = [others[lab][0] for lab in sorted(others, key=date_key) if others[lab][0] is not None]
                    block = sources.setdefault(TE_SOURCE, {})
                    fit = [e for e in candidates if _compatible(column, e["actual"], history)]
                    if not fit:
                        if label in block:                 # an earlier read saved a figure of another series: remove it
                            del block[label]
                            _save_json(path, raw)
                            written.append(f"{ccy} {NAMES.get(column, column)} {label}: removed a figure that did not "
                                           f"belong to this file's series")
                        continue
                    e = max(fit, key=lambda x: str(x["time"]))          # a Final replaces a Flash
                    used.add((ccy, e["title"].lower()))
                    k = _unit_scale(column, e["actual"], history)
                    actual = round(e["actual"] * k, 6)
                    forecast = None if e["forecast"] is None else round(e["forecast"] * k, 6)
                    if column == "gdp" and re.search(r"2nd|second|3rd|third|final", e["title"], re.I):
                        revised = sources.setdefault("Revised release", {})
                        if revised.get(label) != [actual, forecast]:
                            revised[label] = [actual, forecast]
                            _save_json(path, raw)
                            written.append(f"{ccy} GDP {label}: revised to {actual:g}, forecast "
                                           f"{'-' if forecast is None else format(forecast, 'g')}")
                        continue
                    have = others.get(label)
                    if have and have[0] is not None:       # another source already has the actual
                        same = abs(have[0] - actual) <= 0.1 * max(abs(have[0]), abs(actual), 1)
                        if not same or forecast is None or have[1] is not None:
                            if not same and label in block:
                                del block[label]
                                _save_json(path, raw)
                            continue
                        pair = [None, forecast]            # only the missing forecast is added
                    else:
                        pair = [actual, forecast]
                    if label in block and _same(block[label], pair):
                        continue
                    block[label] = pair
                    _save_json(path, raw)
                    name = (f"Retail Sales {'QoQ' if ccy == 'NZD' else 'MoM'}" if column == "retail" and ccy in RETAIL_MOM_FROM
                           else NAMES.get(column, column))
                    written.append(f"{ccy} {name} {label}: actual "
                                   f"{'-' if pair[0] is None else format(pair[0], 'g')}, forecast "
                                   f"{'-' if pair[1] is None else format(pair[1], 'g')}")
                except Exception as exc:
                    problems.append(f"{ccy} {column}: could not update {Path(path).name}: "
                                    f"{type(exc).__name__}: {str(exc)[:80]}")
    indicators = 0
    try:
        indicators = save_indicators(got, used)
    except Exception as exc:
        problems.append(f"indicator list: {type(exc).__name__}: {str(exc)[:100]}")
    try:
        save_upcoming(got)
    except Exception as exc:
        problems.append(f"upcoming releases: {type(exc).__name__}: {str(exc)[:100]}")
    return written, problems


# ------------------------------------------------------------------ CFTC
@st.cache_data(ttl=21600, show_spinner=False)
def fetch_cot():
    """Weekly CFTC records for every contract used here (cot_on turns them into positions)."""
    codes = list(CCY_COT.values()) + [a[2] for a in ASSETS.values() if a[2]] + ["240741"]
    params = {"$where": "cftc_contract_market_code in(" + ",".join(f"'{c}'" for c in codes) + ")",
              "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 1500}
    r = requests.get(COT_URL, params=params, headers={"X-App-Token": API_TOKEN} if API_TOKEN else {}, timeout=30)
    if r.status_code in (401, 403):             # bad token: the public data also answers without one
        r = requests.get(COT_URL, params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def cot_on(records, day=None):
    """{contract code: {'date', 'spec_long', 'spec_change', 'spec_net', 'small_long'}} as known on `day` (None = now)."""
    if day is not None:
        records = [x for x in records
                   if date.fromisoformat(x["report_date_as_yyyy_mm_dd"][:10]) + timedelta(days=COT_LAG_DAYS) <= day]
    day = day or date.today()
    # a contract that stopped reporting must not be scored on old positions
    return {k: v for k, v in parse_cot(records).items() if (day - date.fromisoformat(v["date"])).days <= 45}


def parse_cot(records):
    def pct(rec, a, b):
        long, short = float(rec.get(a) or 0), float(rec.get(b) or 0)
        return 100 * long / (long + short) if long + short else None

    by_code = {}
    for rec in sorted(records, key=lambda x: x["report_date_as_yyyy_mm_dd"], reverse=True):
        by_code.setdefault(rec["cftc_contract_market_code"], []).append(rec)
    out = {}
    for code, recs in by_code.items():
        if len(recs) < 2:
            continue
        new, old = recs[0], recs[1]
        now_long = pct(new, "noncomm_positions_long_all", "noncomm_positions_short_all")
        old_long = pct(old, "noncomm_positions_long_all", "noncomm_positions_short_all")
        if now_long is None or old_long is None:
            continue
        out[code] = {
            "date": new["report_date_as_yyyy_mm_dd"][:10], "spec_long": now_long, "spec_change": now_long - old_long,
            "spec_net": float(new.get("noncomm_positions_long_all") or 0) - float(new.get("noncomm_positions_short_all") or 0),
            "small_long": pct(new, "nonrept_positions_long_all", "nonrept_positions_short_all")}
    if "240743" not in out and "240741" in out:       # yen Nikkei contract missing: use the dollar one
        out["240743"] = out["240741"]
    return out


@st.cache_data(show_spinner=False)
def fetch_retail():
    """{our symbol: (retail long %, time fetched)} scraped from the live FXBankForecast retail positioning page.
    Each table row links to /retail-positioning/<symbol> and shows e.g. '83% long 17% short'."""
    r = requests.get(RETAIL_URL, timeout=20, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/131.0.0.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"})
    r.raise_for_status()
    fetched = datetime.now().strftime("%b %d %H:%M")
    out = {}
    for row in re.findall(r"<tr\b.*?</tr>", r.text, flags=re.S | re.I):
        link = re.search(r'href="[^"]*/retail-positioning/([a-z0-9]+)"', row, flags=re.I)
        text = re.sub(r"<[^>]+>", "", row)                      # drop tags and <!-- --> markers
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%\s*long", text, flags=re.I)
        if link and pct:
            name = link[1].upper()
            out.setdefault(RETAIL_NAME.get(name, name), (float(pct[1]), fetched, "FXBankForecast"))
    return out


def parse_dukascopy(text, currencies=False):
    """{our symbol: [long %, ...]} from the visible text of the sentiment table. The first value after a name is the latest,
    then 6 hours ago, 1 day ago and 5 days ago (the columns of the Historical tab).
    Accepts a signed index ('+20%' = 60% long) or a long / short pair that adds up to 100."""
    text = " ".join(text.replace("−", "-").split())
    name = (r"(?<![\w./])(?:" + "|".join(CURRENCIES) + r")(?![\w/])" if currencies
            else r"(?<![\w.])(?:[A-Z0-9]+\.(?:IDX|CMD)/[A-Z]{3}|[A-Z]{3}/[A-Z]{3})")
    out = {}
    for symbol, values in re.findall(rf"({name})\s*((?:[+-]?\d+(?:\.\d+)?\s*%[\s|]*)+)", text):
        nums = re.findall(r"([+-]?)(\d+(?:\.\d+)?)\s*%", values)
        s1, v1f = nums[0][0], float(nums[0][1])
        if len(nums) > 1 and not s1 and not nums[1][0] and abs(v1f + float(nums[1][1]) - 100) <= 0.5:
            longs = [float(nums[i][1]) for i in range(0, len(nums) - 1, 2)
                     if abs(float(nums[i][1]) + float(nums[i + 1][1]) - 100) <= 0.5]   # long % | short % pairs
        elif (s1 or v1f == 0) and v1f <= 100:
            longs = [50 + (-float(v) if sg == "-" else float(v)) / 2 for sg, v in nums]  # index = long % - short %
        else:
            continue
        key = symbol.replace("/", "")
        out.setdefault(DUKASCOPY_NAME.get(key, key), longs)
    return out


def _each_frame(driver, action, depth=0):
    """Run `action` in the current page and every iframe inside it; return the first truthy result."""
    try:
        result = action(driver)
    except Exception:
        result = None
    if result or depth == 3:
        return result
    for i in range(len(driver.find_elements("tag name", "iframe"))):
        try:
            driver.switch_to.frame(i)
        except Exception:
            continue
        try:
            result = _each_frame(driver, action, depth + 1)
        finally:
            driver.switch_to.parent_frame()
        if result:
            return result
    return None


# every element on the page, including those inside shadow roots
_ALL_JS = """const all = [];
    (function walk(root) { for (const e of root.querySelectorAll('*')) { all.push(e); if (e.shadowRoot) walk(e.shadowRoot); } })(document);
    """
# the button labelled exactly arguments[0] that sits beside the one labelled arguments[1]
_FIND_JS = _ALL_JS + """
    const want = arguments[0], partner = arguments[1];
    const label = e => (e.textContent || '').trim().toLowerCase();
    for (let i = all.length - 1; i >= 0; i--) {
      const e = all[i];
      if (label(e) !== want || !e.getClientRects().length) continue;
      let box = e.parentElement;
      for (let up = 0; up < 3 && box && box !== document.body; up++, box = box.parentElement) {
        if ([...box.querySelectorAll('*')].some(x => label(x) === partner)) {
          e.scrollIntoView({block: 'center'});
          e.style.outline = '3px solid red';
          return e;
        }
      }
    }
    return null;"""
_TEXT_JS = _ALL_JS + """
    let text = document.body.innerText;
    for (const e of all) if (e.shadowRoot) for (const c of e.shadowRoot.children) text += '\\n' + (c.innerText || '');
    return text;"""
# move the table's own scroll bar: arguments[0] true = back to the top, false = one step down
_SCROLL_JS = _ALL_JS + """
    let moved = false;
    for (const e of all) {
      const inner = e !== document.body && e !== document.documentElement
                    && /(auto|scroll)/.test(getComputedStyle(e).overflowY);
      const frame = e === document.scrollingElement && window !== window.top;
      if ((!inner && !frame) || e.scrollHeight <= e.clientHeight + 20 || !(e.textContent || '').includes('%')) continue;
      const before = e.scrollTop;
      e.scrollTop = arguments[0] ? 0 : before + e.clientHeight * 0.7;
      moved = moved || e.scrollTop !== before;
    }
    return moved;"""


def _click(driver, label, partner, wait=30):
    """Click the tab labelled `label` (next to `partner`) and nothing else. False when it never appears."""
    def press(d):
        element = d.execute_script(_FIND_JS, label, partner)
        if not element:
            return False
        if SHOW_BROWSER:
            time.sleep(1)                                   # let the red box be seen before the click
        try:
            element.click()                                 # a real mouse click
        except Exception:
            d.execute_script("arguments[0].click();", element)      # something covers it
        return True

    end = time.time() + wait
    while True:
        if _each_frame(driver, press):
            return True
        if time.time() > end:
            return False
        driver.execute_script("if (scrollY + innerHeight >= document.body.scrollHeight) scrollTo(0, 0);"
                              "else scrollBy(0, 500);")     # the widget may load only once it is on screen
        time.sleep(1)


def _read_table(driver, currencies, seen, wait=20):
    """Read the whole list, scrolling it step by step because only the rows on screen may exist."""
    def read(d):
        d.execute_script(_SCROLL_JS, True)
        out = {}
        for _ in range(80):
            time.sleep(0.3)
            text = d.execute_script(_TEXT_JS)
            seen.append(text)
            for symbol, longs in parse_dukascopy(text, currencies).items():
                out.setdefault(symbol, longs)
            if not d.execute_script(_SCROLL_JS, False):
                break
        return out

    end = time.time() + wait
    while True:
        got = _each_frame(driver, read)
        if got or time.time() > end:
            return got or {}
        seen.clear()
        time.sleep(1)


@st.cache_data(ttl=900, show_spinner=False)
def fetch_dukascopy():
    """{our symbol: (long %, time fetched, source, [long % 6 hours ago, 1 day ago, 5 days ago])}: consumers for pairs
    and assets, providers for single currencies. The Historical tab lists Last update, 6 hours ago, 1 day ago, 5 days ago."""
    if os.getenv("NO_BROWSER"):
        try:
            cache = json.loads((HERE / "sentiment_cache.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        out = {}
        for key in ("dukascopy", "myfxbook"):
            out.update({k: tuple(v[:3]) for k, v in cache.get(key, {}).get("data", {}).items()})
        return out
    from selenium import webdriver
    options = webdriver.ChromeOptions()
    for arg in ("--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled",
                "--window-size=1400,1000" if SHOW_BROWSER else "--window-size=1600,2400"):
        options.add_argument(arg)
    if not SHOW_BROWSER:
        options.add_argument("--headless=new")
        options.add_argument("user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")    # same as a normal window
    options.page_load_strategy = "eager"
    driver = webdriver.Chrome(options=options)
    out, log = {}, []
    try:
        driver.set_page_load_timeout(40)
        try:
            driver.get(DUKASCOPY_URL)
        except Exception as exc:                                # a slow advert must not end the read
            log.append(f"page load: {type(exc).__name__}: {str(exc)[:300]}")
        if not _click(driver, "historical", "current"):
            raise RuntimeError("could not find the Historical tab")
        time.sleep(BROWSER_PAUSE_SECONDS)
        for side, partner, currencies in (("consumers", "providers", False), ("providers", "consumers", True)):
            clicked = _click(driver, side, partner, wait=15)
            time.sleep(BROWSER_PAUSE_SECONDS)
            seen = []
            got = _read_table(driver, currencies, seen, wait=15) if clicked else {}
            log.append(f"===== {side}: tab clicked={clicked}, symbols read={len(got)}\n" + "\n-----\n".join(seen))
            try:
                driver.switch_to.default_content()
                driver.save_screenshot(str(DUKASCOPY_DEBUG.with_name(f"scorecard_dukascopy_{side}.png")))
            except Exception:
                pass
            fetched = datetime.now().strftime("%b %d %H:%M")
            out.update({k: (v[0], fetched, f"Dukascopy {side}", (list(v[1:4]) + [None] * 3)[:3]) for k, v in got.items()})
    except Exception as exc:
        log.append(f"FAILED: {type(exc).__name__}: {str(exc)[:500]}")
        raise
    finally:
        driver.quit()
        try:
            DUKASCOPY_DEBUG.write_text("\n\n".join(log), encoding="utf-8")
        except OSError:
            pass
    if not out:                                    # an error is not cached, so the next load tries again
        raise RuntimeError(f"no sentiment rows were read (see {DUKASCOPY_DEBUG.name})")
    return out


DUKASCOPY_LAST = HERE / "dukascopy_last.json"   # last good reading of each symbol
DUKASCOPY_KEEP_HOURS = 24                       # a saved reading older than this is not used


def load_retail():
    """(readings, note, symbols read this time). When Dukascopy fails, or misses some symbols, the saved reading from
    the last DUKASCOPY_KEEP_HOURS fills the gap and `note` says so."""
    try:
        saved = json.loads(DUKASCOPY_LAST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    try:
        fresh, failure = fetch_dukascopy(), None
    except Exception as exc:
        fresh, failure = {}, exc
    now = time.time()
    old = {k: v["reading"] for k, v in saved.items()
           if k not in fresh and now - v["saved"] <= DUKASCOPY_KEEP_HOURS * 3600}
    if fresh:
        for symbol, reading in fresh.items():       # keep the first save time while a cached reading is reused
            if saved.get(symbol, {}).get("reading") != list(reading):
                saved[symbol] = {"saved": now, "reading": list(reading)}
        try:
            _save_json(DUKASCOPY_LAST, saved)
        except OSError:
            pass
    if failure is not None and not old:
        raise failure
    note = ""
    if old:
        times = sorted({v[1] for v in old.values()})
        why = "Dukascopy could not be read" if failure is not None else f"Dukascopy did not return {len(old)} symbols"
        note = f"{why}; using the saved reading from {times[0]}."
    return {**old, **fresh}, note, list(fresh)


def crowd_score(long_pct):
    """Contrarian score from the small traders' long percentage: above 60 = -1, below 40 = +1, otherwise 0."""
    if long_pct > CROWD_MILD:
        return -1
    if long_pct < 100 - CROWD_MILD:
        return 1
    return 0


def cot_score(change):
    """Graded score from the weekly change in speculator long%: under 0.5 = 0, 0.5 to 2 = +-1, 2 or more = +-2."""
    size = abs(change)
    if size < COT_FLAT:
        return 0
    return sign(change) * (2 if size >= COT_STRONG else 1)


def cot_cell(c):
    if not c:
        return None, "no COT data"
    return cot_score(c["spec_change"]), f"long% {c['spec_long']:.1f}, weekly change {c['spec_change']:+.2f} ({c['date']})"


# ------------------------------------------------------------------ prices and yields
def tickers():
    return {**{p: f"{p}=X" for p in PAIRS}, **{k: v[1] for k, v in ASSETS.items()}}


PRICE_CACHE = HERE / "price_cache.csv"          # daily closes kept on disk, survives refreshes and restarts
PRICE_STATE = HERE / "price_cache_state.json"   # when Yahoo was last asked, and whether it answered
PRICE_REFRESH_SECONDS = 86400    # the PC job updates them at 10:00, 15:00, 17:00
PRICE_COOLDOWN_SECONDS = 900                    # after a refused download, leave Yahoo alone this long


def _read_prices():
    try:
        df = pd.read_csv(PRICE_CACHE, index_col=0, parse_dates=True)
        return {c: df[c].dropna() for c in df.columns if df[c].notna().any()}
    except (OSError, ValueError):
        return {}


def _read_state():
    try:
        return json.loads(PRICE_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _clean(close):
    """Yahoo mixes tz-aware and tz-naive dates: make them all naive days."""
    idx = pd.DatetimeIndex(close.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    close = close.copy()
    close.index = idx.normalize()
    return close[~close.index.duplicated(keep="last")]


def _download(names, period):
    """{symbol: closes} for one batch. Symbols Yahoo did not answer are left out."""
    import yfinance as yf
    try:
        df = yf.download([t for _, t in names], period=period, interval="1d", group_by="ticker",
                         auto_adjust=False, progress=False, threads=False)     # one at a time, no burst
    except Exception:
        return {}
    out = {}
    for symbol, t in names:
        try:
            close = df[t]["Close"].dropna()
        except KeyError:
            continue
        if len(close):
            out[symbol] = _clean(close)
    return out


def fetch_prices(names, force=False):
    """{symbol: daily close Series}, about 12 years. `names` = ((symbol, Yahoo ticker), ...).
    The long history is downloaded once; later calls only add the last month."""
    cached, state = _read_prices(), _read_state()
    if (__import__("os").getenv("NO_BROWSER") and cached      # prices from the PC
            and datetime.now().timestamp() - state.get("updated", 0) < 86400):
        return cached
    now = datetime.now().timestamp()
    wait = (0 if force else PRICE_REFRESH_SECONDS) if state.get("ok") else PRICE_COOLDOWN_SECONDS
    if now - state.get("tried", 0) < wait:
        return cached

    recent_enough = now - state.get("updated", 0) < 20 * 86400
    have = [n for n in names if n[0] in cached and recent_enough]
    need = [n for n in names if n not in have]
    got = {}
    if have:
        got.update(_download(have, "1mo"))
    if need and (not have or got):              # if the first batch was refused, do not send a second
        got.update(_download(need, "12y"))

    ok = len(got) >= len(names) / 2             # most symbols missing = rate limited
    for symbol, close in got.items():
        old = cached.get(symbol)
        cached[symbol] = close if old is None else close.combine_first(old)
    state = {"tried": now, "ok": ok, "updated": now if ok else state.get("updated", 0)}
    try:
        if got:
            tmp = PRICE_CACHE.with_suffix(".tmp")
            pd.DataFrame(cached).sort_index().to_csv(tmp)
            tmp.replace(PRICE_CACHE)
        PRICE_STATE.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass
    return cached


def currency_close(prices, ccy):
    """(daily price of one currency, where it came from), built from the dollar pairs.
    EUR, GBP, AUD, NZD: their XXXUSD pair.  CAD, CHF, JPY: USDXXX turned upside down, so up = currency stronger.
    USD: the USD_TECH pair, or an equal-weight basket of USD against the other seven."""
    def usd_in(other):                            # price of 1 USD in `other` (rises when USD strengthens)
        if other + "USD" in prices:
            return 1 / prices[other + "USD"]
        if "USD" + other in prices:
            return prices["USD" + other]
        return None

    if ccy != "USD":
        s = usd_in(ccy)
        pair = ccy + "USD" if ccy + "USD" in prices else "USD" + ccy + " inverted"
        return (None, "no dollar pair price") if s is None else (1 / s, pair)
    if USD_TECH != "basket":
        s = prices.get(USD_TECH)
        if s is None:
            return None, f"no {USD_TECH} price"
        return (s, USD_TECH) if USD_TECH.startswith("USD") else (1 / s, USD_TECH + " inverted")
    legs = [x for x in (usd_in(o) for o in ORDER if o != "USD") if x is not None]
    if len(legs) < 4:
        return None, "too few dollar pairs"
    logs = pd.concat([np.log(x) for x in legs], axis=1).ffill().dropna()
    return np.exp(logs.mean(axis=1)), f"basket of {len(legs)} dollar pairs"


def trend_score(close):
    """3-day vs 14-day SMA gives +/-2; one point is removed when the 14-day slope disagrees."""
    if close is None or len(close) < 15:
        return None, "no price data"
    fast, slow = close.rolling(3).mean(), close.rolling(14).mean()
    above, rising = fast.iloc[-1] > slow.iloc[-1], slow.iloc[-1] > slow.iloc[-2]
    score = (2 if rising else 1) if above else (-1 if rising else -2)
    return score, f"SMA3 {'above' if above else 'below'} SMA14, SMA14 {'rising' if rising else 'falling/flat'}"


def season_score(close, today=None):
    """Sign of this calendar month's average return over the previous 10 years."""
    today = today or date.today()
    if close is None:
        return None, "no price data"
    monthly = close.groupby([close.index.year, close.index.month]).last()
    returns = monthly.pct_change()
    picks = [v for (y, m), v in returns.items()
             if m == today.month and today.year - 10 <= y < today.year and pd.notna(v)]
    if len(picks) < 5:
        return None, "not enough history"
    avg = sum(picks) / len(picks)
    return sign(avg), f"{MONTHS[today.month - 1]} average {avg * 100:+.2f}% over {len(picks)} years"


def yield_trend(values, days=YIELD_SMA_DAYS):
    """+1 when the 2-year yield is above its 21-day average (rates rising), -1 when below."""
    if not values or len(values) < days:
        return 0, "no 2-year yield data"
    avg = sum(values[-days:]) / days
    return sign(round(values[-1] - avg, 6)), f"US 2Y {values[-1]:.2f}% vs {days}-day average {avg:.2f}%"


@st.cache_data(show_spinner=False)
def load_yields():
    """{currency: [(date, 2-year yield)]} oldest first, read from <YIELD_FOLDER>/yield_2y_<country>.json."""
    folders = [HERE / YIELD_FOLDER, HERE.parent / YIELD_FOLDER,
               *HERE.glob(f"*/{YIELD_FOLDER}"), *HERE.parent.glob(f"*/{YIELD_FOLDER}")]
    out = {}
    for ccy, country in CCY_COUNTRY.items():
        for folder in folders:
            path = folder / f"yield_2y_{country}.json"
            if not path.is_file():
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))["data"]
                points = sorted((date.fromisoformat(k), float(v)) for k, v in raw.items() if v is not None)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if points:
                out[ccy] = points
                break
    return out


def yield_cell(data, ccy, today=None):
    """(+1 yield above its 21-day SMA / -1 below, explanation), or None when there is no yield file for ccy."""
    points = data.get(("yield", ccy))
    if not points:
        return None
    values = [v for d, v in points if today is None or d <= today]
    if len(values) < YIELD_SMA_DAYS:
        return 0, f"{ccy}: not enough 2-year yield history"
    avg = sum(values[-YIELD_SMA_DAYS:]) / YIELD_SMA_DAYS
    return sign(round(values[-1] - avg, 4)), f"{ccy} 2Y {values[-1]:.3f}% vs {YIELD_SMA_DAYS}-day SMA {avg:.3f}%"


# ------------------------------------------------------------------ scoring
def macro_cells_fx(data, base, quote, today=None):
    cells = {}
    for column in FILE_RULES:
        if column == "rate":
            yb, yq = yield_cell(data, base, today), yield_cell(data, quote, today)
            if yb and yq:                                 # higher 2Y yield vs its own 21-day SMA = hawkish = bullish
                cells[column] = (yb[0] - yq[0], f"{yb[1]} | {yq[1]}")
                continue
            b, bt = real_rate(data, base)
            q, qt = real_rate(data, quote)
            cells[column] = (sign(round(b - q, 4)) if None not in (b, q) else 0, f"{bt} | {qt}")
        elif column in US_ONLY:
            if "USD" in (base, quote):
                s, text = surprise(data, column, "USD")
                cells[column] = (s if base == "USD" else -s, text)
            elif column in ("pce", "nfp"):
                cells[column] = (0, "")
            else:
                cells[column] = (None, "")
        else:
            b, bt = surprise(data, column, base)
            q, qt = surprise(data, column, quote)
            cells[column] = (b - q, f"{bt} | {qt}")
    return cells


def macro_cells_ccy(data, ccy, today=None):
    """One currency on its own: each release scored Actual - Forecast (Previous when there is no forecast)."""
    cells = {}
    for column in FILE_RULES:
        if column == "rate":
            got = yield_cell(data, ccy, today)
            if got:
                cells[column] = got
                continue
            real, text = real_rate(data, ccy)
            cells[column] = (sign(round(real, 4)) if real is not None else 0, text)
        elif column in US_ONLY and ccy != "USD":
            cells[column] = (None, "")
        else:
            cells[column] = surprise(data, column, ccy)
    return cells


def macro_cells_asset(data, group, ccy="USD", today=None):
    """Indices and commodities. `surprise` is +1 when good for the economy's currency (hot inflation = +1)."""
    foreign = group == "foreign_index"
    cells = {}
    for column in FILE_RULES:
        if column == "rate":
            s, text = yield_cell(data, ccy, today) or (rate_trend(data, ccy) if foreign else (0, "no 2-year yield data"))
            cells[column] = (-s, text)                    # rising rates are bearish
            continue
        if foreign and column in US_ONLY:
            cells[column] = (0 if column in ("pce", "nfp") else None, "")
            continue
        s, text = surprise(data, column, ccy)
        if column in INFLATION:
            s = -s                                        # cooler inflation is bullish
        elif group == "precious":
            s = -s                                        # strong growth / jobs is bearish for gold and silver
        cells[column] = (s, text)
    return cells


def bias(score):
    """-3..+3 Neutral, +4 and above Bullish, -4 and below Bearish, +/-7 and beyond Very Bullish / Very Bearish."""
    if score >= STRONG_AT:
        return "Very Bullish"
    if score >= BULL_AT:
        return "Bullish"
    if score <= -STRONG_AT:
        return "Very Bearish"
    if score <= -BULL_AT:
        return "Bearish"
    return "Neutral"


def build_rows(data, cot, prices, today=None, retail=None, only=None):
    retail = retail or {}
    rows = []
    for symbol in list(ASSETS) + PAIRS + CURRENCIES:
        if only is not None and symbol not in only:
            continue
        is_ccy = symbol in CURRENCIES
        is_fx = symbol in PAIRS
        group = "ccy" if is_ccy else "fx" if is_fx else ASSETS[symbol][0]
        close, source = currency_close(prices, symbol) if is_ccy else (prices.get(symbol), "")
        cells = {"trend": trend_score(close), "season": season_score(close, today)}
        if is_ccy:                                # say which dollar pair(s) the technicals came from
            cells = {k: (v, f"{source}: {t}") for k, (v, t) in cells.items()}

        if is_ccy:
            cells["cot"] = cot_cell(cot.get(CCY_COT[symbol]))
            cells.update(macro_cells_ccy(data, symbol, today))
        elif is_fx:
            base, quote = symbol[:3], symbol[3:]
            b, q = cot.get(CCY_COT[base]), cot.get(CCY_COT[quote])
            if b and q:
                cells["cot"] = (cot_score(b["spec_change"] - q["spec_change"]),
                                f"{base} long% change {b['spec_change']:+.2f} | {quote} {q['spec_change']:+.2f} ({b['date']})")
            else:
                cells["cot"] = (None, "no COT data")
            cells.update(macro_cells_fx(data, base, quote, today))
        else:
            cells["cot"] = cot_cell(cot.get(ASSETS[symbol][2]))
            cells.update(macro_cells_asset(data, group, INDEX_CCY.get(symbol, "USD"), today))

        if symbol in retail:                      # retail rule: above 60% long = -1, below 40% = +1
            long, as_of, source = retail[symbol][:3]
            score = crowd_score(long)
            if not REVERSE_PROVIDERS and source == "Dukascopy providers":
                score = -score
            cells["crowd"] = (score, f"{source} {long:.1f}% long, index {2 * long - 100:+.1f}% ({as_of})")
        else:
            cells["crowd"] = (0, "not listed on Dukascopy or FXBankForecast")
        score = sum(cells[k][0] for k, _, _ in COLUMNS if cells[k][0] is not None)
        rows.append({"symbol": symbol, "category": CATEGORY[group], "score": score, "bias": bias(score),
                     "cells": [cells[k][0] for k, _, _ in COLUMNS], "tips": [cells[k][1] for k, _, _ in COLUMNS]})
    return sorted(rows, key=lambda r: -r["score"])


# ================================================================== scorecard page
HISTORY_DAYS = 60             # length of the score history chart (about 2 months)
SOON_DAYS = 3                 # a date is marked '*' when the next release is this many days away or less
BRAND_TITLE = "Asset Scorecard"                      # header text, change to your own
BRAND_SUB = "Technicals, sentiment and macro bias"
YIELD_CODE = {"USD": "US", "EUR": "EU", "GBP": "UK", "JPY": "JP", "AUD": "AU", "NZD": "NZ", "CAD": "CA", "CHF": "CH"}
BULL_AT, STRONG_AT = 4, 7     # headline score: +4 or more Bullish, +7 or more Very Bullish; -4 or less Bearish, -7 or less Very Bearish; -3..+3 Neutral
GAUGE_SIZE = 190                            # gauge width (px)
GAUGE_MAX = 12                             # gauge runs from -GAUGE_MAX (Bear) to +GAUGE_MAX (Bull)


# ------------------------------------------------------------------ score history
HISTORY_FILE = HERE / "asset_score_history_v4.json"     # a new file: scores saved under the old rules are not mixed in, so the history is rebuilt


def load_history():
    """{'YYYY-MM-DD': {symbol: score}}"""
    try:
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_history(rows):
    """Keep one score per symbol per day (the latest run of the day wins)."""
    history = load_history()
    if not history and HISTORY_FILE.exists():
        return                                    # unreadable file: leave it, do not overwrite the past
    history[date.today().isoformat()] = {r["symbol"]: r["score"] for r in rows}
    try:
        tmp = HISTORY_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(history), encoding="utf-8")
        tmp.replace(HISTORY_FILE)
    except OSError:
        pass


RETAIL_HISTORY_FILE = HERE / "asset_retail_history.json"     # {'YYYY-MM-DD': {symbol: retail long %}}, one reading per day


def load_retail_history():
    try:
        return json.loads(RETAIL_HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_retail_history(retail):
    """Keep today's retail long % for every symbol (the latest read of the day wins), about 400 days back."""
    if not retail:
        return
    history = load_retail_history()
    if not history and RETAIL_HISTORY_FILE.exists():
        return                                    # unreadable file: leave it, do not overwrite the past
    history[date.today().isoformat()] = {k: v[0] for k, v in retail.items()}
    for day in sorted(history)[:-400]:
        del history[day]
    try:
        tmp = RETAIL_HISTORY_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(history), encoding="utf-8")
        tmp.replace(RETAIL_HISTORY_FILE)
    except OSError:
        pass


def retail_change(symbol, long):
    """Today's long % minus the long % of the latest earlier day on file; None when there is no earlier day yet."""
    today, history = date.today().isoformat(), load_retail_history()
    for day in sorted(history, reverse=True):
        value = history[day].get(symbol)
        if day < today and value is not None:
            return round(long - value, 2)
    return None


# ------------------------------------------------------------------ rebuilt history
@st.cache_data(ttl=3600, show_spinner=False)
def backfill_cached(symbol, day, crowd, stamp, _records, _prices, _us2y, _yields, _retail):
    """backfill() kept for an hour per symbol. `day`, `crowd` (the symbol's retail long %) and `stamp` (which data was
    loaded) are the cache key: a new day, sentiment reading or data read rebuilds it; clicking back to a symbol already seen is instant."""
    return backfill(symbol, _records, _prices, _us2y, _yields, _retail)


def backfill(symbol, records, prices, us2y, yields, retail):
    """{'YYYY-MM-DD': score} for each weekday of the past 2 months, rebuilt the way Top Setups rebuilds its
    1 Month Change. Crowd Sentiment has no history here, so it is held at today's reading."""
    out = {}
    for back in range(HISTORY_DAYS, 0, -1):
        day = date.today() - timedelta(days=back)
        if day.weekday() >= 5 and back != DELTA_DAYS:
            continue
        data, _ = load_macro(day)
        data.update({("yield", c): p for c, p in yields.items()})
        cut = {s: c.loc[:pd.Timestamp(day)] for s, c in prices.items()}
        rows = build_rows(data, cot_on(records, day), {s: c for s, c in cut.items() if len(c)},
                             today=day, retail=retail, only={symbol})
        out[day.isoformat()] = rows[0]["score"]
    return out


# ------------------------------------------------------------------ scorecard
VERY = 3                       # a section total of this size or more reads "Very Bullish / Very Bearish"
NAMES = {"gdp": "GDP Growth QoQ", "mpmi": "Manufacturing PMI", "spmi": "Service PMI", "retail": "Retail Sales YoY",
         "conf": "Consumer Confidence", "cpi": "CPI YoY", "ppi": "PPI YoY", "pce": "PCE YoY",
         "rate": "Interest Rates", "nfp": "Non-Farm Payroll", "unemp": "Unemployment Rate %",
         "claims": "Initial Jobless Claims", "adp": "ADP Employment Change", "jolts": "JOLTS Job Openings"}
SECTIONS = [("Economic growth", ["gdp", "mpmi", "spmi", "retail", "conf"]),
            ("Inflation", ["cpi", "ppi", "pce", "rate"]),
            ("Jobs market", ["nfp", "unemp", "claims", "adp", "jolts"])]
KEYS = [c[0] for c in COLUMNS]


# ------------------------------------------------------------------ small helpers
def tone(score):
    return "z" if not score else "p" if score > 0 else "n"


def word(total):
    if not total:
        return "Neutral"
    side = "Bullish" if total > 0 else "Bearish"
    return f"Very {side}" if abs(total) >= VERY else side


def pill(score, tip=""):
    label = "N/A" if score is None else "Neutral" if not score else "Bullish" if score > 0 else "Bearish"
    return f'<td class="pill" title="{escape(tip)}"><span class="tag {tone(score)}">{label}</span></td>'


def num(value, column="", ref=None, gap=False, frac=False):
    """Format one figure the way the scorecard shows it. `ref` is the actual, so a row keeps one unit (k / M)."""
    if value is None:
        return "-"
    if column in ("gdp", "unemp"):
        return f"{value:.2f}%"
    if column in INFLATION:
        return f"{value:.1f}%" if gap and frac else f"{value:g}%"
    if column == "retail":
        return f"{value:.2f}"
    if column in ("mpmi", "spmi", "conf"):
        return f"{value:.2f}" if gap else f"{value:g}"
    if column == "jolts":
        return f"{value:.2f}"
    mag = abs(value if ref is None else ref)
    if mag >= 1e6:
        return f"{value / 1e6:.2f}M"
    if mag >= 1e3:
        return f"{value / 1e3:.0f}k"
    return f"{round(value, 2):g}"


def tag(total):
    return f'<span class="tag {tone(total)}">{word(total)}</span>'


def head(title, total, first="Indicator"):
    """One header row: the section title, its bias beside it, then the column labels (left open for the caller)."""
    if title.startswith(OTHER_GROUP):
        return f'<tr class="head"><td>{OTHER_GROUP}</td><td></td>'
    return (f'<tr class="head"><td>{title}</td>'
            f'<td class="c"><span class="bw {tone(total)}">{word(total)}</span></td>')


def currencies_of(symbol):
    if symbol in PAIRS:
        return [symbol[:3], symbol[3:]]
    if symbol in CURRENCIES:
        return [symbol]
    return [INDEX_CCY.get(symbol, "USD")]


def table(body, cols):
    """Every bias table shares the same column widths, so the panels line up."""
    group = "".join(f'<col class="{c}">' for c in cols)
    return f'<table class="box"><colgroup>{group}</colgroup>{body}</table>'


# ------------------------------------------------------------------ left column
# Bias gauge: a half-circle dial of fine radial strokes (red = bearish, grey = neutral, blue = bullish) with a neon
# blue rim, a white inner arc and a red needle. The five zones match the headline labels.
GAUGE_ZONES = (("Very Bearish", "#fb253a"), ("Bearish", "#ed3957"), ("Neutral", "#c9ccd4"),
               ("Bullish", "#3e3ebe"), ("Very Bullish", "#5f5fe6"))
GAUGE_STROKES = 72               # number of radial strokes across the half circle


def _donut(score, size, rng=2.0, label=None):
    """Round white dial: red (Bear), grey (Neutral) and blue (Bull) ring, a needle at `score` (-rng..+rng) and the
    score underneath. `label` is shown when the pointer is over the dial."""
    cx, cy = 100, 100

    def pt(theta, rad):                          # theta: degrees clockwise from straight up
        a = math.radians(theta)
        return f"{cx + rad * math.sin(a):.1f},{cy - rad * math.cos(a):.1f}"

    def arc(a0, a1, rad):
        return f"M{pt(a0, rad)}A{rad},{rad} 0 0 1 {pt(a1, rad)}"

    to_deg = lambda v: max(-rng, min(rng, v)) / rng * 120
    lo = to_deg(BULL_AT - .5)                    # where Neutral ends on each side
    out = [f'<svg viewBox="0 0 200 200" width="{size}" style="display:block;margin:0 auto;max-width:100%">'
           f'<title>{label or "N/A"}</title><circle cx="{cx}" cy="{cy}" r="97" fill="#ffffff" stroke="#9a9a9a" stroke-width="3"/>']
    for a0, a1, colour in ((-120, -lo, "#e8453f"), (-lo, lo, "#d4d4d4"), (lo, 120, "#2f3fcf")):
        out.append(f'<path d="{arc(a0, a1, 76)}" fill="none" stroke="{colour}" stroke-width="20"/>')
    for i in range(-12, 13):                      # tick marks
        out.append(f'<path d="M{pt(i * 10, 60)}L{pt(i * 10, 64)}" stroke="#555555" stroke-width="1"/>')
    for x, y, text in ((48, 108, "Bear"), (100, 54, "Neutral"), (152, 108, "Bull")):
        out.append(f'<text x="{x}" y="{y}" font-size="12" font-weight="700" fill="#222222" text-anchor="middle">{text}</text>')
    if score is not None:
        deg = to_deg(score)
        out.append(f'<g class="g-needle" style="--a:{deg:.1f}deg;transform-origin:{cx}px {cy}px">'
                   f'<path d="M{cx - 6},{cy}L{cx},{cy - 68}L{cx + 6},{cy}Z" fill="#2f6fd6"/></g>')
    shown = "\u2014" if score is None else f"{score:+d}" if score else "0"
    out.append(f'<circle cx="{cx}" cy="{cy}" r="10" fill="#2f6fd6" stroke="#1d4a96" stroke-width="2"/>'
               f'<text x="{cx}" y="170" font-size="28" font-weight="700" fill="#101010" text-anchor="middle">{shown}</text></svg>')
    return "".join(out)


def gauge_panel(symbol, row, cells, rows):
    """Gauge and the four scores."""
    get = lambda *keys: sum(cells[k] or 0 for k in keys)
    total = row["score"]
    technical, sentiment = get("trend", "season"), get("cot", "crowd")
    svg = _donut(total, GAUGE_SIZE, rng=GAUGE_MAX, label=bias(total))
    def shade(v, overall):
        """No fill for zero (or a Neutral overall score); muted for a small score, bright for 3 and beyond."""
        if not v or (overall and abs(v) < BULL_AT):
            return ""
        return ("p" if v > 0 else "n") + ("2" if abs(v) >= VERY else "1")

    scores = "".join(f'<div class="sc"><span>{a}</span><b class="{shade(v, i == 0)}">{v}</b></div>'
                     for i, (a, v) in enumerate((("Overall score", total), ("Technical score", technical),
                                                 ("Sentiment score", sentiment),
                                                 ("Macroeconomic score", total - technical - sentiment))))
    return (f'<div class="box"><div class="banner {tone(total) if abs(total) >= BULL_AT else "z"}">{bias(total)}</div>'
            f'<div class="dial">{svg}</div><div class="scores">{scores}</div></div>')


# ------------------------------------------------------------------ TradingView quote
TV_QUOTE_URL = "https://scanner.tradingview.com/symbol"
TV_TICKER = {"DOW": "FOREXCOM:DJI", "SPX500": "FOREXCOM:SPXUSD", "NASDAQ": "FOREXCOM:NSXUSD",
             "RUSSELL": "OANDA:US2000USD", "NIKKEI": "OANDA:JP225USD", "DAX": "OANDA:DE30EUR",
             "FTSE100": "OANDA:UK100GBP", "GOLD": "OANDA:XAUUSD", "SILVER": "OANDA:XAGUSD", "UKOIL": "TVC:UKOIL",
             "USD": "TVC:DXY", "EUR": "TVC:EXY", "GBP": "TVC:BXY", "JPY": "TVC:JXY",
             "AUD": "TVC:AXY", "NZD": "TVC:ZXY", "CAD": "TVC:CXY", "CHF": "TVC:SXY"}


@st.cache_data(show_spinner=False)           # no timer: cleared on every page load, so it refreshes on reload only
def tv_quote(symbol):
    """(last price, daily % change) from TradingView, or None if it does not answer."""
    ticker = TV_TICKER.get(symbol, f"OANDA:{symbol}")
    try:
        r = requests.get(TV_QUOTE_URL, params={"symbol": ticker, "fields": "close,change", "no_404": "true"},
                         headers={"User-Agent": BROWSER_AGENT, "Origin": "https://www.tradingview.com",
                                  "Referer": "https://www.tradingview.com/"}, timeout=8)
        r.raise_for_status()
        data = r.json()
        return float(data["close"]), float(data["change"])
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None


def top_bar(symbol, rows, close=None):
    """Symbol selector only; live price, daily percentage change and sparkline are intentionally hidden."""
    return (f'<div class="top"><div class="pick"><div class="ddt"><span>Symbol: <b>{symbol}</b></span><span>&#9662;</span></div>'
            f'<div class="dd" id="dd">{list_panel(rows, symbol)}</div></div></div>')

def crowd_signal(symbol, cells, tips, retail):
    """The crowd sentiment signal, shown in the free cells to the right of the Technical bias rows."""
    score = cells["crowd"] or 0
    body, tip = '<div class="muted">No retail data</div>', tips["crowd"]
    if symbol in retail:
        long, as_of, _ = retail[symbol][:3]
        body = (f'<div class="cbar"><i class="l" style="width:{long:.2f}%">{long:.2f}%</i>'
                f'<i class="s" style="width:{100 - long:.2f}%">{100 - long:.2f}%</i></div>')
    return (f'<td class="signal" colspan="4" rowspan="3" title="{escape(tip)}"><div class="shead">'
            f'<span>Crowd sentiment signal</span><span class="bw {tone(score)}">{word(score)}</span></div>'
            f'<div class="sbody">{body}</div></td>')


def list_panel(rows, symbol):
    items = "".join(
        f'<div class="item{" on" if r["symbol"] == symbol else ""}" data-symbol="{r["symbol"]}">'
        f'<i>{"&#10003;" if r["symbol"] == symbol else ""}</i><span>{r["symbol"]}</span><b>{r["score"]}</b></div>'
        for r in sorted(rows, key=lambda r: r["symbol"]))
    return (f'<input id="search" placeholder="&#128269; Type to search" autocomplete="off">'
            f'<div id="list">{items}</div>')


def history_panel(history, symbol, rebuilt, today_score):
    """2 months of scores, one bar per calendar day (weekends repeat the last score). Days recorded live take
    priority; the rest are rebuilt."""
    start = (date.today() - timedelta(days=HISTORY_DAYS)).isoformat()
    scores = {d: (v, False) for d, v in rebuilt.items()}
    # saved scores from a currency's switch up to the code change used YoY: show the rebuilt (MoM) ones instead
    switched = [(RETAIL_MOM_FROM[c].isoformat(), RETAIL_CHANGED[c].isoformat()) for c in currencies_of(symbol) if c in RETAIL_MOM_FROM
                and rebuilt and (c == "USD" or retail_mom(c, RETAIL_CHANGED[c]))]
    scores.update({d: (v[symbol], True) for d, v in history.items() if symbol in v and d >= start
                   and not any(a <= d < b for a, b in switched)})
    scores[date.today().isoformat()] = (today_score, True)
    days, last = [], None
    for back in range(HISTORY_DAYS, -1, -1):
        d = (date.today() - timedelta(days=back)).isoformat()
        last = scores.get(d, last)
        if last:
            scores[d] = last
            days.append(d)
    W, H, head, foot = 405, 275, 6, 50                    # chart width and height, space above and for the dates
    top = max([GAUGE_MAX] + [abs(scores[d][0]) for d in days])     # widens only for an unusually large score
    mid = head + H / 2
    y = lambda v: mid - v / top * H / 2
    step = W / len(days)
    lo, hi = BULL_AT, STRONG_AT                           # band edges: Bullish and Very Bullish
    bands = ((top, hi, "#3f47cb"), (hi, lo, "#39419e"), (-lo, -hi, "#b65251"), (-hi, -top, "#ed6261"))
    svg = "".join(f'<rect x="0" y="{y(a):.1f}" width="{W}" height="{y(b) - y(a):.1f}" fill="{c}"/>' for a, b, c in bands)
    svg += "".join(f'<line x1="0" y1="{y(v):.1f}" x2="{W}" y2="{y(v):.1f}" stroke="#c9c9d0" stroke-opacity=".45" '
                   f'stroke-dasharray="2 3"/>' for v in (top, hi, lo, -lo, -hi, -top))
    for i, day in enumerate(days):
        v = scores[day][0]
        when = date.fromisoformat(day)
        label = f"{MONTHS[when.month - 1]} {when.day}"
        x = i * step
        svg += (f'<g><title>{label}\nScore: {v}</title>'
                f'<rect x="{x:.2f}" y="{head}" width="{step:.2f}" height="{H}" fill="transparent"/>'
                f'<rect x="{x:.2f}" y="{min(y(v), mid):.1f}" width="{step + .3:.2f}" '      # bars touch: one stepped shape
                f'height="{max(abs(y(v) - mid), 1):.1f}" fill="#bdbdbd" stroke="#d0d0d0" stroke-width=".5"/></g>')
        if (len(days) - 1 - i) % 6 == 0 and x > 20:           # a slanted date under every sixth bar
            svg += f'<text transform="translate({x + step / 2:.1f},{head + H + 14}) rotate(-30)" text-anchor="end">{label}</text>'
    return (f'<div class="box history"><div class="htitle">Score history</div>'
            f'<svg viewBox="0 0 {W} {head + H + foot}" class="hist">{svg}</svg></div>')


def price_stats(close):
    """Rows for the moving average and volatility box. Information only, none of it changes the score."""
    out = []
    if close is None or len(close) < 30:
        return out + [("Price data", "not available", "")]
    for n in (20, 50, 100, 200):
        if len(close) < n:
            out.append((f"{n} day SMA", "-", ""))
            continue
        above = close.iloc[-1] > close.tail(n).mean()
        out.append((f"{n} day SMA", "Bullish" if above else "Bearish", "tp" if above else "tn"))
    returns = close.pct_change().dropna()
    vol = returns.rolling(20).std().dropna().tail(252)
    rank = (vol < vol.iloc[-1]).mean()
    out.append(("Recent realized volatility", "Low" if rank < 1 / 3 else "High" if rank > 2 / 3 else "Medium", ""))
    m7, m90 = (returns.tail(n).abs().mean() * 100 for n in (7, 90))
    out.append(("Avg. daily move (7 days)", f"{m7:.2f}%".replace(".00%", "%"), "tp" if m7 > m90 else ""))
    out.append(("Avg. daily move (90 days)", f"{m90:.2f}%", ""))
    return out


def stats_panel(close):
    body = "".join(f'<div class="kv"><span>{a}</span><span class="{"tag " + c[1] if c else ""}">{b}</span></div>'
                   for a, b, c in price_stats(close))
    return f'<div class="box stats"><div class="title">Key SMAs</div>{body}</div>'


# ------------------------------------------------------------------ right column


def technicals_panel(symbol, cells, tips, retail):
    """Trend and seasonality, with the crowd sentiment signal beside them."""
    total = (cells["trend"] or 0) + (cells["season"] or 0)
    body = (f'{head("Technicals", total)}{crowd_signal(symbol, cells, tips, retail)}</tr>'
            f'<tr><td>4H / Daily Chart Trend</td>{pill(cells["trend"], tips["trend"])}</tr>'
            f'<tr><td>Seasonality Trend</td>{pill(cells["season"], tips["season"])}</tr>')
    return table(body, ("name", "bias", "v", "v", "v", "v"))


def cot_panel(symbol, cells, cot):
    single = symbol not in PAIRS and symbol not in CURRENCIES
    if single:
        legs = [(symbol, cot.get(ASSETS[symbol][2]))]
    else:
        legs = [(c, cot.get(CCY_COT[c])) for c in currencies_of(symbol)]
    if all(c for _, c in legs):
        signs = [sign(c["spec_net"]) for _, c in legs]
        net = sign(signs[0] - signs[1]) if len(signs) == 2 else signs[0]
        changes = [c["spec_change"] for _, c in legs]
        latest = cot_score(changes[0] - changes[1]) if len(changes) == 2 else cot_score(changes[0])
    else:
        net = latest = None

    def stack(fn, css=lambda c: ""):
        lines = []
        for name, c in legs:
            tag = f"<small>{name}</small> " if len(legs) == 2 else ""
            lines.append(f'{tag}<span class="{css(c) if c else ""}">{fn(c) if c else "-"}</span>')
        return "<br>".join(lines)

    when = ", ".join(f"{n} report {c['date']}" for n, c in legs if c)
    values = (f'<td class="r">{stack(lambda c: format(c["spec_long"], ".2f") + "%")}</td>'
              f'<td class="r">{stack(lambda c: format(100 - c["spec_long"], ".2f") + "%")}</td>'
              f'<td class="r">{stack(lambda c: format(c["spec_change"], "+.2f") + "%", lambda c: "t" + tone(c["spec_change"]))}</td>')
    # published on the Friday after the Tuesday the positions are counted
    released = ", ".join(f"{n} released {date.fromisoformat(c['date']) + timedelta(days=COT_LAG_DAYS):%b %d}"
                         for n, c in legs if c)
    dates = []
    for _, c in legs:
        if not c:
            dates.append("-")
            continue
        out_day = date.fromisoformat(c["date"]) + timedelta(days=COT_LAG_DAYS)
        soon = 0 <= (out_day + timedelta(days=7) - date.today()).days <= SOON_DAYS       # next Friday's report
        dates.append(f'<span class="{"soon" if soon else ""}">{_nb(out_day)}{"*" if soon else ""}</span>')
    values += f'<td class="r">{"<br>".join(dates)}</td>'
    body = (head("Institutional activity", cells["cot"]) +
            '<td class="r">Long %</td><td class="r">Short %</td><td class="r">Change %</td><td class="r">Date</td></tr>'
            f'<tr><td>COT - Net Positioning</td>{pill(net)}<td></td><td></td><td></td><td></td></tr>'
            f'<tr title="{escape(when + " | " + released)}"><td>COT - Latest Change</td>{pill(latest)}{values}</tr>')
    return table(body, ("name", "bias", "v", "v", "v", "v"))


def rate_row(symbol, cells, tips, data):
    ccys = currencies_of(symbol)
    score = cells["rate"]
    if symbol in PAIRS or symbol in CURRENCIES:
        if all(("yield", c) in data for c in ccys):
            def phrase(c):
                p = data[("yield", c)]
                vals = [v for _, v in p]
                up = len(vals) >= YIELD_SMA_DAYS and vals[-1] > sum(vals[-YIELD_SMA_DAYS:]) / YIELD_SMA_DAYS
                return f"{YIELD_CODE[c]}02 {'rising (hawkish)' if up else 'falling (dovish)'}"
            name = (f"{YIELD_CODE[ccys[0]]}02 Yield ({YIELD_SMA_DAYS} day SMA)" if len(ccys) == 1
                    else f"2Y Yield ({YIELD_SMA_DAYS} day SMA)")
            text = (f"The 2yr yield is {phrase(ccys[0]).split(' ', 1)[1]}" if len(ccys) == 1
                    else " &nbsp;|&nbsp; ".join(phrase(c) for c in ccys))
        else:
            reals = [(c, real_rate(data, c)[0]) for c in ccys]
            name = f"{YIELD_CODE[ccys[0]]}02 Yield ({YIELD_SMA_DAYS} day SMA)" if len(ccys) == 1 else "Real Interest Rate"
            text = " &nbsp;|&nbsp; ".join(f"{c} {'n/a' if v is None else format(v, '+.2f') + '%'}" for c, v in reals)
    else:
        ccy = ccys[0]
        name = f"{YIELD_CODE[ccy]}02 Yield ({YIELD_SMA_DAYS} day SMA)"
        text = ("The 2yr yield is falling (dovish)" if score > 0 else      # already flipped for assets
                "The 2yr yield is rising (hawkish)" if score < 0 else escape(tips["rate"]))
    days = []
    for c in ccys:
        points = data.get(("yield", c))
        days.append(f"{points[-1][0]:%b %d}".replace(" ", "\u00a0") if points else "-")
    return (f'<tr><td>{name}</td>{pill(cells["rate"], tips["rate"])}<td class="c" colspan="4">{text}</td>'
            f'<td class="r">{" / ".join(days)}</td></tr>')


def row_matches(ccy, name, column=None, info=None, title=None):
    """True when the calendar release `name` belongs to this row."""
    if title is not None:
        return _series(name) == _series(title)               # Prel and Final are one row
    if info is not None:
        return info_matches(ccy, name, info)
    pattern = PREFER_TE.get((column, ccy))
    return (bool(pattern.search(name)) if pattern else _column_of(name) == column) and not info_matches(ccy, name)


# ------------------------------------------------------------------ revised "Previous" figures
_STAGE = re.compile(r"\b(?:flash|final|prel|preliminary|adv|advance|2nd est|3rd est|second estimate|third estimate)\b")


def _series(title):
    """A release title without its stage, so 'GDP Growth Rate QoQ Flash' and '... Final' are one series."""
    return " ".join(_STAGE.sub(" ", _norm_title(title)).split())


def revision(ccy, reading=None, column=None, info=None, title=None):
    """The revision of a row's previous figure, or None when it was not revised (or cannot be told).
    'now' is the Previous the calendar shows with the latest release; 'was' is what was first released for that period:
    the saved calendar release of the period before, else the data file's own earlier value."""
    if column == "claims":                                  # no Trading Economics revision on claims
        return None
    events = [e for e in saved_te_events([ccy]).get(ccy, [])
              if e.get("refdate") and e.get("actual") is not None and row_matches(ccy, e["title"], column, info, title)]
    if reading and reading.get("label"):                    # only the release of the period the row is showing
        y, m, d = date_key(reading["label"])
        def same_period(ref):
            ref = date.fromisoformat(str(ref)[:10])
            if column == "gdp":                              # quarterly: a file may label Q3 'Jul', the calendar 'Sep'
                return ref.year == y and (ref.month - 1) // 3 == m // 3
            return (ref.year, ref.month) == (y, m + 1) and (not d or ref.day == d)
        events = [e for e in events if same_period(e["refdate"])]
    if not events:
        return None
    new = max(events, key=lambda e: (str(e["refdate"]), str(e.get("time"))))
    now = new.get("previous")
    if now is None:
        return None
    ref, name = date.fromisoformat(str(new["refdate"])[:10]), _series(new["title"])
    max_gap = 10 if "claims" in name else 100 if re.search(r"\bgdp\b|\bqoq\b", name) else 45   # the period just before
    older = [e for e in saved_te_events([ccy]).get(ccy, [])
             if e.get("refdate") and e.get("actual") is not None and _series(e["title"]) == name
             and 0 < (ref - date.fromisoformat(str(e["refdate"])[:10])).days <= max_gap]
    was = None
    if older:
        was = max(older, key=lambda e: (str(e["refdate"]), str(e.get("time"))))["actual"]
    elif reading and len(reading.get("rows") or []) > 1:    # the file, only when it is clearly the same series
        rows = reading["rows"]
        k = _unit_scale(column, new["actual"], rows)
        if abs(new["actual"] * k - reading["actual"]) <= 1e-6 * max(1.0, abs(reading["actual"])):
            was = rows[-2] / k
    if was is None or abs(now - was) < 1e-9:
        return None
    texts = (new.get("texts") or ["", "", ""]) + ["", "", ""]
    return {"now": now, "was": was, "text": texts[2], "actual": new["actual"]}


def revised_span(shown, was, up):
    """A revised figure: blue when revised up, red when revised down, in smaller text."""
    tip = f"Revised {'up' if up else 'down'} from {was}"
    return f'<span class="rev t{"p" if up else "n"}" title="{escape(tip)}">{escape(shown)}</span>'


def in_coming_week(stamp, now=None):
    """True for a release up to this week's Sunday, Nairobi time. On Saturday and Sunday: up to next week's Sunday."""
    zone = timezone(timedelta(hours=3))
    today = (now or datetime.now(zone)).astimezone(zone).date()
    end = today + timedelta(days=6 - today.weekday() + (7 if today.weekday() >= 5 else 0))
    when = datetime.fromisoformat(str(stamp)[:19]).replace(tzinfo=timezone.utc)
    return when.astimezone(zone).date() <= end


def upcoming_event(ccy, column=None, info=None, title=None):
    """The next release of one row: a scored column, an info row (core CPI ...) or a calendar title."""
    since, found = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat(), []
    for e in te_upcoming().get(ccy, []):
        if str(e.get("time"))[:10] < since or not in_coming_week(e["time"]):
            continue
        if row_matches(ccy, e["title"], column, info, title):
            found.append(e)
    return min(found, key=lambda e: str(e["time"])) if found else None


def coming_span(event):
    """The coming release day, on this computer's clock, highlighted yellow."""
    return f'<span class="coming">{_nb(_local_day(event["time"]))}</span>'


def date_cell(label, event):
    """The last release day, or, when the next release is on the calendar, that coming day in yellow."""
    return coming_span(event) if event else label


def previous_of(column, ccy, reading, te=True):
    """The previous release for a row. The reading's own figure first, then the file's second-newest value, then the
    Trading Economics calendar's Previous for the same release."""
    if not reading:
        return None
    if reading.get("previous") is not None:
        return reading["previous"]
    rows = [v for v in reading.get("rows") or [] if v is not None]
    if len(rows) > 1:
        return rows[-2]
    if not te:
        return None
    try:
        items = [i for group in te_indicators().get(ccy, {}).values() for i in group
                 if i.get("previous") is not None and _column_of(i["title"]) == column]
        if not items:
            return None
        item = max(items, key=lambda i: str(i["time"]))
        scale = _unit_scale(column, item.get("actual"), rows) if ccy == "USD" and rows else None
        return round(item["previous"] * scale, 6) if scale is not None else _full_number(column, item["previous"], item.get("previous_text"))
    except Exception:
        return None


HIDE_USD_ISM = False     # True: the ISM Manufacturing / ISM Service rows are not listed for USD (the score still uses them)


def compact(body):
    """Take the Previous column out of a macro table and put it in each row's hover text instead."""
    plain = lambda cell: unescape(re.sub(r"<[^>]+>", "", cell)).strip()

    def row(match):
        attrs, inner = match[1], match[2]
        tds = re.findall(r"<td\b[^>]*>.*?</td>", inner, flags=re.S)
        if len(tds) == 7:                                # name, bias, actual, forecast, previous, surprise, date
            keep, extra = tds[:4] + tds[5:], f"Previous: {plain(tds[4])}"
        elif len(tds) == 4:                              # the yield row: name, bias, text, date
            keep, extra = tds[:2] + [tds[2].replace('colspan="4"', 'colspan="3"'), tds[3]], ""
        else:
            return match[0]
        if "head" in attrs:
            return f"<tr{attrs}>{''.join(keep)}</tr>"
        old = re.search(r' title="([^"]*)"', attrs)
        tip = "\n".join(x for x in (unescape(old[1]) if old else "", extra) if x)
        return f'<tr title="{escape(tip)}">{"".join(keep)}</tr>'

    return re.sub(r"<tr([^>]*)>(.*?)</tr>", row, body, flags=re.S)


def macro_panel(title, keys, symbol, cells, tips, data):
    ccys = currencies_of(symbol)
    asset = symbol not in PAIRS and symbol not in CURRENCIES
    last_row = ""
    body = (head(title, sum(cells[k] or 0 for k in keys)) +
            '<td class="r">Actual</td><td class="r">Forecast</td><td class="r">Previous</td>'
            '<td class="r">Surprise</td><td class="r">Date</td></tr>')
    for k in keys:
        if k == "rate":
            last_row = rate_row(symbol, cells, tips, data)      # the yield row goes after every other release
            continue
        shown = [c for c in ccys if (k not in US_ONLY or c == "USD")]
        if HIDE_USD_ISM and k in ("mpmi", "spmi"):
            shown = [c for c in shown if c != "USD"]         # the USD ISM figures are not listed (still scored)
        own = data.get((k, shown[0]), {}).get("name") if len(shown) == 1 else None
        name = (USD_NAMES[k] if shown == ["USD"] and k in USD_NAMES else
                NAMES[k] if k in ("mpmi", "spmi", "cpi", "ppi") else (own or NAMES[k]))
        if k == "retail" and len(shown) == 2 and set(shown) & set(RETAIL_MOM_FROM):
            name = "Retail Sales (NZD QoQ; others MoM)"
        if k == "retail" and len(shown) == 1 and shown[0] in RETAIL_MOM_FROM and not own:
            name = "Retail Sales QoQ" if shown[0] == "NZD" else "Retail Sales MoM"
        label = f'<td>{escape(name)}</td>{pill(cells[k], tips[k])}'
        if not shown or (cells[k] is None and shown not in (["USD"], ["CAD"]) and not any(data.get((k, c)) for c in shown)):
            continue                                         # would read N/A: the coloured Trading Economics rows below replace it
        #                                                      (not for USD: it lists only its own indicators, so a gap stays visible as N/A)
        cols, periods = [[], [], [], [], []], []
        for c in shown:
            r = data.get((k, c))
            bench = benchmark(r)[0] if r else None
            gap = round(r["actual"] - bench, 4) if bench is not None else None
            tag = ""                                         # a pair shows base / quote on one line, base first
            # blue = good surprise, red = bad: lower is good for jobless figures, and for inflation on assets
            good = None if gap is None else -gap if k in LOWER_IS_STRONG or (asset and k in INFLATION) else gap
            frac = bool(r) and any(x is not None and x != int(x) for x in (r["actual"], bench))
            cols[0].append(tag + (num(r["actual"], k, r["actual"]) if r else "-"))
            cols[1].append(num(r["forecast"], k, r["actual"]) if r else "-")
            rev = revision(c, r, column=k) if r else None
            if not r:
                cols[2].append("-")
            elif not rev:
                cols[2].append(num(previous_of(k, c, r), k, r["actual"]))
            else:                                            # put the calendar's figures in the row's unit
                if c == "USD" and r.get("rows"):
                    scale = _unit_scale(k, rev["actual"], r["rows"])
                    now, was = rev["now"] * scale, rev["was"] * scale
                else:
                    now = _full_number(k, rev["now"], rev["text"])
                    was = _full_number(k, rev["was"], rev["text"])
                cols[2].append(revised_span(num(round(now, 6), k, r["actual"]), num(round(was, 6), k, r["actual"]),
                                            rev["now"] > rev["was"]))
            cols[3].append("-" if gap is None else
                           f'<span class="t{tone(good)}">{num(gap, k, r["actual"], True, frac)}</span>')
            up = upcoming_event(c, column=k)
            cols[4].append(tag + date_cell(date_label(r, k), up))
            periods.append((f"{c} {r['label']}" + (f", next release {r['next']:%b %d}" if r.get("next") else ""))
                           if r else f"{c} no data")
        body += (f'<tr title="{escape(", ".join(periods))}">{label}' +
                 "".join(f'<td class="r">{" / ".join(v)}</td>' for v in cols) + "</tr>")
        for c in ccys:
            if symbol not in PAIRS and k in INFO_BY_CCY.get(c, {}):    # pairs list scored rows only
                body += usd_info_row(k, ccys, asset, c)
    if symbol not in PAIRS:
        body += extra_rows(title, ccys, asset)
    if title == "Jobs market" and symbol not in PAIRS:
        body += extra_rows(OTHER_GROUP, ccys, asset)  # keep ungrouped indicators in the same macro table
    body += last_row
    return table(compact(body), ("name", "bias", "v", "v", "v", "v"))


# A scored row whose figures come from one named Trading Economics release instead of the data file:
# (column, currency) -> title pattern. The file's own reading for that column is replaced by this release.
PREFER_TE = {("conf", "AUD"): re.compile(r"westpac consumer confidence index", re.I),
             ("conf", "EUR"): re.compile(r"^\s*consumer confidence(\s+(flash|final))?\s*$", re.I),
             ("retail", "AUD"): re.compile(r"^\s*(?:retail sales|household spending) mom\s*$", re.I),
             ("retail", "CAD"): re.compile(r"^\s*retail sales mom(\s+final)?\s*$", re.I),
             ("retail", "GBP"): re.compile(r"^\s*retail sales mom\s*$", re.I),
             ("retail", "NZD"): re.compile(r"^\s*retail sales qoq\s*$", re.I),
             ("retail", "EUR"): re.compile(r"^\s*retail sales mom(\s+(prel|final|flash))?\s*$", re.I),
             ("retail", "CHF"): re.compile(r"^\s*retail sales mom(\s+(prel|final|flash))?\s*$", re.I),
             ("retail", "JPY"): re.compile(r"^\s*retail sales mom(\s+(prel|final))?\s*$", re.I),
             ("conf", "NZD"): re.compile(r"westpac.*consumer confidence|consumer confidence.*westpac", re.I)}
PREFER_TE.update({("retail", c): re.compile(r"^\s*retail sales yoy\s*$", re.I) for c in RETAIL_YOY})
# USD: the series shown on the MacroMicro pages, by their Trading Economics calendar titles
PREFER_TE.update({(column, "USD"): re.compile(rf"^\s*(?:{title})", re.I) for column, title in {
    "gdp": r"gdp growth rate qoq", "mpmi": r"ism manufacturing pmi",
    "spmi": r"ism (?:services|non.manufacturing) pmi", "retail": r"retail sales mom",
    "conf": r"cb consumer confidence", "cpi": r"inflation rate yoy", "pce": r"pce price index yoy",
    "nfp": r"non.?farm payrolls\s*$", "unemp": r"unemployment rate\s*$",
    "adp": r"adp employment change\s*$",
    "jolts": r"jolts? job openings\s*$"}.items()})

def _period_label(column, period):
    """'Nov 2026', or 'Dec 12 2026' for weekly claims."""
    day = f" {period.day:02d}" if column == "claims" else ""
    return f"{MONTHS[period.month - 1]}{day} {period.year}"


def _full_number(column, value, text):
    """The calendar stores 187K as 187: put the thousands back. JOLTS stays in millions."""
    if value is None or column not in ("nfp", "adp", "claims"):
        return value
    unit = re.search(r"\d\s*([KM])", str(text), re.I)
    return value * {"K": 1e3, "M": 1e6}[unit[1].upper()] if unit else value


def prefer_te_readings(data):
    """Where a column is tied to one Trading Economics release (PREFER_TE), use that release.
    USD is the exception: its figures and forecasts come from your JSON files. A calendar release is used only when it
    is for a newer period than the file's, or when it supplies the forecast the file lacks for the same period."""
    store = te_indicators()
    for (column, ccy), pattern in PREFER_TE.items():
        items = [i for group in store.get(ccy, {}).values() for i in group
                 if pattern.search(i["title"]) and i.get("actual") is not None]
        if not items:
            continue                                          # nothing stored yet: the file's own reading stays
        item = max(items, key=lambda i: str(i["time"]))
        try:
            period = date.fromisoformat(str(item["period"])[:10])
            released = date.fromisoformat(str(item["time"])[:10])
        except ValueError:
            continue
        label, have = _period_label(column, period), data.get((column, ccy))
        if ccy == "USD" and have:
            if date_key(label) < date_key(have["label"]):
                continue                                      # the file is already ahead of the calendar
            if date_key(label) == date_key(have["label"]):
                k = _unit_scale(column, item["actual"], have["rows"])
                theirs, ours = have["actual"], item["actual"] * k
                if abs(theirs - ours) <= 0.1 * max(abs(theirs), abs(ours), 1):
                    if have.get("forecast") is None and item.get("forecast") is not None:
                        have["forecast"] = round(item["forecast"] * k, 6)
                    continue                                  # same period and the same figure: the file stays
                # the file's actual disagrees with the calendar (another series, say): the calendar release replaces it
        texts = [item.get(f"{k}_text", "") for k in ("actual", "forecast", "previous")]
        k = _unit_scale(column, item["actual"], have["rows"]) if ccy == "USD" and have else None
        actual, forecast, previous = ((None if item.get(n) is None else round(item[n] * k, 6)) if k is not None
                                      else _full_number(column, item.get(n), t)
                                      for n, t in zip(("actual", "forecast", "previous"), texts))
        data[(column, ccy)] = {"label": label, "actual": actual,
                               "forecast": forecast, "previous": previous,
                               "rows": [v for v in (previous, actual) if v is not None],
                               "released": (released, TE_SOURCE), "name": item["title"]}


LOWER_TITLE = re.compile(r"unemploy|jobless|claimant|claims|redundanc|layoff|job cuts|labou?r cost|unit labor", re.I)


# USD releases listed under the scored row named here, but not added to the score. Only these are shown for USD,
# besides the scored rows: after column -> (label, JSON file prefixes, calendar title)
USD_NAMES = {"gdp": "Real GDP Growth Rate",
             "mpmi": "ISM Manufacturing PMI", "spmi": "ISM Service Index",
             "retail": "Retail Sales MoM", "conf": "CB Consumer Confidence Index",
             "cpi": "CPI YoY", "ppi": "PPI YoY", "pce": "PCE YoY",
             "nfp": "Nonfarm Payrolls", "unemp": "Unemployment Rate",
             "claims": "Initial Jobless Claims",
             "adp": "ADP Nonfarm Employment",
             "jolts": "JOLTS Total Nonfarm Job Openings"}
# Calendar titles are compared in lower case with the punctuation turned into spaces ('CPI Trimmed-Mean YoY' ->
# 'cpi trimmed mean yoy'), from the start of the title, so '... Final' and '... Flash' also match. Several wordings of
# each indicator are listed so that a renamed release is not missed; MoM / QoQ releases are always ignored (_NOT_YOY).
_CORE_FILES = ["core_cpi_yoy", "core_inflation_rate_yoy", "core_cpi", "cpi_core_yoy", "core_consumer_prices_yoy",
               "underlying_inflation_yoy", "core_inflation"]
_CORE_TITLES = (r"core inflation(?: rate)?|core cpi|cpi core|core consumer prices?(?: index)?|core price index|"
                r"underlying inflation|underlying cpi")
_NOT_YOY = re.compile(r"\b(?:mom|m m|qoq|q q|weekly|flash estimate mom)\b")
USD_INFO = {"retail": ("Retail Sales YoY", ["retail_sales_yoy"], r"retail sales yoy"),
            "cpi": ("Core CPI YoY", _CORE_FILES, _CORE_TITLES),
            "ppi": ("Core PPI YoY", ["core_ppi_yoy", "core_ppi"],
                    r"core ppi|ppi core|core producer prices?(?: index)?|producer prices? core"),
            "pce": ("Core PCE YoY", ["core_pce_yoy", "core_pce"],
                    r"core pce(?: price index| prices?)?|pce core(?: price index)?|pce price index core"),
            "adp": ("Average Hourly Earnings (YoY)",
                    ["average_hourly_earnings_yoy", "average_hourly_earnings", "ahe_yoy", "hourly_earnings_yoy",
                     "avg_hourly_earnings_yoy", "average_hourly_earnings_yoy_sa"],
                    r"average hourly earnings|avg hourly earnings|hourly earnings|average earnings")}
AUD_INFO = {"retail": ("Retail Sales YoY", ["retail_sales_yoy"], r"(?:retail sales|household spending) yoy"),
            "cpi": ("Core CPI YoY", _CORE_FILES + ["trimmed_mean_cpi_yoy", "cpi_trimmed_mean_yoy"],
                    _CORE_TITLES + r"|trimmed mean cpi|cpi trimmed mean|rba trimmed mean|weighted median cpi|cpi weighted median")}
CAD_INFO = {"retail": ("Retail Sales YoY", ["retail_sales_yoy"], r"retail sales yoy"),
            "cpi": ("Core CPI YoY", _CORE_FILES + ["cpi_median_yoy", "cpi_trimmed_mean_yoy", "cpi_common_yoy"],
                    _CORE_TITLES + r"|cpi trimmed mean|trimmed mean cpi|cpi median|median cpi|cpi common|common cpi")}
EUR_INFO = {"retail": ("Retail Sales YoY", ["retail_sales_yoy"], r"retail sales yoy"),
            "cpi": ("Core CPI YoY", _CORE_FILES, _CORE_TITLES + r"|hicp core|core hicp")}
GBP_INFO = {"retail": ("Retail Sales YoY", ["retail_sales_yoy"], r"retail sales yoy"),
            "cpi": ("Core CPI YoY", _CORE_FILES, _CORE_TITLES)}
JPY_INFO = {"retail": ("Retail Sales YoY", ["retail_sales_yoy"], r"retail sales yoy"),
            "cpi": ("Core CPI YoY", _CORE_FILES, _CORE_TITLES)}       # 'Inflation Rate Ex-Food and Energy YoY' is not matched
NZD_INFO = {"retail": ("Retail Sales YoY", ["retail_sales_yoy"], r"retail sales yoy"),
            "cpi": ("Core CPI YoY", _CORE_FILES + ["cpi_trimmed_mean_yoy", "trimmed_mean_cpi_yoy"],
                    _CORE_TITLES + r"|cpi trimmed mean|trimmed mean cpi|sectoral factor model|rbnz core|weighted median cpi")}
CHF_INFO = {"retail": ("Retail Sales YoY", ["retail_sales_yoy"], r"retail sales yoy")}
INFO_BY_CCY = {"CHF": CHF_INFO, "USD": USD_INFO, "AUD": AUD_INFO, "CAD": CAD_INFO, "EUR": EUR_INFO, "GBP": GBP_INFO,
               "JPY": JPY_INFO, "NZD": NZD_INFO}      # unscored rows listed under a scored row, per currency


def _norm_title(title):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(title).lower()).split())


def info_matches(ccy, title, column=None):
    """True when a calendar title is one of the listed (unscored) rows of this currency (of one `column` when given)."""
    text = _norm_title(title)
    rows = INFO_BY_CCY.get(ccy, {})
    rows = rows.values() if column is None else [rows[column]] if column in rows else []
    return not _NOT_YOY.search(text) and any(re.match(rf"(?:{v[2]})", text) for v in rows)


# Shown only while neither a data file nor the calendar has the figure: (column, currency) -> reading (Australia Core CPI, Oct 2026)
INFO_FALLBACK = {("cpi", "AUD"): {"label": "Oct 2026", "actual": 3.8, "forecast": None, "previous": 3.6}}
USD_INFO_ALIKE = {"adp": r"hourly|earnings|wage"}      # file-name pattern used when the usual names are not found


def usd_info_row(column, ccys, asset, ccy="USD"):
    """The unscored USD row that follows `column`. Figures, forecast and release day come from its JSON file; the
    newest calendar release is used when the file is missing or older. "" when neither has it."""
    label, prefixes, pattern = INFO_BY_CCY[ccy][column]
    files, reading = find_files(), None
    for prefix in prefixes:
        if (prefix, CCY_COUNTRY[ccy]) in files:
            reading = newest_copy(files[(prefix, CCY_COUNTRY[ccy])])[1]
            break
    alike = USD_INFO_ALIKE.get(column)
    if reading is None and alike:                  # no file under the usual names: take any USD file named like it
        for (name, country), paths in sorted(files.items()):
            if country == CCY_COUNTRY[ccy] and re.search(alike, name) and not re.search(r"mom|qoq|week", name):
                reading = newest_copy(paths)[1]
                if reading:
                    break
    items = [i for group in te_indicators().get(ccy, {}).values() for i in group
             if re.match(rf"(?:{pattern})", _norm_title(i["title"])) and not _NOT_YOY.search(_norm_title(i["title"]))
             and i.get("actual") is not None]
    item = max(items, key=lambda i: str(i["time"])) if items else None
    if item:
        when = date.fromisoformat(str(item["period"])[:10])
        mine = f"{MONTHS[when.month - 1]} {when.year}"
        seen = (date.fromisoformat(str(item["time"])[:10]), TE_SOURCE)
        if not reading or date_key(mine) > date_key(reading["label"]):
            reading = {"label": mine, "actual": item["actual"], "forecast": item.get("forecast"),
                       "previous": item.get("previous"), "released": seen}
        elif reading["label"] == mine:
            if reading.get("forecast") is None:
                reading["forecast"] = item.get("forecast")
            if not reading.get("released"):
                reading["released"] = seen
    if not reading:
        reading = INFO_FALLBACK.get((column, ccy))
    if not reading:
        similar = sorted({n for (n, c) in files if c == CCY_COUNTRY[ccy] and re.search(r"earn|wage|hourly", n)})
        tip = (f"{ccy} {label}: no data file or calendar release found (looked for {', '.join(prefixes)}; "
               f"similar {ccy} files on disk: {', '.join(similar) or 'none'})")
        tag = f"<small>{ccy}</small> " if len(ccys) == 2 else ""
        return (f'<tr title="{escape(tip)}"><td>{tag}{label}</td><td class="pill z">-</td>'
                '<td class="r">-</td><td class="r">-</td><td class="r">-</td><td class="r">-</td><td class="r">-</td></tr>')
    actual, forecast, previous = reading["actual"], reading.get("forecast"), previous_of(column, ccy, reading, te=False)
    bench = forecast if forecast is not None else previous
    gap = None if bench is None else round(actual - bench, 4)
    good = None if gap is None else -gap if asset and column in INFLATION else gap
    show = lambda v: "-" if v is None else f"{v:.2f}%"
    tip = (f"{ccy} {label} {reading['label']}; previous {show(previous)}; "
           "shown for information, not added to the score")
    tag = f"<small>{ccy}</small> " if len(ccys) == 2 else ""
    mark = pill(good, tip) if good is not None else '<td class="pill z">-</td>'
    diff = "-" if gap is None else f"{gap:+.2f}%"
    up = upcoming_event(ccy, info=column)
    rev = revision(ccy, reading, info=column)
    before = revised_span(show(rev["now"]), show(rev["was"]), rev["now"] > rev["was"]) if rev else show(previous)
    return (f'<tr title="{escape(tip)}"><td>{tag}{label}</td>{mark}<td class="r">{show(actual)}</td>'
            f'<td class="r">{show(forecast)}</td><td class="r">{before}</td>'
            f'<td class="r"><span class="t{tone(good)}">{diff}</span></td>'
            f'<td class="r">{date_cell(date_label(reading, column), up)}</td></tr>')


# These releases are intentionally hidden from the supplementary indicator rows.
# They remain in the stored calendar history; this only controls what the scorecard displays.
HIDDEN_EXTRA_INDICATORS = (
    "Capacity Utilization", "CB Leading Index MoM", "Current Account",
    "Industrial Production MoM", "Industrial Production YoY", "Kansas Fed Manufacturing Index",
    "Manufacturing Production MoM", "Manufacturing Production YoY",
    "Michigan Consumer Expectations Final", "Michigan Consumer Sentiment Final",
    "Michigan Current Conditions Final", "NY Empire State Manufacturing Index",
    "Philadelphia Fed Manufacturing Index", "Retail Sales Control Group MoM",
    "Richmond Fed Manufacturing Index", "S&P Global Composite PMI Flash",
    "S&P Global Manufacturing PMI Flash", "S&P Global Services PMI Flash",
    "Export Prices MoM", "Export Prices YoY", "Import Prices MoM", "Import Prices YoY",
    "Michigan 5 Year Inflation Expectations Final", "Michigan Inflation Expectations Final",
    "PPI Ex Food, Energy and Trade MoM", "PPI Ex Food, Energy and Trade YoY",
    "Continuing Jobless Claims", "Initial Jobless Claims", "Philly Fed Employment",
    "15-Year Mortgage Rate", "30-Year Mortgage Rate", "API Crude Oil Stock Change",
    "Baker Hughes Oil Rig Count", "Baker Hughes Total Rigs Count", "Building Permits MoM Prel",
    "Building Permits Prel", "Business Inventories MoM", "Chicago Fed National Activity Index",
    "EIA Crude Oil Imports Change", "EIA Crude Oil Stocks Change",
    "EIA Cushing Crude Oil Stocks Change", "EIA Distillate Fuel Production Change",
    "EIA Distillate Stocks Change", "EIA Gasoline Production Change", "EIA Gasoline Stocks Change",
    "EIA Heating Oil Stocks Change", "EIA Natural Gas Stocks Change", "EIA Refinery Crude Runs Change",
    "Fed Balance Sheet", "Foreign Bond Investment", "Housing Starts", "Housing Starts MoM",
    "Kansas Fed Composite Index", "MBA 30-Year Mortgage Rate", "MBA Mortgage Applications",
    "MBA Mortgage Market Index", "MBA Mortgage Refinance Index", "MBA Purchase Index",
    "Money Supply", "NAHB Housing Market Index", "Net Long-term TIC Flows",
    "NY Fed Services Activity Index", "Overall Net Capital Flows", "Pending Home Sales MoM",
    "Pending Home Sales YoY", "Philly Fed Business Conditions", "Philly Fed CAPEX Index",
    "Philly Fed New Orders", "Philly Fed Prices Paid", "Redbook YoY",
    "Reserve Balances with Fed Banks", "Retail Inventories Ex Autos MoM",
    "Richmond Fed Manufacturing Shipments Index", "Richmond Fed Services Revenues Index",
)


# Hidden for USD only (other currencies still list theirs). The stage is ignored, so '... Adv', '... Prel' and
# '... Final' of one release are all hidden.
HIDDEN_USD_INDICATORS = (
    "Durable Goods Orders ex Defense MoM",
    "Durable Goods Orders Ex Transp MoM",
    "Durable Goods Orders MoM",
    "GDP Sales QoQ Final",
    "Personal Income MoM",
    "Personal Spending MoM",
    "Real Consumer Spending QoQ Final",
    "Real Personal Spending MoM",
    "Retail Sales Ex Gas/Autos MoM",
    "Core PCE Prices QoQ Final",
    "GDP Price Index QoQ Final",
    "PCE Prices QoQ Final",
    "ADP Employment Change Weekly",
    "Building Permits Final",
    "Building Permits MoM Final",
    "Corporate Profits QoQ Final",
    "New Home Sales",
    "New Home Sales MoM",
    "Non Defense Goods Orders Ex Air",
    "Non Defense Goods Orders Ex Air MoM",
)


HIDDEN_AUD_INDICATORS = (
    "Consumer Inflation Expectations",
    "Westpac Leading Index MoM",
    "Full Time Employment Chg",
    "Part Time Employment Chg",
    "Commodity Prices YoY",
    "Housing Credit MoM",
    "Private Sector Credit MoM",
    "Private Sector Credit YoY",
)
HIDDEN_CAD_INDICATORS = (                     # hidden at every stage (Prel and Final alike)
    "Budget Balance",
    "CFIB Business Barometer",
    "Foreign Securities Purchases",
    "Foreign Securities Purchases by Canadians",
    "Manufacturing Sales MoM",
    "New Motor Vehicle Sales",
    "Raw Materials Prices MoM",
    "Raw Materials Prices YoY",
    "Wholesale Sales MoM",
    "New Housing Price Index MoM",
)
HIDDEN_GBP_INDICATORS = (
    "HMRC Payrolls Change",
    "Business Investment QoQ",
    "Business Investment YoY",
    "Car Production YoY",
    "CBI Distributive Trades",
    "CBI Industrial Trends Orders",
    "Public Sector Net Borrowing Ex Banks",
    "Retail Price Index MoM",
    "Retail Price Index YoY",
    "PPI Input MoM",
    "PPI Input YoY",
)
HIDDEN_NZD_INDICATORS = (
    "Balance of Trade",
    "Composite NZ PCI",
    "Credit Card Spending YoY",
    "Electronic Retail Card Spending MoM",
    "Electronic Retail Card Spending YoY",
    "Exports",
    "Imports",
    "Food Inflation YoY",
    "Global Dairy Trade Price Index",
)
HIDDEN_JPY_INDICATORS = (
    "Tankan Large All Industry Capex",
    "Tankan Large Manufacturers Index",
    "Tankan Large Manufacturing Outlook",
    "Tankan Large Non-Manufacturing Index",
    "Tankan Large Non-Manufacturing Outlook",
    "Tankan Small All Industry Capex",
    "Tankan Small Manufacturers Index",
    "Tankan Small Manufacturing Outlook",
    "Tankan Small Non-Manufacturing Index",
    "Tankan Small Non-Manufacturing Outlook",
    "Balance of Trade",
    "Exports YoY",
    "Imports YoY",
    "Machinery Orders MoM",
    "Machinery Orders YoY",
    "Stock Investment by Foreigners",
    "Tertiary Industry Index MoM",
    "Coincident Index Final",
    "Construction Orders YoY",
    "Jobs/applications ratio",
    "Leading Economic Index Final",
)
HIDDEN_EUR_INDICATORS = (                     # hidden at every stage (Prel and Final alike)
    "CPI Final",
    "ZEW Economic Sentiment Index",
    "Balance of Trade",
    "Construction Output YoY",
    "New Car Registrations YoY",
)
HIDDEN_CHF_INDICATORS = ("Balance of Trade", "Economic Sentiment Index")
HIDDEN_CAD_PRELIMS = ("GDP MoM Prel", "Retail Sales MoM Prel")     # only the Prel is hidden
HIDDEN_BY_CCY = {"USD": HIDDEN_USD_INDICATORS, "AUD": HIDDEN_AUD_INDICATORS, "CAD": HIDDEN_CAD_INDICATORS,
                 "GBP": HIDDEN_GBP_INDICATORS,
                 "NZD": HIDDEN_NZD_INDICATORS, "JPY": HIDDEN_JPY_INDICATORS, "EUR": HIDDEN_EUR_INDICATORS, "CHF": HIDDEN_CHF_INDICATORS}


# The USD and AUD rows listed under the scored ones are locked: the first run saves the ones on file to USD_LOCK, and after that
# no other indicator is listed for that currency. Delete a file to lock again with whatever is on file then.
LOCKED_CCYS = ("USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF")     # no new indicators are added for these. Add or remove currency codes here


def lock_path(ccy):
    return HERE / f"asset_{ccy.lower()}_indicators_locked_v2.json"


def locked_series(ccy):
    """Set of locked series names, or None while nothing has been locked yet."""
    if lock_path(ccy).exists():
        try:
            return set(json.loads(lock_path(ccy).read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return set()                             # unreadable: add nothing, and do not overwrite it
    return None


def lock_indicators(ccy):
    """Save the extra rows of one currency that are on file now, once."""
    if lock_path(ccy).exists():
        return
    hidden = {_series(name) for name in HIDDEN_BY_CCY[ccy]}
    names = set()
    for title, items in te_indicators().get(ccy, {}).items():
        for item in items:
            text = _norm_title(item["title"])
            column = _column_of(item["title"])
            scored = item.get("scored")
            if scored is None:
                scored = bool(column)
            if (scored or _series(item["title"]) in hidden or info_matches(ccy, item["title"])
                    or any(_norm_title(h) in text for h in HIDDEN_EXTRA_INDICATORS)
                    or any(c == ccy and p.search(item["title"]) for (_, c), p in PREFER_TE.items())):
                continue
            names.add(_series(item["title"]))
    if names:
        try:
            _save_json(lock_path(ccy), sorted(names))
        except OSError:
            pass


def extra_rows(title, ccys, asset=False):
    """Every other Trading Economics release of this section for the symbol's currencies (not scored)."""
    store, rows = te_indicators(), ""
    hidden = {c: {_series(n) for n in names} for c, names in HIDDEN_BY_CCY.items()}
    for c in ccys:
        if c == "JPY" and title in ("Jobs market", OTHER_GROUP):
            continue                                     # JPY labour: only the scored Unemployment Rate
        locked = locked_series(c) if c in LOCKED_CCYS else None
        items = store.get(c, {}).get(title, [])
        if locked is not None:
            items = [i for i in items if _series(i["title"]) in locked]
        if c == "CAD":
            prelims = {_norm_title(n) for n in HIDDEN_CAD_PRELIMS}
            items = [i for i in items if _norm_title(i["title"]) not in prelims]
        newest = {}                  # one row per series: the latest of Prel / Final (or Flash) replaces the other
        for i in sorted(items, key=lambda i: str(i["time"])):
            if not any(_norm_title(h) in _norm_title(i["title"]) for h in HIDDEN_EXTRA_INDICATORS):
                newest[_series(i["title"])] = i
        items = list(newest.values())
        for item in sorted(items, key=lambda i: i["title"].lower()):
            if not item["title"].strip():
                continue                                     # a nameless row saved by an earlier read
            normalized_title = re.sub(r"[^a-z0-9]+", " ", item["title"].lower()).strip()
            if any(re.sub(r"[^a-z0-9]+", " ", hidden.lower()).strip() in normalized_title
                   for hidden in HIDDEN_EXTRA_INDICATORS):
                continue                                     # explicitly hidden by the user
            if _series(item["title"]) in hidden.get(c, ()):
                continue
            if any(cc == c and p.search(item["title"]) for (_, cc), p in PREFER_TE.items()):
                continue                                     # already shown as a scored row
            if info_matches(c, item["title"]):
                continue                                     # already listed as an info row under its scored row
            column = _column_of(item["title"])
            scored = item.get("scored")
            if scored is None:                               # saved before the flag existed
                scored = bool(column) and not (column in US_ONLY and c != "USD")
            if scored:
                continue                                     # a scored row above already shows this one
            tag = f"<small>{c}</small> " if len(ccys) == 2 else ""
            bench = item["forecast"] if item.get("forecast") is not None else item.get("previous")
            gap, good = "-", None
            if item["actual"] is not None and bench is not None:
                unit = re.search(r"[%KMBT]$", str(item.get("actual_text") or "").strip())
                diff = round(item["actual"] - bench, 4)
                gap = f'{diff:+g}{unit[0] if unit else ""}'
                lower = bool(LOWER_TITLE.search(item["title"])) or (asset and title == "Inflation")
                good = -diff if lower else diff             # blue = good surprise, red = bad, same as the rows above
            try:
                period = date.fromisoformat(item["period"])
                period = f"{MONTHS[period.month - 1]} {period.year}"
            except (ValueError, KeyError):
                period = ""
            shown = lambda key, number: item.get(key) or ("-" if item.get(number) is None else f"{item[number]:g}")
            tip = f'{c} {item["title"]} {period}; previous {shown("previous_text", "previous")}; shown for information, not added to the score'
            mark = pill(good, tip) if good is not None else '<td class="pill z">-</td>'
            up = upcoming_event(c, title=item["title"])
            before = escape(shown("previous_text", "previous"))
            rev = revision(c, title=item["title"])
            if rev:
                before = revised_span(rev["text"] or f'{rev["now"]:g}', f'{rev["was"]:g}', rev["now"] > rev["was"])
            rows += (f'<tr title="{escape(tip)}"><td>{tag}{escape(item["title"])}</td>'
                     f'{mark}'
                     f'<td class="r">{escape(shown("actual_text", "actual"))}</td>'
                     f'<td class="r">{escape(shown("forecast_text", "forecast"))}</td>'
                     f'<td class="r">{before}</td>'
                     f'<td class="r"><span class="t{tone(good)}">{escape(gap)}</span></td>'
                     f'<td class="r">{date_cell(_nb(date.fromisoformat(str(item["time"])[:10])), up)}</td></tr>')
    return rows


# ------------------------------------------------------------------ page
# A tiny two-way component, so that clicking a symbol in the list tells Python which one was picked.
UI_DIR = HERE / "asset_scorecard_ui"
UI_HTML = """<!DOCTYPE html><html><head><meta charset="UTF-8"><style>
 :root{color-scheme:dark}
 *{box-sizing:border-box}
 body{margin:0;padding:0 8px 8px;background:#101010;color:#e4e5e9;font:15px Inter,"Segoe UI",Roboto,sans-serif;font-variant-numeric:tabular-nums}
 .brand{display:flex;align-items:center;gap:10px;padding:8px 2px}
 .brand b{display:block;font-size:18px;line-height:1.2} .brand i{display:block;font-size:12.5px;color:#b4b4bb}
 .brand em{margin-left:auto;align-self:flex-end;font-size:12.5px;color:#8b8f98;text-align:right}
 .grid{display:grid;grid-template-columns:29% minmax(0,1fr);gap:10px;align-items:start}
 .grid>div{min-width:0}
 .box{background:#101010;border:1px solid #262626;border-radius:6px;margin:0 0 8px;overflow:hidden}
 .title{padding:9px 12px;text-transform:uppercase;letter-spacing:.08em;font-size:12px;color:#8c97ab}
 /* symbol picker */
 .top{display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px;margin-bottom:4px}
 .pick{position:relative;flex:1 0 100%}
 .ddt{display:flex;justify-content:space-between;cursor:pointer;background:#1f1f22;border:1px solid #2a2a2e;border-radius:8px;padding:6px 12px;font-size:16.5px}
 .dd{display:none;position:absolute;z-index:5;top:100%;left:0;width:100%;background:#1f1f22;border:1px solid #2a2a2e;border-radius:8px}
 .dd.open{display:block}
 #search{width:100%;background:transparent;border:0;border-bottom:1px solid #2a2a2e;color:#fff;padding:8px 10px;outline:0;font:inherit}
 #list{height:260px;overflow-y:auto}
 .item{display:flex;padding:4px 10px 4px 4px;cursor:pointer}
 .item:hover,.item.on{background:#1f1f22}
 .item i{width:18px;font-style:normal;text-align:center} .item span{flex:1} .item b{font-weight:400}
 .price{font-size:18px}
 /* gauge and scores */
 .banner{text-align:center;font-size:17px;font-weight:600;padding:6px;background:#262626}
 .banner.p{background:#2f3fcf;color:#fff} .banner.n{background:#f0524f;color:#fff}
 .dial{padding:10px 0}
 .kv{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:5px 12px;font-size:14.5px}
 .scores{padding:6px 4px 8px 10px}
 .sc{display:flex;justify-content:space-between;align-items:center;font-size:17px;height:28px}
 .sc b{width:29%;height:100%;line-height:28px;text-align:center;font-weight:400;color:#fff}
 .sc b.p1{background:#363b7e} .sc b.p2{background:#3f47cb} .sc b.n1{background:#90474b} .sc b.n2{background:#ed6261}
 .box.history{background:#101010;border:0;padding:0 8px}
 .htitle{text-align:center;font-style:italic;font-size:21px;color:#b4b4bb;padding:16px 0 12px}
 .hist{width:100%;display:block;overflow:visible} .hist text{fill:#9d9da5;font-size:13px}
 /* tables */
 table.box{width:100%;border-collapse:separate;border-spacing:0;table-layout:fixed}
 col.name{width:34%} col.bias{width:16%} col.v{width:12.5%} col.tname{width:60%} col.tbias{width:40%}
 table.box{border:2px solid #45444c;border-radius:2px}
 td{padding:1px 6px;height:28px;vertical-align:middle;font-size:14.5px;border:0;overflow-wrap:anywhere}
 .head td{background:#3a3940;font-size:15.5px;font-style:italic;font-weight:400;color:#d4d4da;height:31px;border-top:2px solid #45444c}
 .head td:first-child{padding-left:8px}
 .head td.c{font-style:normal;font-size:15.5px}
 .head td.r{font-size:14.5px}
 .c,.r{text-align:center}
 .bw{font-weight:500} .bw.p{color:#6f9bff} .bw.n{color:#ff6b6b} .bw.z{color:#c2c3ca}
 td.signal,.head td.signal,tr:hover td.signal{background:#141414;font-style:normal;font-weight:400;vertical-align:top;padding:0}
 .shead{display:flex;justify-content:space-between;align-items:center;gap:8px;height:29px;padding:0 10px;background:#3a3940;font-style:italic;color:#d4d4da}
 .shead .bw{font-style:normal}
 .sbody{padding:2px 10px}
 .slab{display:flex;justify-content:space-between;font-size:11px;font-weight:700;line-height:14px}
 .signal .muted{font-size:12px;line-height:15px}
 .cbar{display:flex;height:18px;margin:2px 0;font-size:11.5px;font-weight:700;line-height:18px}
 .cbar i{font-style:normal;padding:0 4px;white-space:nowrap;overflow:hidden}
 .cbar .l{background:#3e3ebe} .cbar .s{background:#d9363f;text-align:right}
 /* currency pairs */
 col.pname{width:25%} col.pbias{width:13%} col.pv{width:10.33%}
 .pair td.side{border-left:2px solid #45444c} .pair td.a{color:#fff;font-weight:600} .pair td.f{color:#777b85}
 .pair .ccyh td.side{font-style:normal;font-weight:700;color:#fff}
 .pair .sub td{border-top:0;font-size:12.5px;font-style:normal;color:#9a9da6}
 /* bias cells */
 .tag{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12.5px;font-weight:600;white-space:nowrap;vertical-align:middle;background:#262626;color:#d6d8de}
 .tag.p{background:#2f3fcf;color:#fff} .tag.n{background:#f0524f;color:#fff}
 td.pill{text-align:center;padding:0}
 td.pill .tag{display:block;border-radius:0;line-height:28px;padding:0 4px;font-size:14.5px;font-weight:500;background:#48474f;color:#fff}
 td.pill .tag.p{background:#3d46d1} td.pill .tag.n{background:#f05f5e}
 .stats .tag{background:none;padding:0} .stats .tag.p{color:#4cb8f5} .stats .tag.n{color:#f0565b}
 .tp{color:#4cb8f5} .tn{color:#f0565b} .tz{color:#9a9da6}
 .rev{font-size:12px;font-weight:600}
 .soon{color:#fff;font-weight:700}
 .coming{display:inline-block;background:#ffd60a;color:#101010;font-weight:700;border-radius:3px;padding:0 5px;line-height:19px;white-space:nowrap}
 .muted,small{color:#8b8f98} small{font-size:12.5px}
 #tip{position:fixed;display:none;z-index:50;pointer-events:none;white-space:pre-line;max-width:320px;background:#101010;color:#fff;border:1px solid #555;padding:8px 11px;font-size:14px;line-height:1.5}
 [data-tip]{cursor:pointer}
 .g-needle{transform:rotate(var(--a));animation:gsweep .9s cubic-bezier(.2,.8,.2,1)}
 @keyframes gsweep{from{transform:rotate(-120deg)}}
 @media(max-width:820px){.grid{grid-template-columns:minmax(0,1fr)} table.box{table-layout:auto}}
</style></head><body><div id="root"></div><script>
 const root = document.getElementById('root');
 const send = (type, data) => window.parent.postMessage({isStreamlitMessage: true, type, ...data}, '*');
 const fit = () => send('streamlit:setFrameHeight', {height: document.body.scrollHeight + 4});
 let query = '', scroll = null, ddOpen = false;
 const filter = () => document.querySelectorAll('.item').forEach(
   el => el.style.display = el.dataset.symbol.includes(query.trim().toUpperCase()) ? '' : 'none');
 window.addEventListener('message', event => {
   if (event.data.type !== 'streamlit:render') return;
   const old = document.getElementById('list');
   if (old) scroll = old.scrollTop;
   const typing = document.activeElement && document.activeElement.id === 'search';
   root.innerHTML = event.data.args.html;
   root.querySelectorAll('[title]').forEach(el => { el.dataset.tip = el.getAttribute('title'); el.removeAttribute('title'); });
   root.querySelectorAll('svg g > title').forEach(t => { t.parentNode.dataset.tip = t.textContent; t.remove(); });
   const search = document.getElementById('search'), list = document.getElementById('list');
   search.value = query; filter();
   if (ddOpen) document.getElementById('dd').classList.add('open');
   search.oninput = () => { query = search.value; filter(); };
   if (typing) search.focus();
   const on = list.querySelector('.on');
   list.scrollTop = scroll !== null ? scroll : on ? on.offsetTop - list.offsetTop - 100 : 0;
   fit();
 });
 root.addEventListener('click', event => {
   const toggle = event.target.closest('.ddt');
   if (toggle) { const dd = document.getElementById('dd'); dd.classList.toggle('open'); ddOpen = dd.classList.contains('open');
     const on = dd.querySelector('.on'); if (on && dd.classList.contains('open')) { const l = document.getElementById('list'); l.scrollTop = on.offsetTop - l.offsetTop - 100; } return; }
   const item = event.target.closest('.item');
   if (item) ddOpen = false;
   if (item) send('streamlit:setComponentValue', {value: item.dataset.symbol, dataType: 'json'});
 });
 const tip = document.createElement('div'); tip.id = 'tip'; document.body.appendChild(tip);
 root.addEventListener('mousemove', e => {
   const t = e.target.closest('[data-tip]');
   if (!t || !t.dataset.tip) { tip.style.display = 'none'; return; }
   tip.textContent = t.dataset.tip; tip.style.display = 'block';
   let x = e.clientX + 14, y = e.clientY + 16;
   if (x + tip.offsetWidth > innerWidth - 6) x = e.clientX - tip.offsetWidth - 14;
   if (y + tip.offsetHeight > innerHeight - 6) y = e.clientY - tip.offsetHeight - 12;
   tip.style.left = Math.max(6, x) + 'px'; tip.style.top = Math.max(6, y) + 'px';
 });
 root.addEventListener('mouseleave', () => tip.style.display = 'none');
 new ResizeObserver(fit).observe(document.body);
 send('streamlit:componentReady', {apiVersion: 1});
</script></body></html>"""


def ui_component():
    """Write the component's files next to this script (only when changed) and register it.
    Streamlit can only register a component from a real imported module, and a page run by st.navigation
    is not one, so the registration lives in a small helper module that is imported here."""
    helper = UI_DIR / "component.py"
    files = {UI_DIR / "index.html": UI_HTML,
             helper: "from pathlib import Path\n"
                     "import streamlit.components.v1 as components\n"
                     'component = components.declare_component("asset_scorecard_ui", path=str(Path(__file__).parent))\n'}
    UI_DIR.mkdir(exist_ok=True)
    for path, text in files.items():
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("asset_scorecard_ui_component", helper)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.component


# ------------------------------------------------------------------ currency pairs: one side of the table per currency
def pair_header(symbol):
    base, quote = symbol[:3], symbol[3:]
    columns = '<td class="r side">Actual</td><td class="r">Forecast</td><td class="r">Surprise</td>'
    return (f'<tr class="head ccyh"><td rowspan="2">Indicator</td><td class="c" rowspan="2">{symbol} bias</td>'
            f'<td class="c side" colspan="3">{base}</td><td class="c side" colspan="3">{quote}</td></tr>'
            f'<tr class="head sub">{columns}{columns}</tr>')


def pair_side(k, ccy, data):
    """Actual, forecast and surprise cells of one currency."""
    r = data.get((k, ccy)) if k not in US_ONLY or ccy == "USD" else None
    if not r:
        return '<td class="r side f">-</td><td class="r f">-</td><td class="r f">-</td>'
    bench = benchmark(r)[0]
    gap = None if bench is None else round(r["actual"] - bench, 4)
    good = None if gap is None else -gap if k in LOWER_IS_STRONG else gap
    frac = any(x is not None and x != int(x) for x in (r["actual"], bench))
    diff = "-" if gap is None else f'<span class="t{tone(good)}">{num(gap, k, r["actual"], True, frac)}</span>'
    up = upcoming_event(ccy, column=k)
    soon = f"<br>{coming_span(up)}" if up else ""
    return (f'<td class="r side a">{num(r["actual"], k, r["actual"])}{soon}</td>'
            f'<td class="r f">{num(r["forecast"], k, r["actual"])}</td><td class="r">{diff}</td>')


def pair_yield_row(ccys, cells, data):
    sides = ""
    for c in ccys:
        values = [v for _, v in data.get(("yield", c), [])]
        if len(values) >= YIELD_SMA_DAYS:
            up = values[-1] > sum(values[-YIELD_SMA_DAYS:]) / YIELD_SMA_DAYS
            text = "Rising (hawkish)" if up else "Falling (dovish)"
        else:
            real = real_rate(data, c)[0]
            text = "n/a" if real is None else f"Real rate {real:+.2f}%"
        sides += f'<td class="c side" colspan="3">{text}</td>'
    return f'<tr><td>2Y Yield ({YIELD_SMA_DAYS} day SMA)</td>{pill(cells["rate"])}{sides}</tr>'


def pair_macro_panel(title, keys, symbol, cells, data):
    ccys = currencies_of(symbol)
    body = head(title, sum(cells[k] or 0 for k in keys)) + '<td class="side" colspan="6"></td></tr>'
    last_row = ""
    for k in keys:
        if k == "rate":
            last_row = pair_yield_row(ccys, cells, data)
            continue
        shown = [c for c in ccys if k not in US_ONLY or c == "USD"]
        if not shown or (cells[k] is None and shown != ["USD"] and not any(data.get((k, c)) for c in shown)):
            continue
        if shown == ["USD"] and k in USD_NAMES:
            name = USD_NAMES[k]
        elif k == "retail":
            name = "Retail Sales MoM (NZD QoQ)" if "NZD" in ccys else "Retail Sales MoM"
        else:
            name = NAMES[k]
        body += f'<tr><td>{escape(name)}</td>{pill(cells[k])}{"".join(pair_side(k, c, data) for c in ccys)}</tr>'
    group = '<col class="pname"><col class="pbias">' + '<col class="pv">' * 6
    return f'<table class="box pair"><colgroup>{group}</colgroup>{body}{last_row}</table>'


def render(row, rows, data, cot, prices, retail, history, rebuilt):
    symbol = row["symbol"]
    cells, tips = dict(zip(KEYS, row["cells"])), dict(zip(KEYS, row["tips"]))
    close = currency_close(prices, symbol)[0] if symbol in CURRENCIES else prices.get(symbol)
    left = gauge_panel(symbol, row, cells, rows) + history_panel(history, symbol, rebuilt, row["score"]) + stats_panel(close)
    top = technicals_panel(symbol, cells, tips, retail) + cot_panel(symbol, cells, cot)
    if symbol in PAIRS:                                  # base and quote currency side by side
        macro = "".join(pair_macro_panel(t, k, symbol, cells, data) for t, k in SECTIONS)
        macro = re.sub(r'</table><table class="box pair"><colgroup>.*?</colgroup>', "", macro)
        macro = macro.replace("</colgroup>", "</colgroup>" + pair_header(symbol), 1)
    else:
        macro = "".join(macro_panel(t, k, symbol, cells, tips, data) for t, k in SECTIONS)
    right = re.sub(r'</table><table class="box"><colgroup>.*?</colgroup>', "", top + macro)     # draw them as one table
    right = re.sub(r' title="[^"]*"', "", right)          # no hover labels on the indicators
    import brand
    mark = brand.img(40)
    brand = (f'<div class="brand">{mark}<div><b>{escape(BRAND_TITLE)}</b><i>{escape(BRAND_SUB)}</i></div>'
             f"<em><span class='coming'>Yellow date</span> = coming release</em></div>")
    return (brand
            + f'<div class="grid"><div>{top_bar(symbol, rows, close)}{left}</div><div>{right}</div></div>')


def _spinner_html():
    """Ring of 12 fading spokes with 'Loading' under it."""
    spokes = "".join(f'<i style="transform:rotate({i * 30}deg) translateY(-9.5px);animation-delay:{-1 + i / 12:.3f}s"></i>'
                     for i in range(12))
    return ("<style>"
            ".spokes{position:fixed;inset:0;z-index:99999;display:flex;flex-direction:column;align-items:center;"
            "justify-content:center;gap:6px;pointer-events:none}"
            ".spokes div{position:relative;width:26px;height:26px}"
            ".spokes i{position:absolute;left:12px;top:9.5px;width:2px;height:7px;border-radius:1px;background:#e0e0e0;"
            "animation:spokefade 1s linear infinite}"
            ".spokes span{color:#e0e0e0;font:700 11px Helvetica,Arial,sans-serif}"
            "@keyframes spokefade{0%{opacity:1}100%{opacity:.2}}"
            "</style>"
            f'<div class="spokes"><div>{spokes}</div><span>Loading</span></div>')


@contextmanager
def dot_spinner():
    """Show the spoke loader while the block runs, then remove it."""
    holder = st.empty()
    holder.markdown(_spinner_html(), unsafe_allow_html=True)
    try:
        yield
    finally:
        holder.empty()


def _auto_update():
    """Runs once a minute while the page is open. Reads the calendar when it is due, then redraws the page."""
    store = te_store()
    tried = store.setdefault("tried", {})
    now = time.time()
    due = [c for c in te_due(list(CCY_COUNTRY), now) if now - tried.get(c, 0) >= TE_RETRY_MINUTES * 60]
    if not due:
        return
    tried.update({c: now for c in due})
    try:
        with dot_spinner():
            st.session_state["asset_scorecard_te_update"] = update_macro_files(currencies=due)
        st.session_state.pop("asset_scorecard_auto_error", None)
    except Exception as exc:
        st.session_state["asset_scorecard_auto_error"] = (str(exc).splitlines() or [type(exc).__name__])[0][:900]
    st.rerun()                                   # the whole page, so figures, scores and yellow dates refresh


auto_update = st.fragment(run_every=60)(_auto_update)


def main():
    try:
        st.set_page_config(page_title="Asset Scorecard", layout="wide")
    except Exception:
        pass                                      # already set by a parent app
    st.markdown("<style>.stApp{background:#101010 !important}"
                "[data-testid='stHeader'],[data-testid='stToolbar'],[data-testid='stDecoration']{display:none !important}"
                ".block-container,[data-testid='stMainBlockContainer']{max-width:1340px !important;padding-top:0 !important;"
                "padding-left:28px !important;padding-right:28px !important;"
                "margin-top:0 !important}"
                "[data-testid='stMainBlockContainer'] [data-testid='stVerticalBlock']{gap:0 !important}"
                "iframe{border:0;color-scheme:dark}</style>", unsafe_allow_html=True)
    clicked = st.session_state.get("asset_scorecard_pick")           # the symbol clicked in the list, if any
    is_click = clicked != st.session_state.get("asset_scorecard_last_click")
    st.session_state["asset_scorecard_last_click"] = clicked

    market = st.session_state.get("asset_scorecard_market")          # empty only when the page has just been loaded
    if market is None:
        for f in (load_yields, tv_quote, fetch_tv_events, fetch_inv_events, find_files):
            f.clear()                                 # local files and calendars are read again on each page load
        problems, results = [], {}
        jobs = (("cot", "CFTC COT", fetch_cot, []),
                ("prices", "Yahoo prices", lambda: fetch_prices(tuple(tickers().items())), {}),
                ("dukascopy", "Dukascopy sentiment", load_retail, ({}, "", [])))
        ctx = get_script_run_ctx() if get_script_run_ctx else None

        def run(fetch):
            if ctx is not None:
                add_script_run_ctx(threading.current_thread(), ctx)     # lets cached fetchers run off the main thread
            return fetch()

        with dot_spinner():
            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:     # the four sources load at the same time
                futures = [(key, label, empty, pool.submit(run, fetch)) for key, label, fetch, empty in jobs]
            for key, label, empty, future in futures:
                try:
                    results[key] = future.result()
                    if not results[key]:
                        problems.append(f"{label}: no data returned")
                except Exception as exc:
                    results[key] = empty
                    problems.append(f"{label}: {type(exc).__name__}: {str(exc)[:150]}")

        market = st.session_state["asset_scorecard_market"] = (results, load_yields(), problems)
    results, yields, problems = market[0], market[1], list(market[2])

    # Trading Economics is read when a symbol is clicked (see need_te below); this is what the last read found
    for c in LOCKED_CCYS:                                           # before anything new is read
        lock_indicators(c)
    if "asset_scorecard_te_update" not in st.session_state:         # page just loaded: saved releases go in first
        try:
            st.session_state["asset_scorecard_te_update"] = update_macro_files(use_saved=True)
        except Exception as exc:
            st.session_state["asset_scorecard_te_update"] = ([], [f"saved releases: {type(exc).__name__}: {str(exc)[:100]}"])
    te_written, te_problems = st.session_state.get("asset_scorecard_te_update", ([], []))

    data, _ = load_macro()
    with dot_spinner():
        date_problems = add_release_dates(data)
    prefer_te_readings(data)                                           # e.g. AUD consumer confidence = Westpac index
    data.update({("yield", c): p for c, p in yields.items()})          # 2Y yield history -> 21-day SMA
    us2y = yields.get("USD", [])                                       # US 2Y from yield_2y_usa.json
    if not us2y:
        problems.append(f"{YIELD_FOLDER}: no yield_2y_usa.json found (US 2-year yield missing)")
    retail, retail_note, fresh = results["dukascopy"]                   # Dukascopy is the only retail source
    rows = build_rows(data, cot_on(results["cot"]), results["prices"], retail=retail)
    if not problems:
        save_history(rows)
    save_retail_history({k: retail[k] for k in fresh})      # saved readings are not logged as today's
    if retail_note:
        st.warning(retail_note)
    for p in problems:
        st.error(p + " - the affected rows are blank, so scores are incomplete.")

    by_symbol = {r["symbol"]: r for r in rows}
    symbol = clicked or "GOLD"
    if symbol not in by_symbol:
        symbol = "GOLD"
    rebuilt = {}
    stamp = (len(results["cot"]), len(results["prices"]), str(max((c.index[-1] for c in results["prices"].values()),
             default="")), tuple(sorted(te_read_times().items())), tuple(yields))
    try:
        with dot_spinner():
            rebuilt = backfill_cached(symbol, date.today().isoformat(), (retail.get(symbol) or (None,))[0], stamp,
                                      results["cot"], results["prices"], us2y, yields, retail)
    except Exception as exc:
        st.error(f"History for {symbol} could not be built: {type(exc).__name__}: {str(exc)[:150]}")
    cot = cot_on(results["cot"])
    if is_click:                                 # clicking again retries what failed
        st.session_state.pop("asset_scorecard_failed", None)
    failed = st.session_state.setdefault("asset_scorecard_failed", {})
    if TE_MANUAL:       # clicking a symbol opens the calendar window (if it is not open); the button below saves
        need_te = bool(clicked) and is_click and not te_window_open() and ("te", symbol) not in failed
    else:               # auto_update() below reads the calendar on its own schedule
        need_te = False

    page = render(by_symbol[symbol], rows, data, cot, results["prices"], retail,
                  load_history(), rebuilt)
    ui_component()(html=page, key="asset_scorecard_pick", default=None)
    if TE_MANUAL:
        window, ccys = te_window_open(), currencies_of(symbol)
        names = " + ".join(ccys)
        if window:
            st.caption(f"Trading Economics is open for {names}. Pass any check there, scroll to the end of the calendar "
                       f"so every row has loaded, then press the button to save {names}.")
        label = f"Save {names} from the calendar" if window else "Open Trading Economics"
        if st.button(label, key="asset_scorecard_te_read"):
            try:
                if not window:                   # step 1: open the window and wait for you
                    open_te_window()
                else:                            # step 2: read what the window shows, for this symbol's currencies
                    with dot_spinner():
                        st.session_state["asset_scorecard_te_update"] = update_macro_files(manual=True, currencies=ccys)
                failed.pop(("te", symbol), None)
            except Exception as exc:
                failed[("te", symbol)] = (str(exc).splitlines() or [type(exc).__name__])[0][:900]
            st.rerun()
    else:
        names = " + ".join(currencies_of(symbol))
        pass
    for p in te_problems:                        # why a Trading Economics read did not fill something
        st.caption(f"Trading Economics - {p}")
    for p in date_problems:                      # below the board: missing dates do not change any score
        st.caption(f"Release dates - {p}")
    if ("te", symbol) in failed:
        pass
    if not TE_MANUAL:
        problem = st.session_state.get("asset_scorecard_auto_error")
        if problem:
            pass
            pass
        auto_update()
    if need_te and not os.getenv("NO_BROWSER"):                                  # the page is already on screen; read the calendar, then redraw it
        kind = "te"
        try:
            if need_te and TE_MANUAL:            # open the window; the button above reads it once you have scrolled
                open_te_window()
            else:                                # fills your data files and the indicator lists, then the page redraws
                st.session_state["asset_scorecard_te_update"] = update_macro_files(currencies=te_due(currencies_of(symbol)))
        except Exception as exc:
            text = (str(exc).splitlines() or [type(exc).__name__])[0][:900]
            failed[(kind, symbol)] = text
        st.rerun()


if __name__ in ("__main__", "__page__"):
    main()