"""NAS100 intraday noise-band trader: a fixed published rule, no AI, DEMO account only.

Approved by the operator on 2027-01-01 ("돌려") at 0.05 lot. The rule (Zarattini, Aziz, Barbon
2024) was frozen before the first order and is not tuned during the test:

- New York 09:30-16:00, half-hour bars. For each half hour, the average distance from the open at
  that time over the last 14 full sessions gives a band around the open / previous close.
- At each half-hour close from 10:00 to 15:30: above the upper band and session VWAP -> long,
  below the lower band and VWAP -> short, otherwise flat. Act at once. Flat before 16:00.
- So the wanted position depends only on the last closed bar; a restart needs no memory of it.

Two things were added for safety, not for profit: a broker-side stop 3% away, in case this PC or
the terminal dies with a trade open (it would have been hit once in 2018-2026), and no trading on
US holidays and early closes (the tested history has none of those days).

Judged at 60, 150 and 300 trades against gates set before the first trade (``GATE_*``, revised
2027-01-01 with zero trades on record): fills at 60, a clear loss at 150, the average at 300. None of
them proves an edge. When the drawdown gate is broken no new trade is opened. Orders are sent only through ``demo_trader.market_order``, which
re-checks the demo terminal and account every time. This file holds no order code.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from . import demo_trader as dt

SYMBOL = "NAS100"
MAGIC = 20270101
LOTS = 0.05
LOOKBACK = 14
OPEN_MIN, CLOSE_MIN, BAR_MIN, N_BARS = 570, 960, 30, 13
FLAT_SEC = CLOSE_MIN * 60 - 30            # start closing at 15:59:30
STOP_PCT = 0.03
SERVER_MINUS_NY = 7 * 3600                # server day ends at 17:00 New York
GATE_TRADES, GATE_DRAWDOWN_USD = (60, 150, 300), 150.0      # $300 at 0.10 lot, halved with the size
GATE_FILL_BP, GATE_LOSS_BP, GATE_BP = 1.0, -3.5, 2.0        # 60: per side, worse than the backtest; 150: drop below; 300: wanted
TESTED_COST_BP = 0.5                                        # per side, already charged in the backtest
NY = ZoneInfo("America/New_York")
PORT = 47990
# NYSE full holidays and early closes. No list for a year means no trading in that year.
CLOSED = {2027: {"2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
                 "2027-09-06", "2027-11-25", "2027-11-26", "2027-12-24"}}


def data_dir() -> Path:
    # not "demo-trader*": evaluate_all() pools every folder with that prefix into the v2 test
    d = Path(os.getenv("GOLDLAB_BAND_DIR") or (dt.REPO / "logs" / "band-trader-nas100"))
    (d / "trades").mkdir(parents=True, exist_ok=True)
    return d


def log(msg: str) -> None:
    line = f"{datetime.now(dt.KST).strftime('%m-%d %H:%M:%S')} {msg}"
    if sys.stdout:
        print(line, flush=True)
    with open(data_dir() / "engine.log", "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


# -- the rule (pure functions; ``ny`` is a New York wall-clock epoch: server time minus 7 h)
def sessions(rates: Sequence[Mapping[str, Any]], now_ny: int) -> dict[int, list[dict[str, float]]]:
    """Closed 09:30-16:00 bars by New York day."""

    out: dict[int, list[dict[str, float]]] = {}
    for r in rates:
        ny = int(r["time"]) - SERVER_MINUS_NY
        if OPEN_MIN <= ny % 86400 // 60 < CLOSE_MIN and ny + BAR_MIN * 60 <= now_ny:
            out.setdefault(ny // 86400, []).append(
                {"ny": ny, "o": float(r["open"]), "h": float(r["high"]), "l": float(r["low"]), "c": float(r["close"]), "v": float(r["tick_volume"])})
    return out


def signal(days: Mapping[int, list[dict[str, float]]], day: int, j: int) -> dict[str, Any] | None:
    """What to hold after bar ``j`` (0 = 09:30-10:00) of ``day``: side 1, -1 or 0. None if data is missing."""

    past = [days[d] for d in sorted(days) if d < day and len(days[d]) == N_BARS][-LOOKBACK:]
    bars = days.get(day, [])[: j + 1]
    if len(past) < LOOKBACK or [b["ny"] % 86400 // 60 for b in bars] != [OPEN_MIN + BAR_MIN * i for i in range(j + 1)]:
        return None
    width = sum(abs(s[j]["c"] / s[0]["o"] - 1) for s in past) / LOOKBACK
    upper = max(bars[0]["o"], past[-1][-1]["c"]) * (1 + width)
    lower = min(bars[0]["o"], past[-1][-1]["c"]) * (1 - width)
    vol = sum(b["v"] for b in bars)
    vwap = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in bars) / vol if vol else bars[-1]["c"]
    x = bars[-1]["c"]
    side = 1 if x > upper and x >= vwap else -1 if x < lower and x <= vwap else 0
    return {"side": side, "close": x, "upper": round(upper, 2), "lower": round(lower, 2), "vwap": round(vwap, 2), "j": j}


def reference(days: Mapping[int, list[dict[str, float]]], first_day: int) -> list[dict[str, Any]]:
    """The same rule on finished broker bars with next-open fills: what the live trades are compared with."""

    out = []
    for day in sorted(d for d in days if d >= first_day and len(days[d]) == N_BARS):
        pos, entry, bars = 0, 0.0, days[day]
        for j in range(N_BARS):
            s = signal(days, day, j) if j < N_BARS - 1 else {"side": 0}
            if s is None:
                break
            px = bars[j + 1]["o"] if j < N_BARS - 1 else bars[j]["c"]
            if pos and s["side"] != pos:
                out.append({"day": day_str(day), "side": pos, "entry": entry, "exit": px, "bp": round(pos * (px / entry - 1) * 1e4, 1)})
                pos = 0
            if s["side"] and not pos:
                pos, entry = s["side"], px
    return out


def day_str(day: int) -> str:
    return datetime.fromtimestamp(day * 86400, timezone.utc).strftime("%Y-%m-%d")


def tradable(day: int) -> bool:
    d = datetime.fromtimestamp(day * 86400, timezone.utc)
    return d.weekday() < 5 and d.year in CLOSED and day_str(day) not in CLOSED[d.year]


# -- files
def save(t: Mapping[str, Any]) -> None:
    p = data_dir() / "trades" / f"{t['id']}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(t, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def load() -> list[dict[str, Any]]:
    # an unreadable record must stop trading (the engine logs the error), not vanish from the count
    return sorted((json.loads(p.read_text(encoding="utf-8")) for p in (data_dir() / "trades").glob("*.json")), key=lambda t: t["opened_at"])


def score(trades: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    done = sorted((t for t in trades if t.get("result")), key=lambda t: t["closed_at"])
    bp = [t["result"]["bp"] for t in done]
    total = peak = drop = 0.0
    for t in done:
        total += t["result"]["usd"]
        peak = max(peak, total)
        drop = max(drop, peak - total)
    return {"n": len(done), "avg_bp": round(sum(bp) / len(bp), 2) if bp else None, "usd": round(total, 2), "drawdown": round(drop, 2)}


def fill_gap(trades: Sequence[Mapping[str, Any]], ref: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """How much worse the real fills are than the backtest's, in bp per side. Pairs the k-th trade of a day and side."""

    left: dict[tuple[str, int], list[Mapping[str, Any]]] = {}
    for r in ref:
        left.setdefault((r["day"], r["side"]), []).append(r)
    gaps = []
    for t in sorted((t for t in trades if t.get("result")), key=lambda t: t["opened_at"]):
        same = left.get((t["ny_day"], t["side"]))
        if same:
            r = same.pop(0)
            gaps.append(t["side"] * (t["fill"] / r["entry"] - t["result"]["exit"] / r["exit"]) * 1e4 / 2 - TESTED_COST_BP)
    return {"matched": len(gaps), "bp": round(sum(gaps) / len(gaps), 2) if gaps else None}


def verdict(trades: Sequence[Mapping[str, Any]], ref: Sequence[Mapping[str, Any]] | None = None) -> str:
    """Each gate looks at the first 60, 150 or 300 closed trades only, so looking again later cannot change it."""

    s = score(trades)
    done = sorted((t for t in trades if t.get("result")), key=lambda t: t["closed_at"])
    if s["drawdown"] > GATE_DRAWDOWN_USD:
        return f"탈락 기준 도달: 낙폭 ${s['drawdown']:.0f} (한도 ${GATE_DRAWDOWN_USD:.0f}) — 새 진입 중단"
    fills, loss, last = GATE_TRADES
    if s["n"] < fills:
        return f"표본 부족: {s['n']}건 / 체결 점검 {fills}건"
    if ref is None:
        text = "체결 점검은 evaluate로 확인"
    else:
        g = fill_gap(done[:fills], ref)
        if g["matched"] < fills * 0.9:
            return f"체결 점검 보류: 봉 채점과 짝이 맞은 거래 {g['matched']}/{fills}건 — 원인 확인 필요"
        if g["bp"] > GATE_FILL_BP:
            return f"중단 기준 도달: 체결이 백테스트보다 편도 {g['bp']:+.1f}bp 불리 (한도 {GATE_FILL_BP:g}bp)"
        text = f"체결 점검 통과 (편도 {g['bp']:+.1f}bp, 한도 {GATE_FILL_BP:g}bp)"
    if s["n"] >= loss:
        avg = score(done[:loss])["avg_bp"]
        if avg < GATE_LOSS_BP:
            return f"탈락 기준 도달: 첫 {loss}건 평균 {avg:+.1f}bp (기준 {GATE_LOSS_BP:g}bp)"
        text += f" · 첫 {loss}건 평균 {avg:+.1f}bp, 계속 관찰(합격 아님)"
    if s["n"] >= last:
        avg = score(done[:last])["avg_bp"]
        text += f" · 첫 {last}건 평균 {avg:+.1f}bp, 기준 +{GATE_BP:g}bp {'이상' if avg >= GATE_BP else '미달'} (오판 가능성 23~28%, 확정 아님)"
    return text

# -- the engine
class BandEngine:
    def __init__(self, mt5: Any, *, dry_run: bool = False):
        self.mt5, self.dry_run = mt5, dry_run
        self.connected = False
        self.seen: tuple[int, int] | None = None

    def ensure(self) -> None:
        if self.connected:
            dt.check_demo(self.mt5)
            return
        info = dt.connect(self.mt5)
        if int(self.mt5.account_info().margin_mode) != 2:
            raise dt.Refused("헤징 계좌가 아니라 다른 엔진의 포지션과 섞일 수 있음")
        if not self.mt5.symbol_select(SYMBOL, True):
            raise dt.Refused(f"종목 {SYMBOL} 없음")
        self.connected = True
        log(f"모의 MT5 연결: {info['server']} · 잔고 {info['balance']:,.2f} · 알고 매매 {'켜짐' if info['algo_allowed'] else '꺼짐'}")

    def positions(self) -> list[Any]:
        got = self.mt5.positions_get(symbol=SYMBOL)
        if got is None:                          # "could not look" is not "nothing open"
            raise dt.Refused("포지션을 읽지 못함")
        return [p for p in got if int(p.magic) == MAGIC]

    def step(self, wall: float | None = None) -> None:
        self.ensure()
        held = self.positions()
        self.sync(held)
        tick = self.mt5.symbol_info_tick(SYMBOL)
        wall = time.time() if wall is None else wall
        if tick is None:
            return
        now_ny = int(tick.time) - SERVER_MINUS_NY
        real_ny = int(wall + datetime.fromtimestamp(wall, NY).utcoffset().total_seconds())
        if abs(real_ny - now_ny) > 120:          # market shut, a frozen terminal, or the server clock moved
            return
        day, sec = now_ny // 86400, now_ny % 86400
        for p in held:                           # the day's end, or a trade left over from an earlier day
            opened = (int(p.time) - SERVER_MINUS_NY) // 86400
            if sec >= FLAT_SEC or opened != day:
                self.close(p, "장 마감 청산")
        if not tradable(day) or not (OPEN_MIN + BAR_MIN) * 60 <= sec < FLAT_SEC:
            return
        j = (sec // 60 - OPEN_MIN) // BAR_MIN - 1          # last closed bar
        if self.seen == (day, j):
            return
        rates = self.mt5.copy_rates_from_pos(SYMBOL, self.mt5.TIMEFRAME_M30, 0, 1500)
        days = sessions(rates if rates is not None else (), now_ny)
        s = signal(days, day, j)
        if s is None:                            # bars not synced yet: look again on the next pass
            return
        if self.act(day, s, tick):
            self.seen = (day, j)

    def act(self, day: int, s: Mapping[str, Any], tick: Any) -> bool:
        """Move to the wanted side. True when this half hour is settled, False to try again."""

        held = self.positions()
        want = int(s["side"])
        for p in held:
            if (1 if int(p.type) == 0 else -1) != want and not self.close(p, "신호 종료"):
                return False
        held = self.positions()
        if not want or held:
            self.note(day, s, "유지" if held else "관망")
            return True
        self.sync(held)
        trades = load()
        if any(t["status"] in ("open", "sending") for t in trades):
            return False                         # the closing deal is not in the history yet
        why = None
        if any(t["ny_day"] == day_str(day) and (t.get("result") or {}).get("outside") for t in trades):
            why = "오늘 비상 손절 또는 외부 청산이 있어 더 들어가지 않음"
        elif score(trades)["drawdown"] > GATE_DRAWDOWN_USD:
            why = verdict(trades)
        elif not self.dry_run and not bool(getattr(self.mt5.terminal_info(), "trade_allowed", False)):
            why = "모의 MT5의 「알고 매매」가 꺼져 있음"
        self.note(day, s, why or "진입")
        return True if why else self.open(day, s, tick)

    def note(self, day: int, s: Mapping[str, Any], outcome: str) -> None:
        with open(data_dir() / "signals.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": dt.now_iso(), "ny_day": day_str(day), **s, "outcome": outcome, "dry_run": self.dry_run}, ensure_ascii=False) + "\n")
        at = CLOSE_MIN - BAR_MIN * (N_BARS - 1 - int(s["j"]))
        log(f"뉴욕 {at // 60:02d}:{at % 60:02d} 종가 {s['close']} · 띠 {s['lower']}~{s['upper']} · VWAP {s['vwap']} → {outcome}")

    def open(self, day: int, s: Mapping[str, Any], tick: Any) -> bool:
        side = int(s["side"])
        price = float(tick.ask if side > 0 else tick.bid)
        stop = round(price * (1 - side * STOP_PCT), 2)
        tid = datetime.now(dt.KST).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        t = {"id": tid, "rule": "noise-band-v1", "status": "sending", "opened_at": dt.now_iso(), "ny_day": day_str(day), "side": side,
             "lots": LOTS, "stop": stop, "signal": dict(s), "quote": {"bid": float(tick.bid), "ask": float(tick.ask)}}
        if not self.dry_run:
            save(t)
        ok, res = dt.market_order(self.mt5, symbol=SYMBOL, long=side > 0, volume=LOTS, magic=MAGIC, comment=f"GL-BAND {tid[-4:]}", stop=stop, dry_run=self.dry_run)
        if self.dry_run:
            log(f"[연습] {'롱' if side > 0 else '숏'} {LOTS}랏 @{price} 비상 손절 {stop} · {res}")
            return True
        if not ok:
            t.update(status="failed", error=res)
            save(t)
            log(f"주문 실패: {res}")
            return True                          # one try per half hour; never hammer the broker
        time.sleep(1.0)
        mine = self.positions()
        if mine:
            t.update(status="open", position_id=int(mine[0].ticket), fill=float(mine[0].price_open))
            save(t)
        log(f"진입: {'롱' if side > 0 else '숏'} {LOTS}랏 @{t.get('fill', price)} · 비상 손절 {stop}")
        return True

    def close(self, p: Any, reason: str) -> bool:
        for t in load():
            if t.get("position_id") == int(p.ticket) and t.get("exit_requested") != reason:
                t["exit_requested"] = reason
                save(t)
        ok, res = dt.market_order(self.mt5, symbol=SYMBOL, long=int(p.type) != 0, volume=float(p.volume), magic=MAGIC,
                                  comment="GL-BAND exit", position=int(p.ticket), dry_run=self.dry_run)
        if not ok:
            log(f"청산 실패({reason}): {res} — 다시 시도")
            time.sleep(5)
        return ok

    def sync(self, held: Sequence[Any]) -> None:
        """Match the records with the broker: adopt a fill whose answer was lost, and score closed trades."""

        ids = {int(p.ticket): p for p in held}
        trades = load()
        known = {t.get("position_id") for t in trades}
        for t in trades:
            if t["status"] == "sending":
                lost = [p for p in held if int(p.ticket) not in known]      # only one trade is ever sent at a time
                if lost:
                    t.update(status="open", position_id=int(lost[0].ticket), fill=float(lost[0].price_open))
                    save(t)
                elif datetime.now(timezone.utc) - datetime.fromisoformat(t["opened_at"]) > timedelta(minutes=2):
                    t.update(status="failed", error="주문 결과를 확인하지 못함")
                    save(t)
                    log(f"주문 결과 미확인 기록 정리: {t['id']}")
            if t["status"] != "open" or t["position_id"] in ids:
                continue
            deals = list(self.mt5.history_deals_get(position=t["position_id"]) or ())
            outs = [d for d in deals if int(d.entry) in (1, 3)]
            if not outs:
                continue
            last = max(outs, key=lambda d: int(d.time_msc))
            usd = round(sum(float(d.profit) + float(d.swap) + float(d.commission) + float(getattr(d, "fee", 0) or 0) for d in deals), 2)
            hit = int(last.reason) in (getattr(self.mt5, "DEAL_REASON_SL", 4), getattr(self.mt5, "DEAL_REASON_SO", 6))
            reason = "비상 손절" if hit else t.get("exit_requested") or "외부 청산"
            # fills already contain the spread, so this is after trading cost
            t.update(status="closed", closed_at=dt.now_iso(), result={
                "exit": float(last.price), "usd": usd, "bp": round(t["side"] * (float(last.price) / t["fill"] - 1) * 1e4, 1),
                "minutes": round((int(last.time) - min(int(d.time) for d in deals)) / 60), "reason": reason, "outside": hit or not t.get("exit_requested")})
            save(t)
            log(f"청산: {'롱' if t['side'] > 0 else '숏'} {reason} · {t['result']['bp']:+.1f}bp · {usd:+.2f}$ · {t['result']['minutes']}분")
            report()


def report(ref: Sequence[Mapping[str, Any]] | None = None) -> str:
    trades = load()
    s = score(trades)
    lines = ["# 나스닥 장중 모멘텀 — 모의 시험 기록", "",
             f"갱신 {datetime.now(dt.KST).strftime('%Y-%m-%d %H:%M')} KST · 모의계좌 전용 · {LOTS}랏 · AI 없음 · 규칙 고정(2027-01-01)", "",
             f"- 판정: {verdict(trades, ref)}", f"- 닫힌 거래 {s['n']}건 · 평균 {s['avg_bp'] if s['avg_bp'] is not None else '–'}bp · 최대 낙폭 ${s['drawdown']:.2f} / 한도 ${GATE_DRAWDOWN_USD:.0f}"]
    if ref is not None:
        avg = sum(r["bp"] for r in ref) / len(ref) if ref else 0
        lines.append(f"- 같은 규칙을 봉으로 채점한 기록(비용 제외): {len(ref)}건 · 평균 {avg:+.1f}bp")
        g = fill_gap(trades, ref)
        if g["matched"]:
            lines.append(f"- 체결 차이(백테스트 비용 {TESTED_COST_BP:g}bp를 뺀 편도 평균, +면 불리): {g['bp']:+.2f}bp · 짝이 맞은 거래 {g['matched']}건")
    lines += ["", "## 거래별 (새것부터)", ""]
    for t in reversed(trades):
        r = t.get("result")
        tail = f"{r['bp']:+.1f}bp · {r['usd']:+.2f}$ · {r['minutes']}분 · {r['reason']}" if r else t.get("error") or "진행 중"
        lines.append(f"- {t['ny_day']} {'롱' if t['side'] > 0 else '숏'} @{t.get('fill', '–')} → {tail}")
    text = "\n".join(lines) + "\n"
    (data_dir() / "report.md").write_text(text, encoding="utf-8")
    return text


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="goldlab.band_trader", description="나스닥 장중 모멘텀 모의 시험")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="계속 돌기")
    r.add_argument("--every", type=float, default=5.0)
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--heartbeat")
    sub.add_parser("check", help="연결·자료·신호 계산만(주문 없음)")
    sub.add_parser("evaluate", help="실제 거래와 봉 채점 비교(주문 없음)")
    args = ap.parse_args(argv)
    import MetaTrader5 as mt5

    eng = BandEngine(mt5, dry_run=getattr(args, "dry_run", False))
    guard = None
    try:
        if args.cmd != "run":
            eng.ensure()
            days = sessions(mt5.copy_rates_from_pos(SYMBOL, mt5.TIMEFRAME_M30, 0, 20000 if args.cmd == "evaluate" else 1500), 2**40)
            if args.cmd == "evaluate":
                print(report(reference(days, (datetime(2027, 1, 2) - datetime(1970, 1, 1)).days)))
            else:
                last = max(d for d in days if len(days[d]) == N_BARS)
                print(json.dumps({"last_full_day": day_str(last), "signals": [signal(days, last, j) for j in range(N_BARS - 1)], "our_positions": len(eng.positions())}, ensure_ascii=False, indent=1))
            return 0
        guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            guard.bind(("127.0.0.1", PORT))
        except OSError:
            log("이미 돌고 있어 이 사본은 끝냄")
            return 0
        log(f"엔진 시작 ({'연습' if eng.dry_run else '모의 주문'}) · {SYMBOL} {LOTS}랏 · AI 없음")
        said = None
        while True:
            try:
                eng.step()
                said = None
            except Exception as exc:  # noqa: BLE001 - reconnect on the next pass
                text = f"{'안전 점검 거부' if isinstance(exc, dt.Refused) else '오류 ' + exc.__class__.__name__}: {exc}"
                if text != said:
                    log(text)
                said, eng.connected = text, False
                try:
                    mt5.shutdown()
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(20)
            if args.heartbeat:
                Path(args.heartbeat).write_text(dt.now_iso(), encoding="ascii")
            time.sleep(args.every)
    finally:
        mt5.shutdown()
        if guard:
            guard.close()


if __name__ == "__main__":
    raise SystemExit(main())
