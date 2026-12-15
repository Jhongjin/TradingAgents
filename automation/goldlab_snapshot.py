"""Every 5 minutes: store the MT5 account's balance, equity and open positions for the chart's "내 패턴" light.

Run every 5 minutes by goldlab_snapshot_loop.py (started at logon from the Startup folder;
registering a scheduled task needs an administrator prompt on this machine). Uses pythonw,
so there is no console window; all output goes to logs/goldlab-snapshot.log. Does nothing
when no MT5 terminal is running. Reads only; no order function is used.
"""

import os
import runpy
import sys
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(REPO, "logs", "goldlab-snapshot.log")
os.makedirs(os.path.dirname(LOG), exist_ok=True)
# keep the log small: start over past 1 MB
if os.path.exists(LOG) and os.path.getsize(LOG) > 1_000_000:
    os.replace(LOG, LOG + ".old")
log = open(LOG, "a", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr = log
os.environ.setdefault("GOLDLAB_CACHE_DIR", r"D:\Codex\goldlab-store")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("COLUMNS", "200")
print(f"--- {datetime.now().isoformat(timespec='seconds')}")
sys.argv = [os.path.join(REPO, "automation", "goldlab_run.py"), "journal", "snapshot-mt5", "--db", "--if-running"]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit:
    pass
except Exception as exc:  # logged; the next run tries again
    print(f"실패: {exc.__class__.__name__}: {exc}")
