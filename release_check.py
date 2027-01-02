"""Run every minute: reads the calendar only after a release time.
python release_check.py --now  reads every currency."""
import importlib.util
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PAGES = ROOT / "pages"
STATE = ROOT.parent / "release_check_state.json"   # kept outside the repo
CCYS = ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"]
MORNING_HOUR = 7
SENTIMENT_HOURS = (10, 16)
MAX_TRIES = 9
CATCH_UP_HOURS = 36                                # still fetched after the PC was off
NOT_DATA = r"speech|speaks|auction|minutes|testifies|testimony|meeting|holiday|press conference"


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def releases():
    """(epoch, currency, title) for every saved release that will have a figure. Saved times are UTC."""
    for ccy, events in read_json(PAGES / "te_upcoming.json").items():
        for e in events if ccy in CCYS else []:
            if e.get("forecast") is None and e.get("previous") is None:
                continue
            if re.search(NOT_DATA, e["title"], re.I):
                continue
            when = datetime.fromisoformat(e["time"][:19]).replace(tzinfo=timezone.utc).timestamp()
            yield when, ccy, e["title"]


def due(tries, now):
    """Released and still without a figure. Tried 0, 1, 2, 3, 5, 10, 20, 40 and 60 minutes after the release."""
    minutes = (0, 1, 2, 3, 5, 10, 20, 40, 60)
    found = []
    for when, ccy, title in releases():
        key = f"{ccy}|{title}|{int(when)}"
        n = tries.get(key, 0)
        if n < len(minutes) and when + 15 + minutes[n] * 60 <= now <= when + CATCH_UP_HOURS * 3600:
            found.append((key, ccy, title))
    return found


def load(filename, name):
    spec = importlib.util.spec_from_file_location(name, PAGES / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def read_calendar(currencies):
    m = load("4_Economic_Heatmap.py", "scorecard")
    try:
        written, problems = m.update_macro_files(currencies=currencies)
    except Exception as exc:
        print("Hidden read failed, opening Chrome. Clear the check if one shows:", str(exc)[:150], flush=True)
        written, problems = m.update_macro_files(currencies=currencies, visible=True)
    print("Calendar updates:", len(written))
    for line in list(written) + list(problems):
        print("  ", line)
    sys.path.insert(0, str(ROOT))
    import add_releases
    add_releases.run()
    try:
        import tv_cross
        tv_cross.run()
    except Exception as exc:
        print('TradingView cross-country FAILED:', str(exc)[:200])
    try:
        import tv_mom
        tv_mom.run()
    except Exception as exc:
        print('TradingView MoM FAILED:', str(exc)[:200])


def sentiment():
    m = load("2_Top_Setups.py", "top_setups")
    cache = m._read_json(m.SENTIMENT_CACHE)
    for entry in cache.values():
        entry.pop("slot", None)
        entry.pop("tried", None)
    m._write_json(m.SENTIMENT_CACHE, cache)
    for name, entry in m.refresh_sentiment().items():
        print(name, "symbols saved:", len(entry.get("data", {})), "-", entry.get("error") or "ok")

    try:
        import pc_sentiment
        pc_sentiment.run()
    except Exception as exc:
        print('PC sentiment FAILED:', type(exc).__name__, str(exc)[:200])

def publish():
    """Commit the data just read and send it to GitHub."""
    import subprocess

    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT).returncode

    import pc_lock
    pc_lock.take()                  # one job at a time talks to git
    git("add", "-u", "--", "*.json", "*.csv")
    if git("diff", "--cached", "--quiet"):
        git("commit", "-m", "Update data")
    if git("pull", "--rebase", "--autostash", "-X", "theirs") or git("push"):
        print("Push failed: it is tried again after the next fetch.")
    pc_lock.release()


# dashboard page -> (release title must match, must not match)
DASHBOARDS = {
    "15_CPI_YoY.py": (r"^(inflation rate|cpi) yoy", r"core|tokyo"),
    "16_Core_CPI_YoY.py": (r"^core (inflation rate|cpi) yoy", r"tokyo"),
    "17_PPI_YoY.py": (r"^ppi( output)? yoy", r"core|input"),
    "18_PCE_YoY.py": (r"^pce price index yoy", r"core"),
    "19_Core_PCE_YoY.py": (r"^core pce price index yoy", r"$^"),
    "27_Real_GDP_Growth_Rate.py": (r"^gdp (growth rate |growth )?(qoq|yoy|mom)", r"price|tracker"),
    "28_Manufacturing_PMI.py": (r"manufacturing pmi|business nz pmi", r"non manufacturing|prices"),
    "29_Services_PMI.py": (r"services pmi|services nz psi|ism non manufacturing pmi", r"prices"),
    "30_Consumer_Confidence.py": (r"consumer confidence", r"$^"),
    "31_Retail_Sales.py": (r"retail sales (mom|yoy|qoq)", r"brc|electronic"),
    "37_Initial_Unemployment_Claims.py": (r"^initial jobless claims", r"$^"),
    "38_Nonfarm_Payrolls.py": (r"^non ?farm payrolls", r"private|adp"),
    "39_ADP_Nonfarm_Employment.py": (r"^adp employment change", r"weekly"),
    "40_JOLTS.py": (r"^jolts job openings", r"$^"),
}


def update_dashboards(released):
    # released: [(currency, title)] whose figure has just arrived
    sys.path.insert(0, str(ROOT))
    import add_releases
    for name, (must, must_not) in DASHBOARDS.items():
        wanted = set()
        for ccy, title in released:
            text = " ".join(re.sub(r"[^a-z0-9]+", " ", title.lower()).split())
            if re.search(must, text) and not re.search(must_not, text):
                wanted.add(ccy)
        if not wanted:
            continue
        try:
            m = add_releases.dashboard(PAGES / name)
            countries = [c for c in m.COUNTRIES if add_releases.COUNTRY_CCY.get(c) in wanted]
            if not countries:
                continue
            print("Updating", name, "-", ", ".join(countries), flush=True)
            if "countries" in m.refresh_tradingeconomics.__code__.co_varnames[:1]:
                m.refresh_tradingeconomics(countries)
            else:
                for country in countries:
                    m.refresh_tradingeconomics(country)
            for country in countries:
                problem = m.load(country)["errors"].get("Trading Economics")
                if problem:
                    print("  ", country, "FAILED:", problem)
        except Exception as exc:
            print("  ", name, "FAILED:", type(exc).__name__, str(exc)[:200])


def show_week():
    today = datetime.now().date()
    end = today.toordinal() + 6 - today.weekday() + (7 if today.weekday() >= 5 else 0)
    rows = sorted(r for r in releases() if today.toordinal() <= datetime.fromtimestamp(r[0]).date().toordinal() <= end)
    for when, ccy, title in rows:
        print(f"   {datetime.fromtimestamp(when):%a %d %b %H:%M}  {ccy}  {title}")
    print(len(rows), "releases up to Sunday (your PC's time)")


def main(force=False):
    """Reads the calendar only when a release time has passed. --now reads every currency.
    Exit code: 0 nothing to do, 10 fetched something, 1 a fetch failed."""
    if "--list" in sys.argv:
        show_week()
        return 0
    state = read_json(STATE)
    now = time.time()
    tries = {k: n for k, n in state.get("tries", {}).items()
             if now - int(k.rsplit("|", 1)[1]) < CATCH_UP_HOURS * 3600}
    waiting = due(tries, now)
    if not (force or waiting):
        return 0
    currencies = CCYS if force else sorted({ccy for _, ccy, _ in waiting})
    print(f"{datetime.now():%d %b %H:%M} reading calendar:", ", ".join(currencies), flush=True)
    for key, ccy, title in waiting:
        print("   due:", ccy, title)
        tries[key] = tries.get(key, 0) + 1
    state["tries"] = tries
    STATE.write_text(json.dumps(state), encoding="utf-8")
    try:
        read_calendar(currencies)
        publish()                                   # the calendar figures go out first, then the tables
        pending = {f"{ccy}|{title}|{int(when)}" for when, ccy, title in releases()}
        update_dashboards([(ccy, title) for key, ccy, title in waiting if key not in pending])
        import score_snapshot
        score_snapshot.run()
    except Exception as exc:
        print("Calendar FAILED:", type(exc).__name__, str(exc)[:250])
        return 1
    publish()
    if force:
        print("\nNext releases (your PC's time):")
        for when, ccy, title in sorted(r for r in releases() if r[0] > time.time())[:12]:
            print(f"   {datetime.fromtimestamp(when):%a %d %b %H:%M}  {ccy}  {title}")
    return 10


if __name__ == "__main__":
    sys.exit(main("--now" in sys.argv))