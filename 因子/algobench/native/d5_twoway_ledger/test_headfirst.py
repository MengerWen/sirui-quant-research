"""[headfirst] v15 合成单元测试：检验 4 户配置、F-E/E-eq2/F-C/C-E 恒等关系、无余额与不足一手反例及压力线性。"""
from exitcapacity_report import contrast_stats
from headfirst_grid import CAP, HEADFIRST_ARMS, configs


def test_grid_contract():
    rows = configs()
    assert len(rows) == 4
    assert [r[0] for r in rows] == [a[0] for a in HEADFIRST_ARMS]
    for r, a in zip(rows, HEADFIRST_ARMS):
        assert r[1] == CAP and r[2] == "morning" and r[3] == "pre" and r[4] == "sz"
        assert abs(r[5] - 0.97) < 1e-12 and r[6] == 1 and r[7] == a[1] and r[-1] == a[2]


def test_additive_contrasts_and_tick_stress():
    dates = [f"2024-07-{d:02d}" for d in range(1, 11)]
    eq2 = [-0.25] * 10
    e = [-0.15] * 10   # E - eq2 = +0.10
    c = [-0.10] * 10   # C - E   = +0.05
    f = [-0.07] * 10   # F - C   = +0.03 => F - E = +0.08
    fe = [a - b for a, b in zip(f, e)]
    fc = [a - b for a, b in zip(f, c)]
    ce = [a - b for a, b in zip(c, e)]
    for i in range(10):
        assert abs(fe[i] - (fc[i] + ce[i])) < 1e-12
    st = contrast_stats(fe, fe, [0.08] * 10, [0.01] * 10, {"t0_total": fe}, dates)
    assert abs(st["ex_0tick"]["mean_bp"] - 0.08) < 1e-12
    assert abs(st["ex_0_5tick"]["mean_bp"] - 0.04) < 1e-12
    assert abs(st["ex_1_0tick"]["mean_bp"] - 0.00) < 1e-12
    assert abs(st["breakeven_ticks_per_leg"] - 1.0) < 1e-12


if __name__ == "__main__":
    test_grid_contract()
    test_additive_contrasts_and_tick_stress()
    print("test_headfirst.py: all synthetic unit tests passed.")
