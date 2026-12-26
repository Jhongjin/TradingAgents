"""The demo trader's knowledge base: study replay, shadow scoring, the evidence gate and the wiki."""

from __future__ import annotations

import json
import math
from types import SimpleNamespace

import pytest

from goldlab import demo_knowledge as kb
from goldlab import demo_trader as dt
from tests.test_goldlab_demo_trader import FakeMT5, bars


@pytest.fixture(autouse=True)
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLDLAB_DEMO_DIR", str(tmp_path))
    monkeypatch.setenv("GOLDLAB_DEMO_MAX_USD", "2")
    return tmp_path


def row(c, h=None, l=None, t=0):  # noqa: E741
    return {"t": t, "st": t, "o": c, "h": c if h is None else h, "l": c if l is None else l, "c": c}


def test_bracket_long_target_stop_and_spread():
    path = [row(100), row(101, 107, 100.5), row(100)]
    assert kb.bracket(path, 0, "long", 2.0, 3.0, 0.5, max_bars=1) == pytest.approx(1.5)
    path = [row(100), row(99, 100.2, 98.4), row(100)]
    assert kb.bracket(path, 0, "long", 2.0, 3.0, 0.5, max_bars=1) == -1.0     # entry 100.5, stop 98.5
    # a short closes at the ask: the spread can trip the stop without the bid reaching it
    path = [row(100), row(100, 101.8, 99.9), row(100)]
    assert kb.bracket(path, 0, "short", 2.0, 3.0, 0.3, max_bars=1) == -1.0
    assert kb.bracket(path, 1, "short", 2.0, 3.0, 0.3, max_bars=1) is not None
    assert kb.bracket(path, 2, "short", 2.0, 3.0, 0.3, max_bars=1) is None    # history ends


def test_live_triggers_are_the_studied_triggers():
    m5 = [{"t": b["time"], "st": b["time"], "o": b["open"], "h": b["high"], "l": b["low"], "c": b["close"]} for b in bars(400)]
    s = kb.series(m5)
    for i in range(320, 400):
        assert dt.triggers(m5[: i + 1]) == kb.triggers_at(m5, s, i)


def test_series_rsi_matches_the_engine():
    c = [100 + math.sin(i / 3) * 2 + i * 0.01 for i in range(80)]
    s = kb.series([row(x) for x in c])
    assert s["rsi"][-1] == pytest.approx(dt.rsi(c), abs=1e-6)


def synthetic(n=6000, seed=7):
    import random

    rnd = random.Random(seed)
    out, c = [], 3000.0
    for i in range(n):
        o = c
        c = c + rnd.gauss(0, 1.0)
        out.append({"t": 1_700_000_000 + 300 * i, "st": 1_700_000_000 + 300 * i, "o": o, "h": max(o, c) + abs(rnd.gauss(0, 0.5)), "l": min(o, c) - abs(rnd.gauss(0, 0.5)), "c": c})
    return out


def test_study_on_a_random_walk_finds_rows_but_little_that_is_stable():
    st = kb.study(synthetic())
    assert st["baseline"]["long"]["n"] > 500 and st["rows"]
    stable = [k for k, r in st["rows"].items() if r["stable"]]
    assert len(stable) <= len(st["rows"]) * 0.3
    any_row = next(iter(st["rows"].values()))
    assert {"n", "avg_r", "edge", "edge_a", "edge_b", "stable"} <= set(any_row)
    # random walk with spread paid: entering at random loses a little on average
    assert st["baseline"]["long"]["avg_r"] < 0.05


def test_q_values_follow_benjamini_hochberg_and_gate_stability():
    q = kb.bh_q([0.01, 0.04, 0.03, 0.5])
    assert q == pytest.approx([0.04, 0.0533333, 0.0533333, 0.5], abs=1e-6)
    assert kb.welch_p([1.0] * 30 + [0.0] * 30, [0.0] * 60 + [1.0] * 2) < 0.001
    assert kb.welch_p([0.1, -0.1] * 40, [0.1, -0.1] * 40) == pytest.approx(1.0)
    st = kb.study(synthetic())
    for r in st["rows"].values():
        assert r["stable"] <= r["split_ok"]
        if r["stable"]:
            assert r["q"] <= kb.STABLE_Q
        if r["n"] < kb.STABLE_N:
            assert r["q"] is None and not r["stable"]


def test_regate_demotes_a_setup_when_the_study_loses_its_evidence(tmp_store):
    (tmp_store / "knowledge.json").write_text(json.dumps({
        "setups": {"x": {"title": "교차 추종", "status": "유효", "triggers": ["EMA20·50 교차(위로)"], "summary": "s", "body": "b", "evidence": ["S:k|long"], "updated_at": "old"}},
        "rules": [{"text": "규칙", "evidence": ["S:k|long"]}], "hypotheses": [], "changed": "c", "updated_at": "old"}), encoding="utf-8")
    rows = {"k|long": {"n": 80, "edge": 0.2, "edge_a": 0.2, "edge_b": 0.2, "split_ok": True, "q": 0.6, "stable": False}}
    (tmp_store / "trigger-stats.json").write_text(json.dumps({"meta": {}, "baseline": {}, "rows": rows}), encoding="utf-8")
    cut = kb.regate([])
    assert cut and "관찰 중" in cut[0]
    k = kb.knowledge()
    assert k["setups"]["x"]["status"] == "관찰 중" and k["rules"][0]["text"] == "규칙"
    assert kb.regate([]) == []                                # nothing left to change


def test_gate_cuts_claims_without_evidence():
    trades = [{"id": "T1", "setup": "돌파", "plan": {"side": "long"}, "result": {"r": 1.5}}]
    study_rows = {"2시간 고점 돌파|long": {"stable": False, "edge": 0.2}, "2시간 저점 이탈|short": {"stable": True, "edge": 0.12}}
    proposal = {
        "rules": [{"text": "근거 없는 규칙", "evidence": ["S:없는 칸"]}, {"text": "돌파 뒤 눌림", "evidence": ["T:T1"]}],
        "setups": [
            {"title": "돌파 추격", "status": "유효", "triggers": ["2시간 고점 돌파"], "evidence": ["S:2시간 고점 돌파|long", "T:T1"]},
            {"title": "저점 이탈 숏", "status": "유효", "triggers": ["2시간 저점 이탈"], "evidence": ["S:2시간 저점 이탈|short"]},
        ],
        "hypotheses": [{"text": "아시아장 돌파는 약하다", "test": "아시아장 돌파 10회", "need_n": 10}],
    }
    acc, cut = kb.gate(proposal, trades, study_rows)
    assert [r["text"] for r in acc["rules"]] == ["돌파 뒤 눌림"]
    statuses = {s["title"]: s["status"] for s in acc["setups"].values()}
    assert statuses == {"돌파 추격": "관찰 중", "저점 이탈 숏": "유효"}
    assert any("근거 없음" in c for c in cut) and any("돌파 추격" in c for c in cut)
    assert acc["hypotheses"][0]["id"] == "H1"


def test_curate_writes_knowledge_rulebook_and_wiki(tmp_store):
    (tmp_store / "trigger-stats.json").write_text(json.dumps({"meta": {"bracket": "b", "from": "a", "to": "z", "split_at": "m", "bars": 1, "made_at": kb._now()},
                                                              "baseline": {"long": {"avg_r": -0.05, "n": 100}, "short": {"avg_r": -0.04, "n": 100}},
                                                              "rows": {"2시간 저점 이탈|short": {"n": 60, "avg_r": 0.1, "edge": 0.14, "edge_a": 0.1, "edge_b": 0.18, "stable": True}}}), encoding="utf-8")
    trade = {"id": "20261221-110512-7fcb", "opened_at": "2026-12-21T02:05:12+00:00", "setup": "2시간 저점 이탈 숏", "session": "아시아장", "triggers": ["2시간 저점 이탈"],
             "plan": {"side": "short", "stop": 3675.8, "target": 3648.0}, "decision": {"reason": "이탈"}, "state": {"rsi14_m5": 28, "h1_trend": "하락", "session": "아시아장"},
             "result": {"entry": 3663.9, "exit": 3648.0, "exit_reason": "목표 도달", "usd": 15.9, "r": 1.34, "minutes": 50}, "review": {"process": "좋음", "lesson": "하락 추세 저점 이탈은 따라간다"}}
    dt.save_trade(trade)
    sent = {}

    def ask(role, spec, system, user, max_out):
        sent["user"] = user
        return {"setups": [{"slug": "low-break-short", "title": "저점 이탈 숏", "status": "유효", "triggers": ["2시간 저점 이탈"], "summary": "H1 하락에서만", "body": "본문", "evidence": ["S:2시간 저점 이탈|short", "T:" + trade["id"]]}],
                "rules": [{"text": "H1 하락일 때만 저점 이탈 숏", "evidence": ["S:2시간 저점 이탈|short"]}], "hypotheses": [{"text": "아시아장 이탈은 덜 간다", "test": "10회", "need_n": 10}], "changed": "처음 씀"}

    new = kb.curate(dt.load_trades(), ask=ask, model="test:curator", log=lambda m: None)
    assert "S:2시간 저점 이탈|short" in sent["user"] and "T:20261221-110512-7fcb" in sent["user"]
    assert new["setups"]["low-break-short"]["status"] == "유효"
    assert dt.rulebook() == ["H1 하락일 때만 저점 이탈 숏"]
    wiki = tmp_store / "wiki"
    for name in ("index.md", "README.md", "rules.md", "hypotheses.md", "setups/low-break-short.md", "stats/triggers.md", "stats/live.md", f"trades/{trade['id']}.md"):
        assert (wiki / name).exists(), name
    ctx = kb.context(["2시간 저점 이탈"], {"session": "아시아장", "h1_trend": "하락", "rsi14_m5": 30, "atr14_m5": 5}, dt.load_trades())
    assert "저점 이탈 숏" in ctx and "H1" in ctx and "하락 추세 저점 이탈은 따라간다" in ctx
    assert len(ctx) < 2900


def test_shadow_scores_a_wait_from_later_bars(tmp_store):
    mt5 = FakeMT5()
    m5 = dt._bars(mt5.copy_rates_from_pos("XAUUSD", 5, 0, 301))[:-1]
    mid = m5[:200]                                     # an event well inside the history the fake holds
    kb.record_event(mid, SimpleNamespace(bid=3700.0, ask=3700.3), ["2시간 고점 돌파"], asked=False, why_not="직전 질문 후 15분 안", dry_run=False)
    assert kb.update_shadow(mt5, "XAUUSD", force=True) == 1
    sh = kb.shadow_summary()
    assert sh["skipped"]["n"] == 1 and "2시간 고점 돌파" in sh["by_trigger"]
    assert kb.update_shadow(mt5, "XAUUSD", force=True) == 0          # scored once


def test_knowledge_has_no_order_code():
    src = open(kb.__file__, encoding="utf-8").read()
    assert "order_send" not in src and "order_check" not in src


def test_every_trigger_but_the_big_bar_has_a_side():
    assert kb.signal_side(["2시간 고점 돌파", "큰 봉(ATR 2.5배 이상)"]) == "long"
    assert kb.signal_side(["하락 추세 EMA20 반등"]) == "short"
    assert kb.signal_side(["큰 봉(ATR 2.5배 이상)"]) is None and kb.signal_side(["2시간 고점 돌파", "RSI 과매도 진입"]) is None
    b = synthetic()
    s = kb.series(b)
    seen = {t for i in range(300, len(b)) for t in kb.triggers_at(b, s, i)}
    assert set(kb._UP) | set(kb._DOWN) == {t for t in seen if not t.startswith("큰 봉")}


def test_live_h1_trend_equals_the_studied_one():
    b = synthetic()
    trend = kb.h1_trend_series(b)
    hours = {}
    for x in b:
        hours[x["st"] // 3600 * 3600] = {"t": x["t"], "st": x["st"] // 3600 * 3600, "c": x["c"]}
    h1 = list(hours.values())
    for i in range(4000, 5999, 37):
        got = dt.h1_before(h1, b[i]["st"])
        c = [x["c"] for x in got]
        assert ("상승" if dt.ema(c, 20)[-1] > dt.ema(c, 50)[-1] else "하락") == trend[i]


def sig(st, r, exit_st, **k):
    return {"st": st, "day": "d1", "v2_side": "long", "v2_r": r, "v2_exit_st": exit_st, **k}


def test_control_takes_every_signal_it_is_free_for_under_the_same_limits():
    rows = [sig(10, 1.5, 50), sig(20, 1.5, 60), sig(5, 1.5, 9, legacy_open=True), sig(50, -1.0, 55), {"st": 56, "long_r": 1}, sig(57, 1.5, 58, day="d2")]
    assert [r["st"] for r in kb.control_run(rows, max_trades=12, max_losses=6)] == [10, 50, 57]
    losses = [sig(i, -1.0, i) for i in range(1, 10)]
    assert len(kb.control_run(losses, max_trades=12, max_losses=6)) == 6
    assert len(kb.control_run([sig(i, 1.0, i) for i in range(1, 20)], max_trades=12, max_losses=6)) == 12


def test_a_v2_signal_is_scored_only_when_eight_hours_have_passed(tmp_store):
    mt5 = FakeMT5()
    m5 = dt._bars(mt5.copy_rates_from_pos("XAUUSD", 5, 0, 3000))
    tick = SimpleNamespace(bid=3700.0, ask=3700.3)
    kb.record_event(m5[:2920], tick, ["2시간 고점 돌파"], asked=True, why_not=None, dry_run=False, v2_side="long")   # 80 bars later: too young
    kb.record_event(m5[:2500], tick, ["2시간 고점 돌파"], asked=True, why_not=None, dry_run=False, v2_side="long")
    assert kb.update_shadow(mt5, "XAUUSD", force=True) == 1
    r = dt.read_jsonl("shadow.jsonl")[0]
    assert r["st"] == m5[2499]["st"] and r["v2_side"] == "long" and r["v2_exit_st"] > r["st"] and r["legacy_open"] is False
