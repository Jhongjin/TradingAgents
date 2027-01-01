"""Read-only: today's spread and overnight charge per market from the demo terminal (symbol_info only: asking it for daily
history of hidden symbols blocks the terminal and the engines, seen twice on 2027-01-01). Saves trend-meta.npz. No orders."""
import sys
from pathlib import Path
import numpy as np, MetaTrader5 as mt5
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO)); E = REPO / "logs/demo-trader/experiments"
from goldlab.mt5_terminal import demo_path
Z = np.load(E / "trend-yahoo-d1.npz"); d = {}
if not mt5.initialize(path=demo_path(), timeout=8000): raise SystemExit("terminal not reachable")
for s in [k[:-5] for k in Z.files if k.endswith("_time")]:
    i = mt5.symbol_info(s)
    if i is None: print("missing", s); continue
    px = i.bid or i.session_close or float(Z[f"{s}_close"][-1])
    f, k = {0: (0, 0), 1: (i.point / px, 365), 5: (1 / 36000, 360), 6: (1 / 36000, 360)}.get(i.swap_mode, (1 / (i.trade_contract_size * px), 365))
    d[s] = np.array([i.spread * i.point / px, i.swap_long * f * k, i.swap_short * f * k, i.volume_min * i.trade_contract_size * px * (1 if i.currency_profit == "USD" else np.nan)])
    print(f"{s:9s} spread {d[s][0]:.3%} yr long {d[s][1]:+.1%} short {d[s][2]:+.1%} markup {-(d[s][1]+d[s][2])/2:.1%} mode {i.swap_mode} min position ${d[s][3]:,.0f} ({i.currency_profit})")
mt5.shutdown(); np.savez(E / "trend-meta.npz", **d)
