"""[flowbreadth] v5 单元测试：同秩、共线、纯计数驱动反例、真实新增信号对照、签名与日历守恒及 CSV 复算。"""
import csv
import json
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts/tests"))
sys.path.insert(0, str(ROOT / "因子/algobench/native/d5_twoway_ledger"))

import dev_window_flowbreadth as fb  # noqa: E402
import dev_window_ordersize as dwo  # noqa: E402
from dev_window_inputs import signed, write  # noqa: E402
from test_dev_window_orderflow_rclock_diag import _save_day_npz  # noqa: E402
from test_dev_window_whole import _make_synthetic_cache  # noqa: E402


def test_midrank_ties_exact():
    r = fb.midrank([10.0, 20.0, 20.0, 30.0])
    assert np.allclose(r, [1.0, 2.5, 2.5, 4.0], atol=1e-15)
    r2 = fb.midrank([5.0, 5.0, 5.0, 5.0])
    assert np.allclose(r2, [2.5, 2.5, 2.5, 2.5], atol=1e-15)
    r3 = fb.midrank([30.0, 10.0, 20.0, 20.0, 10.0])
    assert np.allclose(r3, [5.0, 1.5, 3.5, 3.5, 1.5], atol=1e-15)


def test_collinearity_and_zero_variance_fail_closed():
    rng = np.random.default_rng(101)
    n = 100
    d4b = rng.normal(size=n)
    logm = rng.normal(size=n)
    icnt = rng.uniform(-1.0, 1.0, size=n)
    y = 5.0 * icnt + rng.normal(size=n)

    # 1. Constant X -> zero_x_variance
    r1 = fb.partial_midrank_corr_day(np.zeros(n), y, d4b, logm, icnt)
    assert np.isnan(r1["partial_corr"]) and np.isnan(r1["raw_spearman"])
    assert r1["missing_reason"] == "zero_x_variance"

    # 2. Strictly monotone transform of control Icnt (rank-collinear with Icnt!) -> zero_x_residual_variance_or_collinear
    x_collinear = 3.5 * icnt - 1.2
    r2 = fb.partial_midrank_corr_day(x_collinear, y, d4b, logm, icnt)
    assert np.isfinite(r2["raw_spearman"]) and abs(r2["raw_spearman"]) > 0.5
    assert np.isnan(r2["partial_corr"]) and r2["ex"] is None
    assert r2["missing_reason"] == "zero_x_residual_variance_or_collinear"

    # 3. Constant Y -> zero_y_variance
    r3 = fb.partial_midrank_corr_day(rng.normal(size=n), np.ones(n) * 7.0, d4b, logm, icnt)
    assert np.isnan(r3["partial_corr"]) and r3["missing_reason"] == "zero_y_variance"

    # 4. Insufficient N -> insufficient_n
    r4 = fb.partial_midrank_corr_day(rng.normal(size=5), rng.normal(size=5), np.arange(5), np.arange(5), np.arange(5), min_n=10)
    assert np.isnan(r4["partial_corr"]) and r4["missing_reason"] == "insufficient_n<10"


def test_pure_count_driven_counterexample_vs_true_incremental_signal():
    rng = np.random.default_rng(2026)
    n = 1200
    cnt_raw, cnt_pcorr, cnt_q = [], [], []
    inc_pcorr, inc_q = [], []
    for _ in range(25):
        d4b = rng.uniform(-1.0, 1.0, size=n)
        logm = rng.uniform(0.0, 5.0, size=n)
        icnt = rng.uniform(-1.0, 1.0, size=n)
        orth_d = rng.uniform(-1.0, 1.0, size=n)
        # D is confounded with Icnt + orthogonal noise (so raw Spearman with count-driven Y is large!)
        d_confounded = 0.8 * icnt + 0.6 * orth_d

        # Counterexample A: Pure count-driven Y (rank-linear in controls, ZERO effect of orth_d!)
        y_pure_count = 10.0 * fb.midrank(d4b) / n + 10.0 * fb.midrank(logm) / n + 40.0 * fb.midrank(icnt) / n + rng.normal(scale=1.0, size=n)
        r_cnt = fb.partial_midrank_corr_day(d_confounded, y_pure_count, d4b, logm, icnt)
        assert r_cnt["missing_reason"] is None
        q_cnt = fb.residual_quintiles_day(r_cnt["ex"], y_pure_count, np.zeros(n, bool), np.zeros(n, bool))
        cnt_raw.append(r_cnt["raw_spearman"])
        cnt_pcorr.append(r_cnt["partial_corr"])
        cnt_q.append(q_cnt["q5_minus_q1_bp"])

        # Control B: True incremental signal from orth_d orthogonal to all controls!
        y_true_inc = y_pure_count + 30.0 * orth_d
        r_inc = fb.partial_midrank_corr_day(d_confounded, y_true_inc, d4b, logm, icnt)
        assert r_inc["missing_reason"] is None
        q_inc = fb.residual_quintiles_day(r_inc["ex"], y_true_inc, np.zeros(n, bool), np.zeros(n, bool))
        inc_pcorr.append(r_inc["partial_corr"])
        inc_q.append(q_inc["q5_minus_q1_bp"])

    # Raw Spearman is strongly positive due to confounding with Icnt, YET partial rank corr collapses near 0!
    assert float(np.mean(cnt_raw)) > 0.50
    assert abs(float(np.mean(cnt_pcorr))) < 0.02
    # And for an unconfounded pure-noise X on pure-count Y, Q5-Q1 also collapses near 0
    pure_noise_q = []
    for _ in range(25):
        d4b = rng.uniform(-1.0, 1.0, size=n)
        logm = rng.uniform(0.0, 5.0, size=n)
        icnt = rng.uniform(-1.0, 1.0, size=n)
        y_cnt = 10.0 * d4b + 10.0 * logm + 30.0 * icnt + rng.normal(scale=1.0, size=n)
        r_n = fb.partial_midrank_corr_day(rng.normal(size=n), y_cnt, d4b, logm, icnt)
        q_n = fb.residual_quintiles_day(r_n["ex"], y_cnt, np.zeros(n, bool), np.zeros(n, bool))
        pure_noise_q.append(q_n["q5_minus_q1_bp"])
    assert abs(float(np.mean(pure_noise_q))) < 1.5
    # True incremental signal produces strong partial rank corr & large positive Q5-Q1!
    assert float(np.mean(inc_pcorr)) > 0.65
    assert float(np.mean(inc_q)) > 35.0


def test_end_to_end_calendar_signature_nonlate_sensitivity_and_csv_recompute(tmp_path):
    cache_dir = tmp_path / "cache"
    os_dir = tmp_path / "os_panel"
    out_dir = tmp_path / "out"
    days = _make_synthetic_cache(cache_dir, n_days=88, n_stocks=200, seed=505)
    odir = os_dir / "days"
    odir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(506)

    for di, day in enumerate(days):
        avail = np.ones(200, dtype=np.float64)
        log1p_m = np.log1p(rng.integers(5, 80, size=200).astype(np.float64))
        icnt = rng.uniform(-1.0, 1.0, size=200)
        with np.load(cache_dir / "days" / f"{day}.outcomes.npz", allow_pickle=False) as out:
            ret_hint = np.nan_to_num((out["exit"] / out["entry"] - 1.0) * 1e4, nan=0.0)
        # Inject real positive signal into D, pure noise into S
        d_val = np.clip(0.002 * ret_hint + rng.normal(scale=0.3, size=200), -2.0, 2.0)
        s_val = np.clip(rng.normal(scale=0.3, size=200), -1.0, 1.0)
        valid_legs = rng.integers(10, 100, size=200, dtype=np.int32)
        r_after = np.zeros(200, dtype=bool)
        if di == 65:
            r_after[:] = True  # 100% late day -> non-late sensitivity MUST mark missing!
        elif di % 5 == 0:
            r_after[:20] = True
        _save_day_npz(odir, day, avail, log1p_m, icnt, d_val, s_val, valid_legs, r_after, np.zeros(200, bool), np.zeros(200, bool))

    summary, day_rows = fb.compute_flowbreadth(cache_dir, os_dir, days, initial=60, min_n=10, strict_flags=True)
    assert len(day_rows) == 87  # 88 - 1 (day 0 has no prior)
    assert summary["slices"]["init_59"]["sessions"] == 59
    assert summary["slices"]["eval_248"]["sessions"] == 28
    # D has true signal -> positive partial corr & positive Q5-Q1; simultaneous CI strictly > 0!
    d28 = summary["slices"]["eval_248"]["primary_full_nonhead"]["D"]
    assert d28["valid_days"] == 28 and d28["missing_days"] == 0
    assert d28["partial_rank_corr"]["mean"] > 0.2
    assert d28["partial_rank_corr"]["hac95_simultaneous_2tests"][0] > 0.0
    assert d28["residual_quintiles"]["q5_minus_q1_bp"]["mean"] > 0.0
    # Non-late sensitivity MUST record day 65 as missing (27 valid days out of 28)!
    nl28 = summary["slices"]["eval_248"]["posthoc_nonlate_rows_sensitivity"]["D"]
    assert nl28["valid_days"] == 27 and nl28["missing_days"] == 1
    assert nl28["is_timely_selection"] is False

    # Verify CSV exact recomputation
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "flowbreadth-daily.csv"
    fb.write_flowbreadth_csv(csv_path, day_rows)
    with csv_path.open("r", encoding="utf8", newline="") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == 87
    eval_csv = [r for r in csv_rows if int(r["in_eval_248"]) == 1]
    assert abs(float(np.mean([float(r["pcorr_D"]) for r in eval_csv])) - d28["partial_rank_corr"]["mean"]) < 1e-12
    assert abs(float(np.mean([float(r["q5_minus_q1_D_bp"]) for r in eval_csv])) - d28["residual_quintiles"]["q5_minus_q1_bp"]["mean"]) < 1e-12

    # Signature tamper check MUST raise!
    tamper_day = days[62]
    rec_p = odir / f"{tamper_day}.ordersize.receipt.json"
    rec = json.loads(rec_p.read_bytes())
    rec["sha256"] = "0" * 64
    write(rec_p, rec)
    try:
        fb.compute_flowbreadth(cache_dir, os_dir, days, initial=60, min_n=10, strict_flags=True)
        raise AssertionError("expected tampered SHA to raise")
    except (ValueError, RuntimeError):
        pass


if __name__ == "__main__":
    test_midrank_ties_exact()
    test_collinearity_and_zero_variance_fail_closed()
    test_pure_count_driven_counterexample_vs_true_incremental_signal()
    with tempfile.TemporaryDirectory() as td:
        test_end_to_end_calendar_signature_nonlate_sensitivity_and_csv_recompute(Path(td))
    print("ALL 4 FLOWBREADTH V5 TESTS PASSED")
