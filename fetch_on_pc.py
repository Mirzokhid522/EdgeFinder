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


def calendar():
    for path in ROOT.rglob("*.py"):
        if path.name != "fetch_on_pc.py" and "\ndef update_macro_files" in path.read_text(encoding="utf-8-sig", errors="ignore"):
            m = load(path, "scorecard"); m.TE_SHOW_BROWSER = True; m.open_te_window(); print("Click the verification now (30 seconds)", flush=True); __import__("time").sleep(30); written, problems = m.update_macro_files(manual=True)
            print("Calendar updates:", len(written))
            for problem in problems:
                print("  ", problem)
            return
    print("Calendar: scorecard page not found")


for job in (sentiment, calendar):
    print("---", job.__name__, "---", flush=True)
    try:
        job()
    except Exception as exc:
        print("FAILED:", type(exc).__name__, str(exc)[:300])
