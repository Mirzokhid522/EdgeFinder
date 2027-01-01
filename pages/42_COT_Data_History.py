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
    page_title="COT Data History",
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
  return df.sort_values("date").reset_index(drop=True)


def series(df, name):
  """Numeric column (missing / bad values -> 0)."""
  if name in df.columns:
    return pd.to_numeric(df[name], errors="coerce").fillna(0.0)
  return pd.Series([0.0] * len(df), index=df.index)


def clean(values, ndigits=None):
  out = []
  for v in values:
    x = num(v)
    out.append(round(x, ndigits) if ndigits is not None else x)
  return out


def format_short_date(iso_str):
  """YYYY-MM-DD -> M/D/YY."""
  try:
    dt = datetime.strptime(str(iso_str)[:10], "%Y-%m-%d")
    return f"{dt.month}/{dt.day}/{str(dt.year)[2:]}"
  except Exception:
    return str(iso_str)


def format_table_date(iso_str):
  """YYYY-MM-DD -> Mon D, YYYY (e.g., Dec 1, 2026)."""
  try:
    dt = datetime.strptime(str(iso_str)[:10], "%Y-%m-%d")
    return f"{dt.strftime('%b')} {dt.day}, {dt.year}"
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
  """Weekly Legacy rows for every configured market, fetched in parallel."""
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


# ----------------------------------------------------------------------------
# Build COT Data History payload
# ----------------------------------------------------------------------------
def build_history_table(df):
  """Newest-first weekly rows with context magnitudes for intensity shading."""
  hl = series(df, "noncomm_positions_long_all")
  hs = series(df, "noncomm_positions_short_all")
  net = hl - hs

  max_abs_d_long = max(float(hl.diff().abs().max() or 0.0), 1.0)
  max_abs_d_short = max(float(hs.diff().abs().max() or 0.0), 1.0)
  max_abs_net = max(float(net.abs().max() or 0.0), 1.0)

  rows = []
  for idx in range(len(df) - 1, -1, -1):
    cur_l = int(round(num(hl.iloc[idx])))
    cur_s = int(round(num(hs.iloc[idx])))
    cur_net = int(round(num(net.iloc[idx])))

    if idx > 0:
      prev_l = int(round(num(hl.iloc[idx - 1])))
      prev_s = int(round(num(hs.iloc[idx - 1])))
      prev_net = int(round(num(net.iloc[idx - 1])))
      d_long = cur_l - prev_l
      d_short = cur_s - prev_s
      net_chg = cur_net - prev_net
      net_pct = (
          round(net_chg / abs(prev_net) * 100, 2) if prev_net != 0 else 0.0
      )
    else:
      d_long = 0
      d_short = 0
      net_pct = 0.0

    tot = cur_l + cur_s
    long_pct = round(cur_l / tot * 100, 2) if tot > 0 else 0.0
    short_pct = round(100.0 - long_pct, 2) if tot > 0 else 0.0
    iso_d = str(df["date"].iloc[idx])

    rows.append({
        "date_sort": iso_d,
        "date": format_table_date(iso_d),
        "net_pct": net_pct,
        "longs": cur_l,
        "shorts": cur_s,
        "d_long": d_long,
        "d_short": d_short,
        "long_pct": long_pct,
        "short_pct": short_pct,
        "net": cur_net,
        "d_long_ratio": round(abs(d_long) / max_abs_d_long, 4),
        "d_short_ratio": round(abs(d_short) / max_abs_d_short, 4),
        "net_ratio": round(abs(cur_net) / max_abs_net, 4),
    })
  return rows


def build_history_payload(legacy_rows):
  payload = {
      "history_all": {
          "labels": [],
          "full_dates": [],
          "longs": [],
          "shorts": [],
          "long_pct": [],
      },
      "history_52w": {
          "labels": [],
          "full_dates": [],
          "longs": [],
          "shorts": [],
          "long_pct": [],
      },
      "table_all": [],
      "table_52w": [],
  }
  if not legacy_rows:
    return payload

  df = to_df(legacy_rows)

  def _pack_chart(sub_df):
    hl = series(sub_df, "noncomm_positions_long_all")
    hs = series(sub_df, "noncomm_positions_short_all")
    tot = hl + hs
    pct = (hl / tot.where(tot > 0) * 100).fillna(0.0)
    iso_list = sub_df["date"].astype(str).tolist()
    return {
        "labels": [format_short_date(d) for d in iso_list],
        "full_dates": iso_list,
        "longs": clean(hl),
        "shorts": clean(hs),
        "long_pct": clean(pct, 1),
    }

  df_52 = df.tail(52).reset_index(drop=True)
  payload["history_all"] = _pack_chart(df)
  payload["history_52w"] = _pack_chart(df_52)
  payload["table_all"] = build_history_table(df)
  payload["table_52w"] = build_history_table(df_52)
  return payload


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
# Load data
# ----------------------------------------------------------------------------
legacy_all, legacy_errors, loaded_at = {}, {}, time.time()
with loading():
  try:
    legacy_all, legacy_errors, loaded_at = load_legacy_all()
  except Exception as e:
    st.error(f"Could not load CFTC data: {e}")

available_symbols = list(ASSET_CONFIGS.keys())
default_symbol = "NASDAQ" if "NASDAQ" in legacy_all else available_symbols[0]

problems = []
if legacy_errors:
  problems += [f"Legacy {sym}: {msg}" for sym, msg in legacy_errors.items()]
if problems:
  with st.expander(f"Data issues ({len(problems)})", expanded=False):
    for p in problems:
      st.write(p)

all_symbol_payloads = {}
for sym in available_symbols:
  rows = legacy_all.get(sym, [])
  latest_report = (
      max(str(r.get("report_date_as_yyyy_mm_dd", ""))[:10] for r in rows)
      if rows
      else "N/A"
  )
  all_symbol_payloads[sym] = {
      "label": f"{sym} — {ASSET_CONFIGS[sym]['name']}",
      "name": ASSET_CONFIGS[sym]["name"],
      "group": ASSET_CONFIGS[sym]["group"],
      "code": ASSET_CONFIGS[sym]["code"],
      "count": len(rows),
      "latest_report": latest_report,
      "data": build_history_payload(rows),
  }

payload_json = json.dumps(
    {
        "default_symbol": default_symbol,
        "symbols": available_symbols,
        "by_symbol": all_symbol_payloads,
        "loaded_at_ms": int(loaded_at * 1000),
        "cache_ttl_sec": CACHE_TTL,
    },
    allow_nan=False,
).replace("</", "<\\/")

# ----------------------------------------------------------------------------
# Structure-matched COT Data History Panel (No Logo + Graded Full-Bleed Table)
# ----------------------------------------------------------------------------
cot_panel_html = """<!DOCTYPE html>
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
    padding: 14px 16px 16px 16px;
  }

  /* Top bar */
  .top-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
    padding-bottom: 10px;
    border-bottom: 1px solid #222228;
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
    gap: 28px;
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
    background: #222227;
    color: #e5e7eb;
    border: 1px solid #34343c;
    border-radius: 4px;
    height: 30px;
    padding: 0 11px;
    font-size: 11.5px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }
  .action-btn:hover {
    background: #2f2f37;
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
    background: #222227;
    border: 1px solid #34343c;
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

  /* Legend row */
  .legend-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-wrap: wrap;
    padding: 10px 4px 6px 4px;
    font-size: 12px;
    color: #e5e7eb;
  }
  .legend-left {
    display: flex;
    align-items: center;
    gap: 24px;
    flex-wrap: wrap;
  }
  .legend-item {
    display: inline-flex;
    align-items: center;
    gap: 7px;
  }
  .box-swatch {
    width: 12px;
    height: 12px;
    border-radius: 1px;
    display: inline-block;
  }
  .line-swatch {
    width: 14px;
    height: 2.5px;
    background: #facc15;
    display: inline-block;
  }
  .contract-badge {
    font-size: 11px;
    color: #9ca3af;
    font-variant-numeric: tabular-nums;
  }

  /* Chart area */
  .chart-area {
    position: relative;
    height: 340px;
    width: 100%;
    margin-bottom: 10px;
  }

  /* Help banner */
  .info-banner {
    display: none;
    background: #101010;
    border-left: 3px solid #3b82f6;
    color: #d1d5db;
    font-size: 11.5px;
    padding: 7px 12px;
    margin-bottom: 8px;
    border-radius: 0 4px 4px 0;
  }

  /* Full-bleed graded table */
  .table-scroll {
    max-height: 220px;
    overflow-y: auto;
    border: 1px solid #262630;
    background: #101010;
  }
  table.cot-tbl {
    width: 100%;
    border-collapse: collapse;
    table-layout: fixed;
    font-size: 12px;
  }
  table.cot-tbl thead th {
    position: sticky;
    top: 0;
    background: #1a1a21;
    color: #f3f4f6;
    font-weight: 600;
    text-align: center;
    padding: 7px 6px;
    border: 1px solid #282832;
    white-space: nowrap;
    cursor: pointer;
    user-select: none;
    z-index: 2;
  }
  table.cot-tbl thead th:hover {
    background: #24242e;
  }
  table.cot-tbl tbody td {
    height: 30px;
    padding: 0 6px;
    border: 1px solid rgba(255, 255, 255, 0.08);
    text-align: center;
    vertical-align: middle;
    font-weight: 600;
    font-size: 11.5px;
    color: #ffffff;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
    text-shadow: 0 1px 1px rgba(0, 0, 0, 0.45);
  }
  table.cot-tbl tbody td.td-date {
    background: #101010;
    color: #e5e7eb;
    font-weight: 500;
    text-shadow: none;
  }

  /* Bullish / Long intensity tiers (blues) */
  .tier-very-bull { background: #1d4ed8; }
  .tier-mid-bull  { background: #2563eb; }
  .tier-mild-bull { background: rgba(37, 99, 235, 0.42); }

  /* Bearish / Short intensity tiers (reds) */
  .tier-very-bear { background: #991b1b; }
  .tier-mid-bear  { background: #b91c1c; }
  .tier-mild-bear { background: rgba(185, 28, 28, 0.45); }

  /* Neutral */
  .tier-neutral   { background: #23232b; color: #e5e7eb; }
</style>
</head>
<body>
<div class="panel">
  <div class="top-bar">
    <div class="page-title">COT Data History</div>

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
      <button class="action-btn" id="rangeBtn" type="button" onclick="toggleRange()">Window: 3Y (All)</button>
      <label class="symbol-wrap" for="symbolSelect">
        <span>Symbol:</span>
        <select id="symbolSelect" onchange="onSymbolChange(this.value)"></select>
      </label>
    </div>
  </div>

  <div class="info-banner" id="infoBanner">
    Covers US Stock Indices (S&amp;P 500, Nasdaq 100, Dow Jones, Russell 2000, VIX), Commodities (Metals, Energies, Grains, Softs),
    and Major Currencies from the CFTC Legacy Futures-Only dataset (<code>6dca-aqww</code>). Cells are shaded by directional intensity
    (Very Bullish / Mid Bullish / Mild Bullish in blue; Mild Bearish / Mid Bearish / Very Bearish in red).
  </div>

  <div class="legend-row">
    <div class="legend-left">
      <span class="legend-item"><span class="box-swatch" style="background:#2563eb;"></span>Long Positions</span>
      <span class="legend-item"><span class="box-swatch" style="background:#ef4444;"></span>Short Positions</span>
      <span class="legend-item"><span class="line-swatch"></span>Long %</span>
    </div>
    <div class="contract-badge" id="contractBadge">--</div>
  </div>

  <div class="chart-area">
    <canvas id="historyCanvas"></canvas>
  </div>

  <div class="table-scroll">
    <table class="cot-tbl">
      <thead>
        <tr>
          <th onclick="toggleSort()">Date <span id="sortCaret">▾</span></th>
          <th onclick="toggleSort()">Net Change %</th>
          <th onclick="toggleSort()">Long Contracts</th>
          <th onclick="toggleSort()">Short Contracts</th>
          <th onclick="toggleSort()">Δ Long Contracts</th>
          <th onclick="toggleSort()">Δ Short Contracts</th>
          <th onclick="toggleSort()">Long %</th>
          <th onclick="toggleSort()">Short %</th>
          <th onclick="toggleSort()">Net Position</th>
        </tr>
      </thead>
      <tbody id="historyTbody"></tbody>
    </table>
  </div>
</div>

<script>
const CFG = __PAYLOAD__;
const CHART_URLS = __CHARTJS_URLS__;

let currentSymbol = CFG.default_symbol;
let rangeMode = "all";
let sortDesc = true;
let chartInstance = null;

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

const fiftyPctPlugin = {
  id: "fiftyPctRule",
  afterDatasetsDraw(chart) {
    const yPct = chart.scales.yPct;
    const area = chart.chartArea;
    if (!yPct || !area) return;
    const y = yPct.getPixelForValue(50);
    const ctx = chart.ctx;
    ctx.save();
    ctx.beginPath();
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = "rgba(255, 255, 255, 0.24)";
    ctx.lineWidth = 1;
    ctx.moveTo(area.left, y);
    ctx.lineTo(area.right, y);
    ctx.stroke();
    ctx.restore();
  }
};

function fmtInt(n) {
  return Number(n || 0).toLocaleString("en-US", { maximumFractionDigits: 0 });
}

/* Graded intensity helpers */
function netChangeTier(pct) {
  if (pct >= 10) return "tier-very-bull";
  if (pct >= 2)  return "tier-mid-bull";
  if (pct > 0)   return "tier-mild-bull";
  if (pct <= -10) return "tier-very-bear";
  if (pct <= -2)  return "tier-mid-bear";
  if (pct < 0)    return "tier-mild-bear";
  return "tier-neutral";
}

function signedRatioTier(val, ratio, invert = false) {
  const effective = invert ? -val : val;
  if (effective > 0) {
    if (ratio >= 0.65) return "tier-very-bull";
    if (ratio >= 0.25) return "tier-mid-bull";
    return "tier-mild-bull";
  }
  if (effective < 0) {
    if (ratio >= 0.65) return "tier-very-bear";
    if (ratio >= 0.25) return "tier-mid-bear";
    return "tier-mild-bear";
  }
  return "tier-neutral";
}

function pctSentimentTier(pct, isLongSide = true) {
  const score = isLongSide ? pct : (100 - pct);
  if (score >= 65) return "tier-very-bull";
  if (score >= 52) return "tier-mid-bull";
  if (score >= 48) return "tier-neutral";
  if (score >= 35) return "tier-mild-bear";
  if (score >= 20) return "tier-mid-bear";
  return "tier-very-bear";
}

function initHeaderMeta() {
  const el = document.getElementById("lastUpdateVal");
  const dt = new Date(CFG.loaded_at_ms || Date.now());
  el.textContent = dt.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit"
  });

  const sel = document.getElementById("symbolSelect");
  const groups = {};
  CFG.symbols.forEach(sym => {
    const info = CFG.by_symbol[sym] || { label: sym, group: "Markets" };
    const g = info.group || "Markets";
    if (!groups[g]) groups[g] = [];
    groups[g].push({ sym, label: info.label });
  });

  sel.innerHTML = Object.entries(groups).map(([grp, items]) => {
    const opts = items.map(it =>
      `<option value="${it.sym}" ${it.sym === currentSymbol ? "selected" : ""}>${it.label}</option>`
    ).join("");
    return `<optgroup label="${grp}">${opts}</optgroup>`;
  }).join("");
}

function getActiveBundle() {
  const symObj = CFG.by_symbol[currentSymbol] || { data: {} };
  const d = symObj.data || {};
  return {
    meta: symObj,
    chart: rangeMode === "52w" ? (d.history_52w || {}) : (d.history_all || {}),
    table: rangeMode === "52w" ? (d.table_52w || []) : (d.table_all || [])
  };
}

function renderChart(h) {
  const ctx = document.getElementById("historyCanvas").getContext("2d");
  if (chartInstance) {
    chartInstance.data.labels = h.labels || [];
    chartInstance.data.datasets[0].data = h.longs || [];
    chartInstance.data.datasets[1].data = h.shorts || [];
    chartInstance.data.datasets[2].data = h.long_pct || [];
    chartInstance.update();
    return;
  }

  chartInstance = new Chart(ctx, {
    data: {
      labels: h.labels || [],
      datasets: [
        {
          type: "bar",
          label: "Long Positions",
          data: h.longs || [],
          yAxisID: "yContracts",
          stack: "cot",
          backgroundColor: "#2563eb",
          borderWidth: 0,
          barPercentage: 0.82,
          categoryPercentage: 0.88
        },
        {
          type: "bar",
          label: "Short Positions",
          data: h.shorts || [],
          yAxisID: "yContracts",
          stack: "cot",
          backgroundColor: "#ef4444",
          borderWidth: 0,
          barPercentage: 0.82,
          categoryPercentage: 0.88
        },
        {
          type: "line",
          label: "Long %",
          data: h.long_pct || [],
          yAxisID: "yPct",
          borderColor: "#facc15",
          backgroundColor: "#facc15",
          borderWidth: 2,
          pointRadius: 0,
          pointHoverRadius: 4,
          stepped: "middle",
          tension: 0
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
          backgroundColor: "#101010",
          titleColor: "#ffffff",
          bodyColor: "#e5e7eb",
          borderColor: "#2f2f38",
          borderWidth: 1,
          callbacks: {
            label(c) {
              if (c.dataset.yAxisID === "yPct") {
                return `Long %: ${Number(c.parsed.y).toFixed(1)}%`;
              }
              return `${c.dataset.label}: ${fmtInt(c.parsed.y)}`;
            }
          }
        }
      },
      scales: {
        x: {
          stacked: true,
          grid: { color: "rgba(255,255,255,0.04)" },
          ticks: {
            color: "#9ca3af",
            maxTicksLimit: 24,
            maxRotation: 40,
            minRotation: 30,
            font: { size: 10.5 }
          }
        },
        yPct: {
          type: "linear",
          position: "left",
          min: 0,
          max: 100,
          grid: { color: "rgba(255,255,255,0.05)" },
          ticks: {
            color: "#d1d5db",
            stepSize: 25,
            callback: v => v + "%",
            font: { size: 11 }
          }
        },
        yContracts: {
          type: "linear",
          position: "right",
          stacked: true,
          min: 0,
          grid: { drawOnChartArea: false },
          ticks: {
            color: "#d1d5db",
            callback: v => (Math.abs(v) >= 1000 ? Math.round(v / 1000) + "K" : v),
            font: { size: 11 }
          }
        }
      }
    },
    plugins: [fiftyPctPlugin]
  });
}

function renderTable(rows) {
  const ordered = [...rows].sort((a, b) => {
    const cmp = String(a.date_sort).localeCompare(String(b.date_sort));
    return sortDesc ? -cmp : cmp;
  });

  document.getElementById("sortCaret").textContent = sortDesc ? "▾" : "▴";
  const tbody = document.getElementById("historyTbody");

  tbody.innerHTML = ordered.map(r => {
    const netPct = Number(r.net_pct || 0);
    const dLong = Number(r.d_long || 0);
    const dShort = Number(r.d_short || 0);
    const netPos = Number(r.net || 0);
    const longPct = Number(r.long_pct || 0);
    const shortPct = Number(r.short_pct || 0);

    const cNetPct    = netChangeTier(netPct);
    const cDLong     = signedRatioTier(dLong, Number(r.d_long_ratio || 0), false);
    const cDShort    = signedRatioTier(dShort, Number(r.d_short_ratio || 0), true);
    const cLongPct   = pctSentimentTier(longPct, true);
    const cShortPct  = pctSentimentTier(shortPct, false);
    const cNetPos    = signedRatioTier(netPos, Number(r.net_ratio || 0), false);

    return `
      <tr>
        <td class="td-date">${r.date}</td>
        <td class="${cNetPct}">${netPct.toFixed(2)}%</td>
        <td class="tier-mid-bull">${fmtInt(r.longs)}</td>
        <td class="tier-mid-bear">${fmtInt(r.shorts)}</td>
        <td class="${cDLong}">${fmtInt(dLong)}</td>
        <td class="${cDShort}">${fmtInt(dShort)}</td>
        <td class="${cLongPct}">${longPct.toFixed(2)}%</td>
        <td class="${cShortPct}">${shortPct.toFixed(2)}%</td>
        <td class="${cNetPos}">${fmtInt(netPos)}</td>
      </tr>
    `;
  }).join("");
}

function refreshView() {
  const bundle = getActiveBundle();
  const m = bundle.meta || {};
  document.getElementById("contractBadge").textContent =
    `${m.name || currentSymbol} · CFTC #${m.code || "--"} · Latest: ${m.latest_report || "--"}`;
  renderChart(bundle.chart);
  renderTable(bundle.table);
}

function onSymbolChange(sym) {
  currentSymbol = sym;
  refreshView();
}

function toggleRange() {
  rangeMode = rangeMode === "all" ? "52w" : "all";
  const btn = document.getElementById("rangeBtn");
  btn.textContent = rangeMode === "52w" ? "Window: 1Y (52W)" : "Window: 3Y (All)";
  btn.classList.toggle("active", rangeMode === "52w");
  refreshView();
}

function toggleSort() {
  sortDesc = !sortDesc;
  refreshView();
}

function toggleHelp() {
  const banner = document.getElementById("infoBanner");
  const btn = document.getElementById("helpBtn");
  const isOpen = banner.style.display === "block";
  banner.style.display = isOpen ? "none" : "block";
  btn.classList.toggle("active", !isOpen);
}

initHeaderMeta();
loadScript(CHART_URLS).then(() => {
  refreshView();
});
</script>
</body>
</html>
"""

st.components.v1.html(
    cot_panel_html.replace("__PANEL__", PANEL_GREY)
    .replace("__PAYLOAD__", payload_json)
    .replace("__CHARTJS_URLS__", json.dumps(CHARTJS_URLS)),
    height=710,
    scrolling=False,
)