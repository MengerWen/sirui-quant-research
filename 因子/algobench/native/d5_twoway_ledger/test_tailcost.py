"""[tailcost] v22 合成反例单元测试：未来投毒、20日边界与过期、无共同支持、零申请、中位并列归低、缺失参考价隔离、未成交正申请保留与日表守恒。"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tailcost_report import (
    V2TailSlot,
    _matched_day_contrast,
    assign_day_cost_layers,
    assign_rolling_head_roster_hn,
)


def _slot(t, pid, band="2-3%", req=10000.0, raw=1000.0, ref=10.0, filled=1000.0, pnl0=100.0, tick1=20.0):
    return V2TailSlot(
        day_idx=t, date=f"2024-07-{t+1:02d}", panel_id=pid, rank_band=band,
        prev_nav=1.0e8, raw_req_shares=raw, req_yuan=req, limit_yuan=ref * 1.1,
        ref_price_yuan=ref, filled_shares=filled, entry_yuan_ex_fee=filled * ref,
        net_pnl_0_yuan=pnl0 if filled > 0 else 0.0, tick1_fee_yuan=tick1 if filled > 0 else 0.0,
        bp1_fee_yuan=1.0 if filled > 0 else 0.0, carried=False,
    )


def test_future_poison_and_20d_boundary():
    # 25 days; stock 10 enters head ONLY on day 0 -> H on days 1..20 (t-20<=0), EXPIRED to N on day 21!
    # Stock 20 enters head ONLY on day 22 (future relative to day 20) -> MUST be N on days 0..22, H on day 23!
    n = 25
    head = [set() for _ in range(n)]
    head[0] = {10}
    head[22] = {20}
    tslots = [[_slot(t, 10), _slot(t, 20)] for t in range(n)]
    res1 = assign_rolling_head_roster_hn(n, head, tslots, window=20)
    assert res1[0][10] == ("N", False)   # day 0 freeze BEFORE update
    assert res1[19][10] == ("H", False)  # day 19 still warmup (<20)
    assert res1[20][10] == ("H", True)   # day 20 ready, lookback [0..19] includes day 0!
    assert res1[21][10] == ("N", True)   # day 21 lookback [1..20] EXPIRES day 0!
    assert res1[22][20] == ("N", True)   # same-day head does NOT leak into day 22!
    assert res1[23][20] == ("H", True)   # day 23 sees day 22!

    # Future poison: mutate days 21..24 head rosters arbitrarily -> days 0..21 MUST stay 100% unchanged!
    head_poison = [set(s) for s in head]
    for t in range(21, n):
        head_poison[t] = {10, 20, 99}
    res2 = assign_rolling_head_roster_hn(n, head_poison, tslots, window=20)
    for t in range(22):
        assert res2[t] == res1[t], f"Future poison leaked to day {t}"


def test_median_tie_zero_req_missing_ref():
    # Pos-req valid slots with ref = 20 (5bp), 10 (10bp), 10 (10bp), 5 (20bp) -> median = 10bp!
    # Exact tie (10bp == median) MUST be assigned to "low"!
    # Zero-req slot (ref=1 -> 100bp) MUST NOT affect median!
    # Missing-ref slot (ref=NaN) MUST be isolated as "missing_ref"!
    day_s = [
        _slot(20, 1, ref=20.0),
        _slot(20, 2, ref=10.0),
        _slot(20, 3, ref=10.0),
        _slot(20, 4, ref=5.0),
        _slot(20, 5, req=0.0, raw=0.0, ref=1.0, filled=0.0),
        _slot(20, 6, req=10000.0, raw=1000.0, ref=math.nan, filled=0.0),
    ]
    med, lmap = assign_day_cost_layers(day_s)
    assert abs(med - 10.0) < 1e-12
    assert lmap[1] == "low" and lmap[2] == "low" and lmap[3] == "low" and lmap[4] == "high"
    assert lmap[5] == "zero_req" and lmap[6] == "missing_ref"


def test_no_common_support_and_equal_scaling_with_unfilled():
    # Cell ("2-3%", "low"): H has 2 slots (1 filled: req=10000, pnl0=+200, tick1=40; 1 UNFILLED: req=10000, pnl=0) => r_H=20000, p0_H=200
    #                       N has 1 filled slot (req=10000, pnl0=+50, tick1=10) => r_N=10000, p0_N=50
    # Equal-scaled by min(20000, 10000) = 10000:
    #   H scaled 0t = 200 * (10000/20000) = 100; N scaled 0t = 50 => diff_0t = +50 / 1e8 * 1e4 = +0.005 bp!
    #   H scaled 1t = (200-40) * 0.5 = 80; N scaled 1t = 50-10 = 40 => diff_1t = +40 / 1e8 * 1e4 = +0.004 bp!
    # Cell ("3-4%", "high"): ONLY H (no common support!) => unmatched_left_pnl0 = +300!
    s_h1 = _slot(20, 1, band="2-3%", req=10000.0, ref=20.0, filled=500.0, pnl0=200.0, tick1=40.0)
    s_h2 = _slot(20, 2, band="2-3%", req=10000.0, ref=20.0, filled=0.0, pnl0=0.0, tick1=0.0)
    s_n1 = _slot(20, 3, band="2-3%", req=10000.0, ref=20.0, filled=500.0, pnl0=50.0, tick1=10.0)
    s_h3 = _slot(20, 4, band="3-4%", req=15000.0, ref=5.0, filled=1000.0, pnl0=300.0, tick1=20.0)
    s_z = _slot(20, 5, band="4-5%", req=0.0, raw=0.0, ref=10.0, filled=0.0)
    day_s = [s_h1, s_h2, s_n1, s_h3, s_z]
    hmap = {1: ("H", True), 2: ("H", True), 3: ("N", True), 4: ("H", True), 5: ("N", True)}
    _, cmap = assign_day_cost_layers(day_s)

    r = _matched_day_contrast(
        day_s, 1.0e8,
        strata_fn=lambda s: (s.rank_band, cmap[s.panel_id]) if cmap[s.panel_id] in ("low", "high") else None,
        side_fn=lambda s: hmap[s.panel_id][0],
        left_val="H", right_val="N",
    )
    assert r["matched_cells"] == 1 and r["unmatched_cells"] == 1 and r["zero_req_slots"] == 1
    assert abs(r["matched_req_per_side_yuan"] - 10000.0) < 1e-9
    assert abs(r["unmatched_left_pnl0_yuan"] - 300.0) < 1e-9
    assert abs(r["diff_0t_bp"] - 0.005) < 1e-12
    assert abs(r["diff_1t_bp"] - 0.004) < 1e-12


if __name__ == "__main__":
    test_future_poison_and_20d_boundary()
    test_median_tie_zero_req_missing_ref()
    test_no_common_support_and_equal_scaling_with_unfilled()
    print("test_tailcost.py: all synthetic counterexample tests passed.")
