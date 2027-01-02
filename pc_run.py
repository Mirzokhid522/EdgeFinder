"""Started by Windows Task Scheduler without a window.  python pc_run.py releases | midnight"""
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JOBS = {"releases": [["release_check.py"]],
        "market": [["update_now.py"]],                  # yields, sentiment, prices: 10:00, 15:00, 17:00
        "midnight": [["release_check.py", "--now"]]}    # coming release dates

job = sys.argv[1]
python = Path(sys.executable).with_name("python.exe")
python = str(python if python.exists() else sys.executable)
log = ROOT.parent / f"pc_{job}.log"                 # kept outside the repo
if log.exists() and log.stat().st_size > 2_000_000:
    log.unlink()
with log.open("a", encoding="utf-8") as out:
    for args in JOBS[job]:
        if job != "releases":
            out.write(f"--- {datetime.now():%d %b %H:%M} {args[0]}\n")
            out.flush()
        subprocess.run([python, "-u", *args], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
                       env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
