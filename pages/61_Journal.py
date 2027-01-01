import calendar
import datetime as dt
from html import escape
from pathlib import Path

import pandas as pd
import streamlit as st

FILE = Path(__file__).resolve().parent.parent / "trade_journal.csv"
PAIRS = ["EUR/USD", "GBP/USD", "AUD/USD", "NZD/USD", "USD/JPY", "USD/CHF", "USD/CAD", "XAU/USD"]
COLS = ["Date", "Pair", "Side", "Entry", "Stop", "Exit", "R", "All agree", "Followed rules", "Notes"]
GREEN, RED, GREY = "#2f9e6e", "#c9504a", "#8b8f98"

CSS = """<style>
.jg{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px;margin-bottom:8px}
.jc{background:#1a1a1d;border:1px solid #2a2a2e;border-radius:8px;padding:12px 14px;color:#e4e5e9}
.jl{color:#8b8f98;font-size:12.5px}.jv{font-size:26px;font-weight:700}
.cal{display:grid;grid-template-columns:repeat(7,1fr);gap:4px;text-align:center;font-size:12px}
.day{border-radius:5px;padding:5px 0;background:#232327;color:#e4e5e9;min-height:44px}
.row{display:flex;justify-content:space-between;padding:4px 0;border-bottom:1px solid #2a2a2e;font-size:14px}
</style>"""


def load():
    df = pd.read_csv(FILE).reindex(columns=COLS) if FILE.exists() else pd.DataFrame(columns=COLS)
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    entry, stop, out = (pd.to_numeric(df[c], errors="coerce") for c in ("Entry", "Stop", "Exit"))
    df["R"] = ((out - entry) / (entry - stop).where(entry != stop)).round(2)
    return df.dropna(subset=["Date"])


def colour(x):
    return GREEN if x > 0 else RED if x < 0 else GREY


def card(label, value, note="", tone="#e4e5e9"):
    return (f'<div class="jc"><div class="jl">{label}</div><div class="jv" style="color:{tone}">{value}</div>'
            f'<div class="jl">{note}</div></div>')


def streak(results):
    n, sign = 0, None
    for r in reversed(list(results)):
        s = int(r > 0) - int(r < 0)
        if sign is None:
            sign = s
        if s != sign or s == 0:
            break
        n += 1
    if not n:
        return "None"
    word = ("win", "wins") if sign > 0 else ("loss", "losses")
    return f"{n} {word[n > 1]}"


def month_grid(closed, year, month):
    daily = closed.groupby(closed["Date"].dt.date)["R"].sum()
    cells = [f'<div class="jl">{d}</div>' for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")]
    for week in calendar.monthcalendar(year, month):
        for day in week:
            if not day:
                cells.append("<div></div>")
                continue
            value = daily.get(dt.date(year, month, day))
            if value is None:
                cells.append(f'<div class="day">{day}</div>')
            else:
                cells.append(f'<div class="day" style="background:{colour(value)};color:#fff">{day}<br><b>{value:+.1f}R</b></div>')
    return '<div class="cal">' + "".join(cells) + "</div>"


def breakdown(closed, column, title):
    rows = "".join(
        f'<div class="row"><span>{escape(str(name))} <span class="jl">({len(g)})</span></span>'
        f'<b style="color:{colour(g["R"].sum())}">{g["R"].sum():+.2f}R</b></div>'
        for name, g in closed.groupby(column))
    return f'<div class="jc"><div class="jl">{title}</div>{rows or "No closed trades yet"}</div>'


st.markdown(CSS, unsafe_allow_html=True)
st.title("Journal")
today = dt.date.today()

with st.expander("Add a trade"):
    with st.form("quick_trade"):
        a, b, c = st.columns(3)
        date = a.date_input("Date", today)
        pair = b.selectbox("Pair", PAIRS)
        side = c.selectbox("Side", ["Buy", "Sell"])
        entry = a.number_input("Entry", value=None, min_value=0.0, format="%.5f")
        stop = b.number_input("Stop loss", value=None, min_value=0.0, format="%.5f")
        out = c.number_input("Exit (empty while open)", value=None, min_value=0.0, format="%.5f")
        agree = a.checkbox("All checks agree")
        followed = b.checkbox("I followed my rules")
        notes = st.text_input("Notes")
        if st.form_submit_button("Add trade"):
            if not entry or not stop or (side == "Buy" and stop >= entry) or (side == "Sell" and stop <= entry):
                st.error("Stop must be below entry for a buy, above it for a sell.")
            else:
                r = None if out is None else round((out - entry) / (entry - stop), 2)
                row = [str(date), pair, side, entry, stop, out, r,
                       "Yes" if agree else "No", "Yes" if followed else "No", notes]
                new = pd.DataFrame([row], columns=COLS)
                if FILE.exists():
                    new = pd.concat([pd.read_csv(FILE).reindex(columns=COLS), new], ignore_index=True)
                new.to_csv(FILE, index=False)
                st.success("Trade added.")

trades = load()
closed = trades.dropna(subset=["R"]).sort_values("Date", kind="stable")
r = closed["R"]
monday = today - dt.timedelta(days=today.weekday())
week = closed[closed["Date"].dt.date >= monday]["R"]
followed_pct = f'{100 * (trades["Followed rules"] == "Yes").mean():.0f}%' if len(trades) else "-"

st.markdown('<div class="jg">'
            + card("This week", f"{week.sum():+.2f}R", f"{len(week)} closed", colour(week.sum()))
            + card("All time", f"{r.sum():+.2f}R", f"{len(r)} closed, {len(trades) - len(r)} open", colour(r.sum()))
            + card("Win rate", f"{100 * (r > 0).mean():.0f}%" if len(r) else "-",
                   f"average {r.mean():+.2f}R" if len(r) else "")
            + card("Current streak", streak(r))
            + card("Rules followed", followed_pct)
            + "</div>", unsafe_allow_html=True)

left, right = st.columns(2)
with left:
    months = sorted({(d.year, d.month) for d in trades["Date"]} | {(today.year, today.month)}, reverse=True)
    year, month = st.selectbox("Month", months, index=months.index((today.year, today.month)),
                               format_func=lambda m: f"{calendar.month_name[m[1]]} {m[0]}")
    st.markdown(month_grid(closed, year, month), unsafe_allow_html=True)
with right:
    st.caption("Total R, trade by trade")
    if len(r):
        st.line_chart(pd.DataFrame({"Total R": r.cumsum().values}), height=300)
    else:
        st.info("Add a trade with an exit price to start the curve.")

st.markdown('<div class="jg">' + breakdown(closed, "Pair", "By pair") + breakdown(closed, "Side", "By side")
            + breakdown(closed, "All agree", "All checks agreed?")
            + breakdown(closed, "Followed rules", "Followed rules?") + "</div>", unsafe_allow_html=True)

st.subheader("Recent trades")
if len(trades):
    recent = trades.sort_values("Date", ascending=False, kind="stable").head(10)
    st.dataframe(recent.assign(Date=recent["Date"].dt.date), hide_index=True)
else:
    st.caption("No trades yet.")
