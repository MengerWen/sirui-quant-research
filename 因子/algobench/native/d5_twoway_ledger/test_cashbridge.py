"""[cashbridge] v8 Python 合成测试：冻结矩阵、桥接恒等式、HAC5 与回撤计算校验。"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from cashbridge_grid import CASHBRIDGE_ARMS, configs
from cashbridge_report import compute_bridge_contrasts, excess_drawdown


def test_grid_contract():
    rows = configs()
    assert len(rows) == 4
    assert [r[0] for r in rows] == [a[0] for a in CASHBRIDGE_ARMS]
    assert [r[5] for r in rows] == [0.98, 0.98, 0.97, 0.97]
    assert [r[-1] for r in rows] == ["priority2", "inactive", "priority2", "inactive"]
    for r in rows:
        assert r[1] == 100_000_000 and r[6] == 1 and r[7] == 5


def test_bridge_identity_and_did():
    """合成 4 账户日频序列，验证 (3%开-2%开) == (3%关-2%关) + [(3%开-3%关)-(2%开-2%关)] 精确成立。"""
    def mk_rows(ex_list, t0_list, cash_list, base_list, im_list, bas_list):
        out = []
        for k in range(len(ex_list)):
            m = 7 + (k // 20)
            d = (k % 20) + 1
            out.append(dict(
                date=f"2024-{m:02d}-{d:02d}",
                ex=ex_list[k] / 1e4,
                net=(ex_list[k] + bas_list[k]) / 1e4,
                t0_bp=t0_list[k],
                direct_bp=t0_list[k] * 0.8,
                carry_bp=t0_list[k] * 0.2,
                cash_bp=cash_list[k],
                base_bp=base_list[k],
                im_beta_bp=im_list[k],
                basis_bp=bas_list[k],
            ))
        return out

    n = 60
    c2_off = mk_rows([0.1 * ((i % 5) - 2) for i in range(n)], [0.0]*n, [-0.5]*n, [0.2]*n, [0.3]*n, [0.1]*n)
    c3_off = mk_rows([0.1 * ((i % 5) - 2) - 0.15 for i in range(n)], [0.0]*n, [-0.75]*n, [0.2]*n, [0.4]*n, [0.15]*n)
    c2_on  = mk_rows([0.1 * ((i % 5) - 2) + 0.50 for i in range(n)], [0.50]*n, [-0.5]*n, [0.2]*n, [0.3]*n, [0.1]*n)
    c3_on  = mk_rows([0.1 * ((i % 5) - 2) - 0.15 + 0.72 for i in range(n)], [0.72]*n, [-0.75]*n, [0.2]*n, [0.4]*n, [0.15]*n)

    br = compute_bridge_contrasts(c2_on, c2_off, c3_on, c3_off)
    assert br["max_bridge_identity_err"] < 1e-12
    assert abs(br["c3_on_minus_off"]["ex"] - 0.72) < 1e-12
    assert abs(br["c2_on_minus_off"]["ex"] - 0.50) < 1e-12
    assert abs(br["c3_off_minus_c2_off"]["ex"] - (-0.15)) < 1e-12
    assert abs(br["did_c3_minus_c2"]["ex"] - 0.22) < 1e-12
    assert abs(br["c3_on_minus_c2_on"]["ex"] - (-0.15 + 0.22)) < 1e-12
    assert br["c3_on_minus_off"]["positive_days"] == n
    assert br["c3_on_minus_off"]["months"] == 3


def test_excess_drawdown():
    dd = excess_drawdown([0.10, -0.20, 0.05])
    # peak=1.10, trough=1.10*0.80=0.88 => dd = 0.88/1.10 - 1 = -0.20
    assert abs(dd - (-0.20)) < 1e-12


def main():
    test_grid_contract()
    test_bridge_identity_and_did()
    test_excess_drawdown()
    print("ALL cashbridge v8 Python unit tests passed.")


if __name__ == "__main__":
    main()
