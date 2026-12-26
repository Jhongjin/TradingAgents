"""Read-only: alternative logics for the demo trader (2026-12-26). Fixed list written before looking.
  m5 : engine triggers followed in their own direction, with/without H1 agreement, four bracket widths
  slow: trend / reversion rules on H1-H4-D1 with spread and today's swap charged
t for m5 is clustered by day and measured against random entries of the same direction rule."""
from __future__ import annotations
import math, sys
from datetime import datetime, timezone
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO))
import numpy as np
from goldlab import demo_knowledge as kb
OUT = REPO / "logs" / "demo-trader" / "experiments"
SP = {"XAUUSD": 0.20, "NAS100": 0.90}
load = lambda s, n: np.load(OUT / f"review-{n}-{s.lower()}.npz")

def m5(s):
    z = load(s, "m5"); o, h, l, c, st, t = (z[k].astype(float) for k in ("o", "h", "l", "c", "st", "t")); sp = SP[s]
    b = [dict(t=int(a), st=int(e), h=x, l=y, c=w) for a, e, x, y, w in zip(t, st, h, l, c)]
    S = kb.series(b); H = np.array([1 if x == "상승" else -1 if x == "하락" else 0 for x in kb.h1_trend_series(b)]); A = np.array(S["atr"])
    UP = ("고점 돌파", "과매수", "교차(위로)", "상승 추세"); DN = ("저점 이탈", "과매도", "교차(아래로)", "하락 추세")
    n = len(c); I, D, last = [], [], {}
    for i in range(700, n - 300):
        f = [x for x in kb.triggers_at(b, S, i) if i - last.get(x, -99) >= 6]
        for x in f: last[x] = i
        d = np.sign(sum(any(k in x for k in UP) for x in f) - sum(any(k in x for k in DN) for x in f)) if f else 0
        if d: I.append(i); D.append(d)
    I, D = np.array(I), np.array(D); day = (st // 86400).astype(int); mid = n // 2
    def R(I, D, ks, kt, m):
        out = np.empty(len(I))
        for q in range(0, len(I), 4000):
            i, d = I[q:q+4000], D[q:q+4000]; w = i[:, None] + np.arange(1, m + 1)
            hi, lo = h[w], l[w]; L = d[:, None] > 0
            e = np.where(d > 0, c[i] + sp, c[i]); rk, rw = ks * A[i], kt * A[i]
            adv = np.where(L, e[:, None] - lo, hi + sp - e[:, None]); fav = np.where(L, hi - e[:, None], e[:, None] - lo - sp)
            a, g = adv >= rk[:, None], fav >= rw[:, None]
            fa, fg = np.where(a.any(1), a.argmax(1), 9999), np.where(g.any(1), g.argmax(1), 9999)
            x = c[i + m]; end = np.where(d > 0, x - e, e - x - sp) / rk
            out[q:q+4000] = np.where((fa == 9999) & (fg == 9999), end, np.where(fa <= fg, -1.0, kt / ks))
        return out
    def clus(r, dd):
        u, inv = np.unique(dd, return_inverse=True); m = r.mean(); g = np.bincount(inv, r - m); return m, math.sqrt((g ** 2).sum()) / len(r)
    J = np.arange(700, n - 300, 3); J = J[(A[J] > 0) & (H[J] != 0)]
    print(f"\n== {s} M5 {datetime.fromtimestamp(t[0], timezone.utc).date()}~  trigger events {len(I)}  spread {sp}")
    print("rule | bracket | n | avgR | halves | t(vs 0) | edge vs random | t(edge)")
    for ks, kt, m in ((2, 3, 48), (3, 4.5, 96), (4, 6, 144), (4, 12, 288)):
        br = {1: R(J, np.ones(len(J)), ks, kt, m), -1: R(J, -np.ones(len(J)), ks, kt, m)}
        rnd = np.concatenate([br[1], br[-1]]); hal = np.where(H[J] > 0, br[1], br[-1])
        r = R(I, D, ks, kt, m)
        for nm, mk, base, bd in (("trigger dir", np.ones(len(I), bool), rnd, np.tile(day[J], 2)), ("trigger+H1 agree", D == H[I], hal, day[J]), ("trigger vs H1", (D == -H[I]), None, None), ("H1 dir, random time", None, None, None)):
            if mk is None: x, dd, ii = hal, day[J], J
            else: x, dd, ii = r[mk], day[I[mk]], I[mk]
            mu, se = clus(x, dd); a1, a2 = x[ii < mid].mean(), x[ii >= mid].mean(); ed = ""
            if base is not None: bm, bse = clus(base, bd); ed = f"{mu-bm:+.3f} | {(mu-bm)/math.hypot(se, bse):+.2f}"
            print(f"{nm:20s}| {ks}/{kt}ATR {m//12}h | {len(x)} | {mu:+.3f} | {a1:+.3f} {a2:+.3f} | {mu/se:+.2f} | {ed}")

def slow(s):
    z = load(s, "h1"); st, o, h, l, c = (z[k].astype(float) for k in ("st", "o", "h", "l", "c"))
    yr = np.array([datetime.fromtimestamp(x, timezone.utc).year for x in st]); u, k = np.unique(yr, return_counts=True)
    print(f"\n== {s} H1 bars/year", dict(zip(u.tolist(), k.tolist())))
    y0 = min(y for y, q in zip(u, k) if q > 5000 and all(k[u >= y][:-1] > 5000)); m = yr >= y0; st, o, h, l, c = (x[m] for x in (st, o, h, l, c))
    def res(sec):
        g = (st // sec).astype(int); f = np.r_[True, g[1:] != g[:-1]]; a = np.flatnonzero(f); e = np.r_[a[1:], len(g)] - 1
        return st[a], o[a], np.maximum.reduceat(h, a), np.minimum.reduceat(l, a), c[e]
    def ema(x, n):
        a, r = 2 / (n + 1), np.empty(len(x)); r[0] = x[0]
        for i in range(1, len(x)): r[i] = a * x[i] + (1 - a) * r[i-1]
        return r
    def donch(H, L, C, n, x, short=True):
        p = np.zeros(len(C)); q = 0
        for i in range(n, len(C)):
            if q == 1 and C[i] < L[i-x:i].min(): q = 0
            if q == -1 and C[i] > H[i-x:i].max(): q = 0
            if C[i] > H[i-n:i].max(): q = 1
            elif C[i] < L[i-n:i].min(): q = -1 if short else 0
            p[i] = q
        return p
    d, h4, h1 = res(86400), res(14400), res(3600)
    px = c[-1]; sw = {"XAUUSD": (-0.7015 * 365 / px, 0.2607 * 365 / px), "NAS100": (-7.67 * 365 / px, 1.53 * 365 / px)}[s]; cost = SP[s] / px / 2
    def sma(x, n): r = np.full(len(x), np.nan); cs = np.cumsum(np.r_[0, x]); r[n-1:] = (cs[n:] - cs[:-n]) / n; return r
    C = d[4]; s200 = sma(C, 200); s50 = sma(C, 50)
    dd = np.r_[0, np.diff(C)]; up = np.convolve(np.maximum(dd, 0), [.5, .5])[:len(C)]; dn = np.convolve(np.maximum(-dd, 0), [.5, .5])[:len(C)]; r2 = 100 * up / np.maximum(up + dn, 1e-9)
    rev = np.zeros(len(C)); q = 0; s5 = sma(C, 5)
    for i in range(200, len(C)):
        if q and C[i] > s5[i]: q = 0
        if not q and C[i] > s200[i] and r2[i] < 10: q = 1
        rev[i] = q
    mom = np.zeros(len(C)); mom[250:] = np.sign(C[250:] - C[:-250])
    rules = {"buy&hold": (d, np.ones(len(C))), "D1 >SMA200 long": (d, (C > s200) * 1.), "D1 SMA50>200 long": (d, (s50 > s200) * 1.), "D1 12m momentum L/S": (d, mom),
             "D1 Donchian20/10 L/S": (d, donch(d[2], d[3], C, 20, 10)), "D1 Donchian55/20 L/S": (d, donch(d[2], d[3], C, 55, 20)), "D1 Donchian20/10 long": (d, donch(d[2], d[3], C, 20, 10, False)),
             "H4 Donchian20/10 L/S": (h4, donch(h4[2], h4[3], h4[4], 20, 10)), "H4 Donchian55/20 L/S": (h4, donch(h4[2], h4[3], h4[4], 55, 20)), "H4 Donchian55/20 long": (h4, donch(h4[2], h4[3], h4[4], 55, 20, False)),
             "H1 EMA20/50 L/S": (h1, np.sign(ema(h1[4], 20) - ema(h1[4], 50))), "D1 RSI2 dip long": (d, rev)}
    warm = d[0][260]; bh = None
    print(f"from {datetime.fromtimestamp(warm, timezone.utc).date()}  swap/yr long {sw[0]:+.1%} short {sw[1]:+.1%}")
    print("rule | trades/yr | in market | ann ret | Sharpe | 1st/2nd half Sharpe | last 2y Sharpe | maxDD | t alpha vs hold | Sharpe w/o swap")
    for nm, (B, p) in rules.items():
        T, X = B[0], B[4]; ret = np.r_[0, X[1:] / X[:-1] - 1]; pp = np.r_[0, p[:-1]]; days = np.r_[0, np.diff(T // 86400)]
        gross = pp * ret - np.abs(np.diff(np.r_[0, p])) * cost; net = gross + np.where(pp > 0, sw[0], np.where(pp < 0, sw[1], 0)) * days / 365
        k = T >= warm; key = (T[k] // 86400).astype(int); uq, inv = np.unique(key, return_inverse=True); x, gx = np.bincount(inv, net[k]), np.bincount(inv, gross[k])
        ann = len(uq) / ((uq[-1] - uq[0]) / 365.25); sh = lambda v: v.mean() / v.std() * math.sqrt(ann) if v.std() > 0 else 0
        if bh is None: bh = dict(zip(uq, x))
        y = np.array([bh.get(a, 0) for a in uq]); beta = np.cov(x, y)[0, 1] / y.var(ddof=1); al = x - beta * y; ta = al.mean() / (al.std(ddof=2) / math.sqrt(len(al))) if nm != "buy&hold" else float("nan")
        eq = np.cumsum(x); dd_ = (np.maximum.accumulate(eq) - eq).max(); hf = len(x) // 2; ly = uq >= uq[-1] - 730
        tr = (np.diff(p[k]) != 0).sum() / ((uq[-1] - uq[0]) / 365.25)
        print(f"{nm:22s}| {tr:5.0f} | {np.abs(p[k]).mean():.0%} | {x.mean()*ann:+.1%} | {sh(x):+.2f} | {sh(x[:hf]):+.2f} {sh(x[hf:]):+.2f} | {sh(x[ly]):+.2f} | {dd_:.0%} | {ta:+.2f} | {sh(gx):+.2f}")

(m5 if sys.argv[1] == "m5" else slow)(sys.argv[2])
