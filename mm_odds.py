"""Reads MacroMicro's US rate hike/cut chart in a visible browser and plots it on Economic Surprise.
Run from the EdgeFinder-pc folder:  python mm_odds.py"""
import json, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path
from playwright.sync_api import sync_playwright

URL = "https://en.macromicro.me/charts/155995/us-predictionmarket-probability-of-rate-hike-cut"
CHARTS = {'USD': 'https://en.macromicro.me/charts/155995/us-predictionmarket-probability-of-rate-hike-cut', 'AUD': 'https://en.macromicro.me/charts/155790/australia-next-rate-move-probability-prediction-marketimplied-forecast', 'JPY': 'https://en.macromicro.me/charts/155798/japan-next-rate-move-probability-prediction-marketimplied-forecast', 'CAD': 'https://en.macromicro.me/charts/155793/canada-next-rate-move-probability-prediction-marketimplied-forecast', 'GBP': 'https://en.macromicro.me/charts/155803/uk-next-rate-move-probability-prediction-marketimplied-forecast', 'CHF': 'https://en.macromicro.me/charts/159473/switzerland-predictionmarket-probability-of-rate-hike-cut', 'EUR': 'https://en.macromicro.me/charts/155796/eurozone-next-rate-move-probability-prediction-marketimplied-forecast'}
PAGE = Path("pages/7_Economic_Surprise.py")
OUT = Path("macromicro_odds.json")
READ = """() => (window.Highcharts?.charts || []).filter(Boolean).flatMap(c => c.series)
 .filter(s => /hike|cut/i.test(s.name))
 .map(s => ({name: s.name, data: ((s.options.data?.length ? s.options.data : s.points) || [])
   .map(p => Array.isArray(p) ? [p[0], p[1]] : [p.x, p.y])
   .map(([x, y]) => [typeof x === 'string' ? Date.parse(x) : x, y === null ? null : Number(y)])}))"""


def fetch(url):
    sides = {"hike": {}, "cut": {}}

    def collect(found):
        for s in found:
            side = "hike" if "hike" in s["name"].lower() else "cut"
            for x, y in s["data"]:
                if x is not None and y is not None:
                    sides[side][datetime.fromtimestamp(x / 1000, timezone.utc).date().isoformat()] = round(y, 1)

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(Path.cwd().parent / "macromicro_chrome"),
                                                   channel="chrome", headless=False, no_viewport=True)
        tab = ctx.pages[0] if ctx.pages else ctx.new_page()
        tab.goto(url, wait_until="domcontentloaded", timeout=90000)
        print("Waiting up to 15 minutes. Complete any verification or sign-in in the browser.", flush=True)
        input("Verify in Chrome. When the chart shows, press Enter here: ")
        end = time.time() + 900
        found = []
        while time.time() < end and not found:
            time.sleep(3)
            try:
                found = tab.evaluate(READ)
            except Exception:
                pass                    # the page is reloading after verification
        if found:
            time.sleep(20)
            for label in ("1y", "2y", "All"):       # each range can load more detail
                try:
                    tab.get_by_text(label, exact=True).first.click(timeout=30000)
                    time.sleep(10)
                    print("Clicked", label)
                except Exception:
                    print("Could not click", label)
                collect(tab.evaluate(READ))
        ctx.close()
    days = sorted(set(sides["hike"]) & set(sides["cut"]))
    return [[d, sides["hike"][d], sides["cut"][d], ""] for d in days]


PANEL = '<div class="panel" style="margin-top:14px"><div class="head"><div id="oddsTitle"></div><span id="oddsNow"></span></div><div class="body" id="odds"></div></div>'
JS = """const ODDS=__ODDS__;
function odds(){
  const rows=ODDS.USD||[],W=1100,H=300,L=34,T=8,B=26;
  $('oddsTitle').textContent='US probability of next move: rate hike / cut (MacroMicro)';
  if(!rows.length){$('odds').textContent='No data yet';return}
  const a=at(rows[0][0]),span=Math.max(DAY,at(rows[rows.length-1][0])-a);
  const x=r=>L+(W-L-8)*(at(r[0])-a)/span,y=v=>T+(H-T-B)*(100-v)/100,last=rows[rows.length-1];
  let s=[0,25,50,75,100].map(v=>`<line x1="${L}" x2="${W}" y1="${y(v)}" y2="${y(v)}" stroke="#2c2c33"/>`+text(L-6,y(v)+4,v,'end',11,'#9ca3af')).join('');
  for(let i=0;i<6;i++){const r=rows[Math.round(i*(rows.length-1)/5)];s+=text(x(r),H-8,lab(r[0])+' '+r[0].slice(2,4),i?i<5?'middle':'end':'start',11,'#9ca3af')}
  [[1,'#3fb0e0'],[2,'#ea5b43']].forEach(([k,c])=>s+=`<polyline fill="none" stroke="${c}" stroke-width="2" points="${rows.map(r=>x(r).toFixed(1)+','+y(r[k]).toFixed(1)).join(' ')}"/>`);
  $('oddsNow').innerHTML=`<b style="color:#3fb0e0">Hike ${last[1]}%</b> &nbsp; <b style="color:#ea5b43">Cut ${last[2]}%</b>`;
  $('odds').innerHTML=`<svg viewBox="0 0 ${W} ${H}">${s}</svg>`}
"""


def patched(text):
    def swap(old, new):
        nonlocal text
        if old not in text:
            sys.exit("Page is not as expected, nothing changed: " + old[:50])
        text = text.replace(old, new, 1)

    if "(MacroMicro)" in text:
        return text
    if 'id="odds"' in text:             # replace the earlier Polymarket chart
        a, b = text.index("const ODDS=__ODDS__;"), text.index("function show(){")
        text = text[:a] + JS + text[b:]
        swap('"rate_odds.json"', '"macromicro_odds.json"')
    else:
        swap("</div></div></div>\n<script>", "</div></div>\n" + PANEL + "\n</div>\n<script>")
        swap("function show(){", JS + "function show(){\n  odds();")
        swap('.replace("__PAYLOAD__", json.dumps(data))',
             '.replace("__PAYLOAD__", json.dumps(data))\n'
             '    saved = Path(__file__).resolve().parent.parent / "macromicro_odds.json"\n'
             '    html = html.replace("__ODDS__", saved.read_text(encoding="utf-8") if saved.exists() else "{}")')
    return text


def git(*args):
    return subprocess.run(["git", *args]).returncode


if not PAGE.exists():
    sys.exit("Run this from the EdgeFinder-pc folder.")
if git("pull", "--rebase", "--autostash"):
    sys.exit("git pull failed, nothing changed.")
data = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
got = 0
for ccy, url in [(c, u) for c, u in CHARTS.items() if not sys.argv[1:] or c in sys.argv[1:]]:
    print(f"\n{ccy}: opening the chart", flush=True)
    try:
        rows = fetch(url)
    except Exception as exc:
        print(ccy, "FAILED:", exc)
        continue
    if rows:
        data[ccy] = sorted({r[0]: r for r in data.get(ccy, []) + rows}.values())
        OUT.write_text(json.dumps(data), encoding='utf-8')
        got += 1
        print(f"{ccy} OK: {len(rows)} days, hike {rows[-1][1]}%, cut {rows[-1][2]}%")
    else:
        print(ccy, "no chart data read")
if not got:
    sys.exit("No chart data read. Send me a screenshot of what the browser showed.")
page = patched(PAGE.read_text(encoding="utf-8"))
OUT.write_text(json.dumps(data), encoding="utf-8")
PAGE.write_text(page, encoding="utf-8")
files = [str(PAGE), str(OUT), Path(__file__).name]
git("add", "--", *files)
if git("diff", "--cached", "--quiet", "--", *files):
    if git("commit", "-m", "Economic Surprise: MacroMicro US hike/cut chart", "-m",
           "Co-Authored-By: Claude Sonnet 5.6 <noreply@anthropic.com>", "--", *files):
        sys.exit("Commit failed: see the message above.")
if git("push"):
    sys.exit("Push failed: see the message above.")
print("Done.")
