from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import json
import os
import time

import pandas as pd
import requests
import streamlit as st

st.set_page_config(
    page_title="COT Net Positioning",
    layout="wide",
)

PANEL_GREY = "#0F0F0F"
PAGE_BG = "#000000"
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


def row_val(row, *names):
  """Case-insensitive lookup in one API row (dict)."""
  low = {str(k).lower(): v for k, v in row.items()}
  for n in names:
    v = low.get(n.lower())
    if v is not None:
      return num(v)
  return 0.0


def sort_rows_newest_first(rows):
  """Ensure weekly rows are ordered newest first by report date."""
  if not rows:
    return []
  df = pd.DataFrame(rows)
  df.columns = [str(c).lower() for c in df.columns]
  date_col = next((c for c in df.columns if "report_date" in c), None)
  if date_col is None:
    return list(rows)
  df["_d"] = df[date_col].astype(str).str[:10]
  order = df.sort_values("_d", ascending=False).index.tolist()
  return [rows[i] for i in order]


# ----------------------------------------------------------------------------
# Data access (a failed fetch RAISES, so Streamlit never caches an empty result)
# ----------------------------------------------------------------------------
def fetch_latest_row(dataset, code):
  """Latest weekly row (newest first) for one contract market code."""
  problems = []
  headers = {"Accept": "application/json"}
  if API_TOKEN:
    headers["X-App-Token"] = API_TOKEN

  params = {
      "$where": f"cftc_contract_market_code='{code}'",
      "$order": "report_date_as_yyyy_mm_dd DESC",
      "$limit": 2,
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
          return sort_rows_newest_first(data)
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
        "page": {"pageNumber": 1, "pageSize": 2},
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
        return sort_rows_newest_first(data)
      problems.append("v3 returned no usable rows")
    else:
      problems.append(f"v3 HTTP {res.status_code}: {res.text[:120]}")
  except (requests.RequestException, ValueError) as e:
    problems.append(f"v3 {type(e).__name__}: {e}")

  raise RuntimeError(" | ".join(problems))


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def load_net_positioning_all():
  """Latest weekly Legacy rows for every configured asset, fetched in parallel."""
  results, errors = {}, {}
  with ThreadPoolExecutor(max_workers=8) as ex:
    futures = {
        ex.submit(fetch_latest_row, LEGACY_ID, conf["code"]): sym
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


def build_net_positioning_items(rows_by_sym):
  """Compute non-commercial Long % / Short % and net contracts sorted ascending by Long %."""
  items = []
  for sym, cfg in ASSET_CONFIGS.items():
    rows = rows_by_sym.get(sym)
    if not rows:
      continue
    cur = rows[0]
    longs = row_val(cur, "noncomm_positions_long_all")
    shorts = row_val(cur, "noncomm_positions_short_all")
    total = longs + shorts
    if total <= 0:
      continue
    long_pct = round(longs / total * 100.0, 2)
    short_pct = round(100.0 - long_pct, 2)
    net_contracts = int(round(longs - shorts))
    report_date = str(cur.get("report_date_as_yyyy_mm_dd", ""))[:10]

    items.append({
        "symbol": sym,
        "name": cfg["name"],
        "group": cfg["group"],
        "code": cfg["code"],
        "date": report_date,
        "longs": int(round(longs)),
        "shorts": int(round(shorts)),
        "net": net_contracts,
        "long_pct": long_pct,
        "short_pct": short_pct,
    })

  items.sort(key=lambda x: x["long_pct"])
  return items


# ----------------------------------------------------------------------------
# Load data & render standalone COT Net Positioning panel
# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# Loading indicator: four coloured dots over "LOADING...", on the page's black background
# ----------------------------------------------------------------------------
LOADER_HTML = """
<style>
.cot-loader{position:fixed;inset:0;z-index:99999;display:flex;align-items:center;justify-content:center;
  pointer-events:none;background:#000000}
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


rows_by_sym, fetch_errors, loaded_at = {}, {}, time.time()
with loading():
  try:
    rows_by_sym, fetch_errors, loaded_at = load_net_positioning_all()
  except Exception as e:
    st.error(f"Could not load CFTC net positioning data: {e}")

if fetch_errors:
  with st.expander(f"Data issues ({len(fetch_errors)})", expanded=False):
    for sym, msg in sorted(fetch_errors.items()):
      st.write(f"{sym}: {msg}")

items = build_net_positioning_items(rows_by_sym)

payload_json = json.dumps(
    {
        "items": items,
        "loaded_at_ms": int(loaded_at * 1000),
    },
    allow_nan=False,
).replace("</", "<\\/")

net_positioning_html = """<!DOCTYPE html>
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
    padding: 0 12px;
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
    background: #2b3a55;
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
    max-width: 210px;
  }
  .symbol-wrap select option,
  .symbol-wrap select optgroup {
    background: #18181d;
    color: #ffffff;
  }

  /* Sub-header: Legend left | Source/note right */
  .sub-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    padding: 10px 4px 6px 4px;
    font-size: 11.5px;
  }
  .legend-row {
    display: flex;
    align-items: center;
    gap: 20px;
    color: #e5e7eb;
  }
  .legend-item {
    display: inline-flex;
    align-items: center;
    gap: 7px;
  }
  .swatch {
    width: 16px;
    height: 11px;
    border-radius: 1px;
    display: inline-block;
  }
  .source-note {
    text-align: right;
    color: #9ca3af;
    font-size: 11px;
    line-height: 1.35;
  }
  .source-note .hint {
    color: #60a5fa;
  }

  /* Help banner */
  .info-banner {
    display: none;
    background: #17171d;
    border-left: 3px solid #2563eb;
    color: #d1d5db;
    font-size: 11.5px;
    padding: 8px 12px;
    margin: 6px 0 8px 0;
    border-radius: 0 4px 4px 0;
  }

  /* Chart container */
  .chart-wrap {
    position: relative;
    height: 410px;
    width: 100%;
    padding-top: 6px;
  }
</style>
</head>
<body>
<div class="panel">
  <div class="top-bar">
    <div class="page-title">COT Net Positioning</div>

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
      <label class="symbol-wrap" for="symbolFilter">
        <span>Symbol</span>
        <select id="symbolFilter" onchange="onFilterChange(this.value)"></select>
      </label>
    </div>
  </div>

  <div class="info-banner" id="infoBanner">
    Each column shows non-commercial (large speculative) positioning split into <strong>Long %</strong> (blue) and <strong>Short %</strong> (red)
    from the CFTC Legacy Futures-Only dataset (<code>6dca-aqww</code>), sorted left-to-right from lowest Long % to highest Long %.
    Hover any column to view exact Long/Short contracts and Net Position (Long &minus; Short).
  </div>

  <div class="sub-bar">
    <div class="legend-row">
      <span class="legend-item"><span class="swatch" style="background:#2563eb;"></span>Long</span>
      <span class="legend-item"><span class="swatch" style="background:#ef4444;"></span>Short</span>
    </div>
    <div class="source-note">
      Source: CFTC Legacy Futures-Only (6dca-aqww)<br>
      <span class="hint">Note: CFTC weekly releases are typically published Fridays; cache refreshes every 15m.</span>
    </div>
  </div>

  <div class="chart-wrap">
    <canvas id="netPosCanvas"></canvas>
  </div>
</div>

<script>
const CFG = __PAYLOAD__;
const CHART_URLS = __CHARTJS_URLS__;
let selectedFilter = "ALL";
let currentRows = [];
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

function fmtInt(n) {
  return Number(n || 0).toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function fmtSigned(n) {
  const v = Number(n || 0);
  return (v > 0 ? "+" : "") + v.toLocaleString("en-US", { maximumFractionDigits: 0 });
}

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

  const sel = document.getElementById("symbolFilter");
  const groups = {};
  (CFG.items || []).forEach(it => {
    const g = it.group || "Other";
    if (!groups[g]) groups[g] = [];
    groups[g].push(it);
  });

  let html = `<option value="ALL" selected>All Assets (${(CFG.items || []).length})</option>`;
  html += `<optgroup label="By Category">` +
    Object.keys(groups).map(g => `<option value="GROUP:${g}">${g} (${groups[g].length})</option>`).join("") +
    `</optgroup>`;
  html += `<optgroup label="Highlight Single Symbol">` +
    (CFG.items || []).map(it => `<option value="SYM:${it.symbol}">${it.symbol} — ${it.name}</option>`).join("") +
    `</optgroup>`;
  sel.innerHTML = html;
}

function getFilteredItems() {
  const all = CFG.items || [];
  if (selectedFilter.startsWith("GROUP:")) {
    const grp = selectedFilter.slice(6);
    return all.filter(it => it.group === grp);
  }
  return all;
}

function renderChart() {
  currentRows = getFilteredItems();
  const focusSym = selectedFilter.startsWith("SYM:") ? selectedFilter.slice(4) : null;

  const labels = currentRows.map(r => r.symbol);
  const longPcts = currentRows.map(r => r.long_pct);
  const shortPcts = currentRows.map(r => r.short_pct);

  const longColors = currentRows.map(r => {
    if (!focusSym || r.symbol === focusSym) return "#2563eb";
    return "rgba(37, 99, 235, 0.28)";
  });
  const shortColors = currentRows.map(r => {
    if (!focusSym || r.symbol === focusSym) return "#ef4444";
    return "rgba(239, 68, 68, 0.28)";
  });

  if (netChart) {
    netChart.destroy();
    netChart = null;
  }

  const ctx = document.getElementById("netPosCanvas").getContext("2d");
  netChart = new Chart(ctx, {
    type: "bar",
    data: {
      labels,
      datasets: [
        {
          label: "Long",
          data: longPcts,
          backgroundColor: longColors,
          borderWidth: 0,
          barPercentage: 0.78,
          categoryPercentage: 0.88
        },
        {
          label: "Short",
          data: shortPcts,
          backgroundColor: shortColors,
          borderWidth: 0,
          barPercentage: 0.78,
          categoryPercentage: 0.88
        }
      ]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: "#141419",
          titleColor: "#ffffff",
          bodyColor: "#e5e7eb",
          borderColor: "#2f2f3a",
          borderWidth: 1,
          callbacks: {
            title(items) {
              const idx = items[0]?.dataIndex ?? 0;
              const it = currentRows[idx];
              return it ? `${it.symbol} — ${it.name} (${it.date})` : "";
            },
            label(c) {
              const it = currentRows[c.dataIndex];
              if (!it) return "";
              if (c.dataset.label === "Long") {
                return `Long: ${it.long_pct.toFixed(1)}% (${fmtInt(it.longs)})`;
              }
              return `Short: ${it.short_pct.toFixed(1)}% (${fmtInt(it.shorts)})`;
            },
            afterBody(items) {
              const idx = items[0]?.dataIndex ?? 0;
              const it = currentRows[idx];
              return it ? [`Net Position: ${fmtSigned(it.net)} contracts`] : [];
            }
          }
        }
      },
      scales: {
        x: {
          stacked: true,
          grid: { display: false },
          ticks: {
            color: "#d1d5db",
            maxRotation: 0,
            minRotation: 0,
            autoSkip: false,
            font: { size: 10.5, weight: "500" }
          }
        },
        y: {
          stacked: true,
          min: 0,
          max: 100,
          grid: {
            color: "rgba(255, 255, 255, 0.08)"
          },
          ticks: {
            color: "#d1d5db",
            stepSize: 20,
            callback: v => v + "%",
            font: { size: 11 }
          }
        }
      }
    }
  });
}

function onFilterChange(val) {
  selectedFilter = val;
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
    net_positioning_html.replace("__PANEL__", PANEL_GREY)
    .replace("__PAYLOAD__", payload_json)
    .replace("__CHARTJS_URLS__", json.dumps(CHARTJS_URLS)),
    height=535,
    scrolling=False,
)