"""[orderflow] v4 整区 R-clock 暴露与双向换仓拆解只读诊断合成单元测试（含二选一挤出、未入选晚到、零可用、缺标志反例）。"""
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

import dev_window_orderflow_rclock_diag as diag  # noqa: E402
import dev_window_ordersize as dwo  # noqa: E402
from dev_window_boundary import boundary_cuts  # noqa: E402
from dev_window_inputs import signed, write  # noqa: E402
from dev_window_value import decisions, load_day, prior_info  # noqa: E402
from test_dev_window_whole import _make_synthetic_cache  # noqa: E402


def _save_day_npz(odir, day, avail, log1p_m, icnt, d_val, s_val, valid_legs, r_after, r_miss, r_bef, *, omit_flags=False):
    r_anom = r_after | r_miss | r_bef
    r_cln = (valid_legs > 0) & (~r_anom)
    p = odir / f"{day}.ordersize.npz"
    if omit_flags:
        np.savez(p, avail=avail, log1p_M=log1p_m, Icnt=icnt, D=d_val, S=s_val)
    else:
        np.savez(
            p,
            avail=avail, log1p_M=log1p_m, Icnt=icnt, D=d_val, S=s_val,
            valid_legs=valid_legs.astype(np.int32),
            r_any_after_0935=r_after.astype(bool),
            r_any_missing=r_miss.astype(bool),
            r_any_before_e=r_bef.astype(bool),
            r_any_anomaly=r_anom.astype(bool),
            r_all_clean=r_cln.astype(bool),
        )
    write(odir / f"{day}.ordersize.receipt.json", dict(schema=dwo.PRIMITIVE_SCHEMA, day=day, sha256=signed(p)))


def _make_controlled_ordersize_panel(os_dir, cache_dir, days, n_stocks=200, seed=123):
    """构造含明确 D/S 信号的 88 日面板，使 V 与 K 产生确定性换仓，便于定向注入反例日。"""
    rng = np.random.default_rng(seed)
    odir = os_dir / "days"
    odir.mkdir(parents=True, exist_ok=True)
    for di, day in enumerate(days):
        avail = np.ones(n_stocks, dtype=np.float64)
        m_cnt = rng.integers(5, 60, size=n_stocks).astype(np.float64)
        log1p_m = np.log1p(m_cnt)
        icnt = rng.uniform(-1.0, 1.0, size=n_stocks)
        with np.load(cache_dir / "days" / f"{day}.outcomes.npz", allow_pickle=False) as out:
            ret_hint = np.nan_to_num((out["exit"] / out["entry"] - 1.0) * 100.0, nan=0.0)
        d_val = np.clip(rng.uniform(-0.8, 0.8, size=n_stocks) + 0.8 * ret_hint, -2.0, 2.0)
        s_val = np.clip(rng.uniform(-0.6, 0.6, size=n_stocks) - 0.5 * ret_hint, -1.0, 1.0)
        valid_legs = rng.integers(10, 200, size=n_stocks, dtype=np.int32)
        r_after = np.zeros(n_stocks, dtype=bool)
        r_miss = np.zeros(n_stocks, dtype=bool)
        r_bef = np.zeros(n_stocks, dtype=bool)
        # Inject one known training-period late day (day 10)
        if di == 10:
            r_after[:] = True
        _save_day_npz(odir, day, avail, log1p_m, icnt, d_val, s_val, valid_legs, r_after, r_miss, r_bef)


def _find_zone_and_swap_day(cache_dir, os_dir, days):
    frame, picks, _, folds = dwo.forecast_ordersize(cache_dir, os_dir, days, initial=60, step=20)
    swap_days = []
    for t in range(60, len(days)):
        row = frame[t]
        pool = len(row["head"]) + len(row["other"])
        k2, k4, k5, k6 = boundary_cuts(pool)
        zone_codes = row["other"][k4 - k2:k6 - k2]
        v_set = set(row["other"][picks[t]["V"]].tolist())
        k_set = set(row["other"][picks[t]["K"]].tolist())
        in_v = sorted(v_set - k_set)
        out_k = sorted(k_set - v_set)
        unselected = [int(c) for c in zone_codes if int(c) not in v_set and int(c) not in k_set]
        if len(in_v) >= 1 and len(out_k) >= 1 and len(unselected) >= 1:
            swap_days.append((t, zone_codes, in_v, out_k, unselected))
    assert len(swap_days) >= 3, "need at least 3 swap days for targeted counterexamples"
    return swap_days, folds


def test_crowding_out_unselected_late_zero_avail_and_exact_parity(tmp_path):
    cache_dir = tmp_path / "cache"
    os_dir = tmp_path / "os_panel"
    out_dir = tmp_path / "out"
    days = _make_synthetic_cache(cache_dir, n_days=88, n_stocks=200, seed=901)
    _make_controlled_ordersize_panel(os_dir, cache_dir, days, n_stocks=200, seed=902)

    swap_days, orig_folds = _find_zone_and_swap_day(cache_dir, os_dir, days)
    t_crowd, _, in_v_c, out_k_c, _ = swap_days[0]
    t_unsel, _, _, _, unsel_u = swap_days[1]
    t_zero, z_zero, _, _, _ = swap_days[2]

    odir = os_dir / "days"
    # Counterexample 1: 二选一挤出 — mark V's incoming stock as late, K's outgoing stock stays clean!
    with np.load(odir / f"{days[t_crowd]}.ordersize.npz", allow_pickle=False) as d:
        arrs = {k: d[k].copy() for k in d.files}
    arrs["r_any_after_0935"][in_v_c[0]] = True
    _save_day_npz(
        odir, days[t_crowd], arrs["avail"], arrs["log1p_M"], arrs["Icnt"], arrs["D"], arrs["S"],
        arrs["valid_legs"], arrs["r_any_after_0935"], arrs["r_any_missing"], arrs["r_any_before_e"],
    )

    # Counterexample 2: 未入选晚到 — mark an UNSELECTED zone candidate as late (both V-in and K-out stay clean!)
    with np.load(odir / f"{days[t_unsel]}.ordersize.npz", allow_pickle=False) as d:
        arrs2 = {k: d[k].copy() for k in d.files}
    arrs2["r_any_after_0935"][unsel_u[0]] = True
    _save_day_npz(
        odir, days[t_unsel], arrs2["avail"], arrs2["log1p_M"], arrs2["Icnt"], arrs2["D"], arrs2["S"],
        arrs2["valid_legs"], arrs2["r_any_after_0935"], arrs2["r_any_missing"], arrs2["r_any_before_e"],
    )

    # Counterexample 3: 零可用 — mark half of zone as no_trade (valid_legs=0) and half as M==1 (valid_legs=1, avail=0)
    with np.load(odir / f"{days[t_zero]}.ordersize.npz", allow_pickle=False) as d:
        arrs3 = {k: d[k].copy() for k in d.files}
    half = len(z_zero) // 2
    arrs3["avail"][z_zero] = 0.0
    for k in ("log1p_M", "Icnt", "D", "S"):
        arrs3[k][z_zero] = np.nan
    arrs3["valid_legs"][z_zero[:half]] = 0
    arrs3["valid_legs"][z_zero[half:]] = 1
    _save_day_npz(
        odir, days[t_zero], arrs3["avail"], arrs3["log1p_M"], arrs3["Icnt"], arrs3["D"], arrs3["S"],
        arrs3["valid_legs"], arrs3["r_any_after_0935"], arrs3["r_any_missing"], arrs3["r_any_before_e"],
    )

    # Re-run baseline ordersize eval to get exact reference comparison after controlled panel edits
    _, _, _, ref_folds = dwo.forecast_ordersize(cache_dir, os_dir, days, initial=60, step=20)
    ref_comp = dict(folds=ref_folds)

    summary, day_rows = diag.compute_rclock_diagnostics(
        cache_dir, os_dir, days, initial=60, step=20, strict_flags=True, ref_comparison=ref_comp
    )
    by_day = {r["date"]: r for r in day_rows}

    # Verify Counterexample 1 (二选一挤出)
    rc = by_day[days[t_crowd]]
    assert rc["zone_r_after_0935"] == 1 and rc["zone_has_late"] == 1
    assert rc["zone_clean_complete_evidence"] == 0
    assert rc["V-K_in_late_slots"] == 1 and rc["V-K_out_nonlate_slots"] >= 1
    assert rc["V-K_zone_late_endpoints_clean"] == 0
    recon_c = (rc["V-K_in_late_bp"] + rc["V-K_in_nonlate_bp"] + rc["V-K_in_unk_bp"]
               + rc["V-K_out_late_bp"] + rc["V-K_out_nonlate_bp"] + rc["V-K_out_unk_bp"])
    assert abs(recon_c - rc["diff_V-K_bp"]) < 1e-12

    # Verify Counterexample 2 (未入选晚到 -> 整区有晚到但换入换出两端均无晚到!)
    ru = by_day[days[t_unsel]]
    assert ru["zone_r_after_0935"] == 1 and ru["zone_has_late"] == 1
    assert ru["zone_clean_complete_evidence"] == 0
    assert ru["V-K_in_late_slots"] == 0 and ru["V-K_out_late_slots"] == 0
    assert ru["V-K_zone_late_endpoints_clean"] == 1
    assert summary["eval_248"]["pair_diagnostics"]["V-K"]["zone_late_endpoints_clean_all"]["days"] == 1
    assert summary["eval_248"]["pair_diagnostics"]["V-K"]["zone_late_endpoints_clean_with_swaps"]["days"] == 1

    # Verify Counterexample 3 (零可用 -> 区分无成交 vs 有成交不可用, 排除出洁净日!)
    rz = by_day[days[t_zero]]
    assert rz["zone_ordersize_avail"] == 0 and rz["zone_zero_avail"] == 1
    assert rz["zone_no_trade"] == half and rz["zone_has_trade_unavail"] == len(z_zero) - half
    assert rz["zone_clean_complete_evidence"] == 0
    assert summary["eval_248"]["day_buckets"]["zone_zero_avail"]["days"] == 1
    # Too few days (< 15) MUST skip HAC inference!
    assert summary["eval_248"]["day_buckets"]["zone_zero_avail"]["pairs"]["V-K"]["hac95_bp"] is None
    assert summary["eval_248"]["day_buckets"]["zone_zero_avail"]["pairs"]["V-K"]["inference_skipped"] is True

    # Verify training-window exposure detected day 10 (100% late) cleanly on both folds!
    f0 = summary["folds_training_exposure"][0]
    assert f0["training_days_with_any_late"] == 1
    assert f0["training_mature_r_after_0935"] > 0
    assert summary["is_timely_reranking_or_executable"] is False

    # Verify whole-day zeroing sensitivity zeros all 3 affected days (crowd, unsel, zero_avail) over full 28d denom!
    sens = summary["eval_248"]["whole_day_zeroing_sensitivity"]["V-K"]
    assert sens["not_real_trading_simulation"] is True
    assert sens["zero_whole_day_if_zone_affected_any_anom"]["zeroed_days"] == 3
    assert sens["zero_whole_day_if_zone_affected_any_anom"]["kept_days"] == 25

    # Verify CSV round-trip exact recomputation
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "rclock-zone-daily.csv"
    diag.write_rclock_daily_csv(csv_path, day_rows)
    with csv_path.open("r", encoding="utf8", newline="") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == 28
    assert abs(float(np.mean([float(r["diff_V-K_bp"]) for r in csv_rows]))
               - summary["eval_248"]["day_buckets"]["all_days"]["pairs"]["V-K"]["mean_bp"]) < 1e-12


def test_missing_rclock_flags_fail_closed_never_silent_zero(tmp_path):
    cache_dir = tmp_path / "cache"
    os_dir = tmp_path / "os_missing_flags"
    days = _make_synthetic_cache(cache_dir, n_days=88, n_stocks=200, seed=905)
    _make_controlled_ordersize_panel(os_dir, cache_dir, days, n_stocks=200, seed=906)

    # Strip R-clock flag arrays from day 65!
    odir = os_dir / "days"
    d65 = days[65]
    with np.load(odir / f"{d65}.ordersize.npz", allow_pickle=False) as d:
        _save_day_npz(
            odir, d65, d["avail"], d["log1p_M"], d["Icnt"], d["D"], d["S"],
            d["valid_legs"], d["r_any_after_0935"], d["r_any_missing"], d["r_any_before_e"],
            omit_flags=True,
        )

    # 1. strict_flags=True MUST raise ValueError (never silently fill 0!)
    try:
        diag.compute_rclock_diagnostics(cache_dir, os_dir, days, initial=60, step=20, strict_flags=True)
        raise AssertionError("expected strict_flags=True to raise on missing R-clock arrays")
    except ValueError as exc:
        assert "missing R-clock flag arrays" in str(exc)

    # 2. strict_flags=False MUST mark ALL candidates on day 65 as flag_unknown and exclude from clean!
    summary, day_rows = diag.compute_rclock_diagnostics(
        cache_dir, os_dir, days, initial=60, step=20, strict_flags=False
    )
    r65 = {r["date"]: r for r in day_rows}[d65]
    assert r65["zone_r_flag_unknown"] == r65["zone_candidates"] and r65["zone_r_flag_unknown"] > 0
    assert r65["zone_r_clean_proven"] == 0
    assert r65["zone_no_late_proven"] == 0
    assert r65["zone_clean_complete_evidence"] == 0
    assert r65["zone_affected_any_anom"] == 1
    assert summary["folds_training_exposure"][1]["training_days_with_flag_unknown"] == 1


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        test_crowding_out_unselected_late_zero_avail_and_exact_parity(Path(td) / "t1")
        test_missing_rclock_flags_fail_closed_never_silent_zero(Path(td) / "t2")
    print("ALL RCLOCK DIAG TESTS PASSED")
