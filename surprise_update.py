"""Citi Economic Surprise Index for EdgeFinder. Put this file in the EdgeFinder-pc folder.
    python surprise_update.py
Installs what it needs, reads the values, creates the Economic Surprise page,
commits, pushes and schedules itself daily. Safe to run again.
"""
import io, json, os, re, shutil, subprocess, sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "surprise_index.json"
PAGE = ROOT / "pages" / "7_Economic_Surprise.py"
CHART_DIR = ROOT / "pages" / "yardeni_cesi_data" / "charts"
TESSERACT = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
BASE = "https://product.datastream.com/dscharting/gateway.aspx?action=REFRESH&guid="
CHARTS = {  # currency: (label printed on the chart, chart id)
    "USD": ("US", "76e79339-9bbb-4b40-9e88-e78491e06eae"),
    "EUR": ("Eurozone", "5b35898e-850b-45b0-965c-08ee8285f0b9"),
    "JPY": ("Japan", "903753ee-c7c0-46a7-978f-933b7591f73d"),
    "GBP": ("UK", "d42af60d-8488-4d53-8300-3335e0474828"),
    "AUD": ("Australia", "5b92b2c1-5f25-4251-b9c1-ffdc08a7547f"),
    "CAD": ("Canada", "7b2514e2-b672-4107-b185-c32d5afcd8f1"),
    "CHF": ("Switzerland", "869014fc-2123-49c5-aa9b-e34066eb92dc"),
}
SEED_DATE = "2026-12-25"  # read from the charts saved in the repo
SEED = {"USD": 22.2, "EUR": -71.1, "JPY": -29.5, "GBP": 20.1,
        "AUD": -52.8, "CAD": -43.3, "CHF": 72.7}
MARK = "# --- SURPRISE INDEX SECTION ---"  # section an earlier version added to Currency Rank
MENU = ROOT / "ANV Dashboard.py"
MENU_LINE = ('st.Page("pages/7_Economic_Surprise.py", title="Economic Surprise", '
             'icon=":material/query_stats:", url_path="economic-surprise"),')
PAGE_CODE = '''# Economic Surprise page (written by surprise_update.py, so edit it there)
import json
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

NAMES = {"USD": "United States", "EUR": "Eurozone", "JPY": "Japan", "GBP": "United Kingdom",
         "AUD": "Australia", "CAD": "Canada", "CHF": "Switzerland"}
GREEN, RED = "#2ecc71", "#ff4d5e"

st.title("Economic Surprise Index")
st.caption("Above zero: data has been beating forecasts. Below zero: data has been missing them.")

file = Path(__file__).resolve().parents[1] / "surprise_index.json"
if not file.exists():
    st.info("No data yet. Run surprise_update.py")
    st.stop()
data = json.loads(file.read_text(encoding="utf-8"))["currencies"]

rows = []
for ccy, series in data.items():
    now = series[-1]
    change = round(now["value"] - series[-2]["value"], 1) if len(series) > 1 else None
    rows.append({"Currency": ccy, "Country": NAMES.get(ccy, ccy), "Index": now["value"],
                 "Change": change, "Date": now["date"]})
rows.sort(key=lambda r: -r["Index"])

for col, r in zip(st.columns(len(rows)), rows):
    col.metric(r["Currency"], f"{r['Index']:+.1f}", r["Change"])

strong, weak = rows[0], rows[-1]
st.markdown(f"**Strongest:** {strong['Currency']} ({strong['Index']:+.1f}) &nbsp; "
            f"**Weakest:** {weak['Currency']} ({weak['Index']:+.1f})")


def style(fig, title):
    fig.update_layout(title=title, template="plotly_dark", height=420,
                      paper_bgcolor="#131313", plot_bgcolor="#131313",
                      margin=dict(l=20, r=20, t=50, b=20))
    fig.add_hline(y=0, line_color="#666")
    return fig


bar = go.Figure(go.Bar(x=[r["Currency"] for r in rows], y=[r["Index"] for r in rows],
                       marker_color=[GREEN if r["Index"] > 0 else RED for r in rows],
                       text=[f"{r['Index']:+.1f}" for r in rows], textposition="outside"))
st.plotly_chart(style(bar, "Ranking"))

history = go.Figure()
for ccy, series in data.items():
    history.add_scatter(x=[p["date"] for p in series], y=[p["value"] for p in series],
                        name=ccy, mode="lines+markers")
history.update_xaxes(type="date")
st.plotly_chart(style(history, "History"))

st.dataframe(pd.DataFrame(rows), hide_index=True)
st.caption("Source: Citigroup Economic Surprise Index, via Yardeni Research.")
'''


def run(*cmd):
    return subprocess.run(cmd, cwd=ROOT).returncode


def install():
    try:
        import requests, pytesseract, PIL  # noqa: F401
    except ImportError:
        run(sys.executable, "-m", "pip", "install", "requests", "pillow", "pytesseract")
    if os.name == "nt" and not TESSERACT.exists() and not shutil.which("tesseract"):
        run("winget", "install", "-e", "--id", "UB-Mannheim.TesseractOCR")


def read_value(img, label):
    """Return (date, value) from the chart legend, e.g. 'US CESI (Dec 25 = 22.2)'."""
    import pytesseract
    from PIL import Image
    if TESSERACT.exists():
        pytesseract.pytesseract.tesseract_cmd = str(TESSERACT)
    img = img.convert("L")
    w, h = img.size
    pattern = re.compile(label + r"\s*CESI\s*\(\s*([A-Z][a-z]{2})\s*(\d{1,2})\s*=\s*"
                         r"([-\u2013\u2014]?)\s*(\d+\.\d)\s*\)")
    for top, bottom in ((0.12, 0.19), (0.17, 0.215)):  # legend position differs by chart
        box = img.crop((int(w * 0.045), int(h * top), int(w * 0.34), int(h * bottom)))
        box = box.resize((box.width * 3, box.height * 3), Image.LANCZOS)
        m = pattern.search(pytesseract.image_to_string(box, config="--psm 6"))
        if m:
            month, day, sign, number = m.groups()
            today = date.today()
            when = datetime.strptime(f"{month} {day} {today.year}", "%b %d %Y").date()
            if when > today:
                when = when.replace(year=today.year - 1)
            return when.isoformat(), -float(number) if sign else float(number)
    raise ValueError("could not read the legend")


def add(data, ccy, day, value):
    series = [p for p in data.get(ccy, []) if p["date"] != day]
    data[ccy] = sorted(series + [{"date": day, "value": value}], key=lambda p: p["date"])


def fetch():
    import requests
    from PIL import Image
    if OUT.exists():
        data = json.loads(OUT.read_text(encoding="utf-8"))["currencies"]
    else:
        data = {}
        for ccy, value in SEED.items():
            add(data, ccy, SEED_DATE, value)
    CHART_DIR.mkdir(parents=True, exist_ok=True)
    failed = []
    for ccy, (label, guid) in CHARTS.items():
        try:
            r = requests.get(BASE + guid, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            img = Image.open(io.BytesIO(r.content)).convert("RGB")
            img.save(CHART_DIR / f"{ccy.lower()}_cesi.png")
            day, value = read_value(img, label)
            add(data, ccy, day, value)
            print(ccy, day, value)
        except Exception as e:
            failed.append(ccy)
            print(ccy, "FAILED:", e)
    OUT.write_text(json.dumps({"currencies": data}, indent=1), encoding="utf-8")
    return failed


def add_page():
    PAGE.write_text(PAGE_CODE, encoding="utf-8")
    print("Wrote", PAGE.name)
    old = ROOT / "pages" / "3_Currency_Rank.py"
    if old.exists():  # undo the section an earlier version added
        text = old.read_text(encoding="utf-8")
        if MARK in text:
            old.write_text(text.split(MARK)[0].rstrip() + "\n", encoding="utf-8")
    text = MENU.read_text(encoding="utf-8")
    if "pages/7_Economic_Surprise.py" in text:
        return
    new, n = re.subn(r'^([ \t]*)(st\.Page\("pages/3_Currency_Rank\.py".*)$',
                     lambda m: m.group(0) + "\n" + m.group(1) + MENU_LINE, text, count=1, flags=re.M)
    if not n:
        print("Could not find the menu. Add this line to", MENU.name, ":", MENU_LINE)
        return
    MENU.write_text(new, encoding="utf-8")
    print("Added Economic Surprise to the menu")


def publish():
    files = [p.relative_to(ROOT).as_posix() for p in (OUT, PAGE, MENU, ROOT / "pages" / "3_Currency_Rank.py", Path(__file__).resolve()) if p.exists()]
    run("git", "add", "--", *files)
    if run("git", "diff", "--cached", "--quiet", "--", *files):
        run("git", "commit", "-m", "Update surprise index", "--", *files)
    if run("git", "pull", "--rebase", "--autostash") or run("git", "push"):
        print("Push failed: see the git messages above.")


def schedule():
    if os.name == "nt":
        run("schtasks", "/Create", "/F", "/SC", "DAILY", "/ST", "07:30", "/TN", "EdgeFinder surprise",
            "/TR", f'"{sys.executable}" "{Path(__file__).resolve()}"')


if __name__ == "__main__":
    install()
    missed = fetch()
    add_page()
    publish()
    schedule()
    print("Done." if not missed else "Done, but these failed: " + ", ".join(missed))
