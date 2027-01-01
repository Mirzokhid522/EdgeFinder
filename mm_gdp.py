"""Reads MacroMicro's US Real GDP chart in a visible browser. Run again to refresh."""
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "https://en.macromicro.me/collections/2/us-gdp-relative/12/real-gdp-growth"
ROOT = Path(__file__).resolve().parent
OUT = ROOT / "macromicro_gdp.json"

READ = r"""() => {
  const charts = ((window.Highcharts || {}).charts || []).filter(Boolean);
  const title = c => (c.title && c.title.textStr) || (c.options.title || {}).text || '';
  const chart = charts.find(c => /real gdp/i.test(title(c)));
  if (!chart) return null;
  const column = (s, k) => s.getColumn ? s.getColumn(k) : s[k + 'Data'];
  const series = chart.series
    .filter(s => !s.options.isInternal && !/^navigator/i.test(s.name))
    .map(s => {
      const xs = Array.from(column(s, 'x') || []), ys = Array.from(column(s, 'y') || []);
      return {name: s.name, type: s.type, points: xs.map((x, i) => [x, ys[i]]).filter(p => p[1] != null)};
    })
    .filter(s => s.points.length);
  const bands = (chart.xAxis[0].plotLinesAndBands || [])
    .map(b => [b.options.from, b.options.to]).filter(b => b[0] != null && b[1] != null);
  return {title: title(chart), series, bands};
}"""


def fetch(url=URL):
    with sync_playwright() as p:
        options = dict(user_data_dir=str(ROOT.parent / "macromicro_chrome"), headless=False, no_viewport=True)
        try:
            context = p.chromium.launch_persistent_context(channel="chrome", **options)
        except Exception:
            context = p.chromium.launch_persistent_context(**options)
        tab = context.pages[0] if context.pages else context.new_page()
        tab.goto(url, wait_until="domcontentloaded", timeout=120000)
        input("Verify in Chrome if asked. When the GDP chart shows, press Enter here: ")
        data = tab.evaluate(READ)
        if not data:
            print("Charts found:", tab.evaluate(
                "() => window.Highcharts ? Highcharts.charts.filter(Boolean).map(c => c.title && c.title.textStr) : 'no Highcharts'"))
        context.close()
    return data


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT).returncode


if __name__ == "__main__":
    data = fetch()
    if not data or len(data["series"]) < 2:
        sys.exit("Could not read the chart from the page, nothing saved. Send this message back.")
    data["read"] = dt.date.today().isoformat()
    for s in data["series"]:
        day = dt.datetime.fromtimestamp(s["points"][-1][0] / 1000, dt.timezone.utc).date()
        print(f'{s["name"]}: {len(s["points"])} points, latest {s["points"][-1][1]} ({day})')
    OUT.write_text(json.dumps(data), encoding="utf-8")
    git("add", "--", OUT.name)
    if git("diff", "--cached", "--quiet", "--", OUT.name):
        git("commit", "-m", "Refresh MacroMicro US Real GDP", "--", OUT.name)
    if git("pull", "--rebase", "--autostash") or git("push"):
        sys.exit("Saved on this PC, but not pushed: see the message above.")
    print("Chart data saved and pushed.")
