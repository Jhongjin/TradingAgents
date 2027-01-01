"""Read-only: try to break the NAS100 intraday momentum result of goldlab_research_intraday.py (2027-01-01).
Random directions, later fills, other parameters (for robustness only, never to pick one), higher costs, best days removed,
and what it would have meant in dollars at 0.10 lot. Also: is gold's 18:00 New York hour only the wide spread at the reopening?"""
import math, sys
from pathlib import Path
import numpy as np
REPO = Path(__file__).resolve().parents[1]; OUT = REPO / "logs/demo-trader/experiments"
f = OUT / "intraday-m30.npz"; Z = np.load(f if f.exists() else OUT / "intraday-m30-us.npz")
st, o, h, l, c, v = (Z[f"NAS100_{x}"] for x in ("time", "open", "high", "low", "close", "tick_volume")); ny = st - 7 * 3600; mn = (ny % 86400 // 60).astype(int); dy = (ny // 86400).astype(int)
D = {}
for i in np.flatnonzero((mn >= 570) & (mn < 960)): D.setdefault(dy[i], []).append(i)
days = [d for d in sorted(D) if len(D[d]) == 13]; A = np.array([D[d] for d in days]); O, H, L, C, V = o[A], h[A], l[A], c[A], v[A]
mv = abs(C / O[:, :1] - 1); vw = np.cumsum((H + L + C) / 3 * V, 1) / np.cumsum(V, 1); dd = np.array(days, "datetime64[D]"); Y = dd.astype("datetime64[Y]").astype(int) + 1970
def trades(n=14, k=1.0, lag=1, vwap=True, start=21):
    out = []                                   # day, side, entry, exit, entry bar, exit bar
    for q in range(start, len(days)):
        sg = k * mv[q-n:q].mean(0); hi, lo = max(O[q, 0], C[q-1, -1]), min(O[q, 0], C[q-1, -1]); pos = 0; en = eb = 0
        for j in range(13 - lag):
            x = C[q, j]; ub, lb = hi * (1 + sg[j]), lo * (1 - sg[j]); w = vw[q, j] if vwap else x
            want = 1 if x > ub and x >= w else -1 if x < lb and x <= w else 0
            if pos and want != pos: out.append((q, pos, en, O[q, j+lag], eb, j+lag)); pos = 0
            if want and not pos: pos, en, eb = want, O[q, j+lag], j + lag
        if pos: out.append((q, pos, en, C[q, -1], eb, 13))
    return np.array(out)
def daily(T, cost, side=None): return np.bincount(T[:, 0].astype(int), (T[:, 1] if side is None else side) * (T[:, 3] / T[:, 2] - 1) - 2 * cost, len(days))[21:]
def say(nm, r): j = len(r) // 2; s = lambda x: x.mean() / x.std() * 252 ** .5; e = np.cumsum(r); print(f"{nm:34s} ann {r.mean()*252:+.1%} Sharpe {s(r):+.2f} ({s(r[:j]):+.2f}/{s(r[j:]):+.2f}) t {r.mean()/r.std()*len(r)**.5:+.2f} maxDD {(np.maximum.accumulate(e)-e).max():.0%}")
T = trades(); B = daily(T, .00005); g = T[:, 1] * (T[:, 3] / T[:, 2] - 1)
say("published rule, 0.005%/side", B); print(f"  {len(T)} trades, {len(T)/len(B):.2f} a day, win {(g > .0001).mean():.0%}, avg trade {g.mean()*1e4:+.1f} bp before costs, avg win/loss {g[g>0].mean()*1e4:+.0f}/{g[g<0].mean()*1e4:+.0f} bp")
rng = np.random.default_rng(3); M = np.array([daily(T, .00005, rng.choice([-1, 1], len(T))).mean() for _ in range(2000)]) * 252
print(f"  random direction at the same times: mean {M.mean():+.1%}, 99th pct {np.percentile(M, 99):+.1%}, beaten by {(M >= B.mean()*252).mean():.2%}")
U = T[:, 3] / T[:, 2] - 1; print(f"  market drift while long {U[T[:,1]>0].mean()*1e4:+.1f} bp, while short {U[T[:,1]<0].mean()*1e4:+.1f} bp, same hours all days {np.mean(C[21:, -1]/O[21:, 1]-1)*1e4:+.1f} bp")
for x in (.0001, .0002, .0003): say(f"cost {x:.2%}/side", daily(T, x))
say("fill 30 min later", daily(trades(lag=2), .00005)); say("no VWAP exit", daily(trades(vwap=False), .00005))
for n in (7, 21): say(f"lookback {n}", daily(trades(n=n), .00005))
for k in (.5, .75, 1.25, 1.5): say(f"band x{k}", daily(trades(k=k), .00005))
s = np.sort(B)[::-1]; print(f"  ann without best 10 days {(B.sum()-s[:10].sum())/len(B)*252:+.1%}, without best 20 {(B.sum()-s[:20].sum())/len(B)*252:+.1%}")
b = rng.integers(0, len(B) // 20, (2000, len(B) // 20)); W = B[:len(B) // 20 * 20].reshape(-1, 20).sum(1); m = W[b].mean(1) * 252 / 20; print(f"  block bootstrap 95% ann {np.percentile(m, 2.5):+.1%} .. {np.percentile(m, 97.5):+.1%}")
last = Y[21:] >= 2025; usd = B * C[21:, -1] * .1; q = np.cumsum(usd[last]); print(f"  0.10 lot since 2025: ${usd[last].sum():+.0f} over {last.sum()} days, worst drop ${(np.maximum.accumulate(q)-q).max():.0f}, worst day ${usd[last].min():.0f}; last 120 days ${usd[-120:].sum():+.0f}")
# the week around US clock changes: the server should follow New York, so 09:30 must stay the busiest jump
mo = dd.astype("datetime64[M]").astype(int) % 12 + 1; r0 = V[:, 0] / V[:, 1]; print("  09:30/10:00 volume ratio by month", " ".join(f"{i}:{np.median(r0[mo == i]):.2f}" for i in range(1, 13)))
import MetaTrader5 as mt5
sys.path.insert(0, str(REPO))
from goldlab.mt5_terminal import demo_path
if mt5.initialize(path=demo_path()):
    i = mt5.symbol_info("XAUUSD"); r = mt5.copy_rates_from_pos("XAUUSD", mt5.TIMEFRAME_M5, 1, 60000); mt5.shutdown()
    if r is not None:
        k = (r["time"] - 7 * 3600) % 86400 // 60; print("gold recorded spread by NY time", {f"{x//60}:{x%60:02d}": round(float(np.median(r["spread"][k == x])) * i.point, 2) for x in (1080, 1085, 1095, 1110, 1140, 600)})
        oo = r["open"]; cc = r["close"]; print("gold 18:00 hour by 5-min bar, bp", " ".join(f"{x-1080}:{np.mean(cc[k == x]/oo[k == x]-1)*1e4:+.2f}" for x in range(1080, 1140, 5)))
