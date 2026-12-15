from goldlab import my_baskets as MB
from goldlab.my_patterns import Decision, episodes

H = 3600.0
T0 = 1_780_000_000.0


def dec(side, at, price, vol, exit_at, net=0.0, stopout=False):
    return Decision(account="acct", symbol="GC=F", side=side, entry_at=T0 + at, entry_price=price, volume=vol,
                    exit_at=T0 + exit_at, points=0.0, net_usd=net, stopout=stopout, had_stop=False, ids=[f"{side}{at}"])


def test_steps_count_adds_against_lots_and_close_now():
    ds = [
        dec("long", 0, 100.0, 0.01, 3 * H, net=-30),
        dec("long", 0.5 * H, 98.0, 0.02, 3 * H, net=-20),   # against: below the first long
        dec("long", 1 * H, 101.0, 0.01, 3 * H, net=-5),     # with: above the first long
        dec("short", 2 * H, 97.0, 0.01, 3 * H, net=2),      # other side
    ]
    (ep,) = episodes(ds)
    st = MB.steps(ep, 100.0, lambda s, t: 1.0)
    assert [s["adds_against"] for s in st] == [0, 1, 1, 1]
    assert st[1]["open_lots"] == 0.03 and st[1]["lots_x"] == 3.0
    assert not st[2]["both_sides"] and st[3]["both_sides"]
    # at 98: first long -2 * 0.01 * 100 = -2, second long 0
    assert st[1]["close_now_usd"] == -2.0
    assert st[1]["adverse_atr"] == 2.0


def test_account_buffer_uses_net_lots_and_equity():
    ds = [dec("long", 0, 100.0, 0.1, 5 * H), dec("short", H, 100.0, 0.05, 5 * H)]
    curve = [(T0 - 10, 1000.0, 0.0)]
    acct = MB.Account(curve, ds, {"GC=F": 100.0}, lambda s, t: 20.0)
    state = acct.at("GC=F", T0 + 2 * H, 90.0)
    # long -10 * 0.1 * 100 = -100, short +10 * 0.05 * 100 = +50 -> equity 950, net 0.05 lots
    assert state["equity"] == 950.0 and state["net_lots"] == 0.05
    assert state["buffer_pts"] == 190.0 and state["buffer_days"] == 9.5


def test_ladder_marks_rules_and_by_adjust_is_monotone():
    eps = []
    for i in range(40):
        base = i * 30 * H
        if i % 4 == 0:   # averaging-against basket that is stopped out
            ds = [dec("long", base, 100.0, 0.01, base + 5 * H, net=-50, stopout=True),
                  dec("long", base + H, 95.0, 0.01, base + 5 * H, net=-50, stopout=True),
                  dec("long", base + 2 * H, 90.0, 0.01, base + 5 * H, net=-50, stopout=True)]
        else:
            ds = [dec("long", base, 100.0, 0.01, base + H, net=5)]
        eps += episodes(ds)
    rows = MB.basket_rows(eps, {"GC=F": 100.0}, lambda s, t: 1.0)
    lad = MB.ladder(rows, boot=50)
    two = next(r for r in lad["rules"] if r["rule"] == "역행 물타기 2회 이상")
    assert two["reached"] == 10 and two["stopout_share"] == 1.0 and two["stopout_share_not_reached"] == 0.0
    adj = MB.by_adjust([0.01, 0.04, 0.03, 0.5])
    assert all(0 <= a <= 1 for a in adj)
    assert adj[0] <= adj[2] <= adj[1] <= adj[3]


# --------------------------------------------------------------------------
# levels, the live light, and the account snapshot
# --------------------------------------------------------------------------
def test_level_of_grey_amber_red():
    assert MB.level_of({"adds_against": 0, "lots_x": 1, "both_sides": False, "buffer_days": 5})[0] == 0
    lvl, why = MB.level_of({"adds_against": 2, "lots_x": 2, "both_sides": False, "buffer_days": 5})
    assert lvl == 1 and "손실 중 추가 2회" in why[0]
    assert MB.level_of({"adds_against": 0, "lots_x": 1, "both_sides": False, "buffer_days": 0.9})[0] == 1
    assert MB.level_of({"adds_against": 2, "lots_x": 1, "both_sides": True, "buffer_days": 5})[0] == 2
    assert MB.level_of({"adds_against": 0, "lots_x": 5, "both_sides": False, "buffer_days": None})[0] == 2
    assert MB.level_of({"adds_against": 0, "lots_x": 1, "both_sides": False, "buffer_days": 0.2})[0] == 2


def _pos(pid, side, vol, price, t):
    return {"position_id": pid, "symbol": "GC=F", "side": side, "volume": vol, "price_open": price, "price_current": 90.0,
            "profit": 0.0, "swap": 0.0, "time": t, "contract_size": 100.0}


def test_live_state_reads_open_positions_like_a_basket_step():
    snap = {"money": {"equity": 500.0, "balance": 900.0}, "positions": [
        _pos(1, "long", 0.01, 100.0, 10), _pos(2, "long", 0.02, 97.0, 20), _pos(3, "long", 0.03, 95.0, 30)]}
    st = MB.live_state(snap, "GC=F", 20.0)
    assert st["adds_against"] == 2 and st["lots_x"] == 6.0 and st["net_lots"] == 0.06
    # 500 / (0.06 * 100) = 83.3 points = 4.17 day ranges; lots 6x -> red
    assert st["buffer_pts"] == 83.3 and st["level_name"] == "red"
    assert MB.live_state(snap, "NQ=F", 50.0)["level_name"] == "grey"


def test_balance_curve_uses_deal_money_when_present():
    ops = [{"at": 0, "amount": 100.0, "type": 2}, {"at": 10, "amount": -30.0, "type": "pnl"}, {"at": 20, "amount": 5.0, "type": 3}]
    entries = [{"exit_ts": "1970-01-01T00:00:15+00:00", "broker": {"closed": True, "net_usd": -999.0}}]
    assert MB.balance_curve(entries, ops) == [(0.0, 100.0, 0.0), (10.0, 70.0, 0.0), (20.0, 70.0, 5.0)]
    assert MB.balance_curve(entries, ops[:1])[-1] == (15.0, -899.0, 0.0)


def test_account_snapshot_buckets_trade_money_and_save_merges_ops():
    from goldlab import mt5_import as M

    winter = 1_766_000_000            # 2025-12, server UTC+2
    deals = [
        {"ticket": 1, "type": 2, "time": winter, "profit": 500.0, "commission": 0, "swap": 0, "fee": 0, "symbol": ""},
        {"ticket": 2, "type": 0, "time": winter + 10, "profit": 0.0, "commission": -1.0, "swap": 0, "fee": 0, "symbol": "GOLD"},   # oldest bucket: dropped
        {"ticket": 3, "type": 1, "time": winter + 3600, "profit": 12.0, "commission": 0, "swap": 0, "fee": 0, "symbol": "BTCUSD"},
        {"ticket": 4, "type": 1, "time": winter + 3601, "profit": 3.0, "commission": 0, "swap": -1.0, "fee": 0, "symbol": "GOLD"},
    ]
    term = {"account": {"server": "XMGlobal-MT5 4", "mode": "real"}, "money": {"equity": 1.0}, "live_positions": [], "deals": deals, "live_offset": 2}
    snap = M.account_snapshot(term)
    pnl = [o for o in snap["balance_ops"] if o["type"] == "pnl"]
    assert len(pnl) == 1 and pnl[0]["amount"] == 14.0
    dep = next(o for o in snap["balance_ops"] if o["type"] == 2)
    assert dep["at"] == winter - 7200

    class Repo:
        def __init__(self):
            self.rows = {}

        def goldlab_account_get(self, key):
            return dict(self.rows[key]) if key in self.rows else None

        def goldlab_account_save(self, key, payload):
            self.rows[key] = dict(payload)

    repo = Repo()
    key = M.save_account(repo, snap)
    M.save_account(repo, snap)
    assert key == "xmglobal-mt5-4" and "balance_ops" not in repo.rows[key]
    assert len(repo.rows[key + ".ops"]["balance_ops"]) == len(snap["balance_ops"])
