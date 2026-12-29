import json
from pathlib import Path

import pandas as pd
import streamlit as st

DATA = Path(__file__).resolve().parent / "pages" / "tv_mom.json"


def render(key, title):
    st.title(title)
    data = json.loads(DATA.read_text(encoding="utf-8")).get(key, {}) if DATA.exists() else {}
    if not data:
        st.info("No data saved yet.")
        return
    order = [c for c in ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"] if c in data]
    ccy = st.radio("Currency", order, horizontal=True, key=f"ccy_{key}")
    df = pd.DataFrame.from_dict(data[ccy], orient="index").sort_index()
    last = df.iloc[-1]
    a, b, c = st.columns(3)
    for col, name in ((a, "actual"), (b, "forecast"), (c, "previous")):
        col.metric(name.title(), "-" if pd.isna(last[name]) else f"{last[name]}%")
    st.bar_chart(df[["actual"]].tail(36), color="#a86bf5")
    st.dataframe(df.iloc[::-1], use_container_width=True)
    st.caption("Source: TradingView economic calendar")
