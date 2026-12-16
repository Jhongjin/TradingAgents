from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from goldlab.mt5_live import FRESH_SECONDS, live_view, pick_symbols, symbol_payload, to_utc


def tick(bid, t):
    return SimpleNamespace(bid=bid, ask=bid + 0.1, time=t)


def test_pick_symbols_takes_the_freshest_quoted_name():
    ticks = {"XAUUSD.e": tick(3696.1, 1000), "XAUUSD.crp": tick(0.0, 0), "NAS100.a": tick(25715.5, 1000), "EURUSD": tick(1.1, 1000)}
    assert pick_symbols(list(ticks), ticks) == {"GC=F": "XAUUSD.e", "NQ=F": "NAS100.a"}


def test_symbol_payload_moves_server_time_to_utc():
    winter = int(datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc).timestamp()) + 2 * 3600   # server clock, UTC+2
    rates = [{"time": winter, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}]
    out = symbol_payload("XAUUSD.e", tick(3696.1, winter), rates)
    assert out["m1"][0][0] == winter - 7200 == to_utc(winter)
    assert out["tick_time"] == winter - 7200
    assert out["m1"][0][1:] == [1.0, 2.0, 0.5, 1.5]


def test_live_view_only_fresh_rows_with_a_recent_tick():
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    item = {"broker_symbol": "XAUUSD.e", "bid": 1.0, "ask": 1.1, "tick_time": int(now.timestamp()) - 5, "m1": [[0, 1, 1, 1, 1]]}
    row = {"read_at": (now - timedelta(seconds=4)).isoformat(), "symbols": {"GC=F": item}}
    assert live_view(row, "GC=F", now=now)["fresh"] is True
    assert live_view(row, "NQ=F", now=now) == {"fresh": False, "reason": "no_symbol", "age_seconds": 4}
    old = {**row, "read_at": (now - timedelta(seconds=FRESH_SECONDS + 5)).isoformat()}
    assert live_view(old, "GC=F", now=now)["reason"] == "stale"
    shut = {**row, "symbols": {"GC=F": {**item, "tick_time": int(now.timestamp()) - 3600}}}
    assert live_view(shut, "GC=F", now=now)["reason"] == "market_closed"
    assert live_view(None, "GC=F")["fresh"] is False
    assert "server" not in str(live_view(row, "GC=F", now=now))
