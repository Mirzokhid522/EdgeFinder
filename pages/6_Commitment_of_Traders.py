from html import escape as esc
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests
import streamlit as st

def _make_page_icon():
  """Browser-tab icon: the winged 'A' logo on a dark rounded tile (no extra files needed)."""
  try:
    from PIL import Image, ImageDraw
    S, K = 4, 256                     # supersample x4, final size 256 px
    big = K * S
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, big - 1, big - 1], radius=int(big * 0.22), fill=(19, 19, 19, 255))
    sc = big * 0.84 / 82.0            # logo spans x 1..83 and y 5..39 in its own 84x56 drawing
    ox = big * 0.08 - 1 * sc
    oy = (big - 34 * sc) / 2 - 5 * sc

    def pt(p):
      return (ox + p[0] * sc, oy + p[1] * sc)

    wing = [(42, 24), (4, 9), (15, 17), (1, 19), (14, 24), (6, 30), (21, 30), (15, 36), (31, 34), (42, 37)]
    d.polygon([pt(p) for p in wing], fill=(214, 214, 222, 255))
    d.polygon([pt((84 - x, y)) for x, y in wing], fill=(214, 214, 222, 255))
    d.polygon([pt(p) for p in [(42, 5), (55.5, 39), (49.5, 39), (47, 32.5), (37, 32.5), (34.5, 39), (28.5, 39)]], fill=(232, 70, 56, 255))
    d.polygon([pt(p) for p in [(42, 15.5), (45.2, 25), (38.8, 25)]], fill=(19, 19, 19, 255))
    return img.resize((K, K), Image.LANCZOS)
  except Exception:
    return None


st.set_page_config(page_title="Commitment of Traders", page_icon=_make_page_icon(), layout="wide")

PANEL_GREY = "#101010"   # Onyx: block background for the header bar, every chart and the table
PAGE_BG = "#101010"      # black page; cover block, charts and table sit on Onyx panels (same layout as the Economics page)
CACHE_TTL = 900          # seconds the CFTC data stays cached

st.markdown(
    """
<style>
.stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {
    background-color: __PAGE__ !important;
    color: #ffffff;
}
[data-testid="stHeader"] { background-color: transparent !important; }
/* page is black; the header bar and every chart / table are their own separate blocks */
[data-testid="stMainBlockContainer"] {
    background-color: transparent !important;
    max-width: 1500px;
    width: calc(100% - 3rem);
    margin: 3.5rem auto 2rem auto;
    padding: 0 !important;
}
/* cover block (logo, title, last/next update, currency picker, refresh): Onyx panel like the Economics page */
.st-key-cover_header {
    background-color: __PANEL__ !important;
    border-radius: 10px;
    padding: 18px 20px 24px 20px !important;
}
.st-key-cover_header [data-testid="stHorizontalBlock"] { gap: 48px !important; background: transparent !important; }
iframe { background: transparent !important; color-scheme: normal; }
[data-testid="stVerticalBlock"] { gap: 16px !important; }
[data-testid="stColumn"] { padding: 0 !important; }
div[data-testid="stSelectbox"], div[data-testid="stButton"] { padding: 0; }
.st-key-cover_header.st-key-cover_header div[data-testid="stSelectbox"] *,
.st-key-cover_header.st-key-cover_header div[data-testid="stSelectbox"] *::before,
.st-key-cover_header.st-key-cover_header div[data-testid="stSelectbox"] *::after,
.st-key-cover_header.st-key-cover_header div[data-testid="stSelectbox"] {
    background: #2e2d33 !important; background-color: #2e2d33 !important; background-image: none !important;
    border: 0 !important; border-radius: 0 !important; box-shadow: none !important; outline: 0 !important;
    color: #ffffff !important; -webkit-text-fill-color: #ffffff !important;
    font-family: Roboto, -apple-system, "Segoe UI", Helvetica, Arial, sans-serif !important;
    font-size: 15px !important; font-weight: 500 !important; }
.st-key-cover_header div[data-testid="stSelectbox"] [data-baseweb="select"] > div { min-height: 56px !important; overflow: hidden !important; }
.st-key-cover_header div[data-testid="stSelectbox"] [data-baseweb="select"] > div > div { padding-left: 8px !important; }
.st-key-cover_header div[data-testid="stSelectbox"] svg { background: transparent !important; fill: #f3f4f6 !important; }
div[data-baseweb="popover"] ul, div[data-baseweb="popover"] li { background-color: #1f1f23 !important; color: #ffffff !important; }
div[data-baseweb="popover"] li:hover { background-color: #3a3a42 !important; }
div[data-testid="stButton"] button {
    background-color: #2e2d33; color: #ffffff; border: 0; border-radius: 0; width: 100%;
    min-height: 56px; font-size: 15px; font-weight: 500; padding: 0 14px;
}
div[data-testid="stButton"] button:hover { background-color: #3a3a42; color: #ffffff; }
[data-testid="stCaptionContainer"] { color: #9ca3af; padding-left: 8px; }
</style>
""".replace("__PANEL__", PANEL_GREY).replace("__PAGE__", PAGE_BG),
    unsafe_allow_html=True,
)

PAGES_DIR = os.path.dirname(os.path.abspath(__file__))

# --- same logo as the Forex Scorecard page ---
LOGO_FILE = ""                       # optional: path to your own logo image (png / svg / jpg); empty = the drawn logo below
LOGO_CAPTION = "TRADING COMPANY"     # small caption under the drawn logo

LOGO_SVG = """<svg width="84" height="56" viewBox="0 0 84 56" xmlns="http://www.w3.org/2000/svg">
<defs><linearGradient id="wg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#f1f1f3"/><stop offset="1" stop-color="#6f6f77"/></linearGradient>
<linearGradient id="ag" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#f0644d"/><stop offset="1" stop-color="#c2352b"/></linearGradient></defs>
<g id="w"><path d="M42 24 L4 9 L15 17 L1 19 L14 24 L6 30 L21 30 L15 36 L31 34 L42 37 Z" fill="url(#wg)"/>
<path d="M42 24 L14 14 M42 28 L10 22 M42 32 L16 29" stroke="#2b2b30" stroke-width=".7" fill="none" opacity=".55"/></g>
<use href="#w" transform="translate(84 0) scale(-1 1)"/>
<path fill-rule="evenodd" fill="url(#ag)" d="M42 5 L55.5 39 L49.5 39 L47 32.5 L37 32.5 L34.5 39 L28.5 39 Z M42 15.5 L45.2 25 L38.8 25 Z"/>
<text x="42" y="52.5" font-family="Roboto,Arial,sans-serif" font-size="5.2" letter-spacing="1" fill="#9a9aa2" text-anchor="middle">__CAPTION__</text></svg>"""


def _logo_html():
  """Your own logo file when LOGO_FILE is set and exists, otherwise the drawn logo."""
  if LOGO_FILE and os.path.exists(LOGO_FILE):
    import base64
    import mimetypes
    mime = mimetypes.guess_type(LOGO_FILE)[0] or "image/png"
    with open(LOGO_FILE, "rb") as fh:
      data = base64.b64encode(fh.read()).decode()
    return f'<img src="data:{mime};base64,{data}" style="height:52px;display:block" alt="logo">'
  return LOGO_SVG.replace("__CAPTION__", esc(LOGO_CAPTION))


def _inherit_logo_settings():
  """Pick up the logo used by the Forex Scorecard (and the other pages).

  Looks in this pages folder AND the folder above it (where SCORECARD/app.py lives) for
  LOGO_FILE / LOGO_CAPTION / LOGO_SVG, then falls back to any image with "logo" in its name.
  Returns (logo_file, caption, svg).
  """
  me = os.path.abspath(__file__)
  parent = os.path.abspath(os.path.join(PAGES_DIR, ".."))
  folders = [parent, PAGES_DIR] if parent != PAGES_DIR else [PAGES_DIR]
  caption, svg = None, None
  for folder in folders:
    try:
      names = sorted(os.listdir(folder))
    except Exception:
      continue
    for name in names:
      full = os.path.join(folder, name)
      if not name.endswith(".py") or os.path.abspath(full) == me:
        continue
      try:
        with open(full, encoding="utf-8", errors="ignore") as fh:
          txt = fh.read()
      except Exception:
        continue
      if "LOGO_" not in txt:
        continue
      m_cap = re.search(r'^LOGO_CAPTION\s*=\s*(["\'])(.*?)\1', txt, re.M)
      if m_cap and caption is None:
        caption = m_cap.group(2)
      m_svg = re.search(r'^LOGO_SVG\s*=\s*[rR]?"""(.*?)"""', txt, re.M | re.S)
      if m_svg and svg is None and "<svg" in m_svg.group(1):
        svg = m_svg.group(1)
      m_file = re.search(r'^LOGO_FILE\s*=\s*[rR]?(["\'])(.*?)\1', txt, re.M)
      if m_file and m_file.group(2):
        for cand in (m_file.group(2), os.path.join(folder, m_file.group(2)), os.path.join(folder, "..", m_file.group(2))):
          if os.path.isfile(cand):
            return cand, caption, svg
  for folder in folders:
    try:
      for name in sorted(os.listdir(folder)):
        if "logo" in name.lower() and name.lower().endswith((".png", ".svg", ".jpg", ".jpeg", ".webp")):
          return os.path.join(folder, name), caption, svg
    except Exception:
      continue
  return None, caption, svg


_inherited_file, _inherited_caption, _inherited_svg = _inherit_logo_settings()
if _inherited_file:
  LOGO_FILE = _inherited_file
if _inherited_caption:
  LOGO_CAPTION = _inherited_caption
if _inherited_svg:
  LOGO_SVG = _inherited_svg

HEADER_INFO = (
    "Live CFTC institutional positioning data, Legacy & TFF metrics, and COT Index extremes."
)

HEADER_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
html,body{margin:0;background:__PANEL__;color:#fff;font-family:Roboto,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif}
.hdr{display:flex;align-items:center;height:70px;padding:0 10px;box-sizing:border-box;gap:26px}
.brand{display:flex;align-items:center;gap:14px}
.brand svg{display:block;height:46px;width:auto}
.ttl{font-size:19px;font-weight:500;color:#f3f4f6;letter-spacing:.2px;white-space:nowrap}
.info{display:inline-flex;align-items:center;justify-content:center;width:15px;height:15px;border-radius:50%;border:1.5px solid #e5b422;color:#e5b422;font-size:10px;font-weight:700;cursor:help}
.box{text-align:center;font-size:11px;color:#e5e7eb;min-width:140px}
.box span{display:block;background:#4d4d55;padding:5px 18px;font-weight:600;font-size:11px;letter-spacing:.3px;margin-bottom:6px}
.box b{font-weight:400}
</style></head><body>
<div class="hdr"><div class="brand">__LOGO__<span class="ttl">COT Dashboard</span><span class="info" title="__INFO__">i</span></div>
<div class="box"><span>Last Update</span><b id="lu"></b></div>
<div class="box"><span>Next update</span><b id="nu"></b></div></div>
<script>
const LAST = __LAST__, NEXT = __NEXT__;
const fmt = new Intl.DateTimeFormat('en-US', {timeZone: 'Africa/Nairobi', month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit'});
document.getElementById('lu').textContent = fmt.format(new Date(LAST));
function tick() {
  const s = Math.max(0, Math.floor((NEXT - Date.now()) / 1000));
  const p = n => String(n).padStart(2, '0');
  document.getElementById('nu').textContent = p(Math.floor(s / 3600)) + ':' + p(Math.floor(s % 3600 / 60)) + ':' + p(s % 60);
}
tick(); setInterval(tick, 1000);
</script></body></html>"""


def header_html(loaded_at):
  last_ms = int(loaded_at * 1000)
  return (
      HEADER_HTML.replace("__PANEL__", PANEL_GREY)
      .replace("__LOGO__", __import__("brand").img(40))
      .replace("__INFO__", esc(HEADER_INFO, quote=True))
      .replace("__LAST__", str(last_ms))
      .replace("__NEXT__", str(last_ms + CACHE_TTL * 1000))
  )


# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------
API_TOKEN = os.getenv("COT_API_TOKEN", "Vm1mdubgQcWklSnvgJ6Y9BVDM")

LEGACY_ID = "6dca-aqww"   # Legacy - Futures Only
TFF_ID = "gpe5-46if"      # Traders in Financial Futures - Futures Only
SODA_URL = "https://publicreporting.cftc.gov/resource/{dataset}.json"
V3_URL = "https://publicreporting.cftc.gov/api/v3/views/{dataset}/query.json"

CHARTJS_URLS = [
    "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js",
    "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js",
]

ASSET_CONFIGS = {
    "USD": {"code": "098662", "name": "USD INDEX - ICE", "has_tff": False},
    "EUR": {"code": "099741", "name": "EURO FX", "has_tff": True},
    "GBP": {"code": "096742", "name": "BRITISH POUND", "has_tff": True},
    "JPY": {"code": "097741", "name": "JAPANESE YEN", "has_tff": True},
    "AUD": {"code": "232741", "name": "AUSTRALIAN DOLLAR", "has_tff": True},
    "CAD": {"code": "090741", "name": "CANADIAN DOLLAR", "has_tff": True},
    "CHF": {"code": "092741", "name": "SWISS FRANC", "has_tff": True},
    "NZD": {"code": "112741", "name": "NEW ZEALAND DOLLAR", "has_tff": True},
}

cover = st.container(key="cover_header")
with cover:
  header_col = st.container()
  select_col, refresh_col = st.columns([1, 1])

with select_col:
  selected_currency = st.selectbox(
      "Currency", list(ASSET_CONFIGS.keys()), index=7, label_visibility="collapsed"
  )
with refresh_col:
  if st.button("Refresh data"):
    st.cache_data.clear()
    st.rerun()

cfg = ASSET_CONFIGS[selected_currency]


# ----------------------------------------------------------------------------
# Small helpers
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


def to_df(rows):
  """API rows (newest first) -> DataFrame sorted oldest first, lower-case columns, 'date' column."""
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


# ----------------------------------------------------------------------------
# Data access (a failed fetch RAISES, so Streamlit never caches an empty result)
# ----------------------------------------------------------------------------
def fetch_rows(dataset, code, limit):
  """Latest `limit` weekly rows (newest first) for one contract market code."""
  problems = []
  headers = {"Accept": "application/json"}
  if API_TOKEN:
    headers["X-App-Token"] = API_TOKEN

  # 1) the classic SODA2 endpoint
  params = {
      "$where": f"cftc_contract_market_code='{code}'",
      "$order": "report_date_as_yyyy_mm_dd DESC",
      "$limit": limit,
  }
  for attempt in range(3):
    try:
      res = requests.get(
          SODA_URL.format(dataset=dataset), headers=headers, params=params, timeout=45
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
    time.sleep(2 ** attempt)

  # 2) fallback: the v3 query endpoint used by the previous version of this page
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
    res = requests.post(V3_URL.format(dataset=dataset), headers=v3_headers, json=payload, timeout=45)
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


@st.cache_data(ttl=CACHE_TTL, show_spinner="Loading CFTC data...")
def load_legacy_all():
  """160 weekly Legacy rows for every currency, fetched in parallel. Returns (rows_by_symbol, errors_by_symbol, loaded_at)."""
  results, errors = {}, {}
  with ThreadPoolExecutor(max_workers=4) as ex:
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


@st.cache_data(ttl=CACHE_TTL, show_spinner="Loading TFF data...")
def load_tff(code):
  return fetch_rows(TFF_ID, code, 55)


# ----------------------------------------------------------------------------
# Build the dashboard payload
# ----------------------------------------------------------------------------
LONG_NC = ("noncomm_positions_long_all",)
SHORT_NC = ("noncomm_positions_short_all",)


def build_summary(legacy_all):
  out = []
  for sym in ASSET_CONFIGS:
    rows = legacy_all.get(sym)
    if not rows:
      continue
    longs = row_val(rows[0], *LONG_NC)
    shorts = row_val(rows[0], *SHORT_NC)
    total = longs + shorts
    if total > 0:
      long_pct = round(longs / total * 100, 1)
      out.append({"symbol": sym, "long_pct": long_pct, "short_pct": round(100.0 - long_pct, 1)})
  out.sort(key=lambda x: x["long_pct"])
  return out


def build_table(legacy_all):
  out = []
  for sym in ASSET_CONFIGS:
    rows = legacy_all.get(sym)
    if not rows:
      continue
    cur = rows[0]
    prev = rows[1] if len(rows) >= 2 else rows[0]

    l, s = row_val(cur, *LONG_NC), row_val(cur, *SHORT_NC)
    pl, ps = row_val(prev, *LONG_NC), row_val(prev, *SHORT_NC)
    oi, poi = row_val(cur, "open_interest_all"), row_val(prev, "open_interest_all")

    tot = l + s
    long_pct = round(l / tot * 100, 2) if tot > 0 else 0.0
    short_pct = round(100.0 - long_pct, 2) if tot > 0 else 0.0

    net, prev_net = l - s, pl - ps
    net_change = net - prev_net
    net_pct = round(net_change / abs(prev_net) * 100, 2) if prev_net != 0 else 0.0

    out.append({
        "Symbol": sym,
        "Long Contracts": int(l),
        "Short Contracts": int(s),
        "Δ Long Contracts": int(l - pl),
        "Δ Short Contracts": int(s - ps),
        "Long %": f"{long_pct}%",
        "Short %": f"{short_pct}%",
        "Net % Change": f"{net_pct}%",
        "Net Position": int(net),
        "Open Interest": f"{int(oi):,}" if oi < 1000000 else f"{int(oi / 1000)}K",
        "Δ Open Interest": int(oi - poi),
    })
  out.sort(key=lambda x: x["Net Position"], reverse=True)
  return out


def cot_index(net, window):
  """Stochastic position of the latest net value inside the last `window` weeks, 0..100."""
  lo = net.rolling(window, min_periods=1).min()
  hi = net.rolling(window, min_periods=1).max()
  rng = hi - lo
  idx = ((net - lo) / rng.where(rng != 0)) * 100
  return idx.fillna(50.0)


def build_payload(legacy_rows, tff_rows):
  payload = {
      "history": {"labels": [], "longs": [], "shorts": [], "long_pct": []},
      "index": {"labels": [], "index_6m": [], "index_36m": []},
      "legacy": {"labels": [], "commercials": [], "large_specs": [], "small_traders": []},
      "tff": {"labels": [], "dealers": [], "asset_managers": [], "leveraged_funds": [], "other_reportables": []},
      "tff_note": "",
  }

  if legacy_rows:
    df = to_df(legacy_rows)

    # last 52 weeks: long / short stack + long %
    h = df.tail(52)
    hl, hs = series(h, "noncomm_positions_long_all"), series(h, "noncomm_positions_short_all")
    tot = hl + hs
    pct = (hl / tot.where(tot > 0) * 100).fillna(0.0)
    payload["history"] = {
        "labels": h["date"].tolist(),
        "longs": clean(hl),
        "shorts": clean(hs),
        "long_pct": clean(pct, 1),
    }

    # COT index on commercial net positions (6 and 36 months of weekly data)
    comm_net_all = series(df, "comm_positions_long_all") - series(df, "comm_positions_short_all")
    i6 = cot_index(comm_net_all, 27)
    i36 = cot_index(comm_net_all, 157)
    keep = slice(12, None)
    payload["index"] = {
        "labels": df["date"].iloc[keep].tolist(),
        "index_6m": clean(i6.iloc[keep], 1),
        "index_36m": clean(i36.iloc[keep], 1),
    }

    # legacy net positions, last 52 weeks
    g = df.tail(52)
    comm = series(g, "comm_positions_long_all") - series(g, "comm_positions_short_all")
    large = series(g, "noncomm_positions_long_all") - series(g, "noncomm_positions_short_all")
    small = series(g, "nonrept_positions_long_all") - series(g, "nonrept_positions_short_all")
    payload["legacy"] = {
        "labels": g["date"].tolist(),
        "commercials": clean(comm),
        "large_specs": clean(large),
        "small_traders": clean(small),
    }

    # TFF (or the legacy series when the contract has no TFF report)
    if tff_rows:
      t = to_df(tff_rows)
      payload["tff"] = {
          "labels": t["date"].tolist(),
          "dealers": clean(series(t, "dealer_positions_long_all") - series(t, "dealer_positions_short_all")),
          "asset_managers": clean(series(t, "asset_mgr_positions_long") - series(t, "asset_mgr_positions_short")),
          "leveraged_funds": clean(series(t, "lev_money_positions_long") - series(t, "lev_money_positions_short")),
          "other_reportables": clean(series(t, "other_rept_positions_long") - series(t, "other_rept_positions_short")),
      }
    elif not cfg["has_tff"]:
      payload["tff"] = {
          "labels": g["date"].tolist(),
          "dealers": clean(comm),
          "asset_managers": clean(large),
          "leveraged_funds": clean(small),
          "other_reportables": [0.0] * len(g),
      }
      payload["tff_note"] = "No TFF report for this contract: showing Legacy series (Commercials / Large Specs / Small Traders)."
  return payload


# ----------------------------------------------------------------------------
# Load data
# ----------------------------------------------------------------------------
legacy_all, legacy_errors, loaded_at = {}, {}, time.time()
try:
  legacy_all, legacy_errors, loaded_at = load_legacy_all()
except Exception as e:
  st.error(f"Could not load CFTC data: {e}")

tff_rows, tff_error = [], None
if cfg["has_tff"]:
  try:
    tff_rows = load_tff(cfg["code"])
  except Exception as e:
    tff_error = str(e)

selected_rows = legacy_all.get(selected_currency, [])

problems = []
if legacy_errors:
  problems += [f"Legacy {sym}: {msg}" for sym, msg in legacy_errors.items()]
if tff_error:
  problems.append(f"TFF {selected_currency}: {tff_error}")
if legacy_all and not selected_rows:
  problems.append(f"No Legacy rows returned for {selected_currency} ({cfg['code']}).")

if selected_rows:
  latest_date = max(str(r.get("report_date_as_yyyy_mm_dd", ""))[:10] for r in selected_rows)
  st.caption(f"{selected_currency}: {len(selected_rows)} weekly reports loaded, latest report {latest_date}.")
if problems:
  with st.expander(f"Data problems ({len(problems)})", expanded=not selected_rows):
    for p in problems:
      st.write(p)

with header_col:
  st.components.v1.html(header_html(loaded_at), height=70, scrolling=False)

dashboard_payload = build_payload(selected_rows, tff_rows)
dashboard_payload["summary"] = build_summary(legacy_all)
dashboard_payload["table_data"] = build_table(legacy_all)

payload_json = json.dumps(dashboard_payload, allow_nan=False).replace("</", "<\\/")

# ----------------------------------------------------------------------------
# HTML / Chart.js
# ----------------------------------------------------------------------------
cot_dashboard_html = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <style>
        body {
            background-color: transparent !important;
            color: #ffffff;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            margin: 0;
            padding: 0;
        }
        .card {
            background: #25262e !important;
            padding: 28px 32px;
            border-radius: 6px;
            border: 0;
            margin: 0;
            box-shadow: none;
        }
        .card-header-flex {
            display: flex;
            justify-content: space-between;
            align-items: baseline;
            padding-bottom: 4px;
            margin-bottom: 16px;
        }
        h3 { color: #ffffff; font-size: 21px; font-weight: 500; letter-spacing: -.01em; margin: 0; }
        .chart-container-summary { position: relative; height: 220px; width: 100%; background-color: #25262e !important; }
        .chart-container { position: relative; height: 380px; width: 100%; background-color: #25262e !important; }
        .badge-legend { font-size: 11px; font-weight: 600; }
        .msg { display: flex; align-items: center; justify-content: center; height: 100%; color: #9ca3af; font-size: 13px; text-align: center; padding: 0 20px; }
        .note { color: #9ca3af; font-size: 11px; margin-bottom: 8px; }
    </style>
</head>
<body>
    <div class="card">
        <div class="card-header-flex">
            <h3>Latest COT Report (Non-Commercial) – Currency Long vs Short %</h3>
            <div>
                <span class="badge-legend" style="color: #333dc5;">■ Long %</span> &nbsp;
                <span class="badge-legend" style="color: #e65654;">■ Short %</span>
            </div>
        </div>
        <div class="chart-container-summary"><canvas id="summaryBarChart"></canvas></div>
    </div>

    <div class="card">
        <div class="card-header-flex">
            <h3>COT Data History (1 Year Long vs Short Stack)</h3>
            <div>
                <span class="badge-legend" style="color: #333dc5;">■ Longs</span> &nbsp;
                <span class="badge-legend" style="color: #e65654;">■ Shorts</span> &nbsp;
                <span class="badge-legend" style="color: #ffe600;">▬ Long %</span>
            </div>
        </div>
        <div class="chart-container"><canvas id="cotHistoryChart"></canvas></div>
    </div>

    <div class="card">
        <div class="card-header-flex">
            <h3>COT Index Charts (6-Month vs 36-Month)</h3>
            <div>
                <span class="badge-legend" style="color: #ffffff;">● COT Index 6M</span> &nbsp;
                <span class="badge-legend" style="color: #ffe600;">● COT Index 36M</span>
            </div>
        </div>
        <div class="chart-container"><canvas id="cotIndexChart"></canvas></div>
    </div>

    <div class="card">
        <div class="card-header-flex">
            <h3>Legacy Net Positions (Commercials vs Large Specs vs Small Traders)</h3>
            <div>
                <span class="badge-legend" style="color: #ef4444;">● Commercials</span> &nbsp;
                <span class="badge-legend" style="color: #22c55e;">● Large Specs</span> &nbsp;
                <span class="badge-legend" style="color: #3b82f6;">● Small Traders</span>
            </div>
        </div>
        <div class="chart-container"><canvas id="legacyNetChart"></canvas></div>
    </div>

    <div class="card">
        <div class="card-header-flex">
            <h3>TFF Net Positions (Dealers, Asset Managers, Leveraged Funds, Other)</h3>
            <div>
                <span class="badge-legend" style="color: #ef4444;">● Dealers</span> &nbsp;
                <span class="badge-legend" style="color: #22c55e;">● Asset Managers</span> &nbsp;
                <span class="badge-legend" style="color: #3b82f6;">● Leveraged Funds</span> &nbsp;
                <span class="badge-legend" style="color: #ffe600;">● Other</span>
            </div>
        </div>
        <div class="note" id="tffNote"></div>
        <div class="chart-container"><canvas id="tffNetChart"></canvas></div>
    </div>

    <div class="card">
        <div class="card-header-flex">
            <h3>Currency COT Overview Table (Non-Commercial)</h3>
        </div>
        <div style="overflow-x: auto;">
            <table style="width: 100%; border-collapse: collapse; font-size: 15px; text-align: right;">
                <thead>
                    <tr style="border-bottom: 1px solid #363842; background: #2e2d33; color: #ffffff; text-transform: uppercase; font-size: 13px;">
                        <th style="text-align: left; padding: 14px 12px;">Symbol</th>
                        <th style="padding: 14px 12px;">Long Contracts</th>
                        <th style="padding: 14px 12px;">Short Contracts</th>
                        <th style="padding: 14px 12px;">Δ Long Contracts</th>
                        <th style="padding: 14px 12px;">Δ Short Contracts</th>
                        <th style="padding: 14px 12px;">Long %</th>
                        <th style="padding: 14px 12px;">Short %</th>
                        <th style="padding: 14px 12px;">Net % Change</th>
                        <th style="padding: 14px 12px;">Net Position</th>
                        <th style="padding: 14px 12px;">Open Interest</th>
                        <th style="padding: 14px 12px;">Δ Open Interest</th>
                    </tr>
                </thead>
                <tbody id="cotTableBody"></tbody>
            </table>
        </div>
    </div>

    <script>
        const P = __PAYLOAD_JSON__;
        const CHARTJS_URLS = __CHARTJS_URLS__;
        const CHART_IDS = ['summaryBarChart', 'cotHistoryChart', 'cotIndexChart', 'legacyNetChart', 'tffNetChart'];

        // each block (4 charts' cards, the table card ...) is shown in its own frame: keep only block ONLY
        const ONLY = __ONLY__;
        document.querySelectorAll('.card').forEach((c, i) => { if (i !== ONLY) c.remove(); });
        function fitFrame() {
            try {
                const h = Math.ceil(document.querySelector('.card').getBoundingClientRect().height);
                if (window.frameElement && h > 0) window.frameElement.style.height = h + 'px';
            } catch (e) {}
        }

        function setMsg(id, msg) {
            const c = document.getElementById(id);
            if (c && c.parentElement) c.parentElement.innerHTML = '<div class="msg">' + msg + '</div>';
        }
        function has(arr) { return Array.isArray(arr) && arr.length > 0; }

        // ---------- the table does not need Chart.js, so it is drawn first ----------
        (function renderTable() {
            const tableData = P.table_data || [];
            const tbody = document.getElementById('cotTableBody');
            if (!tbody) return;
            if (!tableData.length) {
                tbody.innerHTML = '<tr><td colspan="11" style="text-align:center;padding:24px;color:#9ca3af;">No table data returned by the CFTC API.</td></tr>';
                return;
            }
            const maxVals = {};
            ["Δ Long Contracts", "Δ Short Contracts", "Net Position", "Δ Open Interest", "Net % Change"].forEach(k => {
                maxVals[k] = Math.max(...tableData.map(row => Math.abs(parseFloat(row[k]) || 0)), 1);
            });
            const heat = (val, key) => {
                const num = parseFloat(val) || 0;
                if (num === 0) return 'color: #c9d1d9;';
                const ratio = Math.min(Math.abs(num) / (maxVals[key] || 1), 1);
                const alpha = Math.max(0.2, ratio * 0.85);
                return num > 0
                    ? `background-color: rgba(51, 56, 198, ${alpha}); color: #ffffff; font-weight: 600;`
                    : `background-color: rgba(230, 86, 84, ${alpha}); color: #ffffff; font-weight: 600;`;
            };
            const signed = v => (v > 0 ? '+' : '') + v.toLocaleString();
            tableData.forEach(row => {
                const tr = document.createElement('tr');
                tr.style.borderBottom = '1px solid #30323b';
                tr.innerHTML = `
                    <td style="text-align: left; padding: 14px 12px; font-weight: bold; color: #fff;">${row.Symbol}</td>
                    <td style="padding: 14px 12px; font-family: monospace; background-color: rgba(51, 56, 198, 0.7); color: #ffffff;">${row["Long Contracts"].toLocaleString()}</td>
                    <td style="padding: 14px 12px; font-family: monospace; background-color: rgba(230, 86, 84, 0.55); color: #ffffff;">${row["Short Contracts"].toLocaleString()}</td>
                    <td style="padding: 14px 12px; font-family: monospace; ${heat(row["Δ Long Contracts"], "Δ Long Contracts")}">${signed(row["Δ Long Contracts"])}</td>
                    <td style="padding: 14px 12px; font-family: monospace; ${heat(row["Δ Short Contracts"], "Δ Short Contracts")}">${signed(row["Δ Short Contracts"])}</td>
                    <td style="padding: 14px 12px; font-family: monospace; background-color: rgba(51, 56, 198, 0.7); color: #ffffff;">${row["Long %"]}</td>
                    <td style="padding: 14px 12px; font-family: monospace; background-color: rgba(230, 86, 84, 0.55); color: #ffffff;">${row["Short %"]}</td>
                    <td style="padding: 14px 12px; font-family: monospace; ${heat(parseFloat(row["Net % Change"]), "Net % Change")}">${row["Net % Change"]}</td>
                    <td style="padding: 14px 12px; font-family: monospace; ${heat(row["Net Position"], "Net Position")}">${signed(row["Net Position"])}</td>
                    <td style="padding: 14px 12px; font-family: monospace;">${row["Open Interest"]}</td>
                    <td style="padding: 14px 12px; font-family: monospace; ${heat(row["Δ Open Interest"], "Δ Open Interest")}">${signed(row["Δ Open Interest"])}</td>
                `;
                tbody.appendChild(tr);
            });
        })();

        if (P.tff_note && document.getElementById('tffNote')) document.getElementById('tffNote').textContent = P.tff_note;

        // ---------- charts ----------
        function safe(id, ok, emptyMsg, build) {
            if (!ok) { setMsg(id, emptyMsg); return; }
            try { build(); } catch (e) { setMsg(id, 'Chart error: ' + e.message); }
        }

        function boot() {
            Chart.defaults.color = '#9ca3af';
            Chart.defaults.scale.grid.display = false;
            Chart.defaults.font.family = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif";

            const extremasBackgroundPlugin = {
                id: 'extremasBackground',
                beforeDraw(chart) {
                    const { ctx, chartArea, scales: { y } } = chart;
                    if (!y || !chartArea) return;
                    const { left, right, top, bottom } = chartArea;
                    ctx.save();
                    const y75 = y.getPixelForValue(75);
                    const y25 = y.getPixelForValue(25);
                    ctx.fillStyle = 'rgba(6, 78, 59, 0.25)';
                    ctx.fillRect(left, top, right - left, y75 - top);
                    ctx.fillStyle = 'rgba(127, 29, 29, 0.25)';
                    ctx.fillRect(left, y25, right - left, bottom - y25);
                    ctx.restore();
                }
            };

            const noLegend = { legend: { display: false } };
            const gridY = { display: false };
            const tick = { color: '#d1d4dc' };

            // 1. Summary bars
            const sumData = P.summary || [];
            safe('summaryBarChart', has(sumData), 'No summary data returned by the CFTC API.', () => {
                new Chart(document.getElementById('summaryBarChart'), {
                    type: 'bar',
                    data: {
                        labels: sumData.map(i => i.symbol),
                        datasets: [
                            { label: 'Long %', data: sumData.map(i => i.long_pct), backgroundColor: '#333dc5', borderRadius: 2, barPercentage: 0.85, categoryPercentage: 0.85 },
                            { label: 'Short %', data: sumData.map(i => i.short_pct), backgroundColor: '#e65654', borderRadius: 2, barPercentage: 0.85, categoryPercentage: 0.85 }
                        ]
                    },
                    options: {
                        responsive: true, maintainAspectRatio: false,
                        scales: {
                            x: { stacked: true, grid: { display: false }, ticks: { color: '#d1d4dc', font: { size: 11 } } },
                            y: { stacked: true, max: 100, grid: gridY, ticks: { color: '#d1d4dc', callback: v => v + '%', font: { size: 11 } } }
                        },
                        plugins: noLegend
                    }
                });
            });

            // 2. History
            const hist = P.history || {};
            safe('cotHistoryChart', has(hist.labels), 'No history returned for this currency.', () => {
                new Chart(document.getElementById('cotHistoryChart'), {
                    type: 'bar',
                    data: {
                        labels: hist.labels,
                        datasets: [
                            { type: 'bar', label: 'Long Positions', data: hist.longs, backgroundColor: '#333dc5', stack: 'stack0', order: 2 },
                            { type: 'bar', label: 'Short Positions', data: hist.shorts, backgroundColor: '#e65654', stack: 'stack0', order: 2 },
                            { type: 'line', label: 'Long %', data: hist.long_pct, borderColor: '#ffe600', borderWidth: 2, pointRadius: 0, yAxisID: 'yPercentage', order: 1 }
                        ]
                    },
                    options: {
                        responsive: true, maintainAspectRatio: false,
                        scales: {
                            x: { stacked: true, grid: { display: false }, ticks: { color: '#d1d4dc', maxTicksLimit: 10 } },
                            y: { stacked: true, grid: gridY, ticks: tick },
                            yPercentage: { position: 'right', min: 0, max: 100, grid: { drawOnChartArea: false }, ticks: { color: '#ffe600', callback: v => v + '%' } }
                        },
                        plugins: noLegend
                    }
                });
            });

            // 3. COT index
            const idx = P.index || {};
            safe('cotIndexChart', has(idx.labels), 'Not enough history to compute the COT index.', () => {
                new Chart(document.getElementById('cotIndexChart'), {
                    type: 'line',
                    data: {
                        labels: idx.labels,
                        datasets: [
                            { label: 'COT Index 6 Month', data: idx.index_6m, borderColor: '#ffffff', borderWidth: 2, pointRadius: 0 },
                            { label: 'COT Index 36 Month', data: idx.index_36m, borderColor: '#ffe600', borderWidth: 2, pointRadius: 0 }
                        ]
                    },
                    options: {
                        responsive: true, maintainAspectRatio: false,
                        scales: {
                            x: { grid: { display: false }, ticks: { color: '#d1d4dc', maxTicksLimit: 8 } },
                            y: { min: 0, max: 100, grid: gridY, ticks: { color: '#d1d4dc', callback: v => v + '%' } }
                        },
                        plugins: noLegend
                    },
                    plugins: [extremasBackgroundPlugin]
                });
            });

            // 4. Legacy net positions
            const leg = P.legacy || {};
            safe('legacyNetChart', has(leg.labels), 'No Legacy data returned for this currency.', () => {
                new Chart(document.getElementById('legacyNetChart'), {
                    type: 'line',
                    data: {
                        labels: leg.labels,
                        datasets: [
                            { label: 'Commercials', data: leg.commercials, borderColor: '#ef4444', borderWidth: 2, pointRadius: 0 },
                            { label: 'Large Specs', data: leg.large_specs, borderColor: '#22c55e', borderWidth: 2, pointRadius: 0 },
                            { label: 'Small Traders', data: leg.small_traders, borderColor: '#3b82f6', borderWidth: 2, pointRadius: 0 }
                        ]
                    },
                    options: {
                        responsive: true, maintainAspectRatio: false,
                        scales: {
                            x: { grid: { display: false }, ticks: { color: '#d1d4dc', maxTicksLimit: 8 } },
                            y: { grid: gridY, ticks: tick }
                        },
                        plugins: noLegend
                    }
                });
            });

            // 5. TFF net positions
            const tff = P.tff || {};
            safe('tffNetChart', has(tff.labels), 'No TFF data returned for this currency.', () => {
                new Chart(document.getElementById('tffNetChart'), {
                    type: 'line',
                    data: {
                        labels: tff.labels,
                        datasets: [
                            { label: 'Dealers', data: tff.dealers, borderColor: '#ef4444', borderWidth: 2, pointRadius: 0 },
                            { label: 'Asset Managers', data: tff.asset_managers, borderColor: '#22c55e', borderWidth: 2, pointRadius: 0 },
                            { label: 'Leveraged Funds', data: tff.leveraged_funds, borderColor: '#3b82f6', borderWidth: 2, pointRadius: 0 },
                            { label: 'Other Reportables', data: tff.other_reportables, borderColor: '#ffe600', borderWidth: 2, pointRadius: 0 }
                        ]
                    },
                    options: {
                        responsive: true, maintainAspectRatio: false,
                        scales: {
                            x: { grid: { display: false }, ticks: { color: '#d1d4dc', maxTicksLimit: 8 } },
                            y: { grid: gridY, ticks: tick }
                        },
                        plugins: noLegend
                    }
                });
            });
        }

        // Load Chart.js from the first CDN that works
        function loadChartJs(urls) {
            if (!urls.length) {
                CHART_IDS.forEach(id => setMsg(id, 'Chart.js could not be loaded (CDN blocked or offline).'));
                return;
            }
            const s = document.createElement('script');
            s.src = urls[0];
            s.onload = boot;
            s.onerror = () => loadChartJs(urls.slice(1));
            document.head.appendChild(s);
        }
        loadChartJs(CHARTJS_URLS);
        fitFrame(); setTimeout(fitFrame, 300); setTimeout(fitFrame, 1500);
    </script>
</body>
</html>
"""

cot_dashboard_html = (
    cot_dashboard_html.replace("__PAYLOAD_JSON__", payload_json)
    .replace("__CHARTJS_URLS__", json.dumps(CHARTJS_URLS))
    .replace("#25262e", PANEL_GREY)   # charts/tables keep their layout; only the panel colour follows the page card
)

# one separate block (frame) per chart / table, so each sits on its own panel with black between them
BLOCK_HEIGHTS = [305, 470, 470, 470, 500, 560]   # summary, history, COT index, legacy net, TFF net, table (frames auto-fit)
for _i, _h in enumerate(BLOCK_HEIGHTS):
  st.components.v1.html(cot_dashboard_html.replace("__ONLY__", str(_i)), height=_h, scrolling=False)