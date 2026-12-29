"""Saves the Asset Scorecard's currency scores (today and the past 3 months) to currency_scores.json."""
import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def find_scorecard():
    for base in (ROOT, ROOT.parent / "ANV Dashboard"):
        for p in base.rglob("*.py"):
            if p.name != Path(__file__).name and "Asset Scorecard: one symbol broken down" in p.read_text(
                    encoding="utf-8-sig", errors="ignore")[:200]:
                return p
    raise RuntimeError("Asset Scorecard page not found")


def run():
    path = find_scorecard()
    print("Scoring with", path)
    spec = importlib.util.spec_from_file_location("scorecard_lib", path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)

    records = m.fetch_cot()
    prices = m.fetch_prices(tuple(m.tickers().items()), force=True)
    retail = m.fetch_dukascopy()
    if not records or not prices or not retail:
        raise RuntimeError("COT, price or crowd data missing, scores not saved")
    yields = m.load_yields()
    data, _ = m.load_macro()
    m.add_release_dates(data)
    m.prefer_te_readings(data)
    data.update({("yield", c): p for c, p in yields.items()})
    rows = m.build_rows(data, m.cot_on(records), prices, retail=retail, only=set(m.CURRENCIES))
    today = {r["symbol"]: r["score"] for r in rows}

    history = {}
    for symbol in m.CURRENCIES:
        for day, score in m.backfill(symbol, records, prices, yields.get("USD", []), yields, retail).items():
            history.setdefault(day, {})[symbol] = score
    history[date.today().isoformat()] = today
    (ROOT / "currency_scores.json").write_text(json.dumps(history, indent=1, sort_keys=True), encoding="utf-8")
    for symbol, score in sorted(today.items(), key=lambda x: -x[1]):
        print(f"{symbol}: score {score:+d} = {round(max(0, min(100, (score + 12) / 24 * 100)))}%")


if __name__ == "__main__":
    run()