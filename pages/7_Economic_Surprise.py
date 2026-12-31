# Economic Surprise: our own chart and gauge, built from surprise_index.json
import json
from datetime import date
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

ORDER = ["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF"]
NAMES = {"USD": "United States", "EUR": "Eurozone", "GBP": "United Kingdom", "JPY": "Japan",
         "AUD": "Australia", "CAD": "Canada", "CHF": "Switzerland"}
BLUE, RED, GREY, GOLD, BG = "#4a6cf7", "#f0474f", "#9a9da6", "#f5b400", "#131313"
LEVEL = 25  # above +25 is strong, below -25 is weak

file = Path(__file__).resolve().parents[1] / "surprise_index.json"
st.title("Economic Surprise Tracker")
if not file.exists():
    st.info("No data yet. Run surprise_update.py")
    st.stop()
data = json.loads(file.read_text(encoding="utf-8"))["currencies"]
codes = [c for c in ORDER if data.get(c)]
if not codes:
    st.info("No data yet. Run surprise_update.py")
    st.stop()


def tone(v):
    return BLUE if v > LEVEL else RED if v < -LEVEL else GREY


def bias(v):
    return "Strong" if v > LEVEL else "Weak" if v < -LEVEL else "Neutral"


def gauge(value, previous, title, height):
    limit = max(100, int(abs(value) // 50 + 1) * 50)
    fig = go.Figure(go.Indicator(
        mode="gauge+number" + ("+delta" if previous is not None else ""),
        value=value,
        number={"valueformat": "+.1f", "font": {"color": tone(value)}},
        delta={"reference": previous, "valueformat": "+.1f"} if previous is not None else None,
        title={"text": title},
        gauge={"axis": {"range": [-limit, limit]},
               "bar": {"color": "#ffffff", "thickness": 0.2},
               "steps": [{"range": [-limit, -LEVEL], "color": RED},
                         {"range": [-LEVEL, LEVEL], "color": "#3a3c42"},
                         {"range": [LEVEL, limit], "color": BLUE}]}))
    fig.update_layout(height=height, template="plotly_dark", paper_bgcolor=BG,
                      margin=dict(l=25, r=25, t=60, b=10))
    return fig


first = min(date.fromisoformat(data[c][0]["date"]) for c in codes)
last = max(date.fromisoformat(data[c][-1]["date"]) for c in codes)
left, right = st.columns([1, 2])
ccy = left.selectbox("Currency", codes, format_func=lambda c: f"{c} - {NAMES[c]}")
picked = right.date_input("Date range", (first, last), min_value=first, max_value=last)
start, end = picked if len(picked) == 2 else (picked[0], last)

series = [p for p in data[ccy] if start.isoformat() <= p["date"] <= end.isoformat()]
if not series:
    st.info("No readings in that date range.")
    st.stop()
now = series[-1]
earlier = [p for p in data[ccy] if p["date"] < now["date"]]
previous = earlier[-1]["value"] if earlier else None

chart, dial = st.columns([7, 3])
line = go.Figure(go.Scatter(
    x=[p["date"] for p in series], y=[p["value"] for p in series], mode="lines+markers",
    name=f"{ccy} surprise score", line=dict(color=GOLD, width=2), marker=dict(size=7)))
line.add_hline(y=LEVEL, line_dash="dash", line_color=BLUE,
               annotation_text="Strong (+25 or more)", annotation_position="top left")
line.add_hline(y=-LEVEL, line_dash="dash", line_color=RED,
               annotation_text="Weak (-25 or less)", annotation_position="bottom left")
line.add_hline(y=0, line_color="#555")
line.update_xaxes(type="date", tickformat="%b %d, %Y")
line.update_layout(height=360, template="plotly_dark", paper_bgcolor=BG, plot_bgcolor=BG,
                   showlegend=True, legend=dict(orientation="h", y=1.12, x=0),
                   margin=dict(l=20, r=20, t=40, b=20))
chart.plotly_chart(line)
dial.plotly_chart(gauge(now["value"], previous, f"{ccy} - {bias(now['value'])}", 320))
dial.caption(f"Score for {date.fromisoformat(now['date']):%d %b %Y}")

st.subheader("Latest score, all currencies")
latest = sorted(codes, key=lambda c: -data[c][-1]["value"])
for row in range(0, len(latest), 4):
    for col, c in zip(st.columns(4), latest[row:row + 4]):
        s = data[c]
        col.plotly_chart(gauge(s[-1]["value"], s[-2]["value"] if len(s) > 1 else None,
                               f"{c} - {bias(s[-1]['value'])}", 250), key=f"gauge_{c}")

table = pd.DataFrame({c: {p["date"]: p["value"] for p in data[c]} for c in codes})
table = table.sort_index(ascending=False).rename_axis("Date")
with st.expander("Daily history"):
    st.dataframe(table)
    st.download_button("Download CSV", table.to_csv(), "surprise_history.csv", "text/csv")

st.caption("Data: Citigroup Economic Surprise Index, read daily from Yardeni Research.")
