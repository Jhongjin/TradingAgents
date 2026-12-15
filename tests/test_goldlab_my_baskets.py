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
