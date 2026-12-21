"""[reservefirst] v17 Python 合成单元测试：验证双口径压力（T0两腿 vs 含底仓全股票）、建仓挤占分解与网格契约。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reservefirst_grid import configs
from reservefirst_report import ALL_5_ARMS, compute_dual_stress_contrast, summarize_rf_crowding


def test_grid_contract():
    rows = configs()
    assert len(rows) == 2
    assert [r[0] for r in rows] == ["headfirstE_eq2_c2", "reservefirstR2_eq2_c2"]
    assert rows[0][5] == 0.98 and rows[1][5] == 0.98
    assert rows[0][7] == 2 and rows[1][7] == 2
    assert rows[0][-1] == "equal_headfirstE" and rows[1][-1] == "equal_reservefirstR2"
    assert len(ALL_5_ARMS) == 5


def test_dual_stress_no_double_counting():
    dates = [f"2024-07-{d:02d}" for d in range(1, 11)]
    # R2 has higher T0 tick cost (+0.04 bp/d) and slightly higher Base tick cost (+0.02 bp/d => all +0.06 bp/d)
    r2 = []
    e2 = []
    for i, d in enumerate(dates):
        r2.append({
            "date": d, "ex_bp": 0.20, "net_bp": 0.25,
            "direct_bp": 0.30, "carry_bp": 0.0, "t0_bp": 0.30,
            "base_alpha_bp": -0.05, "cash_drag_bp": -0.05, "im_beta_bp": 0.0, "im_basis_bp": 0.05, "im_net_bp": 0.05,
            "future_contracts": 2.0,
            "t0_tick1_fee_bp": 0.24, "t0_bp1_fee_bp": 0.04,
            "all_tick1_fee_bp": 0.36, "all_bp1_fee_bp": 0.06,
            "hf": {"final_head_reserved": 2.0e6},
            "entry_buy": 1.8e6, "exit_sell": 1.8e6, "buy_spent": 1.800162e6,
            "base_buy": 0.5e6, "base_sell": 0.4e6, "cost_yuan": 1200.0, "base_fee": 300.0, "future_fee": 20.0, "impact": 100.0,
        })
        e2.append({
            "date": d, "ex_bp": 0.10, "net_bp": 0.15,
            "direct_bp": 0.20, "carry_bp": 0.0, "t0_bp": 0.20,
            "base_alpha_bp": -0.05, "cash_drag_bp": -0.05, "im_beta_bp": 0.0, "im_basis_bp": 0.05, "im_net_bp": 0.05,
            "future_contracts": 2.0,
            "t0_tick1_fee_bp": 0.20, "t0_bp1_fee_bp": 0.03,
            "all_tick1_fee_bp": 0.30, "all_bp1_fee_bp": 0.045,
            "hf": {"final_head_reserved": 1.5e6},
            "entry_buy": 1.4e6, "exit_sell": 1.4e6, "buy_spent": 1.400126e6,
            "base_buy": 0.5e6, "base_sell": 0.4e6, "cost_yuan": 950.0, "base_fee": 300.0, "future_fee": 20.0, "impact": 80.0,
        })
    res = compute_dual_stress_contrast({"R2": r2, "E2": e2}, "R2", "E2", dates, {"all": [True] * 10})["all"]
    assert abs(res["ex_0tick"]["mean_bp"] - 0.10) < 1e-12
    assert abs(res["t0_two_leg_stress"]["ex_1_0tick"]["mean_bp"] - 0.06) < 1e-12
    assert abs(res["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"] - 0.04) < 1e-12
    assert abs(res["t0_two_leg_stress"]["breakeven_ticks_per_leg"] - 2.5) < 1e-12
    assert abs(res["all_equity_incl_base_stress"]["breakeven_ticks_per_leg"] - (0.10 / 0.06)) < 1e-12


def test_crowding_summary():
    arr = [
        {
            "rf": {
                "triggered": 1.0, "free_cash_yuan": 2.5e6, "target_yuan": 2.0e6,
                "build_requested_yuan": 1.5e6, "ref_build_reserved_yuan": 1.5e6,
                "actual_build_reserved_yuan": 0.5e6, "build_cut_reserved_yuan": 1.0e6,
                "ref_head_cap_yuan": 2.2e6, "actual_head_cap_yuan": 2.25e6, "head_cap_shared_gain_yuan": 0.05e6,
                "shared_build_head_slots": 2.0, "shared_build_head_raw_gain": 500.0,
                "ref_buffer_yuan": 1.0e6, "actual_buffer_yuan": 2.0e6, "need_in_target_yuan": 2.0e6,
                "crowded_in_target_gap_yuan": 1.0e6, "crowded_by_build_yuan": 1.0e6,
                "free_cash_below_need_yuan": 0.0, "beyond_target_need_yuan": 0.2e6,
            },
            "base_buy": 0.45e6, "base_sell": 0.10e6,
        },
        {
            "rf": {
                "triggered": 0.0, "free_cash_yuan": 3.0e6, "target_yuan": 2.0e6,
                "build_requested_yuan": 0.5e6, "ref_build_reserved_yuan": 0.5e6,
                "actual_build_reserved_yuan": 0.5e6, "build_cut_reserved_yuan": 0.0,
                "ref_head_cap_yuan": 1.8e6, "actual_head_cap_yuan": 1.8e6, "head_cap_shared_gain_yuan": 0.0,
                "shared_build_head_slots": 0.0, "shared_build_head_raw_gain": 0.0,
                "ref_buffer_yuan": 2.0e6, "actual_buffer_yuan": 2.0e6, "need_in_target_yuan": 1.8e6,
                "crowded_in_target_gap_yuan": 0.0, "crowded_by_build_yuan": 0.0,
                "free_cash_below_need_yuan": 0.0, "beyond_target_need_yuan": 0.0,
            },
            "base_buy": 0.48e6, "base_sell": 0.12e6,
        },
    ]
    s = summarize_rf_crowding(arr, [True, True])
    assert s["triggered_gap_days"] == 1 and s["no_gap_days"] == 1
    assert s["shared_build_head_interaction_days"] == 1 and s["shared_build_head_slots_sum"] == 2
    assert abs(s["build_cut_reserved_fee_incl_yuan_sum"] - 1.0e6) < 1e-6
    assert abs(s["beyond_target_need_fee_incl_yuan_sum"] - 0.2e6) < 1e-6


if __name__ == "__main__":
    test_grid_contract()
    test_dual_stress_no_double_counting()
    test_crowding_summary()
    print("test_reservefirst.py: all synthetic unit tests passed.")
