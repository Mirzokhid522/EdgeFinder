"""EF Economic Surprise Index: a Citi-style CESI with the gauge dashboard layout.

Engine (per currency, per day t):
 1. Surprise   S = actual - consensus (sign flipped for "lower is better" series such as unemployment)
 2. Z-score    Z = S / sigma, sigma = std of that indicator's own surprises over the trailing 3 years; |Z| capped
 3. Weight     w_i = FX sensitivity of the indicator (fx_sensitivity.json, else priors below), summing to 1 per currency
 4. Decay      D = exp(-ln2 * age / HALF_LIFE), releases older than 90 days get 0
 5. CESI_t     = C * sum( w_i * Z * D )         (weighted SUM, first prints only, no revisions)
 6. Gauge      Score% = decay-and-weight-weighted share of beats (miss = 0, in line = 0.5, beat = 1), as in the dashboard

Gauges: the same half-circle dial as the Asset Scorecard (radial strokes, neon rim, white inner arc, red needle,
score and zone label underneath). The 0-100% score is mapped onto the Scorecard's -GAUGE_MAX..+GAUGE_MAX scale
(50% = 0), so the five zones sit exactly where they do on the Asset Scorecard.

Data: the same files and folders as currency_strength.py (Economic Growth, Inflation Data History, Labour Data History),
named <indicator>_<country>.json, read with the same rules ("match" first, then "sources" by priority).
Real layout: match -> {"used": actual}; sources -> {"TradingView": {"Jan 2026": [actual, forecast]}}. Also accepted: dict keys
forecast/consensus, previous/prev, release_date, or a list [actual, forecast, previous].
Benchmark = forecast; if missing -> "previous"; if missing -> prior period's actual. Fallback benchmarks count at
PREVIOUS_WEIGHT because "change vs last print" is a weaker surprise than "vs consensus".
With no data found the app runs on clearly-labelled synthetic data.

Run:      streamlit run economic_surprise_index.py
Install:  pip install streamlit streamlit-autorefresh

Trading Economics: the extra releases the Asset Scorecard saves in te_calendar_snapshot.json (ZEW, Ifo, Sentix, jobs,
wages, claims, ...) are added as extra indicators, scored on actual vs forecast (or previous). Releases already covered
by the macro files are skipped for a currency that has files.
"""
import json
import math
import random
import re
import statistics
from datetime import date, datetime, timedelta
from pathlib import Path

AUTO_REFRESH_SECONDS = 300
HISTORY_DAYS = 740          # covers the 2-year history range
DELTA_DAYS = 30             # the "1 Month Change" column
WINDOW_DAYS = 90            # Citi: rolling 3-month window
HALF_LIFE_DAYS = 25         # decay calibration (20-30 fits Citi closely)
SIGMA_YEARS = 3
SIGMA_MIN_POINTS = 4
Z_CAP = 3.0                 # winsorise freak prints
C = 100.0                   # CESI scaling constant
FOLDERS = ["Economic Growth", "Inflation Data History", "Labour Data History", "Labor Data History"]
PREVIOUS_WEIGHT = 0.5
WEIGHTS_FILE = "fx_sensitivity.json"   # {"nfp": 1.0, "cpi": 0.8, ...}  your measured beta per 1-sigma surprise

# Bias thresholds on the 0-100% score: above 50 Bullish, above 70 Very Bullish; below 50 Bearish, below 30 Very Bearish
BULL_ABOVE, STRONG_ABOVE = 50, 70
GAUGE_STROKES = 72          # number of radial strokes across the half circle
GAUGE_ZONES = [["Very Bearish", "#fb253a"], ["Bearish", "#ed3957"], ["Neutral", "#c9ccd4"],
               ["Bullish", "#3e3ebe"], ["Very Bullish", "#5f5fe6"]]

CURRENCIES = ["USD", "GBP", "NZD", "CAD", "CHY", "EUR", "JPY", "AUD", "CHF", "ZAR", "TRY"]
CCY_COUNTRY = {"USD": "usa", "GBP": "united_kingdom", "NZD": "new_zealand", "CAD": "canada", "CHY": "china",
               "EUR": "euro_area", "JPY": "japan", "AUD": "australia", "CHF": "switzerland",
               "ZAR": "south_africa", "TRY": "turkey"}
MACRO = ["gdp", "mpmi", "spmi", "conf", "retail", "cpi", "core", "ppi", "unemp"]
RELEASE_LAG_DAYS = {"core": 44, "gdp": 60, "mpmi": 32, "spmi": 34, "retail": 46, "conf": 28, "cpi": 44, "ppi": 45, "unemp": 35}
FILE_RULES = {   # (preferred prefixes, must match, must not match) - same as currency_strength.py
    "gdp": (["gdp_growth_rate_qoq"], r"gdp", r"yoy|annual|deflator|price"),
    "mpmi": (["manufacturing_pmi", "ism_manufacturing_pmi"], r"manufacturing|mpmi|mfg", r"non_?manufacturing|production|sales"),
    "spmi": (["services_pmi", "ism_services_pmi"], r"service|spmi|non_?manufacturing", r"inflation|cpi"),
    "retail": (["retail_sales_mom", "retail_sales"], r"retail", r"core|ex_"),
    "conf": (["consumer_confidence"], r"confidence|consumer_sentiment", r"business"),
    "cpi": (["cpi_yoy"], r"cpi", r"core|mom|trimmed|median"),
    "core": (["core_cpi_yoy", "core_cpi"], r"core.*cpi|cpi.*core", r"mom|trimmed|median"),
    "ppi": (["ppi_yoy", "ppi"], r"ppi", r"core|mom|input"),
    "unemp": (["unemployment_rate"], r"unemployment_rate", r"claims"),
}
SOURCE_PRIORITY = ["tradingview (final)", "investing.com (final)", "tradingview (flash)", "investing.com (flash)", "tradingview",
                   "investing.com", "tradingview (unstaged)", "investing.com (unstaged)", "fred", "official",
                   "tradingview symbol", "rbnz", "saved history"]
INVERTED = re.compile(r"unemp|claims|jobless|claimant|redundanc|layoff|job cuts|labou?r cost|unit labor", re.I)      # lower actual = stronger economy
# Priors only: replace with measured values via fx_sensitivity.json (mean |FX move| per 1 sigma, 5-30 min window)
PRIOR_BETA = {"nfp": 1.0, "cpi": 0.8, "core": 0.8, "ppi": 0.3, "retail": 0.6, "gdp": 0.7, "mpmi": 0.6, "spmi": 0.5,
              "conf": 0.3, "unemp": 0.6, "claims": 0.3, "rate": 1.0, "trade": 0.3}
DEFAULT_BETA = 0.4
HERE = Path(__file__).resolve().parent
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


# ------------------------------------------------------------------ loading
def parse_day(label):
    s = str(label).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return date.fromisoformat(s[:10])
    p = s.replace(",", "").split()
    return date(int(p[-1]), MONTHS.index(p[0][:3].title()) + 1, int(p[1]) if len(p) == 3 else 1)


def num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = re.sub(r"[^0-9.\-+]", "", str(v))
    try:
        return float(t) if t else None
    except ValueError:
        return None


def pick(d, names):
    return next((d[n] for n in names if d.get(n) is not None), None)


def search_dirs(names):
    dirs = []
    for n in names:
        for d in (HERE / n, HERE.parent / n, *HERE.glob(f"*/{n}"), *HERE.parent.glob(f"*/{n}")):
            if d.is_dir() and d.resolve() not in dirs:
                dirs.append(d.resolve())
    return dirs


def find_files():
    countries = "|".join(CCY_COUNTRY.values())
    found = {}
    for folder in search_dirs(FOLDERS):
        for p in sorted(folder.glob("*.json")):
            m = re.match(rf"^(.+?)_({countries})\.json$", p.name.lower())
            if m and not m[1].endswith("_v2"):
                paths = found.setdefault((m[1], m[2]), [])
                if p.resolve() not in paths:
                    paths.append(p.resolve())
    return found


def pick_file(files, key, country):
    preferred, must, must_not = FILE_RULES[key]
    for prefix in preferred:
        if (prefix, country) in files:
            return files[(prefix, country)]
    opts = [p for p, c in files if c == country and re.search(must, p) and not re.search(must_not, p)]
    return files[(min(opts, key=len), country)] if opts else None


def row_fields(v):
    """-> (actual, forecast, previous, release_date) from a dict, a list [actual, forecast, previous] or a bare number."""
    if isinstance(v, (list, tuple)):
        g = lambda i: num(v[i]) if len(v) > i else None
        return g(0), g(1), g(2), None
    if isinstance(v, dict):
        return (num(pick(v, ("used", "actual", "value", "close"))), num(pick(v, ("forecast", "consensus", "expected"))),
                num(pick(v, ("previous", "prev"))), pick(v, ("release_date", "released")))
    return num(v), None, None, None


def combine(raw):
    """{label: {actual, forecast, previous, rd}}; "match" wins, then sources by priority fill whatever is still missing."""
    rows = {}

    def ingest(mapping):
        for lab, val in mapping.items():
            try:
                parse_day(lab)
            except Exception:
                continue
            cur = rows.setdefault(lab, dict.fromkeys(("actual", "forecast", "previous", "rd")))
            for k, x in zip(("actual", "forecast", "previous", "rd"), row_fields(val)):
                if cur[k] is None and x is not None:
                    cur[k] = x

    if isinstance(raw.get("match"), dict):
        ingest(raw["match"])
    src = raw.get("sources")
    if isinstance(src, dict):
        rank = lambda n: SOURCE_PRIORITY.index(n.lower()) if n.lower() in SOURCE_PRIORITY else len(SOURCE_PRIORITY)
        for name in sorted(src, key=rank):
            if isinstance(src[name], dict):
                ingest(src[name])
    elif isinstance(raw.get("data"), dict):
        ingest(raw["data"])
    elif isinstance(raw.get("history"), list):
        for it in raw["history"]:
            if isinstance(it, dict):
                ingest({str(it.get("label") or it.get("date")): it})
    elif not raw.get("match"):
        ingest(raw)
    return rows


def parse_file(path, key):
    """[(release_date, actual, benchmark, used_fallback, period_ym)] - benchmark: forecast > previous > prior actual.

    Release date: a row's own release_date, else period + lag, where the lag is measured from the file's
    sync.dates.latest (the real release date of its newest period) and falls back to RELEASE_LAG_DAYS."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        rows = combine(raw)
    except Exception:
        return []
    items = sorted((parse_day(l), r) for l, r in rows.items() if r["actual"] is not None)
    lag = timedelta(days=RELEASE_LAG_DAYS.get(key, 35))
    try:
        latest = parse_day(raw["sync"]["dates"]["latest"])
        measured = (latest - items[-1][0]).days
        if 0 <= measured <= 120:
            lag = timedelta(days=measured)
    except Exception:
        pass
    out, prior = [], None
    for per, r in items:
        bench = r["forecast"] if r["forecast"] is not None else r["previous"] if r["previous"] is not None else prior
        try:
            rel = parse_day(r["rd"]) if r["rd"] else per + lag
        except Exception:
            rel = per + lag
        if bench is not None:
            out.append((rel, r["actual"], bench, r["forecast"] is None, per.year * 12 + per.month))
        prior = r["actual"]
    return sorted(out)


def load_releases():
    """{ccy: {indicator: [(release_date, actual, benchmark, used_fallback)]}}; None when no data files exist."""
    files = find_files()
    out = {c: {} for c in CURRENCIES}
    for ccy, slug in CCY_COUNTRY.items():
        for key in MACRO:
            best, rank = [], None
            for p in pick_file(files, key, slug) or []:
                recs = parse_file(p, key)
                if recs and (rank is None or (max(r[4] for r in recs), p.stat().st_mtime_ns) > rank):
                    best, rank = recs, (max(r[4] for r in recs), p.stat().st_mtime_ns)
            if best:
                out[ccy][key] = [r[:4] for r in best]
    for ccy, inds in load_te_releases(out).items():      # every other release the Asset Scorecard saved from Trading Economics
        out[ccy].update(inds)
    return out if any(out.values()) else None


# ---- extra releases from Trading Economics (saved by the Asset Scorecard in te_calendar_snapshot.json)
# The snapshot keeps every release read in the last ~400 days with its real release day, actual, forecast and previous.
# Releases already covered by the macro files above (GDP, PMIs, CPI, ...) are skipped for a currency that has files;
# everything else (ZEW, Ifo, Sentix, jobs, claims, wages, ...) is added as its own indicator, keyed "te:<title>".
TE_SNAPSHOT = "te_calendar_snapshot.json"
TE_NOT_DATA = re.compile(r"\bhouse\b|housing|\bhomes?\b|speech|auction|bond|minutes|testifies|meeting|holiday|"
                         r"bank lending|mortgage", re.I)
TE_KEEP = re.compile(r"unemploy|employ|jobless|claimant|claims|payroll|wage|earnings|labou?r|jolts|job openings|vacanc|"
                     r"participation|\badp\b|inflation|\bcpi\b|\bppi\b|\bpce\b|producer price|consumer price|"
                     r"import price|export price|price index|\bgdp\b|\bpmi\b|retail sales|confidence|sentiment|"
                     r"industrial production|factory orders|durable goods|business activity|\bpsi\b|\bzew\b|\bifo\b|"
                     r"\bsentix\b|ivey|consumer spending|personal spending|personal income|\bism\b|michigan|"
                     r"philadelphia fed|trade balance|current account|business climate|\bgfk\b|\bkof\b|"
                     r"nab business|westpac|anz business", re.I)
TE_COVERED = re.compile(r"gdp growth rate qoq|manufacturing pmi|services pmi|non.manufacturing pmi|consumer confidence|"
                        r"retail sales yoy|inflation rate yoy|core inflation rate yoy|^\s*cpi|^\s*ppi\s*$|"
                        r"unemployment rate\s*$", re.I)


def load_te_releases(have):
    """{ccy: {"te:<title>": [(release_date, actual, benchmark, used_fallback)]}} from the Trading Economics snapshot."""
    store = {}
    for folder in (HERE, HERE.parent):
        p = folder / TE_SNAPSHOT
        if p.is_file():
            try:
                store = json.loads(p.read_text(encoding="utf-8")).get("events") or {}
                break
            except Exception:
                pass
    out = {}
    for ccy in CURRENCIES:
        mine = store.get(ccy)
        events = list(mine.values()) if isinstance(mine, dict) else mine if isinstance(mine, list) else []
        groups = {}
        for e in events:
            try:
                title = str(e["title"]).strip()
                if (not TE_KEEP.search(title) or TE_NOT_DATA.search(title) or e.get("actual") is None
                        or (have.get(ccy) and TE_COVERED.search(title))):
                    continue
                bench = e["forecast"] if e.get("forecast") is not None else e.get("previous")
                if bench is None:
                    continue
                per = date.fromisoformat(str(e["refdate"])[:10])
                rel = date.fromisoformat(str(e["time"])[:10])
                groups.setdefault(title.lower(), {})[per] = (rel, float(e["actual"]), float(bench),
                                                              e.get("forecast") is None)
            except Exception:
                continue
        inds = {f"te:{t}": sorted(recs.values()) for t, recs in groups.items() if len(recs) >= SIGMA_MIN_POINTS + 1}
        if inds:
            out[ccy] = inds
    return out


def demo_releases(today):
    rnd = random.Random(7)
    out = {c: {} for c in CURRENCIES}
    for c in CURRENCIES:
        bias = rnd.uniform(-0.4, 0.6)
        for k, scale in {"cpi": 0.2, "gdp": 0.3, "unemp": 0.2, "retail": 0.5, "mpmi": 1.2, "spmi": 1.2}.items():
            d, recs = today - timedelta(days=1100), []
            while d <= today:
                f = 50 if k.endswith("pmi") else 2.0
                recs.append((d, f + rnd.gauss(bias, 1) * scale * (-1 if k == "unemp" else 1), f, False))
                d += timedelta(days=rnd.choice([28, 30, 31]))
            out[c][k] = recs
    return out


def load_beta():
    for folder in (HERE, HERE.parent):
        p = folder / WEIGHTS_FILE
        if p.is_file():
            try:
                return {k: float(v) for k, v in json.loads(p.read_text()).items()}
            except Exception:
                pass
    return {}


# ------------------------------------------------------------------ engine
def build_events(releases, beta):
    """Per currency: [(release_date, z, normalised_weight)] using first-print surprises only."""
    events = {}
    for ccy, inds in releases.items():
        raw_w = {k: beta.get(k, PRIOR_BETA.get(k, DEFAULT_BETA)) for k in inds}
        tot = sum(raw_w.values()) or 1.0   # basket weights fixed, so fallback prints just count less
        ev = []
        for k, recs in inds.items():
            sign = -1 if INVERTED.search(k) else 1
            surp = [(d, sign * (a - f)) for d, a, f, _ in recs]
            for i, (d, s) in enumerate(surp):
                hist = [x for dd, x in surp[:i + 1] if (d - dd).days <= 365 * SIGMA_YEARS]
                if len(hist) < SIGMA_MIN_POINTS:
                    continue
                sd = statistics.pstdev(hist)
                if sd <= 1e-9:
                    continue
                ev.append((d, max(-Z_CAP, min(Z_CAP, s / sd)), raw_w[k] / tot * (PREVIOUS_WEIGHT if recs[i][3] else 1.0)))
        events[ccy] = ev
    return events


def index_on(ev, day):
    """(cesi, score_pct, beats, misses, n) for one currency on one day."""
    cesi = hit = den = 0.0
    beats = misses = n = 0
    for d, z, w in ev:
        age = (day - d).days
        if 0 <= age <= WINDOW_DAYS:
            dec = math.exp(-math.log(2) * age / HALF_LIFE_DAYS)
            cesi += w * z * dec
            hit += w * dec * (1.0 if z > 0 else 0.5 if z == 0 else 0.0)
            den += w * dec
            n += 1
            beats += z > 0
            misses += z < 0
    if not n:
        return None
    return C * cesi, 100.0 * hit / den, beats, misses, n


def compute(today):
    releases = load_releases()
    demo = releases is None
    events = build_events(demo_releases(today) if demo else releases, load_beta())
    days = [today - timedelta(days=HISTORY_DAYS - 1 - i) for i in range(HISTORY_DAYS)]
    by_day = {d: {c: index_on(events[c], d) for c in CURRENCIES} for d in days}
    return demo, days, by_day


def dashboard_rows(by_day, today):
    rows = []
    for c in CURRENCIES:
        now, then = by_day[today][c], by_day[today - timedelta(days=DELTA_DAYS)][c]
        if now:
            rows.append({"ccy": c, "score": round(now[1], 2), "cesi": round(now[0], 1), "beats": now[2],
                         "misses": now[3], "n": now[4],
                         "d": None if not then else round(now[1] - then[1], 1)})
    return sorted(rows, key=lambda r: -r["score"])


# ------------------------------------------------------------------ page
PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
:root{--card:#0f0f0f;--head:#1a1a21;--txt:#e4e4ea;--mut:#9ca3af;--blue:#4040c0;--red:#f8605f;--grey:#23232b}
*{box-sizing:border-box;margin:0;padding:0}
body{background:transparent;color:var(--txt);font:13px/1.35 Roboto,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;overflow:hidden}
#page{background:var(--card);border-radius:8px;padding:14px 16px 16px}
.bar{display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap;padding-bottom:10px;margin-bottom:10px;border-bottom:1px solid #222228}
h2{font-size:20px;font-weight:700;letter-spacing:.2px;color:#fff}.sub{font-size:11.5px;color:var(--mut)}
.meta{text-align:center;line-height:1.25;font-size:11px;color:var(--mut);font-variant-numeric:tabular-nums}
.meta b{display:block;font-size:11.5px;font-weight:600;color:#d1d5db}
.top{display:flex;gap:16px;align-items:stretch;flex-wrap:wrap}
#gauges{flex:1 1 100%;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));align-content:center;justify-items:center;gap:14px 6px;background:#101010;border:1px solid #262a31;border-radius:8px;padding:12px}
.gc{width:100%;max-width:220px;text-align:center}
.gl{font-size:13px;font-weight:700;color:#fff;letter-spacing:.5px;margin-bottom:2px}
#gauges svg{width:100%;display:block;margin:0 auto}
.g-needle{transform:rotate(var(--a));animation:gsweep .9s cubic-bezier(.2,.8,.2,1)}
@keyframes gsweep{from{transform:rotate(-90deg)}}
@media(max-width:900px){#gauges{grid-template-columns:repeat(3,minmax(0,1fr))}}
#gtip{position:fixed;display:none;z-index:50;pointer-events:none;white-space:pre-line;max-width:320px;background:#000000;color:#ffffff;border:1px solid #1f2320;border-radius:8px;padding:8px 11px;font-size:12px;line-height:1.5}
[data-tip]{cursor:help}
#tbl{flex:1 1 100%;border-collapse:collapse;text-align:center;font-variant-numeric:tabular-nums;background:#111818;border-radius:8px;overflow:hidden}
#tbl th{height:52px;background:#111818;color:#9aa0a0;font-size:12.5px;font-weight:600;line-height:1.25;cursor:pointer;user-select:none;border-bottom:1px solid #1f2626}
#tbl th:hover{color:#d1d5db}
#tbl td{height:38px;padding:0 6px;font-size:13.5px;font-weight:500;color:#fff;border:0}
#tbl th:first-child,#tbl td.chg{width:130px}
#tbl td.chg{background:#111818}
#tbl td u{text-decoration:underline;text-underline-offset:3px}
.blue{background:var(--blue)}.red{background:var(--red)}.grey{background:var(--grey)}
.up{color:#6a6af0}.down{color:#f0565b}.z{color:#8b9090}
.hist{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;margin-top:18px;padding-top:14px;border-top:1px solid #222228}
.legend{display:flex;flex-wrap:wrap;gap:6px 20px;margin-top:10px;font-size:12px;color:#e5e7eb}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{display:inline-block;width:22px;height:3px}
select{color-scheme:dark;background:#222227;color:#e5e7eb;border:1px solid #34343c;border-radius:4px;height:30px;width:230px;padding:0 9px;font:500 11.5px Roboto,"Segoe UI",sans-serif;cursor:pointer;outline:none}
#chart{position:relative;width:100%;height:330px;background:#0f0f0f}
#tip{position:absolute;display:none;background:#141418;border:1px solid #2f2f38;border-radius:4px;padding:8px 10px;font-size:12px;pointer-events:none;line-height:1.55}
#chart svg{display:block}#chart svg text{fill:#d3d1d7;font-size:12px}
</style></head><body><div id="page">
<div class="bar">
<div><h2>EF Economic Surprise Index - Latest</h2><div class="sub">Asset Scorecard currency scores, -12 to +12 shown as 0 to 100% __NOTE__</div></div>
<div class="meta"><b>Last Update</b>__LOADED__</div>
</div>
<div class="top"><div id="gauges"></div><table id="tbl"></table></div>
<div class="hist"><div><h2>EF Economic Surprise Index - History</h2><div class="legend" id="legend"></div></div>
<select id="range"><option value="30">Last 1 month</option><option value="182" selected>Last 6 months</option><option value="ytd">Year to date</option><option value="365">Last 1 year</option><option value="730">Last 2 years</option></select></div>
<div id="chart"><svg id="svg"></svg><div id="tip"></div></div>
</div>
<script>
const D=__PAYLOAD__,$=id=>document.getElementById(id);
// ---- gauge: the Asset Scorecard dial (half circle, radial strokes, neon rim, red needle)
const G=D.gauge, CX=120, CY=118;
const gp=(theta,rad)=>{const a=theta*Math.PI/180;return (CX+rad*Math.sin(a)).toFixed(1)+','+(CY-rad*Math.cos(a)).toFixed(1)};
const garc=(a0,a1,rad)=>`M${gp(a0,rad)}A${rad},${rad} 0 0 1 ${gp(a1,rad)}`;
const toDeg=p=>(p-50)/50*90;                           // 0-100% -> -90..+90 degrees, 50% points straight up
// 0 = Very Bearish (below 30), 1 = Bearish (below 50), 2 = Neutral (exactly 50), 3 = Bullish (above 50), 4 = Very Bullish (above 70)
const zoneOf=p=>{const s=Math.round(p*24/100-12);return s>=7?4:s>=4?3:s<=-7?0:s<=-4?1:2};
const signed=v=>(v>0?'+':'')+v;
function gauge(r){
  const value=Math.max(0,Math.min(100,r.score));
  const active=zoneOf(value), colour=G.zones[active][1];
  const shown=Math.round(r.score)+'%', id='neon'+r.ccy;
  let o=`<svg viewBox="0 0 240 190">
   <defs><filter id="${id}" filterUnits="userSpaceOnUse" x="0" y="0" width="240" height="182">
   <feGaussianBlur stdDeviation="2.6" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>
   <path d="${garc(-90,90,109)}" fill="none" stroke="#2f2fff" stroke-width="4.5" filter="url(#${id})"/>
   <path d="${garc(-90,90,109)}" fill="none" stroke="#e1e6fb" stroke-width="1.4"/>`;
  for(let i=0;i<G.strokes;i++){
    const v=(i+.5)*100/G.strokes, z=zoneOf(v);
    o+=`<path d="M${gp(toDeg(v),78)}L${gp(toDeg(v),100)}" stroke="${G.zones[z][1]}" stroke-width="1.7" opacity="${z==active?1:.62}"/>`;
  }
  o+=`<path d="${garc(-86,86,67)}" fill="none" stroke="#ffffff" stroke-width="1.6"/>
   <text x="31" y="137" font-size="12" font-weight="700" fill="#ffffff" text-anchor="middle">0%</text>
   <text x="209" y="137" font-size="12" font-weight="700" fill="#ffffff" text-anchor="middle">100%</text>
   <path d="M${gp(toDeg(value),76)}L${gp(toDeg(value),103)}" stroke="#ffffff" stroke-width="2.4"/>
   <g class="g-needle" style="--a:${toDeg(value).toFixed(1)}deg;transform-origin:${CX}px ${CY}px">
   <path d="M${CX-7},${CY}L${CX},${CY-92}L${CX+7},${CY}Z" fill="#c40000"/>
   <path d="M${CX+1},${CY-2}L${CX},${CY-92}L${CX+7},${CY}Z" fill="#ff2a2a"/></g>
   <circle cx="${CX}" cy="${CY}" r="13" fill="#fe0000" stroke="#ffffff" stroke-width="2.6"/>
   <text x="${CX}" y="160" font-size="26" font-weight="700" fill="${colour}" text-anchor="middle">${shown}</text><text x="${CX}" y="183" font-size="17" font-weight="600" fill="#e4e4ea" text-anchor="middle">Score ${signed(r.cesi)}</text></svg>`;
  const tip=`${r.ccy}\nScore: ${signed(r.cesi)}\n${r.score}%`;
  return `<div class="gc" data-tip="${tip}"><div class="gl">${r.ccy}</div>${o}</div>`;
}
const order=['USD','GBP','NZD','CAD','CHY','EUR','JPY','AUD','CHF','ZAR','TRY'],byc=Object.fromEntries(D.rows.map(r=>[r.ccy,r]));
$('gauges').innerHTML=order.filter(c=>byc[c]).map(c=>gauge(byc[c])).join('');
// hover tooltip, same style as the Asset Scorecard
const gtip=document.createElement('div');gtip.id='gtip';document.body.appendChild(gtip);
$('gauges').addEventListener('mousemove',e=>{
  const t=e.target.closest('[data-tip]');
  if(!t){gtip.style.display='none';return}
  gtip.textContent=t.dataset.tip;gtip.style.display='block';
  let x=e.clientX+14,y=e.clientY+16;
  if(x+gtip.offsetWidth>innerWidth-6)x=e.clientX-gtip.offsetWidth-14;
  if(y+gtip.offsetHeight>innerHeight-6)y=e.clientY-gtip.offsetHeight-12;
  gtip.style.left=Math.max(6,x)+'px';gtip.style.top=Math.max(6,y)+'px'});
$('gauges').addEventListener('mouseleave',()=>gtip.style.display='none');
// above 50 blue (Bullish), above 70 Very Bullish; below 50 red (Bearish), below 30 Very Bearish; exactly 50 neutral
const tone=s=>{const z=zoneOf(s);return z>2?'blue':z<2?'red':'grey'};
const biasOf=s=>G.zones[zoneOf(s)][0];
const chg=d=>{if(d==null)return '<span class="z">—</span>';const k=Math.round(d);
  return k==0?'<span class="z">0</span>':`<span class="${k>0?'up':'down'}">${k>0?'▲':'▼'}</span> ${Math.abs(k)}`};
let sk='score',dir=-1;
function table(){const key=sk=='bias'?'score':sk,rs=[...D.rows].sort((a,b)=>((a[key]??-1e9)>(b[key]??-1e9)?1:-1)*dir);
  const mark=k=>k==sk?(dir<0?' ▼':' ▲'):'';
  $('tbl').innerHTML='<tr>'+[['d','1 Month<br>Change'],['ccy','Symbol'],['bias','Bias'],['score','Percent'],['cesi','Score']].map(c=>`<th data-k="${c[0]}">${c[1]}${mark(c[0])}</th>`).join('')+'</tr>'
   +rs.map(r=>{const t=tone(r.score);return `<tr><td class="chg">${chg(r.d)}</td><td class="${t}"><u>${r.ccy}</u></td><td class="${t}">${biasOf(r.score)}</td><td class="${t}">${Math.round(r.score)}%</td><td class="${t}">${signed(r.cesi)}</td></tr>`}).join('');
  $('tbl').querySelectorAll('th').forEach(th=>th.onclick=()=>{const k=th.dataset.k;dir=k==sk?-dir:(k=='ccy'?1:-1);sk=k;table()})}
function curve(p){let d='M'+p[0];for(let i=1;i<p.length;i++){const mx=(p[i-1][0]+p[i][0])/2;d+=`C${mx},${p[i-1][1]} ${mx},${p[i][1]} ${p[i][0]},${p[i][1]}`}return d}
const MON="Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(' ');
let long=false;                                          // ranges over ~6 months show the year on the dates
const lab=iso=>{const p=iso.split('-');return long?MON[+p[1]-1]+" '"+p[0].slice(2):MON[+p[1]-1]+' '+(+p[2])};
const day=iso=>{const p=iso.split('-');return MON[+p[1]-1]+' '+(+p[2])+(long?', '+p[0]:'')};
function rangeDays(){const v=$('range').value;
  if(v=='ytd'){const y=D.days[D.days.length-1].slice(0,4);return Math.max(2,D.days.filter(d=>d.startsWith(y)).length)}
  return Math.max(2,Math.min(+v,D.days.length))}
let view=null;
function draw(){const W=$('chart').clientWidth||900,H=330,L=44,R=20,T=14,B=34,n=rangeDays(),from=D.days.length-n,days=D.days.slice(from);
  long=n>200;
  const x=i=>L+(W-L-R)*i/(days.length-1),y=v=>T+(H-T-B)*(1-v/100);let s='';
  [0,20,40,60,80,100].forEach(v=>s+=`<text x="${L-8}" y="${y(v)+4}" text-anchor="end">${v}%</text><line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="#ffffff18"/>`);
  for(let k=0;k<6;k++){const i=Math.round(k*(days.length-1)/5),p=days[i].split('-');s+=`<text x="${x(i)}" y="${H-10}" text-anchor="middle">${lab(days[i])}</text>`}
  D.rows.forEach(r=>{const pts=D.series[r.ccy].slice(from).map((v,i)=>v==null?null:[x(i),y(v)]).filter(Boolean);
    if(pts.length>1)s+=`<path d="${curve(pts)}" fill="none" stroke="${D.colors[r.ccy]}" stroke-width="2.4" stroke-dasharray="${D.dash[r.ccy]}"/>`});
  $('svg').setAttribute('width',W);$('svg').setAttribute('height',H);s+=`<line id="vl" y1="${T}" y2="${H-B}" stroke="#fff" stroke-opacity=".5" style="display:none"/>`;
  $('svg').innerHTML=s;view={W,L,R,from,days,x}}
$('chart').onmousemove=e=>{const px=e.clientX-$('chart').getBoundingClientRect().left,v=view;
  if(!v||px<v.L||px>v.W-v.R)return $('chart').onmouseleave();
  const i=Math.max(0,Math.min(v.days.length-1,Math.round((px-v.L)/(v.W-v.L-v.R)*(v.days.length-1))));
  const vl=$('vl');vl.setAttribute('x1',v.x(i));vl.setAttribute('x2',v.x(i));vl.style.display='';
  const lines=D.rows.map(r=>[r.ccy,D.series[r.ccy][v.from+i]]).filter(a=>a[1]!=null).sort((a,b)=>b[1]-a[1])
    .map(a=>`<span style="color:${D.colors[a[0]]}">■</span> ${a[0]} ${a[1].toFixed(1)}`).join('<br>');
  const tip=$('tip');tip.innerHTML=`<b>${day(v.days[i])}</b><br>${lines}`;tip.style.display='block';
  tip.style.left=(px>v.W/2?px-tip.offsetWidth-14:px+14)+'px';tip.style.top='20px'};
$('chart').onmouseleave=()=>{$('tip').style.display='none';const vl=$('vl');if(vl)vl.style.display='none'};
$('legend').innerHTML=D.rows.map(r=>`<span><i style="background:${D.colors[r.ccy]}"></i>${r.ccy}</span>`).join('');
$('range').onchange=draw;
// the frame grows to fit the page, so nothing scrolls inside it
const fit=()=>{const f=window.frameElement;if(!f)return;const h=($('page').offsetHeight+4)+'px';f.style.height=h;
  if(f.parentElement){f.parentElement.style.height=h;f.parentElement.style.flex='0 0 auto'}};
new ResizeObserver(()=>{draw();fit()}).observe($('page'));table();draw();fit();
</script></body></html>"""

COLORS = {"NZD": "#b22b2b", "CAD": "#1c8a94", "JPY": "#ee6b3b", "CHY": "#f2b01e", "EUR": "#a5aa2a", "AUD": "#6f73e0",
          "USD": "#2b83e6", "GBP": "#0e5c4b", "ZAR": "#2f9e44", "TRY": "#f5a800", "CHF": "#e0e0e0"}
DASH = {c: ("22 3" if i % 2 else "none") for i, c in enumerate(CURRENCIES)}


def main():
    import streamlit as st
    import streamlit.components.v1 as components
    try:
        st.set_page_config(page_title="EF Economic Surprise Index", layout="wide")
    except Exception:
        pass
    st.markdown("<style>.stApp,[data-testid='stAppViewContainer'],[data-testid='stMain']"
                "{background:#000000 !important;color:#ffffff}"
                "[data-testid='stMainBlockContainer']{background:transparent !important;max-width:1500px !important;"
                "width:calc(100% - 3rem) !important;margin:2.5rem auto 2rem auto !important;padding:0 !important}"
                "[data-testid='stVerticalBlock']{gap:16px !important}"
                "[data-testid='stHeader']{height:0 !important;min-height:0 !important;background:transparent !important}"
                "[data-testid='stAppDeployButton'],[data-testid='stMainMenu'],[data-testid='stDecoration']{display:none !important}"
                "[data-testid='stExpandSidebarButton'],[data-testid='stSidebarCollapsedControl']{position:fixed !important;top:8px;left:5px;z-index:1000}"
                ".stElementContainer:has(style){display:none}"
                "iframe{border:0;background:transparent !important;color-scheme:normal}</style>", unsafe_allow_html=True)
    today = date.today()
    demo, days, by_day = compute(today)
    payload = json.dumps({"rows": dashboard_rows(by_day, today), "days": [d.isoformat() for d in days],
                          "series": {c: [by_day[d][c][1] if by_day[d][c] else None for d in days] for c in CURRENCIES},
                          "colors": COLORS, "dash": DASH,
                          "gauge": {"bull": BULL_ABOVE, "strong": STRONG_ABOVE,
                                    "strokes": GAUGE_STROKES, "zones": GAUGE_ZONES}}).replace("</", "<\\/")
    note = "(SYNTHETIC DEMO DATA)" if demo else ""
    components.html(PAGE.replace("__NOTE__", note).replace("__LOADED__", f"{datetime.now():%d %b %Y, %H:%M:%S}")
                    .replace("__PAYLOAD__", payload), height=860, scrolling=False)
    if demo:
        st.warning("No macro data files found (Economic Growth / Inflation Data History / Labour Data History), so this shows synthetic data.")
    try:
        from streamlit_autorefresh import st_autorefresh
        st_autorefresh(interval=AUTO_REFRESH_SECONDS * 1000, key="esi_refresh")
    except ImportError:
        pass


# ---- scores come from the Asset Scorecard (currency_scores.json), shown as a percentage of -12..+12
def compute(today):
    history = {}
    for folder in (HERE, HERE.parent):
        p = folder / "currency_scores.json"
        if p.is_file():
            history = json.loads(p.read_text(encoding="utf-8"))
            break
    days = [today - timedelta(days=91 - i) for i in range(92)]
    by_day, last = {}, {}
    for d in days:
        last = {**last, **history.get(d.isoformat(), {})}
        by_day[d] = {c: ((last[c], max(0.0, min(100.0, (last[c] + 12) / 24 * 100))) if c in last else None)
                     for c in CURRENCIES}
    return False, days, by_day


def dashboard_rows(by_day, today):
    rows = []
    for c in CURRENCIES:
        now, then = by_day[today][c], by_day[today - timedelta(days=DELTA_DAYS)][c]
        if now:
            rows.append({"ccy": c, "score": round(now[1]), "cesi": now[0],
                         "d": None if not then else round(now[1]) - round(then[1])})
    return sorted(rows, key=lambda r: -r["cesi"])


if __name__ in ("__main__", "__page__"):
    main()