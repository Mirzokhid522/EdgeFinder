"""Risk-On / Risk-Off: a Citi-style Global Macro Risk Index (GMRI), 0 = extreme risk-on, 1 = extreme risk-off.

Six equal-weight factors (3 spreads + 3 implied-vol measures), each min-max scaled over its own trailing 252 days:
    S = (X - min252) / (max252 - min252)        GMRI = average of the six S        Signal: 5-day MA of GMRI >= 0.5 -> Risk-Off

Sources (all free; FRED has no EM-sovereign, swap-spread, FX-implied-vol or MOVE series, so four factors are proxies):
    1 EM sovereign spread   FRED BAMLEMCBPIOAS  (ICE BofA EM Corporate Plus OAS, proxy for EMBI)
    2 US corporate spread   FRED BAMLH0A0HYM2   (ICE BofA US High Yield OAS)
    3 Funding stress        FRED SOFR - DTB3    (proxy for the US swap spread, which FRED discontinued)
    4 Equity implied vol    FRED VIXCLS         (VIX, exact)
    5 FX volatility         FRED G10 spot rates (21-day realised vol, proxy for FX implied vol)
    6 Rate volatility       "2 Year Yield History"/yield_2y_usa.json (21-day realised vol of 2Y yield changes, proxy for MOVE)

FRED key: set FRED_API_KEY (environment variable or .streamlit/secrets.toml). Without a key the keyless FRED CSV endpoint is used.
Below the chart, a 4-quadrant panel crosses the regime with the sign of the USD Economic Surprise Index (CESI) from
the surprise engine (economic_surprise_index.py, 3_Currency_Rank.py or 3_Economic_Surprise.py, else any pages/*.py that
contains index_on() and compute()); other currencies are placed by their own CESI sign.

Run:      streamlit run 51_Risk_On_Risk_Off.py
Install:  pip install streamlit requests pandas streamlit-autorefresh
"""
import json
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

TITLE = "Global Macro Risk Index (Risk-On / Risk-Off)"
ABOUT = ("A 0-1 measure of market risk aversion built from credit spreads and implied volatility, modelled on the "
         "Citi GMRI. Below 0.5 on the 5-day average is Risk-On, 0.5 or above is Risk-Off.")
WINDOW = 252                  # trading days for the min-max scaling
VOL_DAYS = 21                 # realised-vol window for the FX and rate-vol proxies
MIN_FACTORS = 4               # a day needs this many factors to produce an index value
HISTORY_START = date(2020, 1, 1)
FETCH_START = "2018-06-01"    # warm-up so the 252-day window is full at HISTORY_START
REFRESH_EVERY = 6 * 3600
YIELD_FOLDER = "2 Year Yield History"
CACHE_FOLDER = "Risk Data History"
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
FX_SERIES = ["DEXUSEU", "DEXJPUS", "DEXUSUK", "DEXCAUS", "DEXSZUS", "DEXUSAL", "DEXUSNZ"]
FRED_IDS = ["BAMLEMCBPIOAS", "BAMLH0A0HYM2", "SOFR", "DTB3", "VIXCLS", *FX_SERIES]
# name -> (display unit, multiplier applied to the stored value for display, source note)
FACTORS = {
    "EM sovereign spread": ("bp", 100, "FRED BAMLEMCBPIOAS (EM corporate OAS proxy)"),
    "US corporate spread": ("bp", 100, "FRED BAMLH0A0HYM2 (US high-yield OAS)"),
    "Funding stress": ("bp", 100, "FRED SOFR minus DTB3 (swap-spread proxy)"),
    "Equity implied vol": ("pts", 1, "FRED VIXCLS (VIX)"),
    "FX volatility": ("%", 1, "FRED G10 spot rates, 21-day realised vol (proxy)"),
    "Rate volatility": ("bp", 1, "2Y yield JSON, 21-day realised vol (proxy for MOVE)"),
}


# ---------------------------------------------------------------- helpers
def here():
    return Path(__file__).resolve().parent


def search_dirs(name):
    h = here()
    return [d.resolve() for d in (h / name, h.parent / name, *h.glob(f"*/{name}"), *h.parent.glob(f"*/{name}")) if d.is_dir()]


def parse_day(lab):
    s = str(lab).strip()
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


def api_key():
    key = os.environ.get("FRED_API_KEY")
    if key:
        return key
    try:
        import streamlit as st
        return st.secrets.get("FRED_API_KEY")
    except Exception:
        return None


# ---------------------------------------------------------------- data: FRED + the 2Y yield file
def fred(series_id):
    """{iso date: value} from the FRED API (key) or the keyless CSV endpoint."""
    key = api_key()
    if key:
        r = requests.get("https://api.stlouisfed.org/fred/series/observations", timeout=30,
                         params={"series_id": series_id, "api_key": key, "file_type": "json", "observation_start": FETCH_START})
        r.raise_for_status()
        return {o["date"]: float(o["value"]) for o in r.json()["observations"] if num(o["value"]) is not None}
    r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": series_id, "cosd": FETCH_START}, timeout=30)
    r.raise_for_status()
    from io import StringIO
    df = pd.read_csv(StringIO(r.text))
    vals = pd.to_numeric(df.iloc[:, 1], errors="coerce")
    return {str(d): float(v) for d, v in zip(df.iloc[:, 0], vals) if pd.notna(v)}


def realised_vol(s, scale=1.0, log=False):
    """Annualised 21-day realised vol of daily changes. log=True for price-like series (returns in %)."""
    s = pd.Series(s)
    s.index = pd.to_datetime(s.index)
    s = s.sort_index()
    ch = np.log(s / s.shift(1)) * 100 if log else s.diff() * scale
    return ch.rolling(VOL_DAYS, min_periods=VOL_DAYS).std() * math.sqrt(252)


def derive_factors(raw):
    """Turns the raw FRED pulls into the factor series {name: {iso: value}} (rate vol comes from the local file)."""
    out = {}
    for name, sid in (("EM sovereign spread", "BAMLEMCBPIOAS"), ("US corporate spread", "BAMLH0A0HYM2"), ("Equity implied vol", "VIXCLS")):
        if sid in raw:
            out[name] = raw[sid]
    if "SOFR" in raw and "DTB3" in raw:
        df = pd.DataFrame({"s": pd.Series(raw["SOFR"]), "b": pd.Series(raw["DTB3"])})
        df.index = pd.to_datetime(df.index)
        gap = (df.sort_index().ffill()["s"] - df.sort_index().ffill()["b"]).dropna()
        out["Funding stress"] = {d.strftime("%Y-%m-%d"): float(v) for d, v in gap.items()}
    vols = [realised_vol(raw[s], log=True) for s in FX_SERIES if s in raw]
    if vols:
        avg = pd.concat(vols, axis=1).mean(axis=1, skipna=True).dropna()
        out["FX volatility"] = {d.strftime("%Y-%m-%d"): float(v) for d, v in avg.items()}
    return out


def flatten(raw):
    """{iso date: yield} from the yield JSON: "match" first, then "sources" by priority (same rules as currency_strength.py)."""
    rows = {}

    def pick(v):
        if isinstance(v, (list, tuple)):
            return num(v[0]) if v else None
        if isinstance(v, dict):
            return num(next((v[k] for k in ("used", "actual", "value", "close") if v.get(k) is not None), None))
        return num(v)

    def ingest(m):
        for lab, v in m.items():
            try:
                d = parse_day(lab)
            except Exception:
                continue
            x = pick(v)
            if x is not None and d not in rows:
                rows[d] = x

    if isinstance(raw.get("match"), dict):
        ingest(raw["match"])
    if isinstance(raw.get("sources"), dict):
        for name in sorted(raw["sources"], key=lambda n: ("tradingview" not in n.lower(), n)):
            if isinstance(raw["sources"][name], dict):
                ingest(raw["sources"][name])
    elif isinstance(raw.get("data"), dict):
        ingest(raw["data"])
    elif isinstance(raw.get("history"), list):
        ingest({str(i.get("date") or i.get("label")): i for i in raw["history"] if isinstance(i, dict)})
    elif not raw.get("match"):
        ingest(raw)
    return {d.isoformat(): v for d, v in rows.items()}


def rate_vol():
    """{iso date: bp/yr} realised vol of daily 2Y yield changes from yield_2y_usa.json, or {}."""
    for d in search_dirs(YIELD_FOLDER):
        p = d / "yield_2y_usa.json"
        if p.is_file():
            try:
                ys = flatten(json.loads(p.read_text(encoding="utf-8-sig")))
            except Exception:
                continue
            if len(ys) > VOL_DAYS + 5:
                v = realised_vol(ys, scale=100.0).dropna()      # yields in %, so x100 = bp
                return {k.strftime("%Y-%m-%d"): float(x) for k, x in v.items()}
    return {}


def load_factors(force=False):
    """(factor series, errors, fetched_at). FRED pulls are cached in <Risk Data History>/gmri_factors.json."""
    folder = (search_dirs(CACHE_FOLDER) or [here().parent / CACHE_FOLDER])[0]
    path = folder / "gmri_factors.json"
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        cached = None
    if cached and not force and time.time() - cached.get("stamp", 0) < REFRESH_EVERY:
        return cached["series"], cached.get("errors", []), cached.get("fetched_at", "")
    errors, raw = [], {}

    def one(sid):
        try:
            return sid, fred(sid), None
        except Exception as exc:
            return sid, None, f"{sid}: {type(exc).__name__}: {exc}"[:140]

    with ThreadPoolExecutor(6) as ex:
        for sid, data, err in ex.map(one, FRED_IDS):
            if data:
                raw[sid] = data
            if err:
                errors.append(err)
    series = derive_factors(raw)
    if not series and cached:                       # offline: keep what we had
        return cached["series"], errors, cached.get("fetched_at", "") + " (stale)"
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"stamp": time.time(), "fetched_at": stamp, "errors": errors, "series": series}), encoding="utf-8")
    except Exception as exc:
        errors.append(f"cache not saved: {exc}"[:140])
    return series, errors, stamp


# ---------------------------------------------------------------- the index
def build(series):
    """Daily table with the six scaled factors, GMRI, its moving averages and the regime."""
    df = pd.DataFrame({k: pd.Series(v) for k, v in series.items() if v})
    df.index = pd.to_datetime(df.index)
    df = df.sort_index().ffill()
    df = df[df.index.dayofweek < 5]
    lo, hi = df.rolling(WINDOW, min_periods=WINDOW // 2).min(), df.rolling(WINDOW, min_periods=WINDOW // 2).max()
    scaled = ((df - lo) / (hi - lo).where(hi > lo)).clip(0, 1)
    out = scaled.copy()
    out["GMRI"] = scaled.mean(axis=1).where(scaled.count(axis=1) >= MIN_FACTORS)
    out = out.dropna(subset=["GMRI"])
    out["MA5"], out["MA20"], out["MA100"] = (out["GMRI"].rolling(n, min_periods=n).mean() for n in (5, 20, 100))
    return out[out.index >= pd.Timestamp(HISTORY_START)], df


def summary(table, raw_df):
    last = table.iloc[-1]
    ma5 = last["MA5"] if pd.notna(last["MA5"]) else last["GMRI"]
    regime = "Risk-Off" if ma5 >= 0.5 else "Risk-On"
    trend = None
    if pd.notna(last["MA20"]) and pd.notna(last["MA100"]):
        trend = "rising" if last["MA20"] > last["MA100"] else "falling"
    factors = []
    for name, (unit, mult, src) in FACTORS.items():
        if name in table.columns and pd.notna(last.get(name)):
            factors.append({"name": name, "score": round(float(last[name]), 3), "unit": unit, "src": src,
                            "raw": round(float(raw_df.loc[table.index[-1], name]) * mult, 1)})
        else:
            factors.append({"name": name, "score": None, "unit": unit, "src": src, "raw": None})
    return {"regime": regime, "ma5": float(ma5), "gmri": float(last["GMRI"]), "trend": trend, "factors": factors,
            "date": table.index[-1].strftime("%b %d, %Y")}


SURPRISE_FILES = ["economic_surprise_index.py", "3_Currency_Rank.py", "3_Economic_Surprise.py"]


def find_surprise_module():
    """(module, note). Looks for the surprise engine by file name, then by scanning pages/ for its functions."""
    import importlib.util
    import sys
    dirs = []
    for d in (here(), here() / "pages", here().parent, here().parent / "pages"):
        if d.is_dir() and d.resolve() not in dirs:
            dirs.append(d.resolve())
    named = [d / n for d in dirs for n in SURPRISE_FILES if (d / n).is_file()]
    scanned = [p for d in dirs for p in sorted(d.glob("*.py")) if p not in named and p.resolve() != Path(__file__).resolve()
               and "def index_on(" in p.read_text(encoding="utf-8", errors="ignore")
               and "def compute(" in p.read_text(encoding="utf-8", errors="ignore")]
    rejected = []
    for p in [*named, *scanned]:
        key = "surprise_engine_" + re.sub(r"\W", "_", p.stem)
        mod = sys.modules.get(key)
        try:
            if mod is None:
                spec = importlib.util.spec_from_file_location(key, p)
                mod = importlib.util.module_from_spec(spec)
                sys.modules[key] = mod
                spec.loader.exec_module(mod)
        except Exception as exc:
            sys.modules.pop(key, None)
            rejected.append(f"{p.name}: {type(exc).__name__}: {exc}"[:110])
            continue
        if hasattr(mod, "compute") and hasattr(mod, "index_on"):
            return mod, p.name
        rejected.append(f"{p.name}: has no compute() / index_on()")
    searched = ", ".join(SURPRISE_FILES)
    return None, f"Surprise engine not found (looked for {searched} and any pages/*.py with index_on and compute)" + (
        "; rejected: " + " | ".join(rejected) if rejected else "") + "."


def surprise_quad():
    """{'ok', 'msg', 'demo', 'usd', 'ccys': [{'ccy', 'cesi'}], 'file'} from the surprise engine."""
    mod, note = find_surprise_module()
    if mod is None:
        return {"ok": False, "msg": note}
    try:
        today = date.today()
        demo, _, by_day = mod.compute(today)
        ccys = [{"ccy": c, "cesi": round(v[0], 1)} for c, v in by_day[today].items() if v]
    except Exception as exc:
        return {"ok": False, "msg": f"Surprise index failed: {type(exc).__name__}: {exc}"[:200]}
    usd = next((x["cesi"] for x in ccys if x["ccy"] == "USD"), None)
    if usd is None:
        return {"ok": False, "msg": "No USD surprise readings in the last 90 days."}
    return {"ok": True, "demo": demo, "usd": usd, "ccys": ccys, "file": note}


# ---------------------------------------------------------------- page
CARD = r"""<!DOCTYPE html><html><head><meta charset="UTF-8">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script><style>
html,body{background:__PAGE_BG__;margin:0;color:#e6e6e8;font-family:Roboto,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif}
.card{background:#2f2e33;padding:24px 32px 22px;position:relative;box-sizing:border-box}
.top{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px}
.ttl{font-size:22px;color:#fff}
.ico{display:inline-block;position:relative;width:18px;height:18px;border-radius:50%;text-align:center;font-size:12px;line-height:18px;font-weight:700;margin-left:10px;color:#232428;vertical-align:middle;cursor:help;outline:none}
.i1{background:#e5a11c}.i2{background:#ef5b66}
.tip{display:none;position:absolute;top:18px;left:-10px;width:430px;padding-top:8px;z-index:60;text-align:left;font-weight:400;font-size:13.5px;line-height:1.55;color:#fff}
.tipbox{background:#242124;border-radius:8px;padding:14px 18px;max-height:420px;overflow:auto;box-shadow:0 8px 24px #0007}
.tipbox p{margin:0 0 10px}.tipbox p:last-child{margin:0}.tipbox .m{font-size:11.5px;color:#b9b7bb}
.ico:hover .tip,.ico:focus .tip{display:block}
.fetchbtn{width:18px;height:18px;border-radius:50%;border:0;padding:0;margin-left:10px;background:#3d3f45;color:#e6e6e8;font-size:13px;line-height:18px;cursor:pointer;vertical-align:middle}
.fetchbtn:hover{background:#0088ff;color:#fff}.fetchbtn.spin{animation:sp 1s linear infinite;background:#0088ff}
@keyframes sp{to{transform:rotate(360deg)}}
.pills{display:flex;gap:12px;flex-wrap:wrap;align-items:stretch}
.pill{background:#4b4951;font-size:13px;padding:10px 14px;border-radius:4px;min-width:110px}
.pill small{display:block;font-size:11px;color:#d1d5db}.pill b{font-size:17px;color:#fff}
.pill.on{background:#0189ff}.pill.off{background:#ef5b66}.pill.on b,.pill.off b{color:#fff}
.pill select{background:#4b4951;color:#fff;border:0;font:700 12px Roboto,sans-serif;cursor:pointer;outline:none}
.src{text-align:right;font-size:10.5px;font-style:italic;color:#8e9099;margin:6px 0 2px}
.lgd{display:flex;gap:26px;margin:12px 0 0 4px;font-size:15px}.lgd span{display:inline-flex;align-items:center;gap:8px}
.lgd i{width:34px;height:3px;display:inline-block}
.chart{position:relative;height:380px;margin-top:6px}
.fac{margin-top:18px;display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:10px 28px}
.fr{font-size:13px}.fr .h{display:flex;justify-content:space-between;margin-bottom:4px;color:#d1d5db}.fr .h b{color:#fff;font-weight:500}
.bar{height:10px;background:#45444b;border-radius:2px;position:relative}.bar i{position:absolute;left:0;top:0;bottom:0;border-radius:2px}
.bar u{position:absolute;left:50%;top:-3px;bottom:-3px;width:1px;background:#ffffff80}
.qt{margin:26px 0 8px;font-size:17px;color:#fff}.qs{font-size:12px;color:#9ca3af;margin-bottom:10px}
.qg{display:grid;grid-template-columns:110px 1fr 1fr;gap:6px;font-size:13px}
.qh{text-align:center;color:#d1d5db;padding:6px 0;font-weight:600}.qr{display:flex;align-items:center;color:#d1d5db;font-weight:600}
.qc{background:#3a393f;border:2px solid transparent;border-radius:6px;padding:10px 12px;min-height:92px}
.qc b{display:block;color:#fff;margin-bottom:4px}.qc p{margin:0 0 8px;color:#c9c9ce;font-size:12.5px;line-height:1.45}
.qc.act.on{border-color:#0189ff;background:#243a52}.qc.act.off{border-color:#ef5b66;background:#4a2c31}
.chip{display:inline-block;background:#4b4951;color:#fff;border-radius:10px;padding:2px 9px;margin:0 5px 4px 0;font-size:12px}
.qn{background:#3a393f;border-radius:6px;padding:12px;color:#d1d5db;font-size:13px}
</style></head><body><div class="card">
<div class="top"><div><span class="ttl">__TITLE__</span><span class="ico i1" tabindex="0">i<div class="tip"><div class="tipbox" id="t1"></div></div></span><span class="ico i2" tabindex="0">?<div class="tip"><div class="tipbox" id="t2"></div></div></span><button type="button" class="fetchbtn" id="fb" title="Fetch the latest data from FRED">&#8635;</button></div>
<div class="pills"><div class="pill" id="pr"><small>Regime (5D MA vs 0.5)</small><b id="rg"></b></div><div class="pill"><small>GMRI</small><b id="gm"></b></div><div class="pill"><small>5-day MA</small><b id="m5"></b></div>
<div class="pill"><small>Range:</small><select id="rng"><option value="63">3 months</option><option value="126">6 months</option><option value="252" selected>1 year</option><option value="756">3 years</option><option value="0">All since 2020</option></select></div></div></div>
<div class="src" id="src"></div>
<div class="lgd"><span><i style="background:#0189ff"></i>GMRI</span><span><i style="background:#ef5b66"></i>5-day MA</span><span><i style="background:#fff;height:0;border-top:2px dashed #fff"></i>0.5 threshold</span></div>
<div class="chart"><canvas id="c"></canvas></div>
<div class="fac" id="fac"></div>
<div class="qt">Surprise &times; Risk-On / Risk-Off</div><div id="quad"></div></div>
<script>
const D=__PAYLOAD__,$=id=>document.getElementById(id),esc=x=>String(x==null?'':x).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const MON="Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(' '),N=D.labels.length;
const dl=iso=>{const p=iso.split('-');return MON[+p[1]-1]+' '+(+p[2])+', '+p[0]};
$('rg').textContent=D.regime;$('pr').className='pill '+(D.regime=='Risk-On'?'on':'off');
$('gm').textContent=D.gmri.toFixed(2);$('m5').textContent=D.ma5.toFixed(2);
$('src').textContent='As of '+D.date+' | data refreshed '+(D.fetchedAt||'n/a');
$('t1').innerHTML='<p>'+esc(D.about)+'</p>'+D.factors.map(f=>'<p><b>'+esc(f.name)+'</b><br><span class="m">'+esc(f.src)+(f.score==null?' &mdash; NOT AVAILABLE, left out of the average':'')+'</span></p>').join('')+(D.errors.length?'<p class="m">Fetch problems: '+esc(D.errors.join(' | '))+'</p>':'');
$('t2').innerHTML='<p>The index is the average of the six factors, each scaled 0-1 against its own last year (0 = calmest it has been, 1 = most stressed). Higher means more risk aversion.</p><p>Regime rule: the 5-day average of the index below 0.50 is <b>Risk-On</b>, 0.50 or above is <b>Risk-Off</b>.</p><p>'+esc(D.sentence)+'</p>';
const ds=[{label:'GMRI',data:[],borderColor:'#0189ff',borderWidth:2,pointRadius:0,tension:0,order:2},
 {label:'5-day MA',data:[],borderColor:'#ef5b66',borderWidth:2,pointRadius:0,tension:0,order:1},
 {label:'0.5',data:[],borderColor:'#fff',borderWidth:1,borderDash:[6,4],pointRadius:0,order:0}];
const ch=new Chart($('c'),{type:'line',data:{labels:[],datasets:ds},options:{responsive:true,maintainAspectRatio:false,animation:false,interaction:{mode:'index',intersect:false},
 scales:{x:{grid:{display:false},border:{color:'#9a9aa0'},ticks:{color:'#e6e6e8',autoSkip:true,maxTicksLimit:12,maxRotation:0,callback:function(v){const p=this.getLabelForValue(v).split('-');return MON[+p[1]-1]+" '"+p[0].slice(2)}}},
 y:{min:0,max:1,grid:{color:'#ffffff14'},border:{display:false},ticks:{color:'#e6e6e8',stepSize:.25}}},
 plugins:{legend:{display:false},tooltip:{backgroundColor:'#fff',titleColor:'#333',bodyColor:'#333',borderColor:'#d0d0d0',borderWidth:1,padding:10,
  filter:i=>i.dataset.label!='0.5'&&i.raw!=null,callbacks:{title:i=>dl(i[0].label),label:c=>c.dataset.label+': '+Number(c.raw).toFixed(3)}}}}});
function apply(){const n=+$('rng').value,s=n?Math.max(0,N-n):0;
 ch.data.labels=D.labels.slice(s);ds[0].data=D.gmri_s.slice(s);ds[1].data=D.ma5_s.slice(s);ds[2].data=D.labels.slice(s).map(()=>0.5);ch.update('none');}
$('rng').onchange=apply;apply();
$('fac').innerHTML=D.factors.map(f=>{const sc=f.score;return '<div class="fr"><div class="h"><span>'+esc(f.name)+'</span><b>'+(sc==null?'n/a':sc.toFixed(2)+' &nbsp;('+f.raw+' '+f.unit+')')+'</b></div><div class="bar">'+(sc==null?'':'<i style="width:'+(sc*100)+'%;background:'+(sc>=.5?'#ef5b66':'#0189ff')+'"></i>')+'<u></u></div></div>'}).join('');
function quad(){const Q=D.quad,q=$('quad');
 if(!Q.ok){q.innerHTML='<div class="qn">'+esc(Q.msg)+'</div>';return}
 const T={'pos-on':['Goldilocks / Reflation','Data is beating expectations and markets are rewarding risk.'],
  'pos-off':['Hawkish / Good-news-is-bad-news','Strong data is fuelling rate-hike fears or tightening liquidity.'],
  'neg-on':['Liquidity / Bad-news-is-good-news','Weak data is ignored or cheered on expected central bank cuts.'],
  'neg-off':['Stagflation / Recession','Data is missing expectations and markets are actively de-risking.']};
 const row=Q.usd>0?'pos':'neg',col=D.regime=='Risk-On'?'on':'off';
 const cell=(r,c)=>{const act=r==row&&c==col,t=T[r+'-'+c];
  const chips=c==col?Q.ccys.filter(x=>(x.cesi>0)==(r=='pos')).sort((a,b)=>b.cesi-a.cesi).map(x=>'<span class="chip">'+x.ccy+' '+(x.cesi>0?'+':'')+x.cesi+'</span>').join(''):'';
  return '<div class="qc'+(act?' act '+c:'')+'"><b>'+t[0]+'</b><p>'+t[1]+'</p>'+chips+'</div>'};
 q.innerHTML='<div class="qs">USD surprise index (CESI) <b>'+(Q.usd>0?'+':'')+Q.usd+'</b> with the market in <b>'+D.regime+'</b>: '+esc(T[row+'-'+col][0])+'. Chips show each currency by the sign of its own surprise index. <span style="color:#8e9099">Source: '+esc(Q.file)+'</span>'+(Q.demo?' <b>(surprise index is on synthetic demo data)</b>':'')+'</div>'
  +'<div class="qg"><div></div><div class="qh">Risk-On (GMRI MA5 &lt; 0.5)</div><div class="qh">Risk-Off (GMRI MA5 &ge; 0.5)</div>'
  +'<div class="qr">Positive surprises (&gt; 0)</div>'+cell('pos','on')+cell('pos','off')
  +'<div class="qr">Negative surprises (&lt; 0)</div>'+cell('neg','on')+cell('neg','off')+'</div>'}
quad();
const pb=k=>window.parent.document.querySelector('.st-key-'+k+' button');
$('fb').onclick=()=>{const b=pb('gmri_refresh');if(b){$('fb').classList.add('spin');b.click();}};
</script></body></html>"""
PAGE_BG = "#101010"


def main():
    import streamlit as st
    try:
        from streamlit_autorefresh import st_autorefresh
    except ImportError:
        st_autorefresh = None
    try:
        st.set_page_config(page_title="Risk-On / Risk-Off", layout="wide")
    except Exception:
        pass
    st.markdown(f"""<style>html,body,.stApp,[data-testid='stHeader'],[data-testid='stMain'],.block-container,
    [data-testid='stAppViewContainer']{{background:{PAGE_BG} !important}}
    [data-testid='stElementContainer'],[data-testid='stVerticalBlock']{{background:transparent !important}}
    iframe{{border:0 !important;color-scheme:dark}}[class*='st-key-gmri_refresh']{{display:none !important}}</style>""", unsafe_allow_html=True)

    force = st.button("refresh", key="gmri_refresh")
    with st.spinner("Loading FRED data..." if force else "Loading..."):
        series, errors, fetched = load_factors(force)
        local = rate_vol()
        if local:
            series["Rate volatility"] = local
        else:
            errors = [*errors, f"Rate volatility: no usable yield_2y_usa.json in '{YIELD_FOLDER}'"]
    if not series:
        st.error("No data could be loaded. Check your internet connection and the FRED_API_KEY. " + " | ".join(errors))
        return
    table, raw_df = build(series)
    if table.empty:
        st.error("Not enough history to compute the index yet.")
        return
    s = summary(table, raw_df)
    top = max(s["factors"], key=lambda f: -1 if f["score"] is None else f["score"])
    low = min((f for f in s["factors"] if f["score"] is not None), key=lambda f: f["score"])
    sentence = (f"On {s['date']} the index was {s['gmri']:.2f} and its 5-day average {s['ma5']:.2f}, so markets are {s['regime']}. "
                f"The most stressed factor is {top['name']} ({top['score']:.2f}); the calmest is {low['name']} ({low['score']:.2f})."
                + (f" The 20-day average is {'above' if s['trend'] == 'rising' else 'below'} the 100-day, i.e. risk aversion is {s['trend']}." if s["trend"] else ""))
    payload = {"title": TITLE, "about": ABOUT, "labels": [d.strftime("%Y-%m-%d") for d in table.index],
               "gmri_s": [round(v, 4) for v in table["GMRI"]], "ma5_s": [None if pd.isna(v) else round(v, 4) for v in table["MA5"]],
               "regime": s["regime"], "gmri": s["gmri"], "ma5": s["ma5"], "date": s["date"], "factors": s["factors"],
               "errors": errors, "fetchedAt": fetched, "sentence": sentence,
               "quad": st.cache_data(ttl=300)(surprise_quad)()}
    st.components.v1.html(CARD.replace("__PAGE_BG__", PAGE_BG).replace("__TITLE__", TITLE)
                          .replace("__PAYLOAD__", json.dumps(payload).replace("</", "<\\/")), height=1180, scrolling=False)
    if st_autorefresh is not None and not force:
        st_autorefresh(interval=300 * 1000, key="gmri_autorefresh")


if __name__ in ("__main__", "risk_page"):
    main()