"""Read-only, 2027-01-01 round 2: diversified trend following with the published settings (Hurst, Ooi, Pedersen: signs of the 1, 3 and
12-month return, equal risk), weekly rebalance, filled one day after the signal. Public daily closes (Yahoo) because the demo terminal
blocks on history downloads; spread and overnight charges are the demo broker's of today (trend-meta.npz), applied to all years.
Overnight: 'markup' is only the part both sides lose, -(long+short)/2, since spot, cash-index and unadjusted front-month prices leave out the carry."""
import math
from pathlib import Path
import numpy as np
E = Path(__file__).resolve().parents[1] / "logs/demo-trader/experiments"; Z = np.load(E / "trend-yahoo-d1.npz"); M = np.load(E / "trend-meta.npz")
S = [k[:-5] for k in Z.files if k.endswith("_time")]; FX = {s for s in S if len(s) == 6 and s not in ("XAUUSD", "XAGUSD", "XPTUSD", "XPDUSD", "NAS100", "SPX500", "US2000", "JPN225", "AUS200", "USOUSD", "UKOUSD", "BTCUSD", "XETUSD")}
IDX = {"NAS100", "SPX500", "US2000", "GER40", "UK100", "JPN225", "HKG33", "AUS200", "EUSTX50"}; CRY = {"BTCUSD", "XETUSD"}
days = np.arange(int(Z["EURUSD_time"][0] // 86400), int(Z["EURUSD_time"][-1] // 86400) + 1); days = days[(days + 3) % 7 < 5]; n, m = len(days), len(S); F = np.full((n, m), np.nan); drop = 0
for j, s in enumerate(S):
    t, c = (Z[f"{s}_time"] // 86400).astype(int), Z[f"{s}_close"]; med = np.array([np.median(c[max(0, i-3):i+4]) for i in range(len(c))]); ok = (c > 0) & (abs(c / med - 1) < (.06 if s in FX else .35)); drop += (~ok).sum(); t, c = t[ok], c[ok]
    i = np.searchsorted(t, days, "right") - 1; F[i >= 0, j] = c[i[i >= 0]]
R = np.zeros_like(F); R[1:] = np.clip(np.nan_to_num(F[1:] / F[:-1] - 1), -.3, .3)
meta = np.array([M[s] for s in S]); mk = -(meta[:, 1] + meta[:, 2]) / 2
# conversions that cannot be right from symbol_info (per-lot charge in another currency, unusual contract size): use the group's typical value
mk[[j for j, s in enumerate(S) if s in ("SPX500", "JPN225", "HKG33")]] = .034; mk[[S.index(x) for x in ("Coffee", "Wheat")]] = .047; mk[S.index("USNote10Y")] = .01
spread = np.maximum(meta[:, 0], [.0002 if s in FX or s in IDX else .0006 for s in S])
def book(phase, use=None):
    W = np.zeros((n, m)); w = np.zeros(m)
    for i in range(300, n):
        if i % 5 == phase:
            vol = R[i-60:i+1].std(0) * 252 ** .5; live = ~np.isnan(F[i-253]) & (vol > .005)
            w = np.where(live, np.nan_to_num(np.sign(F[i] / F[i-21] - 1) + np.sign(F[i] / F[i-63] - 1) + np.sign(F[i] / F[i-252] - 1)) / 3 * .10 / np.maximum(vol, .005), 0.)
            if use is not None: w = w * use
        W[i] = w
    return np.r_[np.zeros((2, m)), W[:-2]]
d = days.astype("datetime64[D]"); Y = d.astype("datetime64[Y]").astype(int) + 1970; K = np.arange(n) >= 320
def sh(x): return x.mean() / x.std() * 252 ** .5
def say(nm, r, yrs=False):
    r = r[K]; j = len(r) // 2; e = np.cumsum(r); y5 = r[Y[K] >= 2022]
    print(f"{nm:38s} ann {r.mean()*252:+.1%} vol {r.std()*252**.5:.0%} Sharpe {sh(r):+.2f} ({sh(r[:j]):+.2f}/{sh(r[j:]):+.2f}; 2022+ {sh(y5):+.2f}) t {r.mean()/r.std()*len(r)**.5:+.2f} maxDD {(np.maximum.accumulate(e)-e).max():.0%}", ("| " + " ".join(f"{y%100:02d}:{r[Y[K]==y].sum():+.0%}" for y in np.unique(Y[K]))) if yrs else "")
def parts(H): return H * R, abs(np.diff(H, axis=0, prepend=0)) * spread / 2, abs(H) * mk / 252, np.where(H > 0, H * meta[:, 1], -H * meta[:, 2]) / 252
def norm(x, use): return x.sum(1) / np.sqrt(np.maximum((~np.isnan(np.r_[np.full((253, m), np.nan), F[:-253]]) & (use > 0)).sum(1), 1))
cheap = np.array([1. if k <= .035 else 0. for k in mk]); allm = np.ones(m); print(m, "markets", d[320], "to", d[-1], "| bad ticks removed", int(drop), "| cheap-to-hold markets", int(cheap.sum()))
for nm, use in (("all markets", allm), ("markup <= 3.5% a year", cheap)):
    H = book(0, use); g, c, o, full = parts(H); say(nm + ", gross", norm(g, use)); say(nm + ", after spread", norm(g - c, use)); say(nm + ", after spread+markup", norm(g - c - o, use), True)
    print("   markup drag a year", f"{norm(o, use)[K].mean()*252:.1%}", "| other rebalance days", [round(sh(norm(a - b - q, use)[K]), 2) for a, b, q, _ in (parts(book(p, use)) for p in (1, 2, 3, 4))])
g, c, o, _ = parts(book(0)); x = (g - c - o)[320:]; one = sorted(((sh(x[:, j][x[:, j] != 0]), S[j]) for j in range(m)), reverse=True); print("single markets after costs: mean Sharpe", round(float(np.mean([a for a, _ in one])), 2), "best", [(b, round(float(a), 2)) for a, b in one[:5]], "worst", [(b, round(float(a), 2)) for a, b in one[-5:]])
# can a $950 account hold it? wanted size per market at 10% portfolio risk against the broker's smallest order
H = book(0)[-1]; want = abs(H) * 950 / math.sqrt(m); fx = {"JPY": F[-1, S.index("USDJPY")]}
small = {s: (meta[j, 3] if not math.isnan(meta[j, 3]) else 1000. if s in FX else float("nan")) for j, s in enumerate(S)}
can = [(s, round(want[j]), round(small[s])) for j, s in enumerate(S) if small[s] == small[s] and want[j] > 0]; print("$950 account: wanted $ / smallest $", can); print("holdable", sum(a >= b for _, a, b in can), "of", len(can), "with a known minimum")
