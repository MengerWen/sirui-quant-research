"""[lotrestore] v18 Python 合成单元测试：验证 P2 同态恒等式、剩余资金原因拆分与网格契约。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lotrestore_grid import configs
from lotrestore_report import ALL_3_ARMS, verify_and_summarize_p2_identities


def test_grid_contract():
    rows = configs()
    assert len(rows) == 2
    assert [r[0] for r in rows] == ["reservefirstR2_eq2_c2", "lotrestoreP2_eq2_c2"]
    assert rows[0][5] == 0.98 and rows[1][5] == 0.98
    assert rows[0][-1] == "equal_reservefirstR2" and rows[1][-1] == "equal_lotrestoreP2"
    assert len(ALL_3_ARMS) == 3


def test_p2_identities_and_rem_reasons():
    p2_arr = [
        {
            "date": "2024-07-01",
            "lr": {
                "r2_triggered": 1.0, "free_cash_yuan": 3.0e6, "target_yuan": 2.0e6,
                "ref_e2_build_reserved_yuan": 1.6e6, "ref_r2_build_reserved_yuan": 0.4e6, "actual_p2_build_reserved_yuan": 1.0e6,
                "ref_r2_head_cap_yuan": 2.1e6, "actual_p2_head_cap_yuan": 2.1e6,
                "ref_r2_active_reserved_yuan": 1.98e6, "actual_p2_active_reserved_yuan": 1.98e6,
                "t0_reserve_yuan": 2.0e6, "restore_budget_yuan": 0.6e6,
                "eligible_nonhead_gap_yuan": 1.0e6, "head_trimmed_build_excluded_yuan": 0.2e6,
                "restored_build_reserved_yuan": 0.595e6, "remaining_restore_cash_yuan": 0.005e6,
                "remaining_eligible_nonhead_yuan": 0.405e6,
                "rem_reason_exhausted_nonhead_yuan": 0.0, "rem_reason_sublot_price_yuan": 0.005e6,
                "restored_lots": 500.0, "restored_slots": 300.0, "restored_from_zero_slots": 200.0, "restore_rounds": 2.0,
                "same_state_active_fill_diffs": 0.0, "same_state_active_flow_abs_diff": 0.0,
            },
        },
        {
            "date": "2024-07-02",
            "lr": {
                "r2_triggered": 0.0, "free_cash_yuan": 3.5e6, "target_yuan": 2.0e6,
                "ref_e2_build_reserved_yuan": 0.5e6, "ref_r2_build_reserved_yuan": 0.5e6, "actual_p2_build_reserved_yuan": 0.5e6,
                "ref_r2_head_cap_yuan": 1.8e6, "actual_p2_head_cap_yuan": 1.8e6,
                "ref_r2_active_reserved_yuan": 1.79e6, "actual_p2_active_reserved_yuan": 1.79e6,
                "t0_reserve_yuan": 1.8e6, "restore_budget_yuan": 0.0,
                "eligible_nonhead_gap_yuan": 0.0, "head_trimmed_build_excluded_yuan": 0.0,
                "restored_build_reserved_yuan": 0.0, "remaining_restore_cash_yuan": 0.0,
                "remaining_eligible_nonhead_yuan": 0.0,
                "rem_reason_exhausted_nonhead_yuan": 0.0, "rem_reason_sublot_price_yuan": 0.0,
                "restored_lots": 0.0, "restored_slots": 0.0, "restored_from_zero_slots": 0.0, "restore_rounds": 0.0,
                "same_state_active_fill_diffs": 0.0, "same_state_active_flow_abs_diff": 0.0,
            },
        },
    ]
    # Note: make day 0 actual_p2_build_reserved == 0.4e6 + 0.595e6 = 0.995e6!
    p2_arr[0]["lr"]["actual_p2_build_reserved_yuan"] = 0.995e6
    s = verify_and_summarize_p2_identities(p2_arr, [True, True])
    assert s["r2_triggered_days"] == 1 and s["non_triggered_identical_days"] == 1
    assert s["restored_positive_days"] == 1 and s["rem_reason_sublot_price_days"] == 1
    assert abs(s["restored_build_reserved_fee_incl_yuan_sum"] - 0.595e6) < 1e-6


if __name__ == "__main__":
    test_grid_contract()
    test_p2_identities_and_rem_reasons()
    print("test_lotrestore.py: all synthetic unit tests passed.")
