"""Run inside your project folder: reads every .py file and writes requirements.txt."""
import ast
import re
import shutil
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKIP = {".venv", "venv", "env", ".git", "__pycache__", "site-packages", "node_modules"}
# import names that differ from the package name on PyPI
NAMES = {"PIL": "pillow", "bs4": "beautifulsoup4", "yaml": "PyYAML", "sklearn": "scikit-learn", "cv2": "opencv-python-headless",
         "dotenv": "python-dotenv", "dateutil": "python-dateutil", "docx": "python-docx", "fitz": "PyMuPDF", "psycopg2": "psycopg2-binary",
         "fredapi": "fredapi", "googleapiclient": "google-api-python-client", "st_aggrid": "streamlit-aggrid"}
WINDOWS_ONLY = {"MetaTrader5", "pywin32", "win32com", "win32api", "pythoncom"}


def key(name):
    return re.sub(r"[-_.]+", "-", name).lower()


files = [p for p in ROOT.rglob("*.py") if not SKIP & set(p.relative_to(ROOT).parts) and p.name != Path(__file__).name]
local = {p.stem for p in files} | {part for p in files for part in p.relative_to(ROOT).parts[:-1]}
imports, unread = set(), []
for path in files:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
    except SyntaxError:
        unread.append(path.name)
        continue
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            imports.add(node.module.split(".")[0])

installed = metadata.packages_distributions()
found, guessed = {}, []
for name in sorted(imports - set(sys.stdlib_module_names) - local):
    package = NAMES.get(name) or (installed.get(name) or [None])[0]
    if package is None:
        package = name
        guessed.append(name)
    found[key(package)] = package
found["streamlit"] = "streamlit==1.69.0"

target = ROOT / "requirements.txt"
lines = []
if target.exists():
    shutil.copy(target, ROOT / "requirements.old.txt")
    lines = [l.strip() for l in target.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
# your existing lines are kept; only streamlit's version is set
lines = [found["streamlit"] if key(re.split(r"[<>=!~\[; ]", l)[0]) == "streamlit" else l for l in lines]
have = {key(re.split(r"[<>=!~\[; ]", l)[0]) for l in lines}
lines += [found[k] for k in sorted(found) if k not in have]
target.write_text("\n".join(lines) + "\n", encoding="utf-8")

print(f"Read {len(files)} files. requirements.txt now contains:\n")
print("\n".join(lines))
if guessed:
    print("\nCHECK these names (not installed on this computer):", ", ".join(guessed))
if imports & WINDOWS_ONLY:
    print("\nWARNING: these only work on Windows and will fail on Render:", ", ".join(sorted(imports & WINDOWS_ONLY)))
if unread:
    print("\nCould not read:", ", ".join(unread))
input("\nPress Enter to close.")