"""Saves monthly (MoM) readings from the TradingView economic calendar."""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parent / "pages" / "tv_mom.json"
COUNTRIES = {"US": "USD", "EU": "EUR", "GB": "GBP", "JP": "JPY", "AU": "AUD", "NZ": "NZD", "CA": "CAD", "CH": "CHF"}
END = r"( (Prel|Flash|Final|Adv))?$"
SERIES = {
    "retail": r"^Retail Sales MoM",
    "core_retail": r"^Retail Sales Ex Autos MoM",
    "cpi": r"^Inflation Rate MoM",
    "core_cpi": r"^Core Inflation Rate MoM",
    "pce": r"^PCE Price Index MoM",
    "core_pce": r"^Core PCE Price Index MoM",
}


def run(days=1100):
    data = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    events, start, now = [], datetime.now(timezone.utc) - timedelta(days=days), datetime.now(timezone.utc)
    end = now + timedelta(days=75)
    data["_next"] = {}
    while start < end:
        stop = min(start + timedelta(days=90), end)
        r = requests.get("https://economic-calendar.tradingview.com/events",
                         params={"from": start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                 "to": stop.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                 "countries": ",".join(COUNTRIES)},
                         headers={"Origin": "https://www.tradingview.com", "User-Agent": "Mozilla/5.0"},
                         timeout=30)
        r.raise_for_status()
        events += r.json()["result"]
        start = stop

    for e in sorted(events, key=lambda x: x["date"]):
        ccy = COUNTRIES.get(e.get("country"))
        if not ccy:
            continue
        for key, pattern in SERIES.items():
            if re.search(pattern + END, e["title"].strip()):
                if e.get("actual") is None:
                    if e["date"] > now.isoformat():
                        data["_next"].setdefault(key, {}).setdefault(ccy, {"date": e["date"], "forecast": e.get("forecast")})
                    continue
                month = (e.get("referenceDate") or e["date"])[:7]
                old = data.get(key, {}).get(ccy, {}).get(month, {})
                data.setdefault(key, {}).setdefault(ccy, {})[month] = {
                    "released": e["date"][:10], "actual": e["actual"],
                    "forecast": e.get("forecast") if e.get("forecast") is not None else old.get("forecast"), "previous": e.get("previous")}

    OUT.write_text(json.dumps(data, indent=1), encoding="utf-8")
    for key in SERIES:
        print(f"{key}:", {c: len(v) for c, v in data.get(key, {}).items()} or "NOTHING FOUND")
        for c, v in data.get(key, {}).items():
            print(f"   {c} forecasts: {sum(r['forecast'] is not None for r in v.values())}/{len(v)}")


if __name__ == "__main__":
    run()
