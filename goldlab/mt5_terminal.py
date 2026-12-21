"""Which MT5 terminal each part of the lab talks to.

Two terminals run on the operator's PC (2026-12-21): the XM build logged in to the real
Infinox account, and a plain MetaTrader 5 install logged in to an Infinox demo account
for the AI demo trader. ``MetaTrader5.initialize()`` without a path attaches to whichever
terminal it finds, so with both open the real-account readers (live price, snapshot,
journal import) could read the demo account and the demo trader could reach the real one.
Every caller names its terminal by path instead.
"""

from __future__ import annotations

import os
from typing import Any

REAL_ENV = "GOLDLAB_MT5_TERMINAL"
DEMO_ENV = "GOLDLAB_DEMO_TERMINAL"
DEFAULT_REAL = r"C:\Program Files\XM Global MT5\terminal64.exe"
DEFAULT_DEMO = r"C:\Program Files\MetaTrader 5\terminal64.exe"


def real_path() -> str:
    return os.getenv(REAL_ENV) or DEFAULT_REAL


def demo_path() -> str:
    return os.getenv(DEMO_ENV) or DEFAULT_DEMO


def initialize_real(mt5: Any) -> bool:
    """Attach to the real-account terminal. Falls back to the old no-path call only when that file is missing."""

    path = real_path()
    if path and os.path.exists(path):
        return bool(mt5.initialize(path=path))
    return bool(mt5.initialize())
