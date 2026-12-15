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
    days: int = typer.Option(90, "--days", min=1, max=390, help="How far back to import."),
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
