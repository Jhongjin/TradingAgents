"""Clear a crashed MT5 terminal so the readers and the demo engine can start a fresh one.

Both terminals crash when they scan for access points (about every 6 hours; 0xc0000409,
builds 6230-6414, seen since 2026-12-02). The crashed process stays in the task list for
hours with no server connection, so ``initialize()`` attaches to a corpse: prices freeze and
the engine sees no new bars and no closed trade. Once the corpse is gone the loops open the
terminal again by themselves.

A terminal is ended only when all of these hold, on two checks in a row:
  1. its own journal says "crashlog generated" after this process started,
  2. the process has no established outside connection,
  3. its path is exactly one of the two terminals below.
A terminal that is merely offline or waiting at the login window has no crash line and is
left alone. No MetaTrader5 module is loaded here and nothing about orders is touched.
Stop it from Task Manager. ``--check`` prints what it sees once and ends nothing.
Log: logs/goldlab-mt5-watchdog.log
"""

import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 47818
EVERY = 30
LOG = os.path.join(REPO, "logs", "goldlab-mt5-watchdog.log")
TERMINALS = {
    "real": os.getenv("GOLDLAB_MT5_TERMINAL") or r"C:\Program Files\XM Global MT5\terminal64.exe",
    "demo": os.getenv("GOLDLAB_DEMO_TERMINAL") or r"C:\Program Files\MetaTrader 5\terminal64.exe",
}
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CRASH = re.compile(r"\t(\d\d:\d\d:\d\d)\.\d+\tTerminal\tcrashlog generated")


def log(text):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%m-%d %H:%M:%S')} {text}\n")


def data_folder(exe, root=None):
    root = root or os.path.join(os.environ["APPDATA"], "MetaQuotes", "Terminal")
    want = os.path.normcase(os.path.dirname(exe))
    for name in os.listdir(root):
        origin = os.path.join(root, name, "origin.txt")
        if os.path.exists(origin):
            raw = open(origin, "rb").read()
            text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "ignore")
            if os.path.normcase(text.strip().strip("\ufeff")) == want:
                return os.path.join(root, name)
    return None


def last_crash(folder, now=None):
    """Time of the newest crash line in today's or yesterday's journal."""
    now = now or datetime.now()
    for day in (now, now - timedelta(days=1)):
        path = os.path.join(folder, "logs", day.strftime("%Y%m%d") + ".log")
        if not os.path.exists(path):
            continue
        raw = open(path, "rb").read()
        text = raw.decode("utf-16" if raw[:2] == b"\xff\xfe" else "utf-8", "ignore")
        hits = CRASH.findall(text)
        if hits:
            return datetime.strptime(day.strftime("%Y%m%d ") + max(hits), "%Y%m%d %H:%M:%S")
    return None


def processes():
    """Running terminals: pid, path, start time, count of established outside connections."""
    script = ("$ErrorActionPreference='SilentlyContinue'; @(Get-Process terminal64 | ForEach-Object { $p=$_; "
              "[pscustomobject]@{pid=$p.Id; path=$p.Path; start=$p.StartTime.ToString('yyyyMMddHHmmss')} }) | ConvertTo-Json")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60, creationflags=FLAGS).stdout
    rows = json.loads(out) if out.strip() else []
    rows = rows if isinstance(rows, list) else [rows]
    net = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, errors="ignore", timeout=60, creationflags=FLAGS)
    if net.returncode or "TCP" not in net.stdout:
        raise RuntimeError("netstat failed")         # never read 'could not look' as 'no connection'
    for r in rows:
        r["outside"] = sum(1 for line in net.stdout.splitlines() if is_outside(line, r["pid"]))
        r["start"] = datetime.strptime(r["start"], "%Y%m%d%H%M%S")
    return rows


def is_outside(line, pid):
    p = line.split()
    return len(p) == 5 and p[3] == "ESTABLISHED" and p[4] == str(pid) and not p[2].startswith("127.")


def dead(proc, exe, crash):
    return (os.path.normcase(proc["path"] or "") == os.path.normcase(exe) and crash is not None
            and crash > proc["start"] and proc["outside"] == 0)


def look():
    found = []
    crashes = {}
    for name, exe in TERMINALS.items():
        folder = data_folder(exe)
        crashes[name] = last_crash(folder) if folder else None
    if any(crashes.values()):
        for proc in processes():
            for name, exe in TERMINALS.items():
                if dead(proc, exe, crashes[name]):
                    found.append((name, proc["pid"], crashes[name]))
    return found


def main():
    if "--check" in sys.argv:
        print(json.dumps({"dead": look(), "processes": processes()}, default=str, ensure_ascii=False, indent=1))
        return
    guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        guard.bind(("127.0.0.1", PORT))
    except OSError:
        return                                        # already running
    log("감시 시작")
    before = set()
    while True:
        try:
            now = {(n, pid): crash for n, pid, crash in look()}
            for (name, pid), crash in now.items():
                if (name, pid) in before:
                    r = subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=FLAGS)
                    log(f"{name} MT5(pid {pid}) 정리: {crash:%m-%d %H:%M:%S}에 크래시, 서버 연결 0 · taskkill {r.returncode}")
            before = set(now)
        except Exception as exc:  # noqa: BLE001 - keep watching
            log(f"오류: {exc.__class__.__name__}: {exc}")
        time.sleep(EVERY)


if __name__ == "__main__":
    main()
