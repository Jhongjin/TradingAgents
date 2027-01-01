"""Read-only: the daily bots of the Spanish "Trading y Opus 5.6" guide on the demo broker's D1 bars, 2027-01-01. No orders.
Trend (SMA50/200), breakout (55-day high, 20-day low), dip (RSI2 < 10 over SMA200, exit SMA5).
Decide on the closed bar, fill at the next open. Long only, whole account, 0.15% per side on crypto, spread on gold/Nasdaq.
Against buy and hold and 1,000 random versions with the same trades lengths at shuffled dates. "cfd" adds our broker's overnight charge."""
import sys
from datetime import datetime, timezone
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO))
import numpy as np
F = REPO / "logs/demo-trader/experiments/daily-bots-d1.npz"; S = ("ETHUSD", "BTCUSD", "XAUUSD", "NAS100")
if not F.exists():
    import MetaTrader5 as mt5
    from goldlab.mt5_terminal import demo_path
    if not mt5.initialize(path=demo_path()): raise SystemExit("terminal not reachable")
    d = {}
    for s in S:
        mt5.symbol_select(s, True); i = mt5.symbol_info(s); r = mt5.copy_rates_from_pos(s, mt5.TIMEFRAME_D1, 1, 4000)
        if i is None or r is None: print("no data", s); continue
        for k in ("time", "open", "high", "low", "close"): d[f"{s}_{k}"] = r[k].astype(float)
        px = float(r["close"][-1]); d[f"{s}_swap"] = -i.swap_long / 100 if i.swap_mode in (5, 6) else -i.swap_long * (i.point if i.swap_mode == 1 else 1 / i.trade_contract_size) * 365 / px
    mt5.shutdown(); np.savez(F, **d)
Z = np.load(F); rng = np.random.default_rng(7)
def sma(x, n): c = np.cumsum(np.r_[0, x]); r = np.full(len(x), np.nan); r[n-1:] = (c[n:] - c[:-n]) / n; return r
def prior(x, n, f): r = np.full(len(x), np.nan); r[n:] = [f(x[i-n:i]) for i in range(n, len(x))]; return r
def rsi2(c):
    d = np.r_[0, np.diff(c)]; u = w = 0.0; r = np.full(len(c), 50.0)
    for i, x in enumerate(d): u = (u + max(x, 0)) / 2; w = (w + max(-x, 0)) / 2; r[i] = 100 * u / (u + w) if u + w else 50
    return r
def state(en, ex):
    p = np.zeros(len(en)); q = 0
    for i in range(len(en)): q = 1 if (not q and en[i]) else 0 if (q and ex[i]) else q; p[i] = q
    return p
def equity(p, ret, fee, sw, days):   # p = held from open i to open i+1
    return np.cumprod((1 + p * ret - p * sw * days / 365) * (1 - fee * abs(np.diff(np.r_[0, p]))))
def monkeys(p, ret, fee, n=1000):
    e = np.flatnonzero(np.diff(np.r_[0, p, 0])); L = e[1::2] - e[::2]; free = len(p) - L.sum(); out = []
    if not len(L): return np.array([1.0])
    for _ in range(n):
        cut = np.sort(rng.integers(0, free + 1, len(L))); q = np.zeros(len(p))
        l = rng.permutation(L); b = cut + np.r_[0, np.cumsum(l)[:-1]]
        for x, y in zip(b, l): q[x:x+y] = 1
        out.append(equity(q, ret, fee, 0, 0)[-1])
    return np.array(out)
dd = lambda e: (1 - e / np.maximum.accumulate(np.r_[1, e])[1:]).max()
print("symbol bot | from | trades | result | hold | beats monkeys | max drop (hold) | with CFD overnight charge")
for s in S:
    if f"{s}_time" not in Z: continue
    t, o, h, l, c = (Z[f"{s}_{k}"] for k in ("time", "open", "high", "low", "close")); sw = float(Z[f"{s}_swap"]); fee = .0015 if s in ("ETHUSD", "BTCUSD") else .0001
    bots = {"trend": state(sma(c, 50) > sma(c, 200), sma(c, 50) < sma(c, 200)), "breakout": state(c > prior(h, 55, np.max), c < prior(l, 20, np.min)),
            "dip": state((c > sma(c, 200)) & (rsi2(c) < 10), c > sma(c, 5))}
    print(f"-- {s}: bars from {datetime.fromtimestamp(t[0], timezone.utc).date()} to {datetime.fromtimestamp(t[-1], timezone.utc).date()}, overnight charge for longs {sw:.1%} a year")
    for y in (2021, 2024):
        k0 = np.searchsorted(t, datetime(y, 1, 1, tzinfo=timezone.utc).timestamp()); ret = (o[1:] / o[:-1] - 1)[k0:]; days = (np.diff(t) / 86400)[k0:]; H = np.cumprod(1 + ret)
        for n, p in bots.items():
            q = np.r_[0, p[:-1]][:-1][k0:]; e = equity(q, ret, fee, 0, days); m = monkeys(q, ret, fee); g = equity(q, ret, fee, sw, days)
            print(f"{s} {n:8s} | {max(y, datetime.fromtimestamp(t[0], timezone.utc).year)} | {int((np.diff(np.r_[0, q]) > 0).sum()):3d} | {e[-1]-1:+7.0%} | {H[-1]-1:+7.0%} | {(m < e[-1]).mean():4.0%} | {dd(e):4.0%} ({dd(H):.0%}) | {g[-1]-1:+7.0%}")
