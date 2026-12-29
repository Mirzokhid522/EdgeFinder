"""Fetches Yahoo prices on this PC and saves them for the app. Run: python pc_prices.py"""
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent


def run():
    spec = importlib.util.spec_from_file_location("top_setups_prices", ROOT / "pages" / "2_Top_Setups.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)

    wanted = tuple(m.tickers().items())
    got = m._download(wanted, "12y")
    failed = 0
    for symbol, t in wanted:                 # one by one for anything the batch missed
        if symbol in got or failed >= 3:
            continue
        try:
            close = yf.Ticker(t).history(period="12y", interval="1d", auto_adjust=False)["Close"].dropna()
            if not len(close):
                raise ValueError("empty answer")
            got[symbol] = m._clean(close)
            failed = 0
        except Exception as exc:
            failed += 1
            print(f"  {symbol} ({t}): {type(exc).__name__}: {str(exc)[:120]}")
    if not got:
        raise RuntimeError("Yahoo returned nothing, saved prices left as they were")

    cache = m._read_prices()
    for symbol, close in got.items():
        old = cache.get(symbol)
        cache[symbol] = close if old is None else close.combine_first(old)
    pd.DataFrame(cache).sort_index().to_csv(m.PRICE_CACHE)

    now = datetime.now().timestamp()
    ok = len(got) >= len(wanted) / 2
    before = m._read_state().get("updated", 0)
    state = {"tried": now, "ok": ok, "updated": now if ok else before}
    m.PRICE_STATE.write_text(json.dumps(state), encoding="utf-8")

    missing = [s for s, _ in wanted if s not in got]
    print(f"prices saved: {len(got)} of {len(wanted)}", "- missing: " + ", ".join(missing) if missing else "- ok")


if __name__ == "__main__":
    run()