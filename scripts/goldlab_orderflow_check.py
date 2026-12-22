"""Offline check of Fabio Valentini's three volume-profile setups (user material 12-22).

What can be tested here: the *location* half of each setup — opening-range / prior-day value area
from a volume profile, breakout, pullback, failed breakout. What cannot: the *trigger* half (large
market orders, absorption). CFD broker data has tick counts, not traded volume or aggressor side,
so every trade below is the setup without its order-flow confirmation. If the location alone shows
nothing, the order-flow part would have to carry the whole edge, and we cannot see it.

  IVB      NY 09:30-10:00 ET range + profile. First M5 close outside after 10:00 (until 12:00).
           chase: enter at that close. fabio: wait for a return to VAH..POC (long) / VAL..POC
           (short), limit at the VA edge, stop on the other VA edge, target 2R / 2.5R.
  TREND    Prior NY session (09:30-16:00) value area. From 09:50 ET: first close outside VA =
           push 1, no chase; after a pullback, a close beyond push 1's extreme = entry; stop at the
           pullback extreme, target 2.5R.
  MEANREV  London (03:00-08:00 ET), prior NY value area. Close outside VA, then close back inside
           = failed breakout; enter toward the POC, stop beyond the excursion, target POC.
All trades flat by 16:00 ET (no overnight). Baseline: same moment, same stop/target distances,
both directions averaged (= a coin flip with this geometry). Welch t + BH q over all rows.

  uv run --no-project --python 3.12 --with numpy --with MetaTrader5 --with python-dotenv --with tzdata python scripts/goldlab_orderflow_check.py
"""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import numpy as np  # noqa: E402

OUT = REPO / "logs" / "demo-trader" / "experiments"
NY = ZoneInfo("America/New_York")
SPREAD = {"NAS100": 0.90, "XAUUSD": 0.30}
BINS = 40


def load(symbol: str) -> list[dict]:
    cache = OUT / f"bars-m5v-{symbol.lower()}.npz"
    if cache.exists() and "--refresh" not in sys.argv:
        z = np.load(cache)
        return [dict(t=int(t), o=o, h=h, l=l, c=c, v=float(v)) for t, o, h, l, c, v in zip(z["t"], z["o"], z["h"], z["l"], z["c"], z["v"])]
    from dotenv import load_dotenv
    load_dotenv(REPO / ".env")
    import MetaTrader5 as mt5
    from goldlab.mt5_live import to_utc
    from goldlab.mt5_terminal import demo_path

    if not mt5.initialize(path=demo_path()):
        raise SystemExit("MT5 demo terminal not reachable")
    try:
        rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M5, 1, 99_000)
    finally:
        mt5.shutdown()
    bars = [dict(t=to_utc(int(r["time"])), o=float(r["open"]), h=float(r["high"]), l=float(r["low"]),
                 c=float(r["close"]), v=float(r["tick_volume"])) for r in rates]
    OUT.mkdir(parents=True, exist_ok=True)
    np.savez(cache, **{k: np.array([b[k] for b in bars]) for k in ("t", "o", "h", "l", "c", "v")})
    return bars


def profile(seg: list[dict]) -> tuple[float, float, float] | None:
    """(VAL, POC, VAH) from tick volume spread evenly over each bar's range."""
    lo, hi = min(b["l"] for b in seg), max(b["h"] for b in seg)
    if hi <= lo:
        return None
    w = (hi - lo) / BINS
    vol = [0.0] * BINS
    for b in seg:
        a, z = int((b["l"] - lo) / w), min(BINS - 1, int((b["h"] - lo) / w))
        for k in range(a, z + 1):
            vol[k] += b["v"] / (z - a + 1)
    poc = max(range(BINS), key=lambda k: vol[k])
    a = z = poc
    tot, acc = sum(vol), vol[poc]
    while acc < 0.7 * tot:
        up = vol[z + 1] if z + 1 < BINS else -1
        dn = vol[a - 1] if a > 0 else -1
        if up >= dn:
            z += 1
            acc += up
        else:
            a -= 1
            acc += dn
    return lo + a * w, lo + (poc + 0.5) * w, lo + (z + 1) * w


def sim(bars: list[dict], i: int, side: str, entry: float, stop: float, target: float, end: int,
        spread: float, same_bar: bool = False) -> float | None:
    """R of a bracket. Prices are bid; a long pays the spread on entry, a short on exit.
    ``same_bar``: the fill happened inside bar i, so a stop touch in bar i counts."""
    risk = abs(entry - stop)
    if risk <= 0 or end <= i:
        return None
    if side == "long":
        e = entry + spread
        sl, tp = stop, e + (target - entry)
        for j in range(i if same_bar else i + 1, end + 1):
            if bars[j]["l"] <= sl:
                return (sl - e) / risk
            if j > i and bars[j]["h"] >= tp:
                return (tp - e) / risk
        return (bars[end]["c"] - e) / risk
    sl, tp = stop, target
    for j in range(i if same_bar else i + 1, end + 1):
        if bars[j]["h"] + spread >= sl:
            return (entry - sl) / risk
        if j > i and bars[j]["l"] + spread <= tp:
            return (entry - tp) / risk
    return (entry - bars[end]["c"] - spread) / risk


def base(bars, i, entry, stop, target, end, spread, same_bar=False) -> float | None:
    """Coin-flip baseline: same moment, same distances, both sides averaged."""
    d_s, d_t = abs(entry - stop), abs(target - entry)
    lr = sim(bars, i, "long", entry, entry - d_s, entry + d_t, end, spread, same_bar)
    sr = sim(bars, i, "short", entry, entry + d_s, entry - d_t, end, spread, same_bar)
    return None if lr is None or sr is None else (lr + sr) / 2


def sessions(bars: list[dict]) -> dict:
    """NY date -> {'idx': [(i, minutes since midnight ET)]}"""
    days = defaultdict(list)
    for i, b in enumerate(bars):
        dt = datetime.fromtimestamp(b["t"], timezone.utc).astimezone(NY)
        if dt.weekday() < 5:
            days[dt.date()].append((i, dt.hour * 60 + dt.minute))
    return days


def run(symbol: str) -> dict:
    bars = load(symbol)
    sp = SPREAD[symbol]
    days = sessions(bars)
    keys = sorted(days)
    rows: dict[str, list[tuple[float, float, int]]] = defaultdict(list)   # name -> (R, baseline, day#)
    prev_va = None
    for dn, d in enumerate(keys):
        idx = days[d]
        m = {mm: i for i, mm in idx}
        ny = [i for i, mm in idx if 570 <= mm < 960]
        end = max((i for i, mm in idx if mm < 960), default=None)
        # ---- IVB ----
        orb = [bars[m[mm]] for mm in range(570, 600, 5) if mm in m]
        if len(orb) == 6 and end is not None:
            H, L = max(b["h"] for b in orb), min(b["l"] for b in orb)
            pf = profile(orb)
            if pf:
                val, poc, vah = pf
                for i, mm in idx:
                    if not (600 <= mm < 720):
                        continue
                    c = bars[i]["c"]
                    side = "long" if c > H else "short" if c < L else None
                    if not side:
                        continue
                    # chase
                    st, rk = (val, c - val) if side == "long" else (vah, vah - c)
                    if rk > 0:
                        for tm in (2.0, 2.5):
                            tg = c + tm * rk if side == "long" else c - tm * rk
                            r = sim(bars, i, side, c, st, tg, end, sp)
                            b0 = base(bars, i, c, st, tg, end, sp)
                            if r is not None and b0 is not None:
                                rows[f"IVB 추격 {tm}R"].append((r, b0, dn))
                    # fabio: limit at the VA edge after a return, invalid beyond the far edge
                    lim, stp = (vah, val) if side == "long" else (val, vah)
                    rk = abs(lim - stp)
                    for j in range(i + 1, end):
                        bj = bars[j]
                        if (side == "long" and bj["c"] < val) or (side == "short" and bj["c"] > vah):
                            break
                        hit = bj["l"] <= lim - sp if side == "long" else bj["h"] >= lim
                        if hit and rk > 0:
                            for tm in (2.0, 2.5):
                                tg = lim + tm * rk if side == "long" else lim - tm * rk
                                r = sim(bars, j, side, lim, stp, tg, end, sp, same_bar=True)
                                b0 = base(bars, j, lim, stp, tg, end, sp, same_bar=True)
                                if r is not None and b0 is not None:
                                    rows[f"IVB 되돌림(파비오) {tm}R"].append((r, b0, dn))
                            break
                    break
        # ---- TREND and MEANREV use the previous NY session's value area ----
        if prev_va and end is not None:
            val, poc, vah = prev_va
            # trend
            push = None   # (side, extreme, pulled_back_extreme)
            for i, mm in idx:
                if not (590 <= mm < 930):
                    continue
                b = bars[i]
                if push is None:
                    if b["c"] > vah:
                        push = ["long", b["h"], None]
                    elif b["c"] < val:
                        push = ["short", b["l"], None]
                    continue
                side, ext, pb = push
                if side == "long":
                    if pb is None and b["c"] < bars[i - 1]["c"]:
                        pb = b["l"]
                    elif pb is None:
                        ext = max(ext, b["h"])
                    else:
                        pb = min(pb, b["l"])
                        if b["c"] > ext:
                            rk = b["c"] - pb
                            if rk > 0:
                                tg = b["c"] + 2.5 * rk
                                r, b0 = sim(bars, i, "long", b["c"], pb, tg, end, sp), base(bars, i, b["c"], pb, tg, end, sp)
                                if r is not None and b0 is not None:
                                    rows["추세 두번째 밀기 2.5R"].append((r, b0, dn))
                            break
                else:
                    if pb is None and b["c"] > bars[i - 1]["c"]:
                        pb = b["h"]
                    elif pb is None:
                        ext = min(ext, b["l"])
                    else:
                        pb = max(pb, b["h"])
                        if b["c"] < ext:
                            rk = pb - b["c"]
                            if rk > 0:
                                tg = b["c"] - 2.5 * rk
                                r, b0 = sim(bars, i, "short", b["c"], pb, tg, end, sp), base(bars, i, b["c"], pb, tg, end, sp)
                                if r is not None and b0 is not None:
                                    rows["추세 두번째 밀기 2.5R"].append((r, b0, dn))
                            break
                push = [side, ext, pb]
            # mean reversion in London
            lend = max((i for i, mm in idx if mm < 480), default=None)
            out = None   # (side_to_trade, excursion extreme)
            for i, mm in idx:
                if not (180 <= mm < 480) or lend is None:
                    continue
                b = bars[i]
                if out is None:
                    if b["c"] > vah:
                        out = ["short", b["h"]]
                    elif b["c"] < val:
                        out = ["long", b["l"]]
                    continue
                side, ex = out
                ex = max(ex, b["h"]) if side == "short" else min(ex, b["l"])
                back = val <= b["c"] <= vah
                if back:
                    c = b["c"]
                    if (side == "long" and poc > c) or (side == "short" and poc < c):
                        r = sim(bars, i, side, c, ex, poc, lend, sp)
                        b0 = base(bars, i, c, ex, poc, lend, sp)
                        if r is not None and b0 is not None:
                            rows["평균회귀 런던 실패돌파→POC"].append((r, b0, dn))
                    break
                out = [side, ex]
        seg = [bars[i] for i in ny]
        prev_va = profile(seg) if len(seg) >= 60 else prev_va
    return {"bars": len(bars), "days": len(keys), "first": keys[0].isoformat(), "last": keys[-1].isoformat(), "rows": rows}


def welch(x, y):
    nx, ny = len(x), len(y)
    mx, my = sum(x) / nx, sum(y) / ny
    vx = sum((v - mx) ** 2 for v in x) / (nx - 1)
    vy = sum((v - my) ** 2 for v in y) / (ny - 1)
    se = math.sqrt(vx / nx + vy / ny) or 1e-12
    return math.erfc(abs((mx - my) / se) / math.sqrt(2))


def bh(ps):
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i])
    q, prev = [0.0] * m, 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        prev = min(prev, ps[i] * m / rank)
        q[i] = prev
    return q


def main() -> None:
    table, meta = [], {}
    for sym in ("NAS100", "XAUUSD"):
        res = run(sym)
        meta[sym] = {k: res[k] for k in ("bars", "days", "first", "last")}
        for name, lst in res["rows"].items():
            r = [a for a, _, _ in lst]
            b0 = [b for _, b, _ in lst]
            half = len(lst) // 2
            e1 = sum(a - b for a, b, _ in lst[:half]) / max(1, half)
            e2 = sum(a - b for a, b, _ in lst[half:]) / max(1, len(lst) - half)
            table.append(dict(symbol=sym, row=name, n=len(lst), mean_r=sum(r) / len(r), base_r=sum(b0) / len(b0),
                              edge=sum(r) / len(r) - sum(b0) / len(b0), edge_1st=e1, edge_2nd=e2,
                              win=sum(1 for a in r if a > 0) / len(r), p=welch(r, b0) if len(r) > 2 else 1.0))
    for row, q in zip(table, bh([t["p"] for t in table])):
        row["q"] = q
        row["stable"] = row["n"] >= 50 and row["q"] <= 0.10 and row["edge_1st"] * row["edge_2nd"] > 0
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "orderflow-check.json").write_text(json.dumps({"meta": meta, "rows": table}, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["| 종목 | 셋업 | n | 평균 R | 동전 기준 R | 차이 | 앞/뒤 | q | 안정 |", "|---|---|---|---|---|---|---|---|---|"]
    for t in table:
        lines.append(f"| {t['symbol']} | {t['row']} | {t['n']} | {t['mean_r']:+.3f} | {t['base_r']:+.3f} | {t['edge']:+.3f} | "
                      f"{t['edge_1st']:+.2f}/{t['edge_2nd']:+.2f} | {t['q']:.2f} | {'예' if t['stable'] else '아니오'} |")
    (OUT / "orderflow-check.md").write_text("\n".join([f"# 파비오 거래량 분포 셋업 오프라인 검사 — {datetime.now().isoformat(timespec='minutes')}",
                                                       json.dumps(meta, ensure_ascii=False), ""] + lines) + "\n", encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
