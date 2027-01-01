import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

import altair as alt
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
LATEST, NEXT = "Dec 23, 2026", "Jan 28, 2027"  # update after each GDP release
SHARES = {
    "DPCERE1Q156NBEA": ("Consumption", "#35a7d9"),
    "A011RE1Q156NBEA": ("Residential Investment", "#ef553b"),
    "A008RE1Q156NBEA": ("Non-residential Investment", "#f5b942"),
    "A822RE1Q156NBEA": ("Government Expenditure", "#6cc663"),
    "B020RE1Q156NBEA": ("Exports", "#8d86c9"),
    "B021RE1Q156NBEA": ("Imports", "#5fd0d6"),
}
QOQ = "A191RL1Q225SBEA"
YOY = "A191RO1Q156NBEA"
BLUE, RED = "#35a7d9", "#ef553b"
CSS = """<style>
.st-key-card_real,.st-key-card_share{background:#111;border:1px solid #2a2a2a;border-radius:12px;padding:22px}
.st-key-card_real h3,.st-key-card_real p,.st-key-card_share h3,.st-key-card_share p{color:#eee}
.note{text-align:right;color:#999;font-style:italic;font-size:14px;border-top:1px solid #262626;padding-top:12px}
.leg{display:flex;flex-wrap:wrap;gap:22px;color:#eee}
.leg i{display:inline-block;width:15px;height:15px;margin-right:8px;vertical-align:-2px}
</style>"""


def api_key():
    if os.environ.get("FRED_API_KEY"):
        return os.environ["FRED_API_KEY"].strip().strip("\"',")
    files = []
    for folder in (ROOT / "pages", ROOT, ROOT / ".streamlit", ROOT.parent):
        for pattern in (".env", "*.env", ".env.*", "environment*", "secrets.toml"):
            files += sorted(folder.glob(pattern))
    for file in files:
        if file.is_file():
            text = file.read_text(encoding="utf-8-sig", errors="ignore")
            found = re.search(r"FRED_API_KEY\s*[=:]\s*[\"']?([A-Za-z0-9]{32})", text)
            if found:
                return found.group(1)
    return None


@st.cache_data(ttl=6 * 3600, show_spinner="Loading from FRED...")
def fred(series_id, _key):
    query = urlencode({"series_id": series_id, "api_key": _key, "file_type": "json"})
    try:
        with urlopen("https://api.stlouisfed.org/fred/series/observations?" + query, timeout=30) as reply:
            rows = json.load(reply)["observations"]
    except HTTPError as problem:
        raise RuntimeError(f"FRED refused {series_id} (HTTP {problem.code}). Check FRED_API_KEY.") from None
    except (URLError, TimeoutError) as problem:
        raise RuntimeError(f"Could not reach FRED: {problem}") from None
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    return df.dropna(subset=["value"])[["date", "value"]]


def recessions(usrec):
    bands, start = [], None
    for date, value in zip(usrec["date"], usrec["value"]):
        if value == 1 and start is None:
            start = date
        elif value != 1 and start is not None:
            bands.append((start, date))
            start = None
    if start is not None:
        bands.append((start, usrec["date"].iloc[-1]))
    return pd.DataFrame(bands, columns=["from", "to"])


def window(span, first, last):
    if span == "YTD":
        return pd.Timestamp(year=last.year, month=1, day=1)
    if span == "All":
        return first
    return max(first, last - pd.DateOffset(years=int(span[:-1])))


def quarter(d):
    return f"Q{d.quarter} {d.year}"


def header(title, key, first, last):
    st.subheader(title)
    c1, c2, c3 = st.columns([2, 1, 2], vertical_alignment="center")
    c1.markdown(f"Latest Release: **{LATEST}**  \nNext Release: **{NEXT}**")
    c2.selectbox("Country", ["USD"], key=key + "_country", label_visibility="collapsed")
    span = c3.selectbox("Date range", ["All", "YTD", "2y", "3y", "5y", "10y"], key=key + "_range",
                        format_func=lambda s: f"{quarter(window(s, first, last))} - {quarter(last)} ({s})",
                        label_visibility="collapsed")
    return window(span, first, last)


def legend(unit, items):
    keys = "".join(f'<span><i style="background:{c}"></i>{n}</span>' for n, c in items)
    st.markdown(f'<div class="note">{unit}</div><div class="leg">{keys}</div>', unsafe_allow_html=True)


def x_axis(start, end):
    pad = pd.Timedelta(days=50)
    return alt.X("date:T", title=None, axis=alt.Axis(grid=False),
                 scale=alt.Scale(domain=[(start - pad).isoformat(), (end + pad).isoformat()]))


def y_axis(**extra):
    return alt.Y("value:Q", title="Percent", axis=alt.Axis(labelExpr="datum.label + '%'"), **extra)


def shading(bands, start, end):
    inside = bands[(bands["to"] > start) & (bands["from"] < end)].copy()
    inside["from"] = inside["from"].clip(lower=start)
    return (alt.Chart(inside).mark_rect(color="#8b8f98", opacity=0.18, clip=True)
            .encode(x=alt.X("from:T", title=None), x2="to:T"))


def show(chart):
    chart = (chart.properties(height=420, background="#111111")
             .configure_view(strokeWidth=0)
             .configure_axis(labelColor="#aaaaaa", titleColor="#aaaaaa", gridColor="#262626",
                             domain=False, ticks=False))
    st.altair_chart(chart, theme=None, use_container_width=True)


TIPS = [alt.Tooltip("date:T", format="%b %Y"), "series:N", alt.Tooltip("value:Q", format=".1f")]


def real_gdp_chart(key, bands):
    qoq = fred(QOQ, key).assign(series="Quarter on quarter, annualized")
    yoy = fred(YOY, key).assign(series="Year on year")
    first, last = pd.Timestamp("1980-01-01"), qoq["date"].max()
    start = header("US - Real GDP", "real", first, last)
    qoq = qoq[qoq["date"] >= start]
    yoy = yoy[yoy["date"] >= start]
    legend("% change, real GDP (FRED)", [("Quarter on quarter, annualized (left)", BLUE),
                                         ("Year on year (right)", RED), ("Recession", "#555")])
    top = (max(qoq["value"].abs().max(), 2.5 * yoy["value"].abs().max()) or 1) * 1.1
    left = y_axis(scale=alt.Scale(domain=[-top, top], nice=False))
    base = alt.Chart(qoq).encode(x=x_axis(start, last), y=left, tooltip=TIPS)
    layers = [shading(bands, start, last),
              base.mark_bar(color=BLUE, clip=True, size=max(2, min(40, 700 // max(len(qoq), 1))))]
    if len(qoq) <= 20:
        layers.append(base.mark_text(dy=-8, color="white", fontWeight="bold")
                      .encode(text=alt.Text("value:Q", format=".1f")))
    line = alt.Chart(yoy).mark_line(color=RED, strokeWidth=2.5, clip=True).encode(
        x=x_axis(start, last), y=y_axis(scale=alt.Scale(domain=[-top / 2.5, top / 2.5], nice=False)),
        tooltip=TIPS)
    show(alt.layer(alt.layer(*layers), line).resolve_scale(y="independent"))


def components_chart(key, bands):
    data = pd.concat([fred(sid, key).assign(series=name) for sid, (name, _) in SHARES.items()])
    first, last = data["date"].min(), data["date"].max()
    start = header("US - GDP by Component", "share", first, last)
    data = data[data["date"] >= start]
    items = list(SHARES.values())
    legend("% of GDP (FRED)", items + [("Recession", "#555")])
    colour = alt.Color("series:N", legend=None,
                       scale=alt.Scale(domain=[n for n, _ in items], range=[c for _, c in items]))
    lines = alt.Chart(data).mark_line(strokeWidth=2.5, clip=True).encode(
        x=x_axis(start, last), y=y_axis(), color=colour, tooltip=TIPS)
    show(alt.layer(shading(bands, start, last), lines))


def main():
    st.markdown(CSS, unsafe_allow_html=True)
    st.title("USA Economy")
    key = api_key()
    if not key:
        st.error("FRED_API_KEY was not found. Add FRED_API_KEY=your_key to the .env file in the app folder.")
        return
    if st.button("Refresh from FRED"):
        fred.clear()
    try:
        bands = recessions(fred("USREC", key))
        with st.container(key="card_real"):
            real_gdp_chart(key, bands)
        with st.container(key="card_share"):
            components_chart(key, bands)
    except RuntimeError as problem:
        st.error(str(problem))


main()