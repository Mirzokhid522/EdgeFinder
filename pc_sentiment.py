"""Fetches FXBankForecast and Myfxbook retail sentiment on the PC for the app."""
import ast
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PAGES = ROOT / "pages"
CACHE_FILE = PAGES / "retail_sentiment_cache.json"
PAGE_FILE = Path(r"C:\Users\Hp\Downloads\ANV Dashboard\pages\47_Retail_Position.py")


class _StripStreamlitUI(ast.NodeTransformer):
    def visit_Expr(self, node):
        val = node.value
        if isinstance(val, ast.Call):
            if isinstance(val.func, ast.Attribute) and isinstance(val.func.value, ast.Name):
                if val.func.value.id == "st" and val.func.attr in {"set_page_config", "markdown"}:
                    return None
            if isinstance(val.func, ast.Name) and val.func.id == "init_db":
                return None
        return node


def _load_page_module():
    src = PAGE_FILE.read_text(encoding="utf-8")
    marker = "# ----------------------------------------------------------------------------\n# Page Load & Rendering"
    if marker in src:
        src = src.split(marker, 1)[0]

    tree = ast.parse(src, filename=str(PAGE_FILE))
    tree = _StripStreamlitUI().visit(tree)
    ast.fix_missing_locations(tree)

    mod_name = "_retail_sentiment_lib"
    mod = type(sys)(mod_name)
    mod.__file__ = str(PAGE_FILE)

    class _StShim:
        @staticmethod
        def cache_resource(fn):
            return fn

    mod.__dict__["st"] = _StShim()
    exec(compile(tree, str(PAGE_FILE), "exec"), mod.__dict__)
    sys.modules[mod_name] = mod
    return mod


def run(sources=("FXBankForecast", "Myfxbook")):
    mod = _load_page_module()
    mod.init_db()

    cache = {}
    if CACHE_FILE.exists():
        try:
            cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    now = time.time()
    saved_any = False
    for src_name in sources:
        cfg = mod.SOURCES.get(src_name)
        if not cfg:
            continue
        res = cfg["scraper"]()
        items = res.get("items") or []
        if res.get("status") == "Success" and items:
            entry = {
                "status": "Success",
                "method": res.get("method", "PC"),
                "source_name": src_name,
                "source_url": cfg["url_label"],
                "loaded_at": now,
                "stale": False,
                "items": items,
            }
            cache[src_name] = entry
            mod._cache_save(cfg["cache_key"], entry)
            mod.save_retail_snapshot(items, src_name)
            saved_any = True
            print(f"{src_name}: {len(items)} symbols ({entry['method']})")
        else:
            print(f"{src_name}: failed - {res.get('message') or res.get('status')}")

    if saved_any:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    return saved_any


if __name__ == "__main__":
    sys.exit(0 if run() else 1)