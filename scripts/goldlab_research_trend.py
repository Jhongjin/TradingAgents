"""Read-only, 2027-01-01: diversified trend following (Hurst, Ooi, Pedersen: 1, 3, 12-month signs, equal risk) on the demo broker's D1 bars.
Weekly rebalance, traded one day after the signal, spread charged on turnover, today's overnight charges applied to the whole history."""
import sys
from pathlib import Path
import numpy as np
REPO = Path(__file__).resolve().parents[1]; Z = np.load(REPO / "logs/demo-trader/experiments/trend-d1.npz")
S = [k[:-5] for k in Z.files if k.endswith("_time") and len(Z[k]) > 600]; days = np.unique(np.concatenate([Z[f"{s}_time"] // 86400 for s in S])).astype(int)
days = days[(days + 3) % 7 < 5]; n, m = len(days), len(S); P = np.full((n, m), np.nan)
for j, s in enumerate(S):
    t = (Z[f"{s}_time"] // 86400).astype(int); i = np.searchsorted(days, t); ok = (i < n) & (days[np.minimum(i, n-1)] == t); P[i[ok], j] = Z[f"{s}_close"][ok]
F = P.copy()
for i in range(1, n): F[i] = np.where(np.isnan(F[i]), F[i-1], F[i])
R = np.zeros_like(F); R[1:] = np.nan_to_num(F[1:] / F[:-1] - 1); R = np.clip(R, -.3, .3)
meta = np.array([Z[f"{s}_meta"][:3] for s in S]); var = np.full((n, m), np.nan); W = np.zeros((n, m)); w = np.zeros(m)
for i in range(300, n):
    if i % 5 == 0:
        live = ~np.isnan(F[i-253]); vol = R[i-60:i+1].std(0) * 252 ** .5; sg = (np.sign(F[i] / F[i-21] - 1) + np.sign(F[i] / F[i-63] - 1) + np.sign(F[i] / F[i-252] - 1)) / 3
        w = np.where(live & (vol > .005), np.nan_to_num(sg) * .10 / np.maximum(vol, .005), 0.0)
    W[i] = w
H = np.r_[np.zeros((2, m)), W[:-2]]; gross = H * R; cost = abs(np.diff(H, axis=0, prepend=0)) * meta[:, 0] / 2 * 2; sw = np.where(H > 0, H * meta[:, 1], -H * meta[:, 2]) / 252
cnt = np.maximum((~np.isnan(np.r_[np.full((253, m), np.nan), F[:-253]])).sum(1), 1); d = days.astype("datetime64[D]"); Y = d.astype("datetime64[Y]").astype(int) + 1970
def say(nm, x):
    k = np.arange(n) >= 320; r = (x.sum(1) / cnt ** .5)[k]; j = len(r) // 2; s = lambda q: q.mean() / q.std() * 252 ** .5; e = np.cumsum(r)
    print(f"{nm:28s} ann {r.mean()*252:+.1%} vol {r.std()*252**.5:.0%} Sharpe {s(r):+.2f} ({s(r[:j]):+.2f}/{s(r[j:]):+.2f}) t {r.mean()/r.std()*len(r)**.5:+.2f} maxDD {(np.maximum.accumulate(e)-e).max():.0%} |", " ".join(f"{y%100:02d}:{r[Y[k]==y].sum():+.0%}" for y in np.unique(Y[k])))
print(m, "markets", d[320], d[-1]); say("gross", gross); say("after spread", gross - cost); say("after spread and overnight", gross - cost + sw)
x = (gross - cost + sw)[320:]; one = [(x[:, j].mean() / x[:, j].std() * 252 ** .5, S[j]) for j in range(m) if x[:, j].std() > 0]; print("single markets net: mean Sharpe", round(np.mean([a for a, _ in one]), 2), "| best", [(b, round(a, 2)) for a, b in sorted(one)[::-1][:5]], "| worst", [(b, round(a, 2)) for a, b in sorted(one)[:5]])
