"""My own trades, grouped into decisions, each with the market and behaviour around it.

The goal is not to collect trades but to see in which situations *my* decisions
won and in which they lost. Every feature is computed from what was known before
the decision's entry bar opened (bars that had finished, trades that had closed),
so a feature can be used as a condition. Results (points, dollars, holding time)
are outcomes and are never used as conditions.

Splits are tested out of sample: cells are read on the first two thirds of the
decisions (by time) and checked on the last third.

No order is placed anywhere; this reads the journal and the stored bars.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from .data import Bar

KST = ZoneInfo("Asia/Seoul")
BAR = 300
ATR_BARS = 14
SESSION_GAP = 30 * 60          # a gap longer than this starts a new trading session in the bars
MIN_CELL = 40                  # decisions a cell needs in the discovery part to be read at all
EPISODE_LINK_MAX = 24 * 3600   # longest a single position keeps a basket open
MIN_CHECK = 20                 # ... and in the check part to count as confirmed


# --------------------------------------------------------------------------
# decisions
# --------------------------------------------------------------------------
@dataclass
class Decision:
    """One or more positions opened in the same five-minute bar, same account, symbol and side."""

    account: str
    symbol: str
    side: str
    entry_at: float                         # epoch of the first entry
    entry_price: float                      # volume-weighted, futures level
    volume: float
    exit_at: float                          # last exit
    points: float                           # volume-weighted move in the trade's favour, futures points
    net_usd: float
    stopout: bool
    had_stop: bool
    ids: list[str] = field(default_factory=list)
    features: dict[str, Any] = field(default_factory=dict)

    @property
    def win(self) -> bool:
        return self.net_usd > 0


def _ts(value: Any) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def decisions_from_entries(entries: Iterable[Mapping[str, Any]]) -> list[Decision]:
    """Closed account trades only (entries with a ``broker`` block), grouped per entry bar."""

    groups: dict[tuple, list[Mapping[str, Any]]] = defaultdict(list)
    for e in entries:
        b = e.get("broker") or {}
        if not b.get("closed") or e.get("exit_price") is None:
            continue
        at = _ts(e["entry_ts"])
        groups[(b.get("server") or "", e["symbol"], e["side"], int(at // BAR))].append(e)
    out = []
    for (account, symbol, side, _bar), items in groups.items():
        vol = sum(float(i["broker"]["volume"]) for i in items)
        sign = 1 if side == "long" else -1
        price = sum(float(i["entry_price"]) * float(i["broker"]["volume"]) for i in items) / vol
        points = sum(sign * (float(i["exit_price"]) - float(i["entry_price"])) * float(i["broker"]["volume"]) for i in items) / vol
        out.append(Decision(
            account=account, symbol=symbol, side=side,
            entry_at=min(_ts(i["entry_ts"]) for i in items),
            entry_price=round(price, 2), volume=round(vol, 2),
            exit_at=max(_ts(i["exit_ts"]) for i in items),
            points=round(points, 2),
            net_usd=round(sum(float(i["broker"]["net_usd"]) for i in items), 2),
            stopout=any(i["broker"].get("exit_kind") == "stopout" for i in items),
            had_stop=any(i.get("stop") is not None or i["broker"].get("sl") for i in items),
            ids=[i["id"] for i in items],
        ))
    out.sort(key=lambda d: d.entry_at)
    return out


# --------------------------------------------------------------------------
# market features (bars finished before the entry bar opened)
# --------------------------------------------------------------------------
class BarIndex:
    def __init__(self, bars: Sequence[Bar]):
        self.bars = sorted(bars, key=lambda b: b.timestamp)
        self.t = [b.timestamp.timestamp() for b in self.bars]
        tr = []
        for i, b in enumerate(self.bars):
            prev = self.bars[i - 1].close if i else b.close
            tr.append(max(b.high - b.low, abs(b.high - prev), abs(b.low - prev)))
        self.tr = tr
        # session start index for every bar
        start, self.session_start = 0, []
        for i in range(len(self.t)):
            if i and self.t[i] - self.t[i - 1] > SESSION_GAP:
                start = i
            self.session_start.append(start)

    def before(self, epoch: float) -> int:
        """Index one past the last bar that finished before the bar containing ``epoch`` opened."""

        return bisect.bisect_left(self.t, (epoch // BAR) * BAR)

    def atr(self, end: int, n: int = ATR_BARS) -> float | None:
        if end < n:
            return None
        return sum(self.tr[end - n:end]) / n


def _bucket(value: float | None, edges: Sequence[float], names: Sequence[str]) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "?"
    for edge, name in zip(edges, names):
        if value < edge:
            return name
    return names[-1]


def session_name(hour_kst: int) -> str:
    if 7 <= hour_kst < 15:
        return "아시아"
    if 15 <= hour_kst < 21:
        return "유럽"
    if hour_kst >= 21 or hour_kst < 2:
        return "미국 전반"
    return "미국 후반"


def market_features(d: Decision, idx: BarIndex) -> dict[str, Any]:
    end = idx.before(d.entry_at)
    if end < 300:
        return {"bars": "부족"}
    atr = idx.atr(end)
    last = idx.bars[end - 1].close
    sign = 1 if d.side == "long" else -1
    if not atr:
        return {"bars": "부족"}

    def move(n):
        return (last - idx.bars[end - 1 - n].close) / atr if end - 1 - n >= 0 else None

    atr_hist = [idx.atr(i) for i in range(max(ATR_BARS, end - 288 * 20), end, 12)]
    atr_hist = [a for a in atr_hist if a]
    vol_ratio = atr / statistics.median(atr_hist) if atr_hist else None
    s0 = idx.session_start[end - 1]
    hi = max(b.high for b in idx.bars[s0:end])
    lo = min(b.low for b in idx.bars[s0:end])
    pos = (last - lo) / (hi - lo) if hi > lo else 0.5
    m30, m1h, m4h = move(6), move(12), move(48)
    when = datetime.fromtimestamp(d.entry_at, tz=timezone.utc).astimezone(KST)
    # "with" = the price had been going my way (chase); "against" = I faded the move
    return {
        "시간대": session_name(when.hour),
        "요일": "월화수목금토일"[when.weekday()],
        "시각": f"{when.hour:02d}시",
        "직전30분": _bucket(None if m30 is None else sign * m30, (-1.0, -0.3, 0.3, 1.0), ("크게 역행", "역행", "보합", "순행", "크게 순행")),
        "직전1시간": _bucket(None if m1h is None else sign * m1h, (-1.5, -0.5, 0.5, 1.5), ("크게 역행", "역행", "보합", "순행", "크게 순행")),
        "직전4시간": _bucket(None if m4h is None else sign * m4h, (-3.0, -1.0, 1.0, 3.0), ("크게 역행", "역행", "보합", "순행", "크게 순행")),
        "변동성": _bucket(vol_ratio, (0.7, 1.3, 2.0), ("낮음", "보통", "높음", "매우 높음")),
        # where in today's range, seen from my side: 0 = at my worst end (buying the high / selling the low is 1)
        "세션 범위 위치": _bucket(pos if d.side == "long" else 1 - pos, (0.2, 0.4, 0.6, 0.8), ("유리한 끝", "유리", "가운데", "불리", "불리한 끝")),
        "방향": "매수" if d.side == "long" else "매도",
    }


# --------------------------------------------------------------------------
# behaviour features (only trades and closes that happened before the entry)
# --------------------------------------------------------------------------
def behaviour_features(decisions: Sequence[Decision]) -> None:
    by_account: dict[str, list[Decision]] = defaultdict(list)
    for d in decisions:
        by_account[d.account].append(d)
    for items in by_account.values():
        items.sort(key=lambda d: d.entry_at)
        closes = sorted((d.exit_at, d.net_usd) for d in items)
        close_t = [c[0] for c in closes]
        vols: list[float] = []
        for i, d in enumerate(items):
            # open at entry, same symbol: opened earlier, not yet closed
            same = [p for p in items[max(0, i - 400):i] if p.symbol == d.symbol and p.exit_at > d.entry_at]
            same_side = sum(1 for p in same if p.side == d.side)
            k = bisect.bisect_left(close_t, d.entry_at)
            last_loss = next((close_t[j] for j in range(k - 1, max(-1, k - 200), -1) if closes[j][1] < 0), None)
            since_loss = (d.entry_at - last_loss) / 60 if last_loss is not None else None
            day0 = datetime.fromtimestamp(d.entry_at, tz=timezone.utc).astimezone(KST).replace(hour=7, minute=0, second=0, microsecond=0)
            if datetime.fromtimestamp(d.entry_at, tz=timezone.utc).astimezone(KST).hour < 7:
                day0 -= timedelta(days=1)
            j0 = bisect.bisect_left(close_t, day0.timestamp())
            day_pnl = sum(c[1] for c in closes[j0:k])
            nth = sum(1 for p in items[max(0, i - 400):i] if p.entry_at >= day0.timestamp()) + 1
            ref = statistics.median(vols[-50:]) if len(vols) >= 10 else None
            vols.append(d.volume)
            d.features.update({
                "물타기 깊이": _bucket(same_side, (1, 2, 4), ("없음", "1개 위", "2~3개 위", "4개 이상 위")),
                "반대 포지션": "있음" if len(same) > same_side else "없음",
                "손실 뒤 경과": _bucket(since_loss, (5, 30, 240), ("5분 안", "30분 안", "4시간 안", "4시간 넘음")),
                "랏 크기": _bucket(None if ref is None else d.volume / ref, (0.75, 1.5, 3.0), ("평소보다 작게", "평소", "1.5~3배", "3배 이상")),
                "그날 몇 번째": _bucket(nth, (2, 6, 16), ("첫 거래", "2~5번째", "6~15번째", "16번째 이후")),
                "그날 손익": _bucket(day_pnl, (-200, -20, 20, 200), ("큰 손실 중", "손실 중", "본전", "이익 중", "큰 이익 중")),
                "스톱": "걸었음" if d.had_stop else "없음",
            })


# --------------------------------------------------------------------------
# cells: discovery / check
# --------------------------------------------------------------------------
def _stats(items: Sequence[Decision]) -> dict[str, Any]:
    n = len(items)
    if not n:
        return {"n": 0}
    wins = sum(1 for d in items if d.win)
    return {
        "n": n,
        "win_rate": round(wins / n, 3),
        "avg_points": round(statistics.fmean(d.points for d in items), 2),
        "avg_usd": round(statistics.fmean(d.net_usd for d in items), 2),
        "sum_usd": round(sum(d.net_usd for d in items), 0),
        "stopouts": sum(1 for d in items if d.stopout),
    }


def cells(decisions: Sequence[Decision], *, pairs: bool = True, split: float = 2 / 3) -> dict[str, Any]:
    usable = [d for d in decisions if d.features.get("bars") != "부족" and "시간대" in d.features]
    usable.sort(key=lambda d: d.entry_at)
    cut = int(len(usable) * split)
    disc, check = usable[:cut], usable[cut:]
    base_d, base_c = _stats(disc), _stats(check)
    names = sorted({k for d in usable for k in d.features if k not in ("bars", "시각")})
    keys: list[tuple[str, ...]] = [(n,) for n in names]
    if pairs:
        keys += [(a, b) for i, a in enumerate(names) for b in names[i + 1:]]
    rows = []
    for key in keys:
        groups_d: dict[tuple, list[Decision]] = defaultdict(list)
        groups_c: dict[tuple, list[Decision]] = defaultdict(list)
        for d in disc:
            groups_d[tuple(d.features.get(k, "?") for k in key)].append(d)
        for d in check:
            groups_c[tuple(d.features.get(k, "?") for k in key)].append(d)
        for val, items in groups_d.items():
            if len(items) < MIN_CELL or "?" in val:
                continue
            sd, sc = _stats(items), _stats(groups_c.get(val, []))
            lift_d = sd["win_rate"] - base_d["win_rate"]
            edge_d = sd["avg_points"] - base_d["avg_points"]
            confirmed = None
            if sc["n"] >= MIN_CHECK:
                lift_c = sc["win_rate"] - base_c["win_rate"]
                edge_c = sc["avg_points"] - base_c["avg_points"]
                confirmed = (lift_d > 0) == (lift_c > 0) and (edge_d > 0) == (edge_c > 0) and abs(lift_c) >= 0.03
            rows.append({
                "cell": " · ".join(f"{k}={v}" for k, v in zip(key, val)),
                "size": len(key),
                "discovery": sd,
                "check": sc,
                "win_lift": round(lift_d, 3),
                "points_edge": round(edge_d, 2),
                "z": round(_z(sd["win_rate"], base_d["win_rate"], sd["n"]), 2),
                "confirmed": confirmed,
            })
    rows.sort(key=lambda r: -abs(r["z"]))
    return {"base": {"discovery": base_d, "check": base_c, "split_at": datetime.fromtimestamp(usable[cut].entry_at, tz=timezone.utc).isoformat() if check else None}, "rows": rows}


def _z(p: float, p0: float, n: int) -> float:
    if n <= 0 or p0 <= 0 or p0 >= 1:
        return 0.0
    return (p - p0) / math.sqrt(p0 * (1 - p0) / n)


def build(entries: Iterable[Mapping[str, Any]], bars_by_symbol: Mapping[str, Sequence[Bar]]) -> list[Decision]:
    decisions = decisions_from_entries(entries)
    indexes = {sym: BarIndex(bars) for sym, bars in bars_by_symbol.items()}
    for d in decisions:
        idx = indexes.get(d.symbol)
        d.features.update(market_features(d, idx) if idx else {"bars": "부족"})
    behaviour_features(decisions)
    return decisions


# --------------------------------------------------------------------------
# episodes: flat to flat, per account and symbol (the independent unit)
# --------------------------------------------------------------------------
@dataclass
class Episode:
    account: str
    symbol: str
    decisions: list[Decision]

    @property
    def start(self) -> float:
        return self.decisions[0].entry_at

    @property
    def end(self) -> float:
        return max(d.exit_at for d in self.decisions)

    @property
    def net_usd(self) -> float:
        return round(sum(d.net_usd for d in self.decisions), 2)

    @property
    def stopout(self) -> bool:
        return any(d.stopout for d in self.decisions)

    def profile(self) -> dict[str, Any]:
        first = self.decisions[0]
        sign = 1 if first.side == "long" else -1
        # peak lots open at once, and adds made while the first decision was under water
        events = sorted([(d.entry_at, d.volume) for d in self.decisions] + [(d.exit_at, -d.volume) for d in self.decisions])
        open_lots = peak = 0.0
        for _t, v in events:
            open_lots += v
            peak = max(peak, open_lots)
        adds = self.decisions[1:]
        against = [d for d in adds if d.side == first.side and sign * (d.entry_price - first.entry_price) < 0]
        sides = {d.side for d in self.decisions}
        return {
            "decisions": len(self.decisions),
            "peak_lots": round(peak, 2),
            "first_lots": first.volume,
            "adds_against": len(against),
            "both_sides": len(sides) > 1,
            "minutes": round((self.end - self.start) / 60),
            "first_net": first.net_usd,
            "adds_net": round(sum(d.net_usd for d in adds), 2),
            "net_usd": self.net_usd,
            "stopout": self.stopout,
        }


def episodes(decisions: Sequence[Decision]) -> list[Episode]:
    out: list[Episode] = []
    by_key: dict[tuple[str, str], list[Decision]] = defaultdict(list)
    for d in decisions:
        by_key[(d.account, d.symbol)].append(d)
    for (account, symbol), items in by_key.items():
        items.sort(key=lambda d: d.entry_at)
        current: list[Decision] = []
        open_until = -1.0
        for d in items:
            if current and d.entry_at >= open_until:
                out.append(Episode(account, symbol, current))
                current, open_until = [], -1.0
            current.append(d)
            # a position left open for days would chain months into one basket; it links for a day at most
            open_until = max(open_until, min(d.exit_at, d.entry_at + EPISODE_LINK_MAX))
        if current:
            out.append(Episode(account, symbol, current))
    out.sort(key=lambda e: e.start)
    return out
