"""The bridge between the Gold Lab panel inside MetaTrader 5 and this machine.

The panel (``mt5/GoldLabPanel.mq5``) has no order code and talks to nothing but
files in the terminal's common folder:

* ``chart_<broker>.txt``  the panel says which chart it sits on (symbol, timeframe)
* ``panel_<broker>.txt``  this bridge writes what the panel shows: the light, the
  forming patterns' trigger prices, recent pattern hits, and the latest plan check
* ``req_<broker>_<n>.txt`` the panel's "의견 받기": a plan, queued here exactly as
  the web page would queue it, then answered by the same opinion worker

Every price the panel sees is a broker (MT5) price: chart levels come down by the
measured futures-minus-broker gap. Files are tab separated, UTF-8, CRLF.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .mt5_import import eet_offset_hours, lab_symbol

PERIOD_INTERVAL = {"M1": "1m", "M5": "5m", "M15": "15m", "M30": "15m", "H1": "1h", "H4": "4h", "D1": "1d", "W1": "1wk", "MN1": "1mo"}
CHART_ALIVE_SECONDS = 300        # the panel rewrites its chart file every minute
REFRESH_SECONDS = 30             # chart levels and the light; the plan check status goes every pass
STAGE_KO = {"analyst_draft": "분석 초안 1/4", "critic": "반론 2/4", "verifier": "검증 3/4", "analyst_final": "최종 정리 4/4"}
LEVEL_KO = {"grey": "회색", "amber": "주황", "red": "빨강"}
SIDE_KO = {"long": "롱", "short": "숏"}


def common_dir() -> Path:
    base = Path(os.environ.get("APPDATA", "")) / "MetaQuotes" / "Terminal" / "Common" / "Files" / "goldlab"
    return Path(os.environ.get("GOLDLAB_MT5_COMMON") or base)


def _clean(text: Any) -> str:
    return " ".join(str(text if text is not None else "").replace("\t", " ").split())


def _write(path: Path, lines: list[list[Any]]) -> None:
    body = "".join("\t".join(_clean(x) for x in line) + "\r\n" for line in lines)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(body, encoding="utf-8", newline="")
    for _ in range(5):                       # the panel may be reading it this instant
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.2)


def read_kv(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, _, value = line.partition("\t")
        if key.strip():
            out[key.strip()] = value.strip()
    return out


def to_server(utc_epoch: int) -> int:
    """UTC epoch to the broker's chart clock (EET: UTC+2, +3 in summer)."""

    return int(utc_epoch) + eet_offset_hours(int(utc_epoch) + 7200) * 3600


def _num(text: str | None) -> float | None:
    try:
        v = float(str(text).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


# --------------------------------------------------------------------------
# requests from the panel
# --------------------------------------------------------------------------
def parse_request(fields: Mapping[str, str]) -> tuple[dict[str, Any] | None, str]:
    """A panel request as the web page's body, or the reason it is refused."""

    broker = fields.get("broker", "")
    symbol = lab_symbol(broker)
    if not symbol:
        return None, f"{broker}은 금·나스닥 차트가 아닙니다"
    side = fields.get("side", "")
    if side not in SIDE_KO:
        return None, "롱·숏을 고르세요"
    lots = _num(fields.get("lots")) or 0.01
    if lots > 100:
        return None, "랏이 너무 큽니다"
    plan = {"side": side, "price": _num(fields.get("price")), "stop": _num(fields.get("stop")), "lots": lots,
            "note": (_clean(fields.get("note"))[:300] or None)}
    interval = PERIOD_INTERVAL.get(fields.get("period", ""), "15m")
    return {"symbol": symbol, "interval": interval, "plan": plan}, ""


def queue_request(repo: Any, request: Mapping[str, Any]) -> tuple[str | None, str]:
    """Queue like ``POST /api/admin/lab/gold/opinion`` does: same budget and same two-at-a-time limit."""

    from .opinion import daily_cap, day_start, new_id

    cap, spent = daily_cap(), repo.goldlab_opinion_spent(day_start())
    if spent >= cap:
        return None, f"오늘 예산 {cap:.2f}달러를 다 썼습니다"
    busy = [r for r in repo.goldlab_opinion_list(limit=10) if r["status"] in ("queued", "running")]
    if any(r["symbol"] == request["symbol"] and (r.get("request_json") or {}).get("plan") == request["plan"] for r in busy):
        return None, "같은 요청이 이미 진행 중입니다"          # a double click must not pay twice
    if len(busy) >= 2:
        return None, "이미 처리 중인 요청이 있습니다"
    row = repo.goldlab_opinion_create(new_id(), request["symbol"], dict(request))
    return row["opinion_id"], "보냈습니다"


# --------------------------------------------------------------------------
# what the panel shows
# --------------------------------------------------------------------------
def chart_lines(frame: Mapping[str, Any], basis: float) -> list[list[Any]]:
    """Forming patterns' trigger prices and recent hits, in broker prices and on the broker's clock."""

    out: list[list[Any]] = []
    bars = frame.get("bars") or []
    for f in sorted(frame.get("forming") or [], key=lambda f: abs(f.get("distance") or 0))[:3]:
        if f.get("trigger") is None:
            continue
        rec = f"표본 {f['samples']}" if f.get("samples") else "측정 없음"
        label, tl = str(f.get("label") or "확인"), str(f.get("trigger_label") or "")
        name = label if not tl or tl in label else f"{label} {tl}"      # "박스 상단 돌파 · 박스 상단 돌파" said once
        out.append(["level", round(float(f["trigger"]) - basis, 2), f.get("direction") or "", name, rec])
    for h in (frame.get("hits") or [])[-6:]:
        i = h.get("index")
        if i is None or not 0 <= i < len(bars):
            continue
        bar = bars[i]
        up = h.get("direction") == "bullish"
        price = (bar[3] if up else bar[2]) - basis
        out.append(["hit", to_server(int(bar[5])), round(price, 2), h.get("direction") or "", h.get("label") or ""])
    return out


def light_line(panel: Mapping[str, Any]) -> list[Any]:
    live = panel.get("live") or {}
    level = live.get("level_name") or "grey"
    reasons = ", ".join(live.get("reasons") or []) or "해당 규칙 없음"
    text = f"내 패턴 {LEVEL_KO.get(level, '회색')} · {reasons}"
    return ["light", level, text if len(text) <= 44 else text[:43] + "…"]   # an MT5 label holds 63 characters


def opinion_lines(row: Mapping[str, Any] | None, now: datetime) -> list[list[Any]]:
    if not row:
        return []
    created = row["created_at"] if row["created_at"].tzinfo else row["created_at"].replace(tzinfo=timezone.utc)
    if now - created > timedelta(hours=3):
        return []
    plan = (row.get("request_json") or {}).get("plan") or {}
    meta = (f"{created.astimezone(timezone(timedelta(hours=9))):%H:%M} {SIDE_KO.get(plan.get('side'), '')} {plan.get('lots') or 0.01}랏"
            + (f" @{plan['price']}" if plan.get("price") else "") + (f" 손절 {plan['stop']}" if plan.get("stop") else ""))
    result = row.get("result_json") or {}
    status = row["status"]
    if status in ("queued", "running"):
        return [["op", status, "대기 중" if status == "queued" else STAGE_KO.get(result.get("stage"), "준비 중"), meta]]
    if status != "done":
        return [["op", status, result.get("error") or ", ".join(result.get("degraded") or []) or status, meta]]
    sec = result.get("sections") or {}
    lines: list[list[Any]] = [["op", "done", f"현재가 {result.get('price', 0):,.2f} · ${float(row.get('cost_usd') or 0):.2f}", meta]]
    head = sec.get("headline") or (sec.get("summary") or [])[:1]
    checks = sec.get("checks") if sec.get("headline") is not None else (sec.get("summary") or [])[1:4]
    lines += [["oh", x["text"]] for x in head[:1]]
    lines += [["oc", x["text"]] for x in (checks or [])[:3]]
    lines += [["ow", x["text"]] for x in (sec.get("my_pattern_warning") or [])[:2]]
    lines += [["oi", x["text"]] for x in (sec.get("invalidation") or [])[:2]]
    levels = result.get("levels") or {}
    lines.append(["olv", levels.get("now") or "grey", levels.get("after") or "grey"])
    return lines


class Bridge:
    """One pass every few seconds: take the panel's requests, then write each open chart's panel file."""

    def __init__(self, repo: Any, folder: Path | None = None) -> None:
        self.repo = repo
        self.folder = folder or common_dir()
        self.cache: dict[tuple[str, str], tuple[float, list[list[Any]]]] = {}
        self.messages: dict[str, tuple[float, str]] = {}

    def take_requests(self) -> int:
        n = 0
        for path in sorted(self.folder.glob("req_*.txt")):
            try:
                fields = read_kv(path)
            except (OSError, UnicodeDecodeError):
                continue
            broker = fields.get("broker", "")
            request, why = parse_request(fields)
            if request:
                _id, why = queue_request(self.repo, request)
            self.messages[broker] = (time.monotonic(), why)
            path.unlink(missing_ok=True)
            n += 1
        return n

    def charts(self) -> dict[str, str]:
        out = {}
        for path in self.folder.glob("chart_*.txt"):
            try:
                if time.time() - path.stat().st_mtime > CHART_ALIVE_SECONDS:
                    continue
                fields = read_kv(path)
            except (OSError, UnicodeDecodeError):
                continue
            if fields.get("broker") and lab_symbol(fields["broker"]):
                out[fields["broker"]] = PERIOD_INTERVAL.get(fields.get("period", ""), "15m")
        return out

    def _slow(self, broker: str, interval: str, now: datetime) -> list[list[Any]]:
        """Chart levels and the light: rebuilt every REFRESH_SECONDS."""

        key = (broker, interval)
        hit = self.cache.get(key)
        if hit and time.monotonic() - hit[0] < REFRESH_SECONDS:
            return hit[1]
        from tradingagents.site.gold_page import build_gold_frame

        from .my_baskets import pattern_panel
        from .opinion import live_basis

        symbol = lab_symbol(broker)
        live = live_basis(self.repo, symbol, now=now)
        lines: list[list[Any]] = []
        if live:
            frame = build_gold_frame(repo=self.repo, symbol=symbol, interval=interval, bars=300)
            lines.append(["basis", round(live["basis"], 2), live["n"]])
            lines += chart_lines(frame, live["basis"])
        else:
            lines.append(["basis", "", 0])       # no gap measured: no chart levels (they would sit at futures prices)
        lines.append(light_line(pattern_panel(self.repo, symbol, now=now)))
        self.cache[key] = (time.monotonic(), lines)
        return lines

    def write_panels(self, now: datetime | None = None) -> int:
        from .opinion import WORKER_KEY, daily_cap, day_start

        now = now or datetime.now(timezone.utc)
        charts = self.charts()
        if not charts:
            return 0
        spent = self.repo.goldlab_opinion_spent(day_start(now))
        recent = self.repo.goldlab_opinion_list(limit=10)
        beat = (self.repo.goldlab_account_get(WORKER_KEY) or {}).get("read_at")
        try:
            worker_ok = beat is not None and (now - datetime.fromisoformat(str(beat))).total_seconds() < 120
        except ValueError:
            worker_ok = False
        for broker, interval in charts.items():
            symbol = lab_symbol(broker)
            lines: list[list[Any]] = [["updated", int(now.timestamp())], ["interval", interval],
                                      ["worker", "ok" if worker_ok else "off"], ["budget", round(spent, 2), round(daily_cap(), 2)]]
            try:
                lines += self._slow(broker, interval, now)
            except Exception as exc:                # the plan check status still goes out
                lines.append(["error", f"차트 정보를 못 읽었습니다: {exc.__class__.__name__}"])
            mine = [r for r in recent if r["symbol"] == symbol]
            # the one being answered first: a newer queued row must not hide its progress
            pick = next((r for r in mine if r["status"] == "running"), None) or next((r for r in mine if r["status"] == "queued"), None) \
                or next((r for r in mine if r["status"] != "expired"), None)
            shown = opinion_lines(pick, now)
            waiting = sum(1 for r in mine if r["status"] == "queued" and r is not pick)
            if shown and shown[0][0] == "op" and waiting:
                shown[0][3] = f"{shown[0][3]} · 뒤에 {waiting}건 대기"
            lines += shown
            said = self.messages.get(broker)
            if said and time.monotonic() - said[0] < 60:
                lines.append(["msg", said[1]])
            _write(self.folder / f"panel_{broker}.txt", lines)
        return len(charts)

    def once(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.take_requests()
        self.write_panels()


def start(make_repo: Callable[[], Any], *, every: float = 2.0) -> threading.Thread:
    """Run the bridge beside the opinion worker (which blocks for minutes while it answers)."""

    def loop() -> None:
        bridge = None
        while True:
            try:
                bridge = bridge or Bridge(make_repo())
                bridge.once()
            except Exception as exc:
                print(f"{datetime.now().isoformat(timespec='seconds')} 패널 연결 실패: {exc.__class__.__name__}: {exc}", flush=True)
                time.sleep(10)
            time.sleep(every)

    thread = threading.Thread(target=loop, name="goldlab-mt5-panel", daemon=True)
    thread.start()
    return thread
