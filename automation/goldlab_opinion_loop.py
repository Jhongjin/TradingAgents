"""Keep the "의견 받기" worker running: it answers the chart's plan reviews (paid model calls, capped per day).

Started at logon by a shortcut in the user's Startup folder ("AgentTrust goldlab opinion.lnk",
target pythonw.exe, no console window), like goldlab_live_loop.py.

One copy only (a localhost port). The worker touches a heartbeat file after every pass; a
pass can take a few minutes while the models answer, so it is restarted only after 15
minutes of silence. Output goes to logs/goldlab-opinion.log. No order function is used.
Stop it from Task Manager (pythonw.exe) or by deleting the shortcut.
"""

import os
import socket
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 47817
STALE = 900
LOG = os.path.join(REPO, "logs", "goldlab-opinion.log")
BEAT = os.path.join(REPO, "logs", "goldlab-opinion.beat")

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
            proc = subprocess.Popen([exe, runner, "journal", "opinion-worker", "--db", "--heartbeat", BEAT],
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
