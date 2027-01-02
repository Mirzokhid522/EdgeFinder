import json
import os
import re
from datetime import date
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


QOQ_NAME = "US Real GDP (SAAR, % change from preceding period)"
YOY_NAME = "US Real GDP (SA, YoY)"
GDP_RELEASE_ID = 53  # FRED release "Gross Domestic Product"


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def gdp_release_dates(_key):
    """(latest, next) GDP release dates from FRED's release calendar."""
    query = urlencode({"release_id": GDP_RELEASE_ID, "api_key": _key, "file_type": "json",
                       "include_release_dates_with_no_data": "true", "sort_order": "desc", "limit": 60})
    try:
        with urlopen("https://api.stlouisfed.org/fred/release/dates?" + query, timeout=30) as reply:
            days = [date.fromisoformat(r["date"]) for r in json.load(reply)["release_dates"]]
    except (HTTPError, URLError, TimeoutError, KeyError, ValueError):
        return "N/A", "N/A"
    today = date.today()
    text = lambda d: f"{d:%b} {d.day}, {d.year}" if d else "N/A"
    return (text(max((d for d in days if d <= today), default=None)),
            text(min((d for d in days if d > today), default=None)))


CARD = r"""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
  html, body { background:transparent; margin:0; padding:0; color:#e4e4ea;
      font-family:Roboto,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif; }
  .card { background:#111; border:1px solid #2a2a2a; padding:14px 16px 16px; border-radius:12px; box-sizing:border-box; }
  .top { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;
         padding-bottom:10px; border-bottom:1px solid #222228; }
  .ttl { font-size:20px; font-weight:700; color:#fff; letter-spacing:.2px; }
  .ico { display:inline-block; width:18px; height:18px; border-radius:50%; border:0; padding:0; margin-left:10px;
         font:700 12px/18px Roboto,sans-serif; text-align:center; color:#232428; vertical-align:middle; cursor:help; }
  .i1 { background:#e5a11c; } .i2 { background:#f8605f; }
  .ref { background:#222227; color:#e6e6e8; font-size:13px; cursor:pointer; }
  .ref:hover { background:#3d4ccc; color:#fff; }
  .pills { display:flex; gap:8px; align-items:center; flex-wrap:wrap; justify-content:flex-end; }
  .rel { text-align:right; font-size:11px; color:#9ca3af; line-height:1.5; white-space:nowrap; }
  .rel b { color:#e5e7eb; font-weight:600; }
  .pill { background:#222227; color:#e5e7eb; font:11.5px Roboto,sans-serif; height:30px; box-sizing:border-box; padding:0 10px;
          border:1px solid #34343c; border-radius:4px; min-width:130px; display:flex; align-items:center;
          justify-content:space-between; gap:12px; cursor:pointer; }
  .pill:hover, .pill.open { background:#2f2f37; }
  .rwrap { position:relative; }
  .rp { display:none; position:absolute; right:0; top:calc(100% + 6px); width:290px; background:#101010;
        border:1px solid #34343c; border-radius:6px; padding:14px; z-index:70; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .rp.open { display:block; }
  .rp label { display:block; font-size:11px; color:#9ca3af; margin:0 0 4px; text-transform:uppercase; }
  .rp .row { display:flex; gap:10px; margin-bottom:12px; } .rp .row > div { flex:1; }
  .rp select { color-scheme:dark; width:100%; background:#222227; color:#fff; border:1px solid #34343c;
               border-radius:3px; padding:7px 6px; font-size:13px; }
  .presets { display:flex; flex-wrap:wrap; gap:6px; }
  .presets button { background:#222227; color:#e5e7eb; border:1px solid #34343c; border-radius:4px;
                    padding:4px 11px; font-size:12px; cursor:pointer; }
  .presets button:hover { background:#3d4ccc; border-color:#3d4ccc; color:#fff; }
  .src { text-align:right; font-size:10.5px; font-style:italic; color:#8e9099; margin:6px 0 2px; }
  .lgd { display:flex; flex-wrap:wrap; gap:20px; align-items:center; margin:8px 0 4px 4px; font-size:12px; color:#e6e6e8; }
  .lgd span { display:inline-flex; align-items:center; gap:7px; }
  .lgd .kb { width:11px; height:11px; display:inline-block; }
  .lgd .kd { width:9px; height:9px; border-radius:50%; display:inline-block; }
  .lgd .note { margin-left:auto; color:#c9c9d0; }
  .box { position:relative; height:420px; width:100%; margin-top:4px; }
</style></head><body><div class="card">
  <div class="top">
    <div><span class="ttl">US - Real GDP</span><button class="ico i1" id="i1">i</button><button class="ico i2" id="i2">?</button><button class="ico ref" id="ref" title="Refresh from FRED">&#8635;</button></div>
    <div class="pills">
      <div class="rel">Latest Release: <b id="relL"></b><br>Next Release: <b id="relN"></b></div>
      <div class="pill" style="cursor:default">Country: <b>USD</b></div>
      <div class="rwrap">
        <button class="pill" id="rangeBtn"><span id="rangeTxt"></span><span>&#9660;</span></button>
        <div class="rp" id="rp">
          <div class="row"><div><label>From</label><select id="selFrom"></select></div>
                           <div><label>To</label><select id="selTo"></select></div></div>
          <label>Quick ranges</label>
          <div class="presets" id="presets">
            <button data-n="ytd">YTD</button><button data-n="8">2Y</button><button data-n="12">3Y</button>
            <button data-n="20">5Y</button><button data-n="40">10Y</button><button data-n="0">All</button></div>
        </div>
      </div>
    </div>
  </div>
  <div class="src">% change. Bars: quarter on quarter, annualized (SAAR), left axis. Line: year on year, right axis. Source: FRED</div>
  <div class="box"><canvas id="c"></canvas></div>
  <div class="lgd" style="justify-content:center">
    <span><i class="kb" style="background:#35a7d9"></i>__QOQ_NAME__</span>
    <span><i class="kd" style="background:#ef553b"></i>__YOY_NAME__</span>
  </div>
</div>
<script>
const D = __PAYLOAD__;
const $ = id => document.getElementById(id);
const N = D.labels.length;
let s = 0, e = N - 1, view = { labels:[], qoq:[], yoy:[], rec:[] };
const fmt = v => v === null ? '' : Number(v).toFixed(1) + '%';
$('relL').textContent = D.latest; $('relN').textContent = D.next;
$('i1').title = 'Real GDP of the United States from FRED. Bars: annualized change from the previous quarter. Dots: change from a year earlier.';
$('i2').title = 'Latest ' + D.labels[N - 1] + ': quarterly annualized ' + fmt(D.qoq[N - 1]) + ', year on year ' + fmt(D.yoy[N - 1]);

const recession = { id:'recession', beforeDatasetsDraw(ch) {
  const x = ch.scales.x, a = ch.chartArea, w = a.width / view.labels.length, ctx = ch.ctx;
  ctx.save(); ctx.fillStyle = 'rgba(139,143,152,.18)';
  view.rec.forEach((r, i) => { if (r) ctx.fillRect(x.getPixelForValue(i) - w / 2, a.top, w, a.height); });
  ctx.restore(); } };

// bar value inside the end of each bar, year-on-year value above its dot; the two never overlap
const values = { id:'values', afterDatasetsDraw(ch) {
  if (view.labels.length > 30) return;
  const ctx = ch.ctx, ys = ch.scales.y, zero = ys.getPixelForValue(0);
  ctx.save(); ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ch.getDatasetMeta(0).data.forEach((bar, i) => {
    const v = view.qoq[i], f = view.yoy[i];
    const size = Math.max(9, Math.min(12, bar.width * 0.3));
    const dir = v !== null && v < 0 ? -1 : 1;
    const top = Math.min(zero, bar.y), bottom = Math.max(zero, bar.y);
    let dotY = null, fy = null;
    if (f !== null) {
      dotY = ch.scales.y1.getPixelForValue(f); fy = dotY - 13;
      ctx.font = '500 ' + size + 'px Roboto, sans-serif'; ctx.fillStyle = '#e6e6e8';
      ctx.fillText(fmt(f), bar.x, fy);
    }
    if (v === null) return;
    const hits = y => f !== null && y > fy - 13 && y < dotY + 12;
    let y = bar.y + dir * 10;
    while (hits(y)) y += dir * 3;
    if (y < top + 6 || y > bottom - 6) { y = bar.y - dir * 9; while (hits(y)) y -= dir * 3; }
    ctx.font = '700 ' + size + 'px Roboto, sans-serif'; ctx.fillStyle = '#fff';
    ctx.fillText(fmt(v), bar.x, y);
  });
  ctx.restore(); } };

const bars = { type:'bar', label:'__QOQ_NAME__', data:[], backgroundColor:'#35a7d9', borderWidth:0, order:2, yAxisID:'y',
               barPercentage:0.84, categoryPercentage:1.0, maxBarThickness:90 };
const line = { type:'line', label:'__YOY_NAME__', data:[], borderColor:'#ef553b', backgroundColor:'#ef553b',
               borderWidth:2.5, pointRadius:0, pointHoverRadius:5, pointBorderWidth:0, order:1, yAxisID:'y1' };
// both axes are symmetric and the right one is 2.5 times tighter, so they share one zero line
const step = m => { const p = Math.pow(10, Math.floor(Math.log10(m))); return [1, 2, 5, 10].map(k => k * p).find(v => v >= m); };
const axis = (position, grid) => ({ position, min:-1, max:1, border:{ display:false },
  grid:{ display:grid, color:'#2a2a30', drawTicks:false },
  title:{ display:true, text:'Percent', color:'#9ca3af', font:{ size:11.5 } },
  ticks:{ color:'#9ca3af', font:{ size:11.5 }, padding:8, callback:v => v },
  afterBuildTicks:a => { const d = step(a.max / 4), n = Math.floor(a.max / d);
    a.ticks = Array.from({ length:2 * n + 1 }, (_, i) => ({ value:(i - n) * d })); } });
const chart = new Chart($('c'), {
  data:{ labels:[], datasets:[bars, line] },
  options:{ responsive:true, maintainAspectRatio:false, animation:false, layout:{ padding:{ top:8 } },
    interaction:{ mode:'index', intersect:false },
    scales:{
      x:{ grid:{ display:false }, border:{ display:false },
          ticks:{ color:'#9ca3af', font:{ size:11.5 }, maxRotation:0 } },
      y:axis('left', true), y1:axis('right', false) },
    plugins:{ legend:{ display:false },
      tooltip:{ backgroundColor:'#101010', borderColor:'#2f2f38', borderWidth:1, cornerRadius:4, padding:12,
        callbacks:{ label:c => c.dataset.label + ': ' + Number(c.raw).toFixed(2) + '%' } } } },
  plugins:[recession, values]
});

function apply() {
  const cut = a => a.slice(s, e + 1);
  view = { labels:cut(D.labels), qoq:cut(D.qoq), yoy:cut(D.yoy), rec:cut(D.rec) };
  const many = view.labels.length > 30;        // long ranges: one label per year, no point markers
  chart.data.labels = view.labels;
  bars.data = view.qoq; line.data = view.yoy; line.pointRadius = many ? 0 : 4;
  const top = Math.max(1, ...view.qoq.map(v => Math.abs(v || 0)), ...view.yoy.map(v => 2.5 * Math.abs(v || 0))) * 1.1;
  const o = chart.options.scales;
  o.y.min = -top; o.y.max = top; o.y1.min = -top / 2.5; o.y1.max = top / 2.5;
  const every = Math.max(1, Math.ceil(view.labels.length / 96));   // years between labels on long ranges
  o.x.ticks.autoSkip = !many;
  o.x.ticks.callback = (v, i) => { const l = view.labels[i];
    return !many ? l : (l.startsWith('Q1') && +l.slice(-4) % every === 0 ? l.slice(-4) : ''); };
  chart.update('none');
  $('selFrom').value = s; $('selTo').value = e;
  $('rangeTxt').textContent = D.labels[s] + ' - ' + D.labels[e];
}
D.labels.forEach((l, i) => { $('selFrom').add(new Option(l, i)); $('selTo').add(new Option(l, i)); });
$('selFrom').onchange = ev => { s = +ev.target.value; if (s > e) e = s; apply(); };
$('selTo').onchange = ev => { e = +ev.target.value; if (e < s) s = e; apply(); };
$('presets').onclick = ev => {
  const b = ev.target.closest('button'); if (!b) return;
  e = N - 1;
  if (b.dataset.n === 'ytd') s = D.labels.findIndex(l => l.slice(-4) === D.labels[N - 1].slice(-4));
  else { const k = +b.dataset.n; s = k ? Math.max(0, N - k) : 0; }
  apply();
};
$('rangeBtn').onclick = ev => { ev.stopPropagation(); $('rp').classList.toggle('open'); $('rangeBtn').classList.toggle('open'); };
document.addEventListener('click', ev => { if (!ev.target.closest('.rwrap')) { $('rp').classList.remove('open'); $('rangeBtn').classList.remove('open'); } });
$('ref').onclick = () => { const b = window.parent.document.querySelector('.st-key-usa_gdp_refresh button'); if (b) b.click(); };
apply();
const fit = () => { const f = window.frameElement; if (f) f.style.height = Math.max(560, document.querySelector('.card').offsetHeight + 4) + 'px'; };
new ResizeObserver(fit).observe(document.querySelector('.card'));
</script></body></html>"""


def real_gdp_chart(key, usrec):
    qoq = fred(QOQ, key).set_index("date")["value"]
    yoy = fred(YOY, key).set_index("date")["value"]
    data = pd.concat({"qoq": qoq, "yoy": yoy}, axis=1).sort_index().loc["1980-01-01":]
    hit = set(usrec.loc[usrec["value"] == 1, "date"].dt.to_period("Q"))
    clean = lambda column: [None if pd.isna(v) else round(float(v), 2) for v in data[column]]
    latest, following = gdp_release_dates(key)
    payload = {"labels": [f"Q{d.quarter} {d.year}" for d in data.index], "qoq": clean("qoq"), "yoy": clean("yoy"),
               "rec": [d.to_period("Q") in hit for d in data.index], "latest": latest, "next": following}
    html = CARD.replace("__QOQ_NAME__", QOQ_NAME).replace("__YOY_NAME__", YOY_NAME)
    st.components.v1.html(html.replace("__PAYLOAD__", json.dumps(payload)), height=580, scrolling=False)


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
    st.markdown("<style>.st-key-usa_gdp_refresh{display:none}</style>", unsafe_allow_html=True)
    if st.button("Refresh from FRED", key="usa_gdp_refresh"):
        fred.clear()
        gdp_release_dates.clear()
    try:
        usrec = fred("USREC", key)
        bands = recessions(usrec)
        real_gdp_chart(key, usrec)
        with st.container(key="card_share"):
            components_chart(key, bands)
    except RuntimeError as problem:
        st.error(str(problem))


main()