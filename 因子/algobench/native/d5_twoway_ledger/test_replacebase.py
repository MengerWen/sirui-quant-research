"""[replacebase] v25 Python 合成单元测试：验证三档缺失 A2 网格契约、真实 NAV 高水位回撤独立核验（绝不与累计互换）与三段恒等式。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replacebase_grid import ALL_SCALES, MISSING_A2_SCALES, configs
from replacebase_report import (
    verify_replacebase_daily_identity,
    verify_true_nav_high_watermark_and_path_metrics,
)


def test_grid_contract():
    rows = configs()
    assert len(rows) == 3
    assert [r[0] for r in rows] == ["priority2_5_c2_20m", "priority2_5_c2_30m", "priority2_5_c2_50m"]
    assert [r[1] for r in rows] == [20_000_000, 30_000_000, 50_000_000]
    for r in rows:
        assert r[2] == "morning" and r[3] == "pre" and r[4] == "sz" and r[5] == 0.98 and r[7] == 5 and r[-1] == "priority2"
    assert len(MISSING_A2_SCALES) == 3 and len(ALL_SCALES) == 4


def test_true_nav_high_watermark_and_non_swapped_cum_mdd():
    # Path: NAV goes 100 -> 110 -> 99 (dd = 99/110 - 1 = -10%) -> 120 (cum positive!);
    # Ex-basis excess goes +50bp -> -200bp (dd = -2%) -> +300bp (cum_ex > 0, ex_dd < 0!)
    rows = [
        {"prev_nav": 100.0, "nav": 110.0, "ex_bp": 50.0},
        {"prev_nav": 110.0, "nav": 99.0,  "ex_bp": -200.0},
        {"prev_nav": 99.0,  "nav": 120.0, "ex_bp": 300.0},
    ]
    pm, err = verify_true_nav_high_watermark_and_path_metrics(rows)
    assert err < 1e-12
    assert abs(pm["nav_max_drawdown"] - (99.0 / 110.0 - 1.0)) < 1e-12
    assert pm["ex_max_drawdown"] < -0.019 and pm["cum_ex_excess"] > 0.014
    assert pm["ex_max_drawdown"] < 0.0 < pm["cum_ex_excess"]  # strictly never swapped!


def test_three_leg_identity():
    def _mk(ex, a1, d=0.0):
        return {
            "ex_bp": ex, "all_tick1_fee_bp": a1,
            "direct_bp": d, "carry_bp": 0.0, "t0_bp": d,
            "base_alpha_bp": ex - d, "cash_drag_bp": 0.0, "im_beta_bp": 0.0, "im_basis_bp": 0.0,
        }

    w2 = [_mk(1.2, 0.5, 1.0), _mk(-0.3, 0.4, 0.2)]
    a3 = [_mk(0.9, 0.6, 0.8), _mk(-0.5, 0.5, 0.1)]
    a2 = [_mk(0.8, 0.4, 0.7), _mk(-0.4, 0.3, 0.15)]
    b2 = [_mk(-0.2, 0.1, 0.0), _mk(-0.6, 0.1, 0.0)]
    b3 = [_mk(-0.4, 0.12, 0.0), _mk(-0.7, 0.12, 0.0)]
    chk = verify_replacebase_daily_identity(w2, a3, a2, b2, b3)
    assert chk["max_ex0_identity_err_bp"] < 1e-12
    assert chk["max_all1t_identity_err_bp"] < 1e-12
    assert chk["max_component_identity_err_bp"] < 1e-12


if __name__ == "__main__":
    test_grid_contract()
    test_true_nav_high_watermark_and_non_swapped_cum_mdd()
    test_three_leg_identity()
    print("test_replacebase.py: all synthetic unit tests passed.")
