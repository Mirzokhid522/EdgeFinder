import json
import subprocess
import sys
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "macromicro_gdp.json"

st.title("USA Economy")


def fetch():
    with st.spinner("Reading MacroMicro. A Firefox window will open on this PC..."):
        run = subprocess.run([sys.executable, str(ROOT / "mm_gdp.py")], capture_output=True, text=True)
    if run.returncode:
        st.error((run.stderr or run.stdout).strip()[-600:])


clicked = st.button("Refresh from MacroMicro")
first_visit = not FILE.exists() and not st.session_state.get("gdp_tried")
if clicked or first_visit:
    st.session_state["gdp_tried"] = True
    fetch()

if not FILE.exists():
    st.info("No GDP data yet. Press Refresh to try again.")
    st.stop()

data = json.loads(FILE.read_text(encoding="utf-8"))
st.subheader(data["title"])
span = st.radio("Zoom", ["All", "2y", "5y", "10y"], horizontal=True)

for series in data["series"]:
    df = pd.DataFrame(series["points"], columns=["date", "value"])
    df["date"] = pd.to_datetime(df["date"], unit="ms")
    latest = df.iloc[-1]
    if span != "All":
        df = df[df["date"] >= latest["date"] - pd.DateOffset(years=int(span[:-1]))]
    quarter = f'{latest["date"].year} Q{latest["date"].quarter}'
    st.metric(f'{series["name"]} ({quarter})', f'{latest["value"]:.2f}%')
    base = alt.Chart(df)
    mark = base.mark_bar(color="#35a7d9") if series["type"] == "column" else base.mark_line(color="#ef553b")
    st.altair_chart(mark.encode(x=alt.X("date:T", title=None), y=alt.Y("value:Q", title="Percent"),
                                tooltip=["date:T", "value:Q"]), width="stretch")

st.caption(f'Source: MacroMicro, read {data["read"]}.')
