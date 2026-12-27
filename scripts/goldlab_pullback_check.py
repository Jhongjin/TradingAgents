"""Read-only: Martin Luk's pullback rules (TraderLion interview, 2026-01-31) on our cached bars, 2026-12-27. No terminal, no orders.
A) H1 bars from 2019: daily EMA9>21>50 trend, today's low touched daily EMA9/21, buy the break of the previous H1 high,
   stop = low of day (skip if wider than half the 20-day range), sell 15% at 3R and at 5R, rest at the first daily close under EMA9.
   Control = same trend, same break, same stop and exits, but no touch. One position at a time per side. Spread and swap charged.
   Then the same entries with the stop fixed at a share of the daily range, for the "halve the stop, double the R" claim.
B) M5: H1 trend, touch of the H1 EMA20, close beyond the previous M5 bar, in the v2 bracket, against random H1-direction entries.
A bar that touches both the entry and the stop counts as a loss."""
import math, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO))
import numpy as np
from goldlab import demo_knowledge as kb
s = sys.argv[1]; SP = {"XAUUSD": .2, "NAS100": .9}[s]; SW = {"XAUUSD": (-.7015, .2607), "NAS100": (-7.67, 1.53)}[s]
Z = np.load(REPO / f"logs/demo-trader/experiments/alphatrend-bars-{s.lower()}.npz")
def ema(x, n):
    r = np.empty(len(x)); r[0] = x[0]; a = 2 / (n + 1)
    for i in range(1, len(x)): r[i] = a * x[i] + (1 - a) * r[i-1]
    return r
def line(r, cl=None):
    r = np.asarray(r, float)
    if len(r) < 5: return f"n={len(r)}"
    u, inv = np.unique(cl if cl is not None else np.arange(len(r)), return_inverse=True); mu = r.mean()
    se = math.sqrt((np.bincount(inv, r - mu) ** 2).sum()) / len(r); w = r > 0; j = len(r) // 2
    top = np.sort(r)[::-1][:max(1, len(r) // 20)].sum()
    return f"n={len(r):5d} win {w.mean():.0%} avgR {mu:+.3f} (se {se:.3f}, t {mu/se:+.2f}) halves {r[:j].mean():+.3f} {r[j:].mean():+.3f} avgWin {r[w].mean():+.2f} max {r.max():+.1f} without best 5% {(r.sum()-top)/len(r):+.3f}"
st, o, h, l, c, v = (Z[f"h1_{k}"] for k in ("st", "o", "h", "l", "c", "v")); k = st >= 1546300800; st, o, h, l, c, v = (x[k] for x in (st, o, h, l, c, v))
g = st // 86400; a = np.flatnonzero(np.r_[True, g[1:] != g[:-1]]); z = np.r_[a[1:], len(g)]; H, L, C = np.maximum.reduceat(h, a), np.minimum.reduceat(l, a), c[z-1]
E9, E21, E50 = ema(C, 9), ema(C, 21), ema(C, 50); px = c[-1]
adr = np.array([np.mean(H[max(0, i-20):i] - L[max(0, i-20):i]) if i else 0 for i in range(len(C))]); tp = (h + l + c) / 3; PV, V = np.cumsum(tp * v), np.cumsum(v)
def avwap(d, D):  # anchored at the swing extreme of the last 60 completed days, known at the end of day d-1
    lo = max(0, d - 60); b = lo + int(np.argmax(H[lo:d]) if D > 0 else np.argmin(L[lo:d])); i, e = a[b], z[d-1] - 1; q = i - 1
    return (PV[e] - (PV[q] if q >= 0 else 0)) / (V[e] - (V[q] if q >= 0 else 0))
def trade(d, i, D, en, risk):  # en = bid level broken at bar i; long pays the spread, short pays it on exit: charged once
    left, got, sl, lv = 1.0, 0.0, en - D * risk, [3, 5]
    for dd in range(d, len(C)):
        for j in range(i if dd == d else a[dd], z[dd]):
            if D * ((l if D > 0 else h)[j] - sl) <= 0:
                f = sl if j == i else (min(o[j], sl) if D > 0 else max(o[j], sl)); n = dd - d
                return got + left * D * (f - en) / risk - SP / risk + n * SW[D < 0] * en / px / risk, dd
            if j > i:
                while lv and D * ((h if D > 0 else l)[j] - en) >= lv[0] * risk: got += .15 * lv.pop(0); left -= .15
        if D * (C[dd] - E9[dd]) < 0: n = dd - d; return got + left * D * (C[dd] - en) / risk - SP / risk + n * SW[D < 0] * en / px / risk, dd
    return None
def scan(D, touch, stop="lod", k=.5, vw=False):
    R, T, busy = [], [], -1
    for d in range(260, len(C)):
        p = d - 1
        if d <= busy or not (D * (E9[p] - E21[p]) > 0 and D * (E21[p] - E50[p]) > 0 and D * (E50[p] - E50[p-5]) > 0): continue
        w = None
        for i in range(a[d] + 2, z[d]):
            x = l[a[d]:i].min() if D > 0 else h[a[d]:i].max(); lev = h[i-1] if D > 0 else l[i-1]
            if touch and not D * (x - {9: E9, 21: E21}[touch][p]) <= .1 * adr[d]: continue
            if touch and D * (c[i-1] - E21[p]) < -.5 * adr[d]: continue
            if D * ((h if D > 0 else l)[i] - lev) <= 0: continue
            en = max(o[i], lev) if D > 0 else min(o[i], lev); risk = D * (en - x) + SP if stop == "lod" else k * adr[d]
            if stop == "lod" and not SP * 3 < risk <= k * adr[d]: continue
            if vw:
                w = avwap(d, D) if w is None else w
                if abs(w - {9: E9, 21: E21}[touch][p]) > .5 * adr[d]: break
            q = trade(d, i, D, en, risk)
            if q: R.append(q[0]); T.append(d); busy = q[1]
            break
    return R, T
print(f"== {s} A) daily pullback, H1 trigger, from {np.datetime64(int(st[a[260]]), 's')}  mean daily range {np.mean(adr[-250:])/px:.2%}")
for D, nm in ((1, "long"), (-1, "short")):
    ctl = scan(D, 0)[0]; print(nm, "no-touch control ", line(ctl))
    for e in (9, 21):
        r = scan(D, e)[0]; print(nm, f"touch EMA{e:<2d}      ", line(r))
        if len(r) > 5: print(f"       edge over control {np.mean(r)-np.mean(ctl):+.3f} t {(np.mean(r)-np.mean(ctl))/math.hypot(np.std(r)/len(r)**.5, np.std(ctl)/len(ctl)**.5):+.2f}")
    print(nm, "EMA21 + AVWAP    ", line(scan(D, 21, vw=True)[0]))
print("stop width, long, touch EMA9 (R, then result in daily ranges = R x width)")
for w in (.1, .2, .35, .5, 1.0): r = np.array(scan(1, 9, "fix", w)[0]); print(f"  stop {w:.2f} of daily range |", line(r), f"| per trade {r.mean()*w:+.3f} ranges")
st, h, l, c = (Z[f"m5_{k}"] for k in ("st", "h", "l", "c")); B = [dict(t=int(t), st=int(e), h=x, l=y, c=w) for t, e, x, y, w in zip(Z["m5_t"], st, h, l, c)]
Hs = np.array([1 if x == "상승" else -1 if x == "하락" else 0 for x in kb.h1_trend_series(B)]); at = np.array(kb.series(B)["atr"], float); lim = len(c) - 98
g = st // 3600; e_ = np.flatnonzero(np.r_[g[1:] != g[:-1], True]); idx = np.searchsorted(e_, np.arange(len(c))) - 1; he = ema(c[e_], 20); HE = np.where(idx >= 0, he[np.maximum(idx, 0)], np.nan)
ml = np.minimum.reduce([np.r_[np.full(q, np.inf), l[:len(l)-q]] for q in range(1, 7)]); mh = np.maximum.reduce([np.r_[np.full(q, -np.inf), h[:len(h)-q]] for q in range(1, 7)]); ph, pl = np.r_[np.inf, h[:-1]], np.r_[-np.inf, l[:-1]]
sg = np.where((Hs > 0) & (ml <= HE) & (c > HE) & (c > ph), 1, np.where((Hs < 0) & (mh >= HE) & (c < HE) & (c < pl), -1, 0))
def run(I, D): return [kb.bracket(B, int(i), "long" if d > 0 else "short", 3 * at[i], 4.5 * at[i], SP, 96) for i, d in zip(I, D)]
ok = lambda I: I[(I > 700) & (I < lim) & (at[np.minimum(I, len(at)-1)] > 0)]
J = ok(np.arange(700, lim, 23)); J = J[Hs[J] != 0]; I = ok(np.flatnonzero(sg)); I = I[np.r_[True, np.diff(I) > 6]]; day = st // 86400
r, q = np.array(run(I, sg[I]), float), np.array(run(J, Hs[J]), float); se = lambda r, I: math.sqrt((np.bincount(np.unique(day[I], return_inverse=True)[1], r - r.mean()) ** 2).sum()) / len(r)
print("B) M5 in the v2 bracket\n  pullback to H1 EMA20 ", line(r, day[I])); print("  random H1 direction  ", line(q, day[J])); print(f"  edge {r.mean()-q.mean():+.3f} t {(r.mean()-q.mean())/math.hypot(se(r, I), se(q, J)):+.2f}")
