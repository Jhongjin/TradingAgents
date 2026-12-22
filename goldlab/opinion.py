"""'의견 받기': a three-model review of a trade plan the operator is about to make.

Research and review only, like the daily review note. The page queues a plan (side,
price, stop, lots, a reason); the operator's machine answers it:

1. Plain code builds the *evidence pack* from what the chart shows now (live price
   shifted to the futures, forming patterns with their record, the session), the
   account (open positions, the light, the buffer) and what the plan would do to it
   (the light after the plan, the stop distance in average bars, the rules of my
   own past baskets that the plan reaches).
2. Four turns: an analyst drafts (Claude), a critic attacks the plan and the draft
   (GPT), a verifier checks every sentence against the pack (Gemini), and the
   analyst writes the final note.
3. A deterministic guard drops every sentence with a number that is not in the pack
   and every sentence that reads as an instruction to trade or a price forecast.

Models were chosen by a planted-error trial on 2026-12-16 (three cases: adding to a
losing position on a red light, a pattern with 18 samples that failed the multiple-
testing check, re-entry twelve minutes after a stop-out). All candidates found the
planted problems; the cheaper of equally good ones were taken.

No account number, server name or balance history leaves this machine; the pack
carries the account's equity-free figures only (lots, entry, light, buffer).
"""

from __future__ import annotations

import json
import os
import re
import statistics
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

from .review import (
    DEFAULT_PRICES,
    Budget,
    LLMReply,
    Participant,
    _Pack,
    _turn,
    clean_statements,
    extract_numbers,
    number_allowed,
    pack_ids,
    pack_numbers,
    pack_text,
)

KST = timezone(timedelta(hours=9))
DEFAULT_ANALYST = "anthropic:claude-opus-5-5"
DEFAULT_CRITIC = "openai:gpt-6.2-sol"
DEFAULT_VERIFIER = "google:gemini-4-hydrogen"
# USD per million tokens (input, output), standard tier, checked 2026-12-16
DEFAULT_PRICES.update({
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5-6": (5.0, 25.0),     # 12-22 estimate, price not yet checked: set high so the cap errs safe
    "claude-fable-5-2": (8.0, 40.0),
    "gpt-6.2-sol": (2.0, 10.0),
    "gpt-6.3-astra": (8.0, 40.0),
    "gemini-4-hydrogen": (1.5, 7.5),
})
DAILY_CAP_USD = 5.0
EXPIRE_MINUTES = 15            # a request nobody answered in this long is dropped (the chart has moved on)
WORKER_KEY = "live.opinion-worker"
FOOTER = "계획 점검을 돕는 자료이며 거래 권유가 아닙니다"
SECTIONS = ("summary", "for", "against", "invalidation", "my_pattern_warning")
# the final answer is read at a glance: a headline, up to three checks, the rest folded away
FINAL_SECTIONS = ("headline", "checks", "my_pattern_warning", "invalidation", "for", "against", "dissent")
FINAL_CAPS = {"headline": 1, "checks": 3, "my_pattern_warning": 2, "invalidation": 2, "for": 3, "against": 3, "dissent": 1}
LEVEL_KO = {"grey": "회색", "amber": "주황", "red": "빨강"}
SIDE_KO = {"long": "롱", "short": "숏"}
PATTERN_RULES: dict[str, Callable[[Mapping[str, Any]], bool]] = {
    "역행 물타기 2회 이상": lambda s: (s.get("adds_against") or 0) >= 2,
    "물타기 2회 이상 + 양방향": lambda s: (s.get("adds_against") or 0) >= 2 and bool(s.get("both_sides")),
    "열린 랏이 첫 진입의 3배 이상": lambda s: (s.get("lots_x") or 0) >= 3,
    "열린 랏이 첫 진입의 5배 이상": lambda s: (s.get("lots_x") or 0) >= 5,
    "계좌 여유: 하루 변동폭 1배 미만": lambda s: s.get("buffer_days") is not None and s["buffer_days"] < 1,
    "계좌 여유: 하루 변동폭 1/4 미만": lambda s: s.get("buffer_days") is not None and s["buffer_days"] < 0.25,
}
# an instruction or a forecast, not a description of the operator's own plan ("롱 0.03랏 계획")
_ADVICE = re.compile(
    r"(사|파|매수하|매도하|진입하|들어가|잡으|정리하|청산하|손절하)세요|사야|팔아야|"
    r"(하는|잡는|들어가는|사는|파는|진입하는|기다리는)\s*(게|것이|편이)\s*(좋|낫|유리|안전)|"
    r"추천(합|드|한다)|권(합|장|한다)|비중\s*(확대|축소)|"
    r"(오를|내릴|상승할|하락할|올라갈|내려갈)\s*(것|듯|가능성이 높)"
)
_SENTENCE = re.compile(r"(?<=[.!?。다요])\s+|\n+")


# --------------------------------------------------------------------------
# the evidence pack
# --------------------------------------------------------------------------
def _f(v: float | None, digits: int) -> str:
    return "-" if v is None else f"{v:,.{digits}f}"


def _kst(t: datetime) -> str:
    return t.astimezone(KST).strftime("%Y-%m-%d %H:%M")


def hypothetical_state(snapshot: Mapping[str, Any], symbol: str, plan: Mapping[str, Any], broker_price: float, day_range: float | None) -> dict[str, Any]:
    """The light as it would read right after the plan's order is filled at ``broker_price``."""

    from .my_baskets import live_state

    pos = [p for p in snapshot.get("positions", []) if p.get("symbol") == symbol]
    cs = (pos[0].get("contract_size") if pos else None) or (100.0 if symbol == "GC=F" else 1.0)
    extra = {"symbol": symbol, "side": plan["side"], "volume": float(plan.get("lots") or 0.01), "price_open": float(broker_price),
             "time": int(time.time()), "position_id": 10 ** 15, "profit": 0.0, "swap": 0.0, "contract_size": cs}
    return live_state({**snapshot, "positions": list(snapshot.get("positions", [])) + [extra]}, symbol, day_range)


def build_pack(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """Plain code: every number a model may quote. ``ctx`` is what ``gather`` collects."""

    p = _Pack()
    prec = 1 if ctx["symbol"] == "GC=F" else 2
    fmt = lambda v: _f(v, prec)  # noqa: E731
    bars = ctx["bars"]                       # [label, o, h, l, c, epoch, vol]
    plan = ctx["plan"]
    price = ctx["price"]
    live = ctx.get("live")
    source = ctx.get("price_source") or ("mt5" if live and live.get("fresh", True) else "converted" if live else "futures")
    shift = ((live or {}).get("basis") or 0.0) if source in ("mt5", "converted") else 0.0
    lvl = lambda v: fmt(None if v is None else float(v) - shift)  # noqa: E731  a chart (futures) level in MT5 prices
    broker = (live or {}).get("broker_symbol") or "MT5"
    p.add("when", f"{ctx['symbol_name']} · {ctx['interval']} 화면 · 기준 시각 {_kst(ctx['now'])} KST")
    if source == "mt5":
        p.add("price", f"현재가 {fmt(price)} (MT5 {broker} 실시간). 이 묶음의 모든 가격은 MT5 가격이다. 차트의 선물 가격은 MT5보다 {shift:+.{prec}f} 높다(최근 {live['n']}분의 차이 중앙값)")
    elif source == "converted":
        p.add("price", f"현재가 약 {fmt(price)} (MT5 가격으로 환산한 선물 시세, 약 {ctx.get('delay_minutes') or 0}분 지연). 이 묶음의 모든 가격은 MT5 가격이다. 선물은 MT5보다 {shift:+.{prec}f} 높다")
    else:
        p.add("price", (f"현재가 {fmt(price)} (선물 시세, 약 {ctx.get('delay_minutes') or 0}분 지연). MT5 가격을 읽지 못해 이 묶음의 가격은 선물 가격이다. "
                        "트레이더의 계획 가격은 MT5 가격이라 선물과 직접 비교하면 안 된다"))
    if len(bars) >= 2:
        last = bars[-1][5]
        day = [b for b in bars if b[5] > last - 86400] if ctx["interval"] not in ("1d", "1wk", "1mo") else bars[-20:]
        hi, lo = max(b[2] for b in day), min(b[3] for b in day)
        label = "24시간" if ctx["interval"] not in ("1d", "1wk", "1mo") else "최근 20봉"
        p.add("range", f"{label} 고가 {lvl(hi)} · 저가 {lvl(lo)} · 폭 {fmt(hi - lo)}")
        recent = bars[-20:]
        avg = statistics.fmean(b[2] - b[3] for b in recent)
        p.add("bar_range", f"이 화면 봉의 평균 폭(최근 {len(recent)}봉) {fmt(avg)}")
    else:
        avg = None
    forming = sorted(ctx.get("forming") or [], key=lambda f: abs(f.get("distance") or 0))[:3]
    for i, f in enumerate(forming):
        way = "상승" if f.get("direction") == "bullish" else "하락"
        if f.get("samples"):
            rec = (f"과거 기록: 표본 {f['samples']}건, 적중 {f['win_rate'] * 100:.1f}%, 기준 대비 {f['edge_win_rate'] * 100:+.1f}%p, 판정 '{f.get('confidence') or '-'}'")
        else:
            rec = "과거 측정 없음(표본 0)"
        p.add(f"forming{i}", f"형성 중 패턴(아직 확인 전): {f.get('label')}({way} 쪽), 확인 가격 {lvl(f.get('trigger'))}, {rec}")
    if not forming:
        p.add("forming0", "형성 중 패턴: 없음")
    for i, h in enumerate((ctx.get("hits") or [])[-2:]):
        way = "상승" if h.get("direction") == "bullish" else "하락"
        rec = f"표본 {h['samples']}건, 적중 {h['win_rate'] * 100:.1f}%, 판정 '{h.get('confidence') or '-'}'" if h.get("samples") else "과거 측정 없음"
        p.add(f"hit{i}", f"최근 완성 패턴: {h.get('label')}({way} 쪽), {h.get('time_label')} KST, {rec}")
    from .sessions import current_session

    s = current_session(ctx.get("sessions") or [], len(bars) - 1)
    if s:
        p.add("session", f"{'지금 세션' if s['live'] else '직전 세션'}({s.get('label')}) 고가 {lvl(s.get('high'))} · 저가 {lvl(s.get('low'))}")
    p.add("research", "연구 기록: 10년 기록에서 단일 패턴도 닮은 차트도 비용을 빼면 일관된 방향 우위가 없었다")

    # the account: broker prices already
    acct = ctx.get("account") or {}
    if acct.get("positions"):
        mine = [x for x in ctx["snapshot"].get("positions", []) if x.get("symbol") == ctx["symbol"]]
        lots = sum(x["volume"] for x in mine)
        avg_in = sum(x["price_open"] * x["volume"] for x in mine) / lots if lots else None
        sides = sorted({SIDE_KO[x["side"]] for x in mine})
        p.add("account", (f"내 계좌 지금: {'·'.join(sides)} {len(mine)}건 합계 {lots:.2f}랏, 평균 진입가 {fmt(avg_in)}(MT5), "
                          f"평가손익 {acct.get('open_profit', 0):+,.2f}달러, 손실 방향 추가 {acct.get('adds_against', 0)}회"))
    else:
        p.add("account", "내 계좌 지금: 이 종목 포지션 없음")
    reasons = ", ".join(acct.get("reasons") or []) or "해당 규칙 없음"
    p.add("light", f"내 패턴 신호등 지금: {LEVEL_KO.get(acct.get('level_name'), '회색')} (사유: {reasons})")
    if acct.get("buffer_days") is not None:
        p.add("buffer", f"계좌 여유 지금: 일평균 변동폭의 {acct['buffer_days']:.2f}일치")
    if ctx.get("stopout_minutes") is not None:
        p.add("stopout", f"마지막 강제청산: {ctx['stopout_minutes']}분 전")

    # the plan
    side = SIDE_KO.get(plan["side"], plan["side"])
    stop = plan.get("stop")
    note = (plan.get("note") or "").strip()[:200]
    p.add("plan", f"계획: {side} {float(plan.get('lots') or 0.01):.2f}랏, 가격 {fmt(plan.get('price') or price)}, 손절 {fmt(stop) if stop else '미정'}"
                  + (f", 이유: {note}" if note else ""))
    entry = float(plan.get("price") or price)
    if plan.get("price") and avg and abs(entry - price) > 3 * avg:
        p.add("entry_gap", f"계획 가격은 현재가에서 {fmt(abs(entry - price))} 떨어져 있다(평균 봉 폭의 {abs(entry - price) / avg:.1f}배). 지금 체결이 아니라 그 가격까지 기다리는 계획인지 확인할 것")
    if stop:
        dist = abs(entry - float(stop))
        wrong = (plan["side"] == "long" and stop >= entry) or (plan["side"] == "short" and stop <= entry)
        line = f"계획 손절까지 거리 {fmt(dist)}"
        if avg:
            line += f", 이 화면 평균 봉 폭의 {dist / avg:.1f}배"
        if wrong:
            line += " (손절이 진입가의 반대쪽이 아님: 계획을 다시 확인할 것)"
        p.add("stop", line)
    after = ctx.get("after") or {}
    if after:
        why = ", ".join(after.get("reasons") or []) or "해당 규칙 없음"
        p.add("after", (f"이 계획대로 들어가면: 손실 방향 추가 {after.get('adds_against', 0)}회, 열린 랏 첫 진입의 {after.get('lots_x') or 1:g}배, "
                        f"양방향 {'예' if after.get('both_sides') else '아니오'}"
                        + (f", 계좌 여유 {after['buffer_days']:.2f}일치" if after.get("buffer_days") is not None else "")
                        + f" → 신호등 {LEVEL_KO.get(after.get('level_name'), '회색')} (사유: {why})"))
    review = ctx.get("review") or {}
    whose = "다른 계좌(XM) 기록" if ctx.get("review_is_other_account") else "이 계좌 기록"
    for rule in review.get("rules") or []:
        test = PATTERN_RULES.get(rule.get("rule"))
        if not test or not test(after or acct):
            continue
        share = rule.get("stopout_share")
        p.add(f"rule:{rule['rule']}", (f"내 과거 기록({whose}) '{rule['rule']}' 상태에 도달한 바구니 {rule.get('reached')}개 중 강제청산 {rule.get('stopout')}개"
                                       + (f"({share * 100:.0f}%)" if share is not None else "")
                                       + (f", 그 상태에서 계속 보유한 결과 vs 그때 정리: 중앙값 {rule['continue_vs_close_median']:+,.0f}달러, 합계 {rule['continue_vs_close_sum']:+,.0f}달러"
                                          if rule.get("continue_vs_close_median") is not None and rule.get("continue_vs_close_sum") is not None else "")))
    return {"items": p.items, "keys": p.by_key, "symbol": ctx["symbol"], "date": ""}


# --------------------------------------------------------------------------
# collecting what the pack needs (runs on the operator's machine)
# --------------------------------------------------------------------------
BASIS_MAX_AGE_SECONDS = 6 * 3600   # the futures-minus-broker gap drifts slowly; an older MT5 row still measures it


def live_basis(repo: Any, symbol: str, *, now: datetime | None = None) -> dict[str, Any] | None:
    """The gap between the futures (the chart) and the MT5 broker price, as the median over the minutes
    both feeds have. ``fresh`` says whether the MT5 quote itself is live; a stale row still gives the gap."""

    from .data import fetch_bars
    from .mt5_live import LIVE_KEY, live_view

    now = now or datetime.now(timezone.utc)
    row = repo.goldlab_account_get(LIVE_KEY)
    item = ((row or {}).get("symbols") or {}).get(symbol)
    if not item or not item.get("m1"):
        return None
    try:
        age = (now - datetime.fromisoformat(str(row.get("read_at")))).total_seconds()
    except ValueError:
        return None
    if age > BASIS_MAX_AGE_SECONDS:
        return None
    try:
        # a one-day request comes back empty at some hours; two days always covers the last 40 minutes
        fut = {int(b.timestamp.timestamp()): b.close for b in fetch_bars(symbol, interval="1m", days=2).bars[:-1]}
    except Exception:
        return None
    gaps = [fut[m[0]] - m[4] for m in item["m1"][:-1] if m[0] in fut]
    if len(gaps) < 5:
        return None
    basis = statistics.median(gaps)
    mid = (float(item["bid"]) + float(item["ask"])) / 2
    if abs(basis) > mid * 0.03:
        return None
    fresh = bool(live_view(row, symbol, now=now).get("fresh"))
    return {"basis": basis, "n": len(gaps), "broker_mid": mid, "fresh": fresh, "age_minutes": round(age / 60),
            "broker_symbol": item.get("broker_symbol")}


def gather(repo: Any, request: Mapping[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    from tradingagents.site.gold_page import GOLD_SYMBOLS, build_gold_frame

    from .my_baskets import pattern_panel

    now = now or datetime.now(timezone.utc)
    symbol, interval = request["symbol"], request.get("interval") or "15m"
    frame = build_gold_frame(repo=repo, symbol=symbol, interval=interval, bars=300)
    live = live_basis(repo, symbol, now=now)
    # The trader writes plans in MT5 (broker) prices, so the whole pack is in MT5 prices:
    # chart levels come down by the measured gap. No gap, no conversion, and the pack says so.
    if live and live["fresh"]:
        price, source = live["broker_mid"], "mt5"
    elif live:
        price, source = frame["last_price"] - live["basis"], "converted"
    else:
        price, source = frame["last_price"], "futures"
    panel = pattern_panel(repo, symbol, now=now)
    snapshot = panel.get("_snapshot") or {}
    acct = panel.get("live") or {}
    plan = dict(request.get("plan") or {})
    entry = float(plan.get("price") or price)
    after = hypothetical_state(snapshot, symbol, plan, entry, panel.get("_day_range")) if snapshot else {}
    stop_min = None
    if acct.get("last_stopout_at"):
        try:
            stop_min = max(0, int((now - datetime.fromisoformat(str(acct["last_stopout_at"]).replace("Z", "+00:00"))).total_seconds() // 60))
        except ValueError:
            stop_min = None
    name = next((s["name"] for s in GOLD_SYMBOLS if s["key"] == symbol), symbol)
    return {
        "symbol": symbol, "symbol_name": name, "interval": interval, "now": now, "bars": frame["bars"], "price": price, "live": live,
        "price_source": source,
        "delay_minutes": round((frame.get("delay_seconds") or 0) / 60), "forming": frame.get("forming"), "hits": frame.get("hits"),
        "sessions": frame.get("session_rows"), "account": acct, "snapshot": snapshot, "after": after, "plan": plan,
        "stopout_minutes": stop_min, "review": panel.get("review"), "review_is_other_account": panel.get("review_is_other_account"),
    }


# --------------------------------------------------------------------------
# models
# --------------------------------------------------------------------------
def _chat(provider: str, model: str) -> Callable[[str, str], LLMReply]:
    def call(system: str, user: str) -> LLMReply:
        if provider == "anthropic":
            import anthropic

            r = anthropic.Anthropic(timeout=300, max_retries=1).messages.create(
                model=model, max_tokens=16000, system=system, output_config={"effort": "high"},
                messages=[{"role": "user", "content": user}])
            return LLMReply("".join(b.text for b in r.content if b.type == "text"), r.usage.input_tokens, r.usage.output_tokens)
        if provider == "openai":
            import openai

            r = openai.OpenAI(timeout=300, max_retries=1).responses.create(model=model, instructions=system, input=user, reasoning={"effort": "medium"})
            return LLMReply(r.output_text, r.usage.input_tokens, r.usage.output_tokens)
        if provider == "google":
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
            r = client.models.generate_content(model=model, contents=user, config=types.GenerateContentConfig(system_instruction=system))
            m = r.usage_metadata
            return LLMReply(r.text or "", m.prompt_token_count or 0, (m.candidates_token_count or 0) + (getattr(m, "thoughts_token_count", 0) or 0))
        raise ValueError(f"unknown provider {provider}")

    return call


def participants() -> dict[str, Participant]:
    out = {}
    for role, env, default in (("analyst", "GOLDLAB_OPINION_ANALYST", DEFAULT_ANALYST), ("critic", "GOLDLAB_OPINION_CRITIC", DEFAULT_CRITIC),
                               ("verifier", "GOLDLAB_OPINION_VERIFIER", DEFAULT_VERIFIER)):
        provider, _, model = (os.getenv(env) or default).partition(":")
        out[role] = Participant(role, provider, model, _chat(provider, model))
    return out


def daily_cap() -> float:
    try:
        return float(os.getenv("GOLDLAB_OPINION_MAX_USD", str(DAILY_CAP_USD)))
    except ValueError:
        return DAILY_CAP_USD


def day_start(now: datetime | None = None) -> datetime:
    """Midnight KST of today, in UTC: the budget resets then."""

    local = (now or datetime.now(timezone.utc)).astimezone(KST)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


# --------------------------------------------------------------------------
# prompts (Korean)
# --------------------------------------------------------------------------
SYSTEM = """당신은 금·나스닥 선물 트레이더 본인이 곧 실행하려는 '계획'을 점검하는 팀의 일원입니다. 이 점검은 결정을 대신하지 않고, 계획이 증거와 맞는지와 트레이더 자신의 과거 손실 패턴에 걸리는지를 보여 주는 도구입니다.

반드시 지킬 것
1. 숫자는 '증거 팩'에 적힌 것만 그대로 씁니다. 새로 계산하거나 지어내지 않습니다. 나중에 코드가 모든 숫자를 팩과 대조해, 팩에 없는 숫자가 든 문장을 지웁니다.
2. 모든 문장에 근거 번호를 evidence 배열로 답니다 (예: ["E3","E7"]).
3. 매수·매도·진입·청산하라는 지시, '하는 게 좋다/낫다/유리하다' 같은 권유, 가격이 오르거나 내릴 것이라는 예측은 쓰지 않습니다. 계획 자체를 설명할 때는 '계획'이라고 부릅니다.
4. 이 연구소의 10년 기록에서 단일 패턴은 비용 뒤 일관된 방향 우위가 없었습니다. 표본이 작거나 확인 전인 패턴, 보정을 통과하지 못한 기록을 근거로 과대 해석하지 않습니다.
5. 트레이더의 계획에 맞장구치지 않습니다. 증거가 계획을 받치면 받친다고, 아니면 아니라고 씁니다. '이 계획대로 들어가면' 항목과 '내 과거 기록' 항목이 있으면 반드시 다룹니다.
6. 가격은 트레이더가 보는 MT5 가격으로 씁니다. 증거 팩이 이미 MT5 가격으로 바꿔 두었습니다(팩이 선물 가격이라고 밝힌 경우만 예외).
7. 출력은 JSON 객체 하나뿐입니다.

글쓰기 (트레이더가 차트를 보다가 10초 안에 읽는 글입니다)
- 해요체로 통일합니다. 한 항목은 한 문장, 60자 안쪽으로 씁니다.
- 추상어 대신 가격·거리·횟수 같은 구체 숫자로 말합니다. "우위가 불분명하다"보다 "박스 하단 이탈 확인 가격(팩의 숫자)에는 아직 닿지 않았어요"처럼 씁니다.
- 쓰지 않을 말: "~라는 점", "~것입니다", "~에 대해", "~를 통해", "~에 있어", "주목할 만하다", "중요하다", "시사한다", "~로 보입니다"의 반복, 문장 첫머리의 "다만/또한/따라서" 반복.
- 같은 내용을 섹션마다 되풀이하지 않습니다. "증거 팩", "팩", "E번호" 같은 내부 용어는 본문에 쓰지 않습니다(근거 번호는 evidence 배열에만).
- 10년 연구 결론("단일 패턴은 비용 뒤 우위가 없었다")은 전체에서 한 번만, 필요할 때만 씁니다."""

ANALYST_DRAFT = """아래 증거 팩만 근거로 트레이더의 계획을 점검하세요.

섹션 (각 섹션은 문장 객체의 배열, 문장 객체는 {{"text": "...", "evidence": ["E1"]}}):
- summary: 한두 문장 요약
- for: 계획을 받치는 근거 (없으면 빈 배열)
- against: 계획에 반하는 근거
- invalidation: 이 생각이 틀렸다고 볼 가격이나 조건 (팩의 숫자만)
- my_pattern_warning: 내 계좌·내 과거 패턴 관련 경고 (없으면 빈 배열)

출력 형식: {{"summary": [...], "for": [...], "against": [...], "invalidation": [...], "my_pattern_warning": [...]}}

{pack}"""

CRITIC = """당신은 비판자입니다. 아래 초안은 트레이더의 계획을 점검한 글입니다. 증거 팩과 대조해 계획과 초안의 가장 약한 지점을 공격하세요. 칭찬은 필요 없습니다. 가장 중요한 문제를 먼저, 최대 5개.
출력 형식: {{"issues": [{{"severity": "high|mid|low", "text": "문제", "evidence": ["E번호"]}}]}}

[초안]
{draft}

{pack}"""

VERIFIER = """당신은 검증자입니다. 아래 초안과 비판의 모든 문장을 증거 팩과 한 줄씩 대조하세요. 찾을 것: (number) 팩과 다른 숫자, (claim) 팩이 말하지 않은 주장, (citation) 근거 번호가 틀린 것, (advice) 매수·매도 권유나 가격 예측, (omission) 팩에 있는 중요한 경고가 빠진 것. 문제가 없으면 빈 배열을 내고, 문제를 지어내지 마세요.
출력 형식: {{"issues": [{{"source": "draft|critique", "type": "number|claim|citation|advice|omission", "text": "문제 문장 또는 빠진 내용", "detail": "무엇이 틀렸는지"}}], "overall": "한 줄 평"}}

[초안]
{draft}

[비판]
{critique}

{pack}"""

ANALYST_FINAL = """초안, 비판, 검증 결과를 반영해 최종 점검을 쓰세요. 검증이 틀렸다고 한 문장은 고치거나 지우고, 빠졌다고 한 경고는 넣으세요. 반영하지 않은 가장 강한 비판 하나는 dissent에 남깁니다.

트레이더는 차트를 보면서 이 글을 읽습니다. 짧고 구체적으로, 가장 중요한 것부터 씁니다. 섹션별 최대 개수를 넘기지 마세요.
- headline (1개): 이 계획을 한 문장으로 정리. 증거가 계획을 받치는지, 약한지, 어긋나는지가 드러나게.
- checks (최대 3개): 들어가기 전에 꼭 볼 점. 가격·거리·횟수를 넣어서.
- my_pattern_warning (최대 2개): 내 계좌·내 과거 패턴에서 걸리는 것. 없으면 빈 배열.
- invalidation (최대 2개): 이 계획의 이유가 틀렸다고 볼 가격이나 조건.
- for (최대 3개), against (최대 3개): 자세히 보기에 접어 둘 근거.
- dissent (최대 1개): 반영하지 않은 가장 강한 비판.

출력 형식: {{"headline": [...], "checks": [...], "my_pattern_warning": [...], "invalidation": [...], "for": [...], "against": [...], "dissent": [...]}}

[초안]
{draft}

[비판]
{critique}

[검증]
{verification}

{pack}"""


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def guard(sections: Mapping[str, list[dict[str, Any]]], allowed: Sequence[float]) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Drop sentences with a number not in the pack, and sentences that instruct a trade or forecast a price."""

    out: dict[str, list[dict[str, Any]]] = {}
    removed: list[dict[str, Any]] = []
    for key, items in sections.items():
        out[key] = []
        for item in items:
            kept = []
            for sentence in (s.strip() for s in _SENTENCE.split(item["text"]) if s.strip()):
                bad = [t for t, v, d in extract_numbers(sentence) if not number_allowed(v, d, allowed)]
                if bad:
                    removed.append({"section": key, "text": sentence, "reason": "증거 팩에 없는 숫자", "numbers": bad})
                elif _ADVICE.search(sentence):
                    removed.append({"section": key, "text": sentence, "reason": "거래 지시나 가격 예측으로 읽힘", "numbers": []})
                else:
                    kept.append(sentence)
            if kept:
                out[key].append({**item, "text": " ".join(kept)})
    return out, removed


def run(pack: Mapping[str, Any], people: Mapping[str, Participant], budget: Budget, progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    ids, text = pack_ids(pack), pack_text(pack)
    turns, degraded, dropped = [], [], []
    step = progress or (lambda _s: None)
    timed = _turn

    def _turn_timed(*args, **kwargs):
        started = time.monotonic()
        out = timed(*args, **kwargs)
        out["seconds"] = round(time.monotonic() - started, 1)
        return out

    def statements(output: Mapping[str, Any], keys: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
        sections = {}
        for key in keys:
            kept, gone = clean_statements(output.get(key), ids, need_evidence=key != "dissent")
            sections[key] = kept
            dropped.extend({**g, "section": key} for g in gone)
        return sections

    step("analyst_draft")
    draft_turn = _turn_timed("analyst_draft", people["analyst"], SYSTEM, ANALYST_DRAFT.format(pack=text), budget, parse_retries=1)
    turns.append(draft_turn)
    if not draft_turn["ok"]:
        return {"ok": False, "turns": turns, "degraded": ["분석 초안 실패: " + str(draft_turn.get("error") or "")], "sections": {}, "problems": [], "dropped": dropped}
    draft = statements(draft_turn["output"], SECTIONS)

    step("critic")
    critic_turn = _turn_timed("critic", people["critic"], SYSTEM, CRITIC.format(pack=text, draft=_compact(draft)), budget)
    turns.append(critic_turn)
    critique = []
    if critic_turn["ok"]:
        raw = [{"text": f"[{c.get('severity', '')}] {c.get('text', '')}", "evidence": c.get("evidence")} for c in critic_turn["output"].get("issues") or [] if isinstance(c, Mapping)]
        critique, _gone = clean_statements(raw, ids, need_evidence=False)
    else:
        degraded.append("비판 생략")

    step("verifier")
    verify_turn = _turn_timed("verifier", people["verifier"], SYSTEM, VERIFIER.format(pack=text, draft=_compact(draft), critique=_compact(critique)), budget)
    turns.append(verify_turn)
    problems = []
    if verify_turn["ok"]:
        for item in verify_turn["output"].get("issues") or []:
            if isinstance(item, Mapping) and item.get("text"):
                problems.append({k: str(item.get(k) or "") for k in ("source", "type", "text", "detail")})
    else:
        degraded.append("검증 생략")

    step("analyst_final")
    final_turn = _turn_timed("analyst_final", people["analyst"], SYSTEM, ANALYST_FINAL.format(
        pack=text, draft=_compact(draft), critique=_compact(critique),
        verification=_compact({"issues": problems, "overall": (verify_turn.get("output") or {}).get("overall") if verify_turn["ok"] else "검증 생략"})),
        budget, parse_retries=1)
    turns.append(final_turn)
    if final_turn["ok"]:
        sections = statements(final_turn["output"], FINAL_SECTIONS)
        sections = {k: v[:FINAL_CAPS.get(k, 3)] for k, v in sections.items()}
    else:
        degraded.append("최종 정리 실패: 초안을 사용")
        sections = {**draft, "dissent": critique[:1]}
    sections, removed = guard(sections, pack_numbers(pack))
    return {"ok": True, "turns": turns, "degraded": degraded, "sections": sections, "critique": critique[:5], "problems": problems,
            "dropped": dropped, "removed": removed}


def answer(repo: Any, row: Mapping[str, Any], *, people: Mapping[str, Participant] | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Build the pack, run the review, return (result, cost). Never raises for a model failure."""

    now = now or datetime.now(timezone.utc)
    people = people or participants()
    spent = repo.goldlab_opinion_spent(day_start(now))
    budget = Budget(daily_cap(), spent)
    ctx = gather(repo, {**row["request_json"], "symbol": row["symbol"]}, now=now)
    pack = build_pack(ctx)

    def progress(stage: str) -> None:
        repo.goldlab_opinion_save(row["opinion_id"], result_json={"stage": stage})
        repo.goldlab_account_save(WORKER_KEY, {"read_at": datetime.now(timezone.utc).isoformat()})

    out = run(pack, people, budget, progress)
    cost = round(sum(t["usage"]["cost_usd"] for t in out["turns"]), 6)
    result = {
        **out,
        "pack": pack["items"],
        "price": ctx["price"],
        "price_source": ctx.get("price_source") or ("mt5" if ctx.get("live") else "futures"),
        "basis": (ctx.get("live") or {}).get("basis"),
        # the warning box takes its colour from these, not from the models' wording
        "levels": {"now": (ctx.get("account") or {}).get("level_name") or "grey", "after": (ctx.get("after") or {}).get("level_name") or "grey",
                   "stopout_minutes": ctx.get("stopout_minutes")},
        "models": {k: v.name for k, v in people.items()},
        "turns": [{k: t.get(k) for k in ("turn", "label", "model", "ok", "error", "usage", "seconds")} for t in out["turns"]],
        "spent_today": round(budget.spent, 4),
        "cap": budget.max_usd,
        "generated_at": now.isoformat(),
        "footer": FOOTER,
    }
    return {"result": result, "cost": cost}


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def work_once(repo: Any, *, now: datetime | None = None, people: Mapping[str, Participant] | None = None) -> int:
    """Answer every queued request; drop the ones older than EXPIRE_MINUTES. Returns how many were answered."""

    now = now or datetime.now(timezone.utc)
    done = 0
    for row in repo.goldlab_opinion_list(status="queued", limit=5):
        created = row["created_at"] if row["created_at"].tzinfo else row["created_at"].replace(tzinfo=timezone.utc)
        if now - created > timedelta(minutes=EXPIRE_MINUTES):
            repo.goldlab_opinion_save(row["opinion_id"], status="expired", result_json={"error": f"{EXPIRE_MINUTES}분 안에 처리하지 못해 취소했습니다"})
            continue
        if not repo.goldlab_opinion_claim(row["opinion_id"]):
            continue
        try:
            out = answer(repo, row, people=people)
            status = "done" if out["result"].get("ok") else "error"
            repo.goldlab_opinion_save(row["opinion_id"], status=status, result_json=out["result"], cost_usd=out["cost"])
        except Exception as exc:  # recorded on the row; the loop goes on
            repo.goldlab_opinion_save(row["opinion_id"], status="error", result_json={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})
        done += 1
    return done


def serve(repo: Any, *, every: float = 4.0, heartbeat: str | None = None) -> None:
    """Forever: answer queued requests, and tell the page this machine is listening."""

    last_beat = 0.0
    while True:
        started = time.monotonic()
        try:
            if started - last_beat > 30:
                repo.goldlab_account_save(WORKER_KEY, {"read_at": datetime.now(timezone.utc).isoformat()})
                last_beat = started
            work_once(repo)
            if heartbeat:
                with open(heartbeat, "w", encoding="ascii") as fh:
                    fh.write(datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            print(f"{datetime.now().isoformat(timespec='seconds')} 실패: {exc.__class__.__name__}: {exc}", flush=True)
            time.sleep(10)
        time.sleep(max(0.5, every - (time.monotonic() - started)))
