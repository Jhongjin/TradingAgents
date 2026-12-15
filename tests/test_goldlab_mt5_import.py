"""MT5 trades into the journal: deals to positions, server clock, spot-to-futures shift, account money. No terminal."""

import math
from collections import Counter
from datetime import datetime, timedelta, timezone

import goldlab.journal as J
import goldlab.mt5_import as M
from goldlab.data import Bar

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
ACCOUNT = {"server": "Broker-Live", "mode": "real", "currency": "USD"}


def deal(ticket, pid, kind, entry, t, price, volume=0.01, symbol="XAUUSD.e", profit=0.0, commission=0.0, swap=0.0, reason=1):
    return {"ticket": ticket, "position_id": pid, "type": kind, "entry": entry, "time": t, "time_msc": t * 1000, "price": price,
            "volume": volume, "symbol": symbol, "profit": profit, "commission": commission, "swap": swap, "fee": 0.0, "reason": reason}


def test_deals_become_positions_and_others_are_counted_not_imported():
    t = 1_797_000_000
    deals = [
        {"ticket": 1, "position_id": 0, "type": 2, "entry": 0, "time": t, "time_msc": t * 1000, "price": 0, "volume": 0, "symbol": "", "profit": 200, "commission": 0, "swap": 0, "fee": 0, "reason": 0},
        deal(2, 10, 0, 0, t + 60, 3700.0, commission=-0.22),
        deal(3, 10, 1, 1, t + 600, 3690.0, profit=-10.0, reason=M.REASON_SO),
        deal(4, 11, 1, 0, t + 60, 3701.0, volume=0.02),
        deal(5, 11, 0, 1, t + 900, 3695.0, volume=0.01, profit=6.0, reason=M.REASON_TP),      # half closed
        deal(6, 12, 0, 0, t, 45000.0, symbol="BTCUSD.a"),
        deal(7, 13, 1, 0, t + 60, 26000.0, volume=0.05, symbol="NAS100.a"),
        deal(8, 13, 0, 1, t + 120, 25990.0, volume=0.05, symbol="NAS100.a", profit=0.5, reason=M.REASON_SL),
    ]
    positions, skipped = M.build_positions(deals, contract_sizes={"XAUUSD.e": 100.0, "NAS100.a": 1.0}, stops={13: (26050.0, None)})
    by_id = {p.position_id: p for p in positions}
    assert skipped == {"balance": 1, "symbol:BTCUSD.a": 1}
    gold = by_id[10]
    assert gold.symbol == "GC=F" and gold.side == "long" and gold.closed and gold.exit_kind == "stopout"
    assert gold.net == -10.22 and math.isclose(gold.usd_per_point, 1.0)
    assert not by_id[11].closed and by_id[11].exit_price is None and by_id[11].side == "short"
    nq = by_id[13]
    assert nq.symbol == "NQ=F" and nq.exit_kind == "stop" and nq.sl == 26050.0 and math.isclose(nq.usd_per_point, 0.05)


def _series(start, n, seed=1.0):
    out, price = {}, 3700.0
    for i in range(n):
        price *= 1 + 0.001 * math.sin(i * 0.7 + seed) * math.cos(i * 0.13)
        out[start + i * M.BAR] = round(price, 3)
    return out


def test_the_server_clock_offset_is_measured_from_the_bars_per_day():
    utc0 = 1_797_000_000 // 86400 * 86400
    lab = _series(utc0, 288 * 3)
    broker = {t + 2 * 3600: c - 20.0 for t, c in lab.items()}         # server = UTC+2, spot 20 under futures
    offsets = M.estimate_offsets(broker, lab)
    assert offsets and all(v["hours"] == 2 for v in offsets.values())
    some = next(iter(offsets))
    assert M.offset_for(some * 86400 + 100, offsets, 9) == (2, "measured")
    assert M.offset_for((some + 2) * 86400, offsets, 9)[0] == 2
    assert M.offset_for((some + 30) * 86400, offsets, 9) == (9, "live_clock")


def test_basis_is_the_median_gap_just_before_the_entry_and_none_without_bars():
    start = 3_000 * M.BAR
    lab = {t: 3720.0 + (5.0 if t == start + M.BAR else 0.0) for t in range(start, start + 12 * M.BAR, M.BAR)}
    broker = {t: 3700.0 for t in lab}
    assert M.basis_at(start + 12 * M.BAR + 100, broker, lab) == (20.0, 12)   # one odd bar does not move the median
    assert M.basis_at(9_000_000, broker, lab) == (None, 0)


def _position(**over):
    base = dict(position_id=77, broker_symbol="XAUUSD.e", symbol="GC=F", side="long", volume=0.01, contract_size=100.0,
                entry_time=int((NOW - timedelta(days=1)).timestamp()) + 7200, entry_price=3700.0,
                exit_time=int((NOW - timedelta(days=1)).timestamp()) + 7200 + 3600, exit_price=3710.0, closed_volume=0.01,
                profit=10.0, commission=-0.22, swap=-0.5, exit_kind="manual", sl=3690.0, tp=3705.0)
    base.update(over)
    return M.Position(**base)


def test_a_position_is_shifted_onto_the_futures_level_and_a_wrong_side_stop_is_dropped():
    raw, broker = M.to_raw_entry(_position(sl=3701.0), offset_hours=2, offset_source="measured", basis=20.0, basis_bars=12, account=ACCOUNT)
    assert raw["entry_price"] == 3720.0 and raw["exit_price"] == 3730.0 and raw["target"] == 3725.0 and raw["stop"] is None
    assert raw["entry_ts"] == (NOW - timedelta(days=1)).isoformat()                # server time minus two hours
    assert raw["tags"] == ["MT5"] and "XAUUSD.e" in raw["reason"]
    assert broker["net_usd"] == 9.28 and broker["notes"]


def _bars(start, n, price):
    return [Bar(timestamp=start + timedelta(minutes=5 * i), open=price, high=price + 1, low=price - 1, close=price, volume=1) for i in range(n)]


def test_the_grade_of_an_imported_trade_uses_the_account_money():
    raw, broker = M.to_raw_entry(_position(), offset_hours=2, offset_source="measured", basis=20.0, basis_bars=12, account=ACCOUNT)
    entry = J.clean_entry(raw, now=NOW, existing={"id": "mt5-77"})
    entry["broker"] = broker
    bars = _bars(NOW - timedelta(days=1, hours=1), 60, 3722.0)
    g = J.grade_entry(entry, bars, now=NOW)
    assert g["status"] == "closed" and g["exit_reason"] == "manual" and g["exit_price"] == 3730.0
    assert g["gross_usd"] == 10.0 and g["net_usd"] == 9.28 and g["cost_usd"] == 0.72
    assert g["broker_exit"] == "manual"
    assert g["risk_usd"] == 10.0 and g["r_net"] == 0.93                            # 10 points * $1 per point


def test_an_open_account_position_is_not_closed_by_the_chart():
    raw, broker = M.to_raw_entry(_position(exit_time=None, exit_price=None, closed_volume=0.0, profit=0.0, exit_kind=None), offset_hours=2, offset_source="measured", basis=20.0, basis_bars=12, account=ACCOUNT)
    entry = J.clean_entry(raw, now=NOW, existing={"id": "mt5-77"})
    entry["broker"] = broker
    bars = _bars(NOW - timedelta(days=1, hours=1), 300, 3700.0)                    # far under the shifted stop 3710
    g = J.grade_entry(entry, bars, now=NOW)
    assert g["status"] == "open" and g["plan_first"] == "stop"
    assert g["net_usd"] == round((3700.0 - 3720.0) * 1.0 - 0.22 - 0.5, 2)


def test_an_edit_keeps_the_account_block_and_the_review_text_names_the_lots():
    raw, broker = M.to_raw_entry(_position(), offset_hours=2, offset_source="measured", basis=20.0, basis_bars=12, account=ACCOUNT)
    entry = J.clean_entry(raw, now=NOW, existing={"id": "mt5-77"})
    entry["broker"] = broker
    edited = J.clean_entry({"reason": "눌림 매수"}, now=NOW, existing=entry)
    assert edited["broker"] == broker and edited["id"] == "mt5-77"
    g = J.grade_entry(edited, _bars(NOW - timedelta(days=1, hours=1), 60, 3722.0), now=NOW)
    lines = dict(J.evidence_lines([{**edited, "grade": g}]))
    text = lines["journal_mt5-77"]
    assert "0.01랏" in text and "계좌 기록 기준" in text and "진입" not in text and "청산" not in text


def test_a_second_account_gets_its_own_ids_and_the_first_keeps_the_plain_ones():
    assert M.entry_id(123, "InfinoxCapital-Live") == "mt5-123"
    assert M.entry_id(123, None) == "mt5-123"
    assert M.entry_id(123, "XMGlobal-MT5 4") == "mt5-xmglobal-mt5-4-123"


class _Repo:
    """Stored journal + stored bars; counts the reads so the save stays one pass."""

    def __init__(self, bars):
        self.rows, self.bars, self.reads = {}, bars, Counter()

    def goldlab_journal_list(self, symbol=None, *, since=None, until=None, limit=200):
        self.reads["list"] += 1
        return [dict(v) for v in self.rows.values()]

    def goldlab_journal_get(self, entry_id):
        raise AssertionError("the save reads the journal once, not per entry")

    def goldlab_journal_save(self, entry):
        self.rows[entry["id"]] = dict(entry)

    def goldlab_load_bars(self, symbol, interval, since=None):
        self.reads["bars"] += 1
        return [{"ts": b.timestamp, "open": b.open, "high": b.high, "low": b.low, "close": b.close, "volume": b.volume, "source": "test"} for b in self.bars if b.timestamp >= since]


def test_saving_many_positions_reads_once_and_a_rerun_changes_nothing():
    bars = _bars(NOW - timedelta(days=3), 900, 3722.0)
    repo = _Repo(bars)
    planned = []
    for k in range(5):
        raw, broker = M.to_raw_entry(_position(), offset_hours=2, offset_source="measured", basis=20.0, basis_bars=12, account=ACCOUNT)
        planned.append({"id": M.entry_id(1000 + k, ACCOUNT["server"]), "raw": raw, "broker": broker})
    first = M.save_planned(repo, planned, now=NOW)
    assert first == {"created": 5} and repo.reads["list"] == 1 and repo.reads["bars"] == 1
    assert all(e["lab"]["bar_before"] for e in repo.rows.values())
    again = M.save_planned(repo, planned, now=NOW)
    assert again == {"unchanged": 5}


def test_an_account_record_older_than_the_hand_entry_limit_is_kept():
    raw, _broker = M.to_raw_entry(_position(), offset_hours=2, offset_source="measured", basis=20.0, basis_bars=12, account=ACCOUNT)
    later = NOW + timedelta(days=J.MAX_AGE_DAYS + 30)
    try:
        J.clean_entry(raw, now=later, existing={"id": "x"})
        raise AssertionError("a hand entry this old must be refused")
    except J.JournalError:
        pass
    assert J.clean_entry(raw, now=later, existing={"id": "x"}, account_record=True)["entry_ts"] == raw["entry_ts"]
