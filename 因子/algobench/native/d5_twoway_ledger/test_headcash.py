"""[headcash] v16 Python 合成单元测试：验证 E3-E2 三段逐日精确桥接恒等、两档头部预算约束拆分与压力口径。"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from headcash_grid import CAP, HEADCASH_RUN_ARMS, configs
from headcash_report import ALL_8_ARMS, summarize_head_constraint
from exitcapacity_report import contrast_stats


def test_grid_contract():
    rows = configs()
    assert len(rows) == 4
    names = [r[0] for r in rows]
    assert names == ["headfirstE_eq2_c2", "headfirstF_p5_c2", "headfirstE_eq2_c3", "headfirstF_p5_c3"]
    assert rows[0][5] == 0.98 and rows[1][5] == 0.98
    assert rows[2][5] == 0.97 and rows[3][5] == 0.97
    assert len(ALL_8_ARMS) == 8


def test_exact_daily_bridge_identity():
    # Synthetic 10-day series with independent opening prev_nav and tick-stress costs
    dates = [f"2024-07-{d:02d}" for d in range(1, 11)]
    b2 = [(-0.4 + 0.05 * i, 0.0) for i in range(10)]
    b3 = [(-0.5 + 0.04 * i, 0.0) for i in range(10)]
    q2 = [(-0.2 + 0.06 * i, 0.12) for i in range(10)]
    q3 = [(-0.25 + 0.07 * i, 0.14) for i in range(10)]
    e2 = [(-0.10 + 0.065 * i, 0.15) for i in range(10)]
    e3 = [(-0.08 + 0.08 * i, 0.18) for i in range(10)]

    for t_mult in (0.0, 0.5, 1.0):
        for i in range(10):
            v = lambda x: x[i][0] - t_mult * x[i][1]
            lhs = v(e3) - v(e2)
            p1 = v(b3) - v(b2)
            p2 = (v(q3) - v(b3)) - (v(q2) - v(b2))
            p3 = (v(e3) - v(q3)) - (v(e2) - v(q2))
            assert abs(lhs - (p1 + p2 + p3)) < 1e-12

    ex0 = [e3[i][0] - e2[i][0] for i in range(10)]
    t1d = [e3[i][1] - e2[i][1] for i in range(10)]
    st = contrast_stats(ex0, ex0, t1d, [0.01] * 10, {"t0_direct": ex0}, dates)
    assert math.isfinite(st["ex_0tick"]["mean_bp"])
    assert abs(st["ex_1_0tick"]["mean_bp"] - (st["ex_0tick"]["mean_bp"] - 0.03)) < 1e-12


def test_head_constraint_decomposition():
    # Day 0: buffer (2.0M) < head_cap (2.5M) => shortfall=0.5M, rounding gap=0.05M, total unfilled=0.55M
    # Day 1: buffer (3.0M) >= head_cap (2.5M) => shortfall=0, rounding gap=0.02M, total unfilled=0.02M
    # Day 2: buffer (3.0M) >= head_cap (2.5M), fully filled => shortfall=0, rounding gap=0, total unfilled=0
    arr = [
        {
            "hf": {
                "buffer_yuan": 2.0e6, "head_cap_yuan": 2.5e6, "buffer_lt_head_cap": 1.0,
                "orig_head_reserved": 1.6e6, "final_head_reserved": 1.95e6, "final_tail_reserved": 0.0,
                "head_added_lots": 35, "head_added_reserved_yuan": 0.35e6,
                "tail_added_lots": 0, "tail_added_reserved_yuan": 0.0,
            },
            "entry_buy": 1.8e6, "buy_spent": 1.800162e6, "head_paid_fee_incl": 1.800162e6, "tail_paid_fee_incl": 0.0,
        },
        {
            "hf": {
                "buffer_yuan": 3.0e6, "head_cap_yuan": 2.5e6, "buffer_lt_head_cap": 0.0,
                "orig_head_reserved": 2.1e6, "final_head_reserved": 2.48e6, "final_tail_reserved": 0.0,
                "head_added_lots": 38, "head_added_reserved_yuan": 0.38e6,
                "tail_added_lots": 0, "tail_added_reserved_yuan": 0.0,
            },
            "entry_buy": 2.3e6, "buy_spent": 2.300207e6, "head_paid_fee_incl": 2.300207e6, "tail_paid_fee_incl": 0.0,
        },
        {
            "hf": {
                "buffer_yuan": 3.0e6, "head_cap_yuan": 2.5e6, "buffer_lt_head_cap": 0.0,
                "orig_head_reserved": 2.5e6, "final_head_reserved": 2.5e6, "final_tail_reserved": 0.0,
                "head_added_lots": 0, "head_added_reserved_yuan": 0.0,
                "tail_added_lots": 0, "tail_added_reserved_yuan": 0.0,
            },
            "entry_buy": 2.4e6, "buy_spent": 2.400216e6, "head_paid_fee_incl": 2.400216e6, "tail_paid_fee_incl": 0.0,
        },
    ]
    res = summarize_head_constraint(arr, [True, True, True])
    assert res["buffer_lt_head_cap_days"] == 1
    assert res["head_not_saturated_days"] == 2
    assert abs(res["head_buffer_shortfall_fee_incl_yuan_sum"] - 0.5e6) < 1e-6
    assert abs(res["head_sublot_rounding_gap_fee_incl_yuan_sum"] - 0.07e6) < 1e-6
    assert abs(res["head_total_unfilled_cap_fee_incl_yuan_sum"] - 0.57e6) < 1e-6
    assert abs(
        (res["head_buffer_shortfall_fee_incl_yuan_sum"] + res["head_sublot_rounding_gap_fee_incl_yuan_sum"])
        - res["head_total_unfilled_cap_fee_incl_yuan_sum"]
    ) < 1e-6


if __name__ == "__main__":
    test_grid_contract()
    test_exact_daily_bridge_identity()
    test_head_constraint_decomposition()
    print("test_headcash.py: all synthetic unit tests passed.")
