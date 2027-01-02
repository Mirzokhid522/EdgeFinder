import base64
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components

COT_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
YIELD_FOLDER = "2 Year Yield History"
YIELD_SMA_DAYS = 21
MAX_AGE_MONTHS = 7
SCORE_VERSION = 4            # bump whenever scoring rules change so the saved 30-day-ago scores are rebuilt
COT_FLAT = 0.5               # weekly change in speculator long% below this counts as no change (0)
COT_STRONG = 2.0             # weekly change at or above this counts as a strong move (+-2)
CROWD_MILD = 60              # retail long% above 60 scores -1, below 40 scores +1: contrarian (max score is 1)
CROWD_KEEP_DAYS = 120
CROWD_SNAPSHOT_TOLERANCE_DAYS = 7
DELTA_DAYS = 30
COT_LAG_DAYS = 3
WEEKLY_LAG_DAYS = 5
RELEASE_LAG_DAYS = {"gdp": 60, "mpmi": 32, "spmi": 34, "retail": 46, "conf": 28, "cpi": 44, "ppi": 45,
                    "pce": 58, "rate": 14, "nfp": 35, "unemp": 35, "claims": 35, "adp": 33, "jolts": 63}

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
HERE = Path(__file__).resolve().parent


def load_env():
    """Read KEY=value lines from .env (app folder, then its parent). Real environment variables win."""
    for path in (HERE / ".env", HERE.parent / ".env"):
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, ValueError):
            continue
        for line in lines:
            key, found, value = line.strip().partition("=")
            if found and not key.startswith("#"):
                os.environ.setdefault(key.removeprefix("export ").strip(), value.strip().strip("\"'"))


load_env()
API_TOKEN = os.getenv("COT_API_TOKEN", "")

CCY_COUNTRY = {"USD": "usa", "EUR": "euro_area", "GBP": "united_kingdom", "JPY": "japan",
               "AUD": "australia", "NZD": "new_zealand", "CAD": "canada", "CHF": "switzerland"}
ORDER = ["EUR", "GBP", "AUD", "NZD", "USD", "CAD", "CHF", "JPY"]
PAIRS = [a + b for i, a in enumerate(ORDER) for b in ORDER[i + 1:]]

ASSETS = {"DOW": ("us_index", "^DJI", "124603"), "SPX500": ("us_index", "^GSPC", "13874A"),
          "NASDAQ": ("us_index", "^NDX", "209742"), "RUSSELL": ("us_index", "^RUT", "239742"),
          "NIKKEI": ("foreign_index", "^N225", "240743"), "DAX": ("foreign_index", "^GDAXI", None),
          "FTSE100": ("foreign_index", "^FTSE", None),
          "GOLD": ("precious", "GC=F", "088691"), "SILVER": ("precious", "SI=F", "084691"),
          "UKOIL": ("energy", "BZ=F", "06765T"),
          "USOIL": ("energy", "CL=F", "067651")}
INDEX_CCY = {"NIKKEI": "JPY", "DAX": "EUR", "FTSE100": "GBP"}
CATEGORY = {"fx": "Forex", "ccy": "Currencies", "us_index": "Indices", "foreign_index": "Indices",
            "precious": "Commodities", "energy": "Commodities"}
CURRENCIES = ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"]
USD_TECH = "basket"
RETAIL_URL = "https://fxbankforecast.com/retail-positioning"
RETAIL_NAME = {"XAUUSD": "GOLD", "XAGUSD": "SILVER", "BRENT": "UKOIL",
               "WTI": "USOIL", "WTIUSD": "USOIL", "CRUDE": "USOIL", "CRUDEOIL": "USOIL"}
DUKASCOPY_URL = "https://www.dukascopy.com/swiss/english/marketwatch/sentiment/"
DUKASCOPY_DEBUG = Path(__file__).resolve().parent / "dukascopy_debug.txt"
DUKASCOPY_NAME = {"XAUUSD": "GOLD", "XAGUSD": "SILVER", "BRENT.CMDUSD": "UKOIL", "LIGHT.CMDUSD": "USOIL", "USA30.IDXUSD": "DOW",
                  "USA500.IDXUSD": "SPX500", "USATECH.IDXUSD": "NASDAQ", "USSC2000.IDXUSD": "RUSSELL",
                  "JPN.IDXJPY": "NIKKEI", "DEU.IDXEUR": "DAX", "GBR.IDXGBP": "FTSE100"}
SHOW_BROWSER = False
BROWSER_PAUSE_SECONDS = 3
REVERSE_PROVIDERS = True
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

FILE_RULES = {
    "gdp": (["gdp_growth_rate_qoq"], r"gdp", r"yoy|annual|deflator|price"),
    "mpmi": (["manufacturing_pmi"], r"manufacturing|mpmi|mfg", r"non_?manufacturing|production|sales"),
    "spmi": (["services_pmi"], r"service|spmi|non_?manufacturing", r"inflation|cpi"),
    "retail": (["retail_sales_mom", "retail_sales"], r"retail", r"core|ex_"),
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
INFLATION = ("cpi", "ppi", "pce")
LOWER_IS_STRONG = ("unemp", "claims")
FOLDERS = ["Economic Growth", "Inflation Data History", "Labour Data History", "Labor Data History"]


def sign(x):
    return int(x > 0) - int(x < 0)


def date_key(lab):
    parts = lab.split()
    return int(parts[-1]), MONTHS.index(parts[0]), int(parts[1]) if len(parts) == 3 else 0


def ym(lab):
    y, m, _ = date_key(lab)
    return y * 12 + m


def find_files():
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
USD_ISM_NAME = {"mpmi": r"ism.*manufactur|manufactur.*ism",
                "spmi": r"ism.*(service|non_?manufactur)|(service|non_?manufactur).*ism"}


def pick_file(files, column, country):
    preferred, must, must_not = FILE_RULES[column]
    if column == "claims" and CLAIMS_FILE.is_file():
        return [CLAIMS_FILE]
    if country == CCY_COUNTRY["USD"] and column in USD_ISM_FILES:
        for prefix in USD_ISM_FILES[column]:
            if (prefix, country) in files:
                return files[(prefix, country)]
        named = [p for p, c in files if c == country and re.search(USD_ISM_NAME[column], p)]
        if named:
            return files[(min(named, key=len), country)]
    for prefix in preferred:
        if (prefix, country) in files:
            return files[(prefix, country)]
    options = [p for p, c in files if c == country and re.search(must, p) and not re.search(must_not, p)]
    return files[(min(options, key=len), country)] if options else None


def released_by(lab, column, day):
    y, m, d = date_key(lab)
    lag = WEEKLY_LAG_DAYS if d else RELEASE_LAG_DAYS[column]
    return date(y, m + 1, d or 1) + timedelta(days=lag) <= day


def newest_copy(paths, column=None, as_of=None):
    best = paths[0], latest_reading(paths[0], column, as_of)
    for path in paths[1:]:
        reading = latest_reading(path, column, as_of)
        if reading and (not best[1] or date_key(reading["label"]) > date_key(best[1]["label"])):
            best = path, reading
    return best


def combine(raw):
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
    for lab, row in flash.items():
        if lab not in rows or rows[lab][0] is None:
            rows[lab] = row
    fill(rows, ["TradingView", "Investing.com", "TradingView (unstaged)", "Investing.com (unstaged)",
                "FRED", "Official", "TradingView symbol", "RBNZ", "Saved history"])
    fill(rows, list(sources))
    match = raw.get("match")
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
    return rows


def ism_only(raw):
    te = lambda text: "trading economics" in str(text).lower()
    raw = dict(raw)
    raw["sources"] = {k: v for k, v in (raw.get("sources") or {}).items() if not te(k)}
    match = raw.get("match")
    if isinstance(match, dict):
        raw["match"] = {lab: v for lab, v in match.items()
                        if not (isinstance(v, dict) and (te(v.get("used_from")) or te(v.get("stage"))))}
    return raw


def latest_reading(path, column=None, as_of=None):
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if column in USD_ISM_FILES and path.name.lower().endswith("_usa.json") and "ism" not in path.name.lower():
            raw = ism_only(raw)
        if path.name == CLAIMS_FILE.name:
            raw = tradingview_only(raw)
        rows = combine(raw)
        released = sorted((lab for lab, v in rows.items() if v[0] is not None
                           and (as_of is None or released_by(lab, column, as_of))), key=date_key)
    except Exception:
        return None
    if not released:
        return None
    lab = released[-1]
    values = [rows[l][0] for l in released]
    return {"label": lab, "actual": rows[lab][0], "forecast": rows[lab][1],
            "previous": values[-2] if len(values) > 1 else None, "rows": values}


def benchmark(reading):
    if reading["forecast"] is not None:
        return reading["forecast"], "forecast"
    return reading["previous"], "previous"


TE_INDICATORS = HERE / "te_indicators.json"
USD_ISM_TE = {"mpmi": r"^\s*ism manufacturing pmi", "spmi": r"^\s*ism (?:services|non.manufacturing) pmi"}


def ism_from_calendar(column, as_of=None):
    try:
        path = next(p for p in (TE_INDICATORS, HERE.parent / "te_indicators.json") if p.is_file())
        store = json.loads(path.read_text(encoding="utf-8"))
        items = [i for group in store.get("USD", {}).values() for i in group
                 if re.search(USD_ISM_TE[column], i.get("title", ""), re.I) and i.get("actual") is not None]
    except (StopIteration, OSError, ValueError, AttributeError):
        return None
    best = None
    for i in items:
        try:
            period = date.fromisoformat(str(i["period"])[:10])
            released = date.fromisoformat(str(i["time"])[:10])
        except (KeyError, ValueError):
            continue
        if as_of is not None and released > as_of:
            continue
        if best is None or released > best[0]:
            best = (released, period, i)
    if not best:
        return None
    _, period, i = best
    previous = i.get("previous")
    return {"label": f"{MONTHS[period.month - 1]} {period.year}", "actual": i["actual"], "forecast": i.get("forecast"),
            "previous": previous, "rows": [v for v in (previous, i["actual"]) if v is not None]}


def load_macro(today=None):
    as_of, today = today, today or date.today()
    now = today.year * 12 + today.month - 1
    files = find_files()
    data, report = {}, []
    for column in FILE_RULES:
        for ccy, country in CCY_COUNTRY.items():
            if column in US_ONLY and ccy != "USD":
                continue
            paths = pick_file(files, column, country)
            path, reading = newest_copy(paths, column, as_of) if paths else (None, None)
            from_te = None
            if ccy == "USD" and column in USD_ISM_TE:
                from_te = ism_from_calendar(column, as_of)
                if from_te and (not reading or date_key(from_te["label"]) > date_key(reading["label"])):
                    reading = from_te
                else:
                    from_te = None
            status = "ok"
            if not path and not from_te:
                status = "NO FILE"
            elif not reading:
                status = "NO VALUES"
            elif column != "rate" and now - ym(reading["label"]) > MAX_AGE_MONTHS:
                status = "STALE (scores 0)"
            elif column != "rate" and benchmark(reading)[0] is None:
                status = "NO FORECAST OR PREVIOUS (scores 0)"
            if reading and not status.startswith("STALE"):
                data[(column, ccy)] = reading
            report.append({"Column": column, "Currency": ccy, "Status": status,
                           "Period": reading["label"] if reading else "",
                           "Actual": reading["actual"] if reading else None,
                           "Forecast": reading["forecast"] if reading else None,
                           "Previous": reading["previous"] if reading else None,
                           "Compared with": benchmark(reading)[1] if reading and column != "rate" else "",
                           "File": ("te_indicators.json (Trading Economics ISM)" if from_te
                                    else f"{path.parent.name}/{path.name}" if path else "")})
    return data, report


def surprise(data, column, ccy):
    r = data.get((column, ccy))
    value, kind = benchmark(r) if r else (None, "")
    if value is None:
        return 0, f"{ccy}: no data to compare"
    s = sign(round(r["actual"] - value, 4))
    if column in LOWER_IS_STRONG:
        s = -s
    return s, f"{ccy} {r['label']}: actual {r['actual']:g} vs {kind} {value:g} ({s:+d})"


def rate_trend(data, ccy):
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
    r, c = data.get(("rate", ccy)), data.get(("cpi", ccy))
    if not r or not c:
        return None, f"{ccy}: no {'rate' if not r else 'CPI'} data for real rate"
    real = r["actual"] - c["actual"]
    return real, f"{ccy} real rate {real:+.2f}% (rate {r['actual']:g}% - CPI {c['actual']:g}% {c['label']})"


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_cot():
    codes = list(CCY_COT.values()) + [a[2] for a in ASSETS.values() if a[2]] + ["240741"]
    params = {"$where": "cftc_contract_market_code in(" + ",".join(f"'{c}'" for c in codes) + ")",
              "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 1500}
    r = requests.get(COT_URL, params=params, headers={"X-App-Token": API_TOKEN}, timeout=30)
    if r.status_code in (401, 403):
        r = requests.get(COT_URL, params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def cot_on(records, day=None):
    if day is not None:
        records = [x for x in records
                   if date.fromisoformat(x["report_date_as_yyyy_mm_dd"][:10]) + timedelta(days=COT_LAG_DAYS) <= day]
    day = day or date.today()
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
            "date": new["report_date_as_yyyy_mm_dd"][:10], "spec_long": now_long, "spec_change": now_long - old_long}
    if "240743" not in out and "240741" in out:
        out["240743"] = out["240741"]
    return out


def _scrape_retail():
    r = requests.get(RETAIL_URL, timeout=20, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/131.0.0.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"})
    r.raise_for_status()
    fetched = datetime.now().strftime("%b %d %H:%M")
    out = {}
    for row in re.findall(r"<tr\b.*?</tr>", r.text, flags=re.S | re.I):
        link = re.search(r'href="[^"]*/retail-positioning/([a-z0-9]+)"', row, flags=re.I)
        text = re.sub(r"<[^>]+>", "", row)
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%\s*long", text, flags=re.I)
        if link and pct:
            name = link[1].upper()
            out.setdefault(RETAIL_NAME.get(name, name), (float(pct[1]), fetched, "FXBankForecast"))
    return out


RETAIL_CACHE = Path(__file__).resolve().parent / "retail_cache.json"
RETAIL_REFRESH_SECONDS = 3600     # ask the site at most once an hour
RETAIL_COOLDOWN_SECONDS = 900     # after a refusal (e.g. 429), wait 15 minutes


def fetch_retail():
    """Saved FXBankForecast readings, refreshed at most hourly. A refusal keeps the earlier readings."""
    saved = _read_json(RETAIL_CACHE)
    now = time.time()
    wait = RETAIL_COOLDOWN_SECONDS if saved.get("error") else RETAIL_REFRESH_SECONDS
    if now - saved.get("tried", 0) >= wait:
        saved["tried"] = now          # written first, so other visitors don't request at the same time
        _write_json(RETAIL_CACHE, saved)
        try:
            got = _scrape_retail()
            if not got:
                raise RuntimeError("no data returned")
            saved.update(data=got, updated=now, error="")
        except Exception as exc:
            saved["error"] = f"{type(exc).__name__}: {str(exc)[:150]}"
            print(f"[data] FXBankForecast retail: {saved['error']}", flush=True)
        _write_json(RETAIL_CACHE, saved)
    if now - saved.get("updated", 0) > 4 * 86400:
        return {}
    return saved.get("data", {})


def parse_dukascopy(text, currencies=False):
    text = " ".join(text.replace("−", "-").split())
    name = (r"(?<![\w./])(?:" + "|".join(CURRENCIES) + r")(?![\w/])" if currencies
            else r"(?<![\w.])(?:[A-Z0-9]+\.(?:IDX|CMD)/[A-Z]{3}|[A-Z]{3}/[A-Z]{3})")
    out = {}
    for symbol, values in re.findall(rf"({name})\s*((?:[+-]?\d+(?:\.\d+)?\s*%[\s|]*)+)", text):
        nums = re.findall(r"([+-]?)(\d+(?:\.\d+)?)\s*%", values)
        s1, v1f = nums[0][0], float(nums[0][1])
        if len(nums) > 1 and not s1 and not nums[1][0] and abs(v1f + float(nums[1][1]) - 100) <= 0.5:
            long = v1f
        elif (s1 or v1f == 0) and v1f <= 100:
            long = 50 + (-v1f if s1 == "-" else v1f) / 2
        else:
            continue
        key = symbol.replace("/", "")
        out.setdefault(DUKASCOPY_NAME.get(key, key), long)
    return out


def _make_driver(options):
    """Use the Chromium/ChromeDriver named by the environment (Render); otherwise let Selenium find them (your PC)."""
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service
    if os.getenv("CHROME_BIN"):
        options.binary_location = os.getenv("CHROME_BIN")
    path = os.getenv("CHROMEDRIVER_PATH")
    return webdriver.Chrome(service=Service(path) if path else Service(), options=options)


def _each_frame(driver, action, depth=0):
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


_ALL_JS = """const all = [];
    (function walk(root) { for (const e of root.querySelectorAll('*')) { all.push(e); if (e.shadowRoot) walk(e.shadowRoot); } })(document);
    """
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
    def press(d):
        element = d.execute_script(_FIND_JS, label, partner)
        if not element:
            return False
        if SHOW_BROWSER:
            time.sleep(1)
        try:
            element.click()
        except Exception:
            d.execute_script("arguments[0].click();", element)
        return True

    end = time.time() + wait
    while True:
        if _each_frame(driver, press):
            return True
        if time.time() > end:
            return False
        driver.execute_script("if (scrollY + innerHeight >= document.body.scrollHeight) scrollTo(0, 0);"
                              "else scrollBy(0, 500);")
        time.sleep(1)


def _read_table(driver, currencies, seen, wait=20):
    def read(d):
        d.execute_script(_SCROLL_JS, True)
        out = {}
        for _ in range(80):
            time.sleep(0.3)
            text = d.execute_script(_TEXT_JS)
            seen.append(text)
            for symbol, long in parse_dukascopy(text, currencies).items():
                out.setdefault(symbol, long)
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


@st.cache_data(show_spinner=False)
def fetch_dukascopy():
    from selenium import webdriver
    options = webdriver.ChromeOptions()
    for arg in ("--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled",
                "--window-size=1600,2400", "--headless=new", "--mute-audio", "--disable-gpu"):
        options.add_argument(arg)
    options.add_argument("user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
    options.page_load_strategy = "eager"
    driver = _make_driver(options)
    out, log = {}, []
    try:
        driver.set_page_load_timeout(40)
        try:
            driver.get(DUKASCOPY_URL)
        except Exception as exc:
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
                driver.save_screenshot(str(DUKASCOPY_DEBUG.with_name(f"dukascopy_{side}.png")))
            except Exception:
                pass
            fetched = datetime.now().strftime("%b %d %H:%M")
            out.update({k: (v, fetched, f"Dukascopy {side}") for k, v in got.items()})
    except Exception as exc:
        log.append(f"FAILED: {type(exc).__name__}: {str(exc)[:500]}")
        raise
    finally:
        driver.quit()
        try:
            DUKASCOPY_DEBUG.write_text("\n\n".join(log), encoding="utf-8")
        except OSError:
            pass
    return out


# ---------------------------------------------------------------------------------------------------------------
# Crowd sentiment: Myfxbook first, Dukascopy fills the gaps. Refreshed at 10:00 and 16:00 Nairobi time.
# ---------------------------------------------------------------------------------------------------------------
MYFXBOOK_URL = "https://www.myfxbook.com/community/outlook"
MYFXBOOK_NAME = {"XAUUSD": "GOLD", "XAGUSD": "SILVER", "XTIUSD": "USOIL", "WTIUSD": "USOIL", "USOIL": "USOIL",
                 "XBRUSD": "UKOIL", "UKOIL": "UKOIL", "US30": "DOW", "US500": "SPX500", "SPX500": "SPX500",
                 "NAS100": "NASDAQ", "US100": "NASDAQ", "US2000": "RUSSELL", "JPN225": "NIKKEI", "JP225": "NIKKEI",
                 "GER30": "DAX", "GER40": "DAX", "DE30": "DAX", "DE40": "DAX", "UK100": "FTSE100"}
MYFXBOOK_MIN_SYMBOLS = 5          # fewer than this means a blocked or half-loaded page
NAIROBI = timezone(timedelta(hours=3))   # Kenya has no daylight saving
REFRESH_HOURS = (0,)      # sentiment: midnight
RETRY_SECONDS = 900               # after a failed refresh, try again 15 minutes later
SENTIMENT_MAX_AGE_DAYS = 4        # saved readings older than this are not used
SENTIMENT_CACHE = HERE / "sentiment_cache.json"


def _myfxbook_row(tr):
    text = " ".join(c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"]))
    known = set(PAIRS) | set(MYFXBOOK_NAME)
    tokens = re.findall(r"\b[A-Z0-9]{4,7}\b", text.upper().replace("/", ""))
    symbol = next((t for t in tokens if t in known), None)
    if not symbol:
        return None
    low = text.lower()
    longs = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:long|bullish)", low)
    shorts = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:short|bearish)", low)
    if longs or shorts:
        value = float(longs[1]) if longs else 100 - float(shorts[1])
    else:
        # the Community Trend bar: first segment is short, second is long
        widths = [float(m[1]) for tag in tr.find_all(True)
                  if (m := re.search(r"(?<![\w-])width\s*:\s*(\d+(?:\.\d+)?)\s*%", (tag.get("style") or "").lower()))]
        if len(widths) < 2 or abs(widths[0] + widths[1] - 100) > 2:
            return None
        value = widths[1]
    return (MYFXBOOK_NAME.get(symbol, symbol), value) if 0 <= value <= 100 else None


def _parse_myfxbook(html):
    from bs4 import BeautifulSoup
    out = {}
    for tr in BeautifulSoup(html, "html.parser").find_all("tr"):
        got = _myfxbook_row(tr)
        if got:
            out.setdefault(*got)
    return out


def fetch_myfxbook():
    """Headless Chrome first, plain request second. Raises if neither gives a usable table."""
    errors = []
    try:
        from selenium import webdriver
        options = webdriver.ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                    "--disable-blink-features=AutomationControlled", "--window-size=1600,2400"):
            options.add_argument(arg)
        options.add_argument("user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
        options.page_load_strategy = "eager"
        driver = _make_driver(options)
        try:
            driver.set_page_load_timeout(30)
            try:
                driver.get(MYFXBOOK_URL)
            except Exception:
                pass                      # a slow page can still have the table
            out, end = {}, time.time() + 20
            while len(out) < MYFXBOOK_MIN_SYMBOLS and time.time() < end:
                time.sleep(2)
                out = _parse_myfxbook(driver.page_source)
        finally:
            driver.quit()
        if len(out) >= MYFXBOOK_MIN_SYMBOLS:
            return out
        errors.append(f"browser read {len(out)} symbols")
    except Exception as exc:
        errors.append(f"browser: {type(exc).__name__}: {str(exc)[:80]}")
    try:
        r = requests.get(MYFXBOOK_URL, timeout=20, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en"})
        r.raise_for_status()
        out = _parse_myfxbook(r.text)
        if len(out) >= MYFXBOOK_MIN_SYMBOLS:
            return out
        errors.append(f"request read {len(out)} symbols")
    except Exception as exc:
        errors.append(f"request: {type(exc).__name__}")
    raise RuntimeError("; ".join(errors))


def _current_slot(now):
    """The latest 10:00 or 16:00 (Nairobi) that has already passed."""
    slots = [now.replace(hour=h, minute=0, second=0, microsecond=0) - timedelta(days=back)
             for back in (0, 1) for h in REFRESH_HOURS]
    return max(t for t in slots if t <= now).isoformat()


@st.cache_resource
def _sentiment_lock():
    return threading.Lock()


def _myfxbook_readings():
    stamp = datetime.now(NAIROBI).strftime("%b %d %H:%M")
    return {k: [v, stamp, "Myfxbook"] for k, v in fetch_myfxbook().items()}


def _dukascopy_readings():
    fetch_dukascopy.clear()
    stamp = datetime.now(NAIROBI).strftime("%b %d %H:%M")
    return {k: [v[0], stamp, v[2]] for k, v in fetch_dukascopy().items()}


def refresh_sentiment():
    """Scrape each source once per 10:00 / 16:00 slot. A failure keeps the readings saved earlier."""
    if os.getenv("NO_BROWSER"):
        return _read_json(SENTIMENT_CACHE)
    lock = _sentiment_lock()
    # if another visitor is already refreshing, show saved readings instead of waiting
    if not lock.acquire(blocking=not SENTIMENT_CACHE.is_file()):
        return _read_json(SENTIMENT_CACHE)
    try:
        cache = _read_json(SENTIMENT_CACHE)
        for key, fetch in (("dukascopy", _dukascopy_readings),):
            now = datetime.now(NAIROBI)
            slot = _current_slot(now)
            entry = cache.get(key, {})
            if entry.get("slot") == slot or now.timestamp() - entry.get("tried", 0) < RETRY_SECONDS:
                continue
            entry["tried"] = now.timestamp()
            try:
                got = fetch()
                if not got:
                    raise RuntimeError("no data returned")
                data = entry.get("data", {})
                data.update({k: v + [now.timestamp()] for k, v in got.items()})
                entry.update(slot=slot, data=data, error="")
            except Exception as exc:
                entry["error"] = f"{type(exc).__name__}: {str(exc)[:150]}"
                print(f"[sentiment] {key} failed: {entry['error']}", flush=True)
            cache[key] = entry
            _write_json(SENTIMENT_CACHE, cache)
        return cache
    finally:
        lock.release()


def saved_sentiment(cache):
    """Myfxbook wins; Dukascopy only supplies symbols Myfxbook has no recent reading for."""
    oldest = time.time() - SENTIMENT_MAX_AGE_DAYS * 86400
    out = {}
    for key in ("dukascopy",):
        out.update({k: (v[0], v[1], v[2]) for k, v in cache.get(key, {}).get("data", {}).items() if v[3] >= oldest})
    return out


@st.cache_resource
def _start_sentiment_scheduler():
    """Runs the 10:00 / 16:00 refresh even when nobody has the page open (while the app itself is running)."""
    def loop():
        while True:
            try:
                refresh_sentiment()
            except Exception as exc:
                print(f"[sentiment] refresh failed: {type(exc).__name__}: {exc}", flush=True)
            time.sleep(60)
    thread = threading.Thread(target=loop, daemon=True, name="sentiment-refresh")
    thread.start()
    return thread


def crowd_score(long_pct):
    if long_pct > CROWD_MILD:
        return -1
    if long_pct < 100 - CROWD_MILD:
        return 1
    return 0


def cot_score(change):
    size = abs(change)
    if size < COT_FLAT:
        return 0
    return sign(change) * (2 if size >= COT_STRONG else 1)


CROWD_HISTORY = HERE / "crowd_history.json"
THEN_CACHE = HERE / "month_ago_cache.json"


def _read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path, obj):
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(obj, default=float), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def save_crowd(retail, today=None):
    """Keep one crowd-sentiment snapshot per day so the 1M change can compare crowd like for like."""
    if not retail:
        return
    today = today or date.today()
    history = _read_json(CROWD_HISTORY)
    history[today.isoformat()] = {s: [v[0], v[2]] for s, v in retail.items()}
    keep = (today - timedelta(days=CROWD_KEEP_DAYS)).isoformat()
    _write_json(CROWD_HISTORY, {d: v for d, v in history.items() if d >= keep})


def crowd_on(day):
    """Latest saved crowd snapshot on or before `day` (within a week), in the same shape as the live data."""
    history = _read_json(CROWD_HISTORY)
    oldest = (day - timedelta(days=CROWD_SNAPSHOT_TOLERANCE_DAYS)).isoformat()
    days = [d for d in history if oldest <= d <= day.isoformat()]
    if not days:
        return {}
    best = max(days)
    return {s: (float(v[0]), best, v[1]) for s, v in history[best].items()}


def tickers():
    return {**{p: f"{p}=X" for p in PAIRS}, **{k: v[1] for k, v in ASSETS.items()}}


PRICE_CACHE = HERE / "price_cache.csv"
PRICE_STATE = HERE / "price_cache_state.json"
PRICE_REFRESH_SECONDS = 86400    # once a day: the midnight run
PRICE_COOLDOWN_SECONDS = 900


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
    idx = pd.DatetimeIndex(close.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    close = close.copy()
    close.index = idx.normalize()
    return close[~close.index.duplicated(keep="last")]


def _download(names, period):
    import yfinance as yf
    try:
        df = yf.download([t for _, t in names], period=period, interval="1d", group_by="ticker",
                         auto_adjust=False, progress=False, threads=False)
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


def fetch_prices(names):
    cached, state = _read_prices(), _read_state()
    if (__import__("os").getenv("NO_BROWSER") and cached      # prices from the PC
            and datetime.now().timestamp() - state.get("updated", 0) < 86400):
        return cached
    now = datetime.now().timestamp()
    wait = PRICE_REFRESH_SECONDS if state.get("ok") else PRICE_COOLDOWN_SECONDS
    if now - state.get("tried", 0) < wait:
        return cached

    recent_enough = now - state.get("updated", 0) < 20 * 86400
    have = [n for n in names if n[0] in cached and recent_enough]
    need = [n for n in names if n not in have]
    got = {}
    if have:
        got.update(_download(have, "1mo"))
    if need and (not have or got):
        got.update(_download(need, "12y"))

    ok = len(got) >= len(names) / 2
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
    def usd_in(other):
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
    if close is None or len(close) < 15:
        return None, "no price data"
    fast, slow = close.rolling(3).mean(), close.rolling(14).mean()
    above, rising = fast.iloc[-1] > slow.iloc[-1], slow.iloc[-1] > slow.iloc[-2]
    score = (2 if rising else 1) if above else (-1 if rising else -2)
    return score, f"SMA3 {'above' if above else 'below'} SMA14, SMA14 {'rising' if rising else 'falling/flat'}"


def season_score(close, today=None):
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


@st.cache_data(ttl=1800, show_spinner=False)
def load_yields():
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
    points = data.get(("yield", ccy))
    if not points:
        return None
    values = [v for d, v in points if today is None or d <= today]
    if len(values) < YIELD_SMA_DAYS:
        return 0, f"{ccy}: not enough 2-year yield history"
    avg = sum(values[-YIELD_SMA_DAYS:]) / YIELD_SMA_DAYS
    return sign(round(values[-1] - avg, 4)), f"{ccy} 2Y {values[-1]:.3f}% vs {YIELD_SMA_DAYS}-day SMA {avg:.3f}%"


def macro_cells_fx(data, base, quote, today=None):
    cells = {}
    for column in FILE_RULES:
        if column == "rate":
            yb, yq = yield_cell(data, base, today), yield_cell(data, quote, today)
            if yb and yq:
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
    foreign = group == "foreign_index"
    cells = {}
    for column in FILE_RULES:
        if column == "rate":
            s, text = yield_cell(data, ccy, today) or (rate_trend(data, ccy) if foreign else (0, "no 2-year yield data"))
            cells[column] = (-s, text)
            continue
        if foreign and column in US_ONLY:
            cells[column] = (0 if column in ("pce", "nfp") else None, "")
            continue
        s, text = surprise(data, column, ccy)
        if column in INFLATION:
            s = -s
        elif group == "precious":
            s = -s
        cells[column] = (s, text)
    return cells


def bias(score):
    strong = 7
    if score >= strong:
        return "Very Bullish"
    if score > 0:
        return "Bullish"
    if score <= -strong:
        return "Very Bearish"
    if score < 0:
        return "Bearish"
    return "Neutral"


def cot_cell(c):
    if not c:
        return None, "no COT data"
    return cot_score(c["spec_change"]), f"long% {c['spec_long']:.1f}, weekly change {c['spec_change']:+.2f} ({c['date']})"


def build_rows(data, cot, prices, today=None, retail=None):
    retail = retail or {}
    rows = []
    for symbol in list(ASSETS) + PAIRS + CURRENCIES:
        is_ccy = symbol in CURRENCIES
        is_fx = symbol in PAIRS
        group = "ccy" if is_ccy else "fx" if is_fx else ASSETS[symbol][0]
        close, source = currency_close(prices, symbol) if is_ccy else (prices.get(symbol), "")
        cells = {"trend": trend_score(close), "season": season_score(close, today)}
        if is_ccy:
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

        if symbol in retail:
            long, as_of, source = retail[symbol]
            score = crowd_score(long)
            if not REVERSE_PROVIDERS and source == "Dukascopy providers":
                score = -score
            cells["crowd"] = (score, f"{source} {long:.1f}% long, index {2 * long - 100:+.1f}% ({as_of})")
        else:
            cells["crowd"] = (0, "not listed on Myfxbook, Dukascopy or FXBankForecast")
        score = sum(cells[k][0] for k, _, _ in COLUMNS if cells[k][0] is not None)
        rows.append({"symbol": symbol, "category": CATEGORY[group], "score": score, "bias": bias(score),
                     "cells": [cells[k][0] for k, _, _ in COLUMNS], "tips": [cells[k][1] for k, _, _ in COLUMNS]})
    return sorted(rows, key=lambda r: -r["score"])


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><style>
  :root { color-scheme:dark; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { background:#101010; color:#e4e5e9; font:15px Inter,"Segoe UI",Roboto,sans-serif; font-variant-numeric:tabular-nums; padding:0 8px 8px; }
  .top { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; padding:8px 2px 10px; }
  .brand { display:flex; align-items:center; gap:10px; }
  .logo { height:40px; width:auto; display:block; }
  h1 { font-size:18px; font-weight:700; line-height:1.2; }
  .sub { display:flex; align-items:center; gap:8px; color:#8b8f98; font-size:12.5px; }
  .sub.warn { color:#e8a33d; }
  .mark { height:40px; width:auto; display:block; }
  .filters { display:grid; grid-template-columns:repeat(3, 250px); gap:6px 8px; }
  select, #q { width:100%; height:34px; background:#1f1f22; color:#e4e5e9; border:1px solid #2a2a2e; border-radius:8px; padding:0 10px; font:inherit; font-size:14.5px; outline:0; }
  #q::placeholder { color:#e4e5e9; opacity:1; }
  select:focus, #q:focus { border-color:#5f5fe6; }
  select option { background:#1f1f22; color:#e4e5e9; }
  .panel { background:#101010; border:2px solid #45444c; border-radius:2px; overflow:hidden; }
  .wrap { overflow:auto; height:__WRAP__px; }
  table { width:100%; min-width:1900px; table-layout:fixed; border-collapse:separate; border-spacing:0; }
  th { background:#3a3940; color:#d4d4da; font-size:14.5px; font-style:italic; font-weight:400; height:42px; padding:3px 4px; position:sticky; top:31px; z-index:2; cursor:pointer; white-space:nowrap; text-align:center; vertical-align:middle; line-height:1.2; }
  .lb { position:relative; display:inline-block; } .ar { position:absolute; left:100%; margin-left:3px; font-style:normal; font-size:9px; top:3px; }
  th.band { top:0; height:31px; cursor:default; font-size:15.5px; padding:0 4px; border-top:2px solid #45444c; }
  th.gb { border-left:2px solid #45444c; }
  .chg { position:sticky; left:0; width:64px; min-width:64px; text-align:center; background:#101010; z-index:1; }
  .sym { position:sticky; left:64px; min-width:96px; z-index:1; }
  th.sym { background:#3a3940; }
  th.chg { z-index:5; } th.sym { z-index:4; }
  td { padding:0; text-align:center; white-space:nowrap; height:28px; font-size:14.5px; vertical-align:middle; }
  tbody tr { height:28px; }
  tr.rp td.l { background:#3d46d1; } tr.rn td.l { background:#f05f5e; } tr.rz td.l { background:#48474f; }
  tr:hover td.chg { background:#1f1f22; }
  .s1 { font-weight:600; text-decoration:underline; color:#ffffff; }
  .pill, .sv { font-weight:500; color:#ffffff; }
  .delta { font-weight:500; color:#ffffff; }
  .delta.up { color:#4cb8f5; } .delta.down { color:#f0565b; }
  .v { display:block; line-height:28px; height:28px; padding:0 4px; font-size:14.5px; font-weight:500; color:#ffffff; }
  .v.p1, .v.p2 { background:#3d46d1; } .v.n1, .v.n2 { background:#f05f5e; } .v.z { background:#48474f; } .v.na { background:#48474f; }
  .foot { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-top:8px; padding:0 2px; font-size:12.5px; color:#8b8f98; }
  .key { display:flex; gap:14px; align-items:center; } .key i { display:inline-block; width:11px; height:11px; border-radius:3px; margin-right:5px; vertical-align:-1px; }
  #tip { position:fixed; display:none; z-index:50; pointer-events:none; white-space:pre-line; max-width:320px; background:#101010; color:#ffffff; border:1px solid #555555; padding:8px 11px; font-size:14px; line-height:1.5; }
  [data-tip] { cursor:help; }
  .wrap::-webkit-scrollbar { width:11px; height:11px; }
  .wrap::-webkit-scrollbar-track, .wrap::-webkit-scrollbar-corner { background:#101010; }
  .wrap::-webkit-scrollbar-thumb { background:#4a4a4a; border-radius:6px; border:2px solid #101010; }
</style></head><body>
<div class="top">
  <div class="brand"><img class="mark" alt="" src="data:image/png;base64,__ICON__"><h1>Top Setups</h1></div>
  <div class="filters">
    <input id="q" placeholder="Symbol search" autocomplete="off">
    <select id="cat"><option value="">Category</option><option>Forex</option><option>Currencies</option><option>Indices</option><option>Commodities</option></select>
    <select id="bias"><option value="">Bias: All</option><option value="x" selected>Bias: Exclude Neutral</option><option value="Very Bullish">Bias: Very Bullish</option><option value="Bullish">Bias: Bullish</option><option value="Bearish">Bias: Bearish</option><option value="Very Bearish">Bias: Very Bearish</option></select>
    <select id="tech"><option value="">Technical Score Filter</option><option value="2">Technical +2 or more</option><option value="3">Technical +3 or more</option><option value="-2">Technical -2 or less</option><option value="-3">Technical -3 or less</option></select>
    <select id="sent"><option value="">Sentiment + COT Score Filter</option><option value="2">Sentiment + COT +2 or more</option><option value="3">Sentiment + COT +3 or more</option><option value="-2">Sentiment + COT -2 or less</option><option value="-3">Sentiment + COT -3 or less</option></select>
    <select id="macro"><option value="">Macro Score Filter</option><option value="3">Macro +3 or more</option><option value="5">Macro +5 or more</option><option value="8">Macro +8 or more</option><option value="-3">Macro -3 or less</option><option value="-5">Macro -5 or less</option><option value="-8">Macro -8 or less</option></select>
  </div>
</div>
<div class="panel"><div class="wrap"><table><thead id="head"></thead><tbody id="body"></tbody></table></div></div>
<div class="foot"><div id="status" class="sub"><span>Updated __LOADED__ &middot; <span id="count"></span><span id="fresh"></span></span></div>
  <div class="key"><span><i style="background:#3d46d1"></i>Bullish</span><span><i style="background:#48474f"></i>Neutral</span><span><i style="background:#f05f5e"></i>Bearish</span></div></div>
<script>
const D = __PAYLOAD__;
const $ = id => document.getElementById(id);
const cols = ['1M<br>Change', 'Symbol', 'Bias', 'Score'].concat(D.labels.map(l => l.replace(/^(Retail|Cnsmr|Interest|Unemploy\.|Crowd|CPI|PPI|PCE) /, '$1<br>')));
let sortCol = 3, dir = -1;
const value = (r, i) => i < 4 ? [r.change, r.symbol, r.score, r.score][i] : (r.cells[i - 4] ?? 0);
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const sg = v => v == null ? '–' : v > 0 ? '+' + v : String(v);
const chipClass = v => v == null || v === 0 ? 'z' : (v > 0 ? 'p' : 'n') + (Math.abs(v) > 1 ? '2' : '1');
const side = b => /Bullish$/.test(b) ? 'p' : /Bearish$/.test(b) ? 'n' : '';
const passes = (v, limit) => !limit || (v != null && (+limit > 0 ? v >= +limit : v <= +limit));
const part = (r, a, b) => r.cells.slice(a, b).reduce((s, v) => s + (v || 0), 0);

function head() {
  const band = '<tr><th class="band chg"></th><th class="band summary" colspan="3">EdgeFinder AI Summary</th>'
    + D.groups.map(g => '<th class="band gb ' + (/^Trend/.test(g[0]) ? 'st' : 'mc') + '" colspan="' + g[1] + '">' + g[0] + '</th>').join('') + '</tr>';
  const labels = '<tr>' + cols.map((c, i) => '<th data-i="' + i + '" class="' + (i === 0 ? 'chg' : i === 1 ? 'sym l' : i === 2 ? 'l' : i === 3 ? 'l' : '') + '">'
    + '<span class="lb">' + c + (i === sortCol ? '<i class="ar">' + (dir < 0 ? '▼' : '▲') + '</i>' : '') + '</span></th>').join('') + '</tr>';
  const tbl = $('head').parentNode, old = tbl.querySelector('colgroup');
  if (old) old.remove();
  tbl.insertAdjacentHTML('afterbegin', '<colgroup><col style="width:64px"><col style="width:96px"><col style="width:112px"><col style="width:72px">'
    + D.labels.map(() => '<col>').join('') + '</colgroup>');
  $('head').innerHTML = band + labels;
  $('head').querySelectorAll('th[data-i]').forEach(th => th.onclick = () => {
    const i = +th.dataset.i; dir = i === sortCol ? -dir : (i === 1 ? 1 : -1); sortCol = i; head(); body();
  });
}

function body() {
  const q = $('q').value.trim().toUpperCase(), cat = $('cat').value, b = $('bias').value;
  const rows = D.rows.filter(r => r.symbol.includes(q) && (!cat || r.category === cat)
      && (!b || (b === 'x' ? r.bias !== 'Neutral' : r.bias === b)) && passes(part(r, 0, D.split[0]), $('tech').value)
      && passes(part(r, D.split[0], D.split[1]), $('sent').value)
      && passes(part(r, D.split[1], r.cells.length), $('macro').value));
  rows.sort((a, c) => {
    const x = value(a, sortCol), y = value(c, sortCol);
    if (x == null || y == null) return (x == null) - (y == null);
    return (x > y ? 1 : x < y ? -1 : 0) * dir;
  });
  $('body').innerHTML = rows.map(r => {
    const s = r.score == null ? 0 : r.score, t = side(r.bias);
    const bar = '<span class="sv ' + t + '">' + (r.score == null ? '–' : s) + '</span>';
    const ch = r.change > 0 ? 'up' : r.change < 0 ? 'down' : '';
    const arrow = r.change > 0 ? '+' + r.change : String(r.change);
    let h = '<tr class="r' + (t || 'z') + '"><td class="chg"><span class="delta ' + ch + '">' + arrow + '</span></td>'
      + '<td class="sym l"><div class="s1">' + r.symbol + '</div></td>'
      + '<td class="l"><span class="pill ' + t + '">' + r.bias + '</span></td><td class="score l">' + bar + '</td>';
    r.cells.forEach((v, i) => h += '<td><span class="v ' + chipClass(v) + '" data-tip="' + esc(r.tips[i]) + '">' + (v ? sg(v) : '+0') + '</span></td>');
    return h + '</tr>';
  }).join('');
  $('count').textContent = rows.length + ' of ' + D.rows.length + ' symbols';
}

['q', 'cat', 'bias', 'tech', 'sent', 'macro'].forEach(id => $(id).oninput = body);
$('status').className = 'sub' + ((D.fresh || {}).issues ? ' warn' : '');
$('fresh').textContent = (D.fresh || {}).text ? ' \u00b7 Data: ' + D.fresh.text : '';
const tip = document.createElement('div'); tip.id = 'tip'; document.body.appendChild(tip);
$('body').addEventListener('mousemove', e => {
  const t = e.target.closest('[data-tip]');
  if (!t || !t.dataset.tip) { tip.style.display = 'none'; return; }
  tip.textContent = t.dataset.tip; tip.style.display = 'block';
  let x = e.clientX + 14, y = e.clientY + 16;
  if (x + tip.offsetWidth > innerWidth - 6) x = e.clientX - tip.offsetWidth - 14;
  if (y + tip.offsetHeight > innerHeight - 6) y = e.clientY - tip.offsetHeight - 12;
  tip.style.left = Math.max(6, x) + 'px'; tip.style.top = Math.max(6, y) + 'px';
});
$('body').addEventListener('mouseleave', () => tip.style.display = 'none');
head(); body();
</script></body></html>
"""


WRAP_HEIGHT = 720
FOOTER_ICON = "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"


def add_month_change(rows, records, prices, yields, retail, today=None):
    """Score change versus DELTA_DAYS ago.

    Crowd is only compared where a saved crowd snapshot from that time exists (and the symbol has a crowd reading
    today); otherwise it is left out of both sides. The old scores are saved per day, so reloads reuse them.
    """
    past = (today or date.today()) - timedelta(days=DELTA_DAYS)
    key = f"{SCORE_VERSION}:tv-claims:{past.isoformat()}"
    saved = _read_json(THEN_CACHE)
    if saved.get("key") == key and all(k in saved for k in ("full", "ex_crowd", "crowd")):
        full, ex_crowd, crowd_then = saved["full"], saved["ex_crowd"], set(saved["crowd"])
    else:
        crowd_col = [k for k, _, _ in COLUMNS].index("crowd")
        data, _ = load_macro(past)
        data.update({("yield", c): p for c, p in yields.items()})
        cut = {s: c[c.index <= pd.Timestamp(past)] for s, c in prices.items()}
        past_crowd = crowd_on(past)
        before = build_rows(data, cot_on(records, past), {s: c for s, c in cut.items() if len(c)},
                            today=past, retail=past_crowd)
        full = {r["symbol"]: int(r["score"]) for r in before}
        ex_crowd = {r["symbol"]: int(r["score"] - (r["cells"][crowd_col] or 0)) for r in before}
        crowd_then = set(past_crowd)
        if records and prices:
            _write_json(THEN_CACHE, {"key": key, "full": full, "ex_crowd": ex_crowd, "crowd": sorted(crowd_then)})
    crowd_col = [k for k, _, _ in COLUMNS].index("crowd")
    for r in rows:
        sym = r["symbol"]
        if sym in retail and sym in crowd_then:
            r["change"] = r["score"] - full.get(sym, r["score"])
        else:
            now = r["score"] - (r["cells"][crowd_col] or 0)
            r["change"] = now - ex_crowd.get(sym, now)
    return rows


def _logo_html():
    """Embeds logo.png / .svg / .jpg / .webp from the app folder next to the title, if one exists."""
    mimes = {"png": "image/png", "svg": "image/svg+xml", "jpg": "image/jpeg", "webp": "image/webp"}
    for name in ("logo.png", "logo.svg", "logo.jpg", "logo.webp"):
        path = HERE / name
        if path.is_file():
            data = base64.b64encode(path.read_bytes()).decode()
            return f'<img class="logo" alt="" src="data:{mimes[name.rsplit(".", 1)[1]]};base64,{data}">'
    return ""


def render_html(rows, fresh=None):
    groups = []
    for _, _, group in COLUMNS:
        band = "Trend & Sentiment Analysis" if group in ("Technical", "Sentiment") else "Macro Fundamentals / Economic Data Analysis"
        if not groups or groups[-1][0] != band:
            groups.append([band, 0])
        groups[-1][1] += 1
    n_tech = sum(1 for _, _, g in COLUMNS if g == "Technical")
    n_sent = sum(1 for _, _, g in COLUMNS if g == "Sentiment")
    payload = {"rows": rows, "labels": [label for _, label, _ in COLUMNS], "groups": groups, "fresh": fresh or {},
               "split": [n_tech, n_tech + n_sent]}
    text = json.dumps(payload, default=float).replace("</", "<\\/")
    return (PAGE.replace("__LOADED__", f"{datetime.now():%d %b %Y, %H:%M:%S}").replace("__WRAP__", str(WRAP_HEIGHT))
            .replace("__LOGO__", _logo_html()).replace("__ICON__", FOOTER_ICON).replace("__PAYLOAD__", text))


SPINNER_CSS = (".dotspin{position:fixed;inset:0;z-index:99999;display:flex;align-items:center;justify-content:center;"
               "pointer-events:none}"
               ".dotspin div{position:relative;width:0;height:0}"
               ".dotspin i{position:absolute;left:-3px;top:-3px;width:6px;height:6px;border-radius:50%;background:#d6d6dc;"
               "opacity:0;animation:dotfade 1s linear infinite}"
               "@keyframes dotfade{0%{opacity:1;scale:1}100%{opacity:.08;scale:.5}}")


def _spinner_html():
    dots = "".join(f'<i style="transform:rotate({i * 36}deg) translateY(-12px);animation-delay:{-1 + i * 0.1:.1f}s"></i>'
                   for i in range(10))
    return f'<div class="dotspin"><div>{dots}</div></div>'


@contextmanager
def dot_spinner():
    holder = st.empty()
    holder.markdown(_spinner_html(), unsafe_allow_html=True)
    try:
        yield
    finally:
        holder.empty()


def main():
    try:
        st.set_page_config(page_title="Top Setups", layout="wide")
    except Exception:
        pass
    st.markdown("<style>.stApp,[data-testid='stAppViewContainer'],[data-testid='stMain'],[data-testid='stHeader']"
                "{background:#101010 !important}"
                "[data-testid='stSidebar'],[data-testid='stSidebar'] > div,[data-testid='stSidebarContent']"
                "{background:#101010 !important;border:0 !important;box-shadow:none !important}"
                "[data-testid='stHeader'] *"
                "{color:#d5d5da !important}"
                ".block-container{max-width:100% !important;padding:0 1.5rem 1rem 0 !important}"
                ".stApp:has([data-testid='stExpandSidebarButton'],[data-testid='stSidebarCollapsedControl']) .block-container"
                "{padding-left:2.5rem !important}"
                "[data-testid='stExpandSidebarButton'],[data-testid='stSidebarCollapsedControl']{position:fixed !important;top:8px;left:5px;z-index:1000}"
                "[data-testid='stHeader']{height:0 !important;min-height:0 !important;background:transparent !important}"
                "[data-testid='stAppDeployButton'],[data-testid='stMainMenu'],[data-testid='stDecoration']{display:none !important}"
                ".stElementContainer:has(style){display:none}"
                "iframe{border:0;color-scheme:dark}" + SPINNER_CSS + "</style>", unsafe_allow_html=True)

    problems, results = [], {}
    with dot_spinner():
        for key, label, fetch, empty in (("cot", "CFTC COT", fetch_cot, []), ("prices", "Yahoo prices", lambda: fetch_prices(tuple(tickers().items())), {}),
                                         ("retail", "FXBankForecast retail", fetch_retail, {})):
            try:
                results[key] = fetch()
                if not results[key] and key != "retail":     # retail is only a backup source
                    problems.append(f"{label}: no data returned")
                    getattr(fetch, "clear", lambda: None)()
            except Exception as exc:
                results[key] = empty
                problems.append(f"{label}: {type(exc).__name__}: {str(exc)[:150]}")

    # scraping runs in the background so the page never waits for a browser
    _start_sentiment_scheduler()
    sentiment = _read_json(SENTIMENT_CACHE)

    state, missing = _read_state(), [s for s in tickers() if s not in results["prices"]]
    if results["prices"] and missing:
        problems.append(f"Yahoo prices: nothing yet for {', '.join(missing)}")
    if results["prices"] and state and not state.get("ok"):
        last = state.get("updated")
        when = datetime.fromtimestamp(last).strftime("%b %d %H:%M") if last else "an incomplete download"
        st.warning(f"Yahoo refused the latest price request. Using saved prices from {when}; "
                   f"it will try again in {PRICE_COOLDOWN_SECONDS // 60} minutes.")

    data, report = heatmap_macro()
    yields = load_yields()
    data.update({("yield", c): p for c, p in yields.items()})
    us2y = yields.get("USD", [])
    if not us2y:
        problems.append(f"{YIELD_FOLDER}: no yield_2y_usa.json found (US 2-year yield missing)")
    crowd = saved_sentiment(sentiment)
    if not crowd:
        errors = " | ".join(f"{k}: {v.get('error')}" for k, v in sentiment.items() if v.get("error"))
        problems.append(f"Myfxbook and Dukascopy sentiment: no recent readings ({errors or 'still loading'})")
    retail = {**results["retail"], **crowd}
    save_crowd(retail)
    cot = cot_on(results["cot"])
    rows = build_rows(data, cot, results["prices"], retail=retail)
    add_month_change(rows, results["cot"], results["prices"], yields, retail)
    for p in problems:
        print(f"[data] {p}", flush=True)
        st.error(p + " - the affected columns are blank, so scores are incomplete.")
    bad = [r for r in report if r["Status"] != "ok"]
    for r in bad:
        if r["Currency"] == "USD" and r["Column"] in USD_ISM_TE:
            st.warning(f"US ISM {'manufacturing' if r['Column'] == 'mpmi' else 'services'} PMI: {r['Status']}. Looked for a "
                       f"ISM release in te_indicators.json (open the Asset Scorecard and click a USD symbol to read it from "
                       f"Trading Economics), for a data file named {' / '.join(p + '_usa.json' for p in USD_ISM_FILES[r['Column']])} and for the usual "
                       f"{'manufacturing' if r['Column'] == 'mpmi' else 'services'}_pmi_usa.json.")
    if bad:
        st.warning(f"{len(bad)} of {len(report)} macro inputs are missing, stale or have nothing to compare with.")

    parts = []
    if cot:
        parts.append("COT " + date.fromisoformat(max(v["date"] for v in cot.values())).strftime("%b %d"))
    if retail:
        best = next((v for name in ("Myfxbook", "Dukascopy", "FXBankForecast") for v in retail.values()
                     if v[2].startswith(name)), None)
        if best:
            parts.append(f"Crowd {best[2].split()[0]} {best[1]}")
    last_price = max((c.index[-1] for c in results["prices"].values() if len(c)), default=None)
    if last_price is not None:
        parts.append("Prices " + last_price.strftime("%b %d"))
    fresh = {"issues": len(problems), "text": " · ".join(parts)}
    components.html(render_html(rows, fresh), height=WRAP_HEIGHT + 130, scrolling=False)


import importlib.util, sys

def heatmap_macro():
    """Economic Heatmap readings, with the weekly initial jobless claims for claims."""
    spec = importlib.util.spec_from_file_location("heatmap_data", HERE / "4_Economic_Heatmap.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    data, report = m.load_macro()
    m.add_release_dates(data)
    m.prefer_te_readings(data)
    return data, report


if __name__ in ("__main__", "__page__", "inflation_page"):
    main()