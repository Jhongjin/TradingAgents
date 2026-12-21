"""Live prices from the running MT5 terminal, for the chart's newest candle.

Read-only. Only ``initialize``, ``symbols_get``, ``symbol_select``, ``symbol_info_tick``,
``copy_rates_from_pos`` and ``shutdown`` are called. No order function is used.

The broker quotes spot CFDs (XAUUSD, NAS100), not the futures the chart shows. This
module stores the broker's own numbers (bid, ask, one-minute bars in UTC) and nothing
else; the page measures the gap to the futures from the minutes both feeds have and
shifts the broker's prices by it, so a candle never mixes two price levels.

Stored as one row, ``live.mt5``, in the accounts table. It holds no account number,
balance or server name.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from .mt5_import import eet_offset_hours, lab_symbol

LIVE_KEY = "live.mt5"
MINUTES = 40                 # one-minute bars kept: enough overlap with a feed ten minutes late
FRESH_SECONDS = 60           # older than this, the page treats the row as no live price
MARKET_IDLE_SECONDS = 300    # no tick for this long: the market is shut, nothing live to show


def pick_symbols(symbols: Iterable[Any], ticks: Mapping[str, Any]) -> dict[str, str]:
    """For each lab symbol, the broker symbol with the newest real tick (an account may list several)."""

    best: dict[str, tuple[int, str]] = {}
    for item in symbols:
        name = getattr(item, "name", item)
        lab = lab_symbol(name)
        tick = ticks.get(name)
        if not lab or tick is None or not float(getattr(tick, "bid", 0) or 0) > 0:
            continue
        t = int(getattr(tick, "time", 0) or 0)
        if lab not in best or t > best[lab][0]:
            best[lab] = (t, name)
    return {lab: name for lab, (_, name) in best.items()}


def to_utc(server_epoch: int) -> int:
    return int(server_epoch) - eet_offset_hours(int(server_epoch)) * 3600


def symbol_payload(broker: str, tick: Any, rates: Any) -> dict[str, Any]:
    """One symbol's live numbers, times in UTC epoch seconds."""

    m1 = []
    for r in rates if rates is not None else ():
        m1.append([to_utc(int(r["time"])), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])])
    return {
        "broker_symbol": broker,
        "bid": float(tick.bid),
        "ask": float(tick.ask),
        "tick_time": to_utc(int(tick.time)),
        "m1": m1,
    }


def read_live(mt5: Any, chosen: Mapping[str, str], *, minutes: int = MINUTES) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for lab, broker in chosen.items():
        tick = mt5.symbol_info_tick(broker)
        if tick is None or not float(tick.bid or 0) > 0:
            continue
        rates = mt5.copy_rates_from_pos(broker, mt5.TIMEFRAME_M1, 0, minutes)
        out[lab] = symbol_payload(broker, tick, rates)
    return {"read_at": datetime.now(timezone.utc).isoformat(), "symbols": out}


def choose(mt5: Any) -> dict[str, str]:
    names = [s.name for s in (mt5.symbols_get() or ()) if lab_symbol(s.name)]
    ticks = {}
    for name in names:
        mt5.symbol_select(name, True)
        ticks[name] = mt5.symbol_info_tick(name)
    return pick_symbols(names, ticks)


def live_view(row: Mapping[str, Any] | None, symbol: str, *, now: datetime | None = None) -> dict[str, Any]:
    """What the page gets: the symbol's numbers when the row is fresh, else ``fresh: False``."""

    if not row:
        return {"fresh": False, "reason": "no_row"}
    try:
        read_at = datetime.fromisoformat(str(row.get("read_at")))
    except ValueError:
        return {"fresh": False, "reason": "bad_row"}
    now = now or datetime.now(timezone.utc)
    age = (now - read_at).total_seconds()
    item = (row.get("symbols") or {}).get(symbol)
    if age > FRESH_SECONDS or not item:
        return {"fresh": False, "reason": "stale" if item else "no_symbol", "age_seconds": round(age)}
    if now.timestamp() - float(item.get("tick_time") or 0) > MARKET_IDLE_SECONDS:
        return {"fresh": False, "reason": "market_closed", "age_seconds": round(age)}
    return {"fresh": True, "source": "mt5", "age_seconds": round(age), "read_at": read_at.isoformat(), **item}


def run(repo: Any, *, every: float = 3.0, heartbeat: str | None = None, rechoose: float = 600.0) -> None:
    """Read and store forever. A failed read reconnects; the supervisor restarts a frozen one."""

    import MetaTrader5 as mt5

    from .mt5_terminal import initialize_real

    chosen: dict[str, str] = {}
    chosen_at = 0.0
    connected = False
    while True:
        started = time.monotonic()
        try:
            if not connected:
                if not initialize_real(mt5):
                    raise RuntimeError(f"initialize failed: {mt5.last_error()}")
                connected = True
            if not chosen or started - chosen_at > rechoose:
                chosen, chosen_at = choose(mt5), started
            payload = read_live(mt5, chosen)
            if not payload["symbols"]:
                # a dropped terminal link answers with no ticks, not an error: reconnect, and keep the
                # heartbeat stale so the supervisor restarts a reader that never recovers
                raise RuntimeError("no ticks from the terminal")
            repo.goldlab_account_save(LIVE_KEY, payload)
            if heartbeat:
                with open(heartbeat, "w", encoding="ascii") as fh:
                    fh.write(payload["read_at"])
        except Exception as exc:  # reconnect next round
            print(f"{datetime.now().isoformat(timespec='seconds')} 실패: {exc.__class__.__name__}: {exc}", flush=True)
            if connected:
                try:
                    mt5.shutdown()
                except Exception:
                    pass
            connected, chosen = False, {}
            time.sleep(10)
        time.sleep(max(0.5, every - (time.monotonic() - started)))
