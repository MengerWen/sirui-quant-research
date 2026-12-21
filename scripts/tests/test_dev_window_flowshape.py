"""[flowshape] v6 单元测试：秩亏控制下 x 可识别性、最小样本/自由度、双端效应、纯流动性反例与端到端复算。"""
import csv
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts/tests"))
sys.path.insert(0, str(ROOT / "因子/algobench/native/d5_twoway_ledger"))

import dev_window_flowbreadth as fb  # noqa: E402
import dev_window_flowshape as fs  # noqa: E402
from test_dev_window_orderflow_rclock_diag import _save_day_npz  # noqa: E402
from test_dev_window_whole import _make_synthetic_cache  # noqa: E402


def test_rank_deficient_controls_x_identifiability_and_min_sample():
    rng = np.random.default_rng(601)
    n = 200
    x = rng.choice([-1.0, 0.0, 1.0], size=n)
    c1 = rng.normal(size=n)
    c2 = rng.normal(size=n)
    # Controls with zero column (no missing values) + duplicate collinear column!
    C_def = np.column_stack([np.ones(n), c1, c2, np.zeros(n), 2.0 * c1 - 3.0 * c2])
    y = 5.0 + 7.5 * x + 3.0 * c1 - 4.0 * c2  # noiseless -> exact 2*beta_x == 15.0!
    res = fs.fit_flowshape_day_regression(x, y, C_def, min_n=30, min_df=10)
    assert res["valid"] is True and res["rank_controls"] == 3
    assert abs(res["two_beta_x"] - 15.0) < 1e-11
    assert abs(float(np.dot(res["weights_2b"], y)) - res["two_beta_x"]) < 1e-11

    # Unidentifiable x: x lies inside span(C)! -> MUST fail closed
    x_bad = 0.5 * c1 - 0.25 * c2 + 1.0
    res_bad = fs.fit_flowshape_day_regression(x_bad, y, C_def, min_n=30, min_df=10)
    assert res_bad["valid"] is False and np.isnan(res_bad["two_beta_x"])
    assert res_bad["missing_reason"] == "x_unidentifiable_collinear_with_controls"

    # Insufficient sample / df -> MUST fail closed
    res_small = fs.fit_flowshape_day_regression(x[:15], y[:15], C_def[:15], min_n=30, min_df=10)
    assert res_small["valid"] is False and res_small["missing_reason"] == "insufficient_n<30"

    C_wide = np.column_stack([np.ones(35), rng.normal(size=(35, 30))])
    res_df = fs.fit_flowshape_day_regression(x[:35], y[:35], C_wide, min_n=30, min_df=10)
    assert res_df["valid"] is False and res_df["missing_reason"] == "insufficient_df<10"


def test_synthetic_two_sided_risk_effect_vs_pure_liquidity_counterexample():
    rng = np.random.default_rng(602)
    n = 1000
    two_sided_raw, two_sided_ctrl = [], []
    pure_liq_raw, pure_liq_ctrl = [], []

    for _ in range(30):
        d4b = rng.normal(size=n)
        logm = rng.normal(size=n)
        icnt = rng.normal(size=n)
        f54 = rng.uniform(0.01, 1.0, size=n)
        f95 = rng.normal(size=n)
        f96 = rng.normal(size=n)  # spread proxy
        f92 = rng.normal(size=n)
        f93 = rng.normal(size=n)  # open realized vol proxy
        # Inject realistic missingness into F95/F93
        f95_m = np.where(rng.random(n) < 0.05, np.nan, f95)
        f93_m = np.where(rng.random(n) < 0.05, np.nan, f93)

        # Case A: True two-sided concentration risk on S independent of controls (+20 bp for Q3, -20 bp for Q1/Q5 -> +40 bp!)
        s_true = rng.normal(size=n)
        ord_a = np.argsort(s_true)
        q_a = np.zeros(n, dtype=int)
        for qi, idx in enumerate(np.array_split(ord_a, 5), 1):
            q_a[idx] = qi
        x_a = np.where(q_a == 3, 1.0, np.where((q_a == 1) | (q_a == 5), -1.0, 0.0))
        ctrl_a, _, _ = fs.build_pre0935_control_matrix(dict(
            D4b=d4b, log1pM=logm, Icnt=icnt, F54_strength=f54,
            F95_impact=f95_m, F96_spread=f96, F92_align=f92, F93_open_vol=f93_m,
        ))
        u_spread = (fb.midrank(f96) - 0.5) / n - 0.5
        u_vol = (fb.midrank(f93) - 0.5) / n - 0.5
        y_a = 20.0 * x_a - 40.0 * (u_spread ** 2 + u_vol ** 2) + rng.normal(scale=10.0, size=n)
        raw_a = float(np.mean(y_a[q_a == 3]) - 0.5 * (np.mean(y_a[q_a == 1]) + np.mean(y_a[q_a == 5])))
        reg_a = fs.fit_flowshape_day_regression(x_a, y_a, ctrl_a)
        assert reg_a["valid"] is True
        two_sided_raw.append(raw_a)
        two_sided_ctrl.append(reg_a["two_beta_x"])

        # Case B: Pure liquidity/volatility quadratic counterexample (NO true effect of x!)
        # Extreme S tails are generated when spread/vol is high (u_spread^2 high -> large |S|!)
        s_liq = (0.3 + 4.0 * np.abs(u_spread)) * rng.choice([-1.0, 1.0], size=n) + rng.normal(scale=0.1, size=n)
        ord_b = np.argsort(s_liq)
        q_b = np.zeros(n, dtype=int)
        for qi, idx in enumerate(np.array_split(ord_b, 5), 1):
            q_b[idx] = qi
        x_b = np.where(q_b == 3, 1.0, np.where((q_b == 1) | (q_b == 5), -1.0, 0.0))
        y_b = -180.0 * (u_spread ** 2) + rng.normal(scale=8.0, size=n)  # ZERO true x effect!
        raw_b = float(np.mean(y_b[q_b == 3]) - 0.5 * (np.mean(y_b[q_b == 1]) + np.mean(y_b[q_b == 5])))
        reg_b = fs.fit_flowshape_day_regression(x_b, y_b, ctrl_a)
        assert reg_b["valid"] is True
        pure_liq_raw.append(raw_b)
        pure_liq_ctrl.append(reg_b["two_beta_x"])

    # Case A: Both raw and controlled recover ~+40 bp cleanly!
    assert abs(float(np.mean(two_sided_ctrl)) - 40.0) < 3.0
    assert fb.hac5_inference(two_sided_ctrl)["hac95_marginal"][0] > 35.0
    # Case B: Raw Q3-(Q1+Q5)/2 is spuriously huge (> +15 bp!), YET controlling for u_spread^2 kills it to ~0 bp!
    assert float(np.mean(pure_liq_raw)) > 15.0
    assert abs(float(np.mean(pure_liq_ctrl))) < 2.0


def test_end_to_end_synthetic_flowshape_decompositions_and_csv(tmp_path):
    cache_dir = tmp_path / "cache"
    os_dir = tmp_path / "os_panel"
    out_dir = tmp_path / "out"
    days = _make_synthetic_cache(cache_dir, n_days=88, n_stocks=200, seed=603)
    odir = os_dir / "days"
    odir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(604)
    for di, day in enumerate(days):
        avail = np.ones(200, dtype=np.float64)
        log1p_m = np.log1p(rng.integers(5, 80, size=200).astype(np.float64))
        icnt = rng.uniform(-1.0, 1.0, size=200)
        d_val = rng.uniform(-0.8, 0.8, size=200)
        s_val = rng.uniform(-0.8, 0.8, size=200)
        vlegs = rng.integers(10, 100, size=200, dtype=np.int32)
        r_after = (rng.random(200) < (0.1 if di % 3 == 0 else 0.0))
        _save_day_npz(odir, day, avail, log1p_m, icnt, d_val, s_val, vlegs, r_after, np.zeros(200, bool), np.zeros(200, bool))

    summary, day_rows = fs.compute_flowshape(cache_dir, os_dir, days, initial=60, strict_flags=True, verify_v5_anchors=False)
    assert len(day_rows) == 87
    # Check exact daily fixed-denominator decomposition identities
    for r in day_rows:
        assert r["reg_valid"] == 1
        assert abs((r["ctrl_incomp_zero_bp"] + r["ctrl_incomp_contrib_bp"]) - r["controlled_2bx_bp"]) < 1e-11
        assert abs((r["ctrl_late_zero_bp"] + r["ctrl_late_contrib_bp"]) - r["controlled_2bx_bp"]) < 1e-11
        assert abs((r["raw_incomp_zero_bp"] + r["raw_incomp_contrib_bp"]) - r["raw_q3_minus_ends_bp"]) < 1e-11
        assert abs((r["d4b_tail_q3_contrib_bp"] + r["d4b_tail_q24_contrib_bp"] + r["d4b_tail_q15_contrib_bp"]) - r["d4b_tail_total_bp"]) < 1e-11

    # Check CSV exact round-trip
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "flowshape-daily.csv"
    fs.write_flowshape_csv(csv_path, day_rows)
    with csv_path.open("r", encoding="utf8", newline="") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == 87
    e_csv = [r for r in csv_rows if int(r["in_eval_248"]) == 1]
    e_sum = summary["slices"]["eval_248"]
    assert abs(float(np.mean([float(r["controlled_2bx_bp"]) for r in e_csv])) - e_sum["primary_controlled_2bx_bp"]["mean"]) < 1e-12
    assert abs(float(np.mean([float(r["raw_q3_minus_ends_bp"]) for r in e_csv])) - e_sum["uncontrolled_q3_minus_ends_bp"]["mean"]) < 1e-12


if __name__ == "__main__":
    test_rank_deficient_controls_x_identifiability_and_min_sample()
    test_synthetic_two_sided_risk_effect_vs_pure_liquidity_counterexample()
    with tempfile.TemporaryDirectory() as td:
        test_end_to_end_synthetic_flowshape_decompositions_and_csv(Path(td))
    print("ALL 3 FLOWSHAPE V6 TESTS PASSED")
