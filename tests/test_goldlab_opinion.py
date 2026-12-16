import json
from datetime import datetime, timezone

from goldlab.opinion import _ADVICE, build_pack, guard, hypothetical_state, run
from goldlab.review import Budget, LLMReply, Participant, pack_numbers, pack_text

NOW = datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)


def snapshot():
    return {"money": {"equity": 300.0, "balance": 320.0}, "positions": [
        {"symbol": "GC=F", "side": "long", "volume": 0.01, "price_open": 3710.0, "time": 1, "position_id": 1, "profit": -8.0, "swap": 0.0, "contract_size": 100.0},
        {"symbol": "GC=F", "side": "long", "volume": 0.01, "price_open": 3700.0, "time": 2, "position_id": 2, "profit": -3.0, "swap": 0.0, "contract_size": 100.0},
    ]}


def ctx(plan, *, after=None, review=None):
    bars = [[f"b{i}", 3700 + i, 3705 + i, 3695 + i, 3701 + i, 1797300000 + 900 * i, 0] for i in range(40)]
    return {
        "symbol": "GC=F", "symbol_name": "COMEX 금 선물", "interval": "15m", "now": NOW, "bars": bars, "price": 3740.5,
        "live": {"basis": 21.0, "n": 30, "fresh": True, "broker_symbol": "XAUUSD.e"}, "price_source": "mt5", "forming": [{"label": "박스 상단 돌파", "direction": "bullish", "trigger": 3745.0, "distance": 0.001, "samples": 18,
                                                     "win_rate": 0.61, "edge_win_rate": 0.09, "confidence": "기준 미달"}],
        "hits": [], "sessions": [{"label": "아시아", "high": 3730.0, "low": 3710.0, "start_index": 0, "end_index": 20},      # grouped by session,
                                 {"label": "런던", "high": 3744.0, "low": 3721.0, "start_index": 25, "end_index": 39}],    # not by time
        "account": {"positions": 2, "adds_against": 1, "open_profit": -11.0, "level_name": "amber", "reasons": ["손실 중 추가 1회"], "buffer_days": 0.8},
        "snapshot": snapshot(), "after": after or {}, "plan": plan, "stopout_minutes": 12, "review": review, "review_is_other_account": True,
    }


def test_plan_after_counts_the_add_against():
    after = hypothetical_state(snapshot(), "GC=F", {"side": "long", "lots": 0.01}, 3695.0, 50.0)
    assert after["adds_against"] == 2 and after["lots_x"] == 3.0
    assert after["level_name"] == "amber"           # adds >= 2 (and lots x3): the light the plan would turn on


def test_pack_carries_plan_stop_distance_rules_and_no_account_identity():
    review = {"rules": [{"rule": "역행 물타기 2회 이상", "reached": 140, "stopout": 27, "stopout_share": 0.19,
                         "continue_vs_close_median": 3.0, "continue_vs_close_sum": -18400.0}]}
    after = {"adds_against": 2, "lots_x": 3.0, "both_sides": False, "buffer_days": 0.6, "level_name": "amber", "reasons": ["손실 중 추가 2회"]}
    pack = build_pack(ctx({"side": "long", "price": 3740.0, "stop": 3725.0, "lots": 0.01, "note": "돌파 기대"}, after=after, review=review))
    text = pack_text(pack)
    assert "계획: 롱 0.01랏, 가격 3,740.0, 손절 3,725.0" in text
    assert "계획 손절까지 거리 15.0" in text and "평균 봉 폭의" in text
    assert "이 계획대로 들어가면: 손실 방향 추가 2회" in text and "신호등 주황" in text
    assert "'역행 물타기 2회 이상'" in text and "다른 계좌(XM) 기록" in text
    assert "마지막 강제청산: 12분 전" in text
    assert "MT5보다 +21.0 높다" in text
    assert "server" not in text.lower() and "equity" not in text.lower()


def test_chart_levels_are_given_in_mt5_prices():
    text = pack_text(build_pack(ctx({"side": "short", "price": 3693.7, "stop": 3695.0, "lots": 0.01})))
    assert "확인 가격 3,724.0" in text                  # trigger 3745.0 on the futures chart, 21.0 above MT5
    assert "지금 세션(런던) 고가 3,723.0 · 저가 3,700.0" in text   # the session going on now, moved the same way
    assert "현재가에서 46.8 떨어져" in text              # 3740.5 now vs 3693.7 planned: a resting order, not a fill
    futures = ctx({"side": "short", "price": 3693.7, "lots": 0.01})
    futures.update(live=None, price_source="futures")
    assert "선물과 직접 비교하면 안 된다" in pack_text(build_pack(futures))


def test_wrong_side_stop_is_flagged():
    text = pack_text(build_pack(ctx({"side": "long", "price": 3740.0, "stop": 3750.0, "lots": 0.01})))
    assert "손절이 진입가의 반대쪽이 아님" in text


def test_guard_drops_made_up_numbers_and_instructions_but_keeps_plan_talk():
    pack = build_pack(ctx({"side": "long", "price": 3740.0, "stop": 3725.0, "lots": 0.01}))
    sections = {"summary": [{"text": "계획은 롱 0.01랏 진입입니다. 손절까지 거리는 15.0입니다.", "evidence": ["E1"]}],
                "against": [{"text": "평균 폭은 42.7입니다.", "evidence": ["E4"]}, {"text": "지금 롱을 잡는 게 좋습니다.", "evidence": ["E2"]}]}
    kept, removed = guard(sections, pack_numbers(pack))
    assert kept["summary"][0]["text"].startswith("계획은 롱 0.01랏 진입입니다.")
    assert kept["against"] == []
    assert {r["reason"] for r in removed} == {"증거 팩에 없는 숫자", "거래 지시나 가격 예측으로 읽힘"}
    assert not _ADVICE.search("이 계획은 롱 진입입니다") and _ADVICE.search("지금 매수하세요")


def test_run_four_turns_with_fake_models():
    pack = build_pack(ctx({"side": "long", "price": 3740.0, "stop": 3725.0, "lots": 0.01}))
    replies = {
        "analyst": [json.dumps({"summary": [{"text": "계획은 롱입니다.", "evidence": ["E1"]}], "for": [], "against": [{"text": "평균 폭은 42.7입니다.", "evidence": ["E4"]}],
                                "invalidation": [], "my_pattern_warning": [{"text": "12분 전에 강제청산이 있었습니다.", "evidence": ["E99"]}]}),
                    json.dumps({"headline": [{"text": "계획은 롱이에요.", "evidence": ["E1"]}, {"text": "둘째 줄", "evidence": ["E1"]}],
                                "checks": [{"text": f"확인 {i}", "evidence": ["E5"]} for i in "abcde"], "for": [],
                                "against": [{"text": "확인 전 패턴입니다.", "evidence": ["E5"]}],
                                "invalidation": [], "my_pattern_warning": [], "dissent": [{"text": "표본이 작습니다.", "evidence": []}]})],
        "critic": [json.dumps({"issues": [{"severity": "high", "text": "강제청산 직후입니다", "evidence": ["E13"]}]})],
        "verifier": [json.dumps({"issues": [{"source": "draft", "type": "number", "text": "평균 폭 42.7", "detail": "팩과 다름"}], "overall": "숫자 하나 틀림"})],
    }

    def fake(role):
        def call(system, user):
            return LLMReply(replies[role].pop(0), 100, 50)
        return call

    people = {r: Participant(r, "fake", "fake-" + r, fake(r)) for r in ("analyst", "critic", "verifier")}
    out = run(pack, people, Budget(5.0))
    assert out["ok"] and [t["turn"] for t in out["turns"]] == ["analyst_draft", "critic", "verifier", "analyst_final"]
    assert out["sections"]["against"][0]["text"] == "확인 전 패턴입니다."
    assert len(out["sections"]["headline"]) == 1 and len(out["sections"]["checks"]) == 3     # the glance view is capped in code
    assert out["problems"][0]["type"] == "number"
    assert any(d.get("section") == "my_pattern_warning" for d in out["dropped"])     # E99 is not in the pack


def test_budget_refusal_stops_before_any_call():
    pack = build_pack(ctx({"side": "long", "price": 3740.0, "lots": 0.01}))
    called = []
    people = {r: Participant(r, "fake", "claude-opus-5-5", lambda s, u: called.append(1) or LLMReply("{}", 0, 0)) for r in ("analyst", "critic", "verifier")}
    out = run(pack, people, Budget(5.0, spent=5.0))
    assert not out["ok"] and called == []


def test_page_has_the_plan_check_card_and_its_colour_comes_from_the_light():
    from goldlab.chart_view import VIEW_JS

    assert "initOpinion" in VIEW_JS and "'opinion/' + encodeURIComponent" in VIEW_JS
    assert "lv.now, lv.after" in VIEW_JS            # the box colour is the computed light, never the models' wording
    assert "green" not in VIEW_JS.lower()
