import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def sentiment():
    m = load(ROOT / "pages" / "2_Top_Setups.py", "top_setups")
    cache = m._read_json(m.SENTIMENT_CACHE)
    for entry in cache.values():          # fetch now, not only at 10:00 and 16:00
        entry.pop("slot", None)
        entry.pop("tried", None)
    m._write_json(m.SENTIMENT_CACHE, cache)
    for name, entry in m.refresh_sentiment().items():
        print(name, "symbols saved:", len(entry.get("data", {})), "-", entry.get("error") or "ok")


def read_calendar(m):
    try:
        return m.update_macro_files()
    except RuntimeError as exc:
        print("Automatic read failed, reading the open window:", str(exc)[:150])
        m.open_te_window()
        print("Click the verification now (30 seconds)", flush=True)
        __import__("time").sleep(30)
        return m.update_macro_files(manual=True)


def calendar():
    for path in ROOT.rglob("*.py"):
        if path.name != "fetch_on_pc.py" and "\ndef update_macro_files" in path.read_text(encoding="utf-8-sig", errors="ignore"):
            m = load(path, "scorecard"); m.TE_SHOW_BROWSER = True; m.open_te_window(); print("Click the verification now (30 seconds)", flush=True); __import__("time").sleep(30); written, problems = read_calendar(m)
            print("Calendar updates:", len(written))
            for problem in problems:
                print("  ", problem)
            return
    print("Calendar: scorecard page not found")


def dashboards():
    for number, path in enumerate(sorted((ROOT / "pages").glob("*.py"))):
        if "def refresh_tradingeconomics(" not in path.read_text(encoding="utf-8-sig", errors="ignore"):
            continue
        print(path.name, flush=True)
        try:
            m = load(path, f"dashboard_{number}")
        except Exception as exc:
            print("  FAILED to load:", type(exc).__name__, str(exc)[:200])
            continue
        for name, source in (("refresh_investing", "Investing.com"), ("refresh_tradingeconomics", "Trading Economics")):
            if not hasattr(m, name):
                continue
            try:
                getattr(m, name)(list(m.COUNTRIES))
                bad = [c for c in m.COUNTRIES if m.load(c)["errors"].get(source)]
                print(f"  {source}: {len(m.COUNTRIES) - len(bad)} ok, failed: {', '.join(bad) or 'none'}", flush=True)
                if bad:
                    print("   ", m.load(bad[0])["errors"][source])
            except Exception as exc:
                print(f"  {source} FAILED:", type(exc).__name__, str(exc)[:200])


def extra():
    import add_releases
    add_releases.run()


def prices():
    import pc_prices
    pc_prices.run()


for job in (sentiment, calendar, extra, prices):
    print("---", job.__name__, "---", flush=True)
    try:
        job()
    except Exception as exc:
        print("FAILED:", type(exc).__name__, str(exc)[:300])
