"""AI demo trader: the model picks its own entries on a demo account, then reviews every closed trade.

Approved by the operator on 2026-12-21 ("만들어도 된다") for a DEMO account only. Profit is
not the goal yet; the goal is a journal of decisions with reasons, results and reviews that
the model learns from.

The loop, once per closed five-minute bar of gold:

1. **Candidates (code).** Plain code computes the state (trend, RSI, ATR, range position,
   session) and fires a trigger only at moments worth a question: a two-hour breakout, an
   RSI extreme, an EMA cross, a trend pullback, a large bar. No trigger, no model call.
2. **Decision (fast model).** One cheap call gets the state, the trigger, the rulebook the
   model wrote for itself and its own record by setup (computed by code). It answers long,
   short or wait, with a stop, a target and the reason in Korean.
3. **Safety gate (code).** Every order re-checks that the attached terminal is the demo
   terminal and that MT5 reports a demo account; stop and target are required and on the
   right side, within distance bounds; the size is fixed (0.01 lot, hard cap 0.05); one
   position at a time; trades and losses per day are capped. A failed check means no order.
4. **Review (strong model).** When the stop or target is hit, code measures the result
   (dollars, R, minutes held, best and worst excursion) and the model writes why it entered,
   why it won or lost and one lesson. Numbers come from code, never from the model.
5. **Rulebook (strong model).** Every few reviews the model rewrites its rulebook (at most
   ten rules) from the lessons and the code's record by setup. The next decisions read it.

**Logic v2 (operator approved 2026-12-26).** The review of 46 trades found no edge in the triggers
and none in the model's picks. Since then: only signals that agree with the H1 trend are asked
about, code sets the bracket (3 / 4.5 ATR) and closes after eight hours, the model only says
enter or wait, the rulebook and the study are frozen, and a no-AI control that takes every such
signal is scored beside it (``demo_knowledge.control_run``). Trades opened before v2 carry no
``logic`` field and keep their own stop and target.

Nothing here talks to the real-account terminal: the demo terminal is attached by path
(``mt5_terminal.demo_path``) and the gate checks the terminal path, the trade mode and the
server name before every order. Money spent on models is capped per KST day.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .mt5_terminal import demo_path

KST = timezone(timedelta(hours=9))
REPO = Path(__file__).resolve().parent.parent
MAGIC = 20261221
SYMBOL = os.getenv("GOLDLAB_DEMO_SYMBOL") or "XAUUSD"
# one engine process per symbol (the supervisor loop starts them); each keeps its own trades
# and wiki under its own data dir, and all of them share one cost ledger and so one daily cap
INSTRUMENTS = {
    "XAUUSD": {"name": "금(XAUUSD)", "spread": 0.30},
    # 0.01 lot of NAS100 risks ~$0.5-0.9 per R; 0.10 puts it at gold's 0.01-lot level (~$5-9, user 12-22)
    "NAS100": {"name": "나스닥100 지수 CFD(NAS100)", "spread": 0.90, "lots": 0.10, "max_lots": 0.10},
    "BTCUSD": {"name": "비트코인 CFD(BTCUSD)", "spread": 11.3},
}


def instrument_name(symbol: str | None = None) -> str:
    s = symbol or SYMBOL
    return (INSTRUMENTS.get(s) or {}).get("name") or s


def typical_spread(symbol: str | None = None) -> float:
    """The spread the market study and shadow scoring charge, in price units."""

    try:
        return float(os.environ["GOLDLAB_DEMO_SPREAD"])
    except (KeyError, ValueError):
        return float((INSTRUMENTS.get(symbol or SYMBOL) or {}).get("spread") or 0.30)
LOTS_HARD_MAX = 0.05
MAX_TRADES_PER_DAY = 12
MAX_LOSSES_PER_DAY = 6
ASK_COOLDOWN_MINUTES = 15
MAX_ASKS_PER_DAY = 60
RULEBOOK_EVERY = 5
SHADOW_CURATE_MIN = 10        # new shadow-scored events that justify a rewrite without new reviews
SHADOW_CURATE_HOURS = 12
DEFAULT_CAP_USD = 2.0
DEFAULT_DECIDER = "google:gemini-4-hydrogen"
DEFAULT_REVIEWER = "anthropic:claude-opus-5-6"
MAX_RULES = 10
LOGIC = "v2"
KNOWLEDGE_FROZEN = True       # v2 evaluation: no rulebook/wiki rewrite, no new study, until the verdict


class Refused(RuntimeError):
    """The safety gate said no. The engine logs it and places nothing."""


def data_dir() -> Path:
    d = Path(os.getenv("GOLDLAB_DEMO_DIR") or (REPO / "logs" / "demo-trader"))
    (d / "trades").mkdir(parents=True, exist_ok=True)
    return d


def lots(symbol: str | None = None) -> float:
    """Order size: env GOLDLAB_DEMO_LOTS, else the instrument's own size, else 0.01; never above
    LOTS_HARD_MAX."""
    default = (INSTRUMENTS.get(symbol or SYMBOL) or {}).get("lots", 0.01)
    try:
        v = float(os.getenv("GOLDLAB_DEMO_LOTS", str(default)))
    except ValueError:
        v = 0.01
    cap = (INSTRUMENTS.get(symbol or SYMBOL) or {}).get("max_lots", LOTS_HARD_MAX)
    return round(min(max(v, 0.01), cap), 2)


def cap_usd() -> float:
    try:
        return float(os.getenv("GOLDLAB_DEMO_MAX_USD", str(DEFAULT_CAP_USD)))
    except ValueError:
        return DEFAULT_CAP_USD


def kst_day(at: datetime | None = None) -> str:
    return (at or datetime.now(timezone.utc)).astimezone(KST).strftime("%Y-%m-%d")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# indicators and state (pure)
# --------------------------------------------------------------------------
def ema(values: Sequence[float], n: int) -> list[float]:
    a, out = 2 / (n + 1), []
    for i, v in enumerate(values):
        out.append(v if i == 0 else a * v + (1 - a) * out[-1])
    return out


def rsi(closes: Sequence[float], n: int = 14) -> float:
    d = [closes[i] - closes[i - 1] for i in range(len(closes) - n, len(closes))]
    up = sum(x for x in d if x > 0) / n
    dn = -sum(x for x in d if x < 0) / n
    return 100.0 if dn == 0 else 100 - 100 / (1 + up / dn)


def atr(bars: Sequence[Mapping[str, float]], n: int = 14) -> float:
    trs = []
    for i in range(len(bars) - n, len(bars)):
        b, p = bars[i], bars[i - 1]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])))
    return sum(trs) / n


def session_name(hour_utc: int) -> str:
    if hour_utc < 7:
        return "아시아장"
    if hour_utc < 13:
        return "유럽장"
    if hour_utc < 21:
        return "미국장"
    return "미국장 마감 뒤"


def features(m5: Sequence[Mapping[str, float]], h1: Sequence[Mapping[str, float]], *, bid: float, ask: float, digits: int = 2) -> dict[str, Any]:
    """The state the model sees, from closed bars only. ``m5`` needs at least 300 bars, ``h1`` at least 60."""

    c = [b["c"] for b in m5]
    e20, e50 = ema(c[-200:], 20), ema(c[-200:], 50)
    day = m5[-288:]
    hi24, lo24 = max(b["h"] for b in day), min(b["l"] for b in day)
    prior = m5[-25:-1]
    hc = [b["c"] for b in h1]
    h20, h50 = ema(hc, 20), ema(hc, 50)
    r = lambda v: round(v, digits)  # noqa: E731
    last_t = int(m5[-1]["t"])
    return {
        "symbol": SYMBOL,
        "bar_time_utc": datetime.fromtimestamp(last_t, timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "session": session_name(datetime.fromtimestamp(last_t, timezone.utc).hour),
        "bid": r(bid), "ask": r(ask), "spread": r(ask - bid),
        "close": r(c[-1]),
        "change_1h_pct": round((c[-1] / c[-13] - 1) * 100, 3),
        "change_4h_pct": round((c[-1] / c[-49] - 1) * 100, 3),
        "rsi14_m5": round(rsi(c), 1),
        "ema20_m5": r(e20[-1]), "ema50_m5": r(e50[-1]),
        "ema20_slope_30m": r(e20[-1] - e20[-7]),
        "atr14_m5": r(atr(m5)),
        "high_2h": r(max(b["h"] for b in prior)), "low_2h": r(min(b["l"] for b in prior)),
        "high_24h": r(hi24), "low_24h": r(lo24),
        "pos_in_24h_range_pct": round((c[-1] - lo24) / (hi24 - lo24) * 100) if hi24 > lo24 else 50,
        "h1_trend": "상승" if h20[-1] > h50[-1] else "하락",
        "change_24h_pct": round((hc[-1] / hc[-25] - 1) * 100, 3) if len(hc) >= 25 else None,
        "last_12_m5_ohlc": [[r(b["o"]), r(b["h"]), r(b["l"]), r(b["c"])] for b in m5[-12:]],
        "last_12_h1_close": [r(v) for v in hc[-12:]],
    }


def triggers(m5: Sequence[Mapping[str, float]]) -> list[str]:
    """Moments worth asking about, on the last closed bar. Empty list = no model call.

    The same function the market study replays over history (``demo_knowledge.triggers_at``),
    so live triggers and studied triggers are the same thing."""

    from .demo_knowledge import series, triggers_at

    return triggers_at(m5, series(m5), len(m5) - 1)


@dataclass
class Plan:
    side: str          # long | short
    entry: float
    stop: float
    target: float
    risk: float        # price distance entry -> stop
    reward: float


def check_plan(answer: Mapping[str, Any], *, bid: float, ask: float, atr_m5: float, min_stop: float, digits: int = 2) -> Plan:
    """The model's plan, or ``Refused`` with the reason. Code decides what is acceptable, not the model."""

    side = str(answer.get("action") or "").lower()
    if side not in ("long", "short"):
        raise Refused("진입 아님")
    try:
        stop, target = round(float(answer["stop"]), digits), round(float(answer["target"]), digits)
    except (KeyError, TypeError, ValueError):
        raise Refused("손절가·목표가가 숫자로 오지 않음") from None
    entry = ask if side == "long" else bid
    risk = entry - stop if side == "long" else stop - entry
    reward = target - entry if side == "long" else entry - target
    if risk <= 0 or reward <= 0:
        raise Refused("손절가나 목표가가 진입 방향과 반대편에 있음")
    floor = max(0.5 * atr_m5, 3 * (ask - bid), min_stop)
    if risk < floor:
        raise Refused(f"손절 폭 {risk:.2f}이 최소 {floor:.2f}보다 좁음")
    if risk > 6 * atr_m5:
        raise Refused(f"손절 폭 {risk:.2f}이 ATR 6배({6 * atr_m5:.2f})보다 넓음")
    if reward < 0.8 * risk or reward > 6 * risk:
        raise Refused(f"목표/손절 비율 {reward / risk:.2f}가 0.8~6 밖")
    return Plan(side, round(entry, digits), stop, target, round(risk, digits), round(reward, digits))


def v2_answer(side: str, *, bid: float, ask: float, atr_m5: float) -> dict[str, Any]:
    """The bracket code sets for a v2 trade, in the shape ``check_plan`` reads."""

    from .demo_knowledge import V2_STOP_ATR, V2_TARGET_ATR

    sg, entry = (1, ask) if side == "long" else (-1, bid)
    return {"action": side, "stop": entry - sg * V2_STOP_ATR * atr_m5, "target": entry + sg * V2_TARGET_ATR * atr_m5}


def h1_before(h1: Sequence[Mapping[str, float]], bar_st: int) -> list[Mapping[str, float]]:
    """Hours completed before the hour of the signal bar, as ``h1_trend_series`` sees them in the study."""

    return [b for b in h1 if int(b["st"]) < bar_st // 3600 * 3600]


def excursions(side: str, entry: float, risk: float, path: Sequence[Mapping[str, float]]) -> dict[str, float | None]:
    """Best and worst move during the trade, in R, from one-minute bars."""

    if not path or risk <= 0:
        return {"mfe_r": None, "mae_r": None}
    if side == "long":
        best, worst = max(b["h"] for b in path) - entry, entry - min(b["l"] for b in path)
    else:
        best, worst = entry - min(b["l"] for b in path), max(b["h"] for b in path) - entry
    return {"mfe_r": round(best / risk, 2), "mae_r": round(worst / risk, 2)}


def record_by(trades: Sequence[Mapping[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    """Closed trades grouped by ``key``: count, wins, total and average R. Computed here, never by a model."""

    out: dict[str, dict[str, Any]] = {}
    for t in trades:
        res = t.get("result") or {}
        if res.get("r") is None:
            continue
        k = str(t.get(key) or (t.get("decision") or {}).get(key) or "?")
        g = out.setdefault(k, {"n": 0, "wins": 0, "total_r": 0.0})
        g["n"] += 1
        g["wins"] += int(res["r"] > 0)
        g["total_r"] = round(g["total_r"] + res["r"], 2)
    for g in out.values():
        g["avg_r"] = round(g["total_r"] / g["n"], 2)
    return out


# --------------------------------------------------------------------------
# files
# --------------------------------------------------------------------------
def trade_path(tid: str) -> Path:
    return data_dir() / "trades" / f"{tid}.json"


def save_trade(t: Mapping[str, Any]) -> None:
    p = trade_path(t["id"])
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(t, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def load_trades() -> list[dict[str, Any]]:
    out = []
    for p in sorted((data_dir() / "trades").glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda t: t.get("opened_at") or "")


def append_jsonl(name: str, row: Mapping[str, Any]) -> None:
    with open(data_dir() / name, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_jsonl(name: str) -> list[dict[str, Any]]:
    p = data_dir() / name
    if not p.exists():
        return []
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def log(msg: str) -> None:
    line = f"{datetime.now(KST).strftime('%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(data_dir() / "engine.log", "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def rulebook() -> list[str]:
    p = data_dir() / "rulebook.json"
    if not p.exists():
        return []
    try:
        return list(json.loads(p.read_text(encoding="utf-8")).get("rules") or [])[:MAX_RULES]
    except (OSError, ValueError):
        return []


# --------------------------------------------------------------------------
# models (paid, capped per KST day)
# --------------------------------------------------------------------------
PROMO_PROVIDERS = ("anthropic", "openai")     # paid from the operator's promotional credit (12-21)
DEFAULT_PROMO_CAP_USD = 8.0


def is_promo(spec: str) -> bool:
    return str(spec or "").partition(":")[0] in PROMO_PROVIDERS


def promo_cap_usd() -> float:
    try:
        return float(os.getenv("GOLDLAB_DEMO_PROMO_MAX_USD", str(DEFAULT_PROMO_CAP_USD)))
    except ValueError:
        return DEFAULT_PROMO_CAP_USD


def cap_for(spec: str) -> float:
    return promo_cap_usd() if is_promo(spec) else cap_usd()


def costs_path() -> Path:
    """One ledger for every symbol's engine, so the daily caps are caps on the whole demo trader."""

    p = os.getenv("GOLDLAB_DEMO_COSTS")
    return Path(p) if p else data_dir() / "costs.jsonl"


def _costs() -> list[dict[str, Any]]:
    p = costs_path()
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def spent_today(promo: bool | None = None) -> float:
    """Today's model spend (KST). ``promo`` True/False keeps only promo-credit or other providers."""

    day = kst_day()
    return round(sum(float(r.get("usd") or 0) for r in _costs()
                     if r.get("day") == day and (promo is None or is_promo(r.get("model")) == promo)), 6)


def spent_total(promo: bool = True) -> float:
    return round(sum(float(r.get("usd") or 0) for r in _costs() if is_promo(r.get("model")) == promo), 4)


def default_chat(spec: str) -> Callable[[str, str], Any]:
    from .opinion import _chat  # also registers the model prices

    provider, _, model = spec.partition(":")
    return _chat(provider, model)


def ask_json(role: str, spec: str, system: str, user: str, *, max_out: int, chat: Callable[[str, str], Any] | None = None) -> dict[str, Any] | None:
    """One model call that must answer JSON. Refuses before calling when the day's cap would be passed."""

    from .opinion import DEFAULT_PRICES  # noqa: F401  (price table update)
    from .review import FALLBACK_PRICE, cost_of, parse_json, prices

    model = spec.partition(":")[2]
    pin, pout = prices().get(model, FALLBACK_PRICE)
    estimate = ((len(system) + len(user)) / 1.2 * pin + max_out * pout) / 1_000_000
    left = cap_for(spec) - spent_today(promo=is_promo(spec))
    if estimate > left:
        log(f"예산: {role} 호출 생략 (예상 ${estimate:.3f}, 오늘 남은 ${left:.3f})")
        return None
    try:
        reply = (chat or default_chat(spec))(system, user)
    except Exception as exc:  # noqa: BLE001 - a provider failure skips this call only
        log(f"{role} 호출 실패: {exc.__class__.__name__}: {str(exc)[:200]}")
        return None
    usd = cost_of(model, reply.input_tokens, reply.output_tokens)
    p = costs_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": now_iso(), "day": kst_day(), "role": role, "model": spec, "symbol": SYMBOL,
                             "in": reply.input_tokens, "out": reply.output_tokens, "usd": usd}, ensure_ascii=False) + "\n")
    parsed = parse_json(reply.text)
    if not isinstance(parsed, dict):
        log(f"{role}: JSON이 아닌 응답 ({reply.text[:120]!r})")
        return None
    return parsed


DECIDE_SYSTEM = """당신은 금(XAUUSD) 단기 매매를 배우는 AI 트레이더입니다. 지금은 모의계좌이고, 목표는 당장의 수익이 아니라 '왜 들어갔고 왜 이기고 졌는지'가 남는 거래 기록을 쌓아 스스로 나아지는 것입니다.
- 주어진 숫자만 근거로 판단합니다. 뉴스나 숫자에 없는 사실을 지어내지 않습니다.
- 방향, 수량, 손절(ATR 3배), 목표(ATR 4.5배), 최대 8시간 보유는 모두 코드가 고정합니다. 당신은 이 신호에 **들어갈지(제시된 방향) 관망할지(wait)**와 이유만 정합니다. 반대 방향은 고를 수 없습니다.
- 당신의 선택은 「모든 신호를 그대로 따라간 기록」과 비교됩니다. 평균보다 나은 신호를 고르고 나쁜 신호를 거르는 것이 당신의 일입니다.
- 규칙집은 이전 방식에서 쓴 것입니다. 진입 조건만 참고하고, 손절·목표 위치나 중간 정리에 관한 내용은 적용하지 않습니다.
- 당신의 규칙집과 지금까지 기록을 읽고 따릅니다. 기록이 나쁜 셋업은 피하거나 조건을 좁힙니다.
- [내 지식]의 과거 연구는 같은 트리거를 1년 치 데이터로 재생한 결과입니다. '기준 대비'가 아무 때나 들어갔을 때보다 나은지, 앞/뒤 절반이 같은 부호인지, 우연 확률 q가 낮은지 봅니다. '안정'은 둘 다 통과한 칸뿐이고, q가 큰 칸은 참고만 합니다. 연구가 불리하다고 말하는 쪽으로 들어가려면 그 이유를 reason에 씁니다. '차이 없음'으로 표시된 칸은 들어갈 이유도, 관망할 이유도 아닙니다 — 그때는 지금 차트 구조로 판단합니다.
- 관망도 나중에 '들어갔다면'으로 채점됩니다. 근거 없이 관망만 반복하면 배울 거래가 쌓이지 않습니다.
- 열린 가설을 검증하는 진입이면 tests에 가설 번호를 적습니다.
JSON 하나만 답합니다."""

DECIDE_USER = """[지금 상태 — 코드가 계산한 숫자]
{state}

[이번에 질문하는 이유(트리거)]
{triggers}

[이번 신호의 방향 — 코드가 정함, 1시간 추세와 같음]
{side}

[내 규칙집]
{rules}

[내 기록 — 셋업별, 코드 계산]
{record}

[최근 거래 5개]
{recent}

[내 지식 — 연구·셋업 페이지·비슷한 거래·가설]
{knowledge}

다음 JSON으로만 답하세요:
{{"action": "{side}|wait", "setup": "셋업 이름(짧게, 같은 셋업은 같은 이름)", "reason": "왜 이 판단인지 한국어 2~3문장", "expect": "맞다면 다음 1~2시간에 보여야 할 것", "wrong_if": "이렇게 되면 틀린 것", "tests": "검증하는 가설 번호 또는 null"}}"""

REVIEW_SYSTEM = """당신은 자기 거래를 복기하는 AI 트레이더입니다. 결과 숫자는 코드가 계산했으니 그대로 쓰고, 새 숫자를 만들지 않습니다. 결과(이김/짐)와 과정(판단이 좋았나)을 구분합니다: 좋은 판단도 질 수 있고 나쁜 판단도 이길 수 있습니다. JSON 하나만 답합니다."""

REVIEW_USER = """[진입할 때 상태]
{state}

[진입할 때 내 판단]
{decision}

[결과 — 코드 계산]
{result}

[보유 중 5분봉 종가]
{path}

다음 JSON으로만 답하세요:
{{"process": "좋음|나쁨|애매", "why_entered": "왜 들어갔는지 한 문장", "why_result": "왜 이 결과가 났는지 2~3문장", "lesson": "다음 판단에 쓸 규칙 한 줄", "setup_verdict": "유지|조건 좁히기|버리기"}}"""

# --------------------------------------------------------------------------
# the demo terminal and its safety gate
# --------------------------------------------------------------------------
def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p or ""))


def check_demo(mt5: Any) -> dict[str, Any]:
    """Raise ``Refused`` unless the attached terminal is the demo install and MT5 reports a demo account."""

    term = mt5.terminal_info()
    acct = mt5.account_info()
    if term is None or acct is None:
        raise Refused("MT5 계좌 정보를 읽지 못함(모의 MT5가 켜져 있고 로그인돼 있어야 함)")
    want = _norm(os.path.dirname(demo_path()))
    if _norm(getattr(term, "path", "")) != want:
        raise Refused(f"붙은 MT5가 모의용이 아님: {getattr(term, 'path', '?')}")
    if int(acct.trade_mode) != int(getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", 0)):
        raise Refused("계좌가 모의계좌(DEMO)가 아님 — 주문하지 않음")
    if "demo" not in str(acct.server).lower():
        raise Refused(f"서버 이름에 Demo가 없음: {acct.server}")
    return {"server": acct.server, "balance": float(acct.balance), "equity": float(acct.equity),
            "algo_allowed": bool(getattr(term, "trade_allowed", False)), "connected": bool(getattr(term, "connected", False))}


def connect(mt5: Any) -> dict[str, Any]:
    path = demo_path()
    if not os.path.exists(path):
        raise Refused(f"모의 MT5 실행 파일이 없음: {path}")
    if not mt5.initialize(path=path):
        raise Refused(f"모의 MT5에 연결하지 못함: {mt5.last_error()}")
    try:
        return check_demo(mt5)
    except Refused:
        mt5.shutdown()
        raise


def _bars(rates: Any, to_utc: Callable[[int], int] | None = None) -> list[dict[str, float]]:
    out = []
    for r in rates if rates is not None else ():
        t = int(r["time"])
        out.append({"t": to_utc(t) if to_utc else t, "st": t, "o": float(r["open"]), "h": float(r["high"]), "l": float(r["low"]), "c": float(r["close"])})
    return out


def filling(mt5: Any, info: Any) -> int:
    mode = int(getattr(info, "filling_mode", 0) or 0)
    if mode & 1:
        return mt5.ORDER_FILLING_FOK
    if mode & 2:
        return mt5.ORDER_FILLING_IOC
    return mt5.ORDER_FILLING_RETURN


def market_order(mt5: Any, *, symbol: str, long: bool, volume: float, magic: int, comment: str,
                 stop: float | None = None, position: int | None = None, dry_run: bool = False) -> tuple[bool, str]:
    """One gated market order for the fixed-rule trader (band_trader.py); order code stays in this file.
    An entry needs a stop on the right side and is capped at ``LOTS_HARD_MAX``; ``position`` closes one."""

    check_demo(mt5)
    tick = mt5.symbol_info_tick(symbol)
    price = float(tick.ask if long else tick.bid)
    if position is None:
        if volume > LOTS_HARD_MAX:
            raise Refused(f"{volume}랏은 상한 {LOTS_HARD_MAX}랏을 넘음")
        if stop is None or (stop >= price if long else stop <= price):
            raise Refused("진입 주문에 올바른 손절이 없음")
    req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": volume, "type": mt5.ORDER_TYPE_BUY if long else mt5.ORDER_TYPE_SELL,
           "price": price, "deviation": 30, "magic": magic, "comment": comment, "type_time": mt5.ORDER_TIME_GTC,
           "type_filling": filling(mt5, mt5.symbol_info(symbol)), **({"sl": stop} if position is None else {"position": position})}
    res = mt5.order_check(req) if dry_run else mt5.order_send(req)
    code = getattr(res, "retcode", None)
    return code in ((0,) if dry_run else (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED)), f"{code} {getattr(res, 'comment', '')}"


# --------------------------------------------------------------------------
# the engine
# --------------------------------------------------------------------------
class Engine:
    def __init__(self, mt5: Any, *, dry_run: bool = False, decider: str | None = None, reviewer: str | None = None,
                 chat: Callable[[str], Callable[[str, str], Any]] | None = None):
        self.mt5 = mt5
        self.dry_run = dry_run
        self.decider = decider or os.getenv("GOLDLAB_DEMO_DECIDER") or DEFAULT_DECIDER
        self.reviewer = reviewer or os.getenv("GOLDLAB_DEMO_REVIEWER") or DEFAULT_REVIEWER
        self.chat = chat
        self.last_bar = 0
        self.connected = False

    # -- helpers
    def _chat(self, spec: str) -> Callable[[str, str], Any] | None:
        return self.chat(spec) if self.chat else None

    def to_utc(self, server_epoch: int) -> int:
        from .mt5_live import to_utc

        return to_utc(server_epoch)

    def ensure(self) -> dict[str, Any]:
        if not self.connected:
            info = connect(self.mt5)
            self.connected = True
            log(f"모의 MT5 연결: {info['server']} · 잔고 {info['balance']:,.2f} · 알고 매매 {'켜짐' if info['algo_allowed'] else '꺼짐'}")
            if not self.mt5.symbol_select(SYMBOL, True):
                raise Refused(f"종목 {SYMBOL} 없음")
            return info
        return check_demo(self.mt5)

    def our_positions(self) -> list[Any]:
        return [p for p in (self.mt5.positions_get(symbol=SYMBOL) or ()) if int(p.magic) == MAGIC]

    def day_counts(self, trades: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
        day = kst_day()
        today = [t for t in trades if kst_day(datetime.fromisoformat(t["opened_at"])) == day]
        losses = sum(1 for t in today if ((t.get("result") or {}).get("usd") or 0) < 0)
        return len(today), losses

    # -- one pass
    def learn(self) -> None:
        """Free, code-only learning: shadow-score old events, refresh the market study weekly."""

        from . import demo_knowledge as kb

        try:
            if kb.update_shadow(self.mt5, SYMBOL):
                kb.render_wiki()
            if not KNOWLEDGE_FROZEN and kb.study_is_stale():
                kb.run_study(self.mt5, SYMBOL, self.to_utc, log=log)
        except Exception as exc:  # noqa: BLE001 - learning never stops trading
            log(f"지식 갱신 오류: {exc.__class__.__name__}: {str(exc)[:200]}")

    def step(self) -> None:
        self.ensure()
        self.sync_closed()
        self.learn()
        rates = self.mt5.copy_rates_from_pos(SYMBOL, self.mt5.TIMEFRAME_M5, 0, 301)
        if rates is None or len(rates) < 301:
            return
        m5 = _bars(rates, self.to_utc)[:-1]           # drop the forming bar
        if m5[-1]["st"] == self.last_bar:
            return
        self.last_bar = m5[-1]["st"]
        tick = self.mt5.symbol_info_tick(SYMBOL)
        if tick is None or time.time() - self.to_utc(int(tick.time)) > 180:
            return                                    # market shut: nothing to decide
        self.time_exit(m5)
        fired = triggers(m5)
        if not fired:
            return
        self.consider(m5, tick, fired)

    def time_exit(self, m5: Sequence[Mapping[str, float]]) -> None:
        """Close a v2 trade once ``V2_HOLD_BARS`` bars have closed after its signal bar. Called once
        per new bar with a live tick, so a failed close is tried again on the next bar."""

        from .demo_knowledge import V2_HOLD_BARS

        mt5 = self.mt5
        held = {int(p.ticket): p for p in self.our_positions()}
        for t in load_trades():
            pos = held.get(int(t.get("position_id") or 0))
            if t.get("logic") != LOGIC or t.get("status") != "open" or pos is None:
                continue
            if sum(1 for b in m5 if b["st"] > t["signal_st"]) < V2_HOLD_BARS:
                continue
            check_demo(mt5)
            tick = mt5.symbol_info_tick(SYMBOL)
            long = t["plan"]["side"] == "long"
            req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": SYMBOL, "volume": float(pos.volume), "position": int(pos.ticket),
                   "type": mt5.ORDER_TYPE_SELL if long else mt5.ORDER_TYPE_BUY, "price": float(tick.bid if long else tick.ask),
                   "deviation": 30, "magic": MAGIC, "comment": f"GL-AI {t['id'][-4:]} 8h", "type_time": mt5.ORDER_TIME_GTC,
                   "type_filling": filling(mt5, mt5.symbol_info(SYMBOL))}
            if self.dry_run:
                log("[연습] 8시간 만료 청산")
                continue
            t["exit_requested"] = "8시간 만료"
            save_trade(t)
            res = mt5.order_send(req)
            code = getattr(res, "retcode", None)
            if code not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
                log(f"8시간 만료 청산 실패: {code} {getattr(res, 'comment', '')} — 다음 봉에 다시 시도")

    def consider(self, m5: list[dict[str, float]], tick: Any, fired: list[str], *, force: bool = False) -> dict[str, Any] | None:
        trades = load_trades()
        asks = [r for r in read_jsonl("decisions.jsonl") if r.get("day") == kst_day()]
        n_today, losses = self.day_counts(trades)
        why_not = None
        from . import demo_knowledge as kb

        info = self.mt5.symbol_info(SYMBOL)
        digits = int(getattr(info, "digits", 2) or 2)
        h1 = h1_before(_bars(self.mt5.copy_rates_from_pos(SYMBOL, self.mt5.TIMEFRAME_H1, 1, 300), self.to_utc), int(m5[-1]["st"]))
        if len(h1) < 60:
            log("1시간봉이 부족해 이번 신호는 건너뜀")
            return None
        state = features(m5, h1, bid=float(tick.bid), ask=float(tick.ask), digits=digits)
        stops_level = float(getattr(info, "trade_stops_level", 0) or 0) * float(getattr(info, "point", 0.01) or 0.01)
        side = kb.signal_side(fired)
        v2_side = side if side and state["h1_trend"] == ("상승" if side == "long" else "하락") else None
        if v2_side:
            try:
                check_plan(v2_answer(v2_side, bid=float(tick.bid), ask=float(tick.ask), atr_m5=atr(m5)), bid=float(tick.bid), ask=float(tick.ask),
                           atr_m5=atr(m5), min_stop=stops_level, digits=digits)
            except Refused as exc:              # e.g. a spread too wide for the stop: neither the AI nor the control trades it
                v2_side, why_not = None, str(exc)
        else:
            why_not = "신호에 방향이 없음" if not side else f"1시간 추세({state['h1_trend']})와 반대 방향"
        legacy = any(t.get("status") == "open" and t.get("logic") != LOGIC for t in trades)
        if why_not:
            pass
        elif (self.mt5.positions_get(symbol=SYMBOL) or ()) or any(t.get("status") in ("open", "sending") for t in trades):
            why_not = "이미 포지션 있음"
        elif n_today >= MAX_TRADES_PER_DAY:
            why_not = f"오늘 거래 {n_today}회로 상한"
        elif losses >= MAX_LOSSES_PER_DAY:
            why_not = f"오늘 손실 {losses}회로 상한"
        elif not self.dry_run and not bool(getattr(self.mt5.terminal_info(), "trade_allowed", False)):
            why_not = "모의 MT5의 「알고 매매」가 꺼져 있음(주문이 거절되므로 모델도 부르지 않음)"
        elif len(asks) >= MAX_ASKS_PER_DAY:
            why_not = "오늘 질문 횟수 상한"
        elif not force and asks and datetime.now(timezone.utc) - datetime.fromisoformat(asks[-1]["at"]) < timedelta(minutes=ASK_COOLDOWN_MINUTES):
            why_not = "직전 질문 후 15분 안"
        kb.record_event(m5, tick, fired, asked=not why_not, why_not=why_not, dry_run=self.dry_run, v2_side=v2_side, legacy_open=legacy)
        if why_not:
            log(f"트리거 {', '.join(fired)} → 질문 안 함: {why_not}")
            return None
        closed = [t for t in trades if t.get("result") and t.get("logic") == LOGIC]     # v1 trades had other stops
        recent = [{"side": t["plan"]["side"], "setup": t["decision"].get("setup"), "r": t["result"].get("r"), "lesson": (t.get("review") or {}).get("lesson")}
                  for t in closed[-5:]]
        rules = rulebook()
        user = DECIDE_USER.format(
            state=json.dumps(state, ensure_ascii=False), triggers=", ".join(fired), side=v2_side,
            rules="\n".join(f"- {r}" for r in rules) or "(아직 없음 — 첫 거래들)",
            record=json.dumps(record_by(closed, "setup"), ensure_ascii=False) or "{}",
            recent=json.dumps(recent, ensure_ascii=False),
            knowledge=kb.context(fired, state, closed))
        answer = ask_json("decider", self.decider, DECIDE_SYSTEM.replace("금(XAUUSD)", instrument_name()), user, max_out=900, chat=self._chat(self.decider))
        row = {"at": now_iso(), "day": kst_day(), "bar": state["bar_time_utc"], "triggers": fired, "price": state["close"], "answer": answer, "dry_run": self.dry_run}
        if not answer:
            append_jsonl("decisions.jsonl", {**row, "outcome": "no_answer"})
            return None
        try:
            chosen = str(answer.get("action") or "").lower()
            if chosen not in (v2_side, "wait"):
                raise Refused(f"코드가 정한 방향({v2_side})이 아님: {chosen or '없음'}")
            now = self.mt5.symbol_info_tick(SYMBOL) or tick          # the answer took a while: bracket from the price now
            bid, ask = float(now.bid), float(now.ask)
            plan = check_plan(v2_answer(v2_side, bid=bid, ask=ask, atr_m5=atr(m5)) if chosen == v2_side else answer,
                              bid=bid, ask=ask, atr_m5=atr(m5), min_stop=stops_level, digits=digits)
        except Refused as exc:
            append_jsonl("decisions.jsonl", {**row, "outcome": "wait" if str(answer.get("action")).lower() == "wait" else f"refused: {exc}"})
            log(f"판단: {answer.get('action')} [{answer.get('setup')}] — {exc if str(answer.get('action')).lower() != 'wait' else answer.get('reason')}")
            return None
        append_jsonl("decisions.jsonl", {**row, "outcome": "enter"})
        return self.enter(plan, {**answer, "stop": plan.stop, "target": plan.target}, state, fired, info, signal_st=int(m5[-1]["st"]))

    def enter(self, plan: Plan, answer: Mapping[str, Any], state: Mapping[str, Any], fired: list[str], info: Any, *, signal_st: int) -> dict[str, Any] | None:
        mt5 = self.mt5
        check_demo(mt5)                                # once more, right before the order
        if mt5.positions_get(symbol=SYMBOL):
            raise Refused("이미 포지션 있음")
        tid = datetime.now(KST).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        trade = {"id": tid, "logic": LOGIC, "signal_st": signal_st, "status": "sending", "opened_at": now_iso(), "symbol": SYMBOL, "lots": lots(),
                 "session": state["session"], "setup": answer.get("setup"), "triggers": fired,
                 "plan": plan.__dict__, "decision": dict(answer), "state": dict(state), "decider": self.decider}
        tick = mt5.symbol_info_tick(SYMBOL)
        price = float(tick.ask if plan.side == "long" else tick.bid)
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": SYMBOL, "volume": lots(),
               "type": mt5.ORDER_TYPE_BUY if plan.side == "long" else mt5.ORDER_TYPE_SELL,
               "price": price, "sl": plan.stop, "tp": plan.target, "deviation": 30, "magic": MAGIC,
               "comment": f"GL-AI {tid[-4:]}", "type_time": mt5.ORDER_TIME_GTC, "type_filling": filling(mt5, info)}
        if self.dry_run:
            chk = mt5.order_check(req)
            log(f"[연습] {plan.side} {lots()}랏 @{price} 손절 {plan.stop} 목표 {plan.target} · 점검 {getattr(chk, 'retcode', None)} {getattr(chk, 'comment', '')}")
            return trade
        save_trade(trade)
        res = mt5.order_send(req)
        code = getattr(res, "retcode", None)
        if code not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
            trade.update(status="failed", error=f"{code} {getattr(res, 'comment', '')} {mt5.last_error()}")
            save_trade(trade)
            log(f"주문 실패: {trade['error']}" + (" — 모의 MT5의 「알고 매매」 버튼을 켜 주세요" if code == 10027 else ""))
            return None
        time.sleep(1.0)
        mine = sorted(self.our_positions(), key=lambda p: int(p.time_msc), reverse=True)
        pos = mine[0] if mine else None
        trade.update(status="open", position_id=int(pos.ticket) if pos else int(getattr(res, "order", 0) or 0),
                     fill=float(pos.price_open) if pos else float(getattr(res, "price", price) or price))
        save_trade(trade)
        log(f"진입: {plan.side} {lots()}랏 @{trade['fill']} 손절 {plan.stop} 목표 {plan.target} [{answer.get('setup')}] — {answer.get('reason')}")
        return trade

    # -- closing, review, rulebook
    def sync_closed(self) -> None:
        open_ids = {int(p.ticket) for p in self.our_positions()}
        for t in load_trades():
            if t.get("status") == "sending" and not open_ids:
                t["status"] = "failed"
                t["error"] = "주문 결과를 기록하지 못함(재시작)"
                save_trade(t)
            if t.get("status") != "open" or int(t.get("position_id") or 0) in open_ids:
                continue
            res = self.close_info(t)
            if res is None:
                continue
            if res["exit_reason"] == "직접·기타 청산" and t.get("exit_requested"):
                res["exit_reason"] = t["exit_requested"]
            t.update(status="closed", closed_at=now_iso(), result=res)
            save_trade(t)
            log(f"청산: {t['plan']['side']} [{t.get('setup')}] {res['exit_reason']} · {res['usd']:+.2f}$ · {res.get('r') or 0:+.2f}R · {res['minutes']}분")
            self.review(t)
        self.maybe_rulebook()
        write_report()

    def close_info(self, t: Mapping[str, Any]) -> dict[str, Any] | None:
        mt5 = self.mt5
        deals = list(mt5.history_deals_get(position=int(t["position_id"])) or ())
        outs = [d for d in deals if int(d.entry) in (1, 3)]          # OUT or OUT_BY
        ins = [d for d in deals if int(d.entry) == 0]
        if not outs:
            return None
        last = max(outs, key=lambda d: int(d.time))
        first = min(ins, key=lambda d: int(d.time)) if ins else None
        usd = round(sum(float(d.profit) + float(d.swap) + float(d.commission) + float(getattr(d, "fee", 0) or 0) for d in deals), 2)
        plan = t["plan"]
        entry = float(first.price) if first else float(t.get("fill") or plan["entry"])
        exit_px = float(last.price)
        risk = abs(entry - plan["stop"]) or plan["risk"]
        move = exit_px - entry if plan["side"] == "long" else entry - exit_px
        reason = {getattr(mt5, "DEAL_REASON_SL", 4): "손절", getattr(mt5, "DEAL_REASON_TP", 5): "목표 도달",
                  getattr(mt5, "DEAL_REASON_SO", 6): "강제청산"}.get(int(last.reason), "직접·기타 청산")
        t0, t1 = int(first.time) if first else int(last.time), int(last.time)
        path = _bars(mt5.copy_rates_range(SYMBOL, mt5.TIMEFRAME_M1, datetime.fromtimestamp(t0, timezone.utc), datetime.fromtimestamp(t1 + 60, timezone.utc)))
        m5 = _bars(mt5.copy_rates_range(SYMBOL, mt5.TIMEFRAME_M5, datetime.fromtimestamp(t0, timezone.utc), datetime.fromtimestamp(t1 + 300, timezone.utc)))
        return {"entry": entry, "exit": exit_px, "exit_reason": reason, "usd": usd, "r": round(move / risk, 2) if risk else None,
                "minutes": round((t1 - t0) / 60), **excursions(plan["side"], entry, risk, path),
                "path_m5_close": [round(b["c"], 2) for b in m5][:60]}

    def review(self, t: dict[str, Any]) -> None:
        res = dict(t["result"])
        path = res.pop("path_m5_close", [])
        user = REVIEW_USER.format(state=json.dumps(t["state"], ensure_ascii=False),
                                  decision=json.dumps({k: t["decision"].get(k) for k in ("action", "setup", "reason", "stop", "target", "expect", "wrong_if")}, ensure_ascii=False),
                                  result=json.dumps(res, ensure_ascii=False), path=json.dumps(path))
        out = ask_json("reviewer", self.reviewer, REVIEW_SYSTEM, user, max_out=1500, chat=self._chat(self.reviewer))
        if out:
            t["review"] = out
            t["reviewed_at"] = now_iso()
            save_trade(t)
            log(f"복기: {out.get('process')} · {out.get('lesson')}")
            from .demo_knowledge import render_wiki

            render_wiki()

    def maybe_rulebook(self, *, force: bool = False) -> None:
        if KNOWLEDGE_FROZEN:
            if force:
                log("규칙집은 2차 로직 평가가 끝날 때까지 고정돼 있어 고치지 않음")
            return
        trades = [t for t in load_trades() if t.get("review")]
        p = data_dir() / "rulebook.json"
        done = 0
        if p.exists():
            try:
                done = int(json.loads(p.read_text(encoding="utf-8")).get("reviews_used") or 0)
            except (OSError, ValueError):
                done = 0
        due = bool(trades) and len(trades) - done >= RULEBOOK_EVERY
        if not force and not due:
            # quiet days still teach: rewrite once waits and skipped triggers have piled up
            from .demo_knowledge import knowledge, shadow_summary

            k = knowledge()
            n_shadow = shadow_summary()["n"]
            last = k.get("updated_at")
            old_enough = not last or datetime.now(timezone.utc) - datetime.fromisoformat(last) >= timedelta(hours=SHADOW_CURATE_HOURS)
            due = old_enough and n_shadow - int(k.get("shadow_used") or 0) >= SHADOW_CURATE_MIN
        if not force and not due:
            return
        # the rulebook is now one part of the wiki: the curator rewrites setups, rules and
        # hypotheses together, and code keeps only what the evidence supports
        from .demo_knowledge import curate

        old = rulebook()
        new = curate(load_trades(), model=self.reviewer, log=log,
                     ask=lambda role, spec, system, user, max_out: ask_json(role, spec, system, user, max_out=max_out, chat=self._chat(spec)))
        if new:
            append_jsonl("rulebook-history.jsonl", {"at": now_iso(), "old": old, "rules": [r["text"] for r in new["rules"]], "changed": new["changed"], "cut": new["cut"]})
            log(f"규칙집 갱신({len(new['rules'])}개): {new.get('changed')}")


# --------------------------------------------------------------------------
# the Korean report the operator reads
# --------------------------------------------------------------------------
def evaluation_lines(ev: Mapping[str, Mapping[str, Any]]) -> list[str]:
    names = {"ai": "AI가 실제로 한 거래", "control": "AI 없이 신호를 모두 따라간 기록(주문 없음)", "taken": "AI가 들어간 신호(같은 기준 채점)", "passed": "AI가 관망한 신호(같은 기준 채점)"}
    return [f"- {names[k]}: " + (f"{g['n']}건 · 이익 {g['wins']}건 · 합계 {g['total_r']:+.2f}R · 평균 {g['avg_r']:+.3f}R" + (f" (표준오차 {g['se']:.3f})" if g["se"] is not None else "") if g["n"] else "아직 없음")
            for k, g in ev.items()]


def evaluate_all(base: Path | None = None) -> dict[str, Any]:
    """Both symbols: one evaluation each, plus every trade and signal pooled ("전체")."""

    from . import demo_knowledge as kb

    out: dict[str, Any] = {}
    pooled: dict[str, list[float]] = {"ai": [], "control": [], "taken": [], "passed": []}
    for d in sorted((base or REPO / "logs").glob("demo-trader*")):
        if not (d / "trades").is_dir():
            continue
        trades = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((d / "trades").glob("*.json"))]
        p = d / "shadow.jsonl"
        rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []
        out[d.name] = kb.evaluation(trades, rows, max_trades=MAX_TRADES_PER_DAY, max_losses=MAX_LOSSES_PER_DAY)
        live = [r for r in rows if r.get("v2_side") and not r.get("legacy_open")]
        pooled["ai"] += [t["result"]["r"] for t in trades if t.get("logic") == LOGIC and (t.get("result") or {}).get("r") is not None]
        pooled["control"] += [r["v2_r"] for r in kb.control_run(rows, max_trades=MAX_TRADES_PER_DAY, max_losses=MAX_LOSSES_PER_DAY)]
        pooled["taken"] += [r["v2_r"] for r in live if r.get("outcome") == "enter"]
        pooled["passed"] += [r["v2_r"] for r in live if r.get("outcome") == "wait"]
    out["전체"] = {k: kb._r_line(v) for k, v in pooled.items()}
    return out


def write_report() -> Path:
    trades = load_trades()
    closed = [t for t in trades if t.get("result")]
    book = rulebook()
    lines = [f"# 모의계좌 AI 매매 기록 — {instrument_name()}", "",
             f"갱신 {datetime.now(KST).strftime('%Y-%m-%d %H:%M')} KST · 모의계좌 전용 · 오늘 모델 비용: Gemini ${spent_today(promo=False):.3f} / ${cap_usd():.2f} · Opus·OpenAI(프로모션) ${spent_today(promo=True):.3f} / ${promo_cap_usd():.2f} · 프로모션 누적 ${spent_total():.2f}", ""]
    open_ = [t for t in trades if t.get("status") == "open"]
    if open_:
        t = open_[0]
        lines += ["## 지금 열린 거래", "", f"- {t['plan']['side']} {t['lots']}랏 @{t.get('fill')} · 손절 {t['plan']['stop']} · 목표 {t['plan']['target']} · [{t.get('setup')}]",
                  f"- 들어간 이유: {t['decision'].get('reason')}", ""]
    from . import demo_knowledge as kb

    lines += ["## 2차 로직 평가 (2026-12-26 교체)", "",
              f"1시간 추세와 같은 방향만 · 손절 {kb.V2_STOP_ATR:g} ATR · 목표 {kb.V2_TARGET_ATR:g} ATR · 최대 8시간 · 규칙집 고정. 두 종목 합쳐 {kb.V2_CHECKPOINTS[0]}건에서 중간 점검, {kb.V2_CHECKPOINTS[1]}건에서 결론.", ""]
    lines += evaluation_lines(kb.evaluation(trades, read_jsonl("shadow.jsonl"), max_trades=MAX_TRADES_PER_DAY, max_losses=MAX_LOSSES_PER_DAY)) + [""]
    lines += ["## 지금 규칙집", ""] + ([f"{i}. {r}" for i, r in enumerate(book, 1)] or ["(아직 없음 — 복기 5건이 쌓이면 처음 씁니다)"]) + [""]
    for title, part in (("2차 로직", [t for t in closed if t.get("logic") == LOGIC]), ("1차 로직", [t for t in closed if t.get("logic") != LOGIC])):
        rec = record_by(part, "setup")
        if not rec:
            continue
        lines += [f"## 셋업별 기록 — {title} (코드 계산)", ""] + [f"- {k}: {g['n']}회 · 합계 {g['total_r']:+.2f}R · 평균 {g['avg_r']:+.2f}R" for k, g in sorted(rec.items(), key=lambda kv: -kv[1]['n'])] + [""]
    lines += ["## 거래별 복기 (새것부터)", ""]
    for t in reversed(closed[-50:]):
        res, rv, d = t["result"], t.get("review") or {}, t["decision"]
        lines += [f"### {t['opened_at'][:16].replace('T', ' ')} UTC · {t['plan']['side']} · [{t.get('setup')}] · {res['exit_reason']} {res['usd']:+.2f}$ ({res.get('r') or 0:+.2f}R, {res['minutes']}분)", "",
                  f"- 진입 {res['entry']} → 청산 {res['exit']} · 손절 {t['plan']['stop']} · 목표 {t['plan']['target']} · 최대 유리 {res.get('mfe_r')}R / 최대 불리 {res.get('mae_r')}R",
                  f"- 왜 들어갔나: {d.get('reason')}",
                  f"- 왜 이 결과: {rv.get('why_result') or '(복기 전)'}",
                  f"- 과정 판정: {rv.get('process') or '-'} · 셋업: {rv.get('setup_verdict') or '-'}",
                  f"- 교훈: {rv.get('lesson') or '-'}", ""]
    p = data_dir() / "report.md"
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------
def single_instance(symbol: str | None = None) -> Any:
    """A localhost port per symbol: a second ``run`` for the same symbol gets None. Killing only
    the supervisor loop leaves its engines alive, and a new loop would start a twin."""

    import socket
    import zlib

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 47830 + zlib.crc32((symbol or SYMBOL).encode()) % 150))
    except OSError:
        s.close()
        return None
    return s


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="goldlab.demo_trader", description="모의계좌 AI 매매 엔진")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="계속 돌기")
    r.add_argument("--every", type=float, default=10.0)
    r.add_argument("--dry-run", action="store_true", help="주문 대신 order_check만")
    r.add_argument("--heartbeat")
    a = sub.add_parser("ask-now", help="트리거 없이 지금 한 번 판단 받기")
    a.add_argument("--dry-run", action="store_true")
    sub.add_parser("check", help="모의 MT5 연결과 안전 점검만")
    sub.add_parser("report", help="보고서 다시 쓰기")
    sub.add_parser("rulebook", help="위키(셋업·규칙·가설) 지금 다시 쓰기 — 유료 1회")
    sub.add_parser("study", help="과거 5분봉으로 트리거 연구 다시 하기 — 무료")
    sub.add_parser("evaluate", help="2차 로직 평가: AI 거래와 AI 없는 기록 비교 — 무료, 읽기만")
    sub.add_parser("wiki", help="위키 md 다시 만들기 — 무료")
    args = ap.parse_args(argv)

    if args.cmd == "report":
        print(write_report())
        return 0
    if args.cmd == "evaluate":
        for name, ev in evaluate_all().items():
            print("\n".join([f"[{name}]", *evaluation_lines(ev)]))
        return 0
    if args.cmd == "wiki":
        from .demo_knowledge import render_wiki

        print(render_wiki())
        return 0
    import MetaTrader5 as mt5

    eng = Engine(mt5, dry_run=getattr(args, "dry_run", False))
    try:
        if args.cmd == "check":
            info = eng.ensure()
            tick = mt5.symbol_info_tick(SYMBOL)
            print(json.dumps({**info, "symbol": SYMBOL, "bid": tick.bid if tick else None, "ask": tick.ask if tick else None,
                              "our_positions": len(eng.our_positions()), "spent_today": spent_today(promo=False), "cap": cap_usd(), "promo_spent_today": spent_today(promo=True), "promo_cap": promo_cap_usd(), "promo_total": spent_total()}, ensure_ascii=False))
            return 0
        if args.cmd == "study":
            from .demo_knowledge import run_study

            eng.ensure()
            run_study(mt5, SYMBOL, eng.to_utc, log=log)
            return 0
        if args.cmd == "rulebook":
            eng.ensure()
            eng.maybe_rulebook(force=True)
            return 0
        if args.cmd == "ask-now":
            eng.ensure()
            eng.sync_closed()
            m5 = _bars(mt5.copy_rates_from_pos(SYMBOL, mt5.TIMEFRAME_M5, 0, 301), eng.to_utc)[:-1]
            eng.consider(m5, mt5.symbol_info_tick(SYMBOL), triggers(m5) or ["수동 질문(트리거 없음)"], force=True)
            return 0
        guard = single_instance()
        if guard is None:
            log(f"{SYMBOL} 엔진이 이미 돌고 있어 이 사본은 끝냄(같은 종목 두 엔진은 주문이 겹칠 수 있음)")
            return 0
        log(f"엔진 시작 ({'연습' if eng.dry_run else '모의 주문'}) · {SYMBOL} · 판단 {eng.decider} · 복기 {eng.reviewer} · 하루 Gemini ${cap_usd():.2f} / 프로모션 ${promo_cap_usd():.2f} · {lots()}랏")
        while True:
            started = time.monotonic()
            try:
                eng.step()
            except Refused as exc:
                log(f"안전 점검 거부: {exc}")
                try:
                    mt5.shutdown()
                except Exception:  # noqa: BLE001
                    pass
                eng.connected = False
                time.sleep(60)
            except Exception as exc:  # noqa: BLE001 - reconnect next pass
                log(f"오류: {exc.__class__.__name__}: {exc}")
                try:
                    mt5.shutdown()
                except Exception:  # noqa: BLE001
                    pass
                eng.connected = False
                time.sleep(20)
            if args.heartbeat:
                Path(args.heartbeat).write_text(now_iso(), encoding="ascii")
            time.sleep(max(1.0, args.every - (time.monotonic() - started)))
    finally:
        try:
            mt5.shutdown()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    raise SystemExit(main())
