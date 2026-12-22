"""The MT5 watchdog ends only a crashed, disconnected terminal."""

import importlib.util
from datetime import datetime
from pathlib import Path

spec = importlib.util.spec_from_file_location("wd", Path(__file__).parents[1] / "automation" / "goldlab_mt5_watchdog.py")
wd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wd)

EXE = wd.TERMINALS["demo"]
CRASH = datetime(2026, 12, 22, 2, 50, 26)


def proc(**kw):
    return {"pid": 7, "path": EXE, "start": datetime(2026, 12, 21, 21, 41), "outside": 0, **kw}


def test_only_crashed_and_disconnected_is_dead():
    assert wd.dead(proc(), EXE, CRASH)
    assert not wd.dead(proc(outside=1), EXE, CRASH)                        # still connected
    assert not wd.dead(proc(), EXE, None)                                  # offline or login window
    assert not wd.dead(proc(start=datetime(2026, 12, 22, 7, 15)), EXE, CRASH)   # started after the crash
    assert not wd.dead(proc(path=r"C:\Other\terminal64.exe"), EXE, CRASH)
    assert not wd.dead(proc(path=None), EXE, CRASH)


def test_journal_reading(tmp_path):
    (tmp_path / "logs").mkdir()
    now = datetime(2026, 12, 22, 0, 5)
    assert wd.last_crash(tmp_path, now) is None
    line = "KN\t2\t23:50:26.682\tTerminal\tcrashlog generated\r\n"
    (tmp_path / "logs" / "20261221.log").write_text(line, encoding="utf-16")
    (tmp_path / "logs" / "20261222.log").write_text("CN\t0\t00:01:01.581\tTerminal\tMetaTrader 5 started\r\n", encoding="utf-16")
    assert wd.last_crash(tmp_path, now) == datetime(2026, 12, 21, 23, 50, 26)


def test_outside_connections():
    assert wd.is_outside("  TCP    10.0.0.2:5000    47.1.2.3:443    ESTABLISHED    7", 7)
    assert not wd.is_outside("  TCP    127.0.0.1:5000    127.0.0.1:443    ESTABLISHED    7", 7)
    assert not wd.is_outside("  TCP    10.0.0.2:5000    47.1.2.3:443    CLOSE_WAIT    7", 7)
    assert not wd.is_outside("  TCP    10.0.0.2:5000    47.1.2.3:443    ESTABLISHED    77", 7)
