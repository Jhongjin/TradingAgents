"""Bring the operator's MetaTrader 5 trades into the journal, so the lab can review them.

Read-only. Only ``initialize``, ``account_info``, ``terminal_info``, ``symbol_info``,
``symbol_info_tick``, ``history_deals_get``, ``history_orders_get``, ``positions_get``,
``copy_rates_range`` and ``shutdown`` are called. No order function is used.

Three things differ between a broker trade and a journal entry, and each is handled
explicitly:

* **Clock.** MT5 stamps deals and bars in the trade server's time (UTC+2 / UTC+3 for
  most brokers, switching with daylight saving). The offset is not taken on trust: for
  every server-clock day it is the shift (0..4 hours) under which the broker's 5-minute returns line
  up best with the lab's own futures bars.
* **Price.** The broker quotes spot CFDs (XAUUSD, NAS100); the lab charts futures
  (GC=F, NQ=F). The gap (basis) is measured at the entry from the bars just before it
  and added to every price of that trade (entry, exit, stop, target), so point moves on
  the chart equal the moves the account actually had.
* **Money.** The lab's contract math would price 0.01 lot as a whole futures contract.
  An imported entry carries the account's own figures (profit, commission, swap, fee)
  in ``entry["broker"]`` and the grade uses those.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Sequence

BAR = 300
BROKER_PREFIXES = (("XAUUSD", "GC=F"), ("GOLD", "GC=F"), ("NAS100", "NQ=F"), ("US100", "NQ=F"), ("USTEC", "NQ=F"), ("NDX", "NQ=F"))
OFFSET_CANDIDATES = (0, 1, 2, 3, 4)
MIN_PAIRS = 120             # returns a day needs before its offset is trusted
MIN_CORR = 0.5
BASIS_LOOKBACK_BARS = 12
BASIS_FALLBACK_SECONDS = 6 * 3600
DEAL_BUY, DEAL_SELL = 0, 1
ENTRY_IN, ENTRY_OUT, ENTRY_INOUT, ENTRY_OUT_BY = 0, 1, 2, 3
REASON_SL, REASON_TP, REASON_SO = 4, 5, 6
EXIT_KIND = {REASON_SL: "stop", REASON_TP: "target", REASON_SO: "stopout"}
ID_PREFIX = "mt5-"


def lab_symbol(broker_symbol: str) -> str | None:
    name = (broker_symbol or "").upper()
    for prefix, lab in BROKER_PREFIXES:
        if name.startswith(prefix):
            return lab
    return None


# --------------------------------------------------------------------------
# deals -> positions
# --------------------------------------------------------------------------
@dataclass
class Position:
    position_id: int
    broker_symbol: str
    symbol: str
    side: str                       # long | short
    volume: float
    contract_size: float
    entry_time: int                 # server clock, epoch-like seconds
    entry_price: float
    exit_time: int | None = None
    exit_price: float | None = None
    closed_volume: float = 0.0
    profit: float = 0.0
    commission: float = 0.0
    swap: float = 0.0
    fee: float = 0.0
    exit_kind: str | None = None    # stop | target | stopout | manual
    sl: float | None = None
    tp: float | None = None
    deals: list[int] = field(default_factory=list)

    @property
    def closed(self) -> bool:
        return self.exit_time is not None and self.closed_volume >= self.volume - 1e-9

    @property
    def net(self) -> float:
        return round(self.profit + self.commission + self.swap + self.fee, 2)

    @property
    def usd_per_point(self) -> float:
        return self.volume * self.contract_size


def _get(deal: Any, key: str) -> Any:
    return deal[key] if isinstance(deal, Mapping) else getattr(deal, key)


def build_positions(
    deals: Iterable[Any],
    *,
    contract_sizes: Mapping[str, float],
    stops: Mapping[int, tuple[float | None, float | None]] | None = None,
) -> tuple[list[Position], Counter]:
    """One ``Position`` per MT5 position id, from its deals. Skipped deals are counted by reason."""

    stops = stops or {}
    skipped: Counter = Counter()
    grouped: dict[int, list[Any]] = defaultdict(list)
    for deal in deals:
        kind, symbol = int(_get(deal, "type")), str(_get(deal, "symbol") or "")
        if kind not in (DEAL_BUY, DEAL_SELL) or not symbol:
            skipped["balance"] += 1                         # deposits, withdrawals, credits
            continue
        if lab_symbol(symbol) is None:
            skipped[f"symbol:{symbol}"] += 1
            continue
        grouped[int(_get(deal, "position_id"))].append(deal)

    positions: list[Position] = []
    for pid, items in grouped.items():
        items.sort(key=lambda d: (int(_get(d, "time_msc") or 0), int(_get(d, "ticket"))))
        ins = [d for d in items if int(_get(d, "entry")) == ENTRY_IN]
        outs = [d for d in items if int(_get(d, "entry")) in (ENTRY_OUT, ENTRY_OUT_BY)]
        if any(int(_get(d, "entry")) == ENTRY_INOUT for d in items):
            skipped["reversal"] += 1                        # netting-account flip: not one clean position
            continue
        if not ins:
            skipped["opened_before_range"] += 1
            continue
        symbol = str(_get(ins[0], "symbol"))
        volume = sum(float(_get(d, "volume")) for d in ins)
        price = sum(float(_get(d, "price")) * float(_get(d, "volume")) for d in ins) / volume
        pos = Position(
            position_id=pid,
            broker_symbol=symbol,
            symbol=lab_symbol(symbol) or "",
            side="long" if int(_get(ins[0], "type")) == DEAL_BUY else "short",
            volume=round(volume, 4),
            contract_size=float(contract_sizes.get(symbol) or 1.0),
            entry_time=int(_get(ins[0], "time")),
            entry_price=round(price, 5),
            deals=[int(_get(d, "ticket")) for d in items],
        )
        sl, tp = stops.get(pid, (None, None))
        pos.sl, pos.tp = (sl or None), (tp or None)
        for d in items:
            pos.profit += float(_get(d, "profit") or 0.0)
            pos.commission += float(_get(d, "commission") or 0.0)
            pos.swap += float(_get(d, "swap") or 0.0)
            pos.fee += float(_get(d, "fee") or 0.0)
        if outs:
            out_volume = sum(float(_get(d, "volume")) for d in outs)
            pos.closed_volume = round(out_volume, 4)
            pos.exit_price = round(sum(float(_get(d, "price")) * float(_get(d, "volume")) for d in outs) / out_volume, 5)
            pos.exit_time = int(_get(outs[-1], "time"))
            pos.exit_kind = EXIT_KIND.get(int(_get(outs[-1], "reason") or 0), "manual")
            if not pos.closed:
                pos.exit_time = pos.exit_price = None      # partly closed: still open on the chart
                pos.exit_kind = None
        positions.append(pos)
    positions.sort(key=lambda p: p.entry_time)
    return positions, skipped


# --------------------------------------------------------------------------
# server clock -> UTC
# --------------------------------------------------------------------------
def _returns(series: Mapping[int, float]) -> dict[int, float]:
    out = {}
    for t, close in series.items():
        prev = series.get(t - BAR)
        if prev and close and prev > 0 and close > 0:
            out[t] = math.log(close / prev)
    return out


def _corr(xs: Sequence[float], ys: Sequence[float]) -> float:
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else 0.0


def day_key(server_epoch: int) -> int:
    return server_epoch // 86400


def estimate_offsets(broker_closes: Mapping[int, float], lab_closes: Mapping[int, float]) -> dict[int, dict[str, Any]]:
    """Per server-clock day (``day_key``): the hour shift that best aligns broker bars with lab bars.

    ``broker_closes`` is keyed by the broker bar's open time on the server clock,
    ``lab_closes`` by the lab bar's open time in UTC. A broker bar at server time s
    lines up with the lab bar at s - hours*3600.
    """

    rb, rl = _returns(broker_closes), _returns(lab_closes)
    days: dict[int, list[int]] = defaultdict(list)
    for t in rb:
        days[day_key(t)].append(t)                          # per day, so a daylight-saving switch mid-week is caught
    out: dict[int, dict[str, Any]] = {}
    for day, stamps in days.items():
        scores = {}
        for hours in OFFSET_CANDIDATES:
            pairs = [(rb[t], rl[t - hours * 3600]) for t in stamps if (t - hours * 3600) in rl]
            if len(pairs) >= MIN_PAIRS:
                scores[hours] = (_corr([a for a, _ in pairs], [b for _, b in pairs]), len(pairs))
        if not scores:
            continue
        best = max(scores, key=lambda h: scores[h][0])
        corr, n = scores[best]
        if corr >= MIN_CORR:
            out[day] = {"hours": best, "corr": round(corr, 3), "pairs": n}
    return out


def offset_for(server_epoch: int, offsets: Mapping[int, Mapping[str, Any]], fallback: int) -> tuple[int, str]:
    """The offset for a moment: its own day, else the nearest measured day (up to 3 away), else the live offset."""

    day = day_key(server_epoch)
    if day in offsets:
        return int(offsets[day]["hours"]), "measured"
    if offsets:
        near = min(offsets, key=lambda d: (abs(d - day), d))
        if abs(near - day) <= 3:
            return int(offsets[near]["hours"]), "neighbour_day"
    return fallback, "live_clock"


# --------------------------------------------------------------------------
# spot -> futures price level
# --------------------------------------------------------------------------
def basis_at(utc_epoch: int, broker_by_utc: Mapping[int, float], lab_by_utc: Mapping[int, float]) -> tuple[float | None, int]:
    """Median (lab close - broker close) over the finished bars just before ``utc_epoch``.

    Uses the last ``BASIS_LOOKBACK_BARS`` bars both sides have; if the hour before is
    empty (a pause), looks back up to six hours. Returns (basis, bars used).
    """

    open_at = (utc_epoch // BAR) * BAR
    for span in (BASIS_LOOKBACK_BARS * BAR, BASIS_FALLBACK_SECONDS):
        diffs = [lab_by_utc[t] - broker_by_utc[t] for t in range(open_at - span, open_at, BAR) if t in lab_by_utc and t in broker_by_utc]
        if len(diffs) >= 3:
            diffs = diffs[-BASIS_LOOKBACK_BARS:]
            return round(statistics.median(diffs), 2), len(diffs)
    return None, 0


# --------------------------------------------------------------------------
# position -> journal entry
# --------------------------------------------------------------------------
OPS_SUFFIX = ".ops"
LEGACY_SERVER = "infinox"     # the first account imported (12-15) keeps its plain ``mt5-<position>`` ids


def entry_id(position_id: int, server: str | None = None) -> str:
    """Journal id. Position numbers are per broker server, so a second account's ids carry the server."""

    srv = (server or "").strip().lower()
    if not srv or srv.startswith(LEGACY_SERVER):
        return f"{ID_PREFIX}{position_id}"
    slug = "".join(ch if ch.isalnum() else "-" for ch in srv).strip("-")
    return f"{ID_PREFIX}{slug}-{position_id}"


def account_key(server: str | None) -> str:
    srv = (server or "").strip().lower()
    return "".join(ch if ch.isalnum() else "-" for ch in srv).strip("-")[:64] or "unknown"


def eet_offset_hours(server_epoch: int) -> int:
    """UTC+3 in EU summer time, else UTC+2: the clock most MT5 servers (XM, Infinox) keep."""

    t = datetime.fromtimestamp(server_epoch, tz=timezone.utc)

    def last_sunday(month: int) -> datetime:
        d = datetime(t.year, month, 31, 1, tzinfo=timezone.utc)
        return d - timedelta(days=(d.weekday() + 1) % 7)

    return 3 if last_sunday(3) <= t - timedelta(hours=2) < last_sunday(10) else 2


def account_snapshot(terminal: Mapping[str, Any]) -> dict[str, Any]:
    """Pure: what the chart's "내 패턴" panel needs. No account number; times in UTC.

    ``balance_ops`` rebuild the balance over time: deposits, withdrawals and credits one
    by one, and the money every trade deal made (all symbols, also those the journal does
    not import) summed per 5-minute bucket. Server times are moved to UTC with the EU
    summer-time rule when the live clock is UTC+2/+3, else with the live offset.
    """

    live = int(terminal.get("live_offset", 2))

    def to_utc(server_t: int) -> int:
        return server_t - 3600 * (eet_offset_hours(server_t) if live in (2, 3) else live)

    balance_ops = []
    pnl: dict[int, float] = defaultdict(float)
    for d in terminal.get("deals", ()):
        kind = int(_get(d, "type"))
        at = to_utc(int(_get(d, "time")))
        if kind in (DEAL_BUY, DEAL_SELL):
            pnl[at - at % BAR] += float(_get(d, "profit")) + float(_get(d, "commission")) + float(_get(d, "swap")) + float(_get(d, "fee"))
            continue
        balance_ops.append({"ticket": int(_get(d, "ticket")), "at": at, "type": kind, "amount": round(float(_get(d, "profit")), 2)})
    # one op per 5-minute bucket; the negative bucket time is its id, so reruns replace rather than add.
    # The oldest bucket may be cut by the read window, so it is left to the run that saw it whole.
    if pnl:
        pnl.pop(min(pnl))
    balance_ops += [{"ticket": -t, "at": t, "type": "pnl", "amount": round(v, 2)} for t, v in pnl.items() if abs(v) >= 0.005]
    read_at = terminal.get("read_at")
    return {
        "server": terminal["account"].get("server"),
        "mode": terminal["account"].get("mode"),
        "currency": terminal["account"].get("currency"),
        "money": dict(terminal.get("money") or {}),
        "positions": [{**p, "time": to_utc(p["time"])} for p in terminal.get("live_positions", ())],
        "read_at": read_at.isoformat() if isinstance(read_at, datetime) else read_at,
        "balance_ops": balance_ops,
    }


def save_account(repo: Any, snapshot: Mapping[str, Any]) -> str:
    """Store the snapshot under the server's key; balance operations go to ``<key>.ops``, merged by id.

    The ops row is large (one entry per 5-minute bucket with trades) and only the
    review reads it, so the panel's request does not carry it.
    """

    key = account_key(snapshot.get("server"))
    stored_ops = (repo.goldlab_account_get(key + OPS_SUFFIX) or {}).get("balance_ops", [])
    ops = {int(o["ticket"]): o for o in stored_ops if o.get("type") != "other"}
    ops.update({int(o["ticket"]): o for o in snapshot.get("balance_ops", [])})
    repo.goldlab_account_save(key + OPS_SUFFIX, {"server": snapshot.get("server"), "balance_ops": sorted(ops.values(), key=lambda o: (o["at"], o["ticket"]))})
    stored = repo.goldlab_account_get(key) or {}
    payload = {k: v for k, v in stored.items() if k not in ("account_key", "updated_at", "balance_ops")}
    payload.update({k: v for k, v in snapshot.items() if k != "balance_ops"})
    repo.goldlab_account_save(key, payload)
    return key


def to_raw_entry(pos: Position, *, offset_hours: int, offset_source: str, basis: float, basis_bars: int, account: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(raw fields for ``journal.clean_entry``, the ``broker`` block). Prices are shifted onto the futures level."""

    shift = offset_hours * 3600
    entry_utc = datetime.fromtimestamp(pos.entry_time - shift, tz=timezone.utc)
    on_chart = lambda p: round(p + basis, 2) if p is not None else None  # noqa: E731
    price0 = on_chart(pos.entry_price)
    stop, target = on_chart(pos.sl), on_chart(pos.tp)
    long = pos.side == "long"
    notes = []
    if stop is not None and ((long and stop >= price0) or (not long and stop <= price0)):
        notes.append(f"MT5 스톱 {pos.sl}이 기록 가격의 손실 쪽에 있지 않아 비웠습니다(본전 이동 등)")
        stop = None
    if target is not None and ((long and target <= price0) or (not long and target >= price0)):
        notes.append(f"MT5 목표 {pos.tp}이 기록 가격의 이익 쪽에 있지 않아 비웠습니다")
        target = None
    raw: dict[str, Any] = {
        "symbol": pos.symbol,
        "interval": "5m",
        "side": pos.side,
        "entry_ts": entry_utc.isoformat(),
        "entry_price": price0,
        "stop": stop,
        "target": target,
        "contracts": 1,
        "tags": ["MT5"],
        "reason": f"MT5 자동 가져오기: {pos.broker_symbol} {pos.volume:g}랏, 원래 가격 {pos.entry_price:,.2f} (차트는 선물 기준으로 {basis:+.2f} 옮김)",
        "horizon_bars": 2016,
    }
    if pos.closed:
        raw["exit_ts"] = datetime.fromtimestamp(pos.exit_time - shift, tz=timezone.utc).isoformat()
        raw["exit_price"] = on_chart(pos.exit_price)
    broker = {
        "source": "mt5",
        "server": account.get("server"),
        "account_mode": account.get("mode"),
        "position_id": pos.position_id,
        "deals": pos.deals,
        "broker_symbol": pos.broker_symbol,
        "volume": pos.volume,
        "contract_size": pos.contract_size,
        "usd_per_point": round(pos.usd_per_point, 6),
        "entry_price": pos.entry_price,
        "exit_price": pos.exit_price if pos.closed else None,
        "sl": pos.sl,
        "tp": pos.tp,
        "basis": basis,
        "basis_bars": basis_bars,
        "server_offset_hours": offset_hours,
        "offset_source": offset_source,
        "closed": pos.closed,
        "exit_kind": pos.exit_kind if pos.closed else None,
        "profit": round(pos.profit, 2),
        "commission": round(pos.commission, 2),
        "swap": round(pos.swap, 2),
        "fee": round(pos.fee, 2),
        "net_usd": pos.net,
        "notes": notes,
    }
    return raw, broker


# --------------------------------------------------------------------------
# the terminal (read-only)
# --------------------------------------------------------------------------
def read_terminal(days: int, *, lab_closes: Mapping[str, Mapping[int, float]] | None = None) -> dict[str, Any]:
    """Everything the import needs from the running, logged-in MT5 terminal."""

    import time

    import MetaTrader5 as mt5  # Windows only; installed on the operator's PC

    from .mt5_terminal import initialize_real

    if not initialize_real(mt5):
        raise RuntimeError(f"MT5에 연결하지 못했습니다(터미널이 켜져 있고 로그인돼 있어야 합니다): {mt5.last_error()}")
    try:
        account = mt5.account_info()
        mode = {0: "demo", 1: "contest", 2: "real"}.get(int(account.trade_mode), str(account.trade_mode))
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=days + 7)               # a week earlier so positions opened just before the window still have their open deal
        deals = list(mt5.history_deals_get(start, now + timedelta(days=2)) or ())
        orders = list(mt5.history_orders_get(start, now + timedelta(days=2)) or ())
        live = list(mt5.positions_get() or ())
        symbols = sorted({d.symbol for d in deals if d.symbol and lab_symbol(d.symbol)} | {p.symbol for p in live if lab_symbol(p.symbol)})
        contract_sizes, rates, live_offset = {}, {}, None
        for sym in symbols:
            info = mt5.symbol_info(sym)
            if info is None:
                mt5.symbol_select(sym, True)
                info = mt5.symbol_info(sym)
            contract_sizes[sym] = float(info.trade_contract_size) if info else 1.0
            # the terminal refuses ranges longer than its "max bars in chart" (100k M5 bars ~ 1 year), so ask a month at a time
            rates[sym] = {}
            chunk_from = start - timedelta(days=1)
            while chunk_from < now + timedelta(days=1):
                chunk_to = min(chunk_from + timedelta(days=30), now + timedelta(days=1))
                got = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M5, chunk_from, chunk_to)
                rates[sym].update({int(r["time"]): float(r["close"]) for r in (got if got is not None else [])})
                chunk_from = chunk_to
            tick = mt5.symbol_info_tick(sym)
            if tick is not None and live_offset is None and abs(tick.time - time.time()) < 6 * 3600:
                live_offset = round((tick.time - time.time()) / 3600)
        # stops and targets: the opening order's levels; an open position's current levels win
        stops: dict[int, tuple[float | None, float | None]] = {}
        for order in orders:
            pid = int(order.position_id or 0)
            if pid and pid not in stops and (order.sl or order.tp):
                stops[pid] = (float(order.sl) or None, float(order.tp) or None)
        for p in live:
            stops[int(p.ticket)] = (float(p.sl) or None, float(p.tp) or None)
        money = {k: float(getattr(account, k, 0.0) or 0.0) for k in ("balance", "equity", "credit", "margin", "margin_free", "margin_level", "profit")}
        money["leverage"] = int(getattr(account, "leverage", 0) or 0)
        live_positions = [{
            "position_id": int(p.ticket), "broker_symbol": p.symbol, "symbol": lab_symbol(p.symbol),
            "side": "long" if int(p.type) == 0 else "short", "volume": float(p.volume),
            "price_open": float(p.price_open), "price_current": float(p.price_current),
            "profit": float(p.profit), "swap": float(p.swap), "time": int(p.time),
            "contract_size": contract_sizes.get(p.symbol), "sl": float(p.sl) or None,
        } for p in live]
        return {
            "account": {"server": account.server, "mode": mode, "currency": account.currency},
            "money": money,
            "live_positions": live_positions,
            "read_at": now,
            "deals": deals,
            "contract_sizes": contract_sizes,
            "rates": rates,
            "stops": stops,
            "live_offset": live_offset if live_offset is not None else 2,
            "window_start": now - timedelta(days=days),
        }
    finally:
        mt5.shutdown()


def read_account(days: int = 30) -> dict[str, Any]:
    """Only the account: money, open positions, deposits and withdrawals. Fast enough to run every few minutes."""

    import time

    import MetaTrader5 as mt5

    from .mt5_terminal import initialize_real

    if not initialize_real(mt5):
        raise RuntimeError(f"MT5에 연결하지 못했습니다(터미널이 켜져 있고 로그인돼 있어야 합니다): {mt5.last_error()}")
    try:
        account = mt5.account_info()
        mode = {0: "demo", 1: "contest", 2: "real"}.get(int(account.trade_mode), str(account.trade_mode))
        now = datetime.now(timezone.utc)
        deals = list(mt5.history_deals_get(now - timedelta(days=days), now + timedelta(days=2)) or ())
        live = list(mt5.positions_get() or ())
        sizes, live_offset = {}, None
        for p in live:
            if p.symbol not in sizes:
                info = mt5.symbol_info(p.symbol)
                sizes[p.symbol] = float(info.trade_contract_size) if info else None
                tick = mt5.symbol_info_tick(p.symbol)
                if tick is not None and live_offset is None and abs(tick.time - time.time()) < 6 * 3600:
                    live_offset = round((tick.time - time.time()) / 3600)
        money = {k: float(getattr(account, k, 0.0) or 0.0) for k in ("balance", "equity", "credit", "margin", "margin_free", "margin_level", "profit")}
        money["leverage"] = int(getattr(account, "leverage", 0) or 0)
        return {
            "account": {"server": account.server, "mode": mode, "currency": account.currency},
            "money": money,
            "live_positions": [{
                "position_id": int(p.ticket), "broker_symbol": p.symbol, "symbol": lab_symbol(p.symbol),
                "side": "long" if int(p.type) == 0 else "short", "volume": float(p.volume),
                "price_open": float(p.price_open), "price_current": float(p.price_current),
                "profit": float(p.profit), "swap": float(p.swap), "time": int(p.time),
                "contract_size": sizes.get(p.symbol), "sl": float(p.sl) or None,
            } for p in live],
            "read_at": now,
            "deals": deals,
            "live_offset": live_offset if live_offset is not None else 2,
        }
    finally:
        mt5.shutdown()


def plan_import(terminal: Mapping[str, Any], lab_closes: Mapping[str, Mapping[int, float]]) -> dict[str, Any]:
    """Pure: positions in the window, each with its offset, basis and journal fields. No storage."""

    positions, skipped = build_positions(terminal["deals"], contract_sizes=terminal["contract_sizes"], stops=terminal["stops"])
    window_start = terminal["window_start"].timestamp()
    offsets_by_symbol = {sym: estimate_offsets(rates, lab_closes.get(lab_symbol(sym) or "", {})) for sym, rates in terminal["rates"].items()}
    planned, problems = [], []
    for pos in positions:
        offsets = offsets_by_symbol.get(pos.broker_symbol, {})
        hours, source = offset_for(pos.entry_time, offsets, int(terminal["live_offset"]))
        entry_utc = pos.entry_time - hours * 3600
        if entry_utc < window_start:
            skipped["before_window"] += 1
            continue
        broker_by_utc = {t - hours * 3600: c for t, c in terminal["rates"].get(pos.broker_symbol, {}).items()}
        basis, used = basis_at(entry_utc, broker_by_utc, lab_closes.get(pos.symbol, {}))
        if basis is None:
            problems.append({"position_id": pos.position_id, "symbol": pos.broker_symbol, "why": "그 시각 앞뒤로 선물 봉이 없어 가격 차이를 잴 수 없습니다"})
            continue
        raw, broker = to_raw_entry(pos, offset_hours=hours, offset_source=source, basis=basis, basis_bars=used, account=terminal["account"])
        planned.append({"id": entry_id(pos.position_id, terminal["account"].get("server")), "raw": raw, "broker": broker})
    return {"planned": planned, "problems": problems, "skipped": dict(skipped), "offsets": {s: {str(k): v for k, v in o.items()} for s, o in offsets_by_symbol.items()}}


def save_planned(repo: Any, planned: Sequence[Mapping[str, Any]], *, now: datetime | None = None) -> dict[str, int]:
    """Upsert planned entries. The lab snapshot is taken once and kept while the entry time is unchanged."""

    from .journal import JournalError, clean_entry, lab_snapshot, load_bars, parse_ts

    now = now or datetime.now(timezone.utc)
    counts = Counter()
    if not planned:
        return {}
    # everything read once: a second account brings thousands of positions, and one round trip
    # per entry (get + bars + ledger + analogs) took the import past the sync's time limit
    oldest = min(parse_ts(item["raw"]["entry_ts"]) for item in planned)
    stored = {e["id"]: e for e in repo.goldlab_journal_list(since=oldest - timedelta(days=1), limit=1_000_000)}
    context: dict[str, tuple[list, list[float], list, Any]] = {}

    def lab_for(entry: Mapping[str, Any]) -> dict[str, Any]:
        sym = entry["symbol"]
        if sym not in context:
            from .analogs import load_stored_analogs
            from .ledger import open_ledger

            bars = sorted(load_bars(repo, sym, oldest - timedelta(days=6)), key=lambda b: b.timestamp)
            try:
                signals = open_ledger(sym, "5m", repo=repo).all()
            except Exception:  # noqa: BLE001
                signals = []
            try:
                analogs = load_stored_analogs(repo, sym, "5m")
            except Exception:  # noqa: BLE001
                analogs = None
            context[sym] = (bars, [b.timestamp.timestamp() for b in bars], signals, analogs)
        bars, stamps, signals, analogs = context[sym]
        at = parse_ts(entry["entry_ts"]).timestamp()
        lo, hi = bisect.bisect_left(stamps, at - 5 * 86400), bisect.bisect_right(stamps, at + 300)
        return lab_snapshot(entry, bars[lo:hi], signals, analogs, now=now)

    for item in planned:
        existing = stored.get(item["id"])
        base = dict(existing or {"id": item["id"]})
        try:
            entry = clean_entry(item["raw"], now=now, existing=base, account_record=True)
        except JournalError as exc:
            counts["rejected"] += 1
            item["broker"].setdefault("notes", []).append(f"저장 거부: {exc}")
            continue
        entry["broker"] = item["broker"]
        same_time = existing is not None and existing.get("entry_ts") == entry["entry_ts"] and existing.get("lab") is not None
        if same_time:
            entry["lab"] = existing["lab"]
        else:
            entry["lab"] = lab_for(entry)
        if existing is not None and all(existing.get(k) == entry.get(k) for k in ("exit_ts", "exit_price", "stop", "target", "entry_price")) and existing.get("broker") == entry["broker"]:
            counts["unchanged"] += 1
            continue
        repo.goldlab_journal_save(entry)
        counts["updated" if existing else "created"] += 1
    return dict(counts)
