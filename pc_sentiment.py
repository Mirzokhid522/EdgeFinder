# Builds the Retail Position cache from the saved Dukascopy readings (no scraping).
import json
from pathlib import Path

PAGES = Path(__file__).resolve().parent / "pages"
CACHE_FILE = PAGES / "retail_sentiment_cache.json"
CCY = {"USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"}
OTHER = {"GOLD", "SILVER", "USOIL", "UKOIL", "DOW"}

def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

def run(*args, **kwargs):
    data = read(PAGES / "sentiment_cache.json").get("dukascopy", {}).get("data", {})
    if not data:
        print("Dukascopy: no saved readings")
        return False
    newest = max(v[3] for v in data.values())
    cache = read(CACHE_FILE)
    known = {i["symbol"]: i for i in cache.get("FXBankForecast", {}).get("items", [])}
    items = []
    for sym, v in sorted(data.items()):
        pair = len(sym) == 6 and sym[:3] in CCY and sym[3:] in CCY
        if not (pair or sym in OTHER or sym in known) or newest - v[3] > 86400:
            continue
        long = round(float(v[0]), 2)
        tone = "bearish" if long >= 60 else "bullish" if long <= 40 else "neutral"
        label = {"bearish": "Contrarian Short", "bullish": "Contrarian Long", "neutral": "Neutral"}[tone]
        name = f"{sym[:3]}/{sym[3:]}" if pair else sym
        old = known.get(sym, {})
        items.append({"instrument": old.get("instrument", name), "symbol": sym, "name": old.get("name", name),
                      "category": old.get("category", "Major Currency Pairs" if pair else "Other"),
                      "long_pct": long, "short_pct": round(100 - long, 2),
                      "signal": tone.upper(), "signal_label": label, "signal_tone": tone})
    if not items:
        print("Dukascopy: no matching symbols")
        return False
    cache["Dukascopy"] = {"status": "Success", "method": "PC", "source_name": "Dukascopy",
                          "source_url": "dukascopy.com sentiment", "loaded_at": newest,
                          "stale": False, "items": items}
    CACHE_FILE.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    print(f"Dukascopy: {len(items)} symbols saved for Retail Position")
    return True

if __name__ == "__main__":
    raise SystemExit(0 if run() else 1)
