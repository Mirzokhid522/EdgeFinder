"""Core CPI YoY dashboard: the same card design as the Consumer Confidence page.

Countries that report quarterly are drawn from one quarter to the next, and every line is a smooth,
unbroken curve. The curve never goes above or below the readings it joins.

Data files: Inflation Data History/core_cpi_yoy_<country>.json
Install:    pip install streamlit pandas        (the chart library loads from the internet)
"""
import json
import re
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

# ---- page settings ----------------------------------------------------------
DATA_DIR_NAME = "Inflation Data History"
FILE_PREFIX = "core_cpi_yoy_"
CHART_TITLE = "Core Consumer Price Index, Year on Year"
INFO_TEXT = "Year-on-year change in consumer prices excluding food and energy."
HELP_TEXT = "Pick countries and a time range to compare. Hover the chart for values and release dates."
SOURCE = ""  # e.g. "TradingView"; leave empty to hide the source line
PALETTE = ["#38b6e8", "#ef4b3f", "#f5b93b", "#5fc450", "#8b6a5c", "#b07be0", "#2fc4b2", "#e87aa6"]
PAGE_BG = "#000000"     # the page; the card itself is #0f0f0f, as on Consumer Confidence
DEFAULT_RANGE = "5Y"
CHECK_EVERY = "30s"  # how often the open page looks for new data
# -----------------------------------------------------------------------------


def find_data_dir():
    here = Path(__file__).resolve().parent
    for base in (here.parent, here, Path.cwd()):
        p = base / DATA_DIR_NAME
        if p.is_dir():
            return p
    return None


def release_date(rec):
    """Release date of one record: a field with 'release' in its name, else 'date'."""
    names = [k for k in rec if "release" in k.lower()] + [k for k in rec if k.lower() == "date"]
    for k in names:
        if isinstance(rec[k], str):
            ts = pd.to_datetime(rec[k], errors="coerce")
            if not pd.isna(ts):
                return f"{ts.day} {ts:%b %Y}"
    return ""


def data_files(data_dir):
    return [f for f in sorted(Path(data_dir).glob(FILE_PREFIX + "*.json")) if ".backup" not in f.name]


def fingerprint(data_dir):
    """Changes whenever a data file is added, removed or rewritten."""
    out = []
    for f in data_files(data_dir):
        try:
            info = f.stat()
        except OSError:  # file is being replaced right now
            continue
        out.append((f.name, info.st_mtime_ns, info.st_size))
    return tuple(out)


def parse_period(period):
    """'Sep 2026', 'September 2026', '2026-09' or 'Q3 2026' -> first day of that month."""
    text = str(period).strip()
    q = re.fullmatch(r"Q([1-4])[ -]?(\d{4})|(\d{4})[ -]?Q([1-4])", text, re.IGNORECASE)
    if q:
        quarter = int(q.group(1) or q.group(4))
        year = int(q.group(2) or q.group(3))
        return pd.Timestamp(year, quarter * 3, 1)  # a quarter sits on its last month
    for fmt in ("%b %Y", "%B %Y", "%Y-%m"):
        ts = pd.to_datetime(text, format=fmt, errors="coerce")
        if not pd.isna(ts):
            return ts
    return pd.NaT


def load(data_dir):
    rows, skipped = [], []
    for f in data_files(data_dir):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            country = d.get("country") or f.stem[len(FILE_PREFIX):].replace("_", " ").title()
            records = (d.get("match") or {}).items()
        except Exception:
            skipped.append(f.name)
            continue
        for period, rec in records:
            val = rec.get("used") if isinstance(rec, dict) else None
            ts = parse_period(period)
            if val is None or pd.isna(ts):
                continue
            rows.append({"country": country, "date": ts, "value": float(val), "released": release_date(rec)})
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.drop_duplicates(["country", "date"], keep="last")
    return df, skipped


PAGE_CSS = f"""<style>
html body .stApp, html body [data-testid='stAppViewContainer'], html body [data-testid='stMain'],
html body [data-testid='stHeader'], html body [data-testid='stMainBlockContainer'] {{ background:{PAGE_BG} !important; }}
html body iframe {{ background:{PAGE_BG} !important; border:0 !important; color-scheme:dark; }}
html body [data-testid='stMainBlockContainer'] {{ max-width:1500px !important; width:calc(100% - 3rem) !important;
    margin:2.5rem auto 2rem auto !important; padding:0 !important; }}
</style>"""

CARD = r"""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
  html, body { background:__PAGE_BG__; margin:0; padding:0; color:#e4e4ea; font-family:Roboto,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif; }
  .card { background:#0f0f0f; padding:14px 16px 16px; border-radius:8px; box-sizing:border-box; }
  .top { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; padding-bottom:10px; border-bottom:1px solid #222228; }
  .ttl { font-size:20px; font-weight:700; color:#fff; letter-spacing:.2px; }
  .ico { display:inline-block; position:relative; width:18px; height:18px; border-radius:50%; text-align:center; font-size:12px; line-height:18px;
         font-weight:700; margin-left:10px; color:#232428; vertical-align:middle; cursor:help; outline:none; }
  .i1 { background:#e5a11c; } .i2 { background:#f8605f; }
  .tip { display:none; position:absolute; top:18px; left:-10px; width:300px; padding-top:8px; z-index:60; text-align:left; font-weight:400; font-size:12.5px; line-height:1.5; }
  .tip div { background:#18181c; border:1px solid #34343c; border-radius:6px; padding:12px 14px; color:#d1d5db; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .ico:hover .tip, .ico:focus .tip { display:block; }
  .pills { display:flex; gap:8px; align-items:center; flex-wrap:wrap; justify-content:flex-end; }
  .rel { text-align:right; font-size:11px; color:#9ca3af; line-height:1.5; white-space:nowrap; } .rel b { color:#e5e7eb; font-weight:600; }
  .wrap { position:relative; }
  button.pill { background:#222227; color:#e5e7eb; font:11.5px Roboto,sans-serif; height:30px; padding:0 10px; border:1px solid #34343c; border-radius:4px;
                min-width:150px; display:flex; justify-content:space-between; align-items:center; gap:12px; cursor:pointer; }
  button.pill:hover, button.pill.open { background:#2f2f37; } .caret { font-size:10px; color:#d1d5db; }
  .pop { display:none; position:absolute; right:0; top:calc(100% + 6px); background:#18181c; border:1px solid #34343c; border-radius:6px; padding:14px;
         z-index:70; box-shadow:0 8px 24px rgba(0,0,0,.45); }
  .pop.open { display:block; }
  #cpop { min-width:190px; } #cpop label { display:flex; gap:9px; align-items:center; padding:4px 0; font-size:13px; cursor:pointer; white-space:nowrap; }
  #rpop { width:290px; } .cap { display:block; font-size:11px; color:#9ca3af; margin:0 0 4px; text-transform:uppercase; letter-spacing:.04em; }
  .row { display:flex; gap:10px; margin-bottom:12px; } .row > div { flex:1; }
  .row select { color-scheme:dark; width:100%; background:#222227; color:#fff; border:1px solid #34343c; border-radius:3px; padding:7px 6px; font-size:13px; }
  .presets { display:flex; flex-wrap:wrap; gap:6px; }
  .presets button { background:#222227; color:#e5e7eb; border:1px solid #34343c; border-radius:4px; padding:4px 11px; font-size:12px; cursor:pointer; }
  .presets button:hover { background:#3d4ccc; border-color:#3d4ccc; color:#fff; }
  .src { text-align:right; font-size:10.5px; font-style:italic; color:#8e9099; margin:6px 0 2px; }
  .lgd { display:flex; flex-wrap:wrap; gap:6px 24px; margin:8px 0 4px 4px; font-size:12px; color:#e6e6e8; }
  .lgd span { display:inline-flex; align-items:center; gap:8px; } .lgd i { width:28px; height:3px; border-radius:2px; display:inline-block; }
  .box { position:relative; height:420px; width:100%; margin-top:4px; }
</style></head><body><div class="card">
  <div class="top">
    <div><span class="ttl" id="ttl"></span><span class="ico i1" tabindex="0">i<span class="tip"><div id="tip1"></div></span></span><span class="ico i2" tabindex="0">?<span class="tip"><div id="tip2"></div></span></span></div>
    <div class="pills"><div class="rel">Latest Release: <b id="rel"></b></div>
      <div class="wrap"><button class="pill" id="cbtn" type="button"><span id="ctxt"></span><span class="caret">&#9660;</span></button><div class="pop" id="cpop"></div></div>
      <div class="wrap"><button class="pill" id="rbtn" type="button"><span id="rtxt"></span><span class="caret">&#9660;</span></button>
        <div class="pop" id="rpop">
          <div class="row"><div><span class="cap">From</span><select id="from"></select></div><div><span class="cap">To</span><select id="to"></select></div></div>
          <span class="cap">Quick ranges</span><div class="presets" id="presets"></div>
        </div></div>
    </div>
  </div>
  <div class="src" id="src"></div><div class="lgd" id="lgd"></div>
  <div class="box"><canvas id="c"></canvas></div>
</div>
<script>
const D = __PAYLOAD__;
const $ = id => document.getElementById(id), N = D.labels.length;
let off = new Set();
try { off = new Set(JSON.parse(localStorage.getItem('core_cpi_off') || '[]')); } catch (e) {}
let s = 0, e = N - 1;
const has = v => v !== null && v !== undefined;
function preset(k) {
  e = N - 1;
  if (k === 'All') s = 0;
  else if (k === 'YTD') s = Math.max(0, D.months.findIndex(m => Math.floor(m / 12) === Math.floor(D.months[e] / 12)));
  else s = Math.max(0, N - 1 - (k.endsWith('M') ? parseInt(k) : parseInt(k) * 12));
}
$('ttl').textContent = D.title; $('rel').textContent = D.latest || 'N/A';
$('src').textContent = D.source ? 'Source: ' + D.source : '';
$('tip1').textContent = D.info; $('tip2').textContent = D.help;

const crosshair = { id:'crosshair', afterDatasetsDraw(ch) {
  const a = ch.tooltip && ch.tooltip.opacity ? ch.tooltip.getActiveElements() : [];
  if (!a.length) return;
  const x = a[0].element.x, c = ch.ctx, ar = ch.chartArea;
  c.save(); c.strokeStyle = '#9a9aa3'; c.lineWidth = 1; c.beginPath(); c.moveTo(x, ar.top); c.lineTo(x, ar.bottom); c.stroke(); c.restore(); } };

const chart = new Chart($('c'), {
  type:'line', data:{ datasets:[] }, plugins:[crosshair],
  options:{ responsive:true, maintainAspectRatio:false, animation:false, parsing:false, normalized:true,
    layout:{ padding:{ top:8, right:10 } },
    interaction:{ mode:'nearest', axis:'x', intersect:false },
    scales:{
      x:{ type:'linear', grid:{ display:false }, border:{ color:'#a9a7ae' },
          ticks:{ color:'#9ca3af', font:{ size:11.5 }, maxRotation:0, callback:v => D.labels[v] || '' } },
      y:{ grid:{ color:c => c.tick.value === 0 ? '#6a6c74' : 'rgba(255,255,255,0.05)' }, border:{ display:false },
          ticks:{ color:'#9ca3af', font:{ size:11.5 }, padding:8, callback:v => +v.toFixed(1) + '%' } }
    },
    plugins:{ legend:{ display:false },
      tooltip:{ backgroundColor:'#141418', borderColor:'#2f2f38', borderWidth:1, cornerRadius:4, padding:12, titleColor:'#fff',
        titleFont:{ size:12, weight:'700' }, titleMarginBottom:10, bodyColor:'#e5e7eb', bodyFont:{ size:11 }, bodySpacing:8,
        boxWidth:6, boxHeight:6, boxPadding:6, caretSize:0, filter:i => has(i.raw.y),
        callbacks:{ title:i => i.length ? D.labels[i[0].parsed.x] : '',
          label:i => i.dataset.label + ': ' + i.raw.y.toFixed(1) + '%' + (i.raw.r ? '  (' + i.raw.r + ')' : ''),
          labelColor:i => ({ borderColor:i.dataset.borderColor, backgroundColor:i.dataset.borderColor }) } } }
  }
});

function apply() {
  const shown = D.series.filter(c => !off.has(c.name));
  // only real readings are plotted, so a quarterly country runs straight from one quarter to the next
  chart.data.datasets = shown.map(c => ({ label:c.name, borderColor:c.color, backgroundColor:c.color, borderWidth:2.2,
    cubicInterpolationMode:'monotone', pointRadius:e - s <= 30 ? 3 : 0, pointHoverRadius:5,
    data:D.labels.map((_, i) => ({ x:i, y:c.values[i], r:c.released[i] })).filter(p => has(p.y)) }));
  const vals = [];
  shown.forEach(c => {
    for (let i = s; i <= e; i++) if (has(c.values[i])) vals.push(c.values[i]);
    // the readings just outside the range, because the line runs on to the edges of the chart
    for (let i = s - 1; i >= 0; i--) if (has(c.values[i])) { vals.push(c.values[i]); break; }
    for (let i = e + 1; i < N; i++) if (has(c.values[i])) { vals.push(c.values[i]); break; }
  });
  const x = chart.options.scales.x, y = chart.options.scales.y;
  x.min = s; x.max = e === s ? s + 1 : e;
  const step = [1, 2, 3, 6, 12, 24].find(t => (e - s) / t <= 14) || 24;
  x.afterBuildTicks = axis => { axis.ticks = []; for (let i = s; i <= e; i++) if (D.months[i] % step === 0) axis.ticks.push({ value:i }); };
  if (vals.length) {
    const lo = Math.min(...vals), hi = Math.max(...vals), pad = Math.max(0.3, (hi - lo) * 0.08);
    y.min = Math.floor(lo - pad); y.max = Math.ceil(hi + pad);
  }
  chart.update('none');
  $('lgd').innerHTML = '';
  shown.forEach(c => { const el = document.createElement('span'), i = document.createElement('i'); i.style.background = c.color;
    el.append(i, c.name); $('lgd').append(el); });
  $('ctxt').textContent = 'Country: ' + (shown.length === D.series.length ? 'All' : shown.length === 0 ? 'None'
    : shown.length <= 2 ? shown.map(c => c.name).join(', ') : shown.length + ' selected');
  $('from').value = s; $('to').value = e;
  $('rtxt').textContent = D.labels[s] + ' - ' + D.labels[e];
}

D.series.forEach(c => {
  const label = document.createElement('label'), box = document.createElement('input');
  box.type = 'checkbox'; box.checked = !off.has(c.name);
  box.onchange = () => { box.checked ? off.delete(c.name) : off.add(c.name);
    try { localStorage.setItem('core_cpi_off', JSON.stringify([...off])); } catch (x) {} apply(); };
  label.append(box, c.name); $('cpop').append(label);
});
D.labels.forEach((l, i) => { $('from').add(new Option(l, i)); $('to').add(new Option(l, i)); });
$('from').onchange = () => { s = +$('from').value; if (s > e) e = s; apply(); };
$('to').onchange = () => { e = +$('to').value; if (e < s) s = e; apply(); };
['6M', 'YTD', '1Y', '2Y', '3Y', '5Y', 'All'].forEach(k => { const b = document.createElement('button'); b.type = 'button'; b.textContent = k;
  b.onclick = () => { preset(k); apply(); }; $('presets').append(b); });
const close = () => ['c', 'r'].forEach(p => { $(p + 'pop').classList.remove('open'); $(p + 'btn').classList.remove('open'); });
['c', 'r'].forEach(p => $(p + 'btn').onclick = () => { const was = $(p + 'pop').classList.contains('open'); close();
  if (!was) { $(p + 'pop').classList.add('open'); $(p + 'btn').classList.add('open'); } });
document.addEventListener('click', ev => { if (!ev.target.closest('.wrap')) close(); });
preset(D.range); apply();
const fit = () => { const f = window.frameElement; if (f) f.style.height = (document.querySelector('.card').offsetHeight + 4) + 'px'; };
new ResizeObserver(fit).observe(document.querySelector('.card'));
</script></body></html>
"""


def build_payload(df):
    """One slot per month from the first reading to the newest; None where a country reports nothing."""
    number = df["date"].dt.year * 12 + df["date"].dt.month - 1
    df = df.assign(month=number)
    months = list(range(int(number.min()), int(number.max()) + 1))
    series = []
    for i, country in enumerate(sorted(df["country"].unique())):
        own = df[df["country"] == country].set_index("month")
        own = own[~own.index.duplicated(keep="last")]
        series.append({"name": country, "color": PALETTE[i % len(PALETTE)],
                       "values": [float(own.at[m, "value"]) if m in own.index else None for m in months],
                       "released": [own.at[m, "released"] if m in own.index else "" for m in months]})
    released = pd.to_datetime(df["released"], format="%d %b %Y", errors="coerce").max()
    return {"title": CHART_TITLE, "info": INFO_TEXT, "help": HELP_TEXT, "source": SOURCE, "range": DEFAULT_RANGE,
            "latest": "" if pd.isna(released) else f"{released:%b} {released.day}, {released.year}",
            "months": months, "labels": [f"{pd.Timestamp(m // 12, m % 12 + 1, 1):%b %Y}" for m in months],
            "series": series}


st.markdown(PAGE_CSS, unsafe_allow_html=True)

data_dir = find_data_dir()
if data_dir is None:
    st.error(f"Folder '{DATA_DIR_NAME}' not found next to your main file.")
    st.stop()


def watch_data():
    """Rerun the whole page as soon as the files differ from what is on screen."""
    if fingerprint(data_dir) != st.session_state.get("core_cpi_files"):
        st.rerun()


st.session_state["core_cpi_files"] = fingerprint(data_dir)  # taken before reading, so nothing is missed
df, skipped = load(data_dir)
if hasattr(st, "fragment"):  # Streamlit 1.37 or newer
    st.fragment(run_every=CHECK_EVERY)(watch_data)()
else:
    st.warning("Auto-update needs a newer Streamlit. Run:  pip install -U streamlit")
if skipped:
    st.warning("Could not read: " + ", ".join(skipped))

if df.empty:
    st.warning(f"No {FILE_PREFIX}*.json files found in '{DATA_DIR_NAME}'.")
    st.stop()

newest = df.groupby("country")["date"].max().to_dict()
previous = st.session_state.get("core_cpi_newest", newest)
for name, date in newest.items():
    if name not in previous or date > previous[name]:
        st.toast(f"New data: {name}, {date:%b %Y}")
st.session_state["core_cpi_newest"] = newest

html = CARD.replace("__PAGE_BG__", PAGE_BG).replace("__PAYLOAD__", json.dumps(build_payload(df)).replace("</", "<\\/"))
components.html(html, height=560, scrolling=False)