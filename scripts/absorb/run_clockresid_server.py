#!/usr/bin/env python3
"""Server runner for sirui-factor-1221 [clockresid] v11 on signed wenjie rq1m-full S3 cache.

Strictly Dev-only (<= 2025-09-30), zero SQL, read-only on wenjie S3, freezes minutetarget v8
13-fold unrounded gross coefficients, evaluates full pre-dedup eligible pools across 5 clocks,
zero per-security exports.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import resource
import sys
import time
from typing import Dict, List, Optional, Sequence

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "absorb"))

from clockresid_core import (
    SPEC_NAMES,
    flatten_clockresid_day,
    process_clockresid_day,
    summarize_clockresid_slice,
)
from leadlag_core import CLOCK_LABELS, N_CLOCKS
from minutetarget_core import (
    FEATURE_NAMES,
    INIT_TRAIN_DAYS,
    ExpandingClockRidgeState,
    Rolling5mTurnoverHistory,
    build_expanding_folds,
)
from run_absorb_server import (
    RQ1M_PREFIX,
    SEC_CODE_SCAN_RE,
    CppParquetExtractor,
    _fetch_verified_bucket,
    atomic_write_json,
    decode_day_pyarrow,
    load_verified_manifest,
    now_bj,
    sha256_bytes,
    sha256_file,
)


def write_clockresid_csvs(
    out_dir: Path,
    records: Sequence[Dict[str, object]],
    summary: Dict[str, object],
) -> List[Path]:
    daily_path = out_dir / "daily_clockresid.csv"
    flat_rows = [flatten_clockresid_day(r) for r in records]
    cols = list(flat_rows[0].keys())
    tmp_daily = daily_path.with_suffix(".csv.tmp")
    with tmp_daily.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for row in flat_rows:
            w.writerow({k: ("" if row[k] is None else row[k]) for k in cols})
    if SEC_CODE_SCAN_RE.search(tmp_daily.read_text(encoding="utf-8")):
        raise RuntimeError("security-code leak detected in daily_clockresid.csv")
    os.replace(tmp_daily, daily_path)

    clk_path = out_dir / "clock_summary.csv"
    clk_cols = [
        "slice", "spec", "clock", "label",
        "n_elig_total", "n_eval_total", "n_priced_total", "n_unbought_total", "n_unclosed_total", "n_missing_total",
        "coverage_rate", "n_valid_days_partial", "n_pred_degenerate_days",
        "partial_spearman_mean", "partial_spearman_se", "partial_spearman_t", "partial_spearman_ci_lo", "partial_spearman_ci_hi",
        "raw_spearman_mean", "raw_spearman_t",
        "q5_minus_q1_gross_bp_mean", "q5_minus_q1_gross_bp_se", "q5_minus_q1_gross_bp_t",
        "q5_gross_bp_mean", "q1_gross_bp_mean", "q5_pred_bp_mean", "q1_pred_bp_mean",
        "mean_pred_bp", "mean_real_bp", "mean_bias_bp", "mean_bias_t", "abs_mean_bias_bp",
        "mse_dm_zero_bp2", "mse_dm_model_bp2", "delta_mse_dm_bp2", "delta_mse_dm_t",
        "cs_r2_dm_mean", "agg_cs_r2_dm", "delta_mse_total_bp2", "delta_mse_total_t",
    ]
    tmp_clk = clk_path.with_suffix(".csv.tmp")
    with tmp_clk.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=clk_cols)
        w.writeheader()
        for sname, sl in summary["slices"].items():
            for sp in SPEC_NAMES:
                # Write ew5 row first (clock = -1, label = EW5), then c0..c4
                ew = sl["daily_ew5"][sp]
                eh = ew["hac5"]
                cov = sl["coverage"]
                ew_row = {
                    "slice": sname, "spec": sp, "clock": -1, "label": "EW5",
                    "n_elig_total": cov["n_elig_sum"],
                    "n_eval_total": ew["n_eval_total"],
                    "n_priced_total": cov["n_priced_sum"],
                    "n_unbought_total": cov["n_unbought_sum"],
                    "n_unclosed_total": cov["n_unclosed_sum"],
                    "n_missing_total": cov["n_missing_sum"],
                    "coverage_rate": cov["priced_coverage_rate"] if sp == "priced_only" else cov["train_mark_coverage_rate"],
                    "n_valid_days_partial": eh["partial_spearman"]["n"],
                    "n_pred_degenerate_days": ew["n_clock_days_pred_degenerate"],
                    "partial_spearman_mean": eh["partial_spearman"]["mean"],
                    "partial_spearman_se": eh["partial_spearman"]["hac_se"],
                    "partial_spearman_t": eh["partial_spearman"]["hac_t"],
                    "partial_spearman_ci_lo": eh["partial_spearman"]["ci95_low"],
                    "partial_spearman_ci_hi": eh["partial_spearman"]["ci95_high"],
                    "raw_spearman_mean": eh["raw_spearman"]["mean"],
                    "raw_spearman_t": eh["raw_spearman"]["hac_t"],
                    "q5_minus_q1_gross_bp_mean": eh["q5_minus_q1_gross_bp"]["mean"],
                    "q5_minus_q1_gross_bp_se": eh["q5_minus_q1_gross_bp"]["hac_se"],
                    "q5_minus_q1_gross_bp_t": eh["q5_minus_q1_gross_bp"]["hac_t"],
                    "q5_gross_bp_mean": eh["q5_gross_bp"]["mean"],
                    "q1_gross_bp_mean": eh["q1_gross_bp"]["mean"],
                    "q5_pred_bp_mean": eh["q5_pred_bp"]["mean"],
                    "q1_pred_bp_mean": eh["q1_pred_bp"]["mean"],
                    "mean_pred_bp": eh["mean_pred_bp"]["mean"],
                    "mean_real_bp": eh["mean_real_bp"]["mean"],
                    "mean_bias_bp": eh["mean_bias_bp"]["mean"],
                    "mean_bias_t": eh["mean_bias_bp"]["hac_t"],
                    "abs_mean_bias_bp": eh["abs_mean_bias_bp"]["mean"],
                    "mse_dm_zero_bp2": eh["mse_dm_zero_bp2"]["mean"],
                    "mse_dm_model_bp2": eh["mse_dm_model_bp2"]["mean"],
                    "delta_mse_dm_bp2": eh["delta_mse_dm_bp2"]["mean"],
                    "delta_mse_dm_t": eh["delta_mse_dm_bp2"]["hac_t"],
                    "cs_r2_dm_mean": eh["cs_r2_dm"]["mean"],
                    "agg_cs_r2_dm": ew["agg_cs_r2_dm"],
                    "delta_mse_total_bp2": eh["delta_mse_total_bp2"]["mean"],
                    "delta_mse_total_t": eh["delta_mse_total_bp2"]["hac_t"],
                }
                w.writerow({kk: ("" if vv is None else vv) for kk, vv in ew_row.items()})
                for k in range(N_CLOCKS):
                    ck = sl["clocks"][f"c{k}"]
                    cc = ck["coverage"]
                    cs = ck[sp]
                    ch = cs["hac5"]
                    row = {
                        "slice": sname, "spec": sp, "clock": k, "label": CLOCK_LABELS[k],
                        "n_elig_total": cc["n_elig_total"],
                        "n_eval_total": cs["n_eval_total"],
                        "n_priced_total": cc["n_priced_total"],
                        "n_unbought_total": cc["n_unbought_total"],
                        "n_unclosed_total": cc["n_unclosed_total"],
                        "n_missing_total": cc["n_missing_total"],
                        "coverage_rate": cc["priced_coverage_rate"] if sp == "priced_only" else cc["train_mark_coverage_rate"],
                        "n_valid_days_partial": cs["n_valid_days_partial"],
                        "n_pred_degenerate_days": cs["n_pred_degenerate_days"],
                        "partial_spearman_mean": ch["partial_spearman"]["mean"],
                        "partial_spearman_se": ch["partial_spearman"]["hac_se"],
                        "partial_spearman_t": ch["partial_spearman"]["hac_t"],
                        "partial_spearman_ci_lo": ch["partial_spearman"]["ci95_low"],
                        "partial_spearman_ci_hi": ch["partial_spearman"]["ci95_high"],
                        "raw_spearman_mean": ch["raw_spearman"]["mean"],
                        "raw_spearman_t": ch["raw_spearman"]["hac_t"],
                        "q5_minus_q1_gross_bp_mean": ch["q5_minus_q1_gross_bp"]["mean"],
                        "q5_minus_q1_gross_bp_se": ch["q5_minus_q1_gross_bp"]["hac_se"],
                        "q5_minus_q1_gross_bp_t": ch["q5_minus_q1_gross_bp"]["hac_t"],
                        "q5_gross_bp_mean": ch["q5_gross_bp"]["mean"],
                        "q1_gross_bp_mean": ch["q1_gross_bp"]["mean"],
                        "q5_pred_bp_mean": ch["q5_pred_bp"]["mean"],
                        "q1_pred_bp_mean": ch["q1_pred_bp"]["mean"],
                        "mean_pred_bp": ch["mean_pred_bp"]["mean"],
                        "mean_real_bp": ch["mean_real_bp"]["mean"],
                        "mean_bias_bp": ch["mean_bias_bp"]["mean"],
                        "mean_bias_t": ch["mean_bias_bp"]["hac_t"],
                        "abs_mean_bias_bp": ch["abs_mean_bias_bp"]["mean"],
                        "mse_dm_zero_bp2": ch["mse_dm_zero_bp2"]["mean"],
                        "mse_dm_model_bp2": ch["mse_dm_model_bp2"]["mean"],
                        "delta_mse_dm_bp2": ch["delta_mse_dm_bp2"]["mean"],
                        "delta_mse_dm_t": ch["delta_mse_dm_bp2"]["hac_t"],
                        "cs_r2_dm_mean": ch["cs_r2_dm"]["mean"],
                        "agg_cs_r2_dm": cs["agg_cs_r2_dm"],
                        "delta_mse_total_bp2": ch["delta_mse_total_bp2"]["mean"],
                        "delta_mse_total_t": ch["delta_mse_total_bp2"]["hac_t"],
                    }
                    w.writerow({kk: ("" if vv is None else vv) for kk, vv in row.items()})
    if SEC_CODE_SCAN_RE.search(tmp_clk.read_text(encoding="utf-8")):
        raise RuntimeError("security-code leak detected in clock_summary.csv")
    os.replace(tmp_clk, clk_path)
    return [daily_path, clk_path]


def run(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt_dir = out_dir / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    progress_path = out_dir / "server_progress.json"

    by_date, warmup_dates, dev_dates, manifest_hashes = load_verified_manifest()
    folds = build_expanding_folds(dev_dates)
    if len(folds) != 13:
        raise RuntimeError(f"expected 13 expanding folds, got {len(folds)}")

    max_dev_idx = (INIT_TRAIN_DAYS + args.pilot_eval_days) if args.pilot_eval_days else len(dev_dates)
    target_dev = dev_dates[:max_dev_idx]

    eval_start_to_fold = {int(f["eval_start_idx"]): f for f in folds}
    day_to_fold_id: Dict[int, int] = {}
    for f in folds:
        for di in range(int(f["eval_start_idx"]), int(f["eval_end_idx_excl"])):
            day_to_fold_id[di] = int(f["fold"])

    extractor: Optional[CppParquetExtractor] = None
    if args.extractor:
        extractor = CppParquetExtractor(Path(args.extractor))

    turn_hist = Rolling5mTurnoverHistory()
    ridge_state = ExpandingClockRidgeState()
    fold_signatures: List[Dict[str, object]] = []
    cur_coefs_g: Optional[List[np.ndarray]] = None
    max_unrounded_vs_rounded_diff = 0.0

    records: List[Dict[str, object]] = []
    total_days_all = len(warmup_dates) + len(target_dev)
    total_bytes_fetched = 0
    input_bucket_sha_chain: List[str] = []

    try:
        with ThreadPoolExecutor(max_workers=args.fetch_workers) as pool:
            step_i = 0
            for day in warmup_dates:
                step_i += 1
                bkeys = [(RQ1M_PREFIX + by_date[day][f"{b:03d}"]["path"], by_date[day][f"{b:03d}"]) for b in range(12)]
                raw_buckets = list(pool.map(_fetch_verified_bucket, bkeys))
                total_bytes_fetched += sum(len(x) for x in raw_buckets)
                for _, rec in bkeys:
                    input_bucket_sha_chain.append(str(rec["sha256"]))
                codes, arr = extractor.decode_day(day, raw_buckets) if extractor else decode_day_pyarrow(day, raw_buckets)
                process_clockresid_day(
                    day, codes, arr[0], arr[1], arr[2], arr[3], arr[4], arr[5],
                    turn_hist, ridge_state, stage="warmup",
                )
                if step_i == 1 or step_i % 10 == 0:
                    print(f"[{now_bj()}] {step_i}/{total_days_all} stg=warmup day={day} elapsed={time.perf_counter()-t0:.1f}s", flush=True)

            for dev_idx, day in enumerate(target_dev):
                step_i += 1
                if dev_idx in eval_start_to_fold:
                    fmeta = eval_start_to_fold[dev_idx]
                    cur_coefs_g, _cur_coefs_n, fsig = ridge_state.fit_fold(fmeta)
                    fold_signatures.append(fsig)
                    for k in range(N_CLOCKS):
                        rounded_c = np.array(fsig["clocks"][f"c{k}"]["coef_gross"], dtype=np.float64)
                        max_unrounded_vs_rounded_diff = max(
                            max_unrounded_vs_rounded_diff,
                            float(np.max(np.abs(cur_coefs_g[k] - rounded_c))),
                        )
                    print(
                        f"[{now_bj()}] FOLD {fmeta['fold']} fitted: train={fmeta['train_days']}d "
                        f"({fmeta['train_start_date']}..{fmeta['train_end_date']}), "
                        f"eval={fmeta['eval_days']}d ({fmeta['eval_start_date']}..{fmeta['eval_end_date']}), "
                        f"sig={fsig['fold_signature_sha256'][:12]}",
                        flush=True,
                    )

                bkeys = [(RQ1M_PREFIX + by_date[day][f"{b:03d}"]["path"], by_date[day][f"{b:03d}"]) for b in range(12)]
                raw_buckets = list(pool.map(_fetch_verified_bucket, bkeys))
                total_bytes_fetched += sum(len(x) for x in raw_buckets)
                for _, rec in bkeys:
                    input_bucket_sha_chain.append(str(rec["sha256"]))
                codes, arr = extractor.decode_day(day, raw_buckets) if extractor else decode_day_pyarrow(day, raw_buckets)

                if dev_idx < INIT_TRAIN_DAYS:
                    process_clockresid_day(
                        day, codes, arr[0], arr[1], arr[2], arr[3], arr[4], arr[5],
                        turn_hist, ridge_state, stage="train_only",
                    )
                else:
                    day_rec = process_clockresid_day(
                        day, codes, arr[0], arr[1], arr[2], arr[3], arr[4], arr[5],
                        turn_hist, ridge_state, stage="eval",
                        fold_id=day_to_fold_id[dev_idx],
                        coefs_gross=cur_coefs_g,
                    )
                    assert day_rec is not None
                    records.append(day_rec)
                    atomic_write_json(ckpt_dir / f"{day}.json", day_rec)

                if step_i % 10 == 0 or step_i == total_days_all:
                    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    elapsed = time.perf_counter() - t0
                    atomic_write_json(progress_path, {
                        "at": now_bj(),
                        "state": "running",
                        "phase": "pilot" if args.pilot_eval_days else "full",
                        "days_processed": step_i,
                        "total_days": total_days_all,
                        "eval_days_completed": len(records),
                        "folds_fitted": len(fold_signatures),
                        "last_day": day,
                        "elapsed_sec": round(elapsed, 2),
                        "max_rss_mib": round(rss_kb / 1024.0, 2),
                        "bytes_fetched": total_bytes_fetched,
                    })
                    print(
                        f"[{now_bj()}] {step_i}/{total_days_all} day={day} "
                        f"eval_done={len(records)} folds={len(fold_signatures)} "
                        f"elapsed={elapsed:.1f}s rss={rss_kb/1024:.1f}MiB",
                        flush=True,
                    )
    finally:
        if extractor is not None:
            extractor.close()

    elapsed = time.perf_counter() - t0
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    input_chain_sha256 = sha256_bytes("".join(input_bucket_sha_chain).encode("ascii"))

    slices: Dict[str, object] = {}
    if args.pilot_eval_days:
        slices[f"pilot_eval_{len(records)}"] = summarize_clockresid_slice(records)
    else:
        if len(records) != 248 or len(fold_signatures) != 13:
            raise RuntimeError(f"expected 248 eval days and 13 folds, got {len(records)} / {len(fold_signatures)}")
        slices["eval_248"] = summarize_clockresid_slice(records)
        slices["first_half_124"] = summarize_clockresid_slice(records[:124])
        slices["second_half_124"] = summarize_clockresid_slice(records[124:])

    fold_sig_sha = sha256_bytes(
        json.dumps(fold_signatures, sort_keys=True, separators=(",", ":")).encode("ascii")
    )
    if args.expected_fold_sig_sha256 and fold_sig_sha != args.expected_fold_sig_sha256:
        raise RuntimeError(
            f"v8 fold_signatures_sha256 parity FAILED: got {fold_sig_sha}, expected {args.expected_fold_sig_sha256}"
        )

    summary = {
        "schema": "sirui-clockresid-v11-summary-v1",
        "generated_at": now_bj(),
        "mode": f"pilot_eval_{args.pilot_eval_days}" if args.pilot_eval_days else "full_248",
        "frozen_upstream_ref": "wip/t0live-sellforecast@9bcc7ab18654d9c70bdb99501a2862a53fc69a74",
        "diagnostic_only_gross_direction_not_net_return": True,
        "unrounded_float64_coefficients_used": True,
        "max_unrounded_vs_foldsig_10dec_diff": max_unrounded_vs_rounded_diff,
        "sql_queries_executed": 0,
        "feature_names": list(FEATURE_NAMES),
        "clock_labels": list(CLOCK_LABELS),
        "manifest_hashes": manifest_hashes,
        "input_bucket_sha256_chain": input_chain_sha256,
        "warmup_calendar": {"count": len(warmup_dates), "start": warmup_dates[0], "end": warmup_dates[-1]},
        "init_train_calendar": {"count": INIT_TRAIN_DAYS, "start": dev_dates[0], "end": dev_dates[INIT_TRAIN_DAYS - 1]},
        "eval_calendar": {
            "count": len(records),
            "start": records[0]["date"],
            "end": records[-1]["date"],
            "calendar_sha256": sha256_bytes("\n".join(str(r["date"]) for r in records).encode("ascii")),
        },
        "runtime": {
            "elapsed_sec": round(elapsed, 2),
            "max_rss_mib": round(rss_kb / 1024.0, 2),
            "bytes_fetched": total_bytes_fetched,
            "fetch_workers": args.fetch_workers,
            "decoder": "cpp_arrow_parquet" if args.extractor else "pyarrow",
        },
        "fold_signatures_sha256": fold_sig_sha,
        "fold_signatures": fold_signatures,
        "slices": slices,
    }

    csv_paths = write_clockresid_csvs(out_dir, records, summary)
    folds_path = out_dir / "fold_signatures.json"
    atomic_write_json(folds_path, {"feature_names": list(FEATURE_NAMES), "folds": fold_signatures})
    summary_path = out_dir / "summary.json"
    atomic_write_json(summary_path, summary)

    sha_lines = [f"{sha256_file(p)}  {p.name}" for p in [summary_path, folds_path, *csv_paths]]
    (out_dir / "SHA256SUMS.txt").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    atomic_write_json(progress_path, {
        "at": now_bj(),
        "state": "completed",
        "phase": "pilot" if args.pilot_eval_days else "full",
        "days_processed": total_days_all,
        "total_days": total_days_all,
        "eval_days_completed": len(records),
        "folds_fitted": len(fold_signatures),
        "elapsed_sec": round(elapsed, 2),
        "max_rss_mib": round(rss_kb / 1024.0, 2),
        "fold_signatures_sha256": fold_sig_sha,
        "summary_sha256": sha256_file(summary_path),
    })
    print(json.dumps({
        "status": "ok",
        "mode": summary["mode"],
        "fold_signatures_sha256": fold_sig_sha,
        "max_unrounded_vs_10dec_diff": max_unrounded_vs_rounded_diff,
        "elapsed_sec": round(elapsed, 2),
    }, ensure_ascii=False), flush=True)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", required=True)
    p.add_argument("--extractor", default=None)
    p.add_argument("--pilot-eval-days", type=int, default=0)
    p.add_argument("--fetch-workers", type=int, default=4)
    p.add_argument("--expected-fold-sig-sha256", default=None)
    args = p.parse_args()
    run(args)


if __name__ == "__main__":
    main()
