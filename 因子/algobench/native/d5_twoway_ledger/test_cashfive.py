"""[cashfive] v13 合成单元测试：验证 8 户冻结配置、5%减3%三段恒等拆解（0/0.5/1跳与1bp）及头尾稀释反例。"""
from cashfive_grid import CAP, CASHFIVE_ARMS, configs
from exitcapacity_report import contrast_stats


def test_grid_contract():
    rows = configs()
    assert len(rows) == 8
    assert [r[0] for r in rows] == [a[0] for a in CASHFIVE_ARMS]
    for r, a in zip(rows, CASHFIVE_ARMS):
        assert r[1] == CAP and r[2] == "morning" and r[3] == "pre" and r[4] == "sz" and r[6] == 1
        assert abs(r[5] - a[2]) < 1e-12 and r[7] == a[3] and r[-1] == a[4]


def test_3part_identity_with_tick_stress():
    # Counterexample where intraday expansion improves at 5% cash (+0.20 + 0.15 = +0.35),
    # yet base/cash tier drag (-0.50) outweighs it => net primary = -0.15 bp/d!
    dates = [f"2024-07-{d:02d}" for d in range(1, 11)]
    base_c3 = [-0.80] * 10
    eq2_c3 = [-0.20] * 10
    p5_c3 = [-0.10] * 10
    base_c5 = [-1.30] * 10  # tier drag = -0.50
    eq2_c5 = [-0.50] * 10   # head ON-OFF: c5=+0.80 vs c3=+0.60 => +0.20
    p5_c5 = [-0.25] * 10    # tail exp: c5=+0.25 vs c3=+0.10 => +0.15

    t1_c3_eq2, t1_c3_p5 = [0.20] * 10, [0.28] * 10
    t1_c5_eq2, t1_c5_p5 = [0.25] * 10, [0.40] * 10

    prim = [a - b for a, b in zip(p5_c5, p5_c3)]
    part1 = [a - b for a, b in zip(base_c5, base_c3)]
    part2 = [(a - b) - (c - d) for a, b, c, d in zip(eq2_c5, base_c5, eq2_c3, base_c3)]
    part3 = [(a - b) - (c - d) for a, b, c, d in zip(p5_c5, eq2_c5, p5_c3, eq2_c3)]

    t1_prim = [a - b for a, b in zip(t1_c5_p5, t1_c3_p5)]
    t1_p1 = [0.0] * 10
    t1_p2 = [a - b for a, b in zip(t1_c5_eq2, t1_c3_eq2)]
    t1_p3 = [(a - b) - (c - d) for a, b, c, d in zip(t1_c5_p5, t1_c5_eq2, t1_c3_p5, t1_c3_eq2)]

    for i in range(10):
        assert abs(prim[i] - (part1[i] + part2[i] + part3[i])) < 1e-12
        assert abs(t1_prim[i] - (t1_p1[i] + t1_p2[i] + t1_p3[i])) < 1e-12

    st_prim = contrast_stats(prim, prim, t1_prim, [0.02] * 10, {"t0_total": prim}, dates)
    assert abs(st_prim["ex_0tick"]["mean_bp"] - (-0.15)) < 1e-12
    assert abs(st_prim["ex_1_0tick"]["mean_bp"] - (-0.27)) < 1e-12


if __name__ == "__main__":
    test_grid_contract()
    test_3part_identity_with_tick_stress()
    print("test_cashfive.py: all synthetic unit tests passed.")
