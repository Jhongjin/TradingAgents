"""Keep the AI demo trader running (goldlab/demo_trader.py): DEMO account only, orders gated in code.

One copy only (a localhost port). The engine touches a heartbeat file every pass; with no
beat for 5 minutes the engine is restarted. Output goes to logs/demo-trader/engine.log and
logs/goldlab-demo-trader.log. Stop it from Task Manager (pythonw.exe running this file).
"""

import os
import socket
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 47819
STALE = 300
LOG = os.path.join(REPO, "logs", "goldlab-demo-trader.log")
BEAT = os.path.join(REPO, "logs", "goldlab-demo-trader.beat")

guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    guard.bind(("127.0.0.1", PORT))
except OSError:
    sys.exit(0)                      # already running

os.makedirs(os.path.dirname(LOG), exist_ok=True)
exe = os.path.join(REPO, ".codex-test-venv", "Scripts", "pythonw.exe")
code = ("import sys; sys.path.insert(0, r'%s'); from dotenv import load_dotenv; load_dotenv(r'%s'); "
        "from goldlab import demo_trader as d; raise SystemExit(d.main(['run', '--heartbeat', r'%s']))") % (REPO, os.path.join(REPO, ".env"), BEAT)
flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
env = dict(os.environ)
env.setdefault("PYTHONIOENCODING", "utf-8")


def beat_age() -> float:
    try:
        return time.time() - os.path.getmtime(BEAT)
    except OSError:
        return float("inf")


while True:
    if os.path.exists(LOG) and os.path.getsize(LOG) > 1_000_000:
        os.replace(LOG, LOG + ".old")
    started = time.time()
    with open(LOG, "a", encoding="utf-8") as out:
        proc = subprocess.Popen([exe, "-c", code], cwd=REPO, stdout=out, stderr=subprocess.STDOUT, creationflags=flags, env=env)
        while proc.poll() is None:
            time.sleep(30)
            if time.time() - started > STALE and beat_age() > STALE:
                proc.kill()
                break
    time.sleep(15)
