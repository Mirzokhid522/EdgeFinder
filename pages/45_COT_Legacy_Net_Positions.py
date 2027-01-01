from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime
import json
import os
import time

import pandas as pd
import requests
import streamlit as st

st.set_page_config(
    page_title="COT Legacy Net Position",
    layout="wide",
)

PANEL_GREY = "#101010"
PAGE_BG = "#101010"
CACHE_TTL = 900

st.markdown(
    """
<style>
.stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {
    background-color: __PAGE__ !important;
    color: #ffffff;
}
[data-testid="stHeader"] { background-color: transparent !important; }
[data-testid="stMainBlockContainer"] {
    background-color: transparent !important;
    max-width: 1500px;
    width: calc(100% - 3rem);
    margin: 2.5rem auto 2rem auto;
    padding: 0 !important;
}
iframe { background: transparent !important; color-scheme: normal; }
[data-testid="stVerticalBlock"] { gap: 16px !important; }
[data-testid="stColumn"] { padding: 0 !important; }
</style>
""".replace("__PANEL__", PANEL_GREY).replace("__PAGE__", PAGE_BG),
    unsafe_allow_html=True,
)

# ----------------------------------------------------------------------------
# CFTC API Configuration
# ----------------------------------------------------------------------------
API_TOKEN = os.getenv("COT_API_TOKEN", "")

LEGACY_ID = "6dca-aqww"  # Legacy - Futures Only
SODA_URL = "https://publicreporting.cftc.gov/resource/{dataset}.json"
V3_URL = "https://publicreporting.cftc.gov/api/v3/views/{dataset}/query.json"

CHARTJS_URLS = [
    "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js",
    "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js",
]

ASSET_CONFIGS = {
    # --- Stock Indices ---
    "SP500": {"code": "13874A", "name": "E-MINI S&P 500", "group": "Indices"},
    "NASDAQ": {"code": "209742", "name": "NASDAQ-100 E-MINI", "group": "Indices"},
    "DOW": {"code": "124603", "name": "DOW JONES E-MINI ($5)", "group": "Indices"},
    "RUSSELL": {"code": "239742", "name": "E-MINI RUSSELL 2000", "group": "Indices"},
    "VIX": {"code": "1170E1", "name": "CBOE VIX FUTURES", "group": "Indices"},
    # --- Metals ---
    "GOLD": {"code": "088691", "name": "GOLD - COMEX", "group": "Metals"},
    "SILVER": {"code": "084691", "name": "SILVER - COMEX", "group": "Metals"},
    "COPPER": {"code": "085692", "name": "COPPER - COMEX", "group": "Metals"},
    "PLATINUM": {"code": "076651", "name": "PLATINUM - NYMEX", "group": "Metals"},
    "PALLADIUM": {"code": "075651", "name": "PALLADIUM - NYMEX", "group": "Metals"},
    # --- Energies ---
    "CRUDE_OIL": {"code": "067651", "name": "WTI CRUDE OIL - NYMEX", "group": "Energies"},
    "NAT_GAS": {"code": "023651", "name": "NATURAL GAS - NYMEX", "group": "Energies"},
    # --- Agriculture & Softs ---
    "CORN": {"code": "002602", "name": "CORN - CBOT", "group": "Commodities"},
    "SOYBEANS": {"code": "005602", "name": "SOYBEANS - CBOT", "group": "Commodities"},
    "WHEAT": {"code": "001602", "name": "WHEAT SRW - CBOT", "group": "Commodities"},
    "COFFEE": {"code": "083731", "name": "COFFEE C - ICE", "group": "Commodities"},
    "COCOA": {"code": "073732", "name": "COCOA - ICE", "group": "Commodities"},
    "SUGAR": {"code": "080732", "name": "SUGAR NO. 11 - ICE", "group": "Commodities"},
    # --- Currencies ---
    "USD": {"code": "098662", "name": "USD INDEX - ICE", "group": "Currencies"},
    "EUR": {"code": "099741", "name": "EURO FX - CME", "group": "Currencies"},
    "GBP": {"code": "096742", "name": "BRITISH POUND - CME", "group": "Currencies"},
    "JPY": {"code": "097741", "name": "JAPANESE YEN - CME", "group": "Currencies"},
    "AUD": {"code": "232741", "name": "AUSTRALIAN DOLLAR - CME", "group": "Currencies"},
    "CAD": {"code": "090741", "name": "CANADIAN DOLLAR - CME", "group": "Currencies"},
    "CHF": {"code": "092741", "name": "SWISS FRANC - CME", "group": "Currencies"},
    "NZD": {"code": "112741", "name": "NEW ZEALAND DOLLAR - CME", "group": "Currencies"},
}


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def num(v):
  """Any value -> finite float (None / '' / NaN / garbage -> 0.0)."""
  try:
    x = float(v)
  except (TypeError, ValueError):
    return 0.0
  if x != x or x in (float("inf"), float("-inf")):
    return 0.0
  return x


def to_df(rows):
  """API rows -> DataFrame sorted oldest first, lower-case columns, 'date' column."""
  df = pd.DataFrame(rows)
  df.columns = [str(c).lower() for c in df.columns]
  date_col = next((c for c in df.columns if "report_date" in c), None)
  if date_col is None:
    raise RuntimeError("no report date column in the CFTC response")
  df["date"] = df[date_col].astype(str).str[:10]
  return (
      df.sort_values("date")
      .drop_duplicates(subset=["date"])
      .reset_index(drop=True)
  )


def series(df, name):
  """Numeric column (missing / bad values -> 0)."""
  if name in df.columns:
    return pd.to_numeric(df[name], errors="coerce").fillna(0.0)
  return pd.Series([0.0] * len(df), index=df.index)


def clean_int(values):
  return [int(round(num(v))) for v in values]


def format_short_date(iso_str):
  """YYYY-MM-DD -> M/D/YY."""
  try:
    dt = datetime.strptime(str(iso_str)[:10], "%Y-%m-%d")
    return f"{dt.month}/{dt.day}/{str(dt.year)[2:]}"
  except Exception:
    return str(iso_str)


# ----------------------------------------------------------------------------
# Data access (a failed fetch RAISES, so Streamlit never caches an empty result)
# ----------------------------------------------------------------------------
def fetch_rows(dataset, code, limit):
  """Latest `limit` weekly rows (newest first) for one contract market code."""
  problems = []
  headers = {"Accept": "application/json"}
  if API_TOKEN:
    headers["X-App-Token"] = API_TOKEN

  params = {
      "$where": f"cftc_contract_market_code='{code}'",
      "$order": "report_date_as_yyyy_mm_dd DESC",
      "$limit": limit,
  }
  for attempt in range(3):
    try:
      res = requests.get(
          SODA_URL.format(dataset=dataset),
          headers=headers,
          params=params,
          timeout=45,
      )
      if res.status_code == 200:
        data = res.json()
        if isinstance(data, list) and data:
          return data
        problems.append(f"SODA2 returned no rows for code {code}")
        break
      problems.append(f"SODA2 HTTP {res.status_code}: {res.text[:120]}")
      if res.status_code in (400, 401, 403, 404):
        break
    except (requests.RequestException, ValueError) as e:
      problems.append(f"SODA2 {type(e).__name__}: {e}")
    time.sleep(2**attempt)

  try:
    v3_headers = dict(headers)
    v3_headers["Content-Type"] = "application/json"
    payload = {
        "query": (
            "SELECT * WHERE `cftc_contract_market_code` = '"
            + code
            + "' ORDER BY `report_date_as_yyyy_mm_dd` DESC"
        ),
        "page": {"pageNumber": 1, "pageSize": limit},
        "includeSynthetic": False,
    }
    res = requests.post(
        V3_URL.format(dataset=dataset),
        headers=v3_headers,
        json=payload,
        timeout=45,
    )
    if res.status_code == 200:
      data = res.json()
      if isinstance(data, dict):
        data = data.get("data") or data.get("rows") or []
      if isinstance(data, list) and data and isinstance(data[0], dict):
        return data
      problems.append("v3 returned no usable rows")
    else:
      problems.append(f"v3 HTTP {res.status_code}: {res.text[:120]}")
  except (requests.RequestException, ValueError) as e:
    problems.append(f"v3 {type(e).__name__}: {e}")

  raise RuntimeError(" | ".join(problems))


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def load_legacy_all():
  """160 weekly Legacy rows (~3Y) for every configured asset, fetched in parallel."""
  results, errors = {}, {}
  with ThreadPoolExecutor(max_workers=8) as ex:
    futures = {
        ex.submit(fetch_rows, LEGACY_ID, conf["code"], 160): sym
        for sym, conf in ASSET_CONFIGS.items()
    }
    for fut in as_completed(futures):
      sym = futures[fut]
      try:
        results[sym] = fut.result()
      except Exception as e:
        errors[sym] = str(e)
  if not results:
    raise RuntimeError("; ".join(f"{s}: {m}" for s, m in errors.items()))
  return results, errors, time.time()


def build_legacy_net_payload(legacy_rows):
  """Build historical net position series (Non-Comm, Commercial, Non-Reportable)."""
  empty_s = {
      "labels": [],
      "full_dates": [],
      "noncomm": [],
      "comm": [],
      "nonrept": [],
  }
  if not legacy_rows:
    return {
        "all": empty_s,
        "52w": empty_s,
        "latest": {"noncomm": 0, "comm": 0, "nonrept": 0},
    }

  df = to_df(legacy_rows)
  net_noncomm = series(df, "noncomm_positions_long_all") - series(
      df, "noncomm_positions_short_all"
  )
  net_comm = series(df, "comm_positions_long_all") - series(
      df, "comm_positions_short_all"
  )
  net_nonrept = series(df, "nonrept_positions_long_all") - series(
      df, "nonrept_positions_short_all"
  )

  def _pack(start_idx):
    sub_dates = df["date"].iloc[start_idx:].astype(str).tolist()
    return {
        "labels": [format_short_date(d) for d in sub_dates],
        "full_dates": sub_dates,
        "noncomm": clean_int(net_noncomm.iloc[start_idx:]),
        "comm": clean_int(net_comm.iloc[start_idx:]),
        "nonrept": clean_int(net_nonrept.iloc[start_idx:]),
    }

  start_3y = max(0, len(df) - 156)
  start_52w = max(0, len(df) - 52)

  return {
      "all": _pack(start_3y),
      "52w": _pack(start_52w),
      "latest": {
          "noncomm": int(round(num(net_noncomm.iloc[-1]))),
          "comm": int(round(num(net_comm.iloc[-1]))),
          "nonrept": int(round(num(net_nonrept.iloc[-1]))),
      },
  }


# ----------------------------------------------------------------------------
# Loading indicator: four coloured dots over "LOADING...", on the page's black background
# ----------------------------------------------------------------------------
LOADER_HTML = """
<style>
.cot-loader{position:fixed;inset:0;z-index:99999;display:flex;align-items:center;justify-content:center;
  pointer-events:none;background:#101010}
.cot-loader .card{background:transparent;padding:14px 22px 12px 22px;text-align:center}
.cot-loader .dots{display:flex;justify-content:center;gap:9px;margin-bottom:9px}
.cot-loader .dots i{width:10px;height:10px;border-radius:50%;display:block;
  animation:cotbounce 1.1s ease-in-out infinite}
.cot-loader .dots i:nth-child(1){background:#ee5f56}
.cot-loader .dots i:nth-child(2){background:#fdc460;animation-delay:.12s}
.cot-loader .dots i:nth-child(3){background:#1fbba6;animation-delay:.24s}
.cot-loader .dots i:nth-child(4){background:#5f86ad;animation-delay:.36s}
.cot-loader span{display:block;color:#d1d5db;font:400 10.5px Roboto,"Segoe UI",sans-serif;letter-spacing:4px;
  padding-left:4px}
@keyframes cotbounce{0%,60%,100%{transform:translateY(0);opacity:1}30%{transform:translateY(-6px);opacity:.75}}
</style>
<div class="cot-loader"><div class="card"><div class="dots"><i></i><i></i><i></i><i></i></div>
<span>LOADING...</span></div></div>
"""


@contextmanager
def loading():
  """Show the dots loader while the block runs, then remove it."""
  holder = st.empty()
  holder.markdown(LOADER_HTML, unsafe_allow_html=True)
  try:
    yield
  finally:
    holder.empty()


# ----------------------------------------------------------------------------
# Load data & render standalone COT Legacy Net Position panel
# ----------------------------------------------------------------------------
legacy_all, legacy_errors, loaded_at = {}, {}, time.time()
with loading():
  try:
    legacy_all, legacy_errors, loaded_at = load_legacy_all()
  except Exception as e:
    st.error(f"Could not load CFTC Legacy data: {e}")

if legacy_errors:
  with st.expander(f"Data issues ({len(legacy_errors)})", expanded=False):
    for sym, msg in sorted(legacy_errors.items()):
      st.write(f"{sym}: {msg}")

available_symbols = list(ASSET_CONFIGS.keys())
default_symbol = "JPY" if "JPY" in legacy_all else available_symbols[0]

by_symbol = {}
for sym in available_symbols:
  rows = legacy_all.get(sym, [])
  latest_report = (
      max(str(r.get("report_date_as_yyyy_mm_dd", ""))[:10] for r in rows)
      if rows
      else "N/A"
  )
  by_symbol[sym] = {
      "symbol": sym,
      "name": ASSET_CONFIGS[sym]["name"],
      "group": ASSET_CONFIGS[sym]["group"],
      "code": ASSET_CONFIGS[sym]["code"],
      "latest_report": latest_report,
      "series": build_legacy_net_payload(rows),
  }

payload_json = json.dumps(
    {
        "default_symbol": default_symbol,
        "symbols": available_symbols,
        "by_symbol": by_symbol,
        "loaded_at_ms": int(loaded_at * 1000),
    },
    allow_nan=False,
).replace("</", "<\\/")

legacy_net_html = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    background: transparent !important;
    color: #f3f4f6;
    font-family: Roboto, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  }
  .panel {
    background: __PANEL__;
    border-radius: 8px;
    padding: 14px 18px 18px 18px;
    border: 1px solid #1e1e24;
  }

  /* Top bar */
  .top-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
    padding-bottom: 10px;
    border-bottom: 1px solid #222229;
  }
  .page-title {
    font-size: 20px;
    font-weight: 700;
    color: #ffffff;
    letter-spacing: 0.2px;
    white-space: nowrap;
  }
  .meta-group {
    display: flex;
    align-items: center;
    gap: 32px;
    flex-wrap: wrap;
  }
  .meta-box {
    text-align: center;
    line-height: 1.25;
  }
  .meta-lbl {
    font-size: 11.5px;
    font-weight: 600;
    color: #d1d5db;
  }
  .meta-val {
    font-size: 11px;
    color: #9ca3af;
    font-variant-numeric: tabular-nums;
  }
  .actions-group {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .action-btn {
    background: #222228;
    color: #e5e7eb;
    border: 1px solid #35353f;
    border-radius: 4px;
    height: 30px;
    padding: 0 11px;
    font-size: 11.5px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }
  .action-btn:hover {
    background: #2f2f38;
    color: #ffffff;
  }
  .action-btn.active {
    background: #22375c;
    border-color: #3b82f6;
    color: #ffffff;
  }
  .symbol-wrap {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: #222228;
    border: 1px solid #35353f;
    border-radius: 4px;
    height: 30px;
    padding: 0 8px;
    font-size: 11.5px;
    color: #d1d5db;
  }
  .symbol-wrap select {
    background: transparent;
    color: #ffffff;
    border: none;
    outline: none;
    font-size: 11.5px;
    font-weight: 600;
    cursor: pointer;
    max-width: 245px;
  }
  .symbol-wrap select option,
  .symbol-wrap select optgroup {
    background: #101010;
    color: #ffffff;
  }

  /* Sub-bar: Legend & latest net badges */
  .sub-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
    padding: 10px 4px 6px 4px;
    font-size: 12px;
  }
  .legend-row {
    display: flex;
    align-items: center;
    gap: 18px;
    flex-wrap: wrap;
    color: #f3f4f6;
  }
  .legend-btn {
    background: transparent;
    border: 1px solid #2b2b34;
    border-radius: 4px;
    color: #e5e7eb;
    font-size: 11.5px;
    padding: 3px 8px;
    display: inline-flex;
    align-items: center;
    gap: 7px;
    cursor: pointer;
  }
  .legend-btn.off {
    opacity: 0.4;
  }
  .dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    display: inline-block;
  }
  .right-status {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    font-size: 11px;
    color: #9ca3af;
    font-variant-numeric: tabular-nums;
  }
  .badge-pill {
    background: #1a1a20;
    border: 1px solid #2b2b34;
    border-radius: 4px;
    padding: 3px 8px;
    color: #e5e7eb;
  }

  /* Help banner */
  .info-banner {
    display: none;
    background: #101010;
    border-left: 3px solid #2563eb;
    color: #d1d5db;
    font-size: 11.5px;
    padding: 8px 12px;
    margin: 6px 0 8px 0;
    border-radius: 0 4px 4px 0;
  }

  /* Chart area */
  .chart-wrap {
    position: relative;
    height: 365px;
    width: 100%;
    padding-top: 4px;
  }
</style>
</head>
<body>
<div class="panel">
  <div class="top-bar">
    <div class="page-title">COT Legacy Net Position</div>

    <div class="meta-group">
      <div class="meta-box">
        <div class="meta-lbl">Last Update</div>
        <div class="meta-val" id="lastUpdateVal">--</div>
      </div>
      <div class="meta-box">
        <div class="meta-lbl">Update interval</div>
        <div class="meta-val">Weekly, CFTC 15m cache</div>
      </div>
    </div>

    <div class="actions-group">
      <button class="action-btn" id="helpBtn" type="button" onclick="toggleHelp()">Help</button>
      <button class="action-btn" id="rangeBtn" type="button" onclick="toggleRange()">Window: 3Y</button>
      <label class="symbol-wrap" for="symbolSelect">
        <span>Symbol:</span>
        <select id="symbolSelect" onchange="onSymbolChange(this.value)"></select>
      </label>
    </div>
  </div>

  <div class="info-banner" id="infoBanner">
    Plots weekly <strong>Net Positions</strong> (<code>Long - Short</code> contracts) from CFTC Legacy Futures-Only (<code>6dca-aqww</code>)
    for <strong>Non-Commercials</strong> (large speculators), <strong>Commercials</strong> (hedgers), and <strong>Non-Reportables</strong> (small traders).
    Click any legend pill to toggle that series on/off.
  </div>

  <div class="sub-bar">
    <div class="legend-row">
      <button class="legend-btn" id="legNoncomm" type="button" onclick="toggleSeries('noncomm')">
        <span class="dot" style="background:#3b82f6;"></span>Non-Commercial Net
      </button>
      <button class="legend-btn" id="legComm" type="button" onclick="toggleSeries('comm')">
        <span class="dot" style="background:#ef4444;"></span>Commercial Net
      </button>
      <button class="legend-btn" id="legNonrept" type="button" onclick="toggleSeries('nonrept')">
        <span class="dot" style="background:#f59e0b;"></span>Non-Reportable Net
      </button>
    </div>
    <div class="right-status">
      <span class="badge-pill" id="latestNoncomm">Non-Comm: --</span>
      <span class="badge-pill" id="latestComm">Comm: --</span>
      <span id="contractMeta">--</span>
    </div>
  </div>

  <div class="chart-wrap">
    <canvas id="legacyNetCanvas"></canvas>
  </div>
</div>

<script>
const CFG = __PAYLOAD__;
const CHART_URLS = __CHARTJS_URLS__;

let currentSymbol = CFG.default_symbol;
let rangeMode = "all"; // "all" (3Y) or "52w" (1Y)
let visible = { noncomm: true, comm: true, nonrept: true };
let netChart = null;

function loadScript(urls, idx = 0) {
  return new Promise((resolve, reject) => {
    if (window.Chart) return resolve();
    if (idx >= urls.length) return reject(new Error("Chart.js failed to load"));
    const s = document.createElement("script");
    s.src = urls[idx];
    s.onload = () => resolve();
    s.onerror = () => loadScript(urls, idx + 1).then(resolve).catch(reject);
    document.head.appendChild(s);
  });
}

function fmtSigned(n) {
  const v = Number(n || 0);
  return (v > 0 ? "+" : "") + v.toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function fmtAxis(v) {
  const abs = Math.abs(v);
  if (abs >= 1000000) return (v / 1000000).toFixed(1).replace(/\.0$/, "") + "M";
  if (abs >= 1000) return Math.round(v / 1000) + "K";
  return v;
}

const zeroLinePlugin = {
  id: "zeroBaseline",
  beforeDatasetsDraw(chart) {
    const yScale = chart.scales.y;
    const area = chart.chartArea;
    if (!yScale || !area) return;
    const y0 = yScale.getPixelForValue(0);
    if (y0 < area.top || y0 > area.bottom) return;
    const ctx = chart.ctx;
    ctx.save();
    ctx.beginPath();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "rgba(255, 255, 255, 0.25)";
    ctx.lineWidth = 1;
    ctx.moveTo(area.left, y0);
    ctx.lineTo(area.right, y0);
    ctx.stroke();
    ctx.restore();
  }
};

function initControls() {
  const lu = document.getElementById("lastUpdateVal");
  const dt = new Date(CFG.loaded_at_ms || Date.now());
  lu.textContent = dt.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit"
  });

  const sel = document.getElementById("symbolSelect");
  const groups = {};
  (CFG.symbols || []).forEach(sym => {
    const info = CFG.by_symbol[sym] || { symbol: sym, name: sym, group: "Markets" };
    const g = info.group || "Markets";
    if (!groups[g]) groups[g] = [];
    groups[g].push(info);
  });

  sel.innerHTML = Object.entries(groups).map(([grp, items]) => {
    const opts = items.map(it =>
      `<option value="${it.symbol}" ${it.symbol === currentSymbol ? "selected" : ""}>${it.symbol} — ${it.name}</option>`
    ).join("");
    return `<optgroup label="${grp}">${opts}</optgroup>`;
  }).join("");
}

function syncLegendButtons() {
  document.getElementById("legNoncomm").classList.toggle("off", !visible.noncomm);
  document.getElementById("legComm").classList.toggle("off", !visible.comm);
  document.getElementById("legNonrept").classList.toggle("off", !visible.nonrept);
}

function renderChart() {
  syncLegendButtons();
  const symObj = CFG.by_symbol[currentSymbol] || {};
  const ser = (symObj.series && symObj.series[rangeMode]) || {
    labels: [], full_dates: [], noncomm: [], comm: [], nonrept: []
  };
  const latest = symObj.series?.latest || { noncomm: 0, comm: 0, nonrept: 0 };

  document.getElementById("latestNoncomm").textContent = `Non-Comm: ${fmtSigned(latest.noncomm)}`;
  document.getElementById("latestComm").textContent = `Comm: ${fmtSigned(latest.comm)}`;
  document.getElementById("contractMeta").textContent =
    `${symObj.name || currentSymbol} · CFTC #${symObj.code || "--"} · Latest: ${symObj.latest_report || "--"}`;

  if (netChart) {
    netChart.destroy();
    netChart = null;
  }

  const datasets = [];
  if (visible.noncomm) {
    datasets.push({
      label: "Non-Commercial Net",
      data: ser.noncomm || [],
      borderColor: "#3b82f6",
      backgroundColor: "#3b82f6",
      borderWidth: 2,
      pointRadius: 2,
      pointHoverRadius: 4,
      tension: 0.1
    });
  }
  if (visible.comm) {
    datasets.push({
      label: "Commercial Net",
      data: ser.comm || [],
      borderColor: "#ef4444",
      backgroundColor: "#ef4444",
      borderWidth: 2,
      pointRadius: 2,
      pointHoverRadius: 4,
      tension: 0.1
    });
  }
  if (visible.nonrept) {
    datasets.push({
      label: "Non-Reportable Net",
      data: ser.nonrept || [],
      borderColor: "#f59e0b",
      backgroundColor: "#f59e0b",
      borderWidth: 2,
      pointRadius: 2,
      pointHoverRadius: 4,
      tension: 0.1
    });
  }

  const ctx = document.getElementById("legacyNetCanvas").getContext("2d");
  netChart = new Chart(ctx, {
    type: "line",
    data: {
      labels: ser.labels || [],
      datasets
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: "#101010",
          titleColor: "#ffffff",
          bodyColor: "#e5e7eb",
          borderColor: "#2f2f3a",
          borderWidth: 1,
          callbacks: {
            title(items) {
              const i = items[0]?.dataIndex ?? 0;
              const fd = (ser.full_dates && ser.full_dates[i]) || (ser.labels && ser.labels[i]) || "";
              return `${currentSymbol} — ${fd}`;
            },
            label(c) {
              return `${c.dataset.label}: ${fmtSigned(c.parsed.y)} contracts`;
            }
          }
        }
      },
      scales: {
        x: {
          grid: {
            color: "rgba(255, 255, 255, 0.06)"
          },
          ticks: {
            color: "#9ca3af",
            maxTicksLimit: 18,
            maxRotation: 35,
            minRotation: 0,
            font: { size: 10.5 }
          }
        },
        y: {
          grid: {
            color: "rgba(255, 255, 255, 0.08)"
          },
          ticks: {
            color: "#9ca3af",
            callback: v => fmtAxis(v),
            font: { size: 11 }
          }
        }
      }
    },
    plugins: [zeroLinePlugin]
  });
}

function toggleSeries(key) {
  const activeCount = Object.values(visible).filter(Boolean).length;
  if (visible[key] && activeCount === 1) return;
  visible[key] = !visible[key];
  renderChart();
}

function onSymbolChange(sym) {
  currentSymbol = sym;
  renderChart();
}

function toggleRange() {
  rangeMode = rangeMode === "all" ? "52w" : "all";
  const btn = document.getElementById("rangeBtn");
  btn.textContent = rangeMode === "52w" ? "Window: 1Y (52W)" : "Window: 3Y";
  btn.classList.toggle("active", rangeMode === "52w");
  renderChart();
}

function toggleHelp() {
  const banner = document.getElementById("infoBanner");
  const btn = document.getElementById("helpBtn");
  const open = banner.style.display === "block";
  banner.style.display = open ? "none" : "block";
  btn.classList.toggle("active", !open);
}

initControls();
loadScript(CHART_URLS).then(renderChart);
</script>
</body>
</html>
"""

st.components.v1.html(
    legacy_net_html.replace("__PANEL__", PANEL_GREY)
    .replace("__PAYLOAD__", payload_json)
    .replace("__CHARTJS_URLS__", json.dumps(CHARTJS_URLS)),
    height=535,
    scrolling=False,
)