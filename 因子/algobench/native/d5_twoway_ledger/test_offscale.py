"""[offscale] v24 Python 合成单元测试：验证三档缺失 B2 网格契约、每日可加桥接恒等式与前 20 日共同拖累归因。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from offscale_grid import ALL_SCALES, MISSING_B2_SCALES, configs
from historylot_report import account_path_metrics
from offscale_report import analyze_warmup20_common_drag, b2_arm_name, verify_daily_additive_bridge


def test_account_path_metrics():
    rows = [
        {"prev_nav": 100, "nav": 80, "ex_bp": 1000, "net_bp": 0},
        {"prev_nav": 80, "nav": 100, "ex_bp": -500, "net_bp": 0},
    ]
    values = account_path_metrics(rows)
    assert abs(values["nav_max_drawdown"] + 0.20) < 1e-12
    assert abs(values["ex_max_drawdown"] + 0.05) < 1e-12
    assert abs(values["cum_ex_excess"] - 0.045) < 1e-12


def test_grid_contract():
    rows = configs()
    assert len(rows) == 3
    assert [r[0] for r in rows] == ["base_only_c2_20m", "base_only_c2_30m", "base_only_c2_50m"]
    assert [r[1] for r in rows] == [20_000_000, 30_000_000, 50_000_000]
    for r in rows:
        assert r[2] == "morning" and r[3] == "pre" and r[4] == "sz" and r[5] == 0.98 and r[7] == 5 and r[-1] == "inactive"
    assert len(MISSING_B2_SCALES) == 3 and len(ALL_SCALES) == 4
    assert b2_arm_name("100m") == "base_only_c2"


def _mk_day(ex, a1, t1, ba, cd, ib, bs, t0d=0.0, t0c=0.0, idx=0.0):
    return {
        "ex_bp": ex,
        "all_tick1_fee_bp": a1,
        "t0_tick1_fee_bp": t1,
        "direct_bp": t0d,
        "carry_bp": t0c,
        "t0_bp": t0d + t0c,
        "base_alpha_bp": ba,
        "cash_drag_bp": cd,
        "im_beta_bp": ib,
        "im_basis_bp": bs,
        "index2000": idx,
        "opening_cash_ratio": 0.02,
        "base_buy": 1000.0,
        "base_fee": 1.0,
        "impact": 0.5,
    }


def test_bridge_and_warmup_drag_attribution():
    dates = [f"2024-07-{d:02d}" for d in range(1, 21)]
    b2, u2, v2, w2 = [], [], [], []
    for i in range(20):
        # Day 5 has large common negative drag (-50bp across all arms); other 19 days positive (+2bp B2, +4bp W2)
        common = -50.0 if i == 5 else 2.0
        b2.append(_mk_day(common, 0.2, 0.0, common, 0.0, 0.0, 0.0))
        u2.append(_mk_day(common + 1.0, 0.5, 0.3, common, 0.0, 0.0, 0.0, 1.0))
        v2.append(_mk_day(common + 1.5, 0.7, 0.5, common, 0.0, 0.0, 0.0, 1.5))
        w2.append(_mk_day(common + 2.0, 0.65, 0.45, common, 0.0, 0.0, 0.0, 2.0))

    br = verify_daily_additive_bridge(b2, u2, v2, w2)
    assert br["max_ex0_bridge_err_bp"] < 1e-12 and br["max_all1t_bridge_err_bp"] < 1e-12

    wa = analyze_warmup20_common_drag(b2, u2, v2, w2, dates)
    assert wa["worst_single_day_by_B2"]["day_idx"] == 5
    assert wa["same_worst_day_flag"] is True
    assert wa["all_20d"]["B2"]["ex0_mean_bp"] < 0.0  # negative with worst common day
    assert wa["ex_worst_single_b2_day_19d"]["B2"]["ex0_mean_bp"] == 2.0  # flips positive ex worst day
    assert abs(wa["ex_worst_single_b2_day_19d"]["W2_minus_B2"]["ex0_mean_bp"] - 2.0) < 1e-12


if __name__ == "__main__":
    test_account_path_metrics()
    test_grid_contract()
    test_bridge_and_warmup_drag_attribution()
    print("test_offscale.py: all synthetic unit tests passed.")
