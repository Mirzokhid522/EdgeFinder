import json
from datetime import datetime
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

DATA = Path(__file__).resolve().parent / "pages" / "tv_mom.json"
RED, BLUE, WHITE, GREY, GOLD = "#f05d5e", "#3b46d1", "#ffffff", "#6b7280", "#f5ab2d"


def day(text):
    return datetime.strptime(text[:10], "%Y-%m-%d").strftime("%b %d, %Y") if text else "-"


def render(key, title):
    data = json.loads(DATA.read_text(encoding="utf-8")) if DATA.exists() else {}
    series = data.get(key, {})
    if not series:
        st.info("No data saved yet.")
        return
    order = [c for c in ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"] if c in series]
    left, right = st.columns(2)
    ccy = left.selectbox("Currency", order, key=f"ccy_{key}")
    count = right.selectbox("Range", [12, 24, 36], index=1, key=f"n_{key}",
                            format_func=lambda n: f"Last {n} readings")
    rows = sorted(series[ccy].items())[-count:]

    values = [v for _, r in rows for v in (r["actual"], r.get("forecast")) if v is not None] + [0]
    step = next((s for s in (0.1, 0.2, 0.5, 1, 2, 5, 10, 50) if (max(values) - min(values)) / s <= 7), 100)
    low = int(min(values) // step) * step
    high = (int(max(values) // step) + 2) * step
    y = lambda v: 30 + (high - v) / (high - low) * 500
    slot = 1270 / len(rows)
    svg = []
    for i in range(int(round((high - low) / step)) + 1):
        v = low + i * step
        svg.append(f'<line x1="60" x2="1330" y1="{y(v)}" y2="{y(v)}" stroke="#2b2b30"/>'
                   f'<text x="50" y="{y(v) + 4}" text-anchor="end" fill="#8b8f98">{v:.1f}%</text>')
    for i, (month, r) in enumerate(rows):
        a, f = r["actual"], r.get("forecast")
        x = 60 + slot * (i + 0.5)
        colour = GREY if f is None else WHITE if abs(a - f) < 0.005 else BLUE if a > f else RED
        top = min(y(a), y(0), y(f) if f is not None else 9999)
        d = datetime.strptime(month, "%Y-%m")
        tip = f"{d:%b %Y} | actual {a}% | forecast {'-' if f is None else f'{f}%'} | released {day(r['released'])}"
        svg.append(f'<g><title>{tip}</title><rect x="{x - slot * .36}" y="{min(y(a), y(0))}" width="{slot * .72}" '
                   f'height="{max(abs(y(a) - y(0)), 2)}" fill="{colour}"/>')
        if f is not None:
            svg.append(f'<circle cx="{x}" cy="{y(f)}" r="6" fill="{GOLD}" stroke="#141414"/>'
                       f'<text x="{x}" y="{top - 25}" text-anchor="middle" fill="{GOLD}">{f:.1f}</text>')
        svg.append(f'<text x="{x}" y="{top - 10}" text-anchor="middle" fill="#fff" font-weight="700">{a:.1f}</text>'
                   f'<text x="{x}" y="555" text-anchor="middle" fill="#9ca3af">{d:%b}</text>'
                   f'<text x="{x}" y="571" text-anchor="middle" fill="#9ca3af">{d:%y}</text></g>')

    upcoming = data.get("_next", {}).get(key, {}).get(ccy, {})
    forecast = upcoming.get("forecast")
    legend = "".join(f'<span style="margin-right:18px"><b style="color:{c}">{m}</b> {t}</span>' for c, m, t in
                     ((WHITE, "■", "As expected"), (GOLD, "●", "Forecast"), (RED, "■", "Missed forecast"),
                      (BLUE, "■", "Beat forecast"), (GREY, "■", "No forecast")))
    components.html(f"""
<div style="background:#141414;border:2px solid #3f3f46;border-radius:6px;color:#e5e7eb;font-family:Arial,sans-serif">
 <div style="background:#34343a;padding:12px 18px;display:flex;justify-content:space-between;flex-wrap:wrap">
  <b style="font-size:22px">{title} · {ccy}</b>
  <span>Latest Release: <b>{day(rows[-1][1]['released'])}</b> &nbsp; Next Release: <b>{day(upcoming.get('date'))}</b>
  &nbsp; Next Forecast: <b style="color:{GOLD}">{'-' if forecast is None else f'{forecast}%'}</b></span>
 </div>
 <div style="padding:12px 18px;font-size:14px">{legend}</div>
 <svg viewBox="0 0 1350 585" width="100%" font-size="12">{''.join(svg)}</svg>
 <div style="text-align:right;padding:0 18px 10px;color:#8b8f98;font-size:12px">% change, month on month · Source: TradingView</div>
</div>""", height=720, scrolling=True)