import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from goldlab.mt5_panel import Bridge, chart_lines, opinion_lines, parse_request, read_kv

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)


def test_the_panel_has_no_order_code():
    src = (ROOT / "mt5" / "GoldLabPanel.mq5").read_text(encoding="utf-8")
    code = "\n".join(line.split("//")[0] for line in src.splitlines())       # comments may name what it never does
    banned = r"\b(OrderSend|OrderSendAsync|OrderCheck|OrderModify|OrderClose|OrderDelete|PositionClose|PositionModify|PositionOpen|CTrade|CPositionInfo)\b|#include\s*<Trade"
    assert not re.search(banned, code)


def test_request_becomes_the_web_body():
    req, why = parse_request({"broker": "XAUUSD.e", "period": "M5", "side": "short", "price": "3693.70", "stop": "3695.00", "lots": "0.01", "note": "박스\t이탈"})
    assert why == "" and req == {"symbol": "GC=F", "interval": "5m",
                                 "plan": {"side": "short", "price": 3693.7, "stop": 3695.0, "lots": 0.01, "note": "박스 이탈"}}
    blank, _ = parse_request({"broker": "XAUUSD.e", "side": "long", "price": "", "stop": "", "lots": ""})
    assert blank["plan"]["price"] is None and blank["plan"]["stop"] is None and blank["plan"]["lots"] == 0.01 and blank["interval"] == "15m"
    assert parse_request({"broker": "EURUSD", "side": "long"})[0] is None
    assert parse_request({"broker": "XAUUSD.e", "side": "buy"})[0] is None


def test_chart_levels_come_down_to_broker_prices():
    bars = [["b", 3700, 3712, 3698, 3705, 1797400000 + 900 * i, 0] for i in range(5)]
    frame = {"bars": bars, "forming": [{"label": "박스 하단 이탈", "trigger_label": "하단", "direction": "bearish", "trigger": 3704.4, "distance": -0.001, "samples": 0}],
             "hits": [{"index": 4, "direction": "bullish", "label": "인사이드 바"}]}
    lines = chart_lines(frame, 20.3)
    assert lines[0] == ["level", 3684.1, "bearish", "박스 하단 이탈", "측정 없음"]
    assert lines[1][0] == "hit" and lines[1][2] == 3677.7                     # under the bar's low, in broker prices
    assert lines[1][1] - bars[4][5] in (7200, 10800)                          # the broker's clock is EET


def test_opinion_lines_are_the_glance_view():
    row = {"symbol": "GC=F", "status": "done", "created_at": NOW - timedelta(minutes=5), "cost_usd": 0.19,
           "request_json": {"plan": {"side": "short", "price": 3693.7, "stop": 3695.0, "lots": 0.01}},
           "result_json": {"price": 3691.39, "levels": {"now": "grey", "after": "amber"},
                           "sections": {"headline": [{"text": "증거가 계획과 어긋나요."}], "checks": [{"text": f"점 {i}"} for i in range(5)],
                                        "my_pattern_warning": [{"text": "랏이 2배가 돼요."}], "invalidation": [{"text": "3,695.0에 닿으면"}]}}}
    lines = opinion_lines(row, NOW)
    assert [l[0] for l in lines] == ["op", "oh", "oc", "oc", "oc", "ow", "oi", "olv"]
    assert lines[-1] == ["olv", "grey", "amber"]
    assert opinion_lines({**row, "created_at": NOW - timedelta(hours=4)}, NOW) == []
    running = opinion_lines({**row, "status": "running", "result_json": {"stage": "critic"}}, NOW)
    assert running[0][:3] == ["op", "running", "반론 2/4"]


class FakeRepo:
    def __init__(self):
        self.created = []

    def goldlab_opinion_spent(self, since):
        return 0.5

    def goldlab_opinion_list(self, limit=10, status=None, since=None):
        return []

    def goldlab_opinion_create(self, opinion_id, symbol, request):
        self.created.append((symbol, request))
        return {"opinion_id": opinion_id}

    def goldlab_account_get(self, key):
        return {"read_at": NOW.isoformat()}


def test_bridge_queues_a_panel_request_and_removes_the_file(tmp_path):
    (tmp_path / "req_XAUUSD.e_1.txt").write_text("broker\tXAUUSD.e\r\nperiod\tM1\r\nside\tlong\r\nprice\t3690.5\r\nstop\t3686\r\nlots\t0.02\r\nnote\t\r\n", encoding="utf-8")
    repo = FakeRepo()
    bridge = Bridge(repo, tmp_path)
    assert bridge.take_requests() == 1
    assert repo.created == [("GC=F", {"symbol": "GC=F", "interval": "1m", "plan": {"side": "long", "price": 3690.5, "stop": 3686.0, "lots": 0.02, "note": None}})]
    assert not list(tmp_path.glob("req_*"))
    assert bridge.messages["XAUUSD.e"][1] == "보냈습니다"


def test_a_double_click_is_not_queued_twice_and_progress_stays_visible(tmp_path):
    from goldlab.mt5_panel import queue_request

    plan = {"side": "long", "price": None, "stop": None, "lots": 0.01, "note": None}
    running = {"opinion_id": "a", "symbol": "GC=F", "status": "running", "created_at": NOW - timedelta(minutes=1), "cost_usd": 0,
               "request_json": {"plan": plan}, "result_json": {"stage": "critic"}}
    queued = {**running, "opinion_id": "b", "status": "queued", "created_at": NOW, "result_json": {}}

    class Busy(FakeRepo):
        def goldlab_opinion_list(self, limit=10, status=None, since=None):
            return [queued, running]

    repo = Busy()
    assert queue_request(repo, {"symbol": "GC=F", "interval": "1m", "plan": plan}) == (None, "같은 요청이 이미 진행 중입니다")
    assert repo.created == []
    (tmp_path / "chart_XAUUSD.e.txt").write_text("broker\tXAUUSD.e\r\nperiod\tM1\r\n", encoding="utf-8")
    bridge = Bridge(repo, tmp_path)
    bridge._slow = lambda broker, interval, now: []
    bridge.write_panels(NOW)
    op = [l for l in (tmp_path / "panel_XAUUSD.e.txt").read_text(encoding="utf-8").splitlines() if l.startswith("op\t")][0].split("\t")
    assert op[1:3] == ["running", "반론 2/4"] and op[3].endswith("뒤에 1건 대기")


def test_panel_file_is_written_for_an_open_chart(tmp_path):
    (tmp_path / "chart_XAUUSD.e.txt").write_text("broker\tXAUUSD.e\r\nperiod\tM15\r\n", encoding="utf-8")
    bridge = Bridge(FakeRepo(), tmp_path)
    bridge._slow = lambda broker, interval, now: [["basis", 20.3, 30], ["light", "grey", "내 패턴 회색 · 해당 규칙 없음"]]
    assert bridge.write_panels(NOW) == 1
    out = read_kv(tmp_path / "panel_XAUUSD.e.txt")
    assert out["interval"] == "15m" and out["light"].startswith("grey") and out["budget"] == "0.5\t5.0"
    assert (tmp_path / "panel_XAUUSD.e.txt").read_bytes().count(b"\r\n") >= 5

def test_the_checklist_marks_each_check_and_never_passes():
    from goldlab.mt5_panel import plan_gates

    view = {"price": 3662.3, "avg": 3.0,
            "forming": [{"label": "박스 하단 이탈", "direction": "bearish", "trigger": 3663.1},
                        {"label": "박스 상단 돌파", "direction": "bullish", "trigger": 3684.3}],
            "hits": [{"label": "인사이드 바", "direction": "bullish", "time_label": "14:07", "age": 3}],
            "session": {"label": "아시아", "high": 3690.0, "low": 3670.8, "live": False}}
    gates = {g[2]: g[1:] for g in plan_gates(view, {"side": "long", "price": None, "stop": 3660.0}, {"level_name": "grey", "reasons": []})}
    assert gates["손절"][0] == "✕" and "0.8배" in gates["손절"][2]           # 2.3 away on a 3.0 bar
    assert gates["근거"] == ["–", "근거", "인사이드 바 완성 14:07"]
    assert gates["반대 신호"][0] == "△" and "3,663.10" in gates["반대 신호"][2]
    assert gates["세션"] == ["✕", "세션", "아시아(끝남) 저가 3,670.80 아래에서 롱"]
    assert gates["내 패턴"] == ["–", "내 패턴", "계획 뒤 회색 · 걸린 규칙 없음"]
    short = {g[2]: g[1] for g in plan_gates(view, {"side": "short", "price": 3700.0, "stop": 3690.0}, None)}
    assert short["손절"] == "✕" and short["진입 거리"] == "△" and "내 패턴" not in short
    marks = {g[1] for g in plan_gates(view, {"side": "long", "stop": None}, None)}
    assert marks <= {"✕", "△", "–"}


def test_the_session_now_is_not_the_first_row():
    from goldlab.sessions import current_session

    rows = [{"label": "아시아", "start_index": 0, "end_index": 20}, {"label": "런던", "start_index": 25, "end_index": 39},
            {"label": "뉴욕", "start_index": 33, "end_index": 39}]
    assert current_session(rows, 39)["label"] == "뉴욕" and current_session(rows, 39)["live"]
    assert current_session(rows[:1], 39) == {**rows[0], "live": False}
