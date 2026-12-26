"""Read-only: AlphaTrend (KivancOzbilgic, TradingView) with default settings 14 / 1 on our data, 2026-12-27.
RSI version and MFI version (tick volume). Always-in long/short and long-only, spread and today's swap charged.
M5: signals with the H1 trend in the v2 bracket (3/4.5 ATR, 8 h), against random entries in the H1 direction."""
import math, sys
from datetime import datetime, timezone
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO))
import numpy as np
from goldlab import demo_knowledge as kb
OUT = REPO / "logs/demo-trader/experiments"; s = sys.argv[1]; low = s.lower(); SP = {"XAUUSD": .2, "NAS100": .9}[s]
f = OUT / f"alphatrend-bars-{low}.npz"
if not f.exists():
    import MetaTrader5 as mt5
    from goldlab.mt5_live import to_utc
    from goldlab.mt5_terminal import demo_path
    if not mt5.initialize(path=demo_path()): raise SystemExit("terminal not reachable")
    d = {}
    for n, tf, c in (("h1", mt5.TIMEFRAME_H1, 60000), ("m5", mt5.TIMEFRAME_M5, 99000)):
        r = None
        for k in (c, 50000, 30000):
            r = mt5.copy_rates_from_pos(s, tf, 1, k)
            if r is not None and len(r): break
        for a, b in (("st", "time"), ("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "tick_volume")): d[f"{n}_{a}"] = r[b].astype(float)
        d[f"{n}_t"] = np.array([to_utc(int(x)) for x in r["time"]], float)
    mt5.shutdown(); np.savez(f, **d)
Z = np.load(f); G = lambda n: [Z[f"{n}_{k}"] for k in ("st", "h", "l", "c", "v")]
def roll(x, n): cs = np.cumsum(np.r_[0, x]); r = np.full(len(x), np.nan); r[n-1:] = cs[n:] - cs[:-n]; return r
def alpha(h, l, c, v, mode, n=14, k=1.0):
    pc = np.r_[c[0], c[:-1]]; tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc))); a = roll(tr, n) / n
    if mode == "RSI":
        d = np.r_[0, np.diff(c)]; u, w = np.zeros(len(c)), np.zeros(len(c))
        for i in range(1, len(c)): u[i] = (u[i-1] * (n-1) + max(d[i], 0)) / n; w[i] = (w[i-1] * (n-1) + max(-d[i], 0)) / n
        up = u >= w
    else:
        tp = (h + l + c) / 3; d = np.r_[0, np.diff(tp)]; up = roll(np.where(d > 0, tp * v, 0), n) >= roll(np.where(d < 0, tp * v, 0), n)
    A = np.zeros(len(c))
    for i in range(n, len(c)):
        x = l[i] - a[i] * k if up[i] else h[i] + a[i] * k
        A[i] = (max(x, A[i-1]) if up[i] else min(x, A[i-1])) if A[i-1] else x
    e = np.zeros(len(c)); x, y = A[2:], A[:-2]; e[3:] = np.where((x[1:] > y[1:]) & (x[:-1] <= y[:-1]), 1, np.where((x[1:] < y[1:]) & (x[:-1] >= y[:-1]), -1, 0)); e[:n+4] = 0
    return e, a
def hold(e):
    p = np.zeros(len(e)); q = 0
    for i, x in enumerate(e): q = x or q; p[i] = q
    return p
st, h, l, c, v = G("h1"); m = st >= datetime(2019, 1, 1, tzinfo=timezone.utc).timestamp(); st, h, l, c, v = (x[m] for x in (st, h, l, c, v))
px = c[-1]; sw = {"XAUUSD": (-.7015 * 365 / px, .2607 * 365 / px), "NAS100": (-7.67 * 365 / px, 1.53 * 365 / px)}[s]; w0 = datetime(2020, 1, 6, tzinfo=timezone.utc).timestamp()
def perf(T, X, p):
    ret = np.r_[0, X[1:] / X[:-1] - 1]; q = np.r_[0, p[:-1]]; dd = np.r_[0, np.diff(T // 86400)]
    net = q * ret - abs(np.diff(np.r_[0, p])) * SP / px / 2 + np.where(q > 0, sw[0], np.where(q < 0, sw[1], 0)) * dd / 365
    k = T >= w0; u, inv = np.unique(T[k] // 86400, return_inverse=True); return u, np.bincount(inv, net[k]), (np.diff(p[k]) != 0).sum()
print(f"\n== {s}  2020-01~  | mode tf rule | trades | ann ret | Sharpe | halves | maxDD | t alpha vs hold"); bh = None
for sec, tf in ((86400, "D1"), (14400, "H4"), (3600, "H1")):
    g = st // sec; a = np.flatnonzero(np.r_[True, g[1:] != g[:-1]]); z = np.r_[a[1:], len(g)] - 1
    T, H, L, C, V = st[a], np.maximum.reduceat(h, a), np.minimum.reduceat(l, a), c[z], np.add.reduceat(v, a)
    tests = [("hold", "long", np.ones(len(C)))] if tf == "D1" else []
    for md in ("RSI", "MFI"): p = hold(alpha(H, L, C, V, md)[0]); tests += [(md, "L/S", p), (md, "long", np.maximum(p, 0))]
    for md, rl, p in tests:
        u, x, n = perf(T, C, p); ann = len(u) / ((u[-1] - u[0]) / 365.25); sh = lambda q: q.mean() / q.std() * math.sqrt(ann)
        if bh is None: bh = dict(zip(u, x))
        y = np.array([bh.get(i, 0) for i in u]); b = np.cov(x, y)[0, 1] / y.var(ddof=1); al = x - b * y; ta = al.mean() / (al.std(ddof=2) / math.sqrt(len(al))) if md != "hold" else float("nan")
        eq = np.cumsum(x); j = len(x) // 2
        print(f"{md:4s} {tf} {rl:4s} | {n:5d} | {x.mean()*ann:+.1%} | {sh(x):+.2f} | {sh(x[:j]):+.2f} {sh(x[j:]):+.2f} | {(np.maximum.accumulate(eq)-eq).max():.0%} | {ta:+.2f}")
st, h, l, c, v = G("m5"); B = [dict(t=int(t), st=int(e), h=a, l=b, c=d) for t, e, a, b, d in zip(Z["m5_t"], st, h, l, c)]; H1 = kb.h1_trend_series(B)
def R(I, D, a): return np.array([kb.bracket(B, int(i), "long" if d > 0 else "short", 3 * a[i], 4.5 * a[i], SP, 96) for i, d in zip(I, D)], float)
def cl(r, I): d = (st[I] // 86400).astype(int); u, inv = np.unique(d, return_inverse=True); mu = r.mean(); return mu, math.sqrt((np.bincount(inv, r - mu) ** 2).sum()) / len(r)
Hs = np.array([1 if x == "상승" else -1 if x == "하락" else 0 for x in H1]); lim = len(c) - 98
print("M5 v2 bracket: | mode | n | avgR | halves | edge vs random H1-direction | t")
for md in ("RSI", "MFI"):
    e, a = alpha(h, l, c, v, md); J = np.arange(700, lim, 23); J = J[(Hs[J] != 0) & (a[J] > 0)]; rb = R(J, Hs[J], a); mb, sb = cl(rb, J)
    I = np.flatnonzero((e != 0) & (e == Hs)); I = I[(I > 700) & (I < lim)]; r = R(I, e[I], a); mu, se = cl(r, I); k = I < len(c) // 2
    print(f"{md} | {len(I)} | {mu:+.3f} | {r[k].mean():+.3f} {r[~k].mean():+.3f} | {mu-mb:+.3f} | {(mu-mb)/math.hypot(se, sb):+.2f}")
