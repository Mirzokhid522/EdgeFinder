"""Economic Context page: an economic heatmap for each currency, showing the indicators the Asset Scorecard scores.

Data, scoring and updating all come from your Asset Scorecard page file, whatever it is named: the same macro files,
the same Trading Economics reads (no browser window in normal use), yellow dates for coming releases and automatic
updates after each release, while the page is open.
Run on its own:  streamlit run economic_context.py
Or add it to your app:  st.Page("economic_context.py", title="Economic Context")
"""
import datetime as dt
import importlib.util
import math
import re
import sys
from html import escape
from pathlib import Path

import streamlit as st

HERE = Path(__file__).resolve().parent


def load_scorecard():
    """The Asset Scorecard page as a module, whatever its file is called (e.g. 48_Asset_Scorecard.py).
    Looks beside this file, then in the folder above and its sub-folders. The newest usable copy wins."""
    found = [p for folder in (HERE, HERE.parent, *(d for d in HERE.parent.iterdir() if d.is_dir()))
             for p in folder.glob("*.py")]
    # recognised by what is inside, not by the file name
    texts = {p: p.read_text(encoding="utf-8", errors="ignore") for p in set(found)}
    usable = [p for p, t in texts.items()
              if re.search(r"^def _auto_update\(", t, re.M) and re.search(r"^def macro_cells_ccy\(", t, re.M)]
    if not usable:
        st.error("Economic Context could not find the updated Asset Scorecard code (the version with automatic updates) "
                 f"in {HERE} or the folders beside it. Paste the new asset_scorecard.py into your scorecard page; "
                 "its file name can stay as it is.")
        st.stop()
    path = max(usable, key=lambda p: (p.parent == HERE, p.stat().st_mtime))
    stamp = (str(path), path.stat().st_mtime)
    module = sys.modules.get("asset_scorecard_shared")
    if module is None or getattr(module, "_stamp", None) != stamp:      # first use, or the file was edited
        spec = importlib.util.spec_from_file_location("asset_scorecard_shared", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(spec.name, None)
            raise
        module._stamp = stamp
    return module


sc = load_scorecard()

CURRENCIES = ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"]
COLUMNS = ["gdp", "mpmi", "spmi", "retail", "conf", "cpi", "ppi", "pce", "rate",
           "nfp", "unemp", "claims", "adp", "jolts"]          # the scorecard's scored macro columns, in its order
RECENT_DAYS = 7                  # a release this new has its date in orange


def share(values):
    """Bullish share of the rows that are not neutral, as the heatmap counts it."""
    bull, bear = values.count(1), values.count(-1)
    return bull / (bull + bear) if bull + bear else None


# ------------------------------------------------------------------ rows: the scorecard's readings and scores
def macro_data():
    """Exactly what the scorecard loads: macro files, release dates, Trading Economics releases, 2-year yields."""
    data, _ = sc.load_macro()
    sc.add_release_dates(data)
    sc.prefer_te_readings(data)
    data.update({("yield", c): p for c, p in sc.load_yields().items()})
    return data


def row_name(column, ccy, reading):
    if ccy == "USD" and column in sc.USD_NAMES:
        return sc.USD_NAMES[column]
    if column in ("mpmi", "spmi", "cpi", "ppi"):
        return sc.NAMES[column]
    own = (reading or {}).get("name")
    if column == "retail":
        return own or ("Retail Sales QoQ" if ccy == "NZD" else "Retail Sales MoM")
    return own or sc.NAMES[column]


def yield_row(data, ccy, money, stocks):
    points = data.get(("yield", ccy))
    name = f"{sc.YIELD_CODE[ccy]}02 Yield ({sc.YIELD_SMA_DAYS} day SMA)"
    row = {"name": name, "money": money, "stocks": stocks, "day": None, "coming": None, "estimated": False,
           "vs_previous": False, "surprise": "-", "actual": "-", "forecast": "-", "previous": "-"}
    if points and len(points) >= sc.YIELD_SMA_DAYS:
        values = [v for _, v in points]
        avg = sum(values[-sc.YIELD_SMA_DAYS:]) / sc.YIELD_SMA_DAYS
        row.update(day=points[-1][0], actual=f"{values[-1]:.3f}%", previous=f"SMA {avg:.3f}%",
                   surprise=f"{values[-1] - avg:+.3f}%")
    else:                                               # no yield file: the scorecard uses the real rate
        real = sc.real_rate(data, ccy)[0]
        if real is None:
            return None
        row.update(name="Real Interest Rate", actual=f"{real:+.2f}%")
    return row


def heat_rows(data, ccy):
    money = sc.macro_cells_ccy(data, ccy)
    stocks = sc.macro_cells_asset(data, "us_index" if ccy == "USD" else "foreign_index", ccy)
    rows = []
    for k in COLUMNS:
        if k in sc.US_ONLY and ccy != "USD":
            continue
        score, stock = money[k][0] or 0, stocks[k][0] or 0
        if k == "rate":
            row = yield_row(data, ccy, score, stock)
            if row:
                rows.append(row)
            continue
        reading = data.get((k, ccy))
        event = sc.upcoming_event(ccy, column=k)
        coming = sc._local_day(event["time"]) if event else None
        row = {"name": row_name(k, ccy, reading), "money": score, "stocks": stock, "coming": coming, "day": None,
               "estimated": False, "vs_previous": False, "surprise": "-", "actual": "-", "forecast": "-",
               "previous": "-"}
        if not reading:
            if ccy == "USD" or coming:                  # a USD gap stays visible, as on the scorecard
                rows.append(row)
            continue
        actual = reading["actual"]
        bench = sc.benchmark(reading)[0]
        released = reading.get("released")
        row["day"] = released[0] if released else sc.estimate_release(reading["label"], k)
        row["estimated"] = not released
        row["actual"] = sc.num(actual, k, actual)
        row["forecast"] = sc.num(reading.get("forecast"), k, actual)
        row["previous"] = sc.num(sc.previous_of(k, ccy, reading), k, actual)
        if bench is not None:
            gap = round(actual - bench, 4)
            frac = any(x != int(x) for x in (actual, bench))
            row["surprise"] = sc.num(gap, k, actual, True, frac)
            row["vs_previous"] = reading.get("forecast") is None
        rows.append(row)
    return rows


def macro_total(cells):
    return sum(v for v, _ in cells.values() if v is not None)


def eco_scores(data, ccy):
    """([(asset, score)], [(pair, score)]) from the macro columns of the scorecard, highest first."""
    assets = [(name, macro_total(sc.macro_cells_asset(data, spec[0], ccy)))
              for name, spec in sc.ASSETS.items() if sc.INDEX_CCY.get(name, "USD") == ccy]
    pairs = [(p, macro_total(sc.macro_cells_fx(data, p[:3], p[3:]))) for p in sc.PAIRS if ccy in (p[:3], p[3:])]
    return tuple(sorted(x, key=lambda i: -i[1]) for x in (assets, pairs))


# ------------------------------------------------------------------ page drawing
TONE = {1: "p", -1: "n", 0: "z"}
WORD = {1: "Bullish", -1: "Bearish", 0: "Neutral"}


def dial(part, label):
    """Round white dial from 0 (all bearish) to 1 (all bullish)."""
    def pt(deg, rad):                                        # degrees clockwise from straight up
        a = math.radians(deg)
        return f"{100 + rad * math.sin(a):.1f},{100 - rad * math.cos(a):.1f}"

    out = ['<svg viewBox="0 0 200 200" width="190"><circle cx="100" cy="100" r="96" fill="#fff" stroke="#c9c9c9" '
           'stroke-width="7"/>']
    for a0, a1, colour in ((-130, -30, "#f4514c"), (30, 130, "#3b49c9")):
        out.append(f'<path d="M{pt(a0, 74)}A74,74 0 0 1 {pt(a1, 74)}" fill="none" stroke="{colour}" stroke-width="19"/>')
    for deg in (-130, -65, 0, 65, 130):
        out.append(f'<path d="M{pt(deg, 66)}L{pt(deg, 82)}" stroke="#222" stroke-width="2"/>')
    out.append(f'<text x="100" y="78" font-size="21" fill="#222" text-anchor="middle">{label}</text>')
    if part is not None:
        deg = -130 + 260 * part
        out.append(f'<path class="g-needle" style="--a:{deg:.1f}deg;transform-origin:100px 100px" '
                   f'd="M95,100L100,30L105,100L100,120Z" fill="#e8603c"/>')
    out.append(f'<circle cx="100" cy="100" r="13" fill="#3b82f6" stroke="#8a8a8a" stroke-width="2"/>'
               f'<text x="100" y="168" font-size="23" fill="#101010" text-anchor="middle">'
               f'{"—" if part is None else f"{part:.0%}"}</text></svg>')
    return "".join(out)


def selector(ccy, scores):
    """Currency dropdown: search box, tick on the chosen one, net score on the right."""
    items = "".join(
        f'<div class="item{" on" if c == ccy else ""}" data-symbol="{c}"><i>{"&#10003;" if c == ccy else ""}</i>'
        f'<span>{c}</span><b>{"&mdash;" if scores[c] is None else scores[c]}</b></div>' for c in CURRENCIES)
    return (f'<div class="pick"><div class="ddt"><span>Currency: <b>{ccy}</b></span><span>&#9662;</span></div>'
            f'<div class="dd" id="dd"><input id="search" placeholder="&#128269; Type to search" autocomplete="off">'
            f'<div id="list">{items}</div></div></div>')


def score_table(title, rows):
    if not rows:
        return ""
    body = "".join(f'<tr class="{TONE[(v > 0) - (v < 0)]}"><td>{name}</td><td>{v}</td></tr>' for name, v in rows)
    return f'<table class="scores"><tr class="head"><th>Asset</th><th>{title}</th></tr>{body}</table>'


def date_td(r, today):
    """The last release day; the coming one, highlighted yellow, once the calendar has it."""
    if r["coming"]:
        return f'<td class="c"><span class="coming">{r["coming"]:%b} {r["coming"].day}, {r["coming"]:%y}</span></td>'
    if not r["day"]:
        return '<td class="c">-</td>'
    text = f'{"~" if r["estimated"] else ""}{r["day"]:%b} {r["day"].day}, {r["day"]:%y}'
    recent = "recent" if (today - r["day"]).days <= RECENT_DAYS else ""
    return f'<td class="c {recent}">{text}</td>'


def board(ccy, rows, scores, assets, pairs):
    today = dt.date.today()
    lines = ""
    for r in rows:
        mark = '<sup title="No forecast: compared with the previous release">*</sup>' if r["vs_previous"] else ""
        lines += (f'<tr><td>{escape(r["name"])}</td>{date_td(r, today)}'
                  f'<td class="c fill {TONE[r["stocks"]]}">{escape(r["surprise"])}{mark}</td>'
                  f'<td class="c t{TONE[r["money"]]}">{escape(r["actual"])}</td>'
                  f'<td class="c">{escape(r["forecast"])}</td><td class="c">{escape(r["previous"])}</td><td class="gap"></td>'
                  f'<td class="c fill {TONE[r["money"]]}">{WORD[r["money"]]}</td><td class="gap"></td>'
                  f'<td class="c fill {TONE[r["stocks"]]}">{WORD[r["stocks"]]}</td></tr>')
    if not rows:
        lines = '<tr><td colspan="10" class="c">No data yet. Press the update button below.</td></tr>'
    money, stocks = (share([r[k] for r in rows]) for k in ("money", "stocks"))

    def total(part):
        if part is None:
            return '<td class="c fill z">—</td>'
        return f'<td class="c fill {"p" if part > .5 else "n" if part < .5 else "z"}">{part:.2%}</td>'

    widths = (20, 11, 12, 11, 9, 10, 1, 12.5, 1, 12.5)
    cols = "".join(f'<col style="width:{w}%">' for w in widths)
    heads = "".join(f"<th>{h}</th>" if h else '<th class="gap"></th>' for h in (
        f"{ccy} Economic Data", "Date", "Surprise", "Actual", "Forecast", "Previous", "", f"{ccy} Impact", "",
        "Stocks Impact"))
    table = (f'<div class="scroll"><table class="heat"><colgroup>{cols}</colgroup><tr class="head">{heads}</tr>{lines}'
             f'<tr class="total"><td colspan="7"></td>{total(money)}<td class="gap"></td>{total(stocks)}</tr></table></div>')
    lower = (f'<div class="lower"><div>{score_table("Macro/Eco Score", assets)}</div>'
             f'<div>{score_table("Eco Score (relative to counter currency)", pairs)}</div>'
             f'<div class="dials">{dial(money, ccy)}{dial(stocks, "Stocks")}</div></div>')
    return (f'<div class="frame"><div class="title">{ccy} Economic Heatmap</div>{selector(ccy, scores)}{table}{lower}'
            '<div class="note"><span class="coming">Yellow date</span> = coming release</div>'
            '<div class="note">For information only, not financial advice.</div></div>')


# An original little character that hops while the data loads (grey "LOADING..." under it, no box).
MASCOT = ('<svg viewBox="0 0 90 96" width="62" height="66" style="display:block;overflow:visible">'
          '<ellipse class="ecb-sh" cx="45" cy="88" rx="20" ry="4" fill="#fff" fill-opacity=".14"/>'
          '<g class="ecb-hop"><ellipse cx="35" cy="78" rx="8" ry="3.4" fill="#3437c0"/>'
          '<ellipse cx="55" cy="78" rx="8" ry="3.4" fill="#3437c0"/>'
          '<circle cx="45" cy="46" r="29" fill="#4f8cf5"/><ellipse cx="45" cy="57" rx="17" ry="15" fill="#b9d0fb" fill-opacity=".55"/>'
          '<circle cx="35" cy="40" r="8" fill="#fff"/><circle cx="55" cy="40" r="8" fill="#fff"/>'
          '<circle cx="37" cy="41" r="3.6" fill="#101010"/><circle cx="57" cy="41" r="3.6" fill="#101010"/>'
          '<path d="M41 52 Q45 57 49 52" fill="none" stroke="#101010" stroke-width="2.2" stroke-linecap="round"/></g></svg>')
MASCOT_CSS = (".ecb-hop{animation:ecb-hop .55s ease-in-out infinite alternate}"
              ".ecb-sh{animation:ecb-sh .55s ease-in-out infinite alternate;transform-box:fill-box;transform-origin:center}"
              "@keyframes ecb-hop{to{transform:translateY(-14px)}}@keyframes ecb-sh{to{transform:scale(.7);opacity:.5}}")
LOADER = f"<div class='ec-load'><div class='ec-box'>{MASCOT}<span>LOADING...</span></div></div>"
LOADER_CSS = (".ec-load{position:fixed;inset:0;z-index:99999;background:#101010;display:flex;justify-content:center;align-items:center;animation:ecgone 0s 12s forwards}@keyframes ecgone{to{visibility:hidden}}"
              ".ec-box{display:flex;flex-direction:column;align-items:center;gap:12px}"
              ".ec-box span{color:#8b8f98;font:700 21px Inter,Roboto,Arial,sans-serif;letter-spacing:.14em}" + MASCOT_CSS)

UI_DIR = HERE / "economic_context_ui"
UI_HTML = """<!DOCTYPE html><html><head><meta charset="UTF-8"><style>
 @import url('https://fonts.googleapis.com/css2?family=Roboto:ital,wght@0,400;0,500;0,700;1,400&display=swap');
 :root{color-scheme:dark}
 *{box-sizing:border-box}
 body{margin:0;background:#101010;color:#d6d7dc;font:14px Inter,"Segoe UI",Roboto,sans-serif}
 .frame{padding:12px 6px 16px}
 .title{font-size:21px;margin-bottom:10px}
 .pick{position:relative;max-width:260px;margin-bottom:10px}
 .ddt{display:flex;justify-content:space-between;cursor:pointer;background:#1f1f22;border:1px solid #2a2a2e;border-radius:6px;padding:7px 12px;font-size:15px}
 .dd{display:none;position:absolute;z-index:9;top:100%;left:0;width:100%;background:#1f1f22;border:1px solid #2a2a2e} .dd.open{display:block}
 #search{width:100%;background:transparent;border:0;border-bottom:1px solid #2a2a2e;color:#fff;padding:8px 10px;outline:0;font:inherit}
 #list{height:240px;overflow-y:auto}
 .item{display:flex;padding:4px 10px 4px 4px;cursor:pointer} .item:hover,.item.on{background:#1f1f22}
 .item i{width:18px;font-style:normal;text-align:center} .item span{flex:1} .item b{font-weight:400}
 .scroll{overflow-x:auto}
 table{width:100%;border-collapse:collapse;background:#101010}
 th{background:#1f1f22}
 table.heat{min-width:860px;table-layout:fixed}
 th{font-weight:400;font-size:15px;padding:8px 6px;border:1px solid #262626;text-align:center}
 th:first-child{text-align:left} th.gap{border:0;padding:0;background:#101010}
 td{padding:7px 8px;font-size:14.5px;border-bottom:1px solid #262626;overflow-wrap:anywhere}
 td.gap{border:0;padding:0} .total td{border:0;padding-top:10px;padding-bottom:10px} .total td.fill{font-size:16px}
 .c{text-align:center} .recent{color:#f5a93a}
 .fill{color:#fff} .fill.p{background:#3f48c4} .fill.n{background:#f4636a} .fill.z{background:#64676d}
 .tp{color:#6ea8ff} .tn{color:#f4636a}
 .lower{display:grid;grid-template-columns:1fr 1fr 400px;gap:8px;margin-top:16px;align-items:start}
 .dials{display:flex;justify-content:space-around}
 table.scores td,table.scores th{text-align:center;border:0;padding:6px;font-size:13.5px}
 table.scores .head th{background:#1f1f22;font-weight:700}
 .scores tr.p{background:#3f48c4} .scores tr.n{background:#b4626a} .scores tr.z{background:#64676d}
 .coming{display:inline-block;background:#ffd60a;color:#101010;font-weight:700;border-radius:3px;padding:0 6px;white-space:nowrap}
 .note{color:#98999f;font-size:11.5px;padding-top:10px}
 .g-needle{transform:rotate(var(--a));animation:gsweep .9s cubic-bezier(.2,.8,.2,1)}
 @keyframes gsweep{from{transform:rotate(-130deg)}}
 svg{max-width:100%;height:auto}
 @media(max-width:900px){.lower{grid-template-columns:1fr}}
 #tip{position:fixed;display:none;z-index:50;pointer-events:none;white-space:pre-line;max-width:320px;background:#101010;color:#ffffff;border:1px solid #1f2320;border-radius:8px;padding:8px 11px;font-size:12px;line-height:1.5}
 [data-tip]{cursor:help}
 .ldr{display:flex;flex-direction:column;gap:14px;align-items:center;justify-content:center;min-height:320px;color:#ffffff}
 .ldr span{color:#8b8f98;font-weight:700;font-size:21px;letter-spacing:.14em}
 __MASCOT_CSS__
</style></head><body><div id="root"><div class="ldr">__MASCOT__<span>LOADING...</span></div></div><script>
 const root = document.getElementById('root');
 const send = (type, data) => window.parent.postMessage({isStreamlitMessage: true, type, ...data}, '*');
 const fit = () => send('streamlit:setFrameHeight', {height: Math.ceil(root.getBoundingClientRect().height) + 4});
 new ResizeObserver(fit).observe(root);
 let query = '', scroll = null, ddOpen = false;
 const filter = () => document.querySelectorAll('.item').forEach(
   el => el.style.display = el.dataset.symbol.includes(query.trim().toUpperCase()) ? '' : 'none');
 window.addEventListener('message', event => {
   if (event.data.type !== 'streamlit:render') return;
   const old = document.getElementById('list');
   if (old) scroll = old.scrollTop;
   const typing = document.activeElement && document.activeElement.id === 'search';
   root.innerHTML = event.data.args.html;
   root.querySelectorAll('svg g > title').forEach(t => { t.parentNode.dataset.tip = t.textContent; t.remove(); });
   try { const o = window.parent.document.querySelector('.ec-load'); if (o) o.style.display = 'none'; } catch (e) {}
   const search = document.getElementById('search'), list = document.getElementById('list');
   search.value = query; filter();
   if (ddOpen) document.getElementById('dd').classList.add('open');
   search.oninput = () => { query = search.value; filter(); };
   if (typing) search.focus();
   const on = list.querySelector('.on');
   list.scrollTop = scroll !== null ? scroll : on ? on.offsetTop - list.offsetTop - 100 : 0;
   fit();
 });
 root.addEventListener('click', event => {
   const toggle = event.target.closest('.ddt');
   if (toggle) { const dd = document.getElementById('dd'); dd.classList.toggle('open'); ddOpen = dd.classList.contains('open');
     const on = dd.querySelector('.on'); if (on && dd.classList.contains('open')) { const l = document.getElementById('list'); l.scrollTop = on.offsetTop - l.offsetTop - 100; } return; }
   const item = event.target.closest('.item');
   if (item) ddOpen = false;
   if (item) send('streamlit:setComponentValue', {value: item.dataset.symbol, dataType: 'json'});
 });
 const tip = document.createElement('div'); tip.id = 'tip'; document.body.appendChild(tip);
 root.addEventListener('mousemove', e => {
   const t = e.target.closest('[data-tip]');
   if (!t || !t.dataset.tip) { tip.style.display = 'none'; return; }
   tip.textContent = t.dataset.tip; tip.style.display = 'block';
   let x = e.clientX + 14, y = e.clientY + 16;
   if (x + tip.offsetWidth > innerWidth - 6) x = e.clientX - tip.offsetWidth - 14;
   if (y + tip.offsetHeight > innerHeight - 6) y = e.clientY - tip.offsetHeight - 12;
   tip.style.left = Math.max(6, x) + 'px'; tip.style.top = Math.max(6, y) + 'px';
 });
 root.addEventListener('mouseleave', () => tip.style.display = 'none');
 send('streamlit:componentReady', {apiVersion: 1});
</script></body></html>""".replace("__MASCOT__", MASCOT).replace("__MASCOT_CSS__", MASCOT_CSS)


def ui_component():
    """Write the component's files next to this script (only when changed) and register it.
    Streamlit can only register a component from a real imported module, and a page run by st.navigation
    is not one, so the registration lives in a small helper module that is imported here."""
    helper = UI_DIR / "component.py"
    files = {UI_DIR / "index.html": UI_HTML,
             helper: "from pathlib import Path\n"
                     "import streamlit.components.v1 as components\n"
                     'component = components.declare_component("economic_context_ui", path=str(Path(__file__).parent))\n'}
    UI_DIR.mkdir(exist_ok=True)
    for path, text in files.items():
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("economic_context_ui_component", helper)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.component


def main():
    try:
        st.set_page_config(page_title="Economic Context", layout="wide")
    except Exception:
        pass                                      # already set by a parent app
    st.markdown("<style>.stApp,[data-testid='stHeader']{background:#101010 !important}"
                "[data-testid='stHeader']{height:0;min-height:0}[data-testid='stToolbar']{display:none}"
                ".block-container,[data-testid='stMainBlockContainer']{max-width:1340px;padding:0 1rem 1rem !important}"
                "iframe{border:0;color-scheme:dark}" + LOADER_CSS + "</style>", unsafe_allow_html=True)
    clicked = st.session_state.get("economic_context_pick")
    ccy = clicked if clicked in CURRENCIES else "USD"

    box = st.empty()
    box.markdown(LOADER, unsafe_allow_html=True)
    try:
        for c in sc.LOCKED_CCYS:                               # same order as the scorecard: before anything is read
            sc.lock_indicators(c)
        if "economic_context_started" not in st.session_state:  # page just loaded
            sc.find_files.clear()
            sc.load_yields.clear()
            try:
                sc.update_macro_files(use_saved=True)
            except Exception as exc:
                st.caption(f"Saved releases: {type(exc).__name__}: {str(exc)[:100]}")
            st.session_state["economic_context_started"] = True
        data = macro_data()
        every = {c: heat_rows(data, c) for c in CURRENCIES}
        assets, pairs = eco_scores(data, ccy)
        scores = {c: macro_total(sc.macro_cells_ccy(data, c)) if every[c] else None for c in CURRENCIES}
        page = board(ccy, every[ccy], scores, assets, pairs)
    finally:
        box.empty()
    ui_component()(html=page, key="economic_context_pick", default=None)

    def update(**options):
        try:
            with sc.dot_spinner():
                st.session_state["asset_scorecard_te_update"] = sc.update_macro_files(**options)
            st.session_state.pop("asset_scorecard_auto_error", None)
        except Exception as exc:
            st.session_state["asset_scorecard_auto_error"] = (str(exc).splitlines() or [type(exc).__name__])[0][:900]
        st.rerun()

    if st.button(f"Update {ccy} data now", key="economic_context_read"):
        update(currencies=[ccy])
    problem = st.session_state.get("asset_scorecard_auto_error")
    if problem:
        st.error(f"Trading Economics: {problem}")
        if st.button("Open Chrome once to pass the site's check", key="economic_context_visible"):
            update(visible=True)
    for p in st.session_state.get("asset_scorecard_te_update", ([], []))[1]:
        st.caption(f"Trading Economics - {p}")
    sc.auto_update()                             # the scorecard's schedule: after releases and every few hours


if __name__ in ("__main__", "__page__"):
    main()