"""The fixed-rule NAS100 trader: replayed against its own bar scoring, plus its safety rules, with a fake MT5."""

from __future__ import annotations

import random
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from goldlab import band_trader as bt
from goldlab import demo_trader as dt

DEMO_DIR = r"C:\\Program Files\\MetaTrader 5"
D0 = (datetime(2027, 3, 1) - datetime(1970, 1, 1)).days          # a Monday; spans the US clock change


def make_bars(n_days=45, seed=5):
    rng, px, out = random.Random(seed), 25000.0, []
    for day in range(D0, D0 + n_days):
        if (day + 3) % 7 > 4:
            continue
        drift = rng.choice([-1, 0, 1]) * 25
        for m in range(0, 1440, 30):
            o = px
            px = o + rng.gauss(drift if 570 <= m < 960 else 0, 25)
            out.append({"time": day * 86400 + m * 60 + bt.SERVER_MINUS_NY, "open": round(o, 2), "high": max(o, px) + 5, "low": min(o, px) - 5,
                        "close": round(px, 2), "tick_volume": rng.randint(500, 2000)})
    return out


class FakeMT5:
    ACCOUNT_TRADE_MODE_DEMO = 0
    TIMEFRAME_M30 = 30
    TRADE_ACTION_DEAL, ORDER_TYPE_BUY, ORDER_TYPE_SELL = 1, 0, 1
    ORDER_TIME_GTC, ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 0, 1, 2
    TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED = 10009, 10008
    DEAL_REASON_SL, DEAL_REASON_TP, DEAL_REASON_SO = 4, 5, 6

    def __init__(self, bars=(), mode=0, server="InfinoxLimited-MT5Demo", margin=2):
        self.bars, self.mode, self.server, self.margin = list(bars), mode, server, margin
        self.pos, self.deals, self.sent, self.now, self.px, self.ticket, self.fail = [], [], [], 0, 25000.0, 100, 0

    def initialize(self, path=None): return True
    def shutdown(self): pass
    def last_error(self): return (1, "ok")
    def terminal_info(self): return NS(path=DEMO_DIR, trade_allowed=True, connected=True)
    def account_info(self): return NS(trade_mode=self.mode, server=self.server, balance=1000.0, equity=1000.0, margin_mode=self.margin)
    def symbol_select(self, s, on): return True
    def symbol_info(self, s): return NS(filling_mode=2)
    def symbol_info_tick(self, s): return NS(bid=self.px, ask=self.px, time=self.now)
    def copy_rates_from_pos(self, s, tf, start, n): return [b for b in self.bars if b["time"] <= self.now][-n:]
    def positions_get(self, symbol=None): return list(self.pos)
    def history_deals_get(self, position=None): return [d for d in self.deals if d.position == position]
    def order_check(self, req): return NS(retcode=0, comment="ok")

    def deal(self, p, entry, reason=3, profit=0.0):
        self.deals.append(NS(position=p.ticket, entry=entry, reason=reason, price=self.px, profit=profit, swap=0, commission=0, fee=0, time=self.now, time_msc=self.now * 1000))

    def order_send(self, req):
        self.sent.append(req)
        if self.fail:
            self.fail -= 1
            return NS(retcode=10006, comment="Rejected")
        if "position" in req:
            p = next(p for p in self.pos if p.ticket == req["position"])
            self.pos.remove(p)
            self.deal(p, 1, profit=(1 if p.type == 0 else -1) * (self.px - p.price_open) * p.volume)
        else:
            self.ticket += 1
            p = NS(ticket=self.ticket, magic=req["magic"], type=req["type"], volume=req["volume"], price_open=self.px, time=self.now, sl=req["sl"], comment=req["comment"])
            self.pos.append(p)
            self.deal(p, 0)
        return NS(retcode=10009, comment="done", order=self.ticket)


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLDLAB_BAND_DIR", str(tmp_path))
    monkeypatch.setenv("GOLDLAB_DEMO_TERMINAL", DEMO_DIR + r"\\terminal64.exe")
    monkeypatch.setattr(bt.time, "sleep", lambda s: None)
    return tmp_path


def wall(server):
    """Real time at a server clock reading (New York plus seven hours, all year)."""
    return datetime.fromtimestamp(server - bt.SERVER_MINUS_NY, timezone.utc).replace(tzinfo=bt.NY).timestamp()


def at(m, server, px=None):
    m.now = server
    m.px = px if px is not None else next(b["open"] for b in reversed(m.bars) if b["time"] <= server)


def replay(eng, m, bars):
    for b in bars:
        at(m, b["time"], b["open"])
        eng.step(wall(m.now))
        eng.step(wall(m.now))
        m.now, m.px = b["time"] + 1775, b["close"]
        eng.step(wall(m.now))


def days_of(bars):
    return bt.sessions(bars, 2**40)


def test_replay_matches_the_bar_scoring():
    bars = make_bars()
    m = FakeMT5(bars)
    replay(bt.BandEngine(m), m, bars)
    days = days_of(bars)
    ref = [r for r in bt.reference(days, D0) if bt.tradable((datetime.fromisoformat(r["day"]) - datetime(1970, 1, 1)).days)]
    got = [(t["ny_day"], t["side"], t["fill"], t["result"]["exit"]) for t in sorted(bt.load(), key=lambda t: t["position_id"])]      # replayed within one second
    assert len(ref) > 8 and {r["side"] for r in ref} == {1, -1}
    assert got == [(r["day"], r["side"], r["entry"], r["exit"]) for r in ref]
    assert not m.pos and not any(d.startswith("2027-03-26") for d, *_ in got)       # flat, and Good Friday skipped


def first_entry(bars):
    """Server time and side of the first signal that wants a position."""
    days = days_of(bars)
    for day in sorted(days):
        for j in range(12):
            s = bt.signal(days, day, j)
            if s and s["side"]:
                return day * 86400 + (bt.OPEN_MIN + 30 * (j + 1)) * 60 + bt.SERVER_MINUS_NY, s["side"]


def opened(bars):
    m = FakeMT5(bars)
    eng = bt.BandEngine(m)
    t, side = first_entry(bars)
    at(m, t)
    eng.step(wall(t))
    return m, eng, t, side


def test_entry_has_the_fixed_size_and_a_broker_side_stop():
    m, _, _, side = opened(make_bars())
    req = m.sent[0]
    assert req["volume"] == 0.05 and req["magic"] == bt.MAGIC
    assert req["sl"] == pytest.approx(m.px * (1 - side * 0.03), abs=0.01)


def test_a_restart_does_not_open_twice():
    bars = make_bars()
    m, _, t, _ = opened(bars)
    bt.BandEngine(m).step(wall(t))
    assert len(m.sent) == 1


def test_after_the_disaster_stop_the_day_is_over():
    m, eng, t, _ = opened(make_bars())
    p = m.pos.pop()
    m.deal(p, 1, reason=4, profit=-37)
    for k in range(1, 12):
        at(m, t + 1800 * k)
        if (m.now - bt.SERVER_MINUS_NY) % 86400 >= bt.CLOSE_MIN * 60:
            break
        eng.step(wall(m.now))
    assert len(m.sent) == 1 and bt.load()[0]["result"]["outside"] is True


def test_a_rejected_close_is_tried_again_and_blocks_new_trades():
    m, eng, t, _ = opened(make_bars())
    m.fail = 2
    day_end = (t - bt.SERVER_MINUS_NY) // 86400 * 86400 + bt.FLAT_SEC + bt.SERVER_MINUS_NY
    at(m, day_end)
    for _ in range(3):
        eng.step(wall(m.now))
    assert not m.pos and len(m.sent) == 4


def test_drawdown_gate_stops_new_trades():
    bars = make_bars()
    bt.save({"id": "x", "status": "closed", "opened_at": "2027-01-04T15:00:00+00:00", "closed_at": "2027-01-04T16:00:00+00:00", "ny_day": "2027-01-04",
             "side": 1, "result": {"usd": -151, "bp": -1, "outside": False, "minutes": 1, "reason": "x"}})
    m, *_ = opened(bars)
    assert m.sent == []


def test_an_old_price_or_a_moved_server_clock_means_no_trade():
    bars = make_bars()
    t, _ = first_entry(bars)
    for off in (600, 3600, -3600):
        m = FakeMT5(bars)
        at(m, t)
        bt.BandEngine(m).step(wall(t) + off)
        assert m.sent == []


def test_missing_bar_means_no_signal():
    bars = make_bars()
    t, _ = first_entry(bars)
    day = (t - bt.SERVER_MINUS_NY) // 86400
    gone = day * 86400 + bt.OPEN_MIN * 60 + bt.SERVER_MINUS_NY
    m = FakeMT5([b for b in bars if b["time"] != gone])
    at(m, t)
    bt.BandEngine(m).step(wall(t))
    assert m.sent == []


@pytest.mark.parametrize("kw", [{"mode": 2}, {"server": "InfinoxLimited-MT5Live"}, {"margin": 0}])
def test_gate_refuses(kw):
    with pytest.raises(dt.Refused):
        bt.BandEngine(FakeMT5(**kw)).step()


def test_order_function_refuses_bad_entries():
    for kw in ({"volume": 0.06, "stop": 24000.0}, {"volume": 0.05, "stop": None}, {"volume": 0.05, "stop": 26000.0}):
        with pytest.raises(dt.Refused):
            dt.market_order(FakeMT5(), symbol="NAS100", long=True, magic=1, comment="x", **kw)


def test_no_trading_on_holidays_or_in_an_unlisted_year():
    n = lambda s: (datetime.fromisoformat(s) - datetime(1970, 1, 1)).days
    assert bt.tradable(n("2027-01-04"))
    assert not any(bt.tradable(n(d)) for d in ("2027-01-18", "2027-11-26", "2027-01-09", "2028-01-05"))


def test_only_demo_trader_sends_orders():
    assert "order_send(" not in open(bt.__file__, encoding="utf-8").read()


def made(n, bp, worse=0.0):
    """n closed trades of one result, each filled ``worse`` bp per side off the bar prices, and the bars' own record."""
    trades, ref = [], []
    for k in range(n):
        side, day, px = (1, -1)[k % 2], f"d{k:04d}", 20000.0
        out = px * (1 + side * bp / 1e4)
        ref.append({"day": day, "side": side, "entry": px, "exit": out})
        trades.append({"opened_at": day, "closed_at": day, "ny_day": day, "side": side, "fill": px * (1 + side * worse / 1e4),
                       "result": {"exit": out * (1 - side * worse / 1e4), "bp": bp, "usd": 0.0}})
    return trades, ref


def test_fill_gap_is_per_side_and_beyond_the_tested_cost():
    for worse in (0.5, 1.4, 3.0):
        assert bt.fill_gap(*made(60, 5, worse)) == {"matched": 60, "bp": pytest.approx(worse - 0.5, abs=0.02)}


@pytest.mark.parametrize("n, bp, worse, word", [(59, -50, 9, "표본 부족"), (60, 5, 1.4, "점검 통과"), (60, 5, 1.7, "중단 기준"), (149, -9, 0.5, "점검 통과"),
                                                (150, -3.6, 0.5, "탈락 기준"), (150, -3.4, 0.5, "계속 관찰"), (300, 1.9, 0.5, "미달"), (300, 2.0, 0.5, "이상")])
def test_gates(n, bp, worse, word):
    assert word in bt.verdict(*made(n, bp, worse))


def test_gates_use_the_first_trades_and_need_matching_bars():
    early, ref = made(150, -3.4, 0.5)
    late = [{**t, "opened_at": "e" + t["opened_at"], "closed_at": "e" + t["closed_at"], "result": {**t["result"], "bp": -40}} for t in early[:50]]
    assert "계속 관찰" in bt.verdict(early + late, ref)
    assert "보류" in bt.verdict(early, ref[100:])
