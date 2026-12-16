"""The trade journal from the command line.

    python -m goldlab journal import-mt5 --days 90 --db --dry-run
    python -m goldlab journal import-mt5 --days 90 --db

Reads the running MT5 terminal's trade history (read-only; no order is ever sent),
puts each gold / Nasdaq position into the journal on the futures price level, and
leaves the rest to the journal's grading and the daily review note.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone

import typer
from rich.console import Console

from .cli_ledger import open_repo

journal_app = typer.Typer(help="내 매매 일지: MT5 거래 가져오기.", no_args_is_help=True)
console = Console()


def terminal_running() -> bool:
    """True when an MT5 terminal process is up. ``mt5.initialize`` would launch one otherwise."""

    import subprocess

    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq terminal64.exe", "/NH"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "terminal64.exe" in out.lower()


@journal_app.command("import-mt5")
def import_mt5_command(
    days: int = typer.Option(90, "--days", min=1, max=800, help="How far back to import."),
    db: bool = typer.Option(False, "--db", help="Store in the database (needs DATABASE_URL)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be stored, store nothing."),
    as_json: bool = typer.Option(False, "--json"),
    if_running: bool = typer.Option(False, "--if-running", help="Do nothing unless the MT5 terminal is already running (connecting would start it)."),
) -> None:
    if if_running and not terminal_running():
        console.print("MT5 터미널이 꺼져 있어 건너뜁니다")
        return
    from .journal import merged_bars
    from .mt5_import import plan_import, read_terminal

    repo = open_repo(db)
    if repo is None:
        raise typer.BadParameter("import-mt5 needs the database (--db): the journal lives there")
    terminal = read_terminal(days)
    since = terminal["window_start"] - timedelta(days=8)
    lab_closes = {}
    for symbol in ("GC=F", "NQ=F"):
        lab_closes[symbol] = {int(b.timestamp.timestamp()): float(b.close) for b in merged_bars(repo, symbol, since, with_fresh=True)}
    plan = plan_import(terminal, lab_closes)
    saved = {}
    if not dry_run:
        from .mt5_import import save_planned

        saved = save_planned(repo, plan["planned"], now=datetime.now(timezone.utc))
        from .mt5_import import account_snapshot, save_account

        try:
            saved["account"] = save_account(repo, account_snapshot(terminal))
        except Exception as exc:  # the trades are stored; a missing accounts table must not undo that
            saved["account_error"] = exc.__class__.__name__
    by_symbol = Counter(p["raw"]["symbol"] for p in plan["planned"])
    closed = sum(1 for p in plan["planned"] if p["broker"]["closed"])
    summary = {
        "account": terminal["account"],
        "positions": len(plan["planned"]),
        "by_symbol": dict(by_symbol),
        "closed": closed,
        "open": len(plan["planned"]) - closed,
        "net_usd_closed": round(sum(p["broker"]["net_usd"] for p in plan["planned"] if p["broker"]["closed"]), 2),
        "skipped": plan["skipped"],
        "problems": plan["problems"],
        "offsets": plan["offsets"],
        "saved": saved,
        "dry_run": dry_run,
    }
    if as_json:
        console.print_json(json.dumps(summary, ensure_ascii=False, default=str))
        return
    console.print(f"계좌 {summary['account']['server']} ({summary['account']['mode']}), 가져올 포지션 {summary['positions']}건 {summary['by_symbol']}")
    console.print(f"종료 {closed}건 (계좌 기준 손익 합계 {summary['net_usd_closed']:+,.2f}달러), 진행 중 {summary['open']}건")
    if plan["skipped"]:
        console.print(f"건너뜀: {plan['skipped']}")
    for item in plan["problems"]:
        console.print(f"[yellow]못 가져옴[/] {item['symbol']} #{item['position_id']}: {item['why']}")
    for sym, weeks in plan["offsets"].items():
        hours = Counter(v["hours"] for v in weeks.values())
        console.print(f"{sym} 서버 시계: 날짜별 측정 {dict(hours)} (UTC+시간)")
    console.print("저장 안 함(--dry-run)" if dry_run else f"저장: {saved}")


@journal_app.command("snapshot-mt5")
def snapshot_mt5_command(
    db: bool = typer.Option(False, "--db", help="Store in the database (needs DATABASE_URL)."),
    if_running: bool = typer.Option(False, "--if-running", help="Do nothing unless the MT5 terminal is already running."),
    days: int = typer.Option(30, "--days", min=1, max=800, help="How far back to read deposits and withdrawals (merged with the stored ones)."),
) -> None:
    """Balance, equity and open positions only, for the chart's "내 패턴" light. No trades are imported."""

    if if_running and not terminal_running():
        console.print("MT5 터미널이 꺼져 있어 건너뜁니다")
        return
    from .mt5_import import account_snapshot, read_account, save_account

    repo = open_repo(db)
    if repo is None:
        raise typer.BadParameter("snapshot-mt5 needs the database (--db)")
    snap = account_snapshot(read_account(days))
    key = save_account(repo, snap)
    m = snap["money"]
    console.print(f"계좌 {snap['server']} 저장({key}): 잔고 {m.get('balance', 0):,.2f} · 평가 {m.get('equity', 0):,.2f} · 열린 포지션 {len(snap['positions'])}개")


@journal_app.command("live-mt5")
def live_mt5_command(
    db: bool = typer.Option(False, "--db", help="Store in the database (needs DATABASE_URL)."),
    every: float = typer.Option(3.0, "--every", min=1.0, max=60.0, help="Seconds between reads."),
    heartbeat: str = typer.Option("", "--heartbeat", help="File touched after every read, for the supervisor."),
) -> None:
    """Forever: the gold and Nasdaq live price and one-minute bars, for the chart's newest candle. Read-only."""

    if not terminal_running():
        console.print("MT5 터미널이 꺼져 있어 건너뜁니다")
        return
    from .mt5_live import run

    repo = open_repo(db)
    if repo is None:
        raise typer.BadParameter("live-mt5 needs the database (--db)")
    run(repo, every=every, heartbeat=heartbeat or None)


@journal_app.command("opinion-worker")
def opinion_worker_command(
    db: bool = typer.Option(False, "--db", help="Read and store in the database (needs DATABASE_URL)."),
    once: bool = typer.Option(False, "--once", help="Answer what is queued now and stop."),
    heartbeat: str = typer.Option("", "--heartbeat", help="File touched after every pass, for the supervisor."),
) -> None:
    """Answer the chart's "의견 받기" requests: evidence pack, three-model review, numeric guard. Paid model calls, capped per day."""

    from .opinion import serve, work_once

    repo = open_repo(db)
    if repo is None:
        raise typer.BadParameter("opinion-worker needs the database (--db)")
    if once:
        console.print(f"처리 {work_once(repo)}건")
        return
    from .mt5_panel import start as start_panel_bridge

    start_panel_bridge(lambda: open_repo(db))      # the MT5 panel's files, on its own connection
    serve(repo, heartbeat=heartbeat or None)


@journal_app.command("pattern-review")
def pattern_review_command(
    db: bool = typer.Option(False, "--db", help="Read and store in the database (needs DATABASE_URL)."),
    boot: int = typer.Option(1000, "--boot", min=50, max=5000, help="Bootstrap resamples for the intervals."),
) -> None:
    """Rebuild the stop-out review for every stored MT5 account and store it with the account. No model is called."""

    from .journal import merged_bars
    from .my_baskets import build_review
    from .my_patterns import _ts

    repo = open_repo(db)
    if repo is None:
        raise typer.BadParameter("pattern-review needs the database (--db)")
    accounts = repo.goldlab_account_list()
    if not accounts:
        console.print("저장된 계좌가 없습니다. 먼저 journal import-mt5 --db 또는 snapshot-mt5 --db를 실행하세요")
        return
    entries = [e for e in repo.goldlab_journal_list(limit=1_000_000) if (e.get("broker") or {}).get("source") == "mt5"]
    for acct in accounts:
        mine = [e for e in entries if (e.get("broker") or {}).get("server") == acct.get("server")]
        if not mine:
            console.print(f"{acct['account_key']}: 일지에 이 계좌 거래가 없습니다")
            continue
        first = min(_ts(e["entry_ts"]) for e in mine)
        since = datetime.fromtimestamp(first, tz=timezone.utc) - timedelta(days=40)
        symbols = sorted({e["symbol"] for e in mine})
        bars = {s: merged_bars(repo, s, since, with_fresh=False) for s in symbols}
        ops = (repo.goldlab_account_get(acct["account_key"] + ".ops") or {}).get("balance_ops") or acct.get("balance_ops") or []
        review = build_review(mine, bars, ops, boot=boot)
        review["built_at"] = datetime.now(timezone.utc).isoformat()
        payload = {k: v for k, v in acct.items() if k not in ("account_key", "updated_at", "balance_ops")}
        payload["review"] = review
        repo.goldlab_account_save(acct["account_key"], payload)
        console.print(f"{acct['account_key']}: 묶음 {review['baskets']:,}개 · 강제청산 묶음 {review.get('stopout_baskets', 0)} · 잔고 기록 {'있음' if review.get('has_balance') else '없음'}")
