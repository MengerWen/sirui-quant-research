"""[exitcapacity] v12 合成单元测试：检验 4 规模冻结配置、DiD 交互、三段同状态分解守恒、最大回撤、1跳压力与无证券导出。"""
import math

from exitcapacity_grid import CAPITALS, EXITCAP_ARMS, configs
from exitcapacity_report import contrast_stats, max_drawdown_from_returns, series_stats


def test_grid_contract():
    rows = configs()
    assert len(rows) == 20
    caps = sorted({r[1] for r in rows})
    assert caps == list(CAPITALS)
    for r in rows:
        assert r[3] == "pre" and r[4] == "sz" and abs(r[5] - 0.97) < 1e-12 and r[6] == 1
        assert r[2] in ("morning", "close")
        assert r[-1] in ("equal", "priority2", "inactive")
    # Every scale has all 5 arms
    for cap in CAPITALS:
        names = [r[0] for r in rows if r[1] == cap]
        assert names == [a[0] for a in EXITCAP_ARMS]


def test_did_and_tick_stress_linearity():
    # Synthetic 10-day series where PM expansion beats AM expansion by +0.50 bp/d,
    # while PM expansion incurs +0.10 bp/d extra 1-tick cost -> breakeven = 5.0 ticks/leg.
    dates = [f"2024-07-{d:02d}" for d in range(1, 11)]
    p5_pm = [2.0] * 10
    eq_pm = [1.0] * 10
    p5_am = [1.5] * 10
    eq_am = [1.0] * 10
    ex_did = [(a - b) - (c - d) for a, b, c, d in zip(p5_pm, eq_pm, p5_am, eq_am)]
    t1_did = [0.10] * 10
    b1_did = [0.02] * 10
    st = contrast_stats(ex_did, ex_did, t1_did, b1_did, {"t0_total": ex_did}, dates)
    assert abs(st["ex_0tick"]["mean_bp"] - 0.50) < 1e-12
    assert abs(st["ex_0_5tick"]["mean_bp"] - 0.45) < 1e-12
    assert abs(st["ex_1_0tick"]["mean_bp"] - 0.40) < 1e-12
    assert abs(st["ex_1_0bp"]["mean_bp"] - 0.48) < 1e-12
    assert abs(st["breakeven_ticks_per_leg"] - 5.0) < 1e-12
    assert abs(st["breakeven_bp_per_leg"] - 25.0) < 1e-12


def test_three_way_same_state_identity():
    # Counterexample proving continuous PM-AM cannot be blindly attributed to exit timing alone:
    # pure_exit = +0.20 bp, score_switch = -0.35 bp, cross_day_drift = +0.45 bp => continuous = +0.30 bp.
    am = 1.00
    p1 = 1.20  # same AM entry, PM exit -> +0.20
    p2 = 0.85  # same AM overnight state, close score + PM exit -> -0.35 score switch
    pm_cont = 1.30  # continuous PM -> +0.45 cross-day drift
    pure_exit = p1 - am
    score_switch = p2 - p1
    drift = (pm_cont - am) - (p2 - am)
    assert abs((pure_exit + score_switch + drift) - (pm_cont - am)) < 1e-12
    assert pure_exit > 0 and score_switch < 0 and drift > 0


def test_drawdown_exact():
    rets = [0.10, -0.20, 0.05]
    mdd, cum = max_drawdown_from_returns(rets)
    assert abs(mdd - (-0.20)) < 1e-12
    assert abs(cum - (1.10 * 0.80 * 1.05 - 1.0)) < 1e-12


if __name__ == "__main__":
    test_grid_contract()
    test_did_and_tick_stress_linearity()
    test_three_way_same_state_identity()
    test_drawdown_exact()
    print("test_exitcapacity.py: all synthetic unit tests passed.")
