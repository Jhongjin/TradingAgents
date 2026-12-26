"""The demo trader's knowledge base: what it has measured, what it believes, and why.

The engine in ``demo_trader`` decides and reviews; this module is where that turns into
knowledge the next decision can use. Four layers, each with a clear owner:

1. **Market study (code, free).** Every trigger the engine asks about is replayed over the
   M5 history the demo terminal holds (about a year): what a fixed bracket (stop 2 ATR,
   target 3 ATR, at most 4 hours, spread paid) would have made, long and short, against the
   same bracket entered at random times. Split into first and second half, so an edge that
   only shows in one half is not called stable.
2. **Shadow outcomes (code, free).** Every live trigger, asked or not, and every "wait"
   answer is scored later with the same bracket. A wait that keeps missing clean moves is a
   lesson too, and it costs no order.
3. **Wiki (strong model, gated by code).** Setup pages, rules and open hypotheses, written by
   the reviewer model from the numbers above. Code checks every claim: a rule must cite a
   closed trade or a stat key that exists; a setup may be called 유효 or 버림 only with
   five live trades or a stable study row behind it; otherwise it stays 관찰 중.
4. **Retrieval (code).** Before each decision the decider gets the study rows for the
   triggers that fired, the matching setup pages, the three most similar past trades and the
   open hypotheses, in a few hundred tokens.

Everything lives under ``<data_dir>/knowledge.json`` and ``<data_dir>/wiki/`` as plain files.
No account number, login or server name is written here or sent to a model.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

KST = timezone(timedelta(hours=9))
STOP_ATR = 2.0
TARGET_ATR = 3.0
MAX_HOLD_BARS = 48            # four hours of M5
STUDY_SPREAD = 0.30           # typical demo XAUUSD spread, in price
MIN_ROW_N = 10
REFIRE_BARS = 6               # one event per trigger per 30 minutes in the study
STABLE_N = 50
STABLE_EDGE = 0.10
STABLE_Q = 0.10               # Benjamini-Hochberg false-discovery limit over all rows with n >= STABLE_N
LIVE_PROOF_N = 5
STUDY_MAX_AGE_DAYS = 7
SHADOW_EVERY_MINUTES = 30
MAX_SETUPS = 15
MAX_HYPOTHESES = 10
MAX_RULES = 10
SIDES = ("long", "short")
# Logic v2 (operator approved 2026-12-26): trade only with the H1 trend, bracket and holding time
# fixed by code, and a no-AI control that takes every such signal, so the model's choices are measured
V2_STOP_ATR = 3.0
V2_TARGET_ATR = 4.5
V2_HOLD_BARS = 96             # eight hours of M5
V2_CHECKPOINTS = (100, 300)   # closed AI trades, all symbols together: interim look, then the verdict
_UP = ("2시간 고점 돌파", "RSI 과매수 진입", "EMA20·50 교차(위로)", "상승 추세 EMA20 눌림")
_DOWN = ("2시간 저점 이탈", "RSI 과매도 진입", "EMA20·50 교차(아래로)", "하락 추세 EMA20 반등")


def _dir() -> Path:
    from .demo_trader import data_dir

    d = data_dir()
    for sub in ("wiki", "wiki/setups", "wiki/trades", "wiki/stats"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    return d


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read(name: str, default: Any) -> Any:
    p = _dir() / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(name: str, obj: Any) -> None:
    p = _dir() / name
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


# --------------------------------------------------------------------------
# indicator series and triggers over a whole history (pure)
# --------------------------------------------------------------------------
def _ema_series(values: Sequence[float], n: int) -> list[float]:
    a, out = 2 / (n + 1), []
    for i, v in enumerate(values):
        out.append(v if i == 0 else a * v + (1 - a) * out[-1])
    return out


def series(bars: Sequence[Mapping[str, float]]) -> dict[str, list[float]]:
    """EMA20/50, RSI14 (simple averages, as ``demo_trader.rsi``) and ATR14 for every bar."""

    c = [b["c"] for b in bars]
    n = len(bars)
    rsi = [50.0] * n
    up = dn = 0.0
    diffs = [0.0] + [c[i] - c[i - 1] for i in range(1, n)]
    for i in range(1, n):
        d = diffs[i]
        up += max(d, 0.0)
        dn += max(-d, 0.0)
        if i > 14:
            old = diffs[i - 14]
            up -= max(old, 0.0)
            dn -= max(-old, 0.0)
        if i >= 14:
            u, w = up / 14, dn / 14
            rsi[i] = 100.0 if w <= 1e-12 else 100 - 100 / (1 + u / w)
    tr = [bars[0]["h"] - bars[0]["l"]] + [max(bars[i]["h"] - bars[i]["l"], abs(bars[i]["h"] - c[i - 1]), abs(bars[i]["l"] - c[i - 1])) for i in range(1, n)]
    atr = [0.0] * n
    s = 0.0
    for i in range(n):
        s += tr[i]
        if i >= 14:
            s -= tr[i - 14]
        if i >= 14:
            atr[i] = s / 14
    return {"c": c, "e20": _ema_series(c, 20), "e50": _ema_series(c, 50), "rsi": rsi, "atr": atr}


def triggers_at(bars: Sequence[Mapping[str, float]], s: Mapping[str, list[float]], i: int) -> list[str]:
    """The trigger names at bar ``i``. ``demo_trader.triggers`` is this on the last bar."""

    if i < 25:
        return []
    last, prev = bars[i], bars[i - 1]
    prior = bars[i - 24:i]
    e20, e50, r, a = s["e20"], s["e50"], s["rsi"], s["atr"][i]
    out = []
    if last["c"] > max(b["h"] for b in prior):
        out.append("2시간 고점 돌파")
    if last["c"] < min(b["l"] for b in prior):
        out.append("2시간 저점 이탈")
    if r[i] >= 72 > r[i - 1]:
        out.append("RSI 과매수 진입")
    if r[i] <= 28 < r[i - 1]:
        out.append("RSI 과매도 진입")
    if (e20[i] - e50[i]) * (e20[i - 1] - e50[i - 1]) < 0:
        out.append("EMA20·50 교차(" + ("위로" if e20[i] > e50[i] else "아래로") + ")")
    if e20[i] > e50[i] and last["l"] <= e20[i] < last["c"] and prev["c"] > e20[i - 1]:
        out.append("상승 추세 EMA20 눌림")
    if e20[i] < e50[i] and last["h"] >= e20[i] > last["c"] and prev["c"] < e20[i - 1]:
        out.append("하락 추세 EMA20 반등")
    if a > 0 and last["h"] - last["l"] >= 2.5 * a:
        out.append("큰 봉(ATR 2.5배 이상)")
    return out


def signal_side(fired: Sequence[str]) -> str | None:
    """The direction the triggers themselves point to; None when they disagree or have none (a big bar)."""

    d = sum(t in _UP for t in fired) - sum(t in _DOWN for t in fired)
    return "long" if d > 0 else "short" if d < 0 else None


def h1_trend_series(bars: Sequence[Mapping[str, float]]) -> list[str | None]:
    """H1 trend (EMA20 vs EMA50 of hourly closes) known at each M5 bar: completed hours only."""

    out: list[str | None] = []
    e20 = e50 = None
    cur_hour, cur_close, hours = None, None, 0
    trend = None
    a20, a50 = 2 / 21, 2 / 51
    for b in bars:
        h = int(b.get("st", b["t"])) // 3600
        if cur_hour is not None and h != cur_hour:
            e20 = cur_close if e20 is None else a20 * cur_close + (1 - a20) * e20
            e50 = cur_close if e50 is None else a50 * cur_close + (1 - a50) * e50
            hours += 1
            trend = ("상승" if e20 > e50 else "하락") if hours >= 50 else None
        cur_hour, cur_close = h, b["c"]
        out.append(trend)
    return out


def session_of(t_utc: int) -> str:
    from .demo_trader import session_name

    return session_name(datetime.fromtimestamp(int(t_utc), timezone.utc).hour)


def bracket(bars: Sequence[Mapping[str, float]], i: int, side: str, risk: float, reward: float,
            spread: float, max_bars: int = MAX_HOLD_BARS) -> float | None:
    """R of a stop/target bracket entered at the close of bar ``i``. Bars are bid prices; a long
    buys at the ask and a short closes at the ask. Both levels in one bar count as the stop.
    ``None`` when the history ends before the trade could finish."""

    out = bracket_exit(bars, i, side, risk, reward, spread, max_bars)
    return None if out is None else out[0]


def bracket_exit(bars: Sequence[Mapping[str, float]], i: int, side: str, risk: float, reward: float,
                 spread: float, max_bars: int = MAX_HOLD_BARS) -> tuple[float, int] | None:
    """``bracket`` plus the index of the bar it ended on."""

    n = len(bars)
    if risk <= 0 or i + max_bars >= n:
        return None
    c = bars[i]["c"]
    if side == "long":
        entry = c + spread
        sl, tp = entry - risk, entry + reward
        for j in range(i + 1, i + 1 + max_bars):
            if bars[j]["l"] <= sl:
                return -1.0, j
            if bars[j]["h"] >= tp:
                return reward / risk, j
        return (bars[i + max_bars]["c"] - entry) / risk, i + max_bars
    entry = c
    sl, tp = entry + risk, entry - reward
    for j in range(i + 1, i + 1 + max_bars):
        if bars[j]["h"] + spread >= sl:
            return -1.0, j
        if bars[j]["l"] + spread <= tp:
            return reward / risk, j
    return (entry - (bars[i + max_bars]["c"] + spread)) / risk, i + max_bars


# --------------------------------------------------------------------------
# 1. market study
# --------------------------------------------------------------------------
def _agg(samples: Sequence[tuple[bool, float]]) -> dict[str, Any]:
    n = len(samples)
    rs = [r for _, r in samples]
    a = [r for first, r in samples if first]
    b = [r for first, r in samples if not first]
    avg = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
    return {"n": n, "avg_r": avg(rs), "target_share": round(sum(1 for r in rs if r >= TARGET_ATR / STOP_ATR - 1e-9) / n, 3) if n else None,
            "avg_r_a": avg(a), "avg_r_b": avg(b), "n_a": len(a), "n_b": len(b)}


def welch_p(x: Sequence[float], y: Sequence[float]) -> float:
    """Two-sided p of mean(x) != mean(y), Welch t with a normal tail (n >= 50 here). Overlapping
    trades make it optimistic, so it is a floor on luck, not proof."""

    nx, ny = len(x), len(y)
    if nx < 2 or ny < 2:
        return 1.0
    mx, my = sum(x) / nx, sum(y) / ny
    vx = sum((v - mx) ** 2 for v in x) / (nx - 1)
    vy = sum((v - my) ** 2 for v in y) / (ny - 1)
    se = math.sqrt(vx / nx + vy / ny)
    return 1.0 if se <= 0 else math.erfc(abs(mx - my) / se / math.sqrt(2))


def bh_q(ps: Sequence[float]) -> list[float]:
    """Benjamini-Hochberg q-values: with ~100 rows some look good by luck; q says how likely."""

    m = len(ps)
    q = [1.0] * m
    prev = 1.0
    for rank, i in zip(range(m, 0, -1), sorted(range(m), key=lambda j: ps[j], reverse=True)):
        prev = min(prev, ps[i] * m / rank)
        q[i] = prev
    return q


def study(bars: Sequence[Mapping[str, float]], *, spread: float | None = None, baseline_every: int = 3) -> dict[str, Any]:
    """Replay every trigger over ``bars`` (dicts with t, st, o, h, l, c, oldest first)."""

    if spread is None:
        spread = _spread()
    s = series(bars)
    h1 = h1_trend_series(bars)
    n = len(bars)
    half = bars[n // 2]["t"] if n else 0
    events: dict[str, list[tuple[bool, float]]] = defaultdict(list)
    base: dict[str, list[tuple[bool, float]]] = defaultdict(list)
    fired_bars = 0
    last_fire: dict[str, int] = {}
    for i in range(300, n - MAX_HOLD_BARS - 1):
        a = s["atr"][i]
        if a <= 0:
            continue
        first = bars[i]["t"] < half
        ctx = [f"세션:{session_of(bars[i]['t'])}"] + ([f"H1:{h1[i]}"] if h1[i] else [])
        # the same trigger on neighbouring bars is one event, not several: count it once per 30 minutes
        fired = [t for t in triggers_at(bars, s, i) if i - last_fire.get(t, -10**9) >= REFIRE_BARS]
        for t in fired:
            last_fire[t] = i
        take_base = i % baseline_every == 0
        if not fired and not take_base:
            continue
        for side in SIDES:
            r = bracket(bars, i, side, STOP_ATR * a, TARGET_ATR * a, spread)
            if r is None:
                continue
            if take_base:
                base[side].append((first, r))
                for c in ctx:
                    base[f"{side}|{c}"].append((first, r))
            for trig in fired:
                events[f"{trig}|{side}"].append((first, r))
                for c in ctx:
                    events[f"{trig}|{side}|{c}"].append((first, r))
        fired_bars += bool(fired)
    baseline = {k: _agg(v) for k, v in base.items()}
    rows = {}
    for k, v in events.items():
        if len(v) < MIN_ROW_N:
            continue
        g = _agg(v)
        parts = k.split("|")
        bkey = "|".join([parts[1]] + parts[2:])
        b = baseline.get(bkey) or baseline.get(parts[1]) or {}
        edge = lambda x, y: round(x - y, 3) if x is not None and y is not None else None  # noqa: E731
        g["edge"] = edge(g["avg_r"], b.get("avg_r"))
        g["edge_a"] = edge(g["avg_r_a"], b.get("avg_r_a"))
        g["edge_b"] = edge(g["avg_r_b"], b.get("avg_r_b"))
        g["split_ok"] = bool(g["n"] >= STABLE_N and g["n_a"] >= 10 and g["n_b"] >= 10
                             and g["edge_a"] is not None and g["edge_b"] is not None
                             and g["edge_a"] * g["edge_b"] > 0 and abs(g["edge_a"]) >= STABLE_EDGE and abs(g["edge_b"]) >= STABLE_EDGE)
        bs = base.get(bkey) or base.get(parts[1]) or []
        g["p"] = round(welch_p([r for _, r in v], [r for _, r in bs]), 4) if g["n"] >= STABLE_N else None
        g["q"] = None
        rows[k] = g
    tested = [k for k, g in rows.items() if g["p"] is not None]
    for k, q in zip(tested, bh_q([rows[k]["p"] for k in tested])):
        rows[k]["q"] = round(q, 3)
    for g in rows.values():
        # stable = same sign in both halves AND not one of the rows that look good by luck among many
        g["stable"] = bool(g["split_ok"] and g["q"] is not None and g["q"] <= STABLE_Q)
    fmt = lambda t: datetime.fromtimestamp(int(t), timezone.utc).strftime("%Y-%m-%d")  # noqa: E731
    return {"meta": {"made_at": _now(), "bars": n, "from": fmt(bars[0]["t"]) if n else None, "to": fmt(bars[-1]["t"]) if n else None,
                     "split_at": fmt(half) if n else None, "trigger_bars": fired_bars,
                     "bracket": f"손절 ATR {STOP_ATR:g}배 · 목표 ATR {TARGET_ATR:g}배 · 최대 {MAX_HOLD_BARS * 5 // 60}시간 · 스프레드 {spread} 포함"},
            "baseline": baseline, "rows": rows}


def _spread(symbol: str | None = None) -> float:
    from .demo_trader import typical_spread

    return typical_spread(symbol)


def stats() -> dict[str, Any]:
    return _read("trigger-stats.json", {})


def study_is_stale() -> bool:
    made = (stats().get("meta") or {}).get("made_at")
    if not made:
        return True
    return datetime.now(timezone.utc) - datetime.fromisoformat(made) > timedelta(days=STUDY_MAX_AGE_DAYS)


def run_study(mt5: Any, symbol: str, to_utc: Any, *, log: Any = print) -> dict[str, Any] | None:
    from .demo_trader import _bars

    rates = None
    for n in (99_000, 50_000, 20_000):           # the terminal's limit is maxbars, counted from bar 0
        rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M5, 1, n)
        if rates is not None and len(rates) > 2000:
            break
    if rates is None or len(rates) < 2000:
        log("지식: 과거 5분봉을 충분히 읽지 못해 시장 연구를 건너뜀")
        return None
    bars = _bars(rates, to_utc)
    out = study(bars, spread=_spread(symbol))
    _write("trigger-stats.json", out)
    cut = regate()
    if cut:
        log(f"지식: 새 연구로 기존 위키 재검사 — {len(cut)}건 조정")
    render_wiki()
    m = out["meta"]
    log(f"지식: 시장 연구 갱신 — 5분봉 {m['bars']:,}개 ({m['from']}~{m['to']}), 트리거 칸 {len(out['rows'])}개, 안정 {sum(1 for r in out['rows'].values() if r['stable'])}개")
    return out


# --------------------------------------------------------------------------
# 2. live events and their shadow outcomes
# --------------------------------------------------------------------------
def record_event(m5: Sequence[Mapping[str, float]], tick: Any, fired: Sequence[str], *, asked: bool, why_not: str | None, dry_run: bool,
                 v2_side: str | None = None, legacy_open: bool = False) -> None:
    """``v2_side``: the direction logic v2 would trade here (None = not a v2 signal). ``legacy_open``:
    a v1 trade still held the symbol, so neither the AI nor the control may count this signal."""

    from .demo_trader import append_jsonl, atr, kst_day

    last = m5[-1]
    append_jsonl("events.jsonl", {"at": _now(), "day": kst_day(), "st": int(last["st"]), "t": int(last["t"]),
                                  "triggers": list(fired), "close": round(last["c"], 2), "atr": round(atr(m5), 3),
                                  "spread": round(float(tick.ask) - float(tick.bid), 3) if tick is not None else _spread(),
                                  "session": session_of(last["t"]), "asked": asked, "why_not": why_not, "dry_run": dry_run,
                                  "v2_side": v2_side, "legacy_open": legacy_open})


def update_shadow(mt5: Any, symbol: str, *, force: bool = False) -> int:
    """Score events old enough to have finished, from the M5 bars the terminal still holds."""

    from .demo_trader import _bars, append_jsonl, read_jsonl

    state = _read("shadow-state.json", {})
    last = state.get("ran_at")
    if not force and last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(minutes=SHADOW_EVERY_MINUTES):
        return 0
    done = {r.get("st") for r in read_jsonl("shadow.jsonl")}
    todo = [e for e in read_jsonl("events.jsonl") if e.get("st") not in done and not e.get("dry_run")]
    _write("shadow-state.json", {"ran_at": _now()})
    if not todo:
        return 0
    bars = _bars(mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M5, 1, 3000))
    index = {int(b["st"]): i for i, b in enumerate(bars)}
    decisions = {}
    for d in read_jsonl("decisions.jsonl"):
        if not d.get("dry_run"):
            decisions[d.get("bar")] = d
    n = 0
    for e in todo:
        i = index.get(int(e["st"]))
        if i is None:
            continue
        risk, reward = STOP_ATR * e["atr"], TARGET_ATR * e["atr"]
        lr = bracket(bars, i, "long", risk, reward, e.get("spread") or _spread())
        sr = bracket(bars, i, "short", risk, reward, e.get("spread") or _spread())
        if lr is None or sr is None:
            continue
        v2 = {}
        if e.get("v2_side"):
            hit = bracket_exit(bars, i, e["v2_side"], V2_STOP_ATR * e["atr"], V2_TARGET_ATR * e["atr"], e.get("spread") or _spread(), V2_HOLD_BARS)
            if hit is None:
                continue                      # not eight hours old yet: score it on a later pass
            v2 = {"day": e["day"], "v2_side": e["v2_side"], "v2_r": round(hit[0], 3), "v2_exit_st": int(bars[hit[1]]["st"]), "legacy_open": bool(e.get("legacy_open"))}
        bar_label = datetime.fromtimestamp(int(e["t"]), timezone.utc).strftime("%Y-%m-%d %H:%M")
        d = decisions.get(bar_label) or {}
        ans = d.get("answer") or {}
        append_jsonl("shadow.jsonl", {"st": e["st"], "t": e["t"], "bar": bar_label, "triggers": e["triggers"], "session": e["session"],
                                      "asked": e["asked"], "why_not": e.get("why_not"), "outcome": d.get("outcome"),
                                      "action": ans.get("action"), "setup": ans.get("setup"),
                                      "long_r": round(lr, 2), "short_r": round(sr, 2), **v2})
        n += 1
    return n


def control_run(rows: Sequence[Mapping[str, Any]], *, max_trades: int, max_losses: int) -> list[Mapping[str, Any]]:
    """The no-AI control: every v2 signal is taken when the control itself is flat, under the same
    one-position rule and daily limits as the engine. Pure code over scored signals, no orders."""

    out: list[Mapping[str, Any]] = []
    busy_until = -1
    per_day: dict[str, list[float]] = defaultdict(list)
    for r in sorted((r for r in rows if r.get("v2_side") and not r.get("legacy_open")), key=lambda r: r["st"]):
        day = per_day[r["day"]]
        if r["st"] < busy_until or len(day) >= max_trades or sum(x < 0 for x in day) >= max_losses:
            continue
        out.append(r)
        day.append(r["v2_r"])
        busy_until = r["v2_exit_st"]
    return out


def _r_line(rs: Sequence[float]) -> dict[str, Any]:
    n = len(rs)
    if not n:
        return {"n": 0, "wins": 0, "total_r": 0.0, "avg_r": None, "se": None}
    m = sum(rs) / n
    se = math.sqrt(sum((x - m) ** 2 for x in rs) / (n - 1) / n) if n > 1 else None
    return {"n": n, "wins": sum(x > 0 for x in rs), "total_r": round(sum(rs), 2), "avg_r": round(m, 3), "se": None if se is None else round(se, 3)}


def evaluation(trades: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]], *, max_trades: int, max_losses: int) -> dict[str, Any]:
    """Logic v2 so far: the AI's closed trades, the no-AI control, and signals the AI took against
    signals it passed on (all three in R; the last two scored by the same bracket)."""

    live = [r for r in rows if r.get("v2_side") and not r.get("legacy_open")]
    return {"ai": _r_line([t["result"]["r"] for t in trades if t.get("logic") == "v2" and (t.get("result") or {}).get("r") is not None]),
            "control": _r_line([r["v2_r"] for r in control_run(rows, max_trades=max_trades, max_losses=max_losses)]),
            "taken": _r_line([r["v2_r"] for r in live if r.get("outcome") == "enter"]),
            "passed": _r_line([r["v2_r"] for r in live if r.get("outcome") == "wait"])}


def shadow_summary() -> dict[str, Any]:
    from .demo_trader import read_jsonl

    rows = read_jsonl("shadow.jsonl")
    out: dict[str, Any] = {"n": len(rows)}
    waits = [r for r in rows if r.get("outcome") == "wait"]
    skipped = [r for r in rows if not r.get("asked")]

    def g(rs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        if not rs:
            return {"n": 0}
        return {"n": len(rs), "long_avg_r": round(sum(r["long_r"] for r in rs) / len(rs), 2),
                "short_avg_r": round(sum(r["short_r"] for r in rs) / len(rs), 2),
                "clean_moves": sum(1 for r in rs if max(r["long_r"], r["short_r"]) >= TARGET_ATR / STOP_ATR - 1e-9)}

    out["waits"] = g(waits)
    out["waits_by_setup"] = {k: g([r for r in waits if (r.get("setup") or "?") == k]) for k in sorted({r.get("setup") or "?" for r in waits})}
    out["skipped"] = g(skipped)
    by_trig: dict[str, list] = defaultdict(list)
    for r in rows:
        for t in r.get("triggers") or ():
            by_trig[t].append(r)
    out["by_trigger"] = {k: g(v) for k, v in by_trig.items()}
    return out


# --------------------------------------------------------------------------
# 3. the wiki and its code gate
# --------------------------------------------------------------------------
def knowledge() -> dict[str, Any]:
    k = _read("knowledge.json", {})
    k.setdefault("setups", {})
    k.setdefault("hypotheses", [])
    k.setdefault("rules", [])
    return k


def slugify(s: str) -> str:
    s = re.sub(r"[^\w\-가-힣]+", "-", str(s or "").strip()).strip("-").lower()
    return s[:60] or "setup"


def _live_record(trades: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    from .demo_trader import record_by

    closed = [t for t in trades if t.get("result")]
    return record_by(closed, "setup")


def gate(proposal: Mapping[str, Any], trades: Sequence[Mapping[str, Any]], study_rows: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Keep what the evidence supports. Returns the accepted knowledge and what was cut, in Korean."""

    closed = {t["id"]: t for t in trades if t.get("result")}
    live = _live_record(trades)
    cut: list[str] = []

    def valid(ev: Any) -> list[str]:
        ok = []
        for e in ev or ():
            e = str(e).strip()
            if e.startswith("T:") and e[2:] in closed:
                ok.append(e)
            elif e.startswith("S:") and e[2:] in study_rows:
                ok.append(e)
            elif e.startswith("L:") and e[2:] in live:
                ok.append(e)
        return ok

    def proven(ev: Sequence[str], sign: int) -> bool:
        for e in ev:
            if e.startswith("S:"):
                r = study_rows[e[2:]]
                if r.get("stable") and (r.get("edge") or 0) * sign > 0:
                    return True
            if e.startswith("L:"):
                g = live[e[2:]]
                if g["n"] >= LIVE_PROOF_N and g["avg_r"] * sign > 0:
                    return True
        return False

    rules = []
    for r in (proposal.get("rules") or [])[: MAX_RULES * 2]:
        text = str((r or {}).get("text") if isinstance(r, Mapping) else r).strip()
        ev = valid(r.get("evidence") if isinstance(r, Mapping) else None)
        if not text:
            continue
        if not ev:
            cut.append(f"규칙 삭제(근거 없음): {text[:80]}")
            continue
        rules.append({"text": text, "evidence": ev})
    if len(rules) > MAX_RULES:
        cut.append(f"규칙 {len(rules) - MAX_RULES}개는 상한({MAX_RULES})을 넘어 버림")
        rules = rules[:MAX_RULES]

    setups = {}
    for sp in (proposal.get("setups") or [])[: MAX_SETUPS]:
        if not isinstance(sp, Mapping) or not sp.get("title"):
            continue
        ev = valid(sp.get("evidence"))
        status = str(sp.get("status") or "관찰 중")
        if status not in ("관찰 중", "유효", "버림"):
            status = "관찰 중"
        if status == "유효" and not proven(ev, +1):
            cut.append(f"「{sp['title']}」 유효 → 관찰 중 (모의 {LIVE_PROOF_N}회 이상 플러스나 안정된 연구 칸이 근거에 없음)")
            status = "관찰 중"
        if status == "버림" and not proven(ev, -1):
            cut.append(f"「{sp['title']}」 버림 → 관찰 중 (모의 {LIVE_PROOF_N}회 이상 마이너스나 안정된 연구 칸이 근거에 없음)")
            status = "관찰 중"
        slug = slugify(sp.get("slug") or sp["title"])
        setups[slug] = {"title": str(sp["title"])[:60], "status": status,
                        "triggers": [str(x) for x in (sp.get("triggers") or [])][:6],
                        "summary": str(sp.get("summary") or "")[:400], "body": str(sp.get("body") or "")[:3000],
                        "evidence": ev, "updated_at": _now()}
    hyps = []
    for i, h in enumerate((proposal.get("hypotheses") or [])[:MAX_HYPOTHESES], 1):
        if isinstance(h, Mapping) and h.get("text"):
            hyps.append({"id": f"H{i}", "text": str(h["text"])[:300], "test": str(h.get("test") or "")[:300],
                         "need_n": int(h.get("need_n") or 10) if str(h.get("need_n") or "").isdigit() else 10})
    return {"rules": rules, "setups": setups, "hypotheses": hyps}, cut


def regate(trades: Sequence[Mapping[str, Any]] | None = None) -> list[str]:
    """Run the gate again on the wiki as it stands (free, no model). A new study can take away the
    evidence a setup was promoted on; then it drops back to 관찰 중 until the curator looks again."""

    from .demo_trader import load_trades

    k = knowledge()
    if not (k.get("setups") or k.get("rules")):
        return []
    trades = list(trades) if trades is not None else load_trades()
    proposal = {"rules": k.get("rules") or [], "hypotheses": k.get("hypotheses") or [],
                "setups": [{**s, "slug": slug} for slug, s in (k.get("setups") or {}).items()]}
    accepted, cut = gate(proposal, trades, stats().get("rows") or {})
    if not cut:
        return []
    for slug, s in accepted["setups"].items():       # keep the curator's dates where nothing changed
        old = k["setups"].get(slug) or {}
        if old.get("status") == s["status"]:
            s["updated_at"] = old.get("updated_at", s["updated_at"])
    new = {**k, **accepted, "cut": [f"(연구 재검사) {c}" for c in cut], "regated_at": _now()}
    from .demo_trader import append_jsonl

    append_jsonl("knowledge-history.jsonl", {"at": _now(), "old": k, "new": new, "by": "regate"})
    _write("knowledge.json", new)
    _write("rulebook.json", {"rules": [r["text"] for r in new["rules"]], "changed": new.get("changed", ""),
                             "updated_at": new.get("updated_at"), "reviews_used": new.get("reviews_used", 0)})
    return cut


CURATE_SYSTEM = """당신은 금(XAUUSD) 단기 매매를 배우는 AI의 지식 관리자입니다. 지금까지의 숫자를 읽고 위키(셋업 페이지·규칙·가설)를 고쳐 씁니다.
- 숫자는 모두 코드가 계산했습니다. 새 숫자를 만들지 않습니다.
- 모든 규칙과 셋업에는 근거를 붙입니다. 근거 형식: "T:<거래 id>"(닫힌 모의 거래), "S:<연구 칸 키>"(과거 데이터 연구), "L:<셋업 이름>"(모의 거래 셋업별 기록). 근거 없는 규칙은 코드가 지웁니다.
- 상태는 관찰 중 / 유효 / 버림. 유효·버림은 모의 거래 5회 이상이거나 '안정' 표시된 연구 칸이 있어야 하고, 아니면 코드가 관찰 중으로 내립니다.
- 연구 칸의 '기준 대비'는 아무 때나 같은 조건으로 들어갔을 때보다 얼마나 나았는지입니다(R). 평균 R 자체보다 이것을 봅니다. 앞/뒤 절반에서 부호가 다르면 우연일 가능성이 큽니다.
- 칸이 100개가 넘어 몇 개는 운으로 좋아 보입니다. q는 그 칸이 운일 확률의 추정입니다. '안정'은 앞/뒤 같은 부호이면서 q 0.10 이하인 칸만이고, q가 큰 칸은 가설로만 씁니다.
- 가설은 아직 모르는 것 중 다음 거래로 검증할 만한 것입니다. 검증 방법과 필요한 표본 수를 적습니다.
- 수량은 코드가 0.01랏으로 고정합니다. 크기 조절 규칙은 쓰지 않습니다. 규칙은 언제 들어가고 언제 피하는지, 손절·목표를 어디에 두는지만 다룹니다.
- 지금은 배우는 단계입니다. 근거가 약한 칸까지 금지 규칙으로 만들면 거래가 줄어 배울 기회가 사라집니다. 금지는 '안정'으로 나쁜 칸에만 걸고, 나머지는 관찰 중으로 두어 모의 거래로 확인하게 합니다.
- 표본이 적으면 단정하지 않습니다. 짧고 구체적으로, 한국어로 씁니다.
JSON 하나만 답합니다."""

CURATE_USER = """[지금 위키 — 셋업]
{setups}

[지금 규칙]
{rules}

[지금 가설]
{hypotheses}

[과거 데이터 연구 — {bracket}, {period}]
기준(아무 때나 진입): {baseline}
트리거별 칸(키: 횟수, 평균 R, 기준 대비, 앞/뒤 절반 기준 대비, 우연 확률 q, 안정):
{rows}

[모의 거래 — 셋업별 기록(코드 계산), 키는 L:셋업 이름]
{live}

[그림자 결과 — 관망·건너뛴 트리거를 같은 기준으로 채점]
{shadow}

[닫힌 모의 거래와 복기(새것부터), 키는 T:id]
{trades}

다음 JSON으로만 답하세요:
{{"setups": [{{"slug": "영문-또는-한글-짧게", "title": "셋업 이름", "status": "관찰 중|유효|버림", "triggers": ["트리거 이름"], "summary": "한두 문장: 언제 쓰고 언제 피하는지", "body": "근거와 조건을 풀어 쓴 본문(5~10줄)", "evidence": ["S:...", "T:..."]}}],
 "rules": [{{"text": "판단할 때 따를 규칙 한 줄", "evidence": ["..."]}}],
 "hypotheses": [{{"text": "검증할 가설", "test": "어떻게 확인하나", "need_n": 10}}],
 "changed": "무엇을 왜 바꿨는지 2~3문장"}}"""


def _row_line(k: str, r: Mapping[str, Any]) -> str:
    return (f"S:{k}: {r['n']}회, 평균 {r['avg_r']:+.2f}R, 기준 대비 {r['edge']:+.2f}, 앞/뒤 {r['edge_a']:+.2f}/{r['edge_b']:+.2f}"
            + (f", 우연 확률 q={r['q']:.2f}" if r.get("q") is not None else "")
            + (", 안정" if r.get("stable") else (", 앞/뒤 같은 부호지만 우연일 수 있음" if r.get("split_ok") else "")))


def curate(trades: Sequence[Mapping[str, Any]], *, ask: Any, model: str, log: Any = print) -> dict[str, Any] | None:
    """One strong-model call rewrites the wiki; code keeps only what the evidence supports."""

    st = stats()
    rows = st.get("rows") or {}
    k = knowledge()
    usable = {kk: r for kk, r in rows.items() if r.get("edge") is not None and r.get("edge_a") is not None and r.get("edge_b") is not None and r["n"] >= STABLE_N}
    top = sorted(usable.items(), key=lambda kv: (not kv[1]["stable"], -abs(kv[1]["edge"])))[:45]
    base = st.get("baseline") or {}
    reviewed = [t for t in trades if t.get("review")]
    trade_lines = [f"T:{t['id']} · {t['plan']['side']} · [{t.get('setup')}] · {t['result'].get('r') or 0:+.2f}R · {t['result']['exit_reason']} · 과정 {t['review'].get('process')} · 교훈: {t['review'].get('lesson')}"
                   for t in reversed(reviewed[-20:])]
    user = CURATE_USER.format(
        setups="\n".join(f"- [{s['status']}] {s['title']} (트리거 {', '.join(s['triggers'])}): {s['summary']} 근거 {s['evidence']}" for s in k["setups"].values()) or "(없음 — 처음 씁니다)",
        rules="\n".join(f"- {r['text']} 근거 {r['evidence']}" for r in k["rules"]) or "(없음)",
        hypotheses="\n".join(f"- {h['id']} {h['text']} / 검증: {h['test']}" for h in k["hypotheses"]) or "(없음)",
        bracket=(st.get("meta") or {}).get("bracket", "?"), period=f"{(st.get('meta') or {}).get('from')}~{(st.get('meta') or {}).get('to')}, 앞/뒤 경계 {(st.get('meta') or {}).get('split_at')}",
        baseline=json.dumps({s: (base.get(s) or {}).get("avg_r") for s in SIDES}, ensure_ascii=False),
        rows="\n".join(_row_line(kk, r) for kk, r in top) or "(연구 없음)",
        live=json.dumps(_live_record(trades), ensure_ascii=False) or "{}",
        shadow=json.dumps(shadow_summary(), ensure_ascii=False),
        trades="\n".join(trade_lines) or "(아직 없음)")
    from .demo_trader import instrument_name

    out = ask("curator", model, CURATE_SYSTEM.replace("금(XAUUSD)", instrument_name()), user, max_out=5000)
    if not isinstance(out, dict):
        return None
    accepted, cut = gate(out, trades, rows)
    new = {**accepted, "changed": str(out.get("changed") or "")[:600], "updated_at": _now(), "reviews_used": len(reviewed),
           "shadow_used": shadow_summary()["n"], "cut": cut}
    from .demo_trader import append_jsonl

    append_jsonl("knowledge-history.jsonl", {"at": _now(), "old": k, "new": new})
    _write("knowledge.json", new)
    # the decider still reads rulebook.json; keep it in step
    _write("rulebook.json", {"rules": [r["text"] for r in new["rules"]], "changed": new["changed"], "updated_at": new["updated_at"], "reviews_used": len(reviewed)})
    render_wiki(trades)
    log(f"지식: 위키 갱신 — 셋업 {len(new['setups'])}개, 규칙 {len(new['rules'])}개, 가설 {len(new['hypotheses'])}개, 코드가 깎은 것 {len(cut)}개")
    return new


# --------------------------------------------------------------------------
# 4. retrieval for the decider
# --------------------------------------------------------------------------
def _vec(s: Mapping[str, Any]) -> list[float]:
    a = float(s.get("atr14_m5") or 1) or 1
    return [float(s.get("rsi14_m5") or 50) / 100, float(s.get("pos_in_24h_range_pct") or 50) / 100,
            max(-3.0, min(3.0, float(s.get("ema20_slope_30m") or 0) / a)) / 3, max(-1.0, min(1.0, float(s.get("change_1h_pct") or 0) / 0.5))]


def similar(state: Mapping[str, Any], trades: Sequence[Mapping[str, Any]], k: int = 3) -> list[Mapping[str, Any]]:
    v = _vec(state)
    scored = []
    for t in trades:
        if not t.get("result") or not t.get("state"):
            continue
        w = _vec(t["state"])
        d = math.dist(v, w) + (0.5 if t["state"].get("h1_trend") != state.get("h1_trend") else 0) + (0.25 if t["state"].get("session") != state.get("session") else 0)
        scored.append((d, t))
    return [t for _, t in sorted(scored, key=lambda x: x[0])[:k]]


def context(fired: Sequence[str], state: Mapping[str, Any], trades: Sequence[Mapping[str, Any]], *, limit: int = 2800) -> str:
    """What the decider reads under [내 지식]. Short on purpose."""

    st = stats()
    rows, base = st.get("rows") or {}, st.get("baseline") or {}
    k = knowledge()
    out: list[str] = []
    if rows:
        out.append(f"과거 연구({(st.get('meta') or {}).get('bracket')}; 기준 = 아무 때나 진입: 롱 {(base.get('long') or {}).get('avg_r', 0):+.2f}R, 숏 {(base.get('short') or {}).get('avg_r', 0):+.2f}R)")
        ctx = [f"세션:{state.get('session')}", f"H1:{state.get('h1_trend')}"]
        noise: list[str] = []
        for trig in fired:
            for side in SIDES:
                for key in [f"{trig}|{side}"] + [f"{trig}|{side}|{c}" for c in ctx]:
                    r = rows.get(key)
                    if not (r and r.get("edge") is not None and r.get("edge_a") is not None and r.get("edge_b") is not None):
                        continue
                    if r.get("stable") or abs(r["edge"]) >= STABLE_EDGE:
                        out.append("- " + _row_line(key, r))
                    else:
                        noise.append(key)
        if noise:
            # small differences are noise: they are not a reason to enter or to wait
            out.append(f"- 기준과 차이 없음(±{STABLE_EDGE:.2f}R 미만, 판단 근거 아님): " + ", ".join(noise))
    pages = [s for s in k["setups"].values() if set(s.get("triggers") or ()) & set(fired)][:3]
    if pages:
        out.append("관련 셋업 페이지:")
        out += [f"- [{s['status']}] {s['title']}: {s['summary']}" for s in pages]
    sim = similar(state, trades)
    if sim:
        out.append("비슷했던 과거 거래:")
        out += [f"- {t['plan']['side']} [{t.get('setup')}] {t['result'].get('r') or 0:+.2f}R · 교훈: {(t.get('review') or {}).get('lesson') or '-'}" for t in sim]
    if k["hypotheses"]:
        out.append("열린 가설(검증해 볼 것):")
        out += [f"- {h['id']} {h['text']}" for h in k["hypotheses"][:3]]
    text = "\n".join(out) or "(아직 없음)"
    return text if len(text) <= limit else text[:limit] + "\n…"


# --------------------------------------------------------------------------
# rendering: plain markdown a later agent (or person) can open
# --------------------------------------------------------------------------
WIKI_README = """# 모의계좌 AI 매매 — 지식 위키

이 폴더는 AI 트레이더가 스스로 배우는 공간입니다. 사람이 아니라 **다음 판단을 내릴 AI**가 먼저 읽는다는 전제로 씁니다.

## 누가 무엇을 쓰나
- `stats/triggers.md`, `stats/live.md`, `trades/*.md`, `index.md`: **코드**가 다시 씁니다. 손으로 고치지 않습니다.
- `setups/*.md`, `rules.md`, `hypotheses.md`: **지식 관리자 모델(Opus)**이 복기 5건마다 고쳐 쓰고, **코드 관문**이 근거를 검사합니다.
  원본은 `../knowledge.json`이고 md는 거기서 만들어집니다.

## 관문(코드가 막는 것)
1. 규칙·셋업의 근거는 `T:<닫힌 거래 id>`, `S:<연구 칸 키>`, `L:<셋업 이름>` 중 하나여야 하고, 실제로 있어야 합니다. 없으면 지웁니다.
2. `유효`·`버림`은 모의 거래 5회 이상 같은 부호, 또는 안정된 연구 칸(앞/뒤 절반 모두 같은 부호로 기준을 0.10R 넘고, 칸 100여 개를 한꺼번에 본 보정 q가 0.10 이하)이 있어야 합니다. 아니면 `관찰 중`. 연구가 다시 돌면 기존 상태도 다시 검사합니다.
3. 규칙 10개, 셋업 15개, 가설 10개까지.
4. 숫자는 모두 코드가 계산합니다. 모델이 쓴 숫자는 근거로 치지 않습니다.

## 기준 브래킷
과거 연구와 그림자 채점은 같은 기준을 씁니다: 손절 ATR 2배, 목표 ATR 3배, 최대 4시간, 스프레드 포함.
'기준 대비'는 아무 때나 같은 조건으로 들어갔을 때보다 얼마나 나았는지(R)입니다.
2026-12-26부터 실제 모의 거래는 2차 로직입니다: 1시간 추세와 같은 방향만, 손절 ATR 3배·목표 ATR 4.5배·최대 8시간을 코드가 고정합니다.
평가 중에는 규칙집·셋업·가설과 이 연구를 갱신하지 않습니다.

## 다른 에이전트가 이 위키로 공부할 때
- 먼저 `index.md` → `stats/triggers.md` → 관심 셋업 페이지 순서로 읽습니다.
- 새 가설은 `hypotheses.md`에 직접 쓰지 말고, 근거와 함께 엔진의 지식 관리자 입력으로 넣거나 사용자에게 제안합니다.
"""


def _fmt_r(x: Any) -> str:
    return "-" if x is None else f"{x:+.2f}"


def render_wiki(trades: Sequence[Mapping[str, Any]] | None = None) -> Path:
    from .demo_trader import load_trades

    d = _dir() / "wiki"
    trades = list(trades) if trades is not None else load_trades()
    k = knowledge()
    st = stats()
    (d / "README.md").write_text(WIKI_README, encoding="utf-8")

    # stats/triggers.md
    meta, rows, base = st.get("meta") or {}, st.get("rows") or {}, st.get("baseline") or {}
    lines = ["# 과거 데이터 연구 — 트리거별", "", f"코드 생성 {meta.get('made_at', '-')} · 5분봉 {meta.get('bars', 0):,}개 ({meta.get('from')}~{meta.get('to')}) · 앞/뒤 경계 {meta.get('split_at')}",
             f"기준 브래킷: {meta.get('bracket', '-')}", "",
             f"아무 때나 진입한 기준: 롱 {_fmt_r((base.get('long') or {}).get('avg_r'))}R ({(base.get('long') or {}).get('n', 0)}회), 숏 {_fmt_r((base.get('short') or {}).get('avg_r'))}R ({(base.get('short') or {}).get('n', 0)}회)", "",
             "| 키 | 횟수 | 평균 R | 기준 대비 | 앞 절반 | 뒤 절반 | 우연 확률 q | 안정 |", "|---|---|---|---|---|---|---|---|"]
    for key, r in sorted(rows.items(), key=lambda kv: (not kv[1]["stable"], -(abs(kv[1]["edge"]) if kv[1]["edge"] is not None else 0))):
        lines.append(f"| {key} | {r['n']} | {_fmt_r(r['avg_r'])} | {_fmt_r(r['edge'])} | {_fmt_r(r['edge_a'])} | {_fmt_r(r['edge_b'])} | {'-' if r.get('q') is None else format(r['q'], '.2f')} | {'안정' if r['stable'] else ('앞뒤 같음·우연 가능' if r.get('split_ok') else '')} |")
    (d / "stats" / "triggers.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # stats/live.md
    live = _live_record(trades)
    sh = shadow_summary()
    lines = ["# 모의 거래와 그림자 결과", "", f"코드 생성 {_now()}", "", "## 셋업별 모의 거래 (L:키)", ""]
    lines += [f"- L:{name}: {g['n']}회 · 합계 {g['total_r']:+.2f}R · 평균 {g['avg_r']:+.2f}R" for name, g in sorted(live.items(), key=lambda kv: -kv[1]["n"])] or ["(아직 없음)"]
    lines += ["", "## 그림자 채점 (같은 기준 브래킷으로 '들어갔다면')", "",
              f"- 관망 판단 {sh['waits'].get('n', 0)}건: 롱이었다면 평균 {_fmt_r(sh['waits'].get('long_avg_r'))}R, 숏이었다면 {_fmt_r(sh['waits'].get('short_avg_r'))}R, 목표까지 깨끗하게 간 경우 {sh['waits'].get('clean_moves', 0)}건",
              f"- 질문하지 않은 트리거 {sh['skipped'].get('n', 0)}건: 롱 {_fmt_r(sh['skipped'].get('long_avg_r'))}R, 숏 {_fmt_r(sh['skipped'].get('short_avg_r'))}R", ""]
    lines += [f"- 트리거 {t}: {g['n']}건 · 롱 {_fmt_r(g.get('long_avg_r'))}R · 숏 {_fmt_r(g.get('short_avg_r'))}R" for t, g in sorted(sh.get("by_trigger", {}).items())]
    (d / "stats" / "live.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # setups
    keep = set()
    for slug, s in k["setups"].items():
        keep.add(f"{slug}.md")
        body = [f"# {s['title']}", "", f"- 상태: {s['status']}", f"- 트리거: {', '.join(s['triggers']) or '-'}", f"- 근거: {', '.join(s['evidence']) or '-'}",
                f"- 갱신: {s.get('updated_at', '-')}", "", "## 요약", "", s["summary"], "", "## 본문", "", s["body"], ""]
        (d / "setups" / f"{slug}.md").write_text("\n".join(body), encoding="utf-8")
    for p in (d / "setups").glob("*.md"):
        if p.name not in keep:
            p.unlink()

    (d / "rules.md").write_text("\n".join(["# 규칙", "", f"갱신 {k.get('updated_at', '-')}", ""] +
                                          ([f"{i}. {r['text']}  \n   근거: {', '.join(r['evidence'])}" for i, r in enumerate(k["rules"], 1)] or ["(아직 없음)"]) +
                                          (["", "## 지난 갱신에서 코드가 깎은 것", ""] + [f"- {c}" for c in k.get("cut") or []] if k.get("cut") else [])) + "\n", encoding="utf-8")
    (d / "hypotheses.md").write_text("\n".join(["# 열린 가설", ""] + ([f"- **{h['id']}** {h['text']}  \n  검증: {h['test']} · 필요한 표본 {h['need_n']}" for h in k["hypotheses"]] or ["(아직 없음)"])) + "\n", encoding="utf-8")

    # one page per trade
    for t in trades:
        if not t.get("result"):
            continue
        res, rv, dec = t["result"], t.get("review") or {}, t.get("decision") or {}
        page = [f"# 거래 {t['id']}", "", f"- {t['plan']['side']} · [{t.get('setup')}] · {t.get('session')} · 트리거 {', '.join(t.get('triggers') or [])}",
                f"- 진입 {res['entry']} → 청산 {res['exit']} ({res['exit_reason']}) · {res.get('r') or 0:+.2f}R · {res['minutes']}분 · 최대 유리 {res.get('mfe_r')}R / 불리 {res.get('mae_r')}R",
                f"- 손절 {t['plan']['stop']} · 목표 {t['plan']['target']}", "", "## 진입 판단", "", f"- 이유: {dec.get('reason')}", f"- 기대: {dec.get('expect')}", f"- 틀렸다고 볼 조건: {dec.get('wrong_if')}",
                "", "## 복기", "", f"- 과정: {rv.get('process', '-')} · 셋업 판정: {rv.get('setup_verdict', '-')}", f"- 왜 들어갔나: {rv.get('why_entered', '-')}",
                f"- 왜 이 결과: {rv.get('why_result', '-')}", f"- 교훈: {rv.get('lesson', '-')}", "", "## 진입 때 상태(코드)", "", "```json", json.dumps(t.get("state") or {}, ensure_ascii=False, indent=1), "```", ""]
        (d / "trades" / f"{t['id']}.md").write_text("\n".join(page), encoding="utf-8")

    # index
    closed = [t for t in trades if t.get("result")]
    idx = ["# 지식 위키 목차", "", f"코드 생성 {_now()} · 닫힌 모의 거래 {len(closed)}건 · 연구 칸 {len(rows)}개(안정 {sum(1 for r in rows.values() if r['stable'])}개) · 그림자 채점 {sh['n']}건", "",
           "- [README.md](README.md) — 이 위키의 규칙", "- [rules.md](rules.md) — 지금 규칙", "- [hypotheses.md](hypotheses.md) — 열린 가설",
           "- [stats/triggers.md](stats/triggers.md) — 과거 데이터 연구", "- [stats/live.md](stats/live.md) — 모의 거래·그림자 결과", "", "## 셋업", ""]
    idx += [f"- [{s['status']}] [{s['title']}](setups/{slug}.md) — {s['summary'][:80]}" for slug, s in k["setups"].items()] or ["(아직 없음)"]
    idx += ["", "## 거래(새것부터)", ""] + [f"- [{t['id']}](trades/{t['id']}.md) {t['plan']['side']} [{t.get('setup')}] {t['result'].get('r') or 0:+.2f}R" for t in reversed(closed[-100:])]
    (d / "index.md").write_text("\n".join(idx) + "\n", encoding="utf-8")
    return d
