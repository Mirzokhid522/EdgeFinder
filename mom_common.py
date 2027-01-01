import ast
import json
from datetime import datetime
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "pages" / "tv_mom.json"
BG = "#101010"


def template():
    """The CARD html from the CPI YoY page, read without running that page."""
    for path in ROOT.rglob("*.py"):
        src = path.read_text(encoding="utf-8-sig", errors="ignore")
        if "Consumer Price Index (CPI)" not in src or "CARD = r" not in src:
            continue
        for node in ast.parse(src).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "CARD":
                card = ast.literal_eval(node.value)
                return (card.replace("Inflation, year on year", "Change, month on month")
                            .replace("t.autoSkip = view.many;", "t.autoSkip = true;"))
    raise RuntimeError("CPI card template not found")


def day(text):
    if not text:
        return "N/A"
    d = datetime.strptime(text[:10], "%Y-%m-%d")
    return f"{d:%b} {d.day}, {d.year}"


def render(key, title):
    st.markdown(f"""<style>
    .stApp {{ background:{BG} !important; }}
    [class*='st-key-cpisel_'] {{ display:none !important; }}
    [data-testid='stMainBlockContainer'] {{ max-width:1500px !important; }}
    </style>""", unsafe_allow_html=True)
    data = json.loads(DATA.read_text(encoding="utf-8")) if DATA.exists() else {}
    series = data.get(key, {})
    if not series:
        st.info(f"No {title} data saved yet.")
        return
    codes = [c for c in ["USD", "CAD", "EUR", "GBP", "NZD", "AUD", "JPY", "CHF"] if c in series]
    for c in codes:
        if st.button(c, key=f"cpisel_{c}"):
            st.session_state[f"mom_{key}"] = c
    code = st.session_state.get(f"mom_{key}")
    code = code if code in codes else codes[0]

    rows = sorted(series[code].items())
    forecasts = [r.get("forecast") for _, r in rows]
    upcoming = data.get("_next", {}).get(key, {}).get(code, {})
    payload = {
        "title": title, "name": title, "about": f"{title}: change from the previous period (%).",
        "labels": [f"{datetime.strptime(m, '%Y-%m'):%b %Y}" for m, _ in rows],
        "actuals": [r["actual"] for _, r in rows], "forecasts": forecasts,
        "previous": [r.get("previous") for _, r in rows], "src": ["T"] * len(rows),
        "target": None, "valueDecimals": 2, "defaultFrom": "Jan 2025", "country": code, "countries": codes,
        "scrape": False, "scrapeTE": False, "teSummary": "", "noGap": True,
        "latestRelease": day(max(r["released"] for _, r in rows)), "nextRelease": day(upcoming.get("date")),
        "unitText": "% change, month on month", "mainSource": "TradingView", "sourceLine": "TradingView",
        "nForecast": sum(f is not None for f in forecasts),
        "fetchedAt": f"{datetime.fromtimestamp(DATA.stat().st_mtime):%Y-%m-%d %H:%M}",
        "note": "Values are read from pages/tv_mom.json.",
    }
    html = template().replace("__PAGE_BG__", BG).replace("__PAYLOAD__", json.dumps(payload).replace("</", "<\\/"))
    components.html(html, height=580, scrolling=False)