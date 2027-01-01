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

# FRED series id -> (legend name, line colour)
SHARES = {
    "DPCERE1Q156NBEA": ("Consumption", "#35a7d9"),
    "A011RE1Q156NBEA": ("Residential Investment", "#ef553b"),
    "A008RE1Q156NBEA": ("Non-residential Investment", "#f5b942"),
    "A822RE1Q156NBEA": ("Government Expenditure", "#6cc663"),
    "B020RE1Q156NBEA": ("Exports", "#8d86c9"),
    "B021RE1Q156NBEA": ("Imports", "#5fd0d6"),
}
QOQ = "A191RL1Q225SBEA"  # real GDP, SAAR, change from preceding quarter
YOY = "A191RO1Q156NBEA"  # real GDP, change from the same quarter a year ago
QOQ_NAME = "US Real GDP (SAAR, % change from preceding period)"
YOY_NAME = "US Real GDP (SA, YoY)"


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
    """Start and end of each recession from the monthly 0/1 series."""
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


def x_axis(start, end):
    return alt.X("date:T", title=None, scale=alt.Scale(domain=[start.isoformat(), end.isoformat()]))


def shading(bands, start, end):
    inside = bands[(bands["to"] > start) & (bands["from"] < end)].copy()
    inside["from"] = inside["from"].clip(lower=start)
    return (alt.Chart(inside).mark_rect(color="#8b8f98", opacity=0.18, clip=True)
            .encode(x=alt.X("from:T", title=None), x2="to:T"))


def zoom(key):
    return st.radio("Zoom", ["All", "YTD", "2y", "3y", "5y", "10y"], horizontal=True, key=key)


def legend(names, colours):
    return alt.Color("series:N", title=None, scale=alt.Scale(domain=names, range=colours),
                     legend=alt.Legend(orient="bottom", columns=3, labelLimit=0))


def show(chart):
    try:
        st.altair_chart(chart, width="stretch")
    except TypeError:  # older Streamlit
        st.altair_chart(chart, use_container_width=True)


def components_chart(key, bands):
    st.subheader("US - GDP by Component (% of GDP)")
    data = pd.concat([fred(sid, key).assign(series=name) for sid, (name, _) in SHARES.items()])
    first, last = data["date"].min(), data["date"].max()
    start = window(zoom("zoom_share"), first, last)
    end = last + pd.DateOffset(months=3)
    data = data[data["date"] >= start]
    names = [n for n, _ in SHARES.values()]
    colours = [c for _, c in SHARES.values()]
    lines = alt.Chart(data).mark_line(strokeWidth=2, clip=True).encode(
        x=x_axis(start, end),
        y=alt.Y("value:Q", title="Percent"),
        color=legend(names, colours),
        tooltip=[alt.Tooltip("date:T", format="%b %Y"), "series:N", alt.Tooltip("value:Q", format=".1f")])
    show(alt.layer(shading(bands, start, end), lines).properties(height=430))
    latest = data[data["date"] == last]
    st.caption(f"Latest: Q{last.quarter} {last.year}. " + ", ".join(
        f"{row.series} {row.value:.1f}%" for row in latest.itertuples()) + ". Source: FRED.")


def real_gdp_chart(key, bands):
    st.subheader("US - Real GDP")
    qoq = fred(QOQ, key).assign(series=QOQ_NAME)
    yoy = fred(YOY, key).assign(series=YOY_NAME)
    first = pd.Timestamp("1980-01-01")
    last = max(qoq["date"].max(), yoy["date"].max())
    start = window(zoom("zoom_real"), first, last)
    end = last + pd.DateOffset(months=3)
    qoq = qoq[qoq["date"] >= start]
    yoy = yoy[yoy["date"] >= start]
    # the right axis is 2.5 times tighter than the left, so both share one zero line
    top = (max(qoq["value"].abs().max(), 2.5 * yoy["value"].abs().max()) or 1) * 1.1
    colour = legend([QOQ_NAME, YOY_NAME], ["#35a7d9", "#ef553b"])
    tips = [alt.Tooltip("date:T", format="%b %Y"), "series:N", alt.Tooltip("value:Q", format=".1f")]
    bars = alt.Chart(qoq).mark_bar(size=max(2, min(18, 600 // max(len(qoq), 1))), clip=True).encode(
        x=x_axis(start, end),
        y=alt.Y("value:Q", title="Percent", scale=alt.Scale(domain=[-top, top], nice=False)),
        color=colour, tooltip=tips)
    line = alt.Chart(yoy).mark_line(strokeWidth=2.5, clip=True).encode(
        x=x_axis(start, end),
        y=alt.Y("value:Q", title="Percent", scale=alt.Scale(domain=[-top / 2.5, top / 2.5], nice=False)),
        color=colour, tooltip=tips)
    chart = alt.layer(alt.layer(shading(bands, start, end), bars), line)
    show(chart.resolve_scale(y="independent").properties(height=430))
    st.caption(f"Latest: Q{last.quarter} {last.year}. Quarterly annualised "
               f"{qoq['value'].iloc[-1]:.1f}%, year on year {yoy['value'].iloc[-1]:.1f}%. Source: FRED.")


def main():
    st.title("USA Economy")
    key = api_key()
    if not key:
        st.error("FRED_API_KEY was not found. Add FRED_API_KEY=your_key to the .env file in the app folder.")
        return
    if st.button("Refresh from FRED"):
        fred.clear()
    try:
        bands = recessions(fred("USREC", key))
        real_gdp_chart(key, bands)
        components_chart(key, bands)
    except RuntimeError as problem:
        st.error(str(problem))


main()

from usa_gdp_card import render
render()
