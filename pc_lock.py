"""Lets one PC job at a time use git."""
import atexit
import os
import time
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "pc_git.lock"
held = False


def take():
    global held
    while not held:
        try:
            os.close(os.open(FILE, os.O_CREAT | os.O_EXCL))
            held = True
        except FileExistsError:
            try:
                if time.time() - FILE.stat().st_mtime > 300:      # left behind by a stopped job
                    FILE.unlink()
                    continue
            except OSError:
                continue
            time.sleep(2)


def release():
    global held
    if held:
        FILE.unlink(missing_ok=True)
        held = False


atexit.register(release)
