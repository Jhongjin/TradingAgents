"""Offline check of the demo trader's market study (read-only, no orders, no paid calls).

1. Multiple testing: the study compares ~100+ trigger rows with random entries. With that many
   rows some look "stable" by luck. Each row gets a Welch t-test against its baseline and a
   Benjamini-Hochberg q-value across all rows the curator is shown (n >= STABLE_N).
2. Machine learning: does a CatBoost model on the same features pick better entries than random,
   out of sample? Expanding walk-forward folds with a 4h gap so a training trade never overlaps
   a test bar.

Run with a throwaway env (CatBoost is not an engine dependency):
  uv run --no-project --python 3.12 --with catboost --with numpy --with MetaTrader5 --with python-dotenv python scripts/goldlab_edge_check.py
Writes logs/demo-trader/experiments/edge-check.json and .md.
"""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import numpy as np  # noqa: E402

from goldlab import demo_knowledge as kb  # noqa: E402

OUT = REPO / "logs" / "demo-trader" / "experiments"
CACHE = OUT / "bars-m5.npz"
SYMBOL = "XAUUSD"


def load_bars(refresh: bool = False) -> list[dict]:
    OUT.mkdir(parents=True, exist_ok=True)
    if CACHE.exists() and not refresh:
        z = np.load(CACHE)
        return [dict(t=int(t), st=int(st), o=o, h=h, l=l, c=c) for t, st, o, h, l, c in zip(z["t"], z["st"], z["o"], z["h"], z["l"], z["c"])]
    import MetaTrader5 as mt5
    from goldlab.demo_trader import _bars
    from goldlab.mt5_live import to_utc
    from goldlab.mt5_terminal import demo_path

    if not mt5.initialize(path=demo_path()):
        raise SystemExit("MT5 demo terminal not reachable")
    try:
        rates = mt5.copy_rates_from_pos(SYMBOL, mt5.TIMEFRAME_M5, 1, 99_000)
    finally:
        mt5.shutdown()
    bars = _bars(rates, to_utc)
    np.savez(CACHE, **{k: np.array([b[k] for b in bars]) for k in ("t", "st", "o", "h", "l", "c")})
    return bars


def welch(x: list[float], y: list[float]) -> tuple[float, float]:
    nx, ny = len(x), len(y)
    mx, my = sum(x) / nx, sum(y) / ny
    vx = sum((v - mx) ** 2 for v in x) / (nx - 1)
    vy = sum((v - my) ** 2 for v in y) / (ny - 1)
    se = math.sqrt(vx / nx + vy / ny) or 1e-12
    t = (mx - my) / se
    return t, math.erfc(abs(t) / math.sqrt(2))


def bh(ps: list[float]) -> list[float]:
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i])
    q = [0.0] * m
    prev = 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        prev = min(prev, ps[i] * m / rank)
        q[i] = prev
    return q


def main() -> None:
    bars = load_bars("--refresh" in sys.argv)
    s = kb.series(bars)
    h1 = kb.h1_trend_series(bars)
    n = len(bars)
    half = bars[n // 2]["t"]
    trig_names = ["2시간 고점 돌파", "2시간 저점 이탈", "RSI 과매수 진입", "RSI 과매도 진입", "EMA20·50 교차(위로)",
                  "EMA20·50 교차(아래로)", "상승 추세 EMA20 눌림", "하락 추세 EMA20 반등", "큰 봉(ATR 2.5배 이상)"]
    sessions = sorted({kb.session_of(b["t"]) for b in bars[::500]})
    events: dict[str, list[float]] = defaultdict(list)
    base: dict[str, list[float]] = defaultdict(list)
    X, YL, YS, T = [], [], [], []
    last_fire: dict[str, int] = {}
    for i in range(300, n - kb.MAX_HOLD_BARS - 1):
        a = s["atr"][i]
        if a <= 0:
            continue
        sess = kb.session_of(bars[i]["t"])
        ctx = [f"세션:{sess}"] + ([f"H1:{h1[i]}"] if h1[i] else [])
        raw = kb.triggers_at(bars, s, i)
        fired = [t for t in raw if i - last_fire.get(t, -10**9) >= kb.REFIRE_BARS]
        for t in fired:
            last_fire[t] = i
        take_base = i % 3 == 0
        if not fired and not take_base:
            continue
        r = {side: kb.bracket(bars, i, side, kb.STOP_ATR * a, kb.TARGET_ATR * a, kb.STUDY_SPREAD) for side in kb.SIDES}
        if r["long"] is None or r["short"] is None:
            continue
        for side in kb.SIDES:
            if take_base:
                base[side].append(r[side])
                for c in ctx:
                    base[f"{side}|{c}"].append(r[side])
            for trig in fired:
                events[f"{trig}|{side}"].append(r[side])
                for c in ctx:
                    events[f"{trig}|{side}|{c}"].append(r[side])
        if take_base:
            c = s["c"]
            hr = datetime.fromtimestamp(bars[i]["t"], timezone.utc).hour
            X.append([s["rsi"][i], a / c[i] * 1e4, (c[i] - s["e20"][i]) / a, (s["e20"][i] - s["e50"][i]) / a,
                      (s["e20"][i] - s["e20"][i - 3]) / a, (c[i] - c[i - 12]) / a, (c[i] - c[i - 48]) / a,
                      (c[i] - max(b["h"] for b in bars[i - 24:i])) / a, (c[i] - min(b["l"] for b in bars[i - 24:i])) / a,
                      (bars[i]["h"] - bars[i]["l"]) / a, hr, sessions.index(sess) if sess in sessions else -1,
                      {"상승": 1, "하락": -1}.get(h1[i] or "", 0)] + [1.0 if t in raw else 0.0 for t in trig_names])
            YL.append(r["long"]); YS.append(r["short"]); T.append(bars[i]["t"])

    # ---- 1. multiple testing -------------------------------------------------
    stats = kb.stats().get("rows", {})
    tested = []
    for k, v in events.items():
        if len(v) < kb.STABLE_N:
            continue
        parts = k.split("|")
        bkey = "|".join([parts[1]] + parts[2:])
        b = base.get(bkey) or base.get(parts[1])
        t, p = welch(v, b)
        tested.append({"key": k, "n": len(v), "edge": round(sum(v) / len(v) - sum(b) / len(b), 3), "t": round(t, 2), "p": p,
                       "stable": bool((stats.get(k) or {}).get("stable"))})
    for row, q in zip(tested, bh([r["p"] for r in tested])):
        row["q"] = q
    tested.sort(key=lambda r: r["p"])

    # ---- 2. CatBoost walk-forward -------------------------------------------
    from catboost import CatBoostRegressor

    X_, YL_, YS_ = np.array(X), np.array(YL), np.array(YS)
    m = len(X_)
    gap = kb.MAX_HOLD_BARS // 3 + 1                  # samples are every 3rd bar
    cuts = [int(m * f) for f in (0.4, 0.55, 0.7, 0.85, 1.0)]
    folds, imp = [], np.zeros(X_.shape[1])
    names = ["rsi", "atr_bp", "dist_e20", "e20_e50", "e20_slope", "ret_1h", "ret_4h", "to_2h_high", "to_2h_low", "bar_range",
             "hour", "session", "h1_trend"] + [f"trig:{t}" for t in trig_names]
    for lo, hi in zip(cuts[:-1], cuts[1:]):
        tr = slice(0, lo - gap)
        te = slice(lo, hi)
        fold = {"train_n": lo - gap, "test_n": hi - lo,
                "test_from": datetime.fromtimestamp(T[lo], timezone.utc).strftime("%Y-%m-%d"),
                "test_to": datetime.fromtimestamp(T[hi - 1], timezone.utc).strftime("%Y-%m-%d")}
        preds = {}
        for side, Y in (("long", YL_), ("short", YS_)):
            mdl = CatBoostRegressor(iterations=400, depth=4, learning_rate=0.03, loss_function="RMSE", verbose=0, random_seed=7)
            mdl.fit(X_[tr], Y[tr])
            imp += mdl.get_feature_importance()
            p = mdl.predict(X_[te])
            preds[side] = p
            y = Y[te]
            top = p >= np.quantile(p, 0.9)
            fold[side] = {"all_avg_r": round(float(y.mean()), 3), "top10_avg_r": round(float(y[top].mean()), 3),
                          "top10_edge": round(float(y[top].mean() - y.mean()), 3), "top10_n": int(top.sum()),
                          "corr": round(float(np.corrcoef(p, y)[0, 1]), 3)}
        best = np.maximum(preds["long"], preds["short"])
        pick = best >= np.quantile(best, 0.9)
        got = np.where(preds["long"] >= preds["short"], YL_[te], YS_[te])[pick]
        rand = (YL_[te].mean() + YS_[te].mean()) / 2
        fold["either_side_top10"] = {"avg_r": round(float(got.mean()), 3), "random_side_avg_r": round(float(rand), 3),
                                     "edge": round(float(got.mean() - rand), 3), "n": int(pick.sum())}
        folds.append(fold)
    imp_rank = sorted(zip(names, (imp / imp.sum() * 100).round(1)), key=lambda x: -x[1])[:10]

    res = {"made_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "bars": n,
           "from": datetime.fromtimestamp(bars[0]["t"], timezone.utc).strftime("%Y-%m-%d"),
           "to": datetime.fromtimestamp(bars[-1]["t"], timezone.utc).strftime("%Y-%m-%d"),
           "rows_tested": len(tested), "rows_q10": sum(1 for r in tested if r["q"] <= 0.10),
           "stable_rows": [r for r in tested if r["stable"]], "top_rows": tested[:12],
           "ml_folds": folds, "ml_importance": imp_rank}
    (OUT / "edge-check.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: res[k] for k in ("bars", "from", "to", "rows_tested", "rows_q10")}, ensure_ascii=False))
    for r in res["stable_rows"]:
        print("STABLE", r["key"], r["n"], r["edge"], "p=%.4f q=%.3f" % (r["p"], r["q"]))
    for r in res["top_rows"]:
        print("TOP", r["key"], r["n"], r["edge"], "p=%.4f q=%.3f" % (r["p"], r["q"]), "stable" if r["stable"] else "")
    for f in folds:
        print("FOLD", json.dumps(f, ensure_ascii=False))
    print("IMP", imp_rank)


if __name__ == "__main__":
    main()
