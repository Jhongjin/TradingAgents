"""Read-only, 2027-01-01 round 2: does the frozen NAS100 noise-band rule carry over to other markets with the same settings (14 days, x1, VWAP, 30-min checks)?
GER40 on Xetra hours 09:00-17:30 Berlin; gold on the same New York hours as NAS100. Nothing is tuned; cost = recorded spread / 2 per side, and double that."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import numpy as np
E = Path(__file__).resolve().parents[1] / "logs/demo-trader/experiments"
def run(name, Z, pre, tz, a, b):
    st, o, h, l, c, v = (Z[pre + x] for x in ("time", "open", "high", "low", "close", "tick_volume")); spread = Z[pre + "spread"] * Z[pre + "meta"][4]
    ny = (st - 7 * 3600).astype(np.int64); hrs = np.unique(ny // 3600); off = {}
    for x in hrs // 24: off.setdefault(int(x), None)
    for x in off:                                   # New York wall clock -> local wall clock, one offset per day
        noon = datetime.fromtimestamp(x * 86400 + 43200, timezone.utc).replace(tzinfo=ZoneInfo("America/New_York")); off[x] = int((noon.astimezone(ZoneInfo(tz)).replace(tzinfo=None) - noon.replace(tzinfo=None)).total_seconds())
    loc = ny + np.array([off[int(x)] for x in ny // 86400]); mn = loc % 86400 // 60; dy = loc // 86400; nb = (b - a) // 30; D = {}
    for i in np.flatnonzero((mn >= a) & (mn < b)): D.setdefault(int(dy[i]), []).append(i)
    days = [d for d in sorted(D) if len(D[d]) == nb]; A = np.array([D[d] for d in days]); O, H, L, C, V = o[A], h[A], l[A], c[A], v[A]
    half = float(np.median(spread[A][-250:] / C[-250:])) / 2; mv = abs(C / O[:, :1] - 1); vw = np.cumsum((H + L + C) / 3 * V, 1) / np.cumsum(V, 1); T = []
    for q in range(14, len(days)):
        sg = mv[q-14:q].mean(0); hi, lo = max(O[q, 0], C[q-1, -1]), min(O[q, 0], C[q-1, -1]); pos = 0
        for j in range(nb - 1):
            x = C[q, j]; want = 1 if x > hi * (1 + sg[j]) and x >= vw[q, j] else -1 if x < lo * (1 - sg[j]) and x <= vw[q, j] else 0
            if pos and want != pos: T.append((q, pos, pos * (O[q, j+1] / en - 1))); pos = 0
            if want and not pos: pos, en = want, O[q, j+1]
        if pos: T.append((q, pos, pos * (C[q, -1] / en - 1)))
    T = np.array(T); qi = T[:, 0].astype(int); rng = np.random.default_rng(3); Y = np.array(days, "datetime64[D]").astype("datetime64[Y]").astype(int)[14:] + 1970
    print(f"-- {name}: {len(days)} sessions from {np.datetime64(days[0], 'D')}, {len(T)} trades, avg before costs {T[:, 2].mean()*1e4:+.1f} bp, recorded cost {half:.4%}/side, volume first bars", V[:, :3].mean(0).astype(int))
    for k in (0, half, 2 * half):
        r = np.bincount(qi, T[:, 2] - 2 * k, len(days))[14:]; s = lambda x: x.mean() / x.std() * 252 ** .5; m = len(r) // 2; e = np.cumsum(r)
        print(f"   cost {k:.4%}: ann {r.mean()*252:+.1%} Sharpe {s(r):+.2f} ({s(r[:m]):+.2f}/{s(r[m:]):+.2f}) t {r.mean()/r.std()*len(r)**.5:+.2f} maxDD {(np.maximum.accumulate(e)-e).max():.0%}", " ".join(f"{y%100}:{r[Y==y].sum():+.0%}" for y in np.unique(Y)) if k == half else "")
    und = T[:, 1] * T[:, 2]; real = T[:, 2].sum(); print(f"   random direction beats it {np.mean([(rng.choice([-1, 1], len(T)) * und).sum() >= real for _ in range(2000)]):.1%}")
Z = np.load(E / "intraday-m30.npz"); run("NAS100 (control)", Z, "NAS100_", "America/New_York", 570, 960); run("GER40", Z, "GER40_", "Europe/Berlin", 540, 1050)
f = E / "gold-m30.npz"
if f.exists(): run("XAUUSD", np.load(f), "XAUUSD_", "America/New_York", 570, 960)
