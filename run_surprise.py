"""Started by Windows Task Scheduler at 01:00, without a window."""
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
python = Path(sys.executable).with_name("python.exe")
with (ROOT.parent / "pc_surprise.log").open("a", encoding="utf-8") as out:
    out.write(f"--- {datetime.now():%d %b %H:%M}\n")
    out.flush()
    subprocess.run([str(python if python.exists() else sys.executable), "-u", "surprise_update.py"], cwd=ROOT,
                   stdout=out, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
