"""Keep the AI demo trader running (goldlab/demo_trader.py): DEMO account only, orders gated in code.

One copy only (a localhost port). One engine process per symbol (GOLDLAB_DEMO_SYMBOLS,
default XAUUSD,NAS100). Each keeps its trades and wiki in its own folder (gold stays in
logs/demo-trader, others in logs/demo-trader-<symbol>) and all share one cost ledger, so the
daily model caps cover the whole demo trader. Each engine touches its own heartbeat file every
pass; with no beat for 5 minutes that engine is restarted. Stop it from Task Manager
(pythonw.exe running this file).
"""

import os
import socket
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 47819
STALE = 300
LOGS = os.path.join(REPO, "logs")

guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    guard.bind(("127.0.0.1", PORT))
except OSError:
    sys.exit(0)                      # already running


def read_symbols():
    env_file = os.path.join(REPO, ".env")
    value = os.environ.get("GOLDLAB_DEMO_SYMBOLS")
    if value is None and os.path.exists(env_file):
        for line in open(env_file, encoding="utf-8", errors="ignore"):
            if line.strip().startswith("GOLDLAB_DEMO_SYMBOLS="):
                value = line.split("=", 1)[1].strip().strip('"')
    return [s.strip() for s in (value or "XAUUSD,NAS100").split(",") if s.strip()]


def files(symbol):
    tag = "" if symbol == "XAUUSD" else "-" + symbol.lower()
    return {"dir": os.path.join(LOGS, "demo-trader" + tag), "log": os.path.join(LOGS, "goldlab-demo-trader%s.log" % tag),
            "beat": os.path.join(LOGS, "goldlab-demo-trader%s.beat" % tag)}


os.makedirs(LOGS, exist_ok=True)
exe = os.path.join(REPO, ".codex-test-venv", "Scripts", "pythonw.exe")
flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
COSTS = os.path.join(LOGS, "demo-trader", "costs.jsonl")


def start(symbol):
    f = files(symbol)
    if os.path.exists(f["log"]) and os.path.getsize(f["log"]) > 1_000_000:
        os.replace(f["log"], f["log"] + ".old")
    code = ("import sys; sys.path.insert(0, r'%s'); from dotenv import load_dotenv; load_dotenv(r'%s'); "
            "from goldlab import demo_trader as d; raise SystemExit(d.main(['run', '--heartbeat', r'%s']))") % (REPO, os.path.join(REPO, ".env"), f["beat"])
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.update(GOLDLAB_DEMO_SYMBOL=symbol, GOLDLAB_DEMO_DIR=f["dir"], GOLDLAB_DEMO_COSTS=COSTS)
    out = open(f["log"], "a", encoding="utf-8")
    proc = subprocess.Popen([exe, "-c", code], cwd=REPO, stdout=out, stderr=subprocess.STDOUT, creationflags=flags, env=env)
    return {"proc": proc, "out": out, "started": time.time(), "beat": f["beat"]}


def beat_age(path):
    try:
        return time.time() - os.path.getmtime(path)
    except OSError:
        return float("inf")


# the fixed-rule NAS100 trader has its own supervisor (one copy only, by its own port)
subprocess.Popen([exe, os.path.join(REPO, "automation", "goldlab_band_loop.py")], cwd=REPO, creationflags=flags)

running = {}
while True:
    for symbol in read_symbols():
        c = running.get(symbol)
        if c is not None and c["proc"].poll() is None:
            if time.time() - c["started"] > STALE and beat_age(c["beat"]) > STALE:
                c["proc"].kill()
            continue
        if c is not None:
            c["out"].close()
            if time.time() - c.get("ended", time.time()) < 15:
                c.setdefault("ended", time.time())
                continue
        running[symbol] = start(symbol)
        time.sleep(3)                # two engines attaching to the terminal at the same moment
    time.sleep(30)
