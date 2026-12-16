"""Keep the MT5 live-price reader running, for the chart's newest candle (every 3 seconds).

Started at logon by a shortcut in the user's Startup folder ("AgentTrust goldlab live.lnk",
target pythonw.exe, so there is no console window), like goldlab_snapshot_loop.py.

One copy only: the loop holds a localhost port; a second copy exits at once.
The reader (``journal live-mt5``) runs as its own process and touches a heartbeat file
after every read. A reader that stops touching it for 45 seconds is frozen (the MT5
terminal's connection hangs now and then) and is killed and started again. While the
terminal is off the reader exits at once and the loop tries again a minute later.
Reads only; no order function is used. Stop it from Task Manager (pythonw.exe) or by
deleting the shortcut. Output goes to logs/goldlab-live.log.
"""

import os
import socket
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 47816
STALE = 45
LOG = os.path.join(REPO, "logs", "goldlab-live.log")
BEAT = os.path.join(REPO, "logs", "goldlab-live.beat")

guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    guard.bind(("127.0.0.1", PORT))
except OSError:
    sys.exit(0)                      # already running

os.makedirs(os.path.dirname(LOG), exist_ok=True)
exe = os.path.join(REPO, ".codex-test-venv", "Scripts", "pythonw.exe")
runner = os.path.join(REPO, "automation", "goldlab_run.py")
flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
env = dict(os.environ)
env.setdefault("GOLDLAB_CACHE_DIR", r"D:\Codex\goldlab-store")
env.setdefault("PYTHONIOENCODING", "utf-8")
env.setdefault("COLUMNS", "200")


def beat_age() -> float:
    try:
        return time.time() - os.path.getmtime(BEAT)
    except OSError:
        return float("inf")


while True:
    if os.path.exists(LOG) and os.path.getsize(LOG) > 1_000_000:
        os.replace(LOG, LOG + ".old")
    started = time.time()
    try:
        with open(LOG, "a", encoding="utf-8") as log:
            log.write(f"--- start {time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
            log.flush()
            proc = subprocess.Popen([exe, runner, "journal", "live-mt5", "--db", "--heartbeat", BEAT],
                                    cwd=REPO, env=env, stdout=log, stderr=log, creationflags=flags)
            while proc.poll() is None:
                time.sleep(5)
                if time.time() - started > STALE and beat_age() > STALE:
                    log.write(f"--- frozen, restarting {time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
                    log.flush()
                    proc.kill()
                    proc.wait(timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass
    time.sleep(60 if time.time() - started < 120 else 5)
