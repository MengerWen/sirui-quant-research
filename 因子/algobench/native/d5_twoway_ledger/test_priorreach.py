"""[priorreach] v10 合成反例单元测试：
1. 未来才入头部（点时必须判 h=0，事后归因才标 reaches_later）；
2. 曾入选前 2% 但未成交（成交口径判 h=0，入选口径判 h_sel=1）；
3. 历史空与滚动 20 日历史不足（t<20 严格标 r20_ready=False）；
4. 当日更新防泄漏与未来成交/标签扰动严格不变性；
5. 同排名段×事前正申请额中位数两档等额缩放匹配守恒与零额隔离。
"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from priorreach_report import (
    TailSlotRecord,
    assign_point_in_time_groups,
    compute_rank_size_matched_day,
)
from profitbreadth_report import T0Lot


def _mk_slot(t, pid, band="2-3%", req=10000.0, filled=100.0, pnl=50.0):
    lot = None
    if filled > 0:
        lot = T0Lot(
            lot_id=t * 100 + pid, open_day=t, open_date=f"2024-07-{t+1:02d}",
            panel_id=pid, head=0, open_prev_nav=1e8,
            entry_q=filled, entry_value=req, entry_fee=0.0, entry_flow=-req,
            rem_q=0.0, same_day_exit_q=filled, same_day_exit_value=req + pnl,
            same_day_exit_fee=0.0, same_day_exit_flow=req + pnl, close_day=t,
        )
    return TailSlotRecord(
        day_idx=t, date=f"2024-07-{t+1:02d}", panel_id=pid, rank_in_pool=20, rank_band=band,
        prev_nav=1e8, raw_req_shares=100.0 if req > 0 else 0.0, req_yuan=req, alloc_yuan=req,
        filled_shares=filled, entry_yuan=req if filled > 0 else 0.0, lot=lot,
    )


def test_counterexamples_and_future_perturbation_invariance():
    # 25 days; trace stocks 1, 2, 3, 4:
    # - stock 1: in tail on day 1 (unseen up to day 0), then fills in eq2 on day 5 (FUTURE REACH!)
    # - stock 2: selected in eq2 on day 1 (UNFILLED!), then in tail on day 2
    # - stock 3: fills in tail on day 1 AND fills in eq2 on day 2 -> day 1='00', day 2='01', day 3='11'!
    # - stock 4: fills in eq2 on day 0 -> day 1='10', day 21 (rolling 20d=[1..20] excludes day 0!) -> cum='10' vs r20='00'!
    n_days = 25
    eq2_fill = [set() for _ in range(n_days)]
    eq2_sel = [set() for _ in range(n_days)]
    tail_slots = [[] for _ in range(n_days)]

    eq2_fill[0] = {4}
    eq2_sel[0] = {4}
    eq2_sel[1] = {2}       # selected in eq2 on day 1, NOT filled!
    eq2_fill[2] = {3}      # fills in eq2 on day 2 (same day as day 2 tail check -> MUST NOT leak into day 2!)
    eq2_sel[2] = {3}
    eq2_fill[5] = {1}      # future reach on day 5!
    eq2_sel[5] = {1}

    tail_slots[0] = [_mk_slot(0, 1)]
    tail_slots[1] = [_mk_slot(1, 1), _mk_slot(1, 3), _mk_slot(1, 4)]
    tail_slots[2] = [_mk_slot(2, 2), _mk_slot(2, 3)]
    tail_slots[3] = [_mk_slot(3, 3)]
    tail_slots[21] = [_mk_slot(21, 4, filled=0.0)]
    tail_slots[22] = [_mk_slot(22, 4, filled=0.0)]

    a = assign_point_in_time_groups(n_days, eq2_fill, eq2_sel, tail_slots, rolling_window=20)

    # Empty history on day 0 & r20_ready=False for t<20
    assert a[0][1]["cum_ht"] == "00" and a[0][1]["r20_ready"] is False
    assert a[19] == {} and a[21][4]["r20_ready"] is True

    # 1. Future-only reach: stock 1 on day 1 had prior tail fill on day 0 ('01'), MUST NOT see day 5 eq2 fill!
    assert a[1][1]["cum_ht"] == "01" and a[1][1]["cum_h"] == 0

    # 2. Selected in head but unfilled: stock 2 on day 2 MUST have cum_h=0, cum_h_sel=1!
    assert a[2][2]["cum_ht"] == "00" and a[2][2]["cum_h"] == 0 and a[2][2]["cum_h_sel"] == 1 and a[2][2]["cum_sel_ht"] == "10"

    # 3. Same-day update leakage guard: stock 3 fills in eq2 on day 2 -> day 2 MUST still be '01' (NOT '11'), day 3 becomes '11'!
    assert a[1][3]["cum_ht"] == "00"
    assert a[2][3]["cum_ht"] == "01"
    assert a[3][3]["cum_ht"] == "11"

    # 4. Rolling-20d expiration: stock 4 filled eq2 on day 0 and tail on day 1 (day 21 unfilled):
    #    day 1 -> cum='10', r20='10' (r20_ready=False)
    #    day 21 (window [1..20]) -> day 0 eq2 expired, day 1 tail still inside => cum='11', r20='01'!
    #    day 22 (window [2..21]) -> both day 0 eq2 & day 1 tail expired => cum='11', r20='00'!
    assert a[1][4]["cum_ht"] == "10" and a[1][4]["r20_ht"] == "10" and a[1][4]["r20_ready"] is False
    assert a[21][4]["cum_ht"] == "11" and a[21][4]["r20_ht"] == "01" and a[21][4]["r20_ready"] is True
    assert a[22][4]["cum_ht"] == "11" and a[22][4]["r20_ht"] == "00" and a[22][4]["r20_ready"] is True

    # 5. Future perturbation invariance: massively mutate days >= 3 and verify days 0..2 are 100% bit-for-bit identical!
    eq2_fill_p = [set(s) for s in eq2_fill]
    eq2_sel_p = [set(s) for s in eq2_sel]
    for t in range(3, n_days):
        eq2_fill_p[t] = {1, 2, 3, 4, 99}
        eq2_sel_p[t] = {1, 2, 3, 4, 99}
    a_p = assign_point_in_time_groups(n_days, eq2_fill_p, eq2_sel_p, tail_slots, rolling_window=20)
    for t in range(3):
        assert a[t] == a_p[t], f"Future perturbation leaked into day {t}!"


def test_rank_size_matched_scaling_and_zero_req():
    # Band 2-3%: 4 positive-req slots + 1 zero-req slot
    #   low (<= 10000): pid 1 (h=0, req=10000, pnl=+100), pid 2 (h=1, req=5000, pnl=+20) -> M=5000, sc_U=50, sc_S=20, diff=+30
    #   high (> 10000): pid 3 (h=0, req=20000, pnl=-40), pid 4 (h=0, req=30000, pnl=-60) -> only h=0, UNMATCHED!
    #   zero_req: pid 5 (h=1, req=0, filled=0, pnl=0)
    slots = [
        _mk_slot(5, 1, band="2-3%", req=10000.0, filled=100.0, pnl=100.0),
        _mk_slot(5, 2, band="2-3%", req=5000.0,  filled=100.0, pnl=20.0),
        _mk_slot(5, 3, band="2-3%", req=20000.0, filled=100.0, pnl=-40.0),
        _mk_slot(5, 4, band="2-3%", req=30000.0, filled=100.0, pnl=-60.0),
        _mk_slot(5, 5, band="2-3%", req=0.0,     filled=0.0,   pnl=0.0),
    ]
    da = {1: {"cum_h": 0}, 2: {"cum_h": 1}, 3: {"cum_h": 0}, 4: {"cum_h": 0}, 5: {"cum_h": 1}}
    # median of [5000, 10000, 20000, 30000] = 15000 -> low={1,2}, high={3,4}
    m = compute_rank_size_matched_day(slots, da)
    assert m["matched_cells"] == 1 and m["unmatched_cells"] == 1
    assert m["zero_req_slots"] == 1 and m["zero_req_s_slots"] == 1
    assert abs(m["matched_req_yuan_per_side"] - 5000.0) < 1e-9
    assert abs(m["matched_u_pnl_yuan"] - 50.0) < 1e-9
    assert abs(m["matched_s_pnl_yuan"] - 20.0) < 1e-9
    assert abs(m["matched_diff_pnl_yuan"] - 30.0) < 1e-9
    assert abs(m["unmatched_u_req_yuan"] - 50000.0) < 1e-9
    assert abs(m["unmatched_u_pnl_yuan"] - (-100.0)) < 1e-9


def main():
    test_counterexamples_and_future_perturbation_invariance()
    test_rank_size_matched_scaling_and_zero_req()
    print("ALL priorreach v10 synthetic counterexample unit tests passed.")


if __name__ == "__main__":
    main()
