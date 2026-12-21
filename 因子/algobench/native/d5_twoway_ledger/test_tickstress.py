"""[tickstress] v11 合成测试：物理股数、跨日复权因子拆分、买卖费用一致增量与打平跳数线性性校验。"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from profitbreadth_report import T0Lot
from tickstress_report import BUY_FEE, SELL_FEE, leg_stress_costs, stress_lot_group


def test_leg_stress_fee_consistency_and_price_effect():
    # Low-price stock (5 RMB/share, 2000 physical shares => 10,000 RMB) vs high-price stock (50 RMB/share, 200 physical shares => 10,000 RMB)
    # Same trade value (10,000 RMB) -> IDENTICAL 1bp cost, but 10x DIFFERENT 1-tick cost!
    t1f_lo_b, t1p_lo_b, b1f_lo_b, b1p_lo_b = leg_stress_costs(2000.0, 10000.0, True)
    t1f_hi_b, t1p_hi_b, b1f_hi_b, b1p_hi_b = leg_stress_costs(200.0, 10000.0, True)
    assert abs(t1p_lo_b - 20.0) < 1e-12 and abs(t1p_hi_b - 2.0) < 1e-12
    assert abs(t1f_lo_b - 20.0 * (1.0 + BUY_FEE)) < 1e-12
    assert abs(b1f_lo_b - b1f_hi_b) < 1e-12 and abs(b1p_lo_b - 1.0) < 1e-12

    # Verify exact cashflow derivative on SELL leg: price drops by 0.01 => proceeds drop by raw*0.01, fee drops by raw*0.01*sell_fee
    raw, px = 1000.0, 10.0
    orig_sell_flow = (raw * px) * (1.0 - SELL_FEE)
    new_sell_flow = (raw * (px - 0.01)) * (1.0 - SELL_FEE)
    exact_loss = orig_sell_flow - new_sell_flow
    t1f_s, t1p_s, _, _ = leg_stress_costs(raw, raw * px, False)
    assert abs(t1f_s - exact_loss) < 1e-12
    assert abs(t1p_s - 10.0) < 1e-12


def test_cross_day_split_factor_and_breakeven_linearity():
    """验证跨日除权 (factor_t0=1.0 -> factor_t1=2.0) 时卖出物理股数按发生日因子翻倍，且打平跳数严格线性。"""
    # Adjusted qty q = 500.
    # Open day t0: factor=1.0 -> physical buy = 500 shares @ 20 RMB = 10,000 RMB.
    # Carry sell day t1: 2-for-1 split -> factor=2.0 -> physical sell = 1000 shares @ 10.10 RMB = 10,100 RMB!
    q = 500.0
    raw_buy_t0 = q * 1.0
    raw_sell_t1 = q * 2.0
    b_t1f, b_t1p, b_b1f, b_b1p = leg_stress_costs(raw_buy_t0, 10000.0, True)
    s_t1f, s_t1p, s_b1f, s_b1p = leg_stress_costs(raw_sell_t1, 10100.0, False)
    # Notice: buy 1-tick = 5.00045 RMB, sell 1-tick = 9.9941 RMB (NOT 5 RMB — split doubled physical shares!)
    assert abs(b_t1p - 5.0) < 1e-12 and abs(s_t1p - 10.0) < 1e-12

    lot = T0Lot(
        lot_id=0, open_day=10, open_date="2024-07-15", panel_id=1, head=0, open_prev_nav=1e8,
        entry_q=q, entry_value=10000.0, entry_fee=10000.0 * BUY_FEE,
        entry_flow=-10000.0 * (1.0 + BUY_FEE), rem_q=0.0,
        carry_exit_q=q, carry_exit_value=10100.0, carry_exit_fee=10100.0 * SELL_FEE,
        carry_exit_flow=10100.0 * (1.0 - SELL_FEE), close_day=11,
    )
    lmap = {
        0: dict(
            buy_raw=raw_buy_t0, sell_raw=raw_sell_t1, buy_val=10000.0, sell_val=10100.0,
            tick1_fee=b_t1f + s_t1f, tick1_px=b_t1p + s_t1p,
            bp1_fee=b_b1f + s_b1f, bp1_px=b_b1p + s_b1p,
        )
    }
    card = stress_lot_group([lot], lmap)
    be = card["breakeven_ticks_per_leg_fee"]
    # Verify pnl_0 - be * tick1_fee == 0 identically!
    assert abs(card["pnl_0_yuan"] - be * card["tick1_cost_fee_yuan"]) < 1e-10
    assert abs(card["scenarios"]["tick_0_5_fee"]["net_pnl_yuan"] - (card["pnl_0_yuan"] - 0.5 * card["tick1_cost_fee_yuan"])) < 1e-10
    assert abs(card["scenarios"]["tick_1_0_fee"]["net_pnl_yuan"] - (card["pnl_0_yuan"] - 1.0 * card["tick1_cost_fee_yuan"])) < 1e-10


def main():
    test_leg_stress_fee_consistency_and_price_effect()
    test_cross_day_split_factor_and_breakeven_linearity()
    print("ALL tickstress v11 synthetic unit tests passed.")


if __name__ == "__main__":
    main()
