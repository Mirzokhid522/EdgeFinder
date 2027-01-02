import json
import os
import re
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
PAGE_BG = "#101010"

# FRED series id -> (legend name, colour)
SHARES = {
    "DPCERE1Q156NBEA": ("Consumption", "#1a73e8"),
    "A011RE1Q156NBEA": ("Residential Investment", "#f5a623"),
    "A008RE1Q156NBEA": ("Non-residential Investment", "#f4595f"),
    "A822RE1Q156NBEA": ("Government Expenditure", "#ffffff"),
    "B020RE1Q156NBEA": ("Exports", "#5fae7d"),
    "B021RE1Q156NBEA": ("Imports", "#8d86c9"),
}
QOQ = "A191RL1Q225SBEA"
YOY = "A191RO1Q156NBEA"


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


GDP_RELEASE_ID = 53  # FRED release "Gross Domestic Product"


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def gdp_release_dates(_key, release_id=GDP_RELEASE_ID):
    """(latest, next) release dates from FRED's release calendar."""
    query = urlencode({"release_id": release_id, "api_key": _key, "file_type": "json",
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


def growth_style():
    """The card stylesheet of the GDP Growth Rate page, read from that page so the two always match."""
    source = (ROOT / "pages" / "27_Real_GDP_Growth_Rate.py").read_text(encoding="utf-8")
    style = re.search(r'CARD = r""".*?(<style>.*?</style>)', source, re.S).group(1)
    return style.replace("__PAGE_BG__", PAGE_BG)


CARD = r"""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
__STYLE__</head>
<body class="inf-body"><div class="inf-card">
  <div class="top">
    <div><span class="ttl" id="ttl"></span><span class="ico i1" tabindex="0">i<div class="tip"><div class="tipbox" id="tip1"></div></div></span><span class="ico i2" tabindex="0">?<div class="tip"><div class="tipbox" id="tip2"></div></div></span><button type="button" class="fetchbtn" id="ref" title="Refresh from FRED">&#8635;</button></div>
    <div class="pills"><div class="rel">Latest Release: <b id="relL"></b><br>Next Release: <b id="relN"></b></div><div class="pill"><small>Country:</small> <select><option>USD</option></select></div>
      <div class="rwrap">
        <button class="pill" id="rangeBtn" type="button"><span id="rangeTxt"></span><span class="caret">&#9660;</span></button>
        <div class="rp" id="rp">
          <div class="row"><div><label for="selFrom">From</label><select id="selFrom"></select></div>
                           <div><label for="selTo">To</label><select id="selTo"></select></div></div>
          <label>Quick ranges</label>
          <div class="presets" id="presets">
            <button type="button" data-n="4">1Y</button><button type="button" data-n="8">2Y</button>
            <button type="button" data-n="12">3Y</button><button type="button" data-n="20">5Y</button>
            <button type="button" data-n="40">10Y</button><button type="button" data-n="0">All</button></div>
        </div>
      </div></div>
  </div>
  <div class="src" id="src"></div>
  <div class="lgd" id="lgd"></div>
  <div class="chart-container"><canvas id="c"></canvas></div>
</div>
<script>
const D = __PAYLOAD__;
const $ = id => document.getElementById(id);
const N = D.labels.length, GROWTH = D.kind === 'growth';
let s = Math.max(0, N - 12), e = N - 1, view = { labels:[], series:[], rec:[] };
const fmt = v => v === null ? '' : Number(v).toFixed(1) + '%';
$('ttl').textContent = D.title; $('src').textContent = D.unit;
$('relL').textContent = D.latest; $('relN').textContent = D.next;
$('lgd').innerHTML = D.series.map((c, i) => '<span><i class="' + (GROWTH && i ? 'kd' : 'kb') + '" style="background:' + c.color + '"></i>' + c.name + '</span>').join('') +
  '<span class="note">' + D.note + '</span>';
$('tip1').innerHTML = '<h4>' + D.title + '</h4><p>' + D.about + '</p>';
$('tip2').innerHTML = '<h4>Latest: ' + D.labels[N - 1] + '</h4><p>' + D.series.map(c => c.name + ': ' + fmt(c.data[N - 1])).join('<br>') + '</p>';

const recession = { id:'recession', beforeDatasetsDraw(ch) {
  if (!GROWTH || view.labels.length <= 30) return;
  const x = ch.scales.x, a = ch.chartArea, w = a.width / view.labels.length, ctx = ch.ctx;
  ctx.save(); ctx.fillStyle = 'rgba(139,143,152,.18)';
  view.rec.forEach((r, i) => { if (r) ctx.fillRect(x.getPixelForValue(i) - w / 2, a.top, w, a.height); });
  ctx.restore(); } };

// same value labels as the GDP Growth Rate chart: actual inside the bar, second value above its dot
const values = { id:'values', afterDatasetsDraw(ch) {
  if (!GROWTH || view.labels.length > 30) return;
  const ctx = ch.ctx, ys = ch.scales.y, zero = ys.getPixelForValue(0);
  ctx.save(); ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ch.getDatasetMeta(0).data.forEach((bar, i) => {
    const v = view.series[0][i], f = view.series[1][i];
    const size = Math.max(10, Math.min(12, bar.width * 0.3));
    const dir = v !== null && v < 0 ? -1 : 1;
    const top = Math.min(zero, bar.y), bottom = Math.max(zero, bar.y);
    let dotY = null, fy = null;
    if (f !== null) {
      dotY = ys.getPixelForValue(f); fy = dotY - 13;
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

const bar = c => ({ type:'bar', label:c.name, data:[], backgroundColor:c.color, borderWidth:0, order:2,
                    barPercentage:0.84, categoryPercentage:1.0, maxBarThickness:90 });
const datasets = GROWTH
  ? [bar(D.series[0]), { type:'line', label:D.series[1].name, data:[], borderColor:D.series[1].color,
      backgroundColor:D.series[1].color, borderWidth:2.5, pointBorderWidth:0, order:1,
      showLine:false, pointRadius:() => view.labels.length > 30 ? 2 : 5, pointHoverRadius:6 }]
  : D.series.map(bar);
const axis = extra => Object.assign({ beginAtZero:true, grace:'6%', stacked:!GROWTH, grid:{ display:false }, border:{ display:false },
  title:{ display:true, text:D.axis, color:'#9ca3af', font:{ size:10.5 } },
  ticks:{ color:'#9ca3af', font:{ size:11.5 }, padding:8, includeBounds:false, callback:v => Number(v).toLocaleString(undefined, {maximumFractionDigits:1}) + '%' } }, extra);
const scales = { x:{ stacked:!GROWTH, grid:{ display:false }, border:{ color:'#a9a7ae' },
                     ticks:{ color:'#9ca3af', font:{ size:11.5 }, maxRotation:0, maxTicksLimit:16 } },
                 y:axis({}) };
// every card reserves the same room for both axes, so all plots are the same size
scales.x.afterFit = sc => { sc.height = 54; };
scales.y.afterFit = sc => { sc.width = 66; };
const chart = new Chart($('c'), {
  data:{ labels:[], datasets },
  options:{ responsive:true, maintainAspectRatio:false, animation:false, layout:{ padding:{ top:24, right:6 } },
    interaction:{ mode:'index', intersect:false }, scales,
    plugins:{ legend:{ display:false },
      tooltip:{ backgroundColor:'#101010', borderColor:'#2f2f38', borderWidth:1, cornerRadius:4, padding:12,
        callbacks:{ label:c => c.dataset.label + ': ' + Math.abs(c.raw).toFixed(GROWTH ? 2 : 1) * (GROWTH && c.raw < 0 ? -1 : 1) + '%' } } } },
  plugins:[recession, values]
});

function apply() {
  const cut = a => a.slice(s, e + 1);
  view = { labels:cut(D.labels), series:D.series.map(c => cut(c.data)), rec:cut(D.rec || []) };
  chart.data.labels = view.labels;
  D.series.forEach((c, i) => { chart.data.datasets[i].data = c.name === 'Imports' ? view.series[i].map(v => -v) : view.series[i]; });
  chart.update('none');
  $('selFrom').value = s; $('selTo').value = e;
  $('rangeTxt').textContent = D.labels[s] + ' - ' + D.labels[e];
}
D.labels.forEach((l, i) => { $('selFrom').add(new Option(l, i)); $('selTo').add(new Option(l, i)); });
$('selFrom').onchange = ev => { s = +ev.target.value; if (s > e) e = s; apply(); };
$('selTo').onchange = ev => { e = +ev.target.value; if (e < s) s = e; apply(); };
$('presets').onclick = ev => {
  const b = ev.target.closest('button'); if (!b) return;
  const k = +b.dataset.n; e = N - 1; s = k ? Math.max(0, N - k) : 0; apply();
};
$('rangeBtn').onclick = ev => { ev.stopPropagation(); $('rp').classList.toggle('open'); $('rangeBtn').classList.toggle('open'); };
document.addEventListener('click', ev => { if (!ev.target.closest('.rwrap')) { $('rp').classList.remove('open'); $('rangeBtn').classList.remove('open'); } });
$('ref').onclick = () => { const b = window.parent.document.querySelector('.st-key-usa_gdp_refresh button'); if (b) b.click(); };
apply();
const fit = () => { const f = window.frameElement; if (f) f.style.height = Math.max(560, document.querySelector('.inf-card').offsetHeight + 4) + 'px'; };
new ResizeObserver(fit).observe(document.querySelector('.inf-card'));
</script></body></html>"""


def draw(payload, style):
    html = CARD.replace("__STYLE__", style).replace("__PAYLOAD__", json.dumps(payload))
    st.components.v1.html(html, height=580, scrolling=False)


def quarters(index):
    return [f"Q{d.quarter} {d.year}" for d in index]


def numbers(column):
    return [None if pd.isna(v) else round(float(v), 2) for v in column]


def growth_chart(key, style, release):
    data = pd.concat({"qoq": fred(QOQ, key).set_index("date")["value"],
                      "yoy": fred(YOY, key).set_index("date")["value"]}, axis=1).sort_index().loc["1980-01-01":]
    usrec = fred("USREC", key)
    hit = set(usrec.loc[usrec["value"] == 1, "date"].dt.to_period("Q"))
    draw({"kind": "growth", "title": "Gross Domestic Product (GDP) Growth Rate", **release,
          "unit": "% change, quarter on quarter, annualized (SAAR), and year on year",
          "note": "Blue bar = quarter on quarter, orange = year on year", "axis": "Year on year | Quarter on quarter",
          "about": "US real GDP from FRED. Bars: annualized change from the previous quarter. "
                   "Orange: change from the same quarter a year earlier.",
          "labels": quarters(data.index), "rec": [d.to_period("Q") in hit for d in data.index],
          "series": [{"name": "Quarter on quarter (SAAR)", "color": "#1a73e8", "data": numbers(data["qoq"])},
                     {"name": "Year on year", "color": "#f5a623", "data": numbers(data["yoy"])}]}, style)


def component_chart(key, style, release):
    data = pd.concat({name: fred(sid, key).set_index("date")["value"] for sid, (name, _) in SHARES.items()},
                     axis=1).sort_index().dropna()
    draw({"kind": "share", "title": "Gross Domestic Product (GDP) by Component", **release,
          "unit": "% of GDP", "note": "Imports are subtracted, so they sit below zero", "axis": "% of GDP",
          "about": "Each component of US GDP as a share of GDP, from FRED. The change in inventories is not shown.",
          "labels": quarters(data.index),
          "series": [{"name": name, "color": colour, "data": numbers(data[name])} for name, colour in SHARES.values()]},
         style)


# ---------------------------------------------------------------- the monthly sections
CPI_ITEMS = [
    ("CPI", "CPIAUCSL"), ("Food & Beverage", "CPIFABSL"), ("Energy", "CPIENGSL"), ("Core CPI", "CPILFESL"),
    ("Apparel", "CPIAPPSL"), ("Used Cars and Trucks", "CUSR0000SETA02"), ("New Vehicles", "CUSR0000SETA01"),
    ("Shelter", "CUSR0000SAH1"), ("Transportation Services", "CUSR0000SAS4"),
    ("Medical Care Services", "CUSR0000SAM2"), ("Recreation", "CPIRECSL"), ("Education & Communication", "CPIEDUSL"),
]
PCE_ITEMS = [
    ("PCE", "PCEPI"), ("Core PCE", "PCEPILFE"), ("Goods", "DGDSRG3M086SBEA"), ("Durable Goods", "DDURRG3M086SBEA"),
    ("Nondurable Goods", "DNDGRG3M086SBEA"), ("Services", "DSERRG3M086SBEA"), ("Food", "DFXARG3M086SBEA"),
    ("Energy", "DNRGRG3M086SBEA"),
]
RETAIL_ITEMS = [
    ("Total", "RSAFS"), ("Motor Vehicles & Parts", "RSMVPD"), ("Furniture", "RSFHFS"), ("Electronics & Appliances", "RSEAS"),
    ("Building Materials", "RSBMGESD"), ("Food & Beverage Stores", "RSDBS"), ("Health & Personal Care", "RSHPCS"),
    ("Gasoline Stations", "RSGASS"), ("Clothing", "RSCCAS"), ("Sporting Goods & Hobby", "RSSGHBMS"),
    ("General Merchandise", "RSGMS"), ("Miscellaneous", "RSMSR"), ("Nonstore Retailers", "RSNSR"),
    ("Food Services & Drinking", "RSFSDP"),
]
JOBLESS_GROUPS = [
    ("Total", "UNRATE"), ("Men", "LNS14000001"), ("Women", "LNS14000002"), ("Age 16-19", "LNS14000012"),
    ("White", "LNS14000003"), ("Black", "LNS14000006"), ("Asian", "LNS14032183"), ("Hispanic", "LNS14000009"),
    ("No High School Diploma", "LNS14027659"), ("High School Graduate", "LNS14027660"),
    ("Some College", "LNS14027689"), ("Bachelor Degree and Higher", "LNS14027662"),
]
PAYROLL_INDUSTRIES = [
    ("Total", "PAYEMS"), ("Private", "USPRIV"), ("Government", "USGOVT"), ("Mining & Logging", "USMINE"),
    ("Construction", "USCONS"), ("Manufacturing", "MANEMP"), ("Trade & Transport", "USTPU"), ("Information", "USINFO"),
    ("Financial", "USFIRE"), ("Professional & Business", "USPBS"), ("Education & Health", "USEHS"),
    ("Leisure & Hospitality", "USLAH"), ("Other Services", "USSERV"),
]
# menu name -> FRED release id (for the Latest / Next release dates)
SECTIONS = {"GDP": GDP_RELEASE_ID, "CPI": 10, "PCE": 54, "Retail Sales": 9, "Unemployment Rate": 50,
            "Nonfarm Payrolls": 50}
SERIES_IDS = sorted({sid for group in (CPI_ITEMS, PCE_ITEMS, RETAIL_ITEMS, JOBLESS_GROUPS, PAYROLL_INDUSTRIES)
                     for _, sid in group} | {"CPILFESL", "RSFSXMV", "U6RATE", "USREC"})

# header of the GDP card, reused so every chart on the page has the same design
HEADER = CARD.split('  <div class="chart-container">')[0]
BOX = '  <div class="chart-container"><canvas id="c"></canvas></div>'

COMMON_JS = r"""
const D = __PAYLOAD__;
const $ = id => document.getElementById(id);
$('ttl').textContent = D.title; $('src').textContent = D.unit;
$('relL').textContent = D.latest; $('relN').textContent = D.next;
$('tip1').innerHTML = '<h4>' + D.title + '</h4><p>' + D.about + '</p>';
$('ref').onclick = () => { const b = window.parent.document.querySelector('.st-key-usa_gdp_refresh button'); if (b) b.click(); };
const fit = () => { const f = window.frameElement; if (f) f.style.height = Math.max(560, document.querySelector('.inf-card').offsetHeight + 4) + 'px'; };
new ResizeObserver(fit).observe(document.querySelector('.inf-card'));
const show = v => v === null || v === undefined ? 'n/a' : Number(v).toFixed(D.decimals) + D.suffix;
const tick = { color:'#9ca3af', font:{ size:11.5 } };
const tooltip = { backgroundColor:'#101010', borderColor:'#2f2f38', borderWidth:1, cornerRadius:4, padding:12,
  callbacks:{ label:c => c.dataset.label + ': ' + show(c.raw) } };
const plotX = sc => { sc.height = 54; };
const yAxis = () => ({ afterFit:sc => { sc.width = 66; }, beginAtZero:true, grace:'8%', border:{ display:false }, grid:{ display:false },
  title:{ display:true, text:D.axis, color:'#9ca3af', font:{ size:10.5 } },
  ticks:Object.assign({ padding:8, includeBounds:false, callback:v => +v.toFixed(2) + D.suffix }, tick) });
// clickable legend: a switched-off series turns grey
function legend(series, toggle) {
  $('lgd').innerHTML = '';
  series.forEach((c, i) => {
    const el = document.createElement('span'); el.style.cursor = 'pointer';
    el.innerHTML = '<i class="kb" style="background:' + c.color + '"></i>' + c.name;
    el.style.opacity = c.hidden ? .35 : 1;
    el.onclick = () => { c.hidden = !c.hidden; el.style.opacity = c.hidden ? .35 : 1; toggle(i, c.hidden); };
    $('lgd').appendChild(el);
  });
}
"""

TREND_JS = r"""
const N = D.labels.length;
let s = Math.max(0, N - 12), e = N - 1, view = { rec:[] };
$('presets').innerHTML = [['6m', 6], ['YTD', 'ytd'], ['1y', 12], ['2y', 24], ['3y', 36], ['5y', 60], ['10y', 120], ['All', 0]]
  .map(p => '<button type="button" data-n="' + p[1] + '">' + p[0] + '</button>').join('');
$('tip2').innerHTML = '<h4>Latest: ' + D.labels[N - 1] + '</h4><p>' +
  D.series.map(c => c.name + ': ' + show(c.data[N - 1])).join('<br>') + '</p>';
const shade = { id:'shade', beforeDatasetsDraw(ch) {
  const x = ch.scales.x, a = ch.chartArea, w = a.width / Math.max(1, view.rec.length), ctx = ch.ctx;
  ctx.save(); ctx.fillStyle = 'rgba(139,143,152,.18)';
  view.rec.forEach((r, i) => { if (r) ctx.fillRect(x.getPixelForValue(i) - w / 2, a.top, w + .5, a.height); });
  ctx.restore(); } };
const values = { id:'values', afterDatasetsDraw(ch) {
  if (ch.data.labels.length > 12) return;
  const ctx = ch.ctx; ctx.save(); ctx.fillStyle = '#fff'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ch.data.datasets.forEach((set, d) => {
    if (!ch.isDatasetVisible(d)) return;
    ch.getDatasetMeta(d).data.forEach((bar, i) => {
      const v = set.data[i]; if (v === null) return;
      ctx.font = '700 ' + Math.max(8.5, Math.min(11, bar.width * 0.36)) + 'px Roboto, sans-serif';
      ctx.fillText(v.toFixed(D.decimals), bar.x, bar.y + (v < 0 ? 8 : -8));
    }); });
  ctx.restore(); } };
const chart = new Chart($('c'), {
  type:'bar', plugins:[shade, values],
  data:{ labels:[], datasets:D.series.map(c => ({ label:c.name, data:[], borderColor:c.color, backgroundColor:c.color,
         borderWidth:0,
         barPercentage:0.9, categoryPercentage:0.84, maxBarThickness:90 })) },
  options:{ responsive:true, maintainAspectRatio:false, animation:false, layout:{ padding:{ top:24, right:6 } },
    interaction:{ mode:'index', intersect:false },
    scales:{ x:{ afterFit:plotX, grid:{ display:false }, border:{ color:'#a9a7ae' }, ticks:Object.assign({ maxRotation:0 }, tick) }, y:yAxis() },
    plugins:{ legend:{ display:false }, tooltip } }
});
legend(D.series, (i, hidden) => { chart.setDatasetVisibility(i, !hidden); chart.update('none'); });
function apply() {
  const cut = a => a.slice(s, e + 1), labels = cut(D.labels), long = labels.length > 36;
  view = { rec:cut(D.rec) };
  chart.data.labels = labels; D.series.forEach((c, i) => { chart.data.datasets[i].data = cut(c.data); });
  // on long ranges the bars of each month sit tight together so they stay visible
  chart.data.datasets.forEach(set => { set.barPercentage = long ? 1 : 0.9; set.categoryPercentage = long ? 1 : 0.84; });
  const every = labels.length > 180 ? 2 : 1, t = chart.options.scales.x.ticks;
  t.autoSkip = !long;
  t.callback = (v, i) => !long ? labels[i]
    : (labels[i].startsWith('Jan') && +labels[i].slice(-4) % every === 0 ? labels[i].slice(-4) : '');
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
apply();
"""

ITEMS_JS = r"""
document.querySelector('.rwrap').style.display = 'none';   // months are switched on and off in the legend
const last = D.series[D.series.length - 1];
$('tip2').innerHTML = '<h4>' + last.name + '</h4><p>' + D.labels.map((l, i) => l + ': ' + show(last.data[i])).join('<br>') + '</p>';
const values = { id:'values', afterDatasetsDraw(ch) {
  const ctx = ch.ctx; ctx.save(); ctx.fillStyle = '#fff'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ch.data.datasets.forEach((set, d) => {
    if (!ch.isDatasetVisible(d)) return;
    ch.getDatasetMeta(d).data.forEach((bar, i) => {
      const v = set.data[i]; if (v === null) return;
      ctx.font = '700 ' + Math.max(8.5, Math.min(11, bar.width * 0.36)) + 'px Roboto, sans-serif';
      ctx.fillText(v.toFixed(D.decimals), bar.x, bar.y + (v < 0 ? 8 : -8));
    }); });
  ctx.restore(); } };
// long names are broken into short lines under their columns
const wrap = name => name.split(' ').reduce((lines, word) => {
  const lastLine = lines[lines.length - 1];
  if (lastLine && (lastLine + ' ' + word).length <= 12) lines[lines.length - 1] = lastLine + ' ' + word;
  else lines.push(word);
  return lines; }, []);
const chart = new Chart($('c'), {
  type:'bar', plugins:[values],
  data:{ labels:D.labels.map(wrap), datasets:D.series.map(c => ({ label:c.name, data:c.data, hidden:c.hidden,
         backgroundColor:c.color, borderWidth:0, barPercentage:0.9, categoryPercentage:0.84, maxBarThickness:90 })) },
  options:{ responsive:true, maintainAspectRatio:false, animation:false, layout:{ padding:{ top:24, right:6 } },
    interaction:{ mode:'index', intersect:false },
    scales:{ x:{ afterFit:plotX, grid:{ display:false }, border:{ color:'#a9a7ae' },
                 ticks:{ color:'#9ca3af', font:{ size:10.5 }, autoSkip:false, maxRotation:0 } }, y:yAxis() },
    plugins:{ legend:{ display:false }, tooltip:Object.assign({}, tooltip, {
      callbacks:Object.assign({ title:i => D.labels[i[0].dataIndex] }, tooltip.callbacks) }) } }
});
legend(D.series, (i, hidden) => { chart.setDatasetVisibility(i, !hidden); chart.update('none'); });
"""


def card(style, payload, script):
    html = (HEADER.replace("__STYLE__", style) + BOX + "\n</div>\n<script>" + COMMON_JS + script
            + "</script></body></html>")
    st.components.v1.html(html.replace("__PAYLOAD__", json.dumps(payload)), height=580, scrolling=False)


def monthly(series_id, key):
    """Monthly index with unpublished months (such as Oct 2025) kept as blanks, so changes use the right months."""
    return fred(series_id, key).set_index("date")["value"].asfreq("MS")


def change(index, months, annualise=False):
    ratio = index / index.shift(months)
    return ((ratio ** (12 / months) if annualise else ratio) - 1) * 100


def trend(key, style, release, title, about, series, unit="Percent, seasonally adjusted",
          axis="Percent", suffix="%", decimals=2, start="2000-01-01"):
    """One bar card over time. series is a list of (name, colour, monthly pandas Series)."""
    data = pd.concat({name: values for name, _, values in series}, axis=1).loc[start:].dropna(how="all")
    usrec = fred("USREC", key)
    hit = set(usrec.loc[usrec["value"] == 1, "date"].dt.to_period("M"))
    card(style, {"title": title, "about": about, **release, "unit": unit + ". Source: FRED",
                 "axis": axis, "suffix": suffix, "decimals": decimals,
                 "labels": [f"{d:%b %Y}" for d in data.index], "rec": [d.to_period("M") in hit for d in data.index],
                 "series": [{"name": name, "color": colour, "data": numbers(data[name])} for name, colour, _ in series]},
         TREND_JS)


def items(key, style, release, title, about, groups, transform, unit="Percent, seasonally adjusted",
          axis="Percent", suffix="%", decimals=2):
    """Columns for each group, for the last three published months."""
    data = pd.DataFrame({name: transform(monthly(sid, key)) for name, sid in groups}).dropna(how="all")
    recent = data.tail(3)
    colours = ["#8e9099", "#f5a623", "#1a73e8"][-len(recent):]
    series = [{"name": f"{day:%Y-%m}", "color": colour, "hidden": i < len(recent) - 2, "data": numbers(recent.loc[day])}
              for i, (day, colour) in enumerate(zip(recent.index, colours))]
    card(style, {"title": title, "about": about + " Click a month in the legend to show it.", **release,
                 "unit": unit + ". Source: FRED", "axis": axis, "suffix": suffix, "decimals": decimals,
                 "labels": [name for name, _ in groups], "series": series}, ITEMS_JS)


OVER_YEAR, OVER_MONTH = (lambda s: change(s, 12)), (lambda s: change(s, 1))
GOLD, GREY, RED, SKY, BLUE, ORANGE = "#f7b83d", "#c9c9d6", "#ea5a3d", "#3daedb", "#1a73e8", "#f5a623"


def prices(key, style, release, name, total_id, core_id, groups):
    """CPI and PCE share one layout."""
    total, core = monthly(total_id, key), monthly(core_id, key)
    trend(key, style, release, f"US - {name} (Annualized Percent Change)",
          "Year on year and annualized changes.",
          [(f"{name} (SA, YoY)", GOLD, change(total, 12)), (f"Core {name} (SA, YoY)", GREY, change(core, 12)),
           (f"Core {name} (SA, 6-Month Annualized)", RED, change(core, 6, True)),
           (f"Core {name} (SA, 3-Month Annualized)", SKY, change(core, 3, True))])
    trend(key, style, release, f"US - {name} (Month on Month)", "Change from the month before.",
          [(f"{name} (SA, MoM)", BLUE, change(total, 1)), (f"Core {name} (SA, MoM)", ORANGE, change(core, 1))])
    items(key, style, release, f"US - {name} Items (YoY)", "Change from a year earlier.", groups, OVER_YEAR)
    items(key, style, release, f"US - {name} Items (MoM)", "Change from the month before.", groups, OVER_MONTH)


def retail(key, style, release):
    total, core = monthly("RSAFS", key), monthly("RSFSXMV", key)
    unit = "Percent, seasonally adjusted, not adjusted for inflation"
    trend(key, style, release, "US - Retail Sales (Annualized Percent Change)", "Year on year and annualized changes.",
          [("Retail Sales (YoY)", GOLD, change(total, 12)), ("Ex Motor Vehicles (YoY)", GREY, change(core, 12)),
                   ("Ex Motor Vehicles (6-Month Annualized)", RED, change(core, 6, True)),
                   ("Ex Motor Vehicles (3-Month Annualized)", SKY, change(core, 3, True))], unit=unit)
    trend(key, style, release, "US - Retail Sales (Month on Month)", "Change from the month before.",
          [("Retail Sales (MoM)", BLUE, change(total, 1)), ("Ex Motor Vehicles (MoM)", ORANGE, change(core, 1))],
          unit=unit)
    items(key, style, release, "US - Retail Sales by Category (YoY)", "Change from a year earlier.",
          RETAIL_ITEMS, OVER_YEAR, unit=unit)
    items(key, style, release, "US - Retail Sales by Category (MoM)", "Change from the month before.",
          RETAIL_ITEMS, OVER_MONTH, unit=unit)


def unemployment(key, style, release):
    rate, wide = monthly("UNRATE", key), monthly("U6RATE", key)
    trend(key, style, release, "US - Unemployment Rate", "U-3 is the headline rate. U-6 adds underemployed people.",
          [("Unemployment Rate (U-3)", GOLD, rate), ("Underemployment Rate (U-6)", SKY, wide)], decimals=1)
    trend(key, style, release, "US - Unemployment Rate (Monthly)", "The headline rate, month by month.",
          [("Unemployment Rate (U-3)", BLUE, rate)], decimals=1)
    items(key, style, release, "US - Unemployment Rate by Group", "Unemployment rate of each group.",
          JOBLESS_GROUPS, lambda s: s, decimals=1)


def payrolls(key, style, release):
    total, private = monthly("PAYEMS", key).diff(), monthly("USPRIV", key).diff()
    jobs = {"unit": "Change in jobs, thousands, seasonally adjusted", "axis": "Thousands of jobs",
            "suffix": "K", "decimals": 0}
    trend(key, style, release, "US - Nonfarm Payrolls (Average Change)", "Average monthly job gains.",
          [("3-Month Average", SKY, total.rolling(3, min_periods=2).mean()),
           ("6-Month Average", RED, total.rolling(6, min_periods=4).mean()),
           ("12-Month Average", GOLD, total.rolling(12, min_periods=9).mean())], **jobs)
    trend(key, style, release, "US - Nonfarm Payrolls (Monthly Change)", "Jobs added or lost each month.",
          [("Nonfarm Payrolls", BLUE, total), ("Private Payrolls", ORANGE, private)], **jobs)
    items(key, style, release, "US - Payrolls by Industry", "Monthly change in jobs in each industry.",
          PAYROLL_INDUSTRIES, lambda s: s.diff(), **jobs)


# page width and spacing of the GDP Growth Rate page (the app adds the logo heading itself)
PAGE_CSS = f"""<style>
html body [data-testid='stMainBlockContainer'] {{ max-width:1500px !important; width:calc(100% - 3rem) !important;
    margin:3rem auto 1rem auto !important; padding:0 !important; }}
html body [data-testid='stHeader'] {{ display:none !important; }}
html body [data-testid='stMainBlockContainer'] [data-testid='stVerticalBlock'] {{ gap:0 !important; }}
html body [data-testid='stApp'], html body [data-testid='stMain'] {{ background:{PAGE_BG} !important; }}
html body iframe {{ background:{PAGE_BG} !important; border:0 !important; color-scheme:dark; margin-bottom:16px; }}
.st-key-usa_gdp_refresh {{ display:none !important; }}
/* the section drop-down, drawn like the "Country: USD" box */
.st-key-usa_section svg {{ fill:#fff !important; color:#fff !important; }}
.st-key-usa_section {{ width:250px !important; margin:6px 0 12px; }}
.st-key-usa_section [data-baseweb='select'] > div, .st-key-usa_section [data-testid='stSelectbox'] > div > div {{
    background:#222227 !important; border:1px solid #34343c !important; border-radius:4px !important;
    min-height:30px !important; height:30px !important; cursor:pointer; font-size:11.5px !important; }}
.st-key-usa_section [data-testid='stSelectbox'] > div > div::before {{ content:'Section:'; color:#d1d5db;
    font-size:11.5px; align-self:center; padding-left:10px; white-space:nowrap; }}
.st-key-usa_section input, .st-key-usa_section [data-baseweb='select'] div {{ font-size:11.5px !important;
    font-weight:700; color:#fff !important; line-height:1.2 !important; }}
</style>"""


def main():
    st.markdown(PAGE_CSS, unsafe_allow_html=True)
    key = api_key()
    if not key:
        st.error("FRED_API_KEY was not found. Add FRED_API_KEY=your_key to the .env file in the app folder.")
        return
    if st.button("Refresh from FRED", key="usa_gdp_refresh"):
        fred.clear()
        gdp_release_dates.clear()
    section = st.selectbox("Section", list(SECTIONS), key="usa_section", label_visibility="collapsed")
    try:
        latest, following = gdp_release_dates(key, SECTIONS[section])
        release = {"latest": latest, "next": following}
        style = growth_style()
        if section == "GDP":
            growth_chart(key, style, release)
            component_chart(key, style, release)
        elif section == "CPI":
            prices(key, style, release, "CPI", "CPIAUCSL", "CPILFESL", CPI_ITEMS)
        elif section == "PCE":
            prices(key, style, release, "PCE", "PCEPI", "PCEPILFE", PCE_ITEMS)
        elif section == "Retail Sales":
            retail(key, style, release)
        elif section == "Unemployment Rate":
            unemployment(key, style, release)
        else:
            payrolls(key, style, release)
    except RuntimeError as problem:
        st.error(str(problem))


main()
