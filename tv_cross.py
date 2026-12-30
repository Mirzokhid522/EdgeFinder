"""Cross-country series from the TradingView economic calendar."""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parent / "Cross Country History"
COUNTRIES = {"US": "USA", "EU": "Euro Area", "GB": "United Kingdom", "JP": "Japan", "AU": "Australia",
             "NZ": "New Zealand", "CA": "Canada", "CH": "Switzerland"}
SERIES = {
    "gdp_qoq": r"^GDP Growth Rate QoQ( (Adv|Prel|Flash|Final|2nd Est\.?|3rd Est\.?))?$",
    "unemployment": r"^Unemployment Rate$",
    "retail_yoy": r"^Retail Sales YoY( (Prel|Flash|Final))?$",
    "interest_rate": r"(Interest Rate Decision|^Interest Rate)$",
}


def period(e, key):
    released = datetime.fromisoformat(e["date"][:10])
    if key == "interest_rate":
        return f"{released:%Y-%m}"
    if e.get("referenceDate"):
        d = datetime.fromisoformat(e["referenceDate"][:10])
    else:
        d = released.replace(day=1) - timedelta(days=45 if key == "gdp_qoq" else 1)
    month = (d.month - 1) // 3 * 3 + 3 if key == "gdp_qoq" else d.month
    return f"{d.year}-{month:02d}"


def run(days=1830):
    now = datetime.now(timezone.utc)
    start, events = now - timedelta(days=days), []
    while start < now:
        stop = min(start + timedelta(days=30), now)
        r = requests.get("https://economic-calendar.tradingview.com/events",
                         params={"from": start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                 "to": stop.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                 "countries": ",".join(COUNTRIES)},
                         headers={"Origin": "https://www.tradingview.com", "User-Agent": "Mozilla/5.0"},
                         timeout=30)
        r.raise_for_status()
        events += r.json()["result"]
        start = stop
    events.sort(key=lambda x: x["date"])
    OUT.mkdir(exist_ok=True)
    for key, pattern in SERIES.items():
        counts = {}
        for code, country in COUNTRIES.items():
            path = OUT / f"{key}_{country.lower().replace(' ', '_')}.json"
            match = json.loads(path.read_text(encoding="utf-8"))["match"] if path.exists() else {}
            for e in events:
                if e.get("country") == code and e.get("actual") is not None and re.search(pattern, e["title"].strip()):
                    match[period(e, key)] = {"used": e["actual"], "released": e["date"][:10]}
            if key == "interest_rate" and match:      # the rate holds until the next decision
                y, m = map(int, min(match).split("-"))
                level = None
                while (y, m) <= (now.year, now.month):
                    k = f"{y}-{m:02d}"
                    if k in match and match[k].get("released"):
                        level = match[k]["used"]
                    else:
                        match[k] = {"used": level, "released": ""}
                    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
            if match:
                path.write_text(json.dumps({"country": country, "match": dict(sorted(match.items()))}, indent=1),
                                encoding="utf-8")
            counts[country] = len(match)
        print(key, counts)


if __name__ == "__main__":
    run()
