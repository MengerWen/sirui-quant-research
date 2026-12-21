"""[roomtail] v21 Python 合成单元测试：验证四档 V2 网格契约、同态预算恒等式与事后净正股数变化守恒。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from roomtail_grid import ALL_SCALES, configs
from roomtail_report import compute_ex_post_stock_attribution, verify_and_summarize_v2_telemetry


def test_grid_contract():
    rows = configs()
    assert len(rows) == 4
    assert [r[1] for r in rows] == [20_000_000, 30_000_000, 50_000_000, 100_000_000]
    for r in rows:
        assert r[2] == "morning" and r[3] == "pre" and r[4] == "sz" and r[5] == 0.98 and r[7] == 5 and r[-1] == "priority2_roomtailV2"
    assert len(ALL_SCALES) == 4


def test_v2_telemetry_and_stock_delta_conservation():
    v2_arr = [
        {
            "date": "2024-07-01",
            "rt": {
                "tail_extra_pos": 1.0, "tail_orders_positive": 1.0,
                "free_cash_yuan": 1.5e6, "target2_yuan": 4.0e5, "cap3_yuan": 6.0e5,
                "p2_base_cash_yuan": 2.0e5, "uncapped_free_after_base_yuan": 1.3e6,
                "orig_head_cap_yuan": 4.5e5, "u2_head_reserved_yuan": 4.48e5, "u2_head_round_slack_unused_yuan": 2.0e3,
                "tail_extra_cap_yuan": 1.5e5, "tail_cap_yuan": 5.0e5,
                "tail_init_reserved_yuan": 1.2e5, "tail_added_reserved_yuan": 0.29e5,
                "tail_reserved_yuan": 1.49e5, "tail_remaining_slack_yuan": 1.0e3,
                "tail_init_lots": 80.0, "tail_added_lots": 20.0, "tail_total_lots": 100.0,
                "tail_orders": 20.0, "tail_new_from_zero": 5.0, "tail_rounds": 2.0, "active_over_reserved": 0.0,
            },
        },
    ]
    s = verify_and_summarize_v2_telemetry(v2_arr, [True])
    assert s["tail_extra_positive_days"] == 1 and s["tail_orders_positive_days"] == 1 and s["tail_total_lots_sum"] == 100

    # Synthetic ex-post stock attribution check: stock 1 (+100->-10), stock 2 (-20->+50), new stock 3 (+30), new stock 4 (-5)
    u2_maps = {"all": {"0": {1: 100.0, 2: -20.0}, "0.5t": {1: 95.0, 2: -25.0}, "1.0t": {1: 90.0, 2: -30.0}, "1bp": {1: 99.0, 2: -21.0}, "lots": []}}
    v2_lots = [
        {"pid": 1, "entry_yuan": 1000.0, "entry_flow": -1000.0, "exit_flow": 990.0, "tick1_fee_yuan": 5.0, "bp1_fee_yuan": 1.0, "carried": False},
        {"pid": 2, "entry_yuan": 1000.0, "entry_flow": -1000.0, "exit_flow": 1050.0, "tick1_fee_yuan": 5.0, "bp1_fee_yuan": 1.0, "carried": False},
        {"pid": 3, "entry_yuan": 1000.0, "entry_flow": -1000.0, "exit_flow": 1030.0, "tick1_fee_yuan": 5.0, "bp1_fee_yuan": 1.0, "carried": True},
        {"pid": 4, "entry_yuan": 1000.0, "entry_flow": -1000.0, "exit_flow": 995.0, "tick1_fee_yuan": 5.0, "bp1_fee_yuan": 1.0, "carried": False},
    ]
    v2_maps = {
        "all": {"0": {1: -10.0, 2: 50.0, 3: 30.0, 4: -5.0}, "0.5t": {1: -12.5, 2: 47.5, 3: 27.5, 4: -7.5}, "1.0t": {1: -15.0, 2: 45.0, 3: 25.0, 4: -10.0}, "1bp": {1: -11.0, 2: 49.0, 3: 29.0, 4: -6.0}, "lots": v2_lots},
        "tail": {"0": {2: 70.0, 3: 30.0, 4: -5.0}, "0.5t": {}, "1.0t": {}, "1bp": {}, "lots": v2_lots[1:]},
    }
    attr = compute_ex_post_stock_attribution(u2_maps, v2_maps)
    assert attr["unique_new_stocks_only_in_v2_not_u2"]["distinct_stocks"] == 2
    assert attr["unique_new_stocks_only_in_v2_not_u2"]["pos_stocks_0"] == 1
    assert attr["cumulative_net_positive_stock_deltas"]["0"]["delta_net_pos"] == 1
    assert attr["cumulative_net_positive_stock_deltas"]["0"]["flipped_existing_pos_to_neg"] == 1


if __name__ == "__main__":
    test_grid_contract()
    test_v2_telemetry_and_stock_delta_conservation()
    print("test_roomtail.py: all synthetic unit tests passed.")
