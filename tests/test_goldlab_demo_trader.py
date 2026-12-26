"""The demo trader: its safety gate, plan checks, and one full trade with a fake MT5 and fake models."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from goldlab import demo_trader as dt
from goldlab.review import LLMReply

DEMO_DIR = r"C:\Program Files\MetaTrader 5"


def bars(n: int, start: float = 3650.0, step: float = 0.05, t0: int = 1_766_000_000, every: int = 300):
    out = []
    for i in range(n):
        c = start + step * i + math.sin(i / 5) * 0.8
        out.append({"time": t0 + every * i, "open": c - 0.2, "high": c + 0.6, "low": c - 0.6, "close": c})
    return out


class FakeMT5:
    ACCOUNT_TRADE_MODE_DEMO = 0
    TIMEFRAME_M1, TIMEFRAME_M5, TIMEFRAME_H1 = 1, 5, 16385
    TRADE_ACTION_DEAL, ORDER_TYPE_BUY, ORDER_TYPE_SELL = 1, 0, 1
    ORDER_TIME_GTC, ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 0, 1, 2
    TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED = 10009, 10008
    DEAL_REASON_SL, DEAL_REASON_TP, DEAL_REASON_SO = 4, 5, 6

    def __init__(self, *, mode=0, server="InfinoxLimited-MT5Demo", path=DEMO_DIR):
        self.mode, self.server, self.path = mode, server, path
        self.positions, self.deals, self.sent = [], [], []
        self.bid, self.ask = 3700.0, 3700.4

    def initialize(self, path=None):
        return True

    def shutdown(self):
        pass

    def last_error(self):
        return (1, "ok")

    def terminal_info(self):
        return SimpleNamespace(path=self.path, trade_allowed=True, connected=True)

    def account_info(self):
        return SimpleNamespace(trade_mode=self.mode, server=self.server, balance=1000.0, equity=1000.0)

    def symbol_select(self, s, on):
        return True

    def symbol_info(self, s):
        return SimpleNamespace(digits=2, trade_stops_level=0, point=0.01, filling_mode=1)

    def symbol_info_tick(self, s):
        import time
        return SimpleNamespace(bid=self.bid, ask=self.ask, time=int(time.time()) + 2 * 3600)

    def copy_rates_from_pos(self, s, tf, start, n):
        if tf == self.TIMEFRAME_H1:                    # hours before the five-minute bars, rising
            return bars(n, every=3600, t0=1_766_000_000 // 3600 * 3600 - 3600 * n)
        return bars(n)

    def copy_rates_range(self, s, tf, a, b):
        return bars(20, start=3700.0, step=0.3, every=60)

    def positions_get(self, symbol=None):
        return list(self.positions)

    def order_check(self, req):
        return SimpleNamespace(retcode=0, comment="Done")

    def order_send(self, req):
        self.sent.append(req)
        self.positions.append(SimpleNamespace(ticket=777, magic=req["magic"], time_msc=1, price_open=req["price"], symbol=req["symbol"]))
        return SimpleNamespace(retcode=10009, order=777, price=req["price"], comment="Request executed")

    def history_deals_get(self, position=None):
        return list(self.deals)


@pytest.fixture(autouse=True)
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLDLAB_DEMO_DIR", str(tmp_path))
    monkeypatch.setenv("GOLDLAB_DEMO_TERMINAL", DEMO_DIR + r"\terminal64.exe")
    monkeypatch.setenv("GOLDLAB_DEMO_MAX_USD", "2")
    return tmp_path


def test_gate_refuses_a_real_account():
    with pytest.raises(dt.Refused, match="모의계좌"):
        dt.check_demo(FakeMT5(mode=2, server="InfinoxLimited-MT5Live"))


def test_gate_refuses_the_real_terminal_even_on_a_demo_login():
    with pytest.raises(dt.Refused, match="모의용이 아님"):
        dt.check_demo(FakeMT5(path=r"C:\Program Files\XM Global MT5"))


def test_gate_refuses_a_server_without_demo_in_its_name():
    with pytest.raises(dt.Refused, match="Demo"):
        dt.check_demo(FakeMT5(server="InfinoxLimited-MT5Live"))


def test_gate_passes_the_demo_terminal():
    assert dt.check_demo(FakeMT5())["server"] == "InfinoxLimited-MT5Demo"


@pytest.mark.parametrize("answer,msg", [
    ({"action": "long", "stop": 3701, "target": 3710}, "반대편"),
    ({"action": "long", "stop": 3699.9, "target": 3710}, "좁음"),
    ({"action": "short", "stop": 3740, "target": 3690}, "넓음"),
    ({"action": "long", "stop": 3698, "target": 3700.6}, "비율"),
    ({"action": "long", "stop": None, "target": 3710}, "숫자"),
    ({"action": "wait"}, "진입 아님"),
])
def test_plan_checks(answer, msg):
    with pytest.raises(dt.Refused, match=msg):
        dt.check_plan(answer, bid=3700.0, ask=3700.4, atr_m5=2.0, min_stop=0.0)


def test_plan_ok_uses_the_ask_for_a_long():
    p = dt.check_plan({"action": "long", "stop": 3698.0, "target": 3705.0}, bid=3700.0, ask=3700.4, atr_m5=2.0, min_stop=0.0)
    assert (p.entry, p.risk, p.reward) == (3700.4, 2.4, 4.6)


def test_lots_are_capped(monkeypatch):
    monkeypatch.setenv("GOLDLAB_DEMO_LOTS", "1")
    assert dt.lots() == dt.LOTS_HARD_MAX


def test_lots_follow_the_instrument(monkeypatch):
    monkeypatch.delenv("GOLDLAB_DEMO_LOTS", raising=False)
    assert dt.lots("XAUUSD") == 0.01
    assert dt.lots("NAS100") == 0.10
    assert dt.lots("BTCUSD") == 0.01
    monkeypatch.setenv("GOLDLAB_DEMO_LOTS", "1")
    assert dt.lots("NAS100") == 0.10 and dt.lots("XAUUSD") == dt.LOTS_HARD_MAX == 0.05


def test_triggers_fire_on_a_breakout():
    m5 = [{"t": b["time"], "st": b["time"], "o": b["open"], "h": b["high"], "l": b["low"], "c": b["close"]} for b in bars(300)]
    m5[-1] = {**m5[-1], "c": m5[-1]["c"] + 20, "h": m5[-1]["c"] + 21}
    assert "2시간 고점 돌파" in dt.triggers(m5)


def test_excursions_and_record():
    e = dt.excursions("long", 100.0, 2.0, [{"h": 104.0, "l": 99.0}])
    assert e == {"mfe_r": 2.0, "mae_r": 0.5}
    rec = dt.record_by([{"setup": "A", "result": {"r": 1.5}}, {"setup": "A", "result": {"r": -1.0}}], "setup")
    assert rec["A"] == {"n": 2, "wins": 1, "total_r": 0.5, "avg_r": 0.25}


def test_a_full_trade_enters_closes_reviews_and_reports(tmp_store):
    mt5 = FakeMT5()
    replies = {
        "decider": {"action": "long", "setup": "돌파 추격", "reason": "2시간 고점을 넘었다.", "stop": 3697.0, "target": 3706.0, "expect": "고점 위 유지", "wrong_if": "3697 아래"},
        "reviewer": {"process": "좋음", "why_entered": "돌파", "why_result": "돌파가 이어졌다.", "lesson": "돌파 뒤 첫 눌림을 기다린다", "setup_verdict": "유지"},
    }

    def chat(spec):
        role = "decider" if spec == "test:decider" else "reviewer"
        return lambda system, user: LLMReply(json.dumps(replies[role], ensure_ascii=False), 1000, 200)

    eng = dt.Engine(mt5, decider="test:decider", reviewer="test:reviewer", chat=chat)
    eng.ensure()
    m5 = dt._bars(mt5.copy_rates_from_pos("XAUUSD", 5, 0, 301))[:-1]
    trade = eng.consider(m5, mt5.symbol_info_tick("XAUUSD"), ["2시간 고점 돌파"], force=True)
    assert trade and trade["status"] == "open" and len(mt5.sent) == 1
    req = mt5.sent[0]
    a = dt.atr(m5)                                      # the bracket is code's, not the model's 3697/3706
    assert req["volume"] == 0.01 and req["magic"] == dt.MAGIC
    assert req["sl"] == pytest.approx(3700.4 - 3 * a, abs=0.011) and req["tp"] == pytest.approx(3700.4 + 4.5 * a, abs=0.011)
    assert trade["logic"] == "v2" and trade["signal_st"] == m5[-1]["st"]

    # a second question while the position is open never reaches the model or the broker
    assert eng.consider(m5, mt5.symbol_info_tick("XAUUSD"), ["x"], force=True) is None
    assert len(mt5.sent) == 1

    # the target is hit
    mt5.positions = []
    mt5.deals = [SimpleNamespace(entry=0, time=1_766_000_000, price=3700.4, profit=0.0, swap=0.0, commission=0.0, fee=0.0, reason=0),
                 SimpleNamespace(entry=1, time=1_766_001_800, price=3706.0, profit=5.6, swap=0.0, commission=0.0, fee=0.0, reason=5)]
    eng.sync_closed()
    t = dt.load_trades()[0]
    assert t["status"] == "closed" and t["result"]["exit_reason"] == "목표 도달"
    assert t["result"]["usd"] == 5.6 and t["result"]["r"] == pytest.approx(5.6 / (3700.4 - req["sl"]), abs=0.01)
    assert t["review"]["lesson"] == "돌파 뒤 첫 눌림을 기다린다"
    report = (tmp_store / "report.md").read_text(encoding="utf-8")
    assert "돌파 뒤 첫 눌림을 기다린다" in report and "목표 도달" in report
    assert dt.spent_today() > 0


def test_no_model_call_past_the_daily_cap(tmp_store, monkeypatch):
    monkeypatch.setenv("GOLDLAB_DEMO_MAX_USD", "0")
    called = []
    out = dt.ask_json("decider", "google:gemini-4-hydrogen", "s", "u", max_out=900, chat=lambda s, u: called.append(1))
    assert out is None and not called


def test_promo_providers_have_their_own_cap(tmp_store, monkeypatch):
    monkeypatch.setenv("GOLDLAB_DEMO_MAX_USD", "0.01")
    monkeypatch.setenv("GOLDLAB_DEMO_PROMO_MAX_USD", "8")
    dt.append_jsonl("costs.jsonl", {"day": dt.kst_day(), "model": "google:gemini-4-hydrogen", "usd": 0.5})
    reply = lambda s, u: LLMReply('{"ok": 1}', 100, 50)  # noqa: E731
    assert dt.ask_json("decider", "google:gemini-4-hydrogen", "s", "u", max_out=900, chat=reply) is None
    assert dt.ask_json("reviewer", "anthropic:claude-opus-5-5", "s", "u", max_out=900, chat=reply) == {"ok": 1}
    assert dt.spent_today(promo=False) == 0.5 and dt.spent_today(promo=True) > 0


def test_symbols_share_one_cost_ledger_and_cap(tmp_store, tmp_path, monkeypatch):
    shared = tmp_path / "shared" / "costs.jsonl"
    monkeypatch.setenv("GOLDLAB_DEMO_COSTS", str(shared))
    monkeypatch.setenv("GOLDLAB_DEMO_MAX_USD", "1")
    reply = lambda s, u: LLMReply('{"ok": 1}', 1000, 500)  # noqa: E731
    monkeypatch.setattr(dt, "SYMBOL", "NAS100")
    assert dt.ask_json("decider", "google:gemini-4-hydrogen", "s", "u", max_out=900, chat=reply) == {"ok": 1}
    one = dt.spent_today(promo=False)
    monkeypatch.setattr(dt, "SYMBOL", "XAUUSD")
    shared.parent.joinpath("costs.jsonl").write_text(shared.read_text(encoding="utf-8") +
                                                       json.dumps({"day": dt.kst_day(), "model": "google:x", "usd": 0.999, "symbol": "XAUUSD"}) + "\n", encoding="utf-8")
    assert dt.spent_today(promo=False) == pytest.approx(one + 0.999)
    assert dt.ask_json("decider", "google:gemini-4-hydrogen", "s", "u", max_out=900, chat=reply) is None   # the other symbol used the cap
    assert not (tmp_store / "costs.jsonl").exists()
    assert json.loads(shared.read_text(encoding="utf-8").splitlines()[0])["symbol"] == "NAS100"


def test_one_engine_per_symbol():
    a = dt.single_instance("TESTSYM1")
    try:
        assert a is not None and dt.single_instance("TESTSYM1") is None
    finally:
        a.close()
    b = dt.single_instance("TESTSYM1")
    assert b is not None
    b.close()


def test_instrument_names_and_spreads(monkeypatch):
    assert dt.instrument_name("NAS100").startswith("나스닥") and dt.typical_spread("NAS100") == 0.9
    assert dt.typical_spread("XAUUSD") == 0.3 and dt.instrument_name("ZZZ") == "ZZZ"
    monkeypatch.setenv("GOLDLAB_DEMO_SPREAD", "1.5")
    assert dt.typical_spread("NAS100") == 1.5
    assert "금(XAUUSD)" in dt.DECIDE_SYSTEM                 # the name the engine swaps per symbol


def test_order_code_lives_only_in_the_demo_trader():
    root = Path(dt.__file__).resolve().parent
    hits = [p.name for p in root.rglob("*.py") if "order_send" in p.read_text(encoding="utf-8")]
    assert hits == ["demo_trader.py"]


def v2_engine(mt5, action, asked=None):
    def chat(spec):
        def reply(system, user):
            if asked is not None:
                asked.append(user)
            return LLMReply(json.dumps({"action": action, "setup": "s", "reason": "r"}), 1000, 200)
        return reply

    eng = dt.Engine(mt5, decider="test:decider", reviewer="test:reviewer", chat=chat)
    eng.ensure()
    return eng, dt._bars(mt5.copy_rates_from_pos("XAUUSD", 5, 0, 301))[:-1]


@pytest.mark.parametrize("fired,why", [(["2시간 저점 이탈"], "반대 방향"), (["큰 봉(ATR 2.5배 이상)"], "방향이 없음"), (["2시간 고점 돌파", "하락 추세 EMA20 반등"], "방향이 없음")])
def test_v2_never_asks_against_the_h1_trend_or_without_a_direction(fired, why):
    mt5, asked = FakeMT5(), []
    eng, m5 = v2_engine(mt5, "short", asked)
    assert eng.consider(m5, mt5.symbol_info_tick("XAUUSD"), fired, force=True) is None
    e = dt.read_jsonl("events.jsonl")[-1]
    assert not asked and not mt5.sent and why in e["why_not"] and e["v2_side"] is None


def test_v2_refuses_the_opposite_side_and_accepts_wait():
    mt5, asked = FakeMT5(), []
    for action, outcome in (("short", "refused"), ("wait", "wait"), (None, "refused")):
        eng, m5 = v2_engine(mt5, action, asked)
        assert eng.consider(m5, mt5.symbol_info_tick("XAUUSD"), ["2시간 고점 돌파"], force=True) is None
        assert dt.read_jsonl("decisions.jsonl")[-1]["outcome"].startswith(outcome)
    assert not mt5.sent and '"action": "long|wait"' in asked[0]
    assert dt.read_jsonl("events.jsonl")[-1]["v2_side"] == "long"


def test_v2_wide_spread_is_no_signal_for_the_ai_or_the_control():
    mt5, asked = FakeMT5(), []
    mt5.ask = mt5.bid + 30
    eng, m5 = v2_engine(mt5, "long", asked)
    assert eng.consider(m5, mt5.symbol_info_tick("XAUUSD"), ["2시간 고점 돌파"], force=True) is None
    e = dt.read_jsonl("events.jsonl")[-1]
    assert not asked and e["v2_side"] is None and "좁음" in e["why_not"]


def test_v2_closes_after_eight_hours_and_leaves_v1_trades_alone():
    mt5 = FakeMT5()
    eng, m5 = v2_engine(mt5, "long")
    trade = eng.consider(m5, mt5.symbol_info_tick("XAUUSD"), ["2시간 고점 돌파"], force=True)
    mt5.positions[0].volume = 0.01
    later = lambda n: m5 + [{**m5[-1], "st": m5[-1]["st"] + 300 * k} for k in range(1, n + 1)]  # noqa: E731
    eng.time_exit(later(95))
    assert len(mt5.sent) == 1
    legacy = {k: v for k, v in trade.items() if k != "logic"}
    dt.save_trade(legacy)
    eng.time_exit(later(96))
    assert len(mt5.sent) == 1                           # a v1 trade keeps its own stop and target
    dt.save_trade(trade)
    eng.time_exit(later(96))
    req = mt5.sent[-1]
    assert len(mt5.sent) == 2 and req["position"] == 777 and req["type"] == mt5.ORDER_TYPE_SELL and req["price"] == mt5.bid
    mt5.positions = []
    mt5.deals = [SimpleNamespace(entry=0, time=1_766_000_000, price=3700.4, profit=0.0, swap=0.0, commission=0.0, fee=0.0, reason=3),
                 SimpleNamespace(entry=1, time=1_766_028_800, price=3701.0, profit=0.6, swap=0.0, commission=0.0, fee=0.0, reason=3)]
    eng.sync_closed()
    assert dt.load_trades()[0]["result"]["exit_reason"] == "8시간 만료"


def test_time_exit_refuses_a_real_account():
    mt5 = FakeMT5()
    eng, m5 = v2_engine(mt5, "long")
    eng.consider(m5, mt5.symbol_info_tick("XAUUSD"), ["2시간 고점 돌파"], force=True)
    mt5.positions[0].volume = 0.01
    mt5.mode = 2
    with pytest.raises(dt.Refused):
        eng.time_exit(m5 + [{**m5[-1], "st": m5[-1]["st"] + 300 * k} for k in range(1, 100)])
    assert len(mt5.sent) == 1


def test_signals_while_a_v1_trade_is_open_are_marked():
    mt5 = FakeMT5()
    eng, m5 = v2_engine(mt5, "long")
    dt.save_trade({"id": "old", "status": "open", "opened_at": dt.now_iso(), "position_id": 1, "plan": {"side": "long"}})
    assert eng.consider(m5, mt5.symbol_info_tick("XAUUSD"), ["2시간 고점 돌파"], force=True) is None
    assert dt.read_jsonl("events.jsonl")[-1]["legacy_open"] is True


def test_knowledge_is_frozen_during_the_evaluation(monkeypatch):
    mt5 = FakeMT5()
    eng, _ = v2_engine(mt5, "long")
    from goldlab import demo_knowledge as kb

    monkeypatch.setattr(kb, "curate", lambda *a, **k: pytest.fail("curated"))
    monkeypatch.setattr(kb, "run_study", lambda *a, **k: pytest.fail("studied"))
    eng.maybe_rulebook()
    eng.maybe_rulebook(force=True)
    eng.learn()


def test_evaluate_all_pools_symbols_and_ignores_v1(tmp_path):
    base = tmp_path / "logs"
    for name, r in (("demo-trader", 1.5), ("demo-trader-nas100", -1.0)):
        (base / name / "trades").mkdir(parents=True)
        (base / name / "trades" / "a.json").write_text(json.dumps({"logic": "v2", "result": {"r": r}}), encoding="utf-8")
        (base / name / "trades" / "b.json").write_text(json.dumps({"result": {"r": 9}}), encoding="utf-8")
        (base / name / "shadow.jsonl").write_text(json.dumps({"st": 1, "day": "d", "v2_side": "long", "v2_r": r, "v2_exit_st": 2, "outcome": "enter"}) + "\n", encoding="utf-8")
    ev = dt.evaluate_all(base)["전체"]
    assert ev["ai"]["n"] == 2 and ev["ai"]["total_r"] == 0.5 and ev["control"]["n"] == ev["taken"]["n"] == 2 and ev["passed"]["n"] == 0
    assert any("AI 없이" in x for x in dt.evaluation_lines(ev))
