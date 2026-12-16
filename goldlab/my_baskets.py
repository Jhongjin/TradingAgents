"""What my baskets looked like on the way to a stop-out, step by step.

A basket (``my_patterns.Episode``) is one run of positions on one symbol from
flat to flat. For every decision inside it this module records the state that
was visible at that moment: how many adds were made against the first entry,
how many lots were open, whether both sides were held, how far price had gone
against the first entry, and what closing everything there would have paid.

The final outcome (stop-out, big loss, what continuing cost against closing at
that step) is an outcome only. A "ladder" rule says "the basket reached this
state at some step"; the question each row answers is: of the baskets that got
there, how did they end?

Validation follows the agreed plan: baskets are the unit, rules are read on the
first two thirds of baskets by time and checked on the last third, quarter
blocks show whether a rule holds across time, confidence intervals come from a
trading-day block bootstrap, and p-values are adjusted with Benjamini-Yekutieli.

Reads only; no order is placed anywhere.
"""

from __future__ import annotations

import bisect
import math
import random
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

from .my_patterns import KST, Episode

BIG_LOSS_USD = -500.0
LOT_UNIT = 0.01


def _day(epoch: float) -> str:
    """Trading day in KST, rolling over at 07:00 like the behaviour features."""

    when = datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(KST)
    if when.hour < 7:
        when -= timedelta(days=1)
    return when.strftime("%Y-%m-%d")


def _quarter(epoch: float) -> str:
    when = datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(KST)
    return f"{when.year}-Q{(when.month - 1) // 3 + 1}"


class Account:
    """Account-wide state at a moment: balance from the deal history, every open decision on the symbol.

    ``curve`` is ``[(utc_epoch, balance, credit), ...]`` after each deal, in time order.
    ``buffer_pts`` is how far price could move against the net open lots before
    equity reaches zero (margin stop-out comes earlier; this is the outer bound).
    ``buffer_days`` divides that by the median daily range of the previous 20 days.
    """

    def __init__(self, curve: Sequence[tuple[float, float, float]], decisions: Sequence, usd_per_point_lot: Mapping[str, float],
                 day_range_at: Callable[[str, float], float | None]):
        self.t = [c[0] for c in curve]
        self.curve = list(curve)
        self.decisions = sorted(decisions, key=lambda d: d.entry_at)
        self.entry_t = [d.entry_at for d in self.decisions]
        self.cs = usd_per_point_lot
        self.day_range_at = day_range_at

    def at(self, symbol: str, t: float, price: float) -> dict[str, Any]:
        i = bisect.bisect_right(self.t, t)
        balance, credit = (self.curve[i - 1][1], self.curve[i - 1][2]) if i else (0.0, 0.0)
        j = bisect.bisect_right(self.entry_t, t)
        cs = self.cs.get(symbol, 100.0)
        unreal = net = gross = 0.0
        for d in self.decisions[:j]:
            if d.symbol != symbol or d.exit_at <= t:
                continue
            s = 1 if d.side == "long" else -1
            unreal += s * (price - d.entry_price) * d.volume * cs
            net += s * d.volume
            gross += d.volume
        equity = balance + credit + unreal
        buffer_pts = equity / (abs(net) * cs) if abs(net) > 1e-9 else None
        rng = self.day_range_at(symbol, t)
        return {
            "balance": round(balance, 2),
            "equity": round(equity, 2),
            "net_lots": round(net, 2),
            "gross_lots": round(gross, 2),
            "buffer_pts": None if buffer_pts is None else round(buffer_pts, 1),
            "buffer_days": None if buffer_pts is None or not rng else round(buffer_pts / rng, 2),
        }


def steps(ep: Episode, usd_per_point_lot: float, atr_at: Callable[[str, float], float | None],
          account: Account | None = None) -> list[dict[str, Any]]:
    """State of the basket right after each decision's entry, using only what was known then."""

    first = ep.decisions[0]
    sign0 = 1 if first.side == "long" else -1
    atr0 = atr_at(ep.symbol, first.entry_at)
    out = []
    adds_against = 0
    worst_adverse = 0.0
    for k, d in enumerate(ep.decisions):
        t, price = d.entry_at, d.entry_price
        if k and d.side == first.side and sign0 * (d.entry_price - first.entry_price) < 0:
            adds_against += 1
        upto = ep.decisions[: k + 1]
        open_ = [x for x in upto if x.exit_at > t or x is d]
        closed = [x for x in upto if x not in open_]
        realized = sum(x.net_usd for x in closed)
        unreal = sum((1 if x.side == "long" else -1) * (price - x.entry_price) * x.volume * usd_per_point_lot for x in open_)
        adverse = max(0.0, -sign0 * (price - first.entry_price))
        adverse_atr = adverse / atr0 if atr0 else None
        if adverse_atr is not None:
            worst_adverse = max(worst_adverse, adverse_atr)
        open_lots = sum(x.volume for x in open_)
        out.append({
            "k": k,
            "at": t,
            "side": d.side,
            "lots": d.volume,
            "adds_against": adds_against,
            "open_lots": round(open_lots, 2),
            "lots_x": round(open_lots / first.volume, 2) if first.volume else None,
            "both_sides": len({x.side for x in open_}) > 1,
            "adverse_atr": None if adverse_atr is None else round(adverse_atr, 2),
            "minutes": round((t - ep.start) / 60),
            "close_now_usd": round(realized + unreal, 2),
            **(account.at(ep.symbol, t, price) if account else {}),
        })
    return out


# --------------------------------------------------------------------------
# ladder rules: each returns the first step index where the state is reached
# --------------------------------------------------------------------------
def _rule(name: str, test: Callable[[Mapping[str, Any]], bool]) -> tuple[str, Callable]:
    return name, test


RULES: list[tuple[str, Callable[[Mapping[str, Any]], bool]]] = [
    _rule("역행 물타기 1회 이상", lambda s: s["adds_against"] >= 1),
    _rule("역행 물타기 2회 이상", lambda s: s["adds_against"] >= 2),
    _rule("역행 물타기 3회 이상", lambda s: s["adds_against"] >= 3),
    _rule("역행 물타기 4회 이상", lambda s: s["adds_against"] >= 4),
    _rule("역행 물타기 6회 이상", lambda s: s["adds_against"] >= 6),
    _rule("열린 랏이 첫 진입의 2배 이상", lambda s: (s["lots_x"] or 0) >= 2),
    _rule("열린 랏이 첫 진입의 3배 이상", lambda s: (s["lots_x"] or 0) >= 3),
    _rule("열린 랏이 첫 진입의 5배 이상", lambda s: (s["lots_x"] or 0) >= 5),
    _rule("열린 랏이 첫 진입의 10배 이상", lambda s: (s["lots_x"] or 0) >= 10),
    _rule("열린 랏 0.1 이상", lambda s: s["open_lots"] >= 0.1),
    _rule("열린 랏 0.3 이상", lambda s: s["open_lots"] >= 0.3),
    _rule("열린 랏 1.0 이상", lambda s: s["open_lots"] >= 1.0),
    _rule("양방향 동시 보유", lambda s: s["both_sides"]),
    _rule("첫 진입에서 1 ATR 이상 역행 중 추가", lambda s: s["k"] > 0 and (s["adverse_atr"] or 0) >= 1),
    _rule("첫 진입에서 3 ATR 이상 역행 중 추가", lambda s: s["k"] > 0 and (s["adverse_atr"] or 0) >= 3),
    _rule("첫 진입에서 6 ATR 이상 역행 중 추가", lambda s: s["k"] > 0 and (s["adverse_atr"] or 0) >= 6),
    _rule("물타기 2회 이상 + 양방향", lambda s: s["adds_against"] >= 2 and s["both_sides"]),
    _rule("물타기 2회 이상 + 랏 3배 이상", lambda s: s["adds_against"] >= 2 and (s["lots_x"] or 0) >= 3),
    _rule("물타기 3회 이상 + 3 ATR 이상 역행", lambda s: s["adds_against"] >= 3 and (s["adverse_atr"] or 0) >= 3),
    _rule("그 자리에서 닫으면 −100달러 이하", lambda s: s["close_now_usd"] <= -100),
    _rule("그 자리에서 닫으면 −300달러 이하", lambda s: s["close_now_usd"] <= -300),
    _rule("그 자리에서 닫으면 −1,000달러 이하", lambda s: s["close_now_usd"] <= -1000),
    _rule("계좌 여유: 하루 변동폭 2배 미만", lambda s: s.get("buffer_days") is not None and s["buffer_days"] < 2),
    _rule("계좌 여유: 하루 변동폭 1배 미만", lambda s: s.get("buffer_days") is not None and s["buffer_days"] < 1),
    _rule("계좌 여유: 하루 변동폭 절반 미만", lambda s: s.get("buffer_days") is not None and s["buffer_days"] < 0.5),
    _rule("계좌 여유: 하루 변동폭 1/4 미만", lambda s: s.get("buffer_days") is not None and s["buffer_days"] < 0.25),
]


def basket_rows(eps: Sequence[Episode], usd_per_point_lot: Mapping[str, float], atr_at: Callable[[str, float], float | None],
                account: Account | None = None) -> list[dict[str, Any]]:
    rows = []
    for ep in eps:
        st = steps(ep, usd_per_point_lot.get(ep.symbol, 100.0), atr_at, account)
        prof = ep.profile()
        total_lots = sum(d.volume for d in ep.decisions)
        hits = {}
        for name, test in RULES:
            k = next((s["k"] for s in st if test(s)), None)
            if k is not None:
                s = st[k]
                hits[name] = {"k": k, "close_now_usd": s["close_now_usd"], "minutes": s["minutes"]}
        rows.append({
            **prof,
            "symbol": ep.symbol,
            "start": ep.start,
            "end": ep.end,
            "day": _day(ep.start),
            "quarter": _quarter(ep.start),
            "per_001_lot": round(ep.net_usd / (total_lots / LOT_UNIT), 3) if total_lots else 0.0,
            "big_loss": ep.net_usd <= BIG_LOSS_USD,
            "first_features": dict(ep.decisions[0].features),
            "steps": st,
            "hits": hits,
        })
    rows.sort(key=lambda r: r["start"])
    return rows


# --------------------------------------------------------------------------
# statistics
# --------------------------------------------------------------------------
def _share(rows: Sequence[Mapping[str, Any]], key: str) -> float | None:
    return sum(1 for r in rows if r[key]) / len(rows) if rows else None


def _p_two_prop(a: int, n1: int, b: int, n2: int) -> float:
    if not n1 or not n2:
        return 1.0
    p = (a + b) / (n1 + n2)
    if p in (0, 1):
        return 1.0
    z = (a / n1 - b / n2) / math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    return math.erfc(abs(z) / math.sqrt(2))


def by_adjust(pvals: Sequence[float]) -> list[float]:
    """Benjamini-Yekutieli adjusted p-values (valid under any dependence)."""

    m = len(pvals)
    if not m:
        return []
    c = sum(1 / i for i in range(1, m + 1))
    order = sorted(range(m), key=lambda i: pvals[i])
    adj = [0.0] * m
    running = 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        running = min(running, pvals[i] * m * c / rank)
        adj[i] = min(1.0, running)
    return adj


def _day_bootstrap(rows: Sequence[Mapping[str, Any]], stat: Callable[[list], float | None], *, n: int, rng: random.Random) -> tuple[float, float] | None:
    by_day: dict[str, list] = defaultdict(list)
    for r in rows:
        by_day[r["day"]].append(r)
    days = list(by_day.values())
    if len(days) < 5:
        return None
    vals = []
    for _ in range(n):
        sample = [r for _ in range(len(days)) for r in rng.choice(days)]
        v = stat(sample)
        if v is not None:
            vals.append(v)
    if not vals:
        return None
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[int(0.975 * len(vals)) - 1]


def ladder(rows: Sequence[Mapping[str, Any]], *, split: float = 2 / 3, boot: int = 1000, seed: int = 7) -> dict[str, Any]:
    rng = random.Random(seed)
    cut = int(len(rows) * split)
    disc, check = rows[:cut], rows[cut:]
    quarters = sorted({r["quarter"] for r in rows})
    base = {
        "baskets": len(rows),
        "stopout_share": _share(rows, "stopout"),
        "big_loss_share": _share(rows, "big_loss"),
        "split_at": datetime.fromtimestamp(rows[cut]["start"], tz=timezone.utc).isoformat() if check else None,
        "discovery": {"n": len(disc), "stopout_share": _share(disc, "stopout")},
        "check": {"n": len(check), "stopout_share": _share(check, "stopout")},
    }
    out = []
    for name, _test in RULES:
        hit = [r for r in rows if name in r["hits"]]
        miss = [r for r in rows if name not in r["hits"]]
        if not hit:
            continue
        hd, hc = [r for r in disc if name in r["hits"]], [r for r in check if name in r["hits"]]
        md, mc = [r for r in disc if name not in r["hits"]], [r for r in check if name not in r["hits"]]
        q_better = q_seen = 0
        for q in quarters:
            qh = [r for r in hit if r["quarter"] == q]
            qm = [r for r in miss if r["quarter"] == q]
            if len(qh) >= 5 and qm:
                q_seen += 1
                if _share(qh, "stopout") > _share(qm, "stopout"):
                    q_better += 1
        cont = [r["net_usd"] - r["hits"][name]["close_now_usd"] for r in hit]
        ci = _day_bootstrap(hit, lambda s: _share(s, "stopout"), n=boot, rng=rng)
        ci_cont = _day_bootstrap(hit, lambda s: sum(r["net_usd"] - r["hits"][name]["close_now_usd"] for r in s) / len(s) if s else None, n=boot, rng=rng)
        out.append({
            "rule": name,
            "reached": len(hit),
            "stopout": sum(1 for r in hit if r["stopout"]),
            "stopout_share": _share(hit, "stopout"),
            "stopout_ci": ci,
            "stopout_share_not_reached": _share(miss, "stopout"),
            "big_loss_share": _share(hit, "big_loss"),
            "sum_usd": round(sum(r["net_usd"] for r in hit), 0),
            "per_001_lot_median": statistics.median(r["per_001_lot"] for r in hit),
            "continue_vs_close_mean": round(statistics.fmean(cont), 1),
            "continue_vs_close_median": round(statistics.median(cont), 1),
            "continue_vs_close_sum": round(sum(cont), 0),
            "continue_vs_close_ci": ci_cont,
            "continue_worse_share": sum(1 for c in cont if c < 0) / len(cont),
            "discovery": {"reached": len(hd), "stopout_share": _share(hd, "stopout"), "not_reached": _share(md, "stopout")},
            "check": {"reached": len(hc), "stopout_share": _share(hc, "stopout"), "not_reached": _share(mc, "stopout")},
            "holds_in_check": bool(hc) and bool(mc) and _share(hc, "stopout") > _share(mc, "stopout") and len(hc) >= 10,
            "quarters": f"{q_better}/{q_seen}",
            "p": _p_two_prop(sum(1 for r in hit if r["stopout"]), len(hit), sum(1 for r in miss if r["stopout"]), len(miss)),
        })
    for row, q in zip(out, by_adjust([r["p"] for r in out])):
        row["q_by"] = q
    return {"base": base, "rules": out}


def compare_start(rows: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> dict[str, Any]:
    """Share of each first-decision feature value among stop-out baskets vs the rest."""

    so = [r for r in rows if r["stopout"]]
    rest = [r for r in rows if not r["stopout"]]
    out = {}
    for key in keys:
        vals = sorted({r["first_features"].get(key, "?") for r in rows})
        out[key] = [{
            "value": v,
            "stopout": sum(1 for r in so if r["first_features"].get(key, "?") == v) / len(so) if so else None,
            "rest": sum(1 for r in rest if r["first_features"].get(key, "?") == v) / len(rest) if rest else None,
        } for v in vals]
    return out


# --------------------------------------------------------------------------
# warning levels (grey / amber / red; there is no "safe" colour)
# --------------------------------------------------------------------------
# Thresholds were chosen after reading the XM ladder (2025-07..2026-12), so the
# check-period numbers are not an independent test; new trades are.
RED_BUFFER_DAYS = 0.25
AMBER_BUFFER_DAYS = 1.0
RED_LOTS_X, AMBER_LOTS_X = 5.0, 3.0
ADDS_AGAINST = 2
LEVEL_NAMES = ("grey", "amber", "red")


def level_of(state: Mapping[str, Any]) -> tuple[int, list[str]]:
    """(0 grey / 1 amber / 2 red, the reasons that set it), from one step's state."""

    b, adds, lots_x, both = state.get("buffer_days"), state.get("adds_against") or 0, state.get("lots_x") or 0, bool(state.get("both_sides"))
    red, amber = [], []
    if b is not None and b < RED_BUFFER_DAYS:
        red.append(f"계좌 여유가 하루 변동폭의 {b:.2f}배")
    elif b is not None and b < AMBER_BUFFER_DAYS:
        amber.append(f"계좌 여유가 하루 변동폭의 {b:.2f}배")
    if adds >= ADDS_AGAINST and both:
        red.append(f"손실 중 추가 {adds}회 + 양방향 보유")
    elif adds >= ADDS_AGAINST:
        amber.append(f"손실 중 추가 {adds}회")
    if lots_x >= RED_LOTS_X:
        red.append(f"열린 랏이 첫 진입의 {lots_x:g}배")
    elif lots_x >= AMBER_LOTS_X:
        amber.append(f"열린 랏이 첫 진입의 {lots_x:g}배")
    if red:
        return 2, red + amber
    return (1, amber) if amber else (0, [])


def live_state(snapshot: Mapping[str, Any], symbol: str, day_range: float | None) -> dict[str, Any]:
    """The open positions on ``symbol`` in an account snapshot, read like a basket step.

    Only positions still open are seen, so adds that were already closed inside the
    same run are not counted; the light can only be lower than the review's.
    """

    pos = sorted((p for p in snapshot.get("positions", []) if p.get("symbol") == symbol), key=lambda p: (p["time"], p["position_id"]))
    money = snapshot.get("money") or {}
    out: dict[str, Any] = {"symbol": symbol, "positions": len(pos), "equity": money.get("equity"), "balance": money.get("balance"),
                           "margin_level": money.get("margin_level"), "day_range": None if day_range is None else round(day_range, 2)}
    if not pos:
        out.update(level=0, level_name=LEVEL_NAMES[0], reasons=[], note="열린 포지션 없음")
        return out
    first = pos[0]
    sign0 = 1 if first["side"] == "long" else -1
    adds = sum(1 for p in pos[1:] if p["side"] == first["side"] and sign0 * (p["price_open"] - first["price_open"]) < 0)
    lots = sum(p["volume"] for p in pos)
    net = sum((1 if p["side"] == "long" else -1) * p["volume"] for p in pos)
    cs = first.get("contract_size") or 100.0
    equity = float(money.get("equity") or 0.0)
    buffer_pts = equity / (abs(net) * cs) if abs(net) > 1e-9 else None
    state = {
        "adds_against": adds,
        "lots_x": round(lots / first["volume"], 2) if first["volume"] else None,
        "both_sides": len({p["side"] for p in pos}) > 1,
        "open_lots": round(lots, 2),
        "net_lots": round(net, 2),
        "buffer_pts": None if buffer_pts is None else round(buffer_pts, 1),
        "buffer_days": None if buffer_pts is None or not day_range else round(buffer_pts / day_range, 2),
        "open_profit": round(sum(p["profit"] + p.get("swap", 0.0) for p in pos), 2),
        "first_at": first["time"],
    }
    lvl, reasons = level_of(state)
    out.update(state, level=lvl, level_name=LEVEL_NAMES[lvl], reasons=reasons)
    return out


# --------------------------------------------------------------------------
# the whole review from stored data (journal entries, bars, balance operations)
# --------------------------------------------------------------------------
def balance_curve(entries: Sequence[Mapping[str, Any]], balance_ops: Sequence[Mapping[str, Any]]) -> list[tuple[float, float, float]]:
    """(utc, balance, credit) after each deposit, withdrawal, credit and position close."""

    from .my_patterns import _ts

    events = [(float(o["at"]), float(o["amount"]), o["type"] == 3) for o in balance_ops]
    if any(o["type"] == "pnl" for o in balance_ops):
        entries = ()          # the account's own deal money is there already, every symbol
    for e in entries:
        b = e.get("broker") or {}
        if b.get("closed") and e.get("exit_ts"):
            events.append((_ts(e["exit_ts"]), float(b.get("net_usd") or 0.0), False))
    events.sort(key=lambda x: x[0])
    bal = credit = 0.0
    out = []
    for t, amount, is_credit in events:
        if is_credit:
            credit += amount
        else:
            bal += amount
        out.append((t, round(bal, 2), round(credit, 2)))
    return out


def build_review(entries: Sequence[Mapping[str, Any]], bars_by_symbol: Mapping[str, Sequence], balance_ops: Sequence[Mapping[str, Any]], *, boot: int = 1000) -> dict[str, Any]:
    from .my_patterns import BarIndex, build, episodes

    decisions = build(entries, bars_by_symbol)
    if not decisions:
        return {"baskets": 0}
    cs: dict[str, list[float]] = defaultdict(list)
    for e in entries:
        b = e.get("broker") or {}
        if b.get("contract_size"):
            cs[e["symbol"]].append(float(b["contract_size"]))
    usd_pt = {k: statistics.median(v) for k, v in cs.items()}
    idx = {s: BarIndex(b) for s, b in bars_by_symbol.items() if b}

    def atr_at(sym, t):
        i = idx.get(sym)
        return i.atr(i.before(t)) if i else None

    day_ranges = {s: daily_ranges(b) for s, b in bars_by_symbol.items()}

    def day_range_at(sym, t):
        return day_range_before(day_ranges.get(sym), t)

    acct = Account(balance_curve(entries, balance_ops), decisions, usd_pt, day_range_at) if balance_ops else None
    rows = basket_rows(episodes(decisions), usd_pt, atr_at, acct)
    lad = ladder(rows, boot=boot)
    levels = []
    for lvl in range(3):
        g = [r for r in rows if max(level_of(s)[0] for s in r["steps"]) == lvl]
        levels.append({"level": LEVEL_NAMES[lvl], "baskets": len(g), "stopouts": sum(1 for r in g if r["stopout"]),
                       "big_losses": sum(1 for r in g if r["big_loss"]), "sum_usd": round(sum(r["net_usd"] for r in g), 0)})
    keep = ("rule", "reached", "stopout", "stopout_share", "stopout_ci", "stopout_share_not_reached", "big_loss_share", "sum_usd",
            "continue_vs_close_median", "continue_vs_close_sum", "continue_worse_share", "holds_in_check", "quarters", "q_by")
    return {
        "baskets": len(rows),
        "from": datetime.fromtimestamp(rows[0]["start"], tz=timezone.utc).isoformat(),
        "to": datetime.fromtimestamp(rows[-1]["end"], tz=timezone.utc).isoformat(),
        "stopout_baskets": sum(1 for r in rows if r["stopout"]),
        "sum_usd": round(sum(r["net_usd"] for r in rows), 0),
        "has_balance": acct is not None,
        "base": lad["base"],
        "levels": levels,
        "rules": [{k: r[k] for k in keep} for r in lad["rules"]],
    }


def daily_ranges(bars: Sequence) -> tuple[list[str], list[float]]:
    hl: dict[str, tuple[float, float]] = {}
    for b in bars:
        k = _day(b.timestamp.timestamp())
        h, l = hl.get(k, (b.high, b.low))
        hl[k] = (max(h, b.high), min(l, b.low))
    days = sorted(hl)
    return days, [hl[d][0] - hl[d][1] for d in days]


def day_range_before(ranges: tuple[list[str], list[float]] | None, t: float, n: int = 20) -> float | None:
    """Median high-low of the ``n`` trading days before the one containing ``t``."""

    if not ranges:
        return None
    days, rng = ranges
    k = bisect.bisect_left(days, _day(t))
    prev = rng[max(0, k - n):k]
    return statistics.median(prev) if len(prev) >= 5 else None


# --------------------------------------------------------------------------
# the chart's "내 패턴" panel (also the evidence the "의견 받기" review reads)
# --------------------------------------------------------------------------
def pattern_panel(repo: Any, symbol: str, *, now: datetime | None = None) -> dict[str, Any]:
    """The light for the open positions now, and how my past baskets ended per state."""

    from datetime import timedelta

    from .journal import merged_bars

    accounts = repo.goldlab_account_list()
    if not accounts:
        return {"status": "empty"}
    # the account the terminal is logged into now = the newest snapshot
    active = max(accounts, key=lambda a: str(a.get("read_at") or ""))
    now = now or datetime.now(timezone.utc)
    bars = merged_bars(repo, symbol, now - timedelta(days=40), with_fresh=False)
    day_range = day_range_before(daily_ranges(bars), now.timestamp())
    live = live_state(active, symbol, day_range)
    recent = repo.goldlab_journal_list(symbol, since=now - timedelta(hours=30), limit=300)
    stopouts = [e["exit_ts"] for e in recent if (e.get("broker") or {}).get("server") == active.get("server")
                and (e.get("broker") or {}).get("exit_kind") == "stopout" and e.get("exit_ts")]
    if stopouts:
        live["last_stopout_at"] = max(str(s) for s in stopouts)
    with_review = [a for a in accounts if (a.get("review") or {}).get("baskets")]
    own = active if (active.get("review") or {}).get("baskets") else None
    review_acct = own or (max(with_review, key=lambda a: a["review"]["baskets"]) if with_review else None)
    return {
        "status": "ok",
        "account": {"server": active.get("server"), "mode": active.get("mode"), "read_at": active.get("read_at")},
        "live": live,
        "review": (review_acct or {}).get("review"),
        "review_server": (review_acct or {}).get("server"),
        "review_is_other_account": bool(review_acct) and review_acct is not active,
        "_snapshot": active,
        "_day_range": day_range,
    }
