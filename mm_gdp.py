"""Reads MacroMicro's US Real GDP chart in a visible Edge window."""
import datetime as dt
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import Error, sync_playwright

URL = "https://en.macromicro.me/collections/2/us-gdp-relative/12/real-gdp-growth"
ROOT = Path(__file__).resolve().parent
OUT = ROOT / "macromicro_gdp.json"

READ = r"""() => {
  const charts = ((window.Highcharts || {}).charts || []).filter(Boolean);
  const title = c => (c.title && c.title.textStr) || '';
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
  return series.length >= 2 ? {title: title(chart), series} : null;
}"""


def fetch():
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(ROOT.parent / "macromicro_edge"), channel="msedge", headless=False, no_viewport=True)
        try:
            tab = context.pages[0] if context.pages else context.new_page()
            tab.goto(URL, wait_until="domcontentloaded", timeout=120000)
            print("Waiting for the chart (up to 5 minutes). If Edge asks you to verify, do it there.")
            end = time.time() + 300
            while time.time() < end:
                try:
                    data = tab.evaluate(READ)
                    if data:
                        return data
                except Error:
                    if tab.is_closed():
                        raise
                tab.wait_for_timeout(2000)
            return None
        finally:
            context.close()


if __name__ == "__main__":
    try:
        data = fetch()
    except Error as problem:
        sys.exit("Edge could not be read. Close any MacroMicro Edge window and try again.\n"
                 + str(problem).splitlines()[0])
    if not data:
        sys.exit("The GDP chart was not found. Nothing saved.")
    data["read"] = dt.date.today().isoformat()
    for s in data["series"]:
        print(f'{s["name"]}: latest {s["points"][-1][1]}')
    OUT.write_text(json.dumps(data), encoding="utf-8")
    print("Saved.")
