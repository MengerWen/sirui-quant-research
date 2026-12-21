"""[cashroom] v20 Python 合成单元测试：验证四档 U2 网格契约与同态预算恒等式。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cashroom_grid import ALL_SCALES, configs
from cashroom_report import p2_arm_name, u2_arm_name, verify_and_summarize_u2_telemetry


def test_grid_contract():
    rows = configs()
    assert len(rows) == 4
    assert [r[1] for r in rows] == [20_000_000, 30_000_000, 50_000_000, 100_000_000]
    for r in rows:
        assert r[2] == "morning" and r[3] == "pre" and r[4] == "sz" and r[5] == 0.98 and r[7] == 2 and r[-1] == "equal_cashroomU2"
    assert len(ALL_SCALES) == 4
    assert p2_arm_name("100m") == "lotrestoreP2_eq2_c2"
    assert p2_arm_name("50m") == "lotrestoreP2_eq2_c2_50m"
    assert u2_arm_name("100m") == "cashroomU2_eq2_c2_100m"


def test_u2_telemetry_identities():
    u2_arr = [
        {
            "date": "2024-07-01",
            "cr": {
                "extra_cap_positive": 1.0, "u2_orders_changed": 1.0,
                "free_cash_yuan": 1.5e6, "target2_yuan": 4.0e5, "cap3_yuan": 6.0e5,
                "p2_base_cash_yuan": 2.0e5, "uncapped_free_after_base_yuan": 1.3e6, "p2_head_cap_yuan": 5.5e5,
                "p2_budget_yuan": 4.0e5, "p2_active_reserved_yuan": 3.98e5, "p2_round_slack_yuan": 2.0e3,
                "extra_budget_cap_yuan": 1.5e5, "u2_budget_yuan": 5.5e5, "u2_active_reserved_yuan": 5.49e5,
                "u2_added_reserved_yuan": 1.51e5, "u2_remaining_slack_yuan": 1.0e3,
                "u2_added_lots": 100.0, "u2_added_slots": 20.0, "u2_new_slots_from_zero": 0.0, "u2_rounds": 5.0,
                "active_over_reserved": 0.0,
            },
        },
        {
            "date": "2024-07-02",
            "cr": {
                "extra_cap_positive": 0.0, "u2_orders_changed": 0.0,
                "free_cash_yuan": 5.0e5, "target2_yuan": 4.0e5, "cap3_yuan": 6.0e5,
                "p2_base_cash_yuan": 2.0e5, "uncapped_free_after_base_yuan": 3.0e5, "p2_head_cap_yuan": 5.5e5,
                "p2_budget_yuan": 3.0e5, "p2_active_reserved_yuan": 2.99e5, "p2_round_slack_yuan": 1.0e3,
                "extra_budget_cap_yuan": 0.0, "u2_budget_yuan": 3.0e5, "u2_active_reserved_yuan": 2.99e5,
                "u2_added_reserved_yuan": 0.0, "u2_remaining_slack_yuan": 1.0e3,
                "u2_added_lots": 0.0, "u2_added_slots": 0.0, "u2_new_slots_from_zero": 0.0, "u2_rounds": 0.0,
                "active_over_reserved": 0.0,
            },
        },
    ]
    s = verify_and_summarize_u2_telemetry(u2_arr, [True, True])
    assert s["extra_cap_positive_days"] == 1 and s["u2_orders_changed_days"] == 1 and s["u2_orders_unchanged_days"] == 1
    assert s["u2_added_lots_sum"] == 100


if __name__ == "__main__":
    test_grid_contract()
    test_u2_telemetry_identities()
    print("test_cashroom.py: all synthetic unit tests passed.")
