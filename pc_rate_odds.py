"""Saves next-meeting hike/cut odds from Polymarket's public API to rate_odds.json."""
import json, re, sys, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

BANKS = {"USD": ("Fed", r"\bfed\b"), "EUR": ("European Central Bank", r"\becb\b|european central bank"),
         "GBP": ("Bank of England", r"bank of england"), "JPY": ("Bank of Japan", r"bank of japan"),
         "AUD": ("Reserve Bank of Australia", r"reserve bank of australia|\brba\b"),
         "CAD": ("Bank of Canada", r"bank of canada"), "CHF": ("Swiss National Bank", r"swiss national bank|\bsnb\b")}
OUT = Path(__file__).resolve().parent / "rate_odds.json"


def get(url, **params):
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def events(name, pattern):
    found = {}
    for page in (1, 2, 3):
        res = get("https://gamma-api.polymarket.com/public-search", q=name + " decision", limit_per_type=50,
                  page=page, keep_closed_markets=1)
        for e in res.get("events") or []:
            title = e.get("title", "").lower()
            if "decision" in title and re.search(pattern, title) and e.get("endDate"):
                found[e["id"]] = e
    return sorted(found.values(), key=lambda e: e["endDate"])


def series(name, pattern):
    days = {}
    for e in events(name, pattern):     # earliest meeting first, so each day keeps the next meeting
        totals = {}
        for m in e.get("markets") or []:
            q = m.get("question", "").lower()
            side = 0 if "increase" in q else 1 if "decrease" in q else None
            if side is None or not m.get("clobTokenIds"):
                continue
            token = json.loads(m["clobTokenIds"])[0]
            history = get("https://clob.polymarket.com/prices-history", market=token, interval="max",
                          fidelity=1440).get("history", [])
            daily = {datetime.fromtimestamp(h["t"], timezone.utc).date().isoformat(): h["p"] for h in history}
            for day, p in daily.items():
                totals.setdefault(day, [0, 0])[side] += p * 100
        for day, (hike, cut) in totals.items():
            if day <= e["endDate"][:10]:
                days.setdefault(day, [round(min(hike, 100), 1), round(min(cut, 100), 1), e["title"]])
    return [[d, *days[d]] for d in sorted(days)]


try:
    data = json.loads(OUT.read_text(encoding="utf-8"))
except (OSError, ValueError):
    data = {}
good = 0
for ccy, (name, pattern) in BANKS.items():
    try:
        rows = series(name, pattern)
    except Exception as exc:
        print(ccy, "FAILED:", exc)
        continue
    if rows:
        data[ccy] = rows
        good += 1
        print(ccy, f"OK: {len(rows)} days, hike {rows[-1][1]}%, cut {rows[-1][2]}% ({rows[-1][3]})")
    else:
        print(ccy, "no market found")
if good:
    OUT.write_text(json.dumps(data), encoding="utf-8")
sys.exit(0 if good else 1)
