"""Read-only: replay logic v2's no-AI control over the cached year of M5 with the engine's own functions."""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO))
import numpy as np
from goldlab import demo_knowledge as kb, demo_trader as dt
s = sys.argv[1]; OUT = REPO / "logs/demo-trader/experiments"
L = lambda n: [dict(t=int(t), st=int(e), o=float(o), h=float(h), l=float(l), c=float(c)) for t, e, o, h, l, c in zip(*(np.load(OUT / f"review-{n}-{s.lower()}.npz")[k] for k in ("t", "st", "o", "h", "l", "c")))]
b, h1 = L("m5"), L("h1"); S = kb.series(b); H = kb.h1_trend_series(b); sp = {"XAUUSD": .2, "NAS100": .9}[s]
hs = np.array([x["st"] for x in h1]); bad = n = 0
for i in range(5000, len(b), 401):
    k = int(np.searchsorted(hs, b[i]["st"], "right")); c = [x["c"] for x in dt.h1_before(h1[max(0, k - 300):k], b[i]["st"])]
    n += 1; bad += ("상승" if dt.ema(c, 20)[-1] > dt.ema(c, 50)[-1] else "하락") != H[i]
rows = []
for i in range(700, len(b) - 97):
    side = kb.signal_side(kb.triggers_at(b, S, i))
    if not side or H[i] != ("상승" if side == "long" else "하락"): continue
    a = S["atr"][i]; r, j = kb.bracket_exit(b, i, side, 3 * a, 4.5 * a, sp, 96)
    rows.append({"st": b[i]["st"], "day": (datetime.fromtimestamp(b[i]["t"] + 300, timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d"), "v2_side": side, "v2_r": r, "v2_exit_st": b[j]["st"]})
C = kb.control_run(rows, max_trades=12, max_losses=6); f = lambda x: kb._r_line([q["v2_r"] for q in x])
m = b[len(b) // 2]["st"]; days = len({x["st"] // 86400 for x in b})
print(s, "H1 trend mismatches", bad, "/", n, "| signals", f(rows), "| control", f(C), "| halves", f([x for x in C if x["st"] < m])["avg_r"], f([x for x in C if x["st"] >= m])["avg_r"], "| per trading day", round(len(C) / days, 2))
