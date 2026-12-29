from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from bs4 import BeautifulSoup
import requests
from selenium import webdriver
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
import streamlit as st

st.set_page_config(
    page_title="Retail Sentiment",
    layout="wide",
)

PANEL_GREY = "#0F0F0F"
PAGE_BG = "#000000"
DB_FILE = "weekly_analysis.db"
PC_SENTIMENT_CACHE = Path(__file__).resolve().parent / "retail_sentiment_cache.json"
FXBF_URL = "https://fxbankforecast.com/retail-positioning"
MYFXBOOK_URL = "https://www.myfxbook.com/community/outlook"

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

st.markdown(
    f"""
<style>
.stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {{
    background-color: {PAGE_BG} !important;
    color: #ffffff;
}}
[data-testid="stHeader"] {{ background-color: transparent !important; }}
[data-testid="stMainBlockContainer"] {{
    background-color: transparent !important;
    max-width: 1500px;
    width: calc(100% - 3rem);
    margin: 2rem auto 2rem auto;
    padding: 0 !important;
}}
iframe {{ background: transparent !important; color-scheme: normal; }}
[data-testid="stVerticalBlock"] {{ gap: 12px !important; }}
[data-testid="stColumn"] {{ padding: 0 !important; }}
[data-testid="stHorizontalBlock"] {{
    gap: 8px !important;
    align-items: center;
}}
.stButton > button {{
    height: 28px !important;
    min-height: 28px !important;
    padding: 0 12px !important;
    font-size: 11.5px !important;
    font-weight: 700 !important;
    letter-spacing: 0.3px !important;
    border-radius: 4px !important;
    background-color: #222228 !important;
    color: #ffffff !important;
    border: 1px solid #35353f !important;
    white-space: nowrap !important;
}}
.stButton > button:hover {{
    background-color: #2f2f38 !important;
    border-color: #4b5563 !important;
    color: #ffffff !important;
}}
.stButton > button[kind="primary"] {{
    background-color: #2b59e6 !important;
    border-color: #2b59e6 !important;
    color: #ffffff !important;
}}
.stButton > button[kind="primary"]:hover {{
    background-color: #254ed0 !important;
    border-color: #254ed0 !important;
    color: #ffffff !important;
}}
</style>
""",
    unsafe_allow_html=True,
)


# ----------------------------------------------------------------------------
# SQLite Snapshot & Fallback Storage
# ----------------------------------------------------------------------------
def init_db():
  conn = sqlite3.connect(DB_FILE)
  try:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS retail_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_date TEXT,
            instrument TEXT,
            long_pct REAL,
            short_pct REAL,
            net_val REAL,
            price REAL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scrape_cache (
            key TEXT PRIMARY KEY,
            ts REAL,
            payload TEXT
        )
        """
    )
    conn.commit()
  finally:
    conn.close()


init_db()


def _cache_load(key):
  try:
    conn = sqlite3.connect(DB_FILE)
    try:
      row = conn.execute(
          "SELECT ts, payload FROM scrape_cache WHERE key = ?", (key,)
      ).fetchone()
    finally:
      conn.close()
    if row:
      return float(row[0]), json.loads(row[1])
  except Exception:
    pass
  return None


def _cache_save(key, payload):
  try:
    conn = sqlite3.connect(DB_FILE)
    try:
      conn.execute(
          (
              "INSERT OR REPLACE INTO scrape_cache (key, ts, payload) "
              "VALUES (?, ?, ?)"
          ),
          (key, time.time(), json.dumps(payload)),
      )
      conn.commit()
    finally:
      conn.close()
  except Exception:
    pass


@st.cache_resource
def _scrape_lock():
  return threading.Lock()


# ----------------------------------------------------------------------------
# Browser & Parsing Helpers
# ----------------------------------------------------------------------------
def _make_driver(load_timeout=25):
  options = Options()
  options.add_argument("--headless")
  options.add_argument("--disable-gpu")
  options.add_argument("--no-sandbox")
  options.add_argument("--disable-dev-shm-usage")
  options.add_argument("--blink-settings=imagesEnabled=false")
  options.add_argument("--disable-blink-features=AutomationControlled")
  options.add_argument(f"user-agent={_HTTP_HEADERS['User-Agent']}")
  options.page_load_strategy = "eager"
  options.add_experimental_option("excludeSwitches", ["enable-logging"])
  driver = webdriver.Chrome(options=options)
  driver.set_page_load_timeout(load_timeout)
  driver.set_script_timeout(load_timeout)
  return driver


def _safe_quit(driver):
  if driver is None:
    return
  try:
    driver.quit()
  except Exception:
    try:
      driver.service.process.kill()
    except Exception:
      pass


def _safe_get(driver, url):
  try:
    driver.get(url)
  except TimeoutException:
    try:
      driver.execute_script("window.stop();")
    except Exception:
      pass


def _clamp_pct(v):
  try:
    x = float(v)
  except (TypeError, ValueError):
    return None
  if x != x or x in (float("inf"), float("-inf")):
    return None
  return max(0.0, min(100.0, round(x, 2)))


_FX_MAJORS = {"EUR", "GBP", "USD", "JPY", "CHF", "CAD", "AUD", "NZD"}

_KNOWN_SYMBOLS = {
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD",
    "EURGBP", "EURJPY", "EURCHF", "EURCAD", "EURAUD", "EURNZD", "EURSEK",
    "EURNOK", "EURTRY", "GBPJPY", "GBPCHF", "GBPCAD", "GBPAUD", "GBPNZD",
    "AUDJPY", "AUDCHF", "AUDCAD", "AUDNZD", "NZDJPY", "NZDCHF", "NZDCAD",
    "CADJPY", "CADCHF", "CHFJPY", "XAUUSD", "XAGUSD", "XPTUSD", "XPDUSD",
    "WTIUSD", "BRENTUSD", "USOIL", "UKOIL", "NATGAS", "GOLD", "SILVER",
    "COPPER", "SPX500", "NAS100", "NASDAQ", "DOW", "US30", "US500", "US100",
    "DAX", "UK100", "NIKKEI", "RUSSELL", "FTSE", "CAC", "HK50", "JP225",
    "BTCUSD", "ETHUSD",
}


def _infer_category(sym):
  s = sym.upper().replace("/", "")
  if any(k in s for k in ("XAU", "XAG", "XPT", "XPD", "GOLD", "SILVER", "COPPER", "PLATINUM", "PALLADIUM")):
    return "Metals"
  if any(k in s for k in ("OIL", "WTI", "BRENT", "NATGAS")):
    return "Energy"
  if any(k in s for k in ("SPX", "NAS", "DAX", "DOW", "US30", "US500", "US100", "NIKKEI", "UK100", "RUSSELL", "FTSE", "CAC", "HK50", "JP225")):
    return "Indices"
  if any(k in s for k in ("BTC", "ETH", "SOL", "XRP")):
    return "Crypto"
  if len(s) == 6 and s.isalpha():
    return (
        "Major Currency Pairs"
        if s[:3] in _FX_MAJORS and s[3:] in _FX_MAJORS
        else "Exotic Pairs"
    )
  return "Other"


def _contrarian_signal(long_pct, short_pct):
  """Only 50.0 / 50.0 is Neutral; any other split is a contrarian signal."""
  if abs(long_pct - 50.0) < 0.01 and abs(short_pct - 50.0) < 0.01:
    return {
        "code": "NEUTRAL",
        "label": "Neutral",
        "tone": "neutral",
    }
  if long_pct > 50.0:
    return {
        "code": "BEARISH",
        "label": "Contrarian Short",
        "tone": "bearish",
    }
  return {
      "code": "BULLISH",
      "label": "Contrarian Long",
      "tone": "bullish",
  }


def _extract_symbol_from_text(text):
  m_slash = re.search(r"\b([A-Z]{3,6}\s*/\s*[A-Z]{3,4})\b", text.upper())
  if m_slash:
    raw = m_slash.group(1).replace(" ", "")
    return raw, raw.replace("/", "")

  upper_tokens = re.findall(r"\b[A-Z0-9]{3,8}\b", text.upper())
  for tok in upper_tokens:
    if tok in _KNOWN_SYMBOLS:
      return tok, tok
  for tok in upper_tokens:
    if len(tok) == 6 and tok.isalpha() and (tok[:3] in _FX_MAJORS or tok[3:] in _FX_MAJORS):
      return f"{tok[:3]}/{tok[3:]}", tok
  return "", ""


def _finalize_item(inst, sym, lp, sp):
  if not sym or lp is None or sp is None:
    return None
  total = lp + sp
  if total > 0 and abs(total - 100.0) > 0.05:
    lp = round((lp / total) * 100.0, 2)
    sp = round(100.0 - lp, 2)
  else:
    lp = round(lp, 2)
    sp = round(100.0 - lp, 2)
  sig = _contrarian_signal(lp, sp)
  return {
      "instrument": inst or sym,
      "symbol": sym,
      "name": inst or sym,
      "category": _infer_category(sym),
      "long_pct": lp,
      "short_pct": sp,
      "signal": sig["code"],
      "signal_label": sig["label"],
      "signal_tone": sig["tone"],
  }


# ----------------------------------------------------------------------------
# Source 1: FXBankForecast Scraper
# ----------------------------------------------------------------------------
def _extract_fxbf_percentages(text):
  low = text.lower()
  m_l = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:long|bullish)", low)
  m_s = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:short|bearish)", low)
  lp = _clamp_pct(m_l.group(1)) if m_l else None
  sp = _clamp_pct(m_s.group(1)) if m_s else None

  if lp is None and sp is None:
    pcts = [_clamp_pct(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", low)]
    pcts = [p for p in pcts if p is not None]
    if len(pcts) >= 2:
      lp, sp = pcts[0], pcts[1]
      if abs((lp + sp) - 100.0) > 2.0:
        sp = round(100.0 - lp, 2)
    elif len(pcts) == 1:
      lp = pcts[0]
      sp = round(100.0 - lp, 2)
  elif lp is not None and sp is None:
    sp = round(100.0 - lp, 2)
  elif sp is not None and lp is None:
    lp = round(100.0 - sp, 2)

  return lp, sp


def _parse_fxbf_html(html):
  soup = BeautifulSoup(html, "html.parser")
  for bad in soup(["script", "style", "noscript"]):
    bad.decompose()

  candidates = []
  for tr in soup.find_all("tr"):
    cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
    if len(cells) >= 2:
      candidates.append(" | ".join(cells))

  for el in soup.find_all(["article", "li", "div"]):
    txt = el.get_text(" ", strip=True)
    if 8 <= len(txt) <= 240 and "%" in txt and ("long" in txt.lower() or "short" in txt.lower()):
      candidates.append(txt)

  items, seen = [], set()
  for blob in candidates:
    inst, sym = _extract_symbol_from_text(blob)
    if not sym or sym in seen:
      continue
    lp, sp = _extract_fxbf_percentages(blob)
    item = _finalize_item(inst, sym, lp, sp)
    if item:
      seen.add(sym)
      items.append(item)

  items.sort(key=lambda x: (-x["long_pct"], x["symbol"]))
  return items


def _fetch_fxbf_http():
  try:
    res = requests.get(FXBF_URL, headers=_HTTP_HEADERS, timeout=15)
    if res.status_code == 200 and res.text:
      return _parse_fxbf_html(res.text)
  except Exception:
    pass
  return []


def _fetch_fxbf_selenium():
  driver = None
  try:
    driver = _make_driver(load_timeout=25)
    _safe_get(driver, FXBF_URL)
    WebDriverWait(driver, 15).until(
        EC.presence_of_element_located((By.TAG_NAME, "body"))
    )
    driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
    time.sleep(1.5)
    return _parse_fxbf_html(driver.page_source)
  finally:
    _safe_quit(driver)


def scrape_fxbf_fresh():
  with ThreadPoolExecutor(max_workers=1) as ex:
    http_items = ex.submit(_fetch_fxbf_http).result()
  if http_items:
    return {"status": "Success", "method": "HTTP", "items": http_items}
  try:
    browser_items = _fetch_fxbf_selenium()
    if browser_items:
      return {"status": "Success", "method": "Headless Chrome", "items": browser_items}
    return {"status": "Empty", "method": "Headless Chrome", "items": [], "message": "No retail rows detected on FXBankForecast."}
  except Exception as e:
    return {"status": "Error", "method": "Headless Chrome", "items": [], "message": str(e)}


# ----------------------------------------------------------------------------
# Source 2: Myfxbook Community Outlook Scraper
# ----------------------------------------------------------------------------
def _parse_myfxbook_row(tr):
  """Parse a Myfxbook outlook row (Shorts vs Longs bar, data attributes, or percentages)."""
  raw_html = str(tr)
  cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
  blob = " | ".join(cells)
  inst, sym = _extract_symbol_from_text(blob)
  if not sym:
    inst, sym = _extract_symbol_from_text(raw_html)
  if not sym:
    return None

  for attr_l, attr_s in [
      ("data-long", "data-short"),
      ("data-longs", "data-shorts"),
      ("data-buy", "data-sell"),
  ]:
    for tag in [tr] + tr.find_all(True):
      if tag.has_attr(attr_l) or tag.has_attr(attr_s):
        lp = _clamp_pct(tag.get(attr_l)) if tag.has_attr(attr_l) else None
        sp = _clamp_pct(tag.get(attr_s)) if tag.has_attr(attr_s) else None
        if lp is not None and sp is None:
          sp = round(100.0 - lp, 2)
        elif sp is not None and lp is None:
          lp = round(100.0 - sp, 2)
        if lp is not None and sp is not None:
          return _finalize_item(inst, sym, lp, sp)

  low = blob.lower()
  m_l = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:long|longs|bullish)", low)
  m_s = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:short|shorts|bearish)", low)
  lp = _clamp_pct(m_l.group(1)) if m_l else None
  sp = _clamp_pct(m_s.group(1)) if m_s else None
  if lp is not None or sp is not None:
    if lp is None:
      lp = round(100.0 - sp, 2)
    if sp is None:
      sp = round(100.0 - lp, 2)
    return _finalize_item(inst, sym, lp, sp)

  widths = []
  for styled in tr.find_all(True):
    st_attr = (styled.get("style") or "").lower()
    m_w = re.search(r"width\s*:\s*(\d+(?:\.\d+)?)\s*%", st_attr)
    if m_w:
      val = _clamp_pct(m_w.group(1))
      if val is not None and 0.0 <= val <= 100.0:
        widths.append((styled, val))

  if len(widths) >= 2:
    sp, lp = widths[0][1], widths[1][1]
    return _finalize_item(inst, sym, lp, sp)

  return None


def _parse_myfxbook_html(html):
  soup = BeautifulSoup(html, "html.parser")
  items, seen = [], set()
  for tr in soup.find_all("tr"):
    item = _parse_myfxbook_row(tr)
    if item and item["symbol"] not in seen:
      seen.add(item["symbol"])
      items.append(item)

  items.sort(key=lambda x: (-x["long_pct"], x["symbol"]))
  return items


def _fetch_myfxbook_selenium():
  driver = None
  try:
    driver = _make_driver(load_timeout=25)
    _safe_get(driver, MYFXBOOK_URL)
    WebDriverWait(driver, 15).until(
        EC.presence_of_element_located((By.TAG_NAME, "body"))
    )
    driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
    time.sleep(2.0)
    return _parse_myfxbook_html(driver.page_source)
  finally:
    _safe_quit(driver)


def _fetch_myfxbook_http():
  try:
    res = requests.get(MYFXBOOK_URL, headers=_HTTP_HEADERS, timeout=15)
    if res.status_code == 200 and res.text:
      return _parse_myfxbook_html(res.text)
  except Exception:
    pass
  return []


def scrape_myfxbook_fresh():
  try:
    browser_items = _fetch_myfxbook_selenium()
    if browser_items:
      return {"status": "Success", "method": "Headless Chrome", "items": browser_items}
  except Exception as e:
    browser_err = str(e)
  else:
    browser_err = "No rows parsed from Myfxbook DOM."

  with ThreadPoolExecutor(max_workers=1) as ex:
    http_items = ex.submit(_fetch_myfxbook_http).result()
  if http_items:
    return {"status": "Success", "method": "HTTP", "items": http_items}

  return {
      "status": "Error",
      "method": "Headless Chrome",
      "items": [],
      "message": f"Could not parse Myfxbook outlook rows ({browser_err}).",
  }


# ----------------------------------------------------------------------------
# Interchangeable Loader & Snapshot Persistence
# ----------------------------------------------------------------------------
SOURCES = {
    "FXBankForecast": {
        "scraper": scrape_fxbf_fresh,
        "cache_key": "fresh_retail_fxbf_v1",
        "url_label": "fxbankforecast.com/retail-positioning",
    },
    "Myfxbook": {
        "scraper": scrape_myfxbook_fresh,
        "cache_key": "fresh_retail_myfxbook_v1",
        "url_label": "myfxbook.com/community/outlook",
    },
}


def _read_pc_sentiment_cache(source_name):
  if not PC_SENTIMENT_CACHE.exists():
    return None
  try:
    data = json.loads(PC_SENTIMENT_CACHE.read_text(encoding="utf-8"))
    entry = data.get(source_name)
    if entry and entry.get("items"):
      out = dict(entry)
      out["source_name"] = source_name
      out["source_url"] = out.get("source_url") or SOURCES[source_name]["url_label"]
      out["from_pc_cache"] = True
      out["stale"] = False
      return out
  except Exception:
    pass
  return None


def load_retail_by_source(source_name, force_live=False):
  cfg = SOURCES[source_name]
  cache_key = cfg["cache_key"]

  # 1. Prefer PC-fetched JSON committed to the repo
  if not force_live:
    pc_hit = _read_pc_sentiment_cache(source_name)
    if pc_hit:
      return pc_hit

  # 2. Online/NO_BROWSER mode: use DB cache instead of launching Chrome
  if os.getenv("NO_BROWSER") and not force_live:
    hit = _cache_load(cache_key)
    if hit and hit[1].get("items"):
      stale = dict(hit[1])
      stale["source_name"] = source_name
      stale["source_url"] = stale.get("source_url") or cfg["url_label"]
      stale["from_pc_cache"] = False
      stale["stale"] = True
      stale["loaded_at"] = hit[0]
      return stale

  # 3. Fallback live scrape (manual button or local dev)
  with _scrape_lock():
    res = cfg["scraper"]()
    now_ts = time.time()
    if res.get("status") == "Success" and res.get("items"):
      _cache_save(cache_key, res)
      res["source_name"] = source_name
      res["source_url"] = cfg["url_label"]
      res["from_pc_cache"] = False
      res["stale"] = False
      res["loaded_at"] = now_ts
      return res

    hit = _cache_load(cache_key)
    if hit and hit[1].get("items"):
      stale = dict(hit[1])
      stale["source_name"] = source_name
      stale["source_url"] = stale.get("source_url") or cfg["url_label"]
      stale["from_pc_cache"] = False
      stale["stale"] = True
      stale["loaded_at"] = hit[0]
      return stale

    res["source_name"] = source_name
    res["source_url"] = cfg["url_label"]
    res["from_pc_cache"] = False
    res["stale"] = False
    res["loaded_at"] = now_ts
    return res


def save_retail_snapshot(items, source_name):
  if not items:
    return
  today_str = datetime.now().strftime("%b %d, %Y")
  conn = sqlite3.connect(DB_FILE)
  try:
    cur = conn.cursor()
    for it in items:
      inst = f"{it.get('instrument') or it.get('symbol')} [{source_name}]"
      cur.execute(
          (
              "SELECT COUNT(*) FROM retail_history "
              "WHERE record_date = ? AND instrument = ?"
          ),
          (today_str, inst),
      )
      if cur.fetchone()[0] == 0:
        cur.execute(
            (
                "INSERT INTO retail_history "
                "(record_date, instrument, long_pct, short_pct, net_val, price) "
                "VALUES (?, ?, ?, ?, ?, ?)"
            ),
            (
                today_str,
                inst,
                it["long_pct"],
                it["short_pct"],
                round(it["long_pct"] - it["short_pct"], 2),
                None,
            ),
        )
    conn.commit()
  finally:
    conn.close()


# ----------------------------------------------------------------------------
# Page Load & Rendering
# ----------------------------------------------------------------------------
if "retail_source" not in st.session_state:
  st.session_state.retail_source = "FXBankForecast"

if "retail_fetch_mode" not in st.session_state:
  st.session_state.retail_fetch_mode = "PC Cache"

c_fxbf, c_mfb, c_pc, c_live, _ = st.columns([0.13, 0.11, 0.11, 0.11, 0.54])
with c_fxbf:
  if st.button(
      "FXBankForecast",
      key="btn_src_fxbf",
      type="primary" if st.session_state.retail_source == "FXBankForecast" else "secondary",
  ):
    st.session_state.retail_source = "FXBankForecast"
    st.rerun()

with c_mfb:
  if st.button(
      "Myfxbook",
      key="btn_src_myfxbook",
      type="primary" if st.session_state.retail_source == "Myfxbook" else "secondary",
  ):
    st.session_state.retail_source = "Myfxbook"
    st.rerun()

with c_pc:
  if st.button(
      "PC Cache",
      key="btn_mode_pc",
      type="primary" if st.session_state.retail_fetch_mode == "PC Cache" else "secondary",
  ):
    st.session_state.retail_fetch_mode = "PC Cache"
    st.rerun()

with c_live:
  if st.button(
      "Live Scrape",
      key="btn_mode_live",
      type="primary" if st.session_state.retail_fetch_mode == "Live Scrape" else "secondary",
  ):
    st.session_state.retail_fetch_mode = "Live Scrape"
    st.rerun()

selected_source = st.session_state.retail_source
force_live = st.session_state.retail_fetch_mode == "Live Scrape"

data_res = load_retail_by_source(selected_source, force_live=force_live)
items = data_res.get("items") or []

if data_res.get("status") == "Success" and items and not data_res.get("stale"):
  save_retail_snapshot(items, selected_source)

if data_res.get("status") != "Success" or not items:
  st.error(
      data_res.get("message")
      or f"Could not load retail positioning data for {SOURCES[selected_source]['url_label']}."
  )
  st.stop()

loaded_at_ms = int((data_res.get("loaded_at") or time.time()) * 1000)
source_label = (
    f"{data_res.get('source_url') or SOURCES[selected_source]['url_label']} "
    f"({'PC Cache' if data_res.get('from_pc_cache') else 'Stale DB Cache' if data_res.get('stale') else data_res.get('method', 'Live')})"
)

payload_json = json.dumps(
    {
        "items": items,
        "source_url": source_label,
        "loaded_at_ms": loaded_at_ms,
    },
    allow_nan=False,
).replace("</", "<\\/")

retail_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0;
    padding: 0;
    background: transparent !important;
    color: #f3f4f6;
    font-family: Roboto, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  }}
  .panel {{
    background: {PANEL_GREY};
    border-radius: 8px;
    padding: 14px 18px 18px 18px;
    border: 1px solid #1e1e24;
  }}

  .top-bar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
    padding-bottom: 10px;
    border-bottom: 1px solid #222229;
  }}
  .page-title {{
    font-size: 20px;
    font-weight: 700;
    color: #ffffff;
    letter-spacing: 0.2px;
    white-space: nowrap;
  }}
  .meta-group {{
    display: flex;
    align-items: center;
    gap: 28px;
    flex-wrap: wrap;
  }}
  .meta-box {{
    text-align: center;
    line-height: 1.25;
  }}
  .meta-lbl {{
    font-size: 11.5px;
    font-weight: 600;
    color: #d1d5db;
  }}
  .meta-val {{
    font-size: 11px;
    color: #9ca3af;
    font-variant-numeric: tabular-nums;
  }}
  .actions-group {{
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }}
  .action-btn {{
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
  }}
  .action-btn:hover {{
    background: #2f2f38;
    color: #ffffff;
  }}
  .action-btn.active {{
    background: #22375c;
    border-color: #3b82f6;
    color: #ffffff;
  }}
  .select-wrap {{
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
  }}
  .select-wrap select {{
    background: transparent;
    color: #ffffff;
    border: none;
    outline: none;
    font-size: 11.5px;
    font-weight: 600;
    cursor: pointer;
    max-width: 215px;
  }}
  .select-wrap select option {{
    background: #18181d;
    color: #ffffff;
  }}

  .sub-bar {{
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 12px;
    flex-wrap: wrap;
    padding: 10px 2px 10px 2px;
    font-size: 12px;
  }}

  .legend-right {{
    display: flex;
    align-items: center;
    gap: 14px;
    flex-wrap: wrap;
    font-size: 11px;
    color: #9ca3af;
  }}
  .sw-item {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    color: #d1d5db;
  }}
  .sw-box {{
    width: 10px;
    height: 10px;
    border-radius: 2px;
    display: inline-block;
  }}

  .info-banner {{
    display: none;
    background: #17171d;
    border-left: 3px solid #3b82f6;
    color: #d1d5db;
    font-size: 11.5px;
    padding: 8px 12px;
    margin: 0 0 10px 0;
    border-radius: 0 4px 4px 0;
  }}

  .rows-wrap {{
    display: flex;
    flex-direction: column;
    gap: 5px;
  }}
  .bar-row {{
    display: grid;
    grid-template-columns: 108px 1fr;
    align-items: center;
    gap: 8px;
    cursor: pointer;
    border-radius: 3px;
    transition: opacity 0.15s ease;
  }}
  .bar-row.dimmed {{
    opacity: 0.42;
  }}
  .bar-row.selected .sym-tag {{
    box-shadow: inset 0 0 0 1.5px #ffffff;
  }}
  .sym-tag {{
    height: 24px;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 11.5px;
    font-weight: 700;
    color: #ffffff;
    border-radius: 2px;
    letter-spacing: 0.3px;
    padding: 0 6px;
    white-space: nowrap;
  }}
  .sym-crowded-long {{ background: #dc3514; }}
  .sym-crowded-short {{ background: #2952d9; }}
  .sym-balanced {{ background: #595c63; }}

  .track-wrap {{
    position: relative;
    height: 24px;
    background: #141418;
    border-radius: 2px;
    overflow: hidden;
    display: flex;
    align-items: stretch;
  }}
  .bar-stack {{
    position: relative;
    height: 100%;
    display: flex;
    align-items: stretch;
    width: 100%;
  }}
  .long-seg {{
    position: relative;
    height: 100%;
    background: #2b59e6;
    display: flex;
    align-items: center;
    justify-content: flex-end;
    padding: 0 6px;
    font-size: 11px;
    font-weight: 700;
    color: #ffffff;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    min-width: 0;
  }}
  .long-seg.full-bar {{
    justify-content: flex-start;
  }}
  .short-seg {{
    position: relative;
    height: 100%;
    background: #f0645c;
    display: flex;
    align-items: center;
    justify-content: flex-end;
    padding: 0 6px;
    font-size: 11px;
    font-weight: 700;
    color: #ffffff;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    min-width: 0;
  }}
  .seg-inner-text {{
    overflow: hidden;
    text-overflow: clip;
  }}
  .callout-lbl {{
    position: absolute;
    top: 50%;
    transform: translateY(-50%);
    font-size: 11px;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    pointer-events: none;
    z-index: 2;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.85);
  }}
</style>
</head>
<body>
<div class="panel">
  <div class="top-bar">
    <div class="page-title">Retail Sentiment</div>

    <div class="meta-group">
      <div class="meta-box">
        <div class="meta-lbl">Last Update</div>
        <div class="meta-val" id="lastUpdateVal">--</div>
      </div>
    </div>

    <div class="actions-group">
      <button class="action-btn" id="helpBtn" type="button" onclick="toggleHelp()">Help</button>
      <button class="action-btn" id="sortBtn" type="button" onclick="toggleSort()">Sort: Long %</button>
      <label class="select-wrap" for="categorySelect">
        <span>Category:</span>
        <select id="categorySelect" onchange="onCategoryChange(this.value)"></select>
      </label>
      <label class="select-wrap" for="symbolSelect">
        <span>Symbol:</span>
        <select id="symbolSelect" onchange="onSymbolChange(this.value)"></select>
      </label>
    </div>
  </div>

  <div class="info-banner" id="infoBanner">
    Loaded from <code id="bannerSourceUrl"></code> (PC cache first when available).
    Only an exact <strong>50% / 50%</strong> split is <strong>Neutral</strong>; any other split is treated as a contrarian signal (Long &gt; 50% vs Short &gt; 50%).
  </div>

  <div class="sub-bar">
    <div class="legend-right">
      <span class="sw-item"><span class="sw-box" style="background:#2b59e6;"></span>Retail Long %</span>
      <span class="sw-item"><span class="sw-box" style="background:#f0645c;"></span>Retail Short %</span>
      <span class="sw-item"><span class="sw-box" style="background:#dc3514;"></span>Crowded Long</span>
      <span class="sw-item"><span class="sw-box" style="background:#2952d9;"></span>Crowded Short</span>
    </div>
  </div>

  <div class="rows-wrap" id="rowsContainer"></div>
</div>

<script>
const CFG = {payload_json};
const ALL_ITEMS = CFG.items || [];

let selectedCategory = "ALL";
let selectedSymbol = "";
let sortMode = "long_desc";

function fmtPct(v) {{
  const n = Number(v || 0);
  if (Math.abs(n - Math.round(n)) < 0.005) return Math.round(n) + "%";
  return n.toFixed(2).replace(/\\.?0+$/, "") + "%";
}}

function symBadgeClass(item) {{
  if (Math.abs(item.long_pct - 50) < 0.01) return "sym-balanced";
  if (item.long_pct > 50) return "sym-crowded-long";
  return "sym-crowded-short";
}}

function contrarianRank(item) {{
  return Math.abs(item.long_pct - 50);
}}

function filteredItems() {{
  let list = selectedCategory === "ALL"
    ? ALL_ITEMS.slice()
    : ALL_ITEMS.filter(it => it.category === selectedCategory);

  if (sortMode === "contrarian") {{
    list.sort((a, b) => contrarianRank(b) - contrarianRank(a) || b.long_pct - a.long_pct);
  }} else {{
    list.sort((a, b) => b.long_pct - a.long_pct || a.symbol.localeCompare(b.symbol));
  }}
  return list;
}}

function syncSymbolDropdown(list) {{
  const sSel = document.getElementById("symbolSelect");
  const prev = selectedSymbol;
  const optionsHtml =
    `<option value="">All Visible (${{list.length}})</option>` +
    list.map(it =>
      `<option value="${{it.symbol}}" ${{it.symbol === selectedSymbol ? "selected" : ""}}>${{it.symbol}} — ${{it.name}}</option>`
    ).join("");
  sSel.innerHTML = optionsHtml;
  if (prev && !list.some(it => it.symbol === prev)) {{
    selectedSymbol = "";
    sSel.value = "";
  }}
}}

function renderBarsHtml(longWidth, shortWidth) {{
  const lw = Math.max(0, Math.min(100, Number(longWidth) || 0));
  const sw = Math.max(0, Math.min(100, Number(shortWidth) || 0));

  const hasLong = lw > 0.01;
  const hasShort = sw > 0.01;
  const isFullLong = lw >= 99.99;
  const isFullShort = sw >= 99.99;

  const longInside = hasLong && lw >= 5 ? `<span class="seg-inner-text">${{fmtPct(lw)}}</span>` : "";
  const shortInside = hasShort && sw >= 5 ? `<span class="seg-inner-text">${{fmtPct(sw)}}</span>` : "";

  let bars = "";
  if (hasLong) {{
    bars += `<div class="long-seg ${{isFullLong ? "full-bar" : ""}}" style="width:${{lw}}%;">${{longInside}}</div>`;
  }}
  if (hasShort) {{
    bars += `<div class="short-seg" style="width:${{sw}}%;">${{shortInside}}</div>`;
  }}

  let callouts = "";
  if (!hasLong && !isFullShort) {{
    callouts += `<span class="callout-lbl" style="left:6px;color:#e5e7eb;">0%</span>`;
  }} else if (hasLong && lw < 5) {{
    callouts += `<span class="callout-lbl" style="left:calc(${{lw}}% + 6px);color:#93c5fd;">${{fmtPct(lw)}}</span>`;
  }}

  if (!hasShort && !isFullLong) {{
    callouts += `<span class="callout-lbl" style="right:6px;color:#e5e7eb;">0%</span>`;
  }} else if (hasShort && sw < 5) {{
    callouts += `<span class="callout-lbl" style="right:calc(${{sw}}% + 6px);color:#fca5a5;">${{fmtPct(sw)}}</span>`;
  }}

  return `
    <div class="bar-stack">
      ${{bars}}
      ${{callouts}}
    </div>
  `;
}}

function renderRows() {{
  const list = filteredItems();
  syncSymbolDropdown(list);

  const container = document.getElementById("rowsContainer");
  if (!list.length) {{
    container.innerHTML = `<div style="padding:20px;color:#9ca3af;font-size:12px;">No symbols in this category.</div>`;
    return;
  }}

  container.innerHTML = list.map(it => {{
    const isSelected = selectedSymbol === it.symbol;
    const isDimmed = Boolean(selectedSymbol) && !isSelected;
    const longWidth = Math.max(0, Math.min(100, it.long_pct));
    const shortWidth = Math.max(0, Math.min(100, it.short_pct));

    return `
      <div class="bar-row ${{isSelected ? "selected" : ""}} ${{isDimmed ? "dimmed" : ""}}"
           onclick="onRowClick('${{it.symbol}}')"
           title="${{it.symbol}} (${{it.name}}) — Long ${{it.long_pct.toFixed(2)}}% / Short ${{it.short_pct.toFixed(2)}}% | ${{it.signal_label}}">
        <div class="sym-tag ${{symBadgeClass(it)}}">${{it.symbol}}</div>
        <div class="track-wrap">
          ${{renderBarsHtml(longWidth, shortWidth)}}
        </div>
      </div>
    `;
  }}).join("");
}}

function initHeader() {{
  const lu = document.getElementById("lastUpdateVal");
  const dt = new Date(CFG.loaded_at_ms || Date.now());
  lu.textContent = dt.toLocaleString("en-US", {{
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit"
  }});
  document.getElementById("bannerSourceUrl").textContent = CFG.source_url || "";

  const cats = Array.from(new Set(ALL_ITEMS.map(it => it.category)));
  const cSel = document.getElementById("categorySelect");
  cSel.innerHTML =
    `<option value="ALL">All Categories (${{ALL_ITEMS.length}})</option>` +
    cats.map(c => `<option value="${{c}}">${{c}}</option>`).join("");
}}

function onCategoryChange(cat) {{
  selectedCategory = cat;
  renderRows();
}}

function onSymbolChange(sym) {{
  selectedSymbol = sym;
  renderRows();
}}

function onRowClick(sym) {{
  selectedSymbol = selectedSymbol === sym ? "" : sym;
  renderRows();
}}

function toggleSort() {{
  sortMode = sortMode === "long_desc" ? "contrarian" : "long_desc";
  const btn = document.getElementById("sortBtn");
  btn.textContent = sortMode === "long_desc" ? "Sort: Long %" : "Sort: Contrarian";
  btn.classList.toggle("active", sortMode === "contrarian");
  renderRows();
}}

function toggleHelp() {{
  const banner = document.getElementById("infoBanner");
  const btn = document.getElementById("helpBtn");
  const open = banner.style.display === "block";
  banner.style.display = open ? "none" : "block";
  btn.classList.toggle("active", !open);
}}

initHeader();
renderRows();
</script>
</body>
</html>
"""

panel_height = max(440, 175 + len(items) * 29)
st.components.v1.html(
    retail_html,
    height=panel_height,
    scrolling=False,
)