"""Read-only: cache bars for the 2027-01-01 research round (intraday momentum, diversified trend). No orders."""
import sys, time
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO))
import numpy as np
import MetaTrader5 as mt5
from goldlab.mt5_terminal import demo_path
OUT = REPO / "logs/demo-trader/experiments"
IDX = ["NAS100", "SPX500", "US30", "GER40"]
MKT = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF", "USDNOK", "USDSEK", "USDMXN", "USDZAR",
       "XAUUSD", "XAGUSD", "XPTUSD", "XPDUSD", "USOUSD", "UKOUSD", "NG", "Cocoa", "Coffee", "Wheat",
       "NAS100", "SPX500", "US2000", "GER40", "UK100", "JPN225", "HKG33", "AUS200", "EUSTX50",
       "USNote10Y", "EUB10Y", "EUB2Y", "LongGilt", "BTCUSD", "XETUSD"]
if not mt5.initialize(path=demo_path()): raise SystemExit("terminal not reachable")
added = []
def bars(s, tf, counts):
    for n in counts:
        for _ in range(6):                      # the terminal downloads history in the background
            r = mt5.copy_rates_from_pos(s, tf, 1, n)
            if r is not None and len(r) > 300: return r
            time.sleep(1)
    return None
try:
    for name, syms, tf, counts in (("intraday-m30", IDX, mt5.TIMEFRAME_M30, (99000, 50000)), ("trend-d1", MKT, mt5.TIMEFRAME_D1, (6000, 3000, 1000))):
        d = {}
        for s in syms:
            i = mt5.symbol_info(s)
            if i is None: print("missing", s, flush=True); continue
            if not i.visible and mt5.symbol_select(s, True): added.append(s)
            r = bars(s, tf, counts); i = mt5.symbol_info(s)
            if r is None: print("no bars", s, flush=True); continue
            for k in ("time", "open", "high", "low", "close", "tick_volume", "spread"): d[f"{s}_{k}"] = r[k].astype(float)
            h = mt5.copy_rates_from_pos(s, mt5.TIMEFRAME_H1, 1, 1500); sp = float(np.median(h["spread"])) * i.point if h is not None and len(h) else 0.0
            px = float(r["close"][-1]); f = {1: i.point / px, 5: 1 / 36000, 6: 1 / 36000}.get(i.swap_mode, 1 / (i.trade_contract_size * px))
            d[f"{s}_meta"] = np.array([sp / px, i.swap_long * f * (365 if i.swap_mode not in (5, 6) else 360), i.swap_short * f * (365 if i.swap_mode not in (5, 6) else 360), i.swap_mode, i.point])
            m = d[f"{s}_meta"]; print(f"{name} {s:9s} {len(r):6d} from {np.datetime64(int(r['time'][0]), 's')} spread {m[0]:.4%} swap/yr long {m[1]:+.1%} short {m[2]:+.1%} mode {i.swap_mode}", flush=True)
        np.savez(OUT / f"{name}.npz", **d)
finally:
    for s in added: mt5.symbol_select(s, False)
    mt5.shutdown()
