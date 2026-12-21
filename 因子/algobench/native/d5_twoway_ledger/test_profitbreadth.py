"""[profitbreadth] v9 Python 合成测试：三户桥接恒等式、逐笔 lot 净损益守恒、防跨 154 边界泄露与集中度核验。"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from profitbreadth_report import (
    T0Lot,
    compute_three_arm_bridge,
    first154_to_second154_stability,
    summarize_stock_group,
)


def test_three_arm_bridge_identities():
    """验证 (head + tail_exp == on_off) 与 (head_did + tail_exp_did == total_did) 在全部 7 分段精确成立。"""
    dates = []
    for i in range(58):
        dates.append(f"2024-07-{i+1:02d}" if i < 23 else f"2024-08-{i-22:02d}" if i < 45 else f"2024-09-{i-44:02d}")
    dates.extend(["2024-09-24", "2024-09-25", "2024-09-26", "2024-09-27", "2024-09-30", "2024-10-08"])
    for i in range(244):
        m = 1 + (i // 22)
        d = (i % 22) + 1
        dates.append(f"2025-{m:02d}-{d:02d}")
    assert len(dates) == 308

    def mk(ex_off, t0_off, cash_off):
        arr = []
        for k, d in enumerate(dates):
            noise = 0.05 * ((k % 7) - 3)
            ex = ex_off + noise
            arr.append(dict(
                date=d, ex=ex / 1e4, net=(ex + 0.2) / 1e4,
                t0_bp=t0_off, direct_bp=t0_off * 1.05, carry_bp=-t0_off * 0.05,
                cash_bp=cash_off, base_bp=-0.15, im_beta_bp=0.05, basis_bp=0.20,
            ))
        return arr

    accounts = {
        "base_only_c2":   mk(-0.80, 0.00, -0.50),
        "equal_2_c2":     mk(-0.40, 0.40, -0.50),
        "priority2_5_c2": mk(-0.25, 0.55, -0.50),
        "base_only_c3":   mk(-0.90, 0.00, -0.70),
        "equal_2_c3":     mk(-0.45, 0.45, -0.70),
        "priority2_5_c3": mk(-0.18, 0.72, -0.70),
    }
    br = compute_three_arm_bridge(accounts)
    for sn in ("dev_308", "first_154", "second_154", "dev_ex20_ex924", "eval_248", "other_188", "old_last60"):
        s = br[sn]
        assert s["max_identity_err"] < 1e-12
        assert abs(s["c3_tail_exp"]["ex"] - 0.27) < 1e-12
        assert abs(s["c2_tail_exp"]["ex"] - 0.15) < 1e-12
        assert abs(s["tail_exp_did"]["ex"] - 0.12) < 1e-12
        assert abs(s["c3_head"]["ex"] + s["c3_tail_exp"]["ex"] - s["c3_on_minus_off"]["ex"]) < 1e-12
        assert abs(s["head_did"]["ex"] + s["tail_exp_did"]["ex"] - s["total_did"]["ex"]) < 1e-12


def test_lot_pnl_and_cross154_isolation():
    """验证含费用/顺延/期末未平的 lot 净损益守恒，且跨 154 边界仓位绝不泄露入前 154 分类。"""
    # Lot 0 (stock 1): opened day 10, closed day 10 (matured in first 154), net +100
    l0 = T0Lot(0, 10, "2024-07-15", 1, 0, 1e8, 100.0, 1000.0, 0.09, -1000.09, 0.0,
               same_day_exit_q=100.0, same_day_exit_value=1100.75, same_day_exit_fee=0.66, same_day_exit_flow=1100.09,
               close_day=10)
    # Lot 1 (stock 2): opened day 153, closed day 155 (CROSS BOUNDARY! Must NOT enter first154_matured_pos!)
    l1 = T0Lot(1, 153, "2025-02-20", 2, 0, 1e8, 100.0, 1000.0, 0.09, -1000.09, 0.0,
               carry_exit_q=100.0, carry_exit_value=1200.80, carry_exit_fee=0.71, carry_exit_flow=1200.09,
               close_day=155)
    # Lot 2 (stock 1): reappeared day 200, closed day 200, net -40
    l2 = T0Lot(2, 200, "2025-04-20", 1, 0, 1e8, 100.0, 1000.0, 0.09, -1000.09, 0.0,
               same_day_exit_q=100.0, same_day_exit_value=960.65, same_day_exit_fee=0.56, same_day_exit_flow=960.09,
               close_day=200)
    # Lot 3 (stock 3): new in second 154, unclosed at day 307 (terminal MTM +50)
    l3 = T0Lot(3, 307, "2025-09-30", 3, 0, 1e8, 100.0, 1000.0, 0.09, -1000.09, 100.0,
               terminal_mtm_q=100.0, terminal_mtm_value=1050.09, close_day=-1)
    # Lot 4 (stock 4): matured in first 154 (-50), did NOT reappear in second 154
    l4 = T0Lot(4, 20, "2024-07-29", 4, 0, 1e8, 100.0, 1000.0, 0.09, -1000.09, 0.0,
               same_day_exit_q=100.0, same_day_exit_value=950.65, same_day_exit_fee=0.56, same_day_exit_flow=950.09,
               close_day=20)

    lots = [l0, l1, l2, l3, l4]
    assert abs(l0.total_net_pnl - 100.0) < 1e-9
    assert abs(l1.total_net_pnl - 200.0) < 1e-9 and abs(l1.direct_pnl) < 1e-9
    assert abs(l2.total_net_pnl - (-40.0)) < 1e-9
    assert abs(l3.total_net_pnl - 50.0) < 1e-9 and abs(l3.terminal_mtm_pnl - 50.0) < 1e-9
    assert abs(l4.total_net_pnl - (-50.0)) < 1e-9

    st = first154_to_second154_stability(lots)
    assert st["matured_first154_lots"] == 2
    assert st["cross_boundary_lots"] == 1 and abs(st["cross_boundary_pnl_yuan"] - 200.0) < 1e-9
    assert st["classes"]["first154_matured_pos"]["first154_stocks"] == 1
    assert st["classes"]["first154_matured_pos"]["reappeared_in_second154"] == 1
    assert st["classes"]["first154_matured_neg"]["not_reappeared_in_second154"] == 1
    assert st["classes"]["first154_cross_boundary_only"]["first154_stocks"] == 1
    assert st["classes"]["second154_new_not_in_first154"]["reappeared_in_second154"] == 1
    assert abs(st["second154_total_pnl_yuan"] - 10.0) < 1e-9  # -40 + 50

    grp = summarize_stock_group(lots, total_portfolio_t0_yuan=260.0)
    assert grp["n_stocks"] == 4 and grp["pos_stocks"] == 3 and grp["neg_stocks"] == 1
    assert abs(grp["concentration"]["top1_pnl_yuan"] - 200.0) < 1e-9


def main():
    test_three_arm_bridge_identities()
    test_lot_pnl_and_cross154_isolation()
    print("ALL profitbreadth v9 Python unit tests passed.")


if __name__ == "__main__":
    main()
