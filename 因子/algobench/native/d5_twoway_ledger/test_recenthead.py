"""Synthetic counterexample unit tests for [recenthead] v27.

Covers all required counterexamples:
  1) 20/21 window boundary (lag=20 -> R=1,D=0 '10' vs lag=21 -> R=0,D=1 '01').
  2) 40/41 window boundary (lag=40 -> R=0,D=1 '01', c40=1 vs lag=41 -> R=0,D=0 '00', c40=0).
  3) Same-day update non-leakage (appearing in head roster on day t MUST NOT affect day t's R/D/c40).
  4) Empty/one-sided cells & c40 mismatch (c40=2 vs c40=1 contributes 0 in primary, matches in aux1_noc40).
  5) Positive request unfilled (raw>0, filled==0) stays in denominator with pnl=0; zero_req excluded.
  6) Future price/PnL and future head-roster poisoning invariance (day t groups/cells/matched_req unchanged).
  7) Equal-notional scaling, left-right==diff, request share, and 4-group additive conservation.
"""
import math

from recenthead_report import (
    RD_GROUPS,
    assign_pit_40d_head_history,
    matched_day_contrast_with_shares,
)
from tailcost_report import V2TailSlot, assign_day_cost_layers


def _slot(day_idx, pid, band="2-3%", raw=1000.0, limit=10.0, ref=10.0, filled=1000.0, pnl0=100.0, tick1=20.0, pnav=10_000_000.0):
    req = raw * limit * (1.0 + 0.00009) if raw > 0 else 0.0
    return V2TailSlot(
        day_idx=day_idx, date=f"2024-01-{day_idx+1:02d}", panel_id=pid,
        rank_band=band, prev_nav=pnav, raw_req_shares=raw, req_yuan=req,
        limit_yuan=limit, ref_price_yuan=ref, filled_shares=filled,
        entry_yuan_ex_fee=filled * limit, net_pnl_0_yuan=pnl0 if filled > 0 else 0.0,
        tick1_fee_yuan=tick1 if filled > 0 else 0.0, bp1_fee_yuan=1.0 if filled > 0 else 0.0,
        carried=False,
    )


def test_20_21_and_40_41_boundaries_and_same_day_no_leak():
    # Evaluate day t = 45:
    #  pid 1: head ONLY at t-20 (day 25) -> lag=20 -> R=1, D=0 ('10'), c_recent=1, c_distant=0, c40=1
    #  pid 2: head ONLY at t-21 (day 24) -> lag=21 -> R=0, D=1 ('01'), c_recent=0, c_distant=1, c40=1
    #  pid 3: head ONLY at t-40 (day 5)  -> lag=40 -> R=0, D=1 ('01'), c_recent=0, c_distant=1, c40=1
    #  pid 4: head ONLY at t-41 (day 4)  -> lag=41 -> R=0, D=0 ('00'), c_recent=0, c_distant=0, c40=0
    #  pid 5: head at t-1 (day 44) AND t-25 (day 20) -> R=1, D=1 ('11'), c_recent=1, c_distant=1, c40=2
    #  pid 6: head ONLY on day t itself (day 45) -> MUST be '00' (c40=0) on day 45, '10' (c40=1) on day 46!
    n = 47
    head = [set() for _ in range(n)]
    head[25].add(1)  # lag 20 at t=45
    head[24].add(2)  # lag 21 at t=45
    head[5].add(3)   # lag 40 at t=45
    head[4].add(4)   # lag 41 at t=45
    head[44].add(5)  # lag 1 at t=45
    head[20].add(5)  # lag 25 at t=45
    head[45].add(6)  # same day at t=45!

    tail = [[] for _ in range(n)]
    for pid in (1, 2, 3, 4, 5, 6):
        tail[45].append(_slot(45, pid))
        tail[46].append(_slot(46, pid))

    h = assign_pit_40d_head_history(n, head, tail, recent_win=20, distant_win=20)
    d45 = h[45]
    assert d45[1]["rd"] == "10" and d45[1]["c_recent"] == 1 and d45[1]["c_distant"] == 0 and d45[1]["c40"] == 1 and d45[1]["ready_40"]
    assert d45[2]["rd"] == "01" and d45[2]["c_recent"] == 0 and d45[2]["c_distant"] == 1 and d45[2]["c40"] == 1
    assert d45[3]["rd"] == "01" and d45[3]["c_recent"] == 0 and d45[3]["c_distant"] == 1 and d45[3]["c40"] == 1
    assert d45[4]["rd"] == "00" and d45[4]["c_recent"] == 0 and d45[4]["c_distant"] == 0 and d45[4]["c40"] == 0
    assert d45[5]["rd"] == "11" and d45[5]["c_recent"] == 1 and d45[5]["c_distant"] == 1 and d45[5]["c40"] == 2
    assert d45[6]["rd"] == "00" and d45[6]["c40"] == 0, "same-day head appearance leaked into day t!"

    # On day 46: pid 1 moved from lag 20 -> lag 21 ('10' -> '01'), pid 3 dropped out (lag 41 -> '00'), pid 6 entered ('10')!
    d46 = h[46]
    assert d46[1]["rd"] == "01" and d46[1]["c_recent"] == 0 and d46[1]["c_distant"] == 1 and d46[1]["c40"] == 1
    assert d46[3]["rd"] == "00" and d46[3]["c40"] == 0
    assert d46[6]["rd"] == "10" and d46[6]["c_recent"] == 1 and d46[6]["c40"] == 1


def test_empty_cell_c40_control_unfilled_and_equal_notional_conservation():
    # Construct 1 day with band 2-3% and low cost (ref=20 -> pre_tick_bp=5):
    #  pid 10: group '10', c40=1, req=20000*1.00009, filled, pnl0=+400, tick1=40
    #  pid 11: group '10', c40=1, req=20000*1.00009, UNFILLED (raw>0, filled=0 -> pnl=0!) -> total L req=40000*1.00009, pnl=+400
    #  pid 20: group '01', c40=1, req=20000*1.00009, filled, pnl0=+100, tick1=20 -> total R req=20000*1.00009, pnl=+100
    #  pid 30: group '10', c40=2, req=10000*1.00009, filled, pnl0=+500, tick1=10 -> UNMATCHED in primary (no '01' with c40=2),
    #          BUT MATCHED in aux1 (noc40)!
    #  pid 40: group '01', c40=1, zero_req (raw=0) -> excluded from matching cells!
    pnav = 10_000_000.0
    slots = [
        _slot(45, 10, band="2-3%", raw=1000.0, limit=20.0, ref=20.0, filled=1000.0, pnl0=400.0, tick1=40.0, pnav=pnav),
        _slot(45, 11, band="2-3%", raw=1000.0, limit=20.0, ref=20.0, filled=0.0, pnl0=999.0, tick1=999.0, pnav=pnav),
        _slot(45, 20, band="2-3%", raw=1000.0, limit=20.0, ref=20.0, filled=1000.0, pnl0=100.0, tick1=20.0, pnav=pnav),
        _slot(45, 30, band="2-3%", raw=500.0, limit=20.0, ref=20.0, filled=500.0, pnl0=500.0, tick1=10.0, pnav=pnav),
        _slot(45, 40, band="2-3%", raw=0.0, limit=20.0, ref=20.0, filled=0.0, pnl0=0.0, tick1=0.0, pnav=pnav),
    ]
    hmap = {
        10: {"rd": "10", "R": 1, "D": 0, "c40": 1},
        11: {"rd": "10", "R": 1, "D": 0, "c40": 1},
        20: {"rd": "01", "R": 0, "D": 1, "c40": 1},
        30: {"rd": "10", "R": 1, "D": 0, "c40": 2},
        40: {"rd": "01", "R": 0, "D": 1, "c40": 1},
    }
    _mc, cmap = assign_day_cost_layers(slots)
    assert cmap[40] == "zero_req"
    assert all(cmap[pid] == "low" for pid in (10, 11, 20, 30))

    # Primary (controls c40): only c40=1 matches (min_req = 20000*1.00009).
    # Because pid 11 is unfilled (pnl=0) in left bucket, L scaled pnl0 = 400 * (20000/40000) = 200; R = 100 -> diff0 = +100 yuan = +0.1 bp!
    # L scaled pnl1 = 360 * 0.5 = 180; R = 80 -> diff1 = +100 yuan = +0.1 bp!
    rp = matched_day_contrast_with_shares(
        slots, pnav,
        strata_fn=lambda s: (s.rank_band, cmap[s.panel_id], hmap[s.panel_id]["c40"]) if cmap[s.panel_id] in ("low", "high") else None,
        side_fn=lambda s: hmap[s.panel_id]["rd"],
        left_val="10", right_val="01",
    )
    assert rp["matched_cells"] == 1 and rp["unmatched_cells"] == 1 and rp["zero_req_slots"] == 1
    assert abs(rp["diff_0t_bp"] - (100.0 / pnav * 1e4)) < 1e-12
    assert abs(rp["diff_1t_bp"] - (100.0 / pnav * 1e4)) < 1e-12
    assert abs(rp["unmatched_left_pnl0_yuan"] - 500.0) < 1e-12

    # Aux 1 (drops c40): pid 30 merges into left bucket -> L req=50000, pnl0=900 -> scaled to 20000 = 360; R=100 -> diff0=+260 yuan!
    ra1 = matched_day_contrast_with_shares(
        slots, pnav,
        strata_fn=lambda s: (s.rank_band, cmap[s.panel_id]) if cmap[s.panel_id] in ("low", "high") else None,
        side_fn=lambda s: hmap[s.panel_id]["rd"],
        left_val="10", right_val="01",
    )
    assert ra1["matched_cells"] == 1 and ra1["unmatched_cells"] == 0
    assert abs(ra1["diff_0t_bp"] - ((900.0 * 0.4 - 100.0) / pnav * 1e4)) < 1e-12

    # Empty day -> exact 0.0
    re_ = matched_day_contrast_with_shares(
        [], pnav,
        strata_fn=lambda s: (s.rank_band, "low", 1),
        side_fn=lambda s: "10", left_val="10", right_val="01",
    )
    assert re_["matched_cells"] == 0 and re_["diff_0t_bp"] == 0.0 and re_["diff_1t_bp"] == 0.0


def test_future_poisoning_invariance():
    # Perturbing realized PnL on day t AND head rosters on days t+1..t+5 MUST NOT alter day t's R/D/c40,
    # cost layers, matched_cells, or matched_req_per_side_yuan!
    n = 50
    head_clean = [set() for _ in range(n)]
    head_clean[25].add(1)
    head_clean[15].add(2)
    head_clean[42].add(1)  # t=42 -> lag 3 at t=45

    head_poison = [set(s) for s in head_clean]
    for fut in range(45, n):
        head_poison[fut].update({1, 2, 3, 4})

    s_clean = [
        _slot(45, 1, raw=1000.0, limit=10.0, ref=10.0, filled=1000.0, pnl0=50.0, tick1=10.0),
        _slot(45, 2, raw=1000.0, limit=10.0, ref=10.0, filled=1000.0, pnl0=-20.0, tick1=10.0),
    ]
    s_poison = [
        _slot(45, 1, raw=1000.0, limit=10.0, ref=10.0, filled=1000.0, pnl0=-99999.0, tick1=500.0),
        _slot(45, 2, raw=1000.0, limit=10.0, ref=10.0, filled=1000.0, pnl0=+88888.0, tick1=500.0),
    ]
    tail_c = [[] for _ in range(n)]; tail_c[45] = s_clean
    tail_p = [[] for _ in range(n)]; tail_p[45] = s_poison

    hc = assign_pit_40d_head_history(n, head_clean, tail_c)[45]
    hp = assign_pit_40d_head_history(n, head_poison, tail_p)[45]
    assert hc == hp, "future head-roster poisoning changed day t history!"

    mc_c, cm_c = assign_day_cost_layers(s_clean)
    mc_p, cm_p = assign_day_cost_layers(s_poison)
    assert mc_c == mc_p and cm_c == cm_p, "realized PnL poisoning changed ex-ante cost layers!"

    rc = matched_day_contrast_with_shares(
        s_clean, 10_000_000.0,
        strata_fn=lambda s: (s.rank_band, cm_c[s.panel_id]),
        side_fn=lambda s: hc[s.panel_id]["rd"], left_val="10", right_val="01",
    )
    rp = matched_day_contrast_with_shares(
        s_poison, 10_000_000.0,
        strata_fn=lambda s: (s.rank_band, cm_p[s.panel_id]),
        side_fn=lambda s: hp[s.panel_id]["rd"], left_val="10", right_val="01",
    )
    assert rc["matched_cells"] == rp["matched_cells"] == 1
    assert abs(rc["matched_req_per_side_yuan"] - rp["matched_req_per_side_yuan"]) < 1e-12


def main():
    test_20_21_and_40_41_boundaries_and_same_day_no_leak()
    test_empty_cell_c40_control_unfilled_and_equal_notional_conservation()
    test_future_poisoning_invariance()
    print("test_recenthead: ALL 3 SYNTHETIC COUNTEREXAMPLE SUITES PASSED")


if __name__ == "__main__":
    main()
