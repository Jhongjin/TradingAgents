"""Read-only: would logic v2 work on BTCUSD? Same rules, replayed on the demo broker's bars (2026-12-27).
Spread is the one the broker recorded on each signal bar; overnight swap is charged per server midnight crossed."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(REPO))
import numpy as np
from goldlab import demo_knowledge as kb
import MetaTrader5 as mt5
from goldlab.mt5_live import to_utc
from goldlab.mt5_terminal import demo_path
S = "BTCUSD"
if not mt5.initialize(path=demo_path()): raise SystemExit("terminal not reachable")
try:
    if not mt5.symbol_select(S, True): raise SystemExit("no BTCUSD")
    i = mt5.symbol_info(S); k = mt5.symbol_info_tick(S)
    print("contract", i.trade_contract_size, "min lot", i.volume_min, "point", i.point, "swap mode", i.swap_mode, "long", i.swap_long, "short", i.swap_short, "3day", i.swap_rollover3days, "bid", k.bid, "ask", k.ask, "spread now", round(k.ask - k.bid, 2), "tick age s", round(datetime.now(timezone.utc).timestamp() - to_utc(int(k.time))))
    for n in (99000, 50000, 20000):
        r = mt5.copy_rates_from_pos(S, mt5.TIMEFRAME_M5, 1, n)
        if r is not None and len(r) > 2000: break
finally:
    mt5.shutdown()
b = [dict(t=to_utc(int(x["time"])), st=int(x["time"]), o=float(x["open"]), h=float(x["high"]), l=float(x["low"]), c=float(x["close"])) for x in r]
sp = r["spread"].astype(float) * i.point; med = float(np.median(sp[sp > 0]))
f = lambda t: datetime.fromtimestamp(t, timezone.utc)
print("bars", len(b), f(b[0]["t"]).date(), f(b[-1]["t"]), "weekend share", round(np.mean([f(x["st"]).weekday() >= 5 for x in b]), 2), "| recorded spread median", med, "p90", round(float(np.percentile(sp, 90)), 2))
q = kb.series(b); H = kb.h1_trend_series(b)
def swap_r(side, a, b_, risk, px):
    n = 0
    for d in range(a // 86400 + 1, b_ // 86400 + 1): n += 3 if (f(d * 86400).weekday() - 1) % 7 == (i.swap_rollover3days - 1) % 7 else 1
    v = i.swap_long if side == "long" else i.swap_short
    usd = v * i.point if i.swap_mode == 1 else px * v / 100 / 360 if i.swap_mode in (5, 6) else v / i.trade_contract_size
    return n * usd / risk
rows, rnd = [], []
for j in range(700, len(b) - 97):
    a = q["atr"][j]
    if a <= 0 or not H[j]: continue
    s_ = max(sp[j], med); side = kb.signal_side(kb.triggers_at(b, q, j)); hs = "long" if H[j] == "상승" else "short"
    def run(sd):
        x, e = kb.bracket_exit(b, j, sd, 3 * a, 4.5 * a, s_, 96)
        return x, x + swap_r(sd, b[j]["st"], b[e]["st"], 3 * a, b[j]["c"]), b[e]["st"], s_ / (3 * a)
    if j % 23 == 0: rnd.append(run(hs)[1])
    if side == hs:
        x, y, e, c = run(side)
        rows.append({"st": b[j]["st"], "day": (f(b[j]["t"] + 300) + timedelta(hours=9)).strftime("%Y-%m-%d"), "v2_side": side, "v2_r": y, "raw": x, "cost": c, "v2_exit_st": e, "we": f(b[j]["st"]).weekday() >= 5})
C = kb.control_run(rows, max_trades=12, max_losses=6); g = lambda x, k="v2_r": kb._r_line([z[k] for z in x]); m = b[len(b) // 2]["st"]
print("signals", g(rows)); print("random H1-direction", kb._r_line(rnd)); print("control before swap", g(C, "raw")); print("control after swap ", g(C))
print("halves", g([x for x in C if x["st"] < m]), g([x for x in C if x["st"] >= m]))
print("weekday", g([x for x in C if not x["we"]]), "weekend", g([x for x in C if x["we"]])); print("long", g([x for x in C if x["v2_side"] == "long"]), "short", g([x for x in C if x["v2_side"] == "short"]))
print("spread as share of R (median)", round(float(np.median([x["cost"] for x in C])), 3), "| 3 ATR in price (median)", round(3 * float(np.median([a for a in q["atr"] if a > 0])), 1))
