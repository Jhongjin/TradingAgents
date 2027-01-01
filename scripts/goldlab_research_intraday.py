"""Read-only, 2027-01-01 research round. Parameters are the published ones, fixed before looking at our data.
1) gold by New York hour (Copenhagen thesis 2019: up 11:00-02:00, down 02:00-11:00), H1 bars. Charge: 0.2 spread a day, plus swap when 17:00 is crossed.
2) index intraday momentum (Zarattini, Aziz, Barbon 2024): noise band = 14-day mean move from the open at that time of day, checked each
   half hour from 10:00 to 15:30, exit at the band or session VWAP, flat at 16:00. Fill at the next bar's open. Cost per side shown.
Server time is New York + 7 h (the server day ends at 17:00 New York)."""
import math, sys
from pathlib import Path
import numpy as np
import MetaTrader5 as mt5
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO)); OUT = REPO / "logs/demo-trader/experiments"
yr = lambda d: (d.astype("datetime64[D]").astype("datetime64[Y]").astype(int) + 1970)
def line(r, d, per=252):
    r = np.asarray(r, float); t = r.mean() / r.std(ddof=1) * math.sqrt(len(r)); e = np.cumprod(1 + r); j = len(r) // 2; sh = lambda x: x.mean() / x.std() * math.sqrt(per)
    Y = yr(d); ys = " ".join(f"{y % 100:02d}:{r[Y == y].sum():+.0%}" for y in np.unique(Y))
    return f"n={len(r)} ann {r.mean()*per:+.1%} Sharpe {sh(r):+.2f} ({sh(r[:j]):+.2f}/{sh(r[j:]):+.2f}) t {t:+.2f} maxDD {(1-e/np.maximum.accumulate(e)).max():.0%} | {ys}"
Z = np.load(OUT / "alphatrend-bars-xauusd.npz"); st, o, c = (Z[f"h1_{k}"] for k in ("st", "o", "c")); ny = st - 7 * 3600; hr = (ny % 86400 // 3600).astype(int)
k = ny > 1546300800; r = c / o - 1
print("gold by NY hour since 2019, bp per hour (t):", " ".join(f"{x:02d}:{r[k & (hr == x)].mean()*1e4:+.1f}({r[k & (hr == x)].mean()/r[k & (hr == x)].std()*math.sqrt((k & (hr == x)).sum()):+.1f})" for x in range(24) if (k & (hr == x)).sum() > 200))
def window(a, b, side, swap):      # sum of hourly moves from a:00 to b:00 NY, grouped by the day it starts
    m = k & (((hr >= a) & (hr < b)) if a < b else ((hr >= a) | (hr < b))); day = ((ny - a * 3600) // 86400).astype(int)[m]; u, inv = np.unique(day, return_inverse=True)
    x = side * np.bincount(inv, r[m]); return x - .2 / 2600 - swap / 365 * 7 / 5, u
for nm, a in (("long 11->02 no costs of swap", (11, 2, 1, 0)), ("long 11->02 with swap 7.3%", (11, 2, 1, .073)), ("long 18->02 (no rollover)", (18, 2, 1, 0)), ("short 02->11", (2, 11, -1, 0)), ("long all day, swap", (18, 17, 1, .073))):
    x, u = window(*a); print("gold", nm, "|", line(x, u.astype("datetime64[D]")))
f = OUT / "intraday-m30.npz"
if not f.exists():
    from goldlab.mt5_terminal import demo_path
    if not mt5.initialize(path=demo_path()): raise SystemExit("terminal not reachable")
    d = {}
    for s in ("NAS100", "US30", "SPX500"):
        q = mt5.copy_rates_from_pos(s, mt5.TIMEFRAME_M30, 1, 80000)
        if q is not None:
            for x in ("time", "open", "high", "low", "close", "tick_volume"): d[f"{s}_{x}"] = q[x].astype(float)
    mt5.shutdown(); np.savez(OUT / "intraday-m30-us.npz", **d); f = OUT / "intraday-m30-us.npz"
Z = np.load(f)
for s in ("NAS100", "US30", "SPX500"):
    if f"{s}_time" not in Z: print("no", s); continue
    st, o, h, l, c, v = (Z[f"{s}_{x}"] for x in ("time", "open", "high", "low", "close", "tick_volume")); ny = st - 7 * 3600; mn = (ny % 86400 // 60).astype(int); dy = (ny // 86400).astype(int)
    vb = {x: v[mn == x].mean() for x in (510, 540, 570, 600)}
    m = (mn >= 570) & (mn < 960); D = {}
    for i in np.flatnonzero(m): D.setdefault(dy[i], []).append(i)
    days = [d for d in sorted(D) if len(D[d]) == 13]; A = np.array([D[d] for d in days]); O, H, L, C, V = o[A], h[A], l[A], c[A], v[A]
    mv = abs(C / O[:, :1] - 1); tp = (H + L + C) / 3; vw = np.cumsum(tp * V, 1) / np.cumsum(V, 1); dd = np.array(days, "datetime64[D]")
    print(f"-- {s}: {len(days)} full sessions from {dd[0]}, tick volume at 08:30/09:00/09:30/10:00 NY", [int(x) for x in vb.values()])
    for cost in (.00005, .0001):
        R = {1: [], -1: [], 0: []}; N = {1: 0, -1: 0}
        for q in range(14, len(days)):
            sg = mv[q-14:q].mean(0); hi, lo = max(O[q, 0], C[q-1, -1]), min(O[q, 0], C[q-1, -1]); pos = 0; en = 0.0; g = {1: 0.0, -1: 0.0}
            for j in range(12):
                ub, lb, x = hi * (1 + sg[j]), lo * (1 - sg[j]), C[q, j]; nx = O[q, j+1]
                want = 1 if x > max(ub, vw[q, j]) else -1 if x < min(lb, vw[q, j]) else 0
                if pos and want != pos: g[pos] += pos * (nx / en - 1) - 2 * cost; pos = 0
                if want and not pos: pos, en = want, nx; N[want] += 1
            if pos: g[pos] += pos * (C[q, -1] / en - 1) - 2 * cost
            R[1].append(g[1]); R[-1].append(g[-1]); R[0].append(g[1] + g[-1])
        for sd, nm in ((0, "both"), (1, "long"), (-1, "short")): print(f"{s} cost {cost:.3%}/side {nm:5s} trades {N.get(sd, sum(N.values()))} | {line(R[sd], dd[14:])}")
