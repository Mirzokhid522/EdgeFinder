"""Saves Retail Sales YoY, Core CPI, PCE and Core PCE releases from the calendar read, from START on."""
import json
import re
import sys
import types
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
START = "2026-12-29"
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
COUNTRY_CCY = {"USA": "USD", "Euro Area": "EUR", "United Kingdom": "GBP", "Japan": "JPY", "Canada": "CAD",
               "Australia": "AUD", "New Zealand": "NZD", "Switzerland": "CHF"}
# dashboard file -> (title must match, title must not match)
RULES = {
    "31_Retail_Sales.py": (r"retail sales.*\byoy\b", r"\bex\b|core|control|\bbrc\b|like for like"),
    "16_Core_CPI_YoY.py": (r"\bcore (inflation rate|cpi)\b.*\byoy\b", r"tokyo|median|trimmed|\bmom\b|core core"),
    "18_PCE_YoY.py": (r"\bpce price index\b.*\byoy\b", r"core|\bmom\b"),
    "19_Core_PCE_YoY.py": (r"\bcore pce price index\b.*\byoy\b", r"\bmom\b"),
}


def dashboard(path):
    module = types.ModuleType("dash_" + path.stem)
    module.__file__ = str(path)
    sys.modules[module.__name__] = module
    source = re.sub(r"^main\(\)\s*$", "", path.read_text(encoding="utf-8-sig"), flags=re.M)   # load, do not run
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module


def run():
    snapshot = ROOT / "pages" / "te_calendar_snapshot.json"
    events = json.loads(snapshot.read_text(encoding="utf-8"))["events"]
    for name, (must, must_not) in RULES.items():
        try:
            m = dashboard(ROOT / "pages" / name)
            saved = 0
            for country, cfg in m.COUNTRIES.items():
                mine = events.get(COUNTRY_CCY.get(country), {})
                mine = list(mine.values()) if isinstance(mine, dict) else mine
                rec, changed = None, False
                for e in sorted(mine, key=lambda x: str(x.get("time"))):
                    title = " ".join(re.sub(r"[^a-z0-9]+", " ", str(e.get("title")).lower()).split())
                    if (not re.search(must, title) or re.search(must_not, title) or e.get("actual") is None
                            or not e.get("refdate") or str(e.get("time"))[:10] < START):
                        continue
                    rec = rec or m.load(country)
                    ref = date.fromisoformat(str(e["refdate"])[:10])
                    quarterly = any(lab.startswith("Q") for rows in rec["sources"].values() for lab in rows)
                    lab = f"Q{(ref.month - 1) // 3 + 1} {ref.year}" if quarterly else f"{MONTHS[ref.month - 1]} {ref.year}"
                    stage = m.stage_of(title) if cfg.get("flash") else None
                    rows = rec["sources"].setdefault(m.source_key("Trading Economics", stage), {})
                    before = rows.get(lab)
                    m.put(rows, lab, e["actual"], e.get("forecast"))
                    if rows.get(lab) != before:
                        changed, saved = True, saved + 1
                if changed:
                    m.save(country, rec)
            print(f"{name}: {saved} new readings")
        except Exception as exc:
            print(f"{name}: FAILED {type(exc).__name__}: {str(exc)[:150]}")