"""Updates prices, then 2-year yields, then retail sentiment, then scores, and pushes the new data.
Run from the EdgeFinder-pc folder:  python update_now.py"""
import json, os, subprocess, sys, time
from datetime import datetime
from pathlib import Path

ROOT = Path.cwd()
YIELDS = ROOT / "pages" / "2 Year Yield History"
CODES = {"USD": "usa", "EUR": "euro_area", "GBP": "united_kingdom", "JPY": "japan",
         "AUD": "australia", "NZD": "new_zealand", "CAD": "canada", "CHF": "switzerland"}
START = time.time() - 1


def read(path):
    try:
        return json.loads((ROOT / path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def step(title, args, minutes):
    print(f"\n=== {title} ===", flush=True)
    p = subprocess.Popen([sys.executable, *args], cwd=ROOT)     # output shows live
    try:
        if p.wait(timeout=minutes * 60):
            print(f"{title}: FAILED, see the message above")
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        p.kill()
        print(f"{title}: FAILED, stopped after {minutes} minutes")


def stale_yields():
    stale = []
    for code, slug in CODES.items():
        updated = read(YIELDS / f"yield_2y_{slug}.json").get("updated")
        if not updated or datetime.fromisoformat(updated).timestamp() < START:
            stale.append(code)
    return stale


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT).returncode


if not (ROOT / "pc_prices.py").exists():
    sys.exit("Run this from the EdgeFinder-pc folder.")
import pc_lock
pc_lock.take()
if git("pull", "--rebase", "--autostash"):
    sys.exit("git pull failed, nothing was updated.")
pc_lock.release()

yield_page = "pages/9_Yield_Spread_Analysis.py"
step("1. Two-year yields (Edge)", [yield_page, "--update", "--browser", "edge"], 12)
if stale_yields():
    step("1. Two-year yields, retry in Chrome", [yield_page, *stale_yields(), "--update", "--browser", "chrome"], 12)
step("2. Retail sentiment", ["-c", "import release_check as r; r.sentiment()"], 10)
step("3. Prices (technicals)", ["pc_prices.py"], 10)
step("4. Currency scores", ["score_snapshot.py"], 10)

print("\n=== RESULT ===")
ok = lambda good: "OK    " if good else "FAILED"
print(ok(read("pages/price_cache_state.json").get("updated", 0) >= START), "Prices")
for code, slug in CODES.items():
    d = read(YIELDS / f"yield_2y_{slug}.json").get("data", {})
    last = max(d) if d else None
    print(ok(code not in stale_yields()), f"2Y {code}: {d.get(last)} on {last}")
top = read("pages/sentiment_cache.json").get("dukascopy", {}).get("data", {})
print(ok(any(v[3] >= START for v in top.values())), "Sentiment, Top Setups")
print(ok(read("pages/retail_sentiment_cache.json").get("Dukascopy", {}).get("loaded_at", 0) >= START),
      "Sentiment, Retail Position")

wanted = ["pages/price_cache.csv", "pages/price_cache_state.json", "pages/sentiment_cache.json",
          "pages/retail_sentiment_cache.json", "currency_scores.json", "pages/2 Year Yield History/.auto_state.json"]
wanted += [f"pages/2 Year Yield History/yield_2y_{slug}.json" for slug in CODES.values()]
files = []
for f in wanted:
    if (ROOT / f).is_file() and (not f.endswith(".json") or read(f)):
        files.append(f)
pc_lock.take()
git("add", "--", *files)
if git("diff", "--cached", "--quiet", "--", *files):
    if git("commit", "-m", "Update prices, 2Y yields and retail sentiment", "-m",
           "Co-Authored-By: Claude Sonnet 5.6 <noreply@anthropic.com>\n"
           "Claude-Session: https://claude.ai/code/session_01TCCaiyjJPdH3fW1cyBpotS", "--", *files):
        sys.exit("Commit failed: see the message above.")
if git("pull", "--rebase", "--autostash", "-X", "theirs") or git("push"):
    sys.exit("Push failed: see the message above.")
print("Done: new data is on GitHub.")
