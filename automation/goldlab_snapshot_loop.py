"""Every 5 minutes, run goldlab_snapshot.py (MT5 balance, equity, open positions for the "내 패턴" light).

Started at logon by a shortcut in the user's Startup folder ("AgentTrust goldlab snapshot.lnk",
target pythonw.exe, so there is no console window). Registering a Windows scheduled task needs
an administrator prompt on this machine, which is why this loop exists instead.

One copy only: the loop holds a localhost port; a second copy exits at once.
Each run is its own process with a 4-minute limit, so a frozen MT5 terminal cannot stop the loop.
Reads only; no order function is used. Stop it from Task Manager (pythonw.exe) or by deleting the shortcut.
"""

import os
import socket
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 47815
EVERY = 300

guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    guard.bind(("127.0.0.1", PORT))
except OSError:
    sys.exit(0)                      # already running

exe = os.path.join(REPO, ".codex-test-venv", "Scripts", "pythonw.exe")
script = os.path.join(REPO, "automation", "goldlab_snapshot.py")
flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
while True:
    started = time.monotonic()
    try:
        subprocess.run([exe, script], cwd=REPO, timeout=240, creationflags=flags)
    except subprocess.TimeoutExpired:
        pass
    except OSError:
        pass
    time.sleep(max(5.0, EVERY - (time.monotonic() - started)))
