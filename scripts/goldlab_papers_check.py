"""Read-only, 2027-01-01: what the localquant.dev paper list (135 papers) can add to the demo work. Cached prices only, no orders.
python goldlab_papers_check.py band   NAS100 noise band: deflated Sharpe (Bailey, Lopez de Prado), reality check (White), PBO (Bailey et al.),
                                      returns after publication (McLean, Pontiff), volatility-managed size (Moreira, Muir; Barroso, Santa-Clara)
python goldlab_papers_check.py daily  pairs by distance (Gatev et al.) and dual momentum (Antonacci) on public daily closes, demo broker's charges
python goldlab_papers_check.py power  how much 60 or 150 demo trades can tell, and the result without its best day
Settings are the papers' own or round numbers, fixed before looking; the live rule is not changed by any of this."""
import itertools, sys
from pathlib import Path
from statistics import NormalDist
import numpy as np
HERE = Path(__file__).resolve(); E = HERE.parents[1] / "logs/demo-trader/experiments"; ND = NormalDist()
sh = lambda x: x.mean() / x.std() * 252 ** .5
def say(nm, r):
    j = len(r) // 2; e = np.cumsum(r); print(f"{nm:40s} ann {r.mean()*252:+.1%} Sharpe {sh(r):+.2f} ({sh(r[:j]):+.2f}/{sh(r[j:]):+.2f}) t {r.mean()/r.std()*len(r)**.5:+.2f} maxDD {(np.maximum.accumulate(e)-e).max():.0%}")
def blocks(rng, T, L=20): return ((rng.integers(0, T, T // L + 1)[:, None] + np.arange(L)) % T).ravel()[:T]

def band():
    src = (HERE.parent / "goldlab_noise_band_audit.py").read_text(encoding="utf-8").split("T = trades()")[0]; g = {"__file__": str(HERE)}; exec(src, g)
    trades, daily, dd = g["trades"], g["daily"], g["dd"][21:]; c = .00005; B = daily(trades(), c); T = len(B); say("published rule", B)
    z = (B - B.mean()) / B.std(); s, k, sr = (z ** 3).mean(), (z ** 4).mean(), B.mean() / B.std(); sd = ((1 - s * sr + (k - 1) / 4 * sr * sr) / (T - 1)) ** .5
    print(f"  {T} days, skew {s:+.2f}, kurtosis {k:.1f}, probability that the true Sharpe is above zero {ND.cdf(sr / sd):.2%}")
    for n in (10, 50, 200, 1000):   # expected best of n worthless rules
        lim = T ** -.5 * (.4228 * ND.inv_cdf(1 - 1 / n) + .5772 * ND.inv_cdf(1 - 1 / (n * np.e))); print(f"  as the best of {n:4d} tries: luck alone gives Sharpe {lim*252**.5:.2f}, deflated probability {ND.cdf((sr - lim) / sd):.1%}")
    G = [(n, k, v) for n in (7, 14, 21) for k in (.5, .75, 1., 1.25, 1.5) for v in (True, False)]; M = np.array([daily(trades(n=n, k=k, vwap=v), c) for n, k, v in G]); S = np.array([sh(x) for x in M])
    print(f"  {len(G)} neighbouring settings: Sharpe min {S.min():.2f} median {np.median(S):.2f} max {S.max():.2f}, published one ranks {(S > S[G.index((14, 1., True))]).sum()+1}")
    rng = np.random.default_rng(5); mu = M.mean(1); best = mu.max(); cnt = np.mean([(M[:, blocks(rng, T)].mean(1) - mu).max() >= best for _ in range(3000)]); print(f"  reality check over all {len(G)}: p = {cnt:.4f}")
    P = np.array_split(np.arange(T), 12); bad = []; oos = []
    for q in itertools.combinations(range(12), 6):
        a = np.concatenate([P[i] for i in q]); b = np.concatenate([P[i] for i in range(12) if i not in q]); i = (M[:, a].mean(1) / M[:, a].std(1)).argmax(); y = M[:, b].mean(1) / M[:, b].std(1); bad.append((y < y[i]).sum() + 1 <= len(G) / 2); oos.append(y[i] * 252 ** .5)
    print(f"  PBO {np.mean(bad):.0%} of {len(bad)} splits (best setting falls in the lower half later); that setting's later Sharpe: median {np.median(oos):.2f}, below zero in {np.mean(np.array(oos) < 0):.1%}")
    for nm, m in (("before the paper (to 2024-05)", dd < np.datetime64("2024-05-10")), ("after the paper", dd >= np.datetime64("2024-05-10"))): say(nm + f", {m.sum()} days", B[m])
    O, C = g["O"][21:], g["C"][21:]; mk = C[:, -1] / O[:, 0] - 1
    for nm, x in (("own 20-day volatility", B), ("market 20-day volatility", mk), ("own 126-day volatility", B)):
        L = 126 if "126" in nm else 20; v = np.array([np.nan if i < L else x[i-L:i].std() for i in range(T)]); w = np.array([1. if i < 252 else min(2., np.nanmedian(v[:i]) / v[i]) for i in range(T)]); r = (B * w)[252:]; b = B[252:]
        d = np.array([sh(r[i]) - sh(b[i]) for i in (blocks(rng, len(b)) for _ in range(2000))]); say(f"size by {nm}", r); print(f"    same days unscaled {sh(b):+.2f}; difference 95% {np.percentile(d, 2.5):+.2f} .. {np.percentile(d, 97.5):+.2f}; mean size {w[252:].mean():.2f}")

def daily_():
    Z = np.load(E / "trend-yahoo-d1.npz"); Me = np.load(E / "trend-meta.npz"); ok = lambda s: dict(zip((Z[f"{s}_time"] // 86400).astype(int), Z[f"{s}_close"]))
    mark = lambda s: .034 if s == "SPX500" else -(Me[s][1] + Me[s][2]) / 2; spr = lambda s: max(Me[s][0], .0006 if s in ("XAGUSD", "XPTUSD", "USOUSD", "UKOUSD") else .0002)
    print("pairs: 252-day z of the log ratio, in at 2, out at 0, filled a day later; half the money on each side"); book = {}
    for a, b in (("XAUUSD", "XAGUSD"), ("XAUUSD", "XPTUSD"), ("NAS100", "SPX500"), ("NAS100", "US2000"), ("UKOUSD", "USOUSD"), ("AUDUSD", "NZDUSD"), ("EURUSD", "GBPUSD"), ("GER40", "EUSTX50")):
        x, y = ok(a), ok(b); D = [t for t in sorted(set(x) & set(y)) if x[t] > 0 and y[t] > 0]; p, q = np.array([x[t] for t in D]), np.array([y[t] for t in D]); l = np.log(p / q); n = len(D); h = np.zeros(n); pos = 0; cnt = 0
        for i in range(252, n):
            w = l[i-252:i]; zz = (l[i] - w.mean()) / w.std()
            if pos and zz * pos >= 0: pos = 0
            if not pos and abs(zz) > 2: pos = -int(np.sign(zz)); cnt += 1
            h[i] = pos
        H = np.r_[0, 0, h[:-2]]; r = np.r_[0, np.clip(p[1:] / p[:-1] - 1, -.3, .3) - np.clip(q[1:] / q[:-1] - 1, -.3, .3)] / 2 * H; cost = abs(np.diff(H, prepend=0)) * (spr(a) + spr(b)) / 4 + abs(H) * (mark(a) + mark(b)) / 2 / 252
        gr, ne = r[252:], (r - cost)[252:]; print(f"  {a}/{b}: {cnt} trades, in market {np.mean(H != 0):.0%}, before costs Sharpe {sh(gr):+.2f}, after spread and overnight {sh(ne):+.2f} (halves {sh(ne[:len(ne)//2]):+.2f}/{sh(ne[len(ne)//2:]):+.2f}), ann {ne.mean()*252:+.1%}"); book.update({(t, a): v for t, v in zip(D[252:], ne)})
    T = sorted({t for t, _ in book}); tot = {}
    for (t, _), v in book.items(): tot.setdefault(t, []).append(v)
    say("  all pairs, equal money, after costs", np.array([np.mean(tot[t]) for t in T]))
    A = ["NAS100", "XAUUSD", "SPX500"]; X = [ok(s) for s in A]; D = np.array(sorted(set(X[0]) & set(X[1]) & set(X[2]))); P = np.array([[x[t] for t in D] for x in X]).T; mo = D.astype("datetime64[D]").astype("datetime64[M]").astype(int); ends = np.r_[mo[1:] != mo[:-1], False]
    print("dual momentum: each month hold the best 12-month return of", A, "if it is above zero"); W = np.zeros_like(P); w = np.zeros(3)
    for i in range(252, len(D)):
        if ends[i]: m = P[i] / P[i-252] - 1; w = np.eye(3)[m.argmax()] * (m.max() > 0)
        W[i] = w
    W = np.r_[np.zeros((2, 3)), W[:-2]]; R = np.zeros_like(P); R[1:] = np.clip(P[1:] / P[:-1] - 1, -.3, .3); swap = np.array([Me[s][1] for s in A]); swap[2] = swap[0]; g = (W * R).sum(1)[255:]; ne = ((W * R).sum(1) + (W * swap).sum(1) / 252 - (abs(np.diff(W, axis=0, prepend=0)) * [spr(s) / 2 for s in A]).sum(1))[255:]
    print("  overnight charge a year for holding long", dict(zip(A, swap.round(3).tolist()))); say("  before costs", g); say("  after spread and overnight", ne)
    for j, s in enumerate(A[:2]): say(f"  just holding {s}, after overnight", (R[:, j] + swap[j] / 252)[255:])

def power():
    src = (HERE.parent / "goldlab_noise_band_audit.py").read_text(encoding="utf-8").split("T = trades()")[0]; g = {"__file__": str(HERE)}; exec(src, g)
    T = g["trades"](); dd = g["dd"][21:]; B = g["daily"](T, .00005); i = np.argsort(B)[::-1][:3]; print("best days", [(str(dd[x]), f"{B[x]:+.1%}") for x in i], "worst", f"{B.min():+.1%}")
    a = dd >= np.datetime64("2024-05-10"); k = np.ones(len(B), bool); k[i[0]] = False; say("all, without the best day", B[k]); say("after the paper, without the best day", B[a & k])
    x = T[:, 1] * (T[:, 3] / T[:, 2] - 1) - .0001; rng = np.random.default_rng(7); print(f"trade after costs: mean {x.mean()*1e4:+.1f} bp, sd {x.std()*1e4:.0f} bp, {len(x)/len(B)*21:.0f} trades a month")
    for n in (60, 150, 300, 600, 1000):
        real = x[rng.integers(0, len(x), (20000, n))].mean(1); print(f"  {n:4d} trades: average under +2 bp if the edge is real {np.mean(real < .0002):.0%}, at or above +2 bp if there is none {np.mean(real - x.mean() >= .0002):.0%}")

{"band": band, "daily": daily_, "power": power}[sys.argv[1]]()
