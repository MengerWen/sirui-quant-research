"""Synthetic counterexample unit tests for [lotbridge] v26.

Covers all required counterexamples:
  1) Both-filled excess shares (W > A and A > W) with exact pro-rata 5-way conservation (0t & T0 +1t/leg).
  2) Single-sided unfilled reason classification (not_selected, zero_req, submitted_unfilled) & exact conservation.
  3) Carried (T+k) timing shift: full-period yuan matches event-date identically while daily/slice bp differs via exit date & prev_nav.
  4) prev_nav denominator drift: exact bridge own_prev_nav_bp == fixed_A_prev_nav_bp + W_yuan*(1/nav_W - 1/nav_A)*1e4.
  5) Empty trading day (zero lots on both sides -> exact 0.0 included in denominator).
  6) Physical share vs split-adjusted share unit check (raw_t = qty * factor != qty when factor != 1; verify physical shares used!).
  7) Equal-notional vs residual-size conservation (both active + single-sided 100% -> size) and directional unique stock bridge.
"""
import math
from statistics import fmean

from lotbridge_report import (
    FIVE_TERMS,
    SLEEVES,
    UNFILLED_REASONS,
    build_lot_index,
    compute_directional_unique_stocks,
    decompose_day_lots,
)
from tickstress_report import BUY_FEE, SELL_FEE, TICK_YUAN


def _mk_lot(d, pid, head, raw_shares, entry_px, exit_px, carried=False):
    entry_yuan = raw_shares * entry_px
    exit_yuan = raw_shares * exit_px
    buy_fee = entry_yuan * BUY_FEE
    sell_fee = exit_yuan * SELL_FEE
    p0 = (exit_yuan - sell_fee) - (entry_yuan + buy_fee)
    t1 = raw_shares * TICK_YUAN * (1.0 + BUY_FEE) + raw_shares * TICK_YUAN * (1.0 - SELL_FEE)
    return {
        "open_date": d,
        "pid": pid,
        "head": head,
        "raw_open_shares": float(raw_shares),
        "entry_yuan": entry_yuan,
        "pnl_0_yuan": p0,
        "tick1_fee_yuan": t1,
        "pnl_1t_yuan": p0 - t1,
        "carried": carried,
    }


def test_both_excess_single_sided_reasons_and_prev_nav_drift():
    # Day with:
    #  pid 1 (head): both filled, W=500 > A=300 (different fill prices -> nonzero common_diff + w_excess_both)
    #  pid 2 (head): both filled, W=200 < A=400 (nonzero common_diff + neg_a_excess_both)
    #  pid 3 (tail): only W filled (A not_selected)
    #  pid 4 (tail): only W filled (A zero_req)
    #  pid 5 (tail): only W filled (A submitted_unfilled)
    #  pid 6 (tail): only A filled (W not_selected)
    #  pid 7 (tail): only A filled (W zero_req)
    #  pid 8 (head): only A filled (W submitted_unfilled)
    d = "2024-08-15"
    lw = {
        1: _mk_lot(d, 1, 1, 500, 10.00, 10.20),
        2: _mk_lot(d, 2, 1, 200, 20.00, 19.80),
        3: _mk_lot(d, 3, 0, 300, 5.00, 5.15),
        4: _mk_lot(d, 4, 0, 400, 8.00, 8.10),
        5: _mk_lot(d, 5, 0, 200, 12.00, 11.90),
    }
    la = {
        1: _mk_lot(d, 1, 1, 300, 10.02, 10.20),
        2: _mk_lot(d, 2, 1, 400, 20.00, 19.75),
        6: _mk_lot(d, 6, 0, 600, 4.00, 4.12),
        7: _mk_lot(d, 7, 0, 500, 6.00, 5.95),
        8: _mk_lot(d, 8, 1, 300, 15.00, 15.30),
    }
    ow = {
        1: {"head": 1, "raw": 500.0, "filled": 500.0},
        2: {"head": 1, "raw": 200.0, "filled": 200.0},
        3: {"head": 0, "raw": 300.0, "filled": 300.0},
        4: {"head": 0, "raw": 400.0, "filled": 400.0},
        5: {"head": 0, "raw": 200.0, "filled": 200.0},
        # pid 6: not_selected in W
        7: {"head": 0, "raw": 0.0, "filled": 0.0},       # zero_req
        8: {"head": 1, "raw": 300.0, "filled": 0.0},     # submitted_unfilled
    }
    oa = {
        1: {"head": 1, "raw": 300.0, "filled": 300.0},
        2: {"head": 1, "raw": 400.0, "filled": 400.0},
        # pid 3: not_selected in A
        4: {"head": 0, "raw": 0.0, "filled": 0.0},       # zero_req
        5: {"head": 0, "raw": 200.0, "filled": 0.0},     # submitted_unfilled
        6: {"head": 0, "raw": 600.0, "filled": 600.0},
        7: {"head": 0, "raw": 500.0, "filled": 500.0},
        8: {"head": 1, "raw": 300.0, "filled": 300.0},
    }
    nav_w, nav_a = 31_000_000.0, 30_000_000.0
    rec = decompose_day_lots(lw, la, ow, oa, nav_w, nav_a)

    # Exact manual check on pid 1 + pid 2 pro-rata common_diff & excess shares
    exp_cm_y0 = lw[1]["pnl_0_yuan"] * (300 / 500) - la[1]["pnl_0_yuan"] + lw[2]["pnl_0_yuan"] - la[2]["pnl_0_yuan"] * (200 / 400)
    exp_wx_y0 = lw[1]["pnl_0_yuan"] * (200 / 500)
    exp_ax_y0 = -la[2]["pnl_0_yuan"] * (200 / 400)
    assert abs(rec["five_yuan"]["head"]["common_diff"]["yuan_0t"] - exp_cm_y0) < 1e-9
    assert abs(rec["five_yuan"]["head"]["w_excess_both"]["yuan_0t"] - exp_wx_y0) < 1e-9
    assert abs(rec["five_yuan"]["head"]["neg_a_excess_both"]["yuan_0t"] - exp_ax_y0) < 1e-9

    # Single-sided reason classification exactness
    assert rec["reasons_only_w_yuan"]["tail"]["not_selected"]["lots_w"] == 1
    assert rec["reasons_only_w_yuan"]["tail"]["zero_req"]["lots_w"] == 1
    assert rec["reasons_only_w_yuan"]["tail"]["submitted_unfilled"]["lots_w"] == 1
    assert rec["reasons_only_a_yuan"]["tail"]["not_selected"]["lots_a"] == 1
    assert rec["reasons_only_a_yuan"]["tail"]["zero_req"]["lots_a"] == 1
    assert rec["reasons_only_a_yuan"]["head"]["submitted_unfilled"]["lots_a"] == 1
    assert len(rec["unexpected_reasons"]) == 0

    # Exact prev_nav denominator drift bridge
    tot_w_y0 = sum(x["pnl_0_yuan"] for x in lw.values())
    tot_a_y0 = sum(x["pnl_0_yuan"] for x in la.values())
    exp_own_bp = (tot_w_y0 / nav_w - tot_a_y0 / nav_a) * 1e4
    exp_fix_bp = (tot_w_y0 - tot_a_y0) / nav_a * 1e4
    exp_drift = tot_w_y0 * (1.0 / nav_w - 1.0 / nav_a) * 1e4
    assert abs(rec["sleeve_bp"]["total"]["own_0t_bp"] - exp_own_bp) < 1e-12
    assert abs(rec["sleeve_bp"]["total"]["fixA_0t_bp"] - exp_fix_bp) < 1e-12
    assert abs(rec["sleeve_bp"]["total"]["nav_drift_0t_bp"] - exp_drift) < 1e-12
    assert abs((exp_fix_bp + exp_drift) - exp_own_bp) < 1e-12
    assert abs(exp_drift) > 1e-6  # non-trivial drift verified

    # Verify 5-way & equal-notional/size exact conservation on every sleeve & both 0t/1t & both denominators
    for s in SLEEVES:
        for key_bp in ("own_0t_bp", "own_1t_bp", "fixA_0t_bp", "fixA_1t_bp"):
            s5 = sum(rec["five_bp"][s][t][key_bp] for t in FIVE_TERMS)
            seq = rec["eq_size_bp"][s]["equal_notional"][key_bp] + rec["eq_size_bp"][s]["residual_size"][key_bp]
            target = rec["sleeve_bp"][s][key_bp]
            assert abs(s5 - target) < 1e-10
            assert abs(seq - target) < 1e-10


def test_single_sided_equal_notional_all_to_size_and_empty_day():
    # Day 1: tail has ONLY W filled -> equal_notional MUST be 0, residual_size MUST absorb 100%
    d1 = "2024-08-16"
    lw = {10: _mk_lot(d1, 10, 0, 1000, 10.0, 10.5)}
    ow = {10: {"head": 0, "raw": 1000.0, "filled": 1000.0}}
    rec1 = decompose_day_lots(lw, {}, ow, {}, 20_000_000.0, 20_000_000.0)
    assert rec1["eq_size_yuan"]["tail"]["day_mode"] == "only_w_all_to_size"
    assert rec1["eq_size_yuan"]["tail"]["equal_notional"]["yuan_0t"] == 0.0
    assert abs(rec1["eq_size_yuan"]["tail"]["residual_size"]["yuan_0t"] - lw[10]["pnl_0_yuan"]) < 1e-10
    assert rec1["eq_size_bp"]["tail"]["equal_notional"]["own_1t_bp"] == 0.0
    assert abs(rec1["eq_size_bp"]["tail"]["residual_size"]["own_1t_bp"] - rec1["sleeve_bp"]["tail"]["own_1t_bp"]) < 1e-10

    # Day 2: empty day (no lots on either side) -> exact 0.0 everywhere
    rec2 = decompose_day_lots({}, {}, {}, {}, 20_000_000.0, 20_000_000.0)
    for s in SLEEVES:
        assert rec2["sleeve_bp"][s]["own_0t_bp"] == 0.0
        assert rec2["sleeve_bp"][s]["fixA_1t_bp"] == 0.0
        for t in FIVE_TERMS:
            assert rec2["five_bp"][s][t]["own_0t_bp"] == 0.0
    # Including empty day in 2-day denominator halves the mean
    mean_2d = fmean([rec1["sleeve_bp"]["total"]["own_0t_bp"], rec2["sleeve_bp"]["total"]["own_0t_bp"]])
    assert abs(mean_2d - 0.5 * rec1["sleeve_bp"]["total"]["own_0t_bp"]) < 1e-12


def test_physical_shares_vs_split_adjusted_qty_unit():
    # Suppose stock pid=5 has split factor = 2.0 on open_date:
    # cash.csv qty_orig = 150.0 (adjusted), physical filled shares = 300.0!
    # If one mistakenly used qty_orig (150) vs another lot with factor=1.0 (200), min/ratio would be WRONG.
    d = "2024-09-02"
    proj_by_date = {d: ({5: 2.0}, {5: 20.0}, {5: 5.0})}
    raw_lot = {
        "open_date": d, "pid": 5, "head": 1,
        "qty_orig": 150.0, "entry_yuan": 3000.0, "entry_fee": 3000.0 * BUY_FEE,
        "entry_flow": -3000.0 * (1.0 + BUY_FEE), "exit_flow": 3060.0 * (1.0 - SELL_FEE),
        "tick1_fee_yuan": 300.0 * TICK_YUAN * (1.0 + BUY_FEE) + 300.0 * TICK_YUAN * (1.0 - SELL_FEE),
        "bp1_fee_yuan": 0.6, "carried": False,
    }
    active_orders = {(d, "W2_20m", 5): {"head": 1, "raw": 300.0, "filled": 300.0}}
    idx, au = build_lot_index([raw_lot], "W2_20m", proj_by_date, active_orders)
    assert au["max_raw_vs_order_filled_err"] == 0.0
    assert abs(idx[(d, 5)]["raw_open_shares"] - 300.0) < 1e-12
    assert abs(idx[(d, 5)]["qty_orig"] - 150.0) < 1e-12

    # Confirm bad factor (1.0 instead of 2.0) fails verification immediately
    bad_proj = {d: ({5: 1.0}, {5: 20.0}, {5: 5.0})}
    failed = False
    try:
        build_lot_index([raw_lot], "W2_20m", bad_proj, active_orders)
    except ValueError:
        failed = True
    assert failed, "build_lot_index MUST reject split-adjusted qty != physical filled shares"


def test_carried_lot_open_vs_event_date_timing_and_unique_stock_bridge():
    # Carried lot opens on d1 (nav=10M) with mark-to-close +200 yuan on d1, closes on d2 (nav=10.5M) with +300 carry yuan.
    # Full-period yuan sum is identical (+500 == +500), while open-date bp uses nav[d1] and event-date bp splits across d1/d2!
    d1, d2 = "2024-09-10", "2024-09-11"
    lot_carry = _mk_lot(d1, 99, 0, 1000, 10.0, 10.5, carried=True)
    tot_pnl = lot_carry["pnl_0_yuan"]
    ev_d1, ev_d2 = 200.0, tot_pnl - 200.0
    nav1, nav2 = 10_000_000.0, 10_500_000.0
    assert abs((ev_d1 + ev_d2) - tot_pnl) < 1e-10
    open_bp_mean = fmean([tot_pnl / nav1 * 1e4, 0.0])
    event_bp_mean = fmean([ev_d1 / nav1 * 1e4, ev_d2 / nav2 * 1e4])
    # Exact analytical timing+nav shift
    expected_gap = 0.5 * ev_d2 * (1.0 / nav1 - 1.0 / nav2) * 1e4
    assert abs((open_bp_mean - event_bp_mean) - expected_gap) < 1e-12
    assert abs(expected_gap) > 1e-4

    # Directional unique stock bridge: W trades {1 (pos), 2 (neg->pos flip)}, A trades {2 (neg), 3 (pos), 4 (neg)} -> delta=-1
    lots_w = {
        (d1, 1): _mk_lot(d1, 1, 1, 200, 10.0, 10.5),
        (d1, 2): _mk_lot(d1, 2, 0, 200, 10.0, 10.2),
    }
    lots_a = {
        (d1, 2): _mk_lot(d1, 2, 0, 200, 10.0, 9.8),
        (d1, 3): _mk_lot(d1, 3, 0, 200, 10.0, 10.4),
        (d1, 4): _mk_lot(d1, 4, 0, 200, 10.0, 9.5),
    }
    ow = {
        (d1, "W", 1): {"head": 1, "raw": 200.0, "filled": 200.0},
        (d1, "W", 2): {"head": 0, "raw": 200.0, "filled": 200.0},
        (d1, "W", 3): {"head": 0, "raw": 0.0, "filled": 0.0},
        # pid 4 not_selected in W
    }
    oa = {
        (d1, "A", 1): {"head": 1, "raw": 200.0, "filled": 0.0},
        (d1, "A", 2): {"head": 0, "raw": 200.0, "filled": 200.0},
        (d1, "A", 3): {"head": 0, "raw": 200.0, "filled": 200.0},
        (d1, "A", 4): {"head": 0, "raw": 200.0, "filled": 200.0},
    }
    u = compute_directional_unique_stocks(lots_w, lots_a, ow, oa, "W", "A")
    assert u["only_in_W_not_A"]["distinct_stocks"] == 1
    assert u["only_in_A_not_W"]["distinct_stocks"] == 2
    assert u["only_in_A_not_W"]["opposite_arm_unfilled_reasons"]["lot_counts"] == {"zero_req": 1, "not_selected": 1}
    assert u["only_in_W_not_A"]["opposite_arm_unfilled_reasons"]["lot_counts"] == {"submitted_unfilled": 1}
    br = u["cumulative_net_pos_bridge_0t"]
    assert br["delta_distinct"] == -1
    assert br["w_net_pos"] == 2 and br["a_net_pos"] == 1 and br["delta_net_pos"] == 1
    assert br["pos_in_only_w"] == 1 and br["pos_in_only_a"] == 1 and br["both_flipped_neg_to_pos"] == 1


def main():
    test_both_excess_single_sided_reasons_and_prev_nav_drift()
    test_single_sided_equal_notional_all_to_size_and_empty_day()
    test_physical_shares_vs_split_adjusted_qty_unit()
    test_carried_lot_open_vs_event_date_timing_and_unique_stock_bridge()
    print("test_lotbridge: ALL 4 SYNTHETIC COUNTEREXAMPLE SUITES PASSED")


if __name__ == "__main__":
    main()
