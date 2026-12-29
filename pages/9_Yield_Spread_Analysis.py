"""2-year government bond yields from Investing.com + Chart.js 2Y Yield Dashboard.

Run as Streamlit page (inside ANV Dashboard.py or standalone):
    streamlit run "pages/9_Yield_Spread_Analysis.py"

Run scraper from CLI:
    Full history, all currencies:   python "pages/9_Yield_Spread_Analysis.py"
    Full history, only some:        python "pages/9_Yield_Spread_Analysis.py" NZD
    Quick update (all currencies):  python "pages/9_Yield_Spread_Analysis.py" --update
    Choose browser (if 403):        python "pages/9_Yield_Spread_Analysis.py" --update --browser edge
    Hidden update every 2 hours:    python "pages/9_Yield_Spread_Analysis.py" --auto --browser edge
                                    (the Streamlit page does the same on its own while this page is open: AUTO_UPDATE)
    Start it by itself at login:    python "pages/9_Yield_Spread_Analysis.py" --install-startup --browser edge
                                    (Windows: after that nothing needs to be opened or clicked; undo with --remove-startup)
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

try:
    from playwright._impl._errors import TargetClosedError
except ImportError:
    class TargetClosedError(Exception):
        pass

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "2 Year Yield History"
STATE_FILE = OUT_DIR / ".auto_state.json"
SESSION_BASE = HERE / "playwright_session_2y"
START = date(2020, 1, 1)
WAIT_SECONDS = 240          # max time to wait for you to pick start date & Apply on full scrape
FETCH_WAIT_SECONDS = 15     # longest wait per currency for its table / price (it moves on the moment they appear)
REFRESH_LABEL = "Refresh yields"
BLOCK_HEAVY = True          # update tabs skip images, fonts and video: only the text is needed, pages load faster
CLOSE_HOUR_LOCAL = 17       # end-of-day closing cutoff (17:00 local market time on weekdays)
AUTO_UPDATE = True          # True: while this page is open, every currency is refreshed by itself in a hidden browser
AUTO_EVERY_SECONDS = 2 * 60 * 60   # ... this long after the last update (manual refresh clicks restart the clock)
AUTO_BROWSER = "edge"       # browser used for the hidden updates
AUTO_RETRY_SECONDS = 10 * 60       # wait this long before trying again after a failed hidden update
LOCK_FILE = OUT_DIR / ".update.lock"
AUTO_LOG = OUT_DIR / "auto_update.log"      # what the hidden updates did, one line each
LOCK_STALE_SECONDS = 30 * 60       # a lock older than this is a leftover from a crash and is ignored

PANEL_GREY = "#0F0F0F"
PAGE_BG = "#000000"

CHARTJS_URLS = [
    "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js",
    "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js",
]

BASE = "https://www.investing.com/rates-bonds/"
# currency: (country, file name, page name on Investing.com, time zone, contract label, group)
CURRENCIES = {
    "USD": ("United States", "usa", "u.s.-2-year-bond-yield", "America/New_York", "US 2Y TREASURY NOTE", "Americas"),
    "EUR": ("Germany", "euro_area", "germany-2-year-bond-yield", "Europe/Berlin", "GERMANY 2Y SCHATZ", "Europe"),
    "GBP": ("United Kingdom", "united_kingdom", "uk-2-year-bond-yield", "Europe/London", "UK 2Y GILT BOND", "Europe"),
    "JPY": ("Japan", "japan", "japan-2-year-bond-yield", "Asia/Tokyo", "JAPAN 2Y JGB BOND", "Asia-Pacific"),
    "AUD": ("Australia", "australia", "australia-2-year-bond-yield", "Australia/Sydney", "AUSTRALIA 2Y GOVT BOND", "Asia-Pacific"),
    "NZD": ("New Zealand", "new_zealand", "new-zealand-2-years-bond-yield", "Pacific/Auckland", "NEW ZEALAND 2Y GOVT BOND", "Asia-Pacific"),
    "CAD": ("Canada", "canada", "canada-2-year-bond-yield", "America/Toronto", "CANADA 2Y GOVT BOND", "Americas"),
    "CHF": ("Switzerland", "switzerland", "switzerland-2-year-bond-yield", "Europe/Zurich", "SWITZERLAND 2Y CONF BOND", "Europe"),
}

LINE_COLORS = [
    "#3B82F6",  # blue
    "#EF4444",  # red
    "#F59E0B",  # amber
    "#10B981",  # emerald
    "#A855F7",  # purple
    "#06B6D4",  # cyan
    "#F97316",  # orange
    "#EC4899",  # pink
]

_BROWSER_LOCK = threading.Lock()


# ---------------- reading Investing.com ----------------
def _safe_page_content(page, retries: int = 8) -> str:
    """Read page HTML safely while avoiding transient navigation errors."""
    for attempt in range(retries):
        try:
            page.wait_for_load_state("domcontentloaded", timeout=5000)
            return page.content()
        except TargetClosedError:
            raise
        except Exception as exc:
            msg = str(exc).lower()
            if ("navigating" in msg or "changing the content" in msg or "execution context" in msg) and attempt < retries - 1:
                time.sleep(0.35)
                continue
            return ""
    return ""


def _extract_tables_html(page) -> list[str]:
    """Return outerHTML of tables on the page without full-document string overhead."""
    try:
        htmls = page.locator("table").evaluate_all("els => els.map(e => e.outerHTML)")
        clean = [h for h in htmls if h]
        if clean:
            return clean
    except TargetClosedError:
        raise
    except Exception:
        pass
    html = _safe_page_content(page)
    return [html] if html else []


def parse_table(page_html):
    """{'YYYY-MM-DD': yield} from the biggest table that has Date and Price columns."""
    if not page_html:
        return {}
    sources = page_html if isinstance(page_html, list) else [
        str(t) for t in BeautifulSoup(page_html, "html.parser").find_all("table")
    ]
    best = {}
    for table_html in sources:
        if "date" not in table_html.lower() or "price" not in table_html.lower():
            continue
        try:
            df = pd.read_html(io.StringIO(table_html))[0]
        except ValueError:
            continue
        cols = {str(c).strip().lower(): c for c in df.columns}
        if "date" not in cols or "price" not in cols:
            continue
        rows = {}
        for d, v in zip(df[cols["date"]], pd.to_numeric(df[cols["price"]], errors="coerce")):
            day = pd.to_datetime(d, errors="coerce")
            if pd.notna(day) and pd.notna(v) and day.date() >= START:
                rows[day.date().isoformat()] = round(float(v), 4)
        if len(rows) > len(best):
            best = rows
    return best


def problem_with(rows):
    """Why the rows are not a complete history yet, or '' when they are."""
    if not rows:
        return "no table found"
    days = [date.fromisoformat(d) for d in sorted(rows)]
    if (days[0] - START).days > 15:
        return f"history only starts {days[0]}"
    if (date.today() - days[-1]).days > 10:
        return f"history stops {days[-1]}"
    for a, b in zip(days, days[1:]):
        if (b - a).days > 20:
            return f"gap between {a} and {b}"
    return ""


def scroll_to_end(page, rows):
    """Quickly check if scrolling loads any more rows after Apply."""
    prev_len = len(rows)
    for _ in range(5):
        page.keyboard.press("End")
        page.mouse.wheel(0, 8000)
        page.wait_for_timeout(250)
        more = parse_table(_extract_tables_html(page))
        if len(more) > len(rows):
            rows = more
        if len(rows) == prev_len:
            break
        prev_len = len(rows)
    return rows


def _rows_changed_from_initial(rows: dict, initial_rows: dict) -> bool:
    """Return True once Apply has expanded the table or shifted its start date earlier."""
    if not rows:
        return False
    if not initial_rows:
        return len(rows) > 30
    grown = len(rows) >= max(len(initial_rows) + 10, 40)
    moved_earlier = min(rows) < min(initial_rows) and len(rows) > len(initial_rows)
    return grown or moved_earlier


def wait_for_history(page, code):
    """Detect Apply quickly, finish loading rows, and return whatever rows are available."""
    initial_rows = {}
    for _ in range(10):
        initial_rows = parse_table(_extract_tables_html(page))
        if initial_rows:
            break
        page.wait_for_timeout(300)

    rows = dict(initial_rows)
    end = time.time() + WAIT_SECONDS
    while time.time() < end:
        current = parse_table(_extract_tables_html(page))
        if current:
            rows = current
        if _rows_changed_from_initial(rows, initial_rows):
            last_len = len(rows)
            for _ in range(6):
                page.wait_for_timeout(250)
                settled = parse_table(_extract_tables_html(page))
                if settled:
                    rows = settled
                if len(rows) == last_len and len(rows) > 0:
                    break
                last_len = len(rows)
            rows = scroll_to_end(page, rows)
            break
        remaining = max(0, int(end - time.time()))
        print(f"   {code}: choose start date 01/01/2020 and press Apply ({remaining}s left)   ", end="\r")
        page.wait_for_timeout(300)
    print()
    if not rows:
        rows = parse_table(_extract_tables_html(page))
    return rows


def wait_for_recent(page, max_seconds: int = FETCH_WAIT_SECONDS):
    """Subsequent update mode (no Apply click): wait up to max_seconds for price/table rows."""
    rows = {}
    deadline = time.time() + max_seconds
    while time.time() < deadline:
        current = parse_table(_extract_tables_html(page))
        if current:
            rows = current
            break
        page.wait_for_timeout(500)
    return rows


def read_price(page, wait_sec: float = FETCH_WAIT_SECONDS):
    """The yield price shown on the page that is already open, or None if it is not there within wait_sec."""
    try:
        last = page.locator('[data-test="instrument-price-last"]').first
        last.wait_for(state="visible", timeout=int(wait_sec * 1000))
        return float(last.inner_text().strip().replace(",", "").replace("%", ""))
    except Exception:
        return None


def live_price(page, url, wait_sec: int = FETCH_WAIT_SECONDS):
    """Open the instrument page itself and read its yield price (no Apply click)."""
    try:
        page.goto(url, timeout=60000, wait_until="domcontentloaded")
    except Exception:
        return None
    return read_price(page, wait_sec)


def _is_end_of_day(zone_name: str, now_local: datetime | None = None) -> bool:
    """True on weekdays once local time has reached CLOSE_HOUR_LOCAL (end-of-day close)."""
    dt_loc = now_local or datetime.now(ZoneInfo(zone_name))
    return dt_loc.weekday() < 5 and dt_loc.hour >= CLOSE_HOUR_LOCAL


# ---------------- saving (append-only + end-of-day closing price) ----------------
def json_path(code):
    return OUT_DIR / f"yield_2y_{CURRENCIES[code][1]}.json"


def save(code, rows, price, partial_reason=None, use_eod_close: bool = False):
    """Merge new dates into existing JSON; after EOD close on weekdays, record closing price."""
    OUT_DIR.mkdir(exist_ok=True)
    country, slug, name, zone, _, _ = CURRENCIES[code]
    path = json_path(code)

    existing_rows = {}
    if path.exists():
        try:
            old_payload = json.loads(path.read_text(encoding="utf-8"))
            existing_rows = dict(old_payload.get("data", {}))
        except Exception:
            existing_rows = {}

    merged = dict(existing_rows)
    for d, v in rows.items():
        if d not in merged or d < datetime.now(ZoneInfo(zone)).date().isoformat():
            merged[d] = round(float(v), 4)

    now_local = datetime.now(ZoneInfo(zone))
    today_dt = now_local.date()
    today_str = today_dt.isoformat()
    eod_ready = _is_end_of_day(zone, now_local) if use_eod_close else (today_dt.weekday() < 5)

    closing_price = None
    if price is not None and today_dt.weekday() < 5:
        rounded_px = round(float(price), 4)
        if eod_ready:
            closing_price = rounded_px
            merged[today_str] = rounded_px
        else:
            merged[today_str] = rounded_px        # intraday: keep today's value on the live price

    merged = dict(sorted(merged.items()))
    body = {
        "currency": code,
        "country": country,
        "source": BASE + name + "-historical-data",
        "updated": datetime.now().isoformat(timespec="seconds"),
        "running_price": price,
        "closing_price": closing_price if closing_price is not None else merged.get(today_str),
        "eod_close_applied": bool(use_eod_close and eod_ready and price is not None),
        "partial": bool(partial_reason),
        "data": merged,
    }
    if partial_reason:
        body["incomplete_reason"] = partial_reason
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, indent=1), encoding="utf-8")
    tmp.replace(path)
    return merged


# ---------------- the two scrape jobs ----------------
def scrape_full(page, code):
    country, slug, name, zone, _, _ = CURRENCIES[code]
    url = BASE + name
    page.goto(url + "-historical-data", timeout=60000, wait_until="domcontentloaded")
    rows = wait_for_history(page, code)
    if not rows:
        return "NOT SAVED: no table found"
    problem = problem_with(rows)
    price = live_price(page, url, wait_sec=FETCH_WAIT_SECONDS)
    rows = save(code, rows, price, partial_reason=problem or None, use_eod_close=True)
    note = "" if price is not None else " (running price not read)"
    if problem:
        return f"saved available ({problem}): {len(rows)} days, {min(rows)} to {max(rows)}{note}"
    return f"saved {len(rows)} days, {min(rows)} to {max(rows)}{note}"


def scrape_update(page, code):
    """Subsequent update (no Apply click): wait 25s for price/table & use closing price at EOD."""
    path = json_path(code)
    old_rows = {}
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            old_rows = dict(old.get("data", {}))
        except Exception:
            old_rows = {}

    country, slug, name, zone, _, _ = CURRENCIES[code]
    url = BASE + name
    page.goto(url + "-historical-data", timeout=60000, wait_until="domcontentloaded")
    recent = wait_for_recent(page, max_seconds=FETCH_WAIT_SECONDS)
    price = read_price(page, wait_sec=3)                     # the history page usually shows the live price too
    if price is None:                                        # if not, one extra page load for it
        price = live_price(page, url, wait_sec=FETCH_WAIT_SECONDS)

    if not recent and price is None:
        return f"NOT UPDATED: no price/table within {FETCH_WAIT_SECONDS}s"

    new_entries = {d: v for d, v in recent.items() if d not in old_rows}
    before_count = len(old_rows)
    prev_today_val = old_rows.get(datetime.now(ZoneInfo(zone)).date().isoformat())

    merged = save(
        code,
        recent,
        price,
        partial_reason=problem_with({**old_rows, **new_entries}) or None,
        use_eod_close=True,
    )
    today_str = datetime.now(ZoneInfo(zone)).date().isoformat()
    eod_flag = _is_end_of_day(zone)
    mode_tag = "EOD close" if eod_flag else "intraday"
    added = len(merged) - before_count
    px_label = f"{price:.4f}" if price is not None else "N/A"
    changed_today = (today_str in merged and merged[today_str] != prev_today_val)
    return (
        f"{mode_tag} ({FETCH_WAIT_SECONDS}s): price={px_label}, "
        f"new_days={added:+d}, today_updated={changed_today}, latest={max(merged) if merged else 'none yet'}"
    )


# ---------------- browser session & runner ----------------
def _session_dir_for(browser_name: str) -> Path:
    return Path(f"{SESSION_BASE}_{browser_name}")


def _unlock_session_dir(session_dir: Path, browser_name: str) -> None:
    """Terminate lingering browser processes using session_dir and remove stale lock files."""
    proc_names = {
        "chromium": ["chrome.exe"],
        "chrome": ["chrome.exe"],
        "edge": ["msedge.exe"],
        "firefox": ["firefox.exe"],
    }.get(browser_name, ["chrome.exe", "msedge.exe", "firefox.exe"])

    if sys.platform == "win32":
        escaped_dir = str(session_dir).replace("'", "''")
        escaped_name = session_dir.name.replace("'", "''")
        names_filter = " -or ".join(f"Name = '{n}'" for n in proc_names)
        extra_match = " -or $_.ExecutablePath -like '*ms-playwright*'" if browser_name == "chromium" else ""
        ps_cmd = (
            f"$d = '{escaped_dir}'; $n = '{escaped_name}'; "
            f"Get-CimInstance Win32_Process -Filter \"({names_filter})\" | "
            f"Where-Object {{ ($_.CommandLine -like \"*$d*\") -or ($_.CommandLine -like \"*$n*\"){extra_match} }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            check=False,
        )
        time.sleep(0.4)

    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket", ".parentlock", "lock"):
        try:
            (session_dir / name).unlink(missing_ok=True)
        except OSError:
            pass


def _open_persistent_context(p, browser_name: str, session_dir: Path, headless: bool):
    name = browser_name.lower()
    if name == "firefox":
        return p.firefox.launch_persistent_context(
            user_data_dir=str(session_dir),
            headless=headless,
            viewport={"width": 1500, "height": 900},
            accept_downloads=True,
        )

    channel = {"edge": "msedge", "chrome": "chrome"}.get(name)
    kwargs = dict(
        user_data_dir=str(session_dir),
        headless=headless,
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-infobars"],
        viewport={"width": 1500, "height": 900},
        accept_downloads=True,
    )
    if channel:
        kwargs["channel"] = channel
    return p.chromium.launch_persistent_context(**kwargs)


def _clone_to_temp_profile(session_dir: Path) -> Path:
    """Copy profile into a unique temp directory so concurrent runs never collide."""
    temp_dir = Path(tempfile.mkdtemp(prefix=f"{session_dir.name}_"))
    shutil.copytree(
        session_dir,
        temp_dir,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("Singleton*", ".parentlock", "lock"),
    )
    return temp_dir


def _slim(page):
    """Skip images, fonts and video on this tab: the table and the price are plain text."""
    def handler(route):
        try:
            if route.request.resource_type in ("image", "media", "font"):
                route.abort()
            else:
                route.continue_()
        except Exception:
            pass
    try:
        page.route("**/*", handler)
    except Exception:
        pass


def run(codes, job, headless=False, browser="chromium", on_progress=None, slim=False):
    """One browser window; for each currency a new tab is opened, the job runs, the result is saved and the tab is
    closed before the next one opens. on_progress(code, status, done, total) is called after each currency."""
    browser = browser.lower()
    session_dir = _session_dir_for(browser)
    OUT_DIR.mkdir(exist_ok=True)
    session_dir.mkdir(exist_ok=True)
    results = {}
    with _BROWSER_LOCK:
        _unlock_session_dir(session_dir, browser)
        temp_profile = _clone_to_temp_profile(session_dir)
        with sync_playwright() as p:
            ctx = _open_persistent_context(p, browser, temp_profile, headless)
            try:
                _ = ctx.pages[0] if ctx.pages else ctx.new_page()           # this first tab stays open so the window never closes early
                for i, code in enumerate(codes, 1):
                    print(f"{i}/{len(codes)} {code} ({CURRENCIES[code][0]}) [{browser}]")
                    page = None
                    try:
                        page = ctx.new_page()
                        if slim and BLOCK_HEAVY:
                            _slim(page)
                        results[code] = job(page, code)
                    except TargetClosedError as exc:
                        results[code] = f"NOT SAVED: browser/page closed ({str(exc)[:200]})"
                        print(f"   {results[code]}")
                        for rem in codes[i:]:
                            results[rem] = "NOT SAVED: aborted because browser closed"
                        break
                    except Exception as exc:
                        results[code] = f"NOT SAVED: {type(exc).__name__}: {str(exc)[:300]}"
                    finally:
                        if page is not None:
                            try:
                                page.close()
                            except Exception:
                                pass
                    print(f"   {results[code]}")
                    if on_progress:
                        on_progress(code, results[code], i, len(codes))
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
                shutil.rmtree(temp_profile, ignore_errors=True)
    return results


# ---------------- update all currencies (runs only when you ask: refresh icon or --update) ----------------
def _read_auto_state() -> dict:
    OUT_DIR.mkdir(exist_ok=True)
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"last_run_at": None, "last_status": None}


def _write_auto_state(state: dict) -> None:
    OUT_DIR.mkdir(exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(STATE_FILE)


class _UpdateLock:
    """Only one update runs at a time (hidden timer, refresh icon, command line): they share one browser profile, and a
    second run would close the first one's window. The lock is a small file, so it works across processes."""

    def __init__(self, wait: float = 900):
        self.wait = wait

    def __enter__(self):
        OUT_DIR.mkdir(exist_ok=True)
        end = time.time() + self.wait
        while True:
            try:
                fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - LOCK_FILE.stat().st_mtime > LOCK_STALE_SECONDS:
                        LOCK_FILE.unlink(missing_ok=True)
                        continue
                except OSError:
                    continue
                if time.time() >= end:
                    raise RuntimeError("another yield update is already running")
                time.sleep(2)

    def __exit__(self, *exc):
        LOCK_FILE.unlink(missing_ok=True)


def run_all_currency_updates(
    codes: list[str] | None = None,
    headless: bool = False,
    browser: str = "edge",
    on_progress=None,
    min_age: float = 0,
) -> dict:
    """Fetch the latest 2Y yield for EVERY currency, one tab at a time: open, read, save, close, next.
    Returns {code: status}."""
    pool = [c for c in (codes or list(CURRENCIES.keys())) if c in CURRENCIES] or list(CURRENCIES.keys())
    started = datetime.now()
    with _UpdateLock():
        if min_age and _seconds_since_last() < min_age:        # another run has just updated everything
            return {}
        res = run(pool, scrape_update, headless=headless, browser=browser, on_progress=on_progress, slim=True)
    state = _read_auto_state()
    state.update(
        {
            "last_run_at": started.isoformat(timespec="seconds"),
            "last_duration_sec": round((datetime.now() - started).total_seconds()),
            "last_status": {c: res.get(c, "NOT UPDATED") for c in pool},
        }
    )
    _write_auto_state(state)
    return res


def run_update_in_subprocess(browser: str = "edge", on_line=None, headless: bool = False,
                             only_if_due: bool = False) -> dict:
    """Run --update in a separate Python process and return {code: status}.

    Playwright cannot always start a browser from inside Streamlit's own process (on Windows the event loop
    there may not support subprocesses), so the page runs the same command you would type in a terminal."""
    started = datetime.now().isoformat(timespec="seconds")
    proc = subprocess.Popen(
        [sys.executable, "-u", str(Path(__file__).resolve()), "--update", "--browser", browser]
        + (["--headless"] if headless else []) + (["--only-if-due"] if only_if_due else []),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    tail: list[str] = []
    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        print(line)                                   # also visible in the Streamlit terminal
        tail = (tail + [line])[-6:]
        if on_line:
            on_line(line)
    code = proc.wait()
    state = _read_auto_state()
    if only_if_due and code == 0:                     # either it ran, or another run had just done it
        return state.get("last_status") or {}
    if code != 0 or str(state.get("last_run_at") or "") < started:
        raise RuntimeError("\n".join(tail) or f"update process exited with code {code}")
    return state.get("last_status") or {}


# ---------------- hidden update every 2 hours ----------------
def _seconds_since_last() -> float:
    """Seconds since the last update of any kind (a very large number when there has been none)."""
    last = _read_auto_state().get("last_run_at")
    try:
        return (datetime.now() - datetime.fromisoformat(str(last))).total_seconds()
    except ValueError:
        return 1e12


def _seconds_until_next_auto() -> float:
    """Time left until the next hidden update: AUTO_EVERY_SECONDS after the last update of any kind."""
    return max(0, AUTO_EVERY_SECONDS - _seconds_since_last())


def _log(text: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}"
    print(line, flush=True)
    try:
        OUT_DIR.mkdir(exist_ok=True)
        with open(AUTO_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def auto_update_loop(stop: threading.Event | None = None, use_subprocess: bool = True) -> None:
    """Update every currency in a hidden browser, again and again, AUTO_EVERY_SECONDS apart. Never raises.
    use_subprocess=True when running inside Streamlit (see run_update_in_subprocess); False from the command line."""
    stop = stop or threading.Event()
    while not stop.is_set():
        if stop.wait(_seconds_until_next_auto()):
            break
        try:
            _log(f"hidden update starting [{AUTO_BROWSER}]")
            if use_subprocess:
                res = run_update_in_subprocess(browser=AUTO_BROWSER, headless=True, only_if_due=True)
            else:
                res = run_all_currency_updates(headless=True, browser=AUTO_BROWSER, min_age=AUTO_EVERY_SECONDS - 120)
            for code, text in (res or {}).items():
                _log(f"  {code}: {text}")
        except Exception as exc:
            _log(f"hidden update failed: {type(exc).__name__}: {str(exc)[-300:]}  (trying again in "
                 f"{AUTO_RETRY_SECONDS // 60} min)")
            if stop.wait(AUTO_RETRY_SECONDS):
                break


def _start_auto_thread():
    """Start the 2-hour loop once per Streamlit server (a page reload does not start a second one)."""
    import streamlit as st

    @st.cache_resource(show_spinner=False)
    def start():
        thread = threading.Thread(target=auto_update_loop, name="yield-auto-update", daemon=True)
        thread.start()
        return thread

    return start()


# ---------------- start at login (Windows): nothing to open or click ----------------
def _startup_file() -> Path | None:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "yield_updater.bat"


def install_startup(browser: str) -> None:
    """Make Windows start the 2-hour hidden updater by itself every time you log in."""
    target = _startup_file()
    if sys.platform != "win32" or target is None:
        print("This is for Windows. On Mac / Linux add a line like this with 'crontab -e':\n"
              f'  @reboot cd "{HERE}" && "{sys.executable}" "{Path(__file__).resolve()}" --auto --browser {browser}')
        return
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")           # no console window
    exe = windowless if windowless.exists() else exe
    target.write_text(
        f'@echo off\r\ncd /d "{HERE}"\r\nstart "" /min "{exe}" "{Path(__file__).resolve()}" --auto --browser {browser}\r\n',
        encoding="utf-8")
    print(f"Installed: {target}\nThe updater now starts at every login and updates the yields every "
          f"{AUTO_EVERY_SECONDS // 3600} hours. What it does is written to {AUTO_LOG}.\n"
          "To start it right now without logging out, run:  python \"" + Path(__file__).name + f'" --auto --browser {browser}')


def remove_startup() -> None:
    target = _startup_file()
    if target and target.exists():
        target.unlink()
        print(f"Removed {target}")
    else:
        print("No startup entry found.")


# ---------------- loading stored 2Y yields & building Chart.js payload ----------------
def _format_short_date(iso_str: str) -> str:
    try:
        dt = datetime.strptime(str(iso_str)[:10], "%Y-%m-%d")
        return f"{dt.month}/{dt.day}/{str(dt.year)[2:]}"
    except Exception:
        return str(iso_str)


def _load_stored_yields(data_dir: Path = OUT_DIR) -> tuple[dict[str, dict], float]:
    """Read stored 2Y yield JSON files as-is without modifying stored yield values."""
    raw_by_ccy: dict[str, dict] = {}
    newest_ts = time.time()
    found_ts = False

    if data_dir.exists():
        for code, (country, slug, _, _, label, group) in CURRENCIES.items():
            path = data_dir / f"yield_2y_{slug}.json"
            if not path.exists():
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            upd = payload.get("updated")
            if upd:
                try:
                    ts = datetime.fromisoformat(upd).timestamp()
                    if not found_ts or ts > newest_ts:
                        newest_ts = ts
                        found_ts = True
                except ValueError:
                    pass
            data_map = payload.get("data", {})
            if not isinstance(data_map, dict) or not data_map:
                continue
            sorted_items = sorted((str(k)[:10], float(v)) for k, v in data_map.items())
            dedup: dict[str, float] = {}
            for d_str, val in sorted_items:
                dedup[d_str] = val
            dates = sorted(dedup.keys())
            vals = [dedup[d] for d in dates]
            raw_by_ccy[code] = {
                "symbol": code,
                "name": label,
                "country": country,
                "group": group,
                "latest_date": dates[-1] if dates else "N/A",
                "latest_yield": vals[-1] if vals else None,
                "dates": dates,
                "values": vals,
            }

    return raw_by_ccy, newest_ts


def _build_chartjs_payload(raw_by_ccy: dict[str, dict], loaded_at_sec: float) -> dict:
    """Build payload matching the Chart.js panel structure, plotting stored 2Y yields directly."""
    all_codes = list(CURRENCIES.keys())
    available_codes = [c for c in all_codes if c in raw_by_ccy]
    default_symbol = "USD" if "USD" in available_codes else (available_codes[0] if available_codes else "USD")

    by_symbol: dict[str, dict] = {}
    for idx, code in enumerate(all_codes):
        country, _, _, _, label, group = CURRENCIES[code]
        entry = raw_by_ccy.get(code)
        dates = entry["dates"] if entry else []
        vals = entry["values"] if entry else []

        def _slice_window(max_points: int | None):
            if not dates:
                return {"labels": [], "full_dates": [], "values": []}
            if max_points is None or len(dates) <= max_points:
                d_sub, v_sub = dates, vals
            else:
                d_sub, v_sub = dates[-max_points:], vals[-max_points:]
            return {
                "labels": [_format_short_date(d) for d in d_sub],
                "full_dates": d_sub,
                "values": v_sub,
            }

        by_symbol[code] = {
            "symbol": code,
            "name": label,
            "country": country,
            "group": group,
            "color": LINE_COLORS[idx % len(LINE_COLORS)],
            "latest_date": entry["latest_date"] if entry else "N/A",
            "latest_yield": entry["latest_yield"] if entry else None,
            "series": {
                "all": _slice_window(780),
                "52w": _slice_window(252),
                "6m": _slice_window(126),
            },
        }

    return {
        "default_symbol": default_symbol,
        "symbols": all_codes,
        "available_symbols": available_codes,
        "by_symbol": by_symbol,
        "loaded_at_ms": int(loaded_at_sec * 1000),
    }


def render_page() -> None:
    import streamlit as st
    import streamlit.components.v1 as components

    st.set_page_config(
        page_title="2-Year Government Bond Yields",
        layout="wide",
    )
    if AUTO_UPDATE:
        _start_auto_thread()

    st.markdown(
        """
<style>
.stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {
    background-color: __PAGE__ !important;
    color: #ffffff;
}
[data-testid="stHeader"] { background: transparent !important; height: 0 !important; min-height: 0 !important;
    pointer-events: none; }
[data-testid="stHeader"] button, [data-testid="stHeader"] a { pointer-events: auto; }
[data-testid="stToolbarActions"], [data-testid="stAppDeployButton"], [data-testid="stMainMenu"],
[data-testid="stDecoration"], [data-testid="stStatusWidget"] { display: none !important; }
[data-testid="stMainBlockContainer"] {
    background-color: transparent !important;
    max-width: 1500px;
    width: calc(100% - 3rem);
    margin: 0 auto 2rem auto !important;
    padding: 0.5rem 0 0 0 !important;
}
iframe { background: transparent !important; color-scheme: normal; }
.st-key-yield_refresh { display: none !important; }
[data-testid="stVerticalBlock"] { gap: 16px !important; }
[data-testid="stColumn"] { padding: 0 !important; }
</style>
""".replace("__PANEL__", PANEL_GREY).replace("__PAGE__", PAGE_BG),
        unsafe_allow_html=True,
    )

    yield_panel_html = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    background: transparent !important;
    color: #f3f4f6;
    font-family: Roboto, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  }
  .panel {
    background: __PANEL__;
    border-radius: 8px;
    padding: 14px 18px 18px 18px;
    border: 1px solid #1e1e24;
  }

  /* Top bar */
  .top-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
    padding-bottom: 10px;
    border-bottom: 1px solid #222229;
  }
  .page-title {
    font-size: 20px;
    font-weight: 700;
    color: #ffffff;
    letter-spacing: 0.2px;
    white-space: nowrap;
  }
  .meta-group {
    display: flex;
    align-items: center;
    gap: 32px;
    flex-wrap: wrap;
  }
  .refresh-btn {
    background: transparent;
    border: 0;
    border-radius: 4px;
    color: #d1d5db;
    cursor: pointer;
    padding: 5px;
    margin-left: -22px;
    display: inline-flex;
  }
  .refresh-btn:hover { color: #ffffff; background: #222228; }
  .refresh-btn:disabled { cursor: wait; color: #3b82f6; }
  .refresh-btn:disabled svg { animation: spin 1s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .meta-box {
    text-align: center;
    line-height: 1.25;
  }
  .meta-lbl {
    font-size: 11.5px;
    font-weight: 600;
    color: #d1d5db;
  }
  .meta-val {
    font-size: 11px;
    color: #9ca3af;
    font-variant-numeric: tabular-nums;
  }
  .actions-group {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .action-btn {
    background: #222228;
    color: #e5e7eb;
    border: 1px solid #35353f;
    border-radius: 4px;
    height: 30px;
    padding: 0 11px;
    font-size: 11.5px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }
  .action-btn:hover {
    background: #2f2f38;
    color: #ffffff;
  }
  .action-btn.active {
    background: #22375c;
    border-color: #3b82f6;
    color: #ffffff;
  }
  .symbol-wrap {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: #222228;
    border: 1px solid #35353f;
    border-radius: 4px;
    height: 30px;
    padding: 0 8px;
    font-size: 11.5px;
    color: #d1d5db;
  }
  .symbol-wrap select {
    background: transparent;
    color: #ffffff;
    border: none;
    outline: none;
    font-size: 11.5px;
    font-weight: 600;
    cursor: pointer;
    max-width: 260px;
  }
  .symbol-wrap select option,
  .symbol-wrap select optgroup {
    background: #18181d;
    color: #ffffff;
  }

  /* Sub-bar: Legend & latest yield badges */
  .sub-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
    padding: 10px 4px 6px 4px;
    font-size: 12px;
  }
  .legend-row {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    color: #f3f4f6;
  }
  .legend-btn {
    background: transparent;
    border: 1px solid #2b2b34;
    border-radius: 4px;
    color: #e5e7eb;
    font-size: 11.5px;
    padding: 3px 8px;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    cursor: pointer;
  }
  .legend-btn.off {
    opacity: 0.4;
  }
  .dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    display: inline-block;
  }
  .right-status {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    font-size: 11px;
    color: #9ca3af;
    font-variant-numeric: tabular-nums;
  }
  .badge-pill {
    background: #1a1a20;
    border: 1px solid #2b2b34;
    border-radius: 4px;
    padding: 3px 8px;
    color: #e5e7eb;
  }

  /* Help banner */
  .info-banner {
    display: none;
    background: #17171d;
    border-left: 3px solid #2563eb;
    color: #d1d5db;
    font-size: 11.5px;
    padding: 8px 12px;
    margin: 6px 0 8px 0;
    border-radius: 0 4px 4px 0;
  }

  /* Chart area */
  .chart-wrap {
    position: relative;
    height: 365px;
    width: 100%;
    padding-top: 4px;
  }
</style>
</head>
<body>
<div class="panel">
  <div class="top-bar">
    <div class="page-title">2-Year Bond Yields</div>

    <div class="meta-group">
      <div class="meta-box">
        <div class="meta-lbl">Last Update</div>
        <div class="meta-val" id="lastUpdateVal">--</div>
      </div>
      <button class="refresh-btn" id="refreshBtn" type="button" onclick="requestRefresh()"
              title="Fetch fresh 2-year yields for all currencies now (opens the browser)" aria-label="Refresh yields">
        <svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor" aria-hidden="true"><path d="M17.65 6.35A7.958 7.958 0 0 0 12 4c-4.42 0-7.99 3.58-7.99 8s3.57 8 7.99 8c3.73 0 6.84-2.55 7.73-6h-2.08A5.99 5.99 0 0 1 12 18c-3.31 0-6-2.69-6-6s2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/></svg>
      </button>
      <div class="meta-box">
        <div class="meta-lbl">Update interval</div>
        <div class="meta-val">Auto every 2h (hidden) · refresh icon updates now · EOD close</div>
      </div>
    </div>

    <div class="actions-group">
      <button class="action-btn" id="helpBtn" type="button" onclick="toggleHelp()">Help</button>
      <button class="action-btn" id="rangeBtn" type="button" onclick="toggleRange()">Window: 3Y</button>
      <label class="symbol-wrap" for="symbolSelect">
        <span>Symbol:</span>
        <select id="symbolSelect" onchange="onSymbolChange(this.value)"></select>
      </label>
    </div>
  </div>

  <div class="info-banner" id="infoBanner">
    Plots stored <strong>2-Year Government Bond Yields (%)</strong> directly from saved JSON files in <code>2 Year Yield History</code>.
    Every currency is updated automatically in a <strong>hidden browser every 2 hours</strong>, or right away when you click the <strong>refresh icon</strong>: each currency opens in its own tab, saves and closes (up to <strong>15s</strong> each, no Apply click), and uses the <strong>end-of-day closing price</strong> after local market close on weekdays.
  </div>

  <div class="sub-bar">
    <div class="legend-row" id="legendRow"></div>
    <div class="right-status">
      <span class="badge-pill" id="latestPrimaryBadge">--</span>
      <span id="contractMeta">--</span>
    </div>
  </div>

  <div class="chart-wrap">
    <canvas id="yield2yCanvas"></canvas>
  </div>
</div>

<script>
const CFG = __PAYLOAD__;
const CHART_URLS = __CHARTJS_URLS__;

let currentSymbol = CFG.default_symbol;
const RANGE_ORDER = ["all", "52w", "6m"];
let rangeIdx = 0; // "all" (3Y), "52w" (1Y), "6m" (6M)
let visible = {};
(CFG.symbols || []).forEach(sym => {
  visible[sym] = (sym === currentSymbol);
});
let yieldChart = null;

function currentRangeMode() {
  return RANGE_ORDER[rangeIdx] || "all";
}

function loadScript(urls, idx = 0) {
  return new Promise((resolve, reject) => {
    if (window.Chart) return resolve();
    if (idx >= urls.length) return reject(new Error("Chart.js failed to load"));
    const s = document.createElement("script");
    s.src = urls[idx];
    s.onload = () => resolve();
    s.onerror = () => loadScript(urls, idx + 1).then(resolve).catch(reject);
    document.head.appendChild(s);
  });
}

function fmtPct(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "N/A";
  return Number(v).toFixed(2) + "%";
}

function initControls() {
  const lu = document.getElementById("lastUpdateVal");
  const dt = new Date(CFG.loaded_at_ms || Date.now());
  lu.textContent = dt.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit"
  });

  const sel = document.getElementById("symbolSelect");
  const groups = {};
  (CFG.symbols || []).forEach(sym => {
    const info = CFG.by_symbol[sym] || { symbol: sym, name: sym, group: "Markets" };
    const g = info.group || "Markets";
    if (!groups[g]) groups[g] = [];
    groups[g].push(info);
  });

  sel.innerHTML = Object.entries(groups).map(([grp, items]) => {
    const opts = items.map(it =>
      `<option value="${it.symbol}" ${it.symbol === currentSymbol ? "selected" : ""}>${it.symbol} — ${it.name}</option>`
    ).join("");
    return `<optgroup label="${grp}">${opts}</optgroup>`;
  }).join("");

  const legRow = document.getElementById("legendRow");
  legRow.innerHTML = (CFG.symbols || []).map(sym => {
    const info = CFG.by_symbol[sym] || {};
    const color = info.color || "#3b82f6";
    return `<button class="legend-btn" id="leg_${sym}" type="button" onclick="toggleSeries('${sym}')">
      <span class="dot" style="background:${color};"></span>${sym} 2Y
    </button>`;
  }).join("");
}

function syncLegendButtons() {
  (CFG.symbols || []).forEach(sym => {
    const btn = document.getElementById("leg_" + sym);
    if (btn) btn.classList.toggle("off", !visible[sym]);
  });
}

function renderChart() {
  syncLegendButtons();
  const mode = currentRangeMode();
  const symObj = CFG.by_symbol[currentSymbol] || {};
  document.getElementById("latestPrimaryBadge").textContent =
    `${currentSymbol} 2Y: ${fmtPct(symObj.latest_yield)}`;
  document.getElementById("contractMeta").textContent =
    `${symObj.name || currentSymbol} · Latest: ${symObj.latest_date || "N/A"}`;

  if (yieldChart) {
    yieldChart.destroy();
    yieldChart = null;
  }

  const dateSet = new Set();
  const activeSyms = (CFG.symbols || []).filter(sym => visible[sym]);
  activeSyms.forEach(sym => {
    const ser = (CFG.by_symbol[sym] && CFG.by_symbol[sym].series && CFG.by_symbol[sym].series[mode]) || {};
    (ser.full_dates || []).forEach(d => dateSet.add(d));
  });
  const sortedDates = Array.from(dateSet).sort();
  const labels = sortedDates.map(d => {
    const parts = d.split("-");
    if (parts.length === 3) {
      return `${Number(parts[1])}/${Number(parts[2])}/${parts[0].slice(2)}`;
    }
    return d;
  });

  const datasets = activeSyms.map(sym => {
    const info = CFG.by_symbol[sym] || {};
    const ser = (info.series && info.series[mode]) || {};
    const fDates = ser.full_dates || [];
    const fVals = ser.values || [];
    const mapByDate = {};
    fDates.forEach((d, i) => { mapByDate[d] = fVals[i]; });
    const color = info.color || "#3b82f6";
    return {
      label: `${sym} 2Y`,
      data: sortedDates.map(d => (d in mapByDate ? mapByDate[d] : null)),
      borderColor: color,
      backgroundColor: color,
      borderWidth: 2,
      pointRadius: 2,
      pointHoverRadius: 4,
      spanGaps: true,
      tension: 0.1
    };
  });

  const ctx = document.getElementById("yield2yCanvas").getContext("2d");
  yieldChart = new Chart(ctx, {
    type: "line",
    data: {
      labels,
      datasets
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: "#141419",
          titleColor: "#ffffff",
          bodyColor: "#e5e7eb",
          borderColor: "#2f2f3a",
          borderWidth: 1,
          callbacks: {
            title(items) {
              const i = items[0]?.dataIndex ?? 0;
              const fd = sortedDates[i] || labels[i] || "";
              return `${fd}`;
            },
            label(c) {
              const v = c.parsed.y;
              if (v === null || v === undefined) return null;
              return `${c.dataset.label}: ${Number(v).toFixed(2)}%`;
            }
          }
        }
      },
      scales: {
        x: {
          grid: {
            color: "rgba(255, 255, 255, 0.06)"
          },
          ticks: {
            color: "#9ca3af",
            maxTicksLimit: 18,
            maxRotation: 35,
            minRotation: 0,
            font: { size: 10.5 }
          }
        },
        y: {
          grid: {
            color: "rgba(255, 255, 255, 0.08)"
          },
          ticks: {
            color: "#9ca3af",
            callback: v => Number(v).toFixed(2) + "%",
            font: { size: 11 }
          }
        }
      }
    }
  });
}

function toggleSeries(key) {
  const activeCount = Object.values(visible).filter(Boolean).length;
  if (visible[key] && activeCount === 1) return;
  visible[key] = !visible[key];
  renderChart();
}

function onSymbolChange(sym) {
  currentSymbol = sym;
  visible[sym] = true;
  renderChart();
}

function toggleRange() {
  rangeIdx = (rangeIdx + 1) % RANGE_ORDER.length;
  const mode = currentRangeMode();
  const btn = document.getElementById("rangeBtn");
  if (mode === "52w") {
    btn.textContent = "Window: 1Y (52W)";
    btn.classList.add("active");
  } else if (mode === "6m") {
    btn.textContent = "Window: 6M";
    btn.classList.add("active");
  } else {
    btn.textContent = "Window: 3Y";
    btn.classList.remove("active");
  }
  renderChart();
}

function toggleHelp() {
  const banner = document.getElementById("infoBanner");
  const btn = document.getElementById("helpBtn");
  const open = banner.style.display === "block";
  banner.style.display = open ? "none" : "block";
  btn.classList.toggle("active", !open);
}

// ---- refresh icon: press the hidden Streamlit button on the surrounding page ----
function streamlitRefreshButton() {
  try {
    return Array.from(window.parent.document.querySelectorAll("button"))
      .find(b => b.textContent.trim() === "__BUTTON_LABEL__") || null;
  } catch (err) {
    return null;
  }
}

function requestRefresh() {
  const target = streamlitRefreshButton();
  if (!target) {
    alert("Could not reach the refresh control. Reload the page and try again.");
    return;
  }
  document.getElementById("refreshBtn").disabled = true;
  target.click();
}

// hide that button (the CSS above does it on current Streamlit; this covers older versions)
let hideTries = 0;
const hideTimer = setInterval(() => {
  const target = streamlitRefreshButton();
  if (target) (target.closest('[data-testid="stElementContainer"], .element-container') || target).style.display = "none";
  if (target || ++hideTries > 40) clearInterval(hideTimer);
}, 100);

initControls();
loadScript(CHART_URLS).then(renderChart);
</script>
</body>
</html>
"""

    raw_by_ccy, loaded_ts = _load_stored_yields(OUT_DIR)
    payload_json = json.dumps(
        _build_chartjs_payload(raw_by_ccy, loaded_ts),
        allow_nan=False,
    ).replace("</", "<\\/")
    runs = st.session_state.get("yield_runs", 0)               # changes after each refresh so the panel redraws

    components.html(
        yield_panel_html.replace("__PANEL__", PANEL_GREY)
        .replace("__PAYLOAD__", payload_json)
        .replace("__CHARTJS_URLS__", json.dumps(CHARTJS_URLS))
        .replace("__BUTTON_LABEL__", REFRESH_LABEL)
        + f"<!-- {runs} -->",
        height=590,
        scrolling=False,
    )

    try:
        seen_state = STATE_FILE.stat().st_mtime if STATE_FILE.exists() else 0
    except OSError:
        seen_state = 0
    if hasattr(st, "fragment"):                                # redraw by itself when a hidden update has finished
        @st.fragment(run_every=60)
        def _watch_updates():
            try:
                changed = STATE_FILE.stat().st_mtime != seen_state
            except OSError:
                return
            if changed:
                st.rerun(scope="app")
        _watch_updates()

    clicked = st.button(REFRESH_LABEL, key="yield_refresh")    # hidden; pressed by the icon inside the panel

    if clicked:                                                # the spinning icon is the only progress sign
        try:
            results = run_update_in_subprocess(browser="edge")
            failed = {c: t for c, t in results.items() if t.startswith("NOT")}
            notice = ("warning", "Not updated: " + " | ".join(f"{c}: {t[:90]}" for c, t in failed.items())) \
                if failed else None
        except Exception as exc:
            notice = ("error", f"Refresh failed: {str(exc)[-600:]}")
        st.session_state["yield_runs"] = runs + 1
        if notice:                                             # only problems are reported
            st.session_state["yield_notice"] = notice
        st.rerun()                                             # redraw with the new data

    if "yield_notice" in st.session_state:
        kind, text = st.session_state.pop("yield_notice")
        getattr(st, kind)(text)                              # below the panel


# ---------------- CLI & Streamlit entrypoint ----------------
def _parse_args(argv):
    browser = "chromium"
    flags = set()
    codes = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        low = arg.lower()
        if low == "--browser":
            if i + 1 >= len(argv):
                sys.exit("Missing value after --browser. Choose from: chromium, edge, chrome, firefox")
            browser = argv[i + 1].lower()
            i += 2
            continue
        if low.startswith("--browser="):
            browser = arg.split("=", 1)[1].lower()
            i += 1
            continue
        if arg.startswith("--"):
            flags.add(low)
        else:
            codes.append(arg.upper())
        i += 1

    valid_browsers = {"chromium", "edge", "chrome", "firefox"}
    if browser not in valid_browsers:
        sys.exit(f"Unknown browser '{browser}'. Choose from: {', '.join(sorted(valid_browsers))}")
    return codes, flags, browser


def _running_in_streamlit() -> bool:
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        return get_script_run_ctx() is not None
    except Exception:
        return False


def main():
    if _running_in_streamlit():
        render_page()
        return

    codes, flags, browser = _parse_args(sys.argv[1:])
    codes = codes or list(CURRENCIES)
    unknown = [c for c in codes if c not in CURRENCIES]
    if unknown:
        sys.exit(f"Unknown currency: {', '.join(unknown)}. Choose from: {', '.join(CURRENCIES)}")
    headless = "--headless" in flags

    if "--loop" in flags:
        sys.exit("--loop was removed: there is no scheduler now. Use the refresh icon on the page, or --update once.")

    if "--install-startup" in flags:
        install_startup(browser)
        return
    if "--remove-startup" in flags:
        remove_startup()
        return

    if "--auto" in flags:
        print(f"Hidden update every {AUTO_EVERY_SECONDS // 3600} hours [{browser}]. Press Ctrl+C to stop.")
        globals()["AUTO_BROWSER"] = browser
        try:
            auto_update_loop(use_subprocess=False)
        except KeyboardInterrupt:
            print("stopped")
        return

    if "--update" in flags:
        print(f"\n=== all-currency update ({FETCH_WAIT_SECONDS}s each) {datetime.now():%Y-%m-%d %H:%M} [{browser}] ===")
        due = AUTO_EVERY_SECONDS - 120 if "--only-if-due" in flags else 0
        for code, msg in run_all_currency_updates(codes=codes, headless=headless, browser=browser,
                                                  min_age=due).items():
            print(f"  {code}: {msg}")
        return

    results = run(codes, scrape_full, headless, browser)
    print(f"\nFolder: {OUT_DIR}")
    for code, text in results.items():
        print(f"  {code}: {text}")
    failed = [c for c, t in results.items() if t.startswith("NOT")]
    if failed:
        b_flag = f" --browser {browser}" if browser != "chromium" else ""
        print(f"\nRetry with:  python \"{Path(__file__).name}\"{b_flag} {' '.join(failed)}")


if __name__ == "__main__":
    main()