"""Run every 15 minutes: reads the calendar only when a release is waiting for its figure.
python release_check.py --now  forces a full read."""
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
MAX_TRIES = 8                                      # 8 checks = about 2 hours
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
    return [(f"{ccy}|{title}|{int(when)}", ccy, title) for when, ccy, title in releases()
            if when + 60 <= now <= when + CATCH_UP_HOURS * 3600
            and tries.get(f"{ccy}|{title}|{int(when)}", 0) < MAX_TRIES]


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

def main(force=False):
    """Exit code: 0 nothing to do, 10 fetched something, 1 a fetch failed."""
    state = read_json(STATE)
    clock, now = datetime.now(), time.time()
    today = str(clock.date())
    if state.get("day") != today:
        state.update(day=today, morning_tries=0)
    tries = {k: n for k, n in state.get("tries", {}).items()
             if now - int(k.rsplit("|", 1)[1]) < CATCH_UP_HOURS * 3600}
    fetched = failed = False

    waiting = due(tries, now)
    morning = clock.hour >= MORNING_HOUR and state.get("morning") != today and state["morning_tries"] < 4
    if force or morning or waiting:
        currencies = CCYS if force or morning else sorted({ccy for _, ccy, _ in waiting})
        print(f"{clock:%d %b %H:%M} reading calendar:", ", ".join(currencies))
        for _, ccy, title in waiting:
            print("   due:", ccy, title)
        for key, _, _ in waiting:
            tries[key] = tries.get(key, 0) + 1
        if morning:
            state["morning_tries"] += 1
        try:
            read_calendar(currencies)
            fetched = True
            if morning or force:
                state["morning"] = today
            for _, ccy, title in due(tries, time.time()):
                print("   not out yet:", ccy, title)
        except Exception as exc:
            failed = True
            print("Calendar FAILED:", type(exc).__name__, str(exc)[:250])

    slots = [h for h in SENTIMENT_HOURS if clock.hour >= h]
    slot = f"{today} {slots[-1]}" if slots else None
    if slot and state.get("sentiment") != slot:
        state["sentiment"] = slot                  # one try per slot
        try:
            sentiment()
            fetched = True
        except Exception as exc:
            print("Sentiment FAILED:", type(exc).__name__, str(exc)[:250])

    if fetched:
        try:
            import score_snapshot
            score_snapshot.run()
        except Exception as exc:
            print('Score snapshot FAILED:', str(exc)[:200])
    state["tries"] = tries
    STATE.write_text(json.dumps(state), encoding="utf-8")
    if force:
        print("\nNext releases (your PC's time):")
        for when, ccy, title in sorted(r for r in releases() if r[0] > time.time())[:8]:
            print(f"   {datetime.fromtimestamp(when):%a %d %b %H:%M}  {ccy}  {title}")
    return 1 if failed else 10 if fetched else 0


if __name__ == "__main__":
    sys.exit(main("--now" in sys.argv))