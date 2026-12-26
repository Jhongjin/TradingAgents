"""Read-only review of the AI demo trader (2026-12-26): where do the losses come from?

Part A: live trades (record, sampling error, cost, exits, direction skill).
No orders, no paid calls. Bars come from the demo terminal and are cached.
"""
from __future__ import annotations
import json, math, sys
from datetime import datetime, timezone
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import numpy as np
from goldlab import demo_knowledge as kb

OUT = REPO / "logs" / "demo-trader" / "experiments"
SYMS = {"XAUUSD": ("demo-trader", 0.30), "NAS100": ("demo-trader-nas100", 0.90)}


def fetch() -> None:
    import MetaTrader5 as mt5
    from goldlab.mt5_live import to_utc
    from goldlab.mt5_terminal import demo_path
    if not mt5.initialize(path=demo_path()):
        raise SystemExit("demo terminal not reachable")
    try:
        for s in SYMS:
            for name, tf, cnt in (("m5", mt5.TIMEFRAME_M5, 99000), ("h1", mt5.TIMEFRAME_H1, 99000), ("d1", mt5.TIMEFRAME_D1, 9000)):
                r = None
                for c in (cnt, 60000, 30000, 10000, 5000, 2000):
                    if c > cnt: continue
                    r = mt5.copy_rates_from_pos(s, tf, 1, c)
                    if r is not None and len(r): break
                np.savez(OUT / f"review-{name}-{s.lower()}.npz", t=np.array([to_utc(int(x)) for x in r["time"]]), st=r["time"],
                         o=r["open"], h=r["high"], l=r["low"], c=r["close"], sp=r["spread"])
                print(s, name, len(r), datetime.fromtimestamp(int(r["time"][0]), timezone.utc).date(), datetime.fromtimestamp(int(r["time"][-1]), timezone.utc))
            i = mt5.symbol_info(s)
            print(s, "swap", i.swap_mode, i.swap_long, i.swap_short, "point", i.point, "contract", i.trade_contract_size, "3day", i.swap_rollover3days)
            for p in mt5.positions_get(symbol=s) or (): print("OPEN", s, p.type, p.price_open, p.sl, p.tp, p.price_current, p.profit, p.swap)
    finally:
        mt5.shutdown()


def bars(s, name="m5"):
    z = np.load(OUT / f"review-{name}-{s.lower()}.npz")
    return [dict(t=int(a), st=int(b), o=float(o), h=float(h), l=float(l), c=float(c)) for a, b, o, h, l, c in zip(*(z[k] for k in ("t", "st", "o", "h", "l", "c")))]


def sim(b, i, side, entry, risk, reward, sp, *, maxb=None, be=None, trail=None):
    """R from bar i+1; stop first when both hit. be: move the stop to entry after +be R. trail: stop trails best by trail R."""
    sg = 1 if side == "long" else -1
    stop, tgt = entry - sg * risk, entry + sg * reward
    best = 0.0
    end = len(b) - 1
    for j in range(i + 1, end + 1):
        hi, lo = (b[j]["h"], b[j]["l"]) if sg == 1 else (b[j]["h"] + sp, b[j]["l"] + sp)
        adverse, good = (lo, hi) if sg == 1 else (hi, lo)
        if (adverse - stop) * sg <= 0: return (stop - entry) * sg / risk
        if (good - tgt) * sg >= 0: return reward / risk
        best = max(best, (good - entry) * sg / risk)
        if be is not None and best >= be: stop = entry if (entry - stop) * sg > 0 else stop
        if trail is not None and best >= trail:
            ns = entry + sg * (best - trail) * risk
            if (ns - stop) * sg > 0: stop = ns
        if maxb and j - i >= maxb: return (b[j]["c"] + (sp if sg == -1 else 0) - entry) * sg / risk
    return None


def ms(x):
    x = [v for v in x if v is not None]
    if len(x) < 2: return f"n={len(x)}"
    m, sd = np.mean(x), np.std(x, ddof=1)
    return f"n={len(x)} mean={m:+.3f} sd={sd:.2f} t={m/(sd/math.sqrt(len(x))):+.2f} sum={sum(x):+.2f}"


def main():
    if "--fetch" in sys.argv: fetch()
    allr, pooled = [], {}
    for s, (d, _) in SYMS.items():
        base = REPO / "logs" / d
        T = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((base / "trades").glob("*.json"))]
        C = [t for t in T if (t.get("result") or {}).get("r") is not None]
        b = bars(s); idx = {x["t"]: i for i, x in enumerate(b)}
        print(f"\n===== {s}: files {len(T)} closed {len(C)} status", {k: sum(t['status'] == k for t in T) for k in {t['status'] for t in T}})
        print("R", ms([t["result"]["r"] for t in C]), "usd", round(sum(t["result"]["usd"] for t in C), 2))
        for key in ("side", "h1", "session", "setup"):
            g = {}
            for t in C:
                k = {"side": t["plan"]["side"], "session": t["session"], "setup": t["setup"],
                     "h1": "순방향" if (t["plan"]["side"] == "long") == (t["state"]["h1_trend"] == "상승") else "역방향"}[key]
                g.setdefault(k, []).append(t["result"]["r"])
            print(key, {k: (len(v), round(sum(v), 2)) for k, v in g.items()})
        cost = [t["state"]["spread"] / t["plan"]["risk"] for t in C]
        print("spread/R", round(np.mean(cost), 3), "risk/ATR median", round(np.median([t["plan"]["risk"] / t["state"]["atr14_m5"] for t in C]), 2),
              "RR median", round(np.median([t["plan"]["reward"] / t["plan"]["risk"] for t in C]), 2), "minutes med", np.median([t["result"]["minutes"] for t in C]))
        L = [t for t in C if t["result"]["r"] < 0]
        print("losers MFE>=1R", sum((t["result"]["mfe_r"] or 0) >= 1 for t in L), ">=0.5R", sum((t["result"]["mfe_r"] or 0) >= .5 for t in L), "of", len(L),
              "| process", {k: sum((t.get('review') or {}).get('process') == k for t in C) for k in ("좋음", "나쁨", "애매")})
        res = {}
        for t in C:
            ts = int(datetime.strptime(t["state"]["bar_time_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())
            i = idx.get(ts)
            if i is None: print("no bar", t["id"]); continue
            p, sp, a = t["plan"], t["state"]["spread"], t["state"]["atr14_m5"]
            sd, e = p["side"], t["result"]["entry"]
            rk = abs(e - p["stop"]); rw = abs(p["target"] - e)
            op = "short" if sd == "long" else "long"
            oe = e - sp if sd == "long" else e + sp
            v = {"actual": t["result"]["r"], "replay": sim(b, i, sd, e, rk, rw, sp), "BE@1R": sim(b, i, sd, e, rk, rw, sp, be=1.0),
                 "trail1R": sim(b, i, sd, e, rk, rw, sp, trail=1.0), "4h limit": sim(b, i, sd, e, rk, rw, sp, maxb=48), "2h limit": sim(b, i, sd, e, rk, rw, sp, maxb=24),
                 "2/3ATR 4h": sim(b, i, sd, e, 2 * a, 3 * a, sp, maxb=48), "3/4.5ATR 8h": sim(b, i, sd, e, 3 * a, 4.5 * a, sp, maxb=96),
                 "flip same dist": sim(b, i, op, oe, rk, rw, sp), "flip 2/3ATR 4h": sim(b, i, op, oe, 2 * a, 3 * a, sp, maxb=48)}
            for k, x in v.items(): res.setdefault(k, []).append(x); pooled.setdefault(k, []).append(x)
        for k, x in res.items(): print(f"  {k:16s}", ms(x))
        allr += [t["result"]["r"] for t in C]
        SH = [json.loads(x) for x in (base / "shadow.jsonl").read_text(encoding="utf-8").splitlines()]
        def natural(r):
            tr = " ".join(r["triggers"])
            up = sum(k in tr for k in ("고점 돌파", "과매수", "교차(위로)", "상승 추세")); dn = sum(k in tr for k in ("저점 이탈", "과매도", "교차(아래로)", "하락 추세"))
            return "long" if up > dn else "short" if dn > up else None
        ent = [r for r in SH if r["outcome"] == "enter"]; wt = [r for r in SH if r["outcome"] == "wait"]; sk = [r for r in SH if not r["asked"]]
        print("shadow: enter", len(ent), "wait", len(wt), "skipped", len(sk))
        coin = lambda r: (r["long_r"] + r["short_r"]) / 2
        print("  chosen side     ", ms([r[r["action"] + "_r"] for r in ent])); print("  chosen-coin     ", ms([r[r["action"] + "_r"] - coin(r) for r in ent]))
        for nm, g in (("enter", ent), ("wait", wt), ("skipped", sk), ("all", SH)):
            print(f"  follow-coin {nm:8s}", ms([r[natural(r) + "_r"] - coin(r) for r in g if natural(r)]), "| follow R", ms([r[natural(r) + "_r"] for r in g if natural(r)]))
        ws = [(r, "long" if "롱" in (r["setup"] or "") else "short" if "숏" in (r["setup"] or "") else None) for r in wt]
        print("  waited side R   ", ms([r[x + "_r"] for r, x in ws if x]))
        print("  model followed trigger dir:", sum(natural(r) == r["action"] for r in ent), "/", sum(natural(r) is not None for r in ent))
    print("\n===== pooled"); print(ms(allr))
    for k, x in pooled.items(): print(f"  {k:16s}", ms(x), "| diff vs actual", ms([u - w for u, w in zip(x, pooled["actual"]) if u is not None]))
    rng = np.random.default_rng(1); a = np.array(allr); bs = [rng.choice(a, len(a)).mean() for _ in range(20000)]
    print("bootstrap 95% mean R", np.round(np.percentile(bs, [2.5, 97.5]), 3), "P(mean>0)", np.mean(np.array(bs) > 0))
    sd = a.std(ddof=1)
    for e in (.1, .15, .2, .3): print("trades needed for +%.2fR (5%% two-sided, 80%% power):" % e, round((2.80 * sd / e) ** 2))


main()
