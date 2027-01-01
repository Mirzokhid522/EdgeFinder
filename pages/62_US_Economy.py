import json
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

FILE = Path(__file__).resolve().parent.parent / "macromicro_gdp.json"

st.title("US Economy")
if not FILE.exists():
    st.info("No chart data yet. Run: python mm_gdp.py")
    st.stop()
data = json.loads(FILE.read_text(encoding="utf-8"))

frames = []
for s in data["series"]:
    df = pd.DataFrame(s["points"], columns=["date", "value"])
    df["date"] = pd.to_datetime(df["date"], unit="ms")
    frames.append((s["name"], s["type"], df))

st.subheader(data["title"])
span = st.radio("Zoom", ["All", "YTD", "2y", "3y", "5y", "10y"], horizontal=True)
first = min(df["date"].min() for _, _, df in frames)
last = max(df["date"].max() for _, _, df in frames)
start = first
if span == "YTD":
    start = pd.Timestamp(year=last.year, month=1, day=1)
elif span != "All":
    start = last - pd.DateOffset(years=int(span[:-1]))
end = last + pd.DateOffset(months=3)
frames = [(n, t, df[df["date"] >= start]) for n, t, df in frames]

# bars use the left axis and lines the right one, with a shared zero
peak = {True: 0.0, False: 0.0}
for _, kind, df in frames:
    if len(df):
        peak[kind == "column"] = max(peak[kind == "column"], df["value"].abs().max())
top = (max(peak[True], 2.5 * peak[False]) or 1) * 1.1

x = alt.X("date:T", title=None, scale=alt.Scale(domain=[start.isoformat(), end.isoformat()]))
bands = pd.DataFrame(data["bands"], columns=["from", "to"]).apply(pd.to_datetime, unit="ms")
bands = bands[bands["to"] > start].copy()
bands["from"] = bands["from"].clip(lower=start)
layers = [alt.Chart(bands).mark_rect(color="#8b8f98", opacity=0.18, clip=True)
          .encode(x=alt.X("from:T", title=None), x2="to:T")]
for name, kind, df in sorted(frames, key=lambda f: f[1] != "column"):
    bar = kind == "column"
    limit = top if bar else top / 2.5
    base = alt.Chart(df)
    mark = (base.mark_bar(color="#35a7d9", size=max(2, min(18, 600 // max(len(df), 1))), clip=True) if bar
            else base.mark_line(color="#ef553b", strokeWidth=2, clip=True))
    layers.append(mark.encode(
        x=x,
        y=alt.Y("value:Q", title="Percent", scale=alt.Scale(domain=[-limit, limit])),
        tooltip=[alt.Tooltip("date:T", title="Date", format="%b %Y"), alt.Tooltip("value:Q", title=name)]))

chart = alt.layer(*layers).resolve_scale(y="independent").properties(height=460)
try:
    st.altair_chart(chart, width="stretch")
except TypeError:  # older Streamlit
    st.altair_chart(chart, use_container_width=True)
st.caption("Blue: " + ", ".join(n for n, t, _ in frames if t == "column")
           + ". Red: " + ", ".join(n for n, t, _ in frames if t != "column")
           + f". Source: MacroMicro, read {data['read']}.")
