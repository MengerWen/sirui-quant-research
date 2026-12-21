"""[flowaccount] v7 Part A 单元测试：纯特征分组未来 NaN/打乱不变性、与 v5/v6 同秩对拍、无约束报价转移与二进制往返。"""
import pathlib
import sys
import tempfile

import numpy as np

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from dev_window_flowaccount_groups import (
    REASON_MAPPED,
    REASON_MISSING_ORDERSIZE,
    assign_s_quintiles_feature_only,
    read_flowgroups_bin,
    unconstrained_tail_quote_transfer_day,
    write_flowgroups_bin,
)
from dev_window_flowbreadth import partial_midrank_corr_day


def test_feature_only_future_nan_and_shuffle_invariance():
    """未来收益 y 置 NaN 或完全随机打乱，纯特征分组必须逐位不变；且在 y 全有限时与 v5/v6 完全一致。"""
    rng = np.random.default_rng(20261221)
    n = 150
    stock_ids = np.arange(100, 100 + n, dtype=np.int64)
    d4b = rng.normal(size=n)
    log1p_m = rng.uniform(1.0, 6.0, size=n)
    icnt = rng.uniform(-1.0, 1.0, size=n)
    s = 0.4 * icnt + rng.normal(scale=0.5, size=n)
    # Inject ties and missing ordersize rows
    s[5:8] = s[5]
    s[10] = np.nan
    s[20] = np.nan

    res_fg = assign_s_quintiles_feature_only(s, d4b, log1p_m, icnt, stock_ids)
    assert res_fg["valid"] is True
    assert res_fg["valid_n"] == n - 2
    assert res_fg["q_labels"][10] == 0 and res_fg["q_labels"][20] == 0
    assert set(res_fg["q_labels"][res_fg["valid_mask"]].tolist()) == {1, 2, 3, 4, 5}

    # Exact parity with v5/v6 partial_midrank_corr_day when y is finite
    y_clean = rng.normal(scale=40.0, size=n)
    res_v5 = partial_midrank_corr_day(s, y_clean, d4b, log1p_m, icnt)
    v5_idx = np.flatnonzero(res_v5["valid_mask"])
    v5_order = np.lexsort((stock_ids[v5_idx], res_v5["ex"]))
    q_v5 = np.zeros(n, dtype=np.uint8)
    for qi, idx in enumerate(np.array_split(v5_order, 5), 1):
        q_v5[v5_idx[idx]] = qi
    assert np.array_equal(res_fg["q_labels"], q_v5), "must match v5/v6 exact quintiles when y finite"

    # Counterexample proving v5 WAS sensitive to NaN in y, whereas feature_only is strictly immune!
    y_poisoned_nan = y_clean.copy()
    y_poisoned_nan[0:30] = np.nan
    res_v5_poisoned = partial_midrank_corr_day(s, y_poisoned_nan, d4b, log1p_m, icnt)
    assert res_v5_poisoned["valid_n"] < res_fg["valid_n"], "v5 valid_mask depended on y"

    # Re-run feature_only after completely shuffling / NaN-ing any external y arrays (does not even accept y!)
    res_fg_2 = assign_s_quintiles_feature_only(s.copy(), d4b.copy(), log1p_m.copy(), icnt.copy(), stock_ids.copy())
    assert np.array_equal(res_fg["q_labels"], res_fg_2["q_labels"])
    assert np.array_equal(res_fg["ex"], res_fg_2["ex"])


def test_feature_only_degenerate_and_missing_isolation():
    """零方差、完全共线与样本不足必须安全隔离并全部返回 q=0。"""
    ids = np.arange(30, dtype=np.int64)
    d4b = np.linspace(0.0, 1.0, 30)
    m = np.linspace(1.0, 5.0, 30)
    icnt = np.linspace(-1.0, 1.0, 30)

    # Constant S -> zero variance
    r1 = assign_s_quintiles_feature_only(np.ones(30), d4b, m, icnt, ids)
    assert not r1["valid"] and r1["missing_reason"] == "zero_s_variance" and (r1["q_labels"] == 0).all()

    # S strictly monotonic with d4b -> midrank(S) == midrank(d4b) -> collinear
    r2 = assign_s_quintiles_feature_only(2.0 * d4b + 5.0, d4b, m, icnt, ids)
    assert not r2["valid"] and r2["missing_reason"] == "zero_s_residual_variance_or_collinear"
    assert (r2["q_labels"] == 0).all()

    # Too few finite observations
    s_few = np.full(30, np.nan)
    s_few[:5] = [1.0, 2.0, 3.0, 4.0, 5.0]
    r3 = assign_s_quintiles_feature_only(s_few, d4b, m, icnt, ids, min_n=10)
    assert not r3["valid"] and r3["missing_reason"] == "insufficient_n<10"


def test_unconstrained_tail_quote_transfer_and_empty_noop():
    """验证尾部等权整额转移、现金留出与任一组为空不动。"""
    # 5 tail stocks: Q1=-10, Q5=-20, Q3=+30, Q2=+5, unmapped(0)=+10
    y = np.array([-10.0, -20.0, 30.0, 5.0, 10.0])
    q = np.array([1, 5, 3, 2, 0], dtype=np.uint8)
    late = np.array([True, False, False, False, False])
    res = unconstrained_tail_quote_transfer_day(y, q, tail_late=late)
    # A = (-10 - 20 + 30 + 5 + 10)/5 = 3.0
    # B = (0 + 0 + 3*30 + 5 + 10)/5 = 21.0 => diff_ba = +18.0
    # C = (0 + 0 + 30 + 5 + 10)/5 = 9.0 => diff_ca = +6.0
    assert res["active_day"] == 1
    assert abs(res["ret_a_bp"] - 3.0) < 1e-12
    assert abs(res["ret_b_bp"] - 21.0) < 1e-12
    assert abs(res["diff_ba_bp"] - 18.0) < 1e-12
    assert abs(res["diff_ca_bp"] - 6.0) < 1e-12
    # Late stock is Q1 (-10), weight change (0 - 1/5) = -0.2 => contrib = -0.2 * (-10) = +2.0
    assert abs(res["diff_ba_late_contrib_bp"] - 2.0) < 1e-12
    assert abs(res["diff_ba_late_zero_bp"] - 16.0) < 1e-12

    # Empty Q3 -> NO-OP for both B and C
    q_no_q3 = np.array([1, 5, 2, 4, 0], dtype=np.uint8)
    res_noop = unconstrained_tail_quote_transfer_day(y, q_no_q3)
    assert res_noop["active_day"] == 0 and res_noop["empty_q3_day"] == 1
    assert res_noop["diff_ba_bp"] == 0.0 and res_noop["diff_ca_bp"] == 0.0

    # Empty Q1/5 -> NO-OP
    q_no_q15 = np.array([2, 3, 3, 4, 0], dtype=np.uint8)
    res_noop2 = unconstrained_tail_quote_transfer_day(y, q_no_q15)
    assert res_noop2["active_day"] == 0 and res_noop2["empty_q15_day"] == 1
    assert res_noop2["diff_ba_bp"] == 0.0 and res_noop2["diff_ca_bp"] == 0.0


def test_binary_round_trip():
    days = ["2024-07-01", "2024-07-02"]
    mat = np.zeros((2, 16), dtype=np.uint8)
    mat[1, 3] = (REASON_MAPPED << 4) | 3
    mat[1, 4] = (REASON_MAPPED << 4) | 5
    mat[1, 7] = (REASON_MISSING_ORDERSIZE << 4) | 0
    with tempfile.TemporaryDirectory() as td:
        p = pathlib.Path(td) / "flowgroups.bin"
        h = write_flowgroups_bin(p, days, mat)
        assert len(h) == 64
        d2, m2 = read_flowgroups_bin(p)
        assert d2 == days and np.array_equal(m2, mat)


def main():
    test_feature_only_future_nan_and_shuffle_invariance()
    test_feature_only_degenerate_and_missing_isolation()
    test_unconstrained_tail_quote_transfer_and_empty_noop()
    test_binary_round_trip()
    print("ALL flowaccount Part A unit tests passed.")


if __name__ == "__main__":
    main()
