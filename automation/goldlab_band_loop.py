"""Keep the fixed-rule NAS100 trader running (goldlab/band_trader.py): DEMO account only, no AI.

One copy only (a localhost port). Started by goldlab_demo_trader_loop.py, so it comes back after a
reboot without its own startup entry. Restarts the engine when it ends or its heartbeat is 5 minutes
old. To stop it for good, create logs/band-trader-nas100/STOP (close any open trade by hand first).
"""

import os
import socket
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(REPO, "logs", "band-trader-nas100")
BEAT = os.path.join(DIR, "engine.beat")
STOP = os.path.join(DIR, "STOP")
STALE = 300

guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    guard.bind(("127.0.0.1", 47991))
except OSError:
    sys.exit(0)                      # already running

os.makedirs(DIR, exist_ok=True)
exe = os.path.join(REPO, ".codex-test-venv", "Scripts", "pythonw.exe")
code = ("import sys; sys.path.insert(0, r'%s'); from dotenv import load_dotenv; load_dotenv(r'%s'); "
        "from goldlab import band_trader as b; raise SystemExit(b.main(['run', '--heartbeat', r'%s']))") % (REPO, os.path.join(REPO, ".env"), BEAT)
while not os.path.exists(STOP):
    started = time.time()
    with open(os.path.join(DIR, "process.log"), "a", encoding="utf-8") as out:
        proc = subprocess.Popen([exe, "-c", code], cwd=REPO, stdout=out, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        while proc.poll() is None:
            time.sleep(10)
            beat = os.path.getmtime(BEAT) if os.path.exists(BEAT) else 0
            if os.path.exists(STOP) or (time.time() - started > STALE and time.time() - beat > STALE):
                # the venv launcher starts a second process that does the work: end both
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                proc.wait()
    time.sleep(15)
