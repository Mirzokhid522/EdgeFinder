# Economic Surprise page (written by surprise_update.py, so edit it there)
import json
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

NAMES = {"USD": "United States", "EUR": "Eurozone", "JPY": "Japan", "GBP": "United Kingdom",
         "AUD": "Australia", "CAD": "Canada", "CHF": "Switzerland"}
GREEN, RED = "#2ecc71", "#ff4d5e"

st.title("Economic Surprise Index")
st.caption("Above zero: data has been beating forecasts. Below zero: data has been missing them.")

file = Path(__file__).resolve().parents[1] / "surprise_index.json"
if not file.exists():
    st.info("No data yet. Run surprise_update.py")
    st.stop()
data = json.loads(file.read_text(encoding="utf-8"))["currencies"]

rows = []
for ccy, series in data.items():
    now = series[-1]
    change = round(now["value"] - series[-2]["value"], 1) if len(series) > 1 else None
    rows.append({"Currency": ccy, "Country": NAMES.get(ccy, ccy), "Index": now["value"],
                 "Change": change, "Date": now["date"]})
rows.sort(key=lambda r: -r["Index"])

for col, r in zip(st.columns(len(rows)), rows):
    col.metric(r["Currency"], f"{r['Index']:+.1f}", r["Change"])

strong, weak = rows[0], rows[-1]
st.markdown(f"**Strongest:** {strong['Currency']} ({strong['Index']:+.1f}) &nbsp; "
            f"**Weakest:** {weak['Currency']} ({weak['Index']:+.1f})")


def style(fig, title):
    fig.update_layout(title=title, template="plotly_dark", height=420,
                      paper_bgcolor="#131313", plot_bgcolor="#131313",
                      margin=dict(l=20, r=20, t=50, b=20))
    fig.add_hline(y=0, line_color="#666")
    return fig


bar = go.Figure(go.Bar(x=[r["Currency"] for r in rows], y=[r["Index"] for r in rows],
                       marker_color=[GREEN if r["Index"] > 0 else RED for r in rows],
                       text=[f"{r['Index']:+.1f}" for r in rows], textposition="outside"))
st.plotly_chart(style(bar, "Ranking"))

history = go.Figure()
for ccy, series in data.items():
    history.add_scatter(x=[p["date"] for p in series], y=[p["value"] for p in series],
                        name=ccy, mode="lines+markers")
history.update_xaxes(type="date")
st.plotly_chart(style(history, "History"))

st.dataframe(pd.DataFrame(rows), hide_index=True)
st.caption("Source: Citigroup Economic Surprise Index, via Yardeni Research.")
