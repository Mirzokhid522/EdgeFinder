import datetime as dt
from pathlib import Path

import pandas as pd
import streamlit as st

FILE = Path(__file__).resolve().parent.parent / "trade_journal.csv"
PAIRS = ["EUR/USD", "GBP/USD", "AUD/USD", "NZD/USD", "USD/JPY", "USD/CHF", "USD/CAD", "XAU/USD"]
COLS = ["Date", "Pair", "Side", "Entry", "Stop", "Exit", "R", "All agree", "Followed rules", "Notes"]


def load():
    return pd.read_csv(FILE).reindex(columns=COLS) if FILE.exists() else pd.DataFrame(columns=COLS)


def save(df):
    df = df.reindex(columns=COLS).copy()
    entry, stop, out = (pd.to_numeric(df[c], errors="coerce") for c in ("Entry", "Stop", "Exit"))
    df["R"] = ((out - entry) / (entry - stop).where(entry != stop)).round(2)
    df.to_csv(FILE, index=False)


st.caption("Trade only pairs where Top Setups shows a strong bias and the Heatmap agrees.")
trades = load()

with st.form("new_trade", clear_on_submit=False):
    a, b, c = st.columns(3)
    date = a.date_input("Date", dt.date.today())
    pair = b.selectbox("Pair", PAIRS)
    side = c.selectbox("Side", ["Buy", "Sell"])
    entry = a.number_input("Entry", value=None, min_value=0.0, format="%.5f")
    stop = b.number_input("Stop loss", value=None, min_value=0.0, format="%.5f")
    out = c.number_input("Exit (leave empty while open)", value=None, min_value=0.0, format="%.5f")
    agree = a.checkbox("Top Setups, Heatmap, Surprise and rate odds agree")
    followed = b.checkbox("I followed my rules")
    notes = st.text_input("Notes (zone, trigger, reason)")
    if st.form_submit_button("Add trade"):
        if not entry or not stop or (side == "Buy" and stop >= entry) or (side == "Sell" and stop <= entry):
            st.error("Enter an entry and a stop: below entry for a buy, above it for a sell.")
        else:
            row = [str(date), pair, side, entry, stop, out, None,
                   "Yes" if agree else "No", "Yes" if followed else "No", notes]
            new = pd.DataFrame([row], columns=COLS)
            save(new if trades.empty else pd.concat([trades, new], ignore_index=True))
            st.success("Trade added.")
            trades = load()

closed = trades.dropna(subset=["R"]).sort_values("Date", kind="stable")
if not closed.empty:
    r = closed["R"]
    streak = worst = 0
    for value in r:
        streak = streak + 1 if value < 0 else 0
        worst = max(worst, streak)
    m = st.columns(5)
    m[0].metric("Closed trades", len(r))
    m[1].metric("Win rate", "%.0f%%" % (100 * (r > 0).mean()))
    m[2].metric("Average R", "%+.2f" % r.mean())
    m[3].metric("Total R", "%+.2f" % r.sum())
    m[4].metric("Worst losing run", worst)
    st.line_chart(pd.DataFrame({"Total R": r.cumsum().values}))
    st.caption("Average R when all checks agree, and when they do not")
    st.dataframe(closed.groupby("All agree")["R"].agg(["count", "mean"]).round(2))

st.subheader("Trades")
edited = st.data_editor(trades, num_rows="dynamic", hide_index=True, disabled=["R"])
x, y = st.columns(2)
if x.button("Save changes"):
    save(edited)
    st.rerun()
y.download_button("Download backup", trades.to_csv(index=False), "trade_journal.csv")
backup = st.file_uploader("Restore from a backup", type="csv")
if backup and st.button("Restore"):
    save(pd.read_csv(backup))
    st.rerun()
