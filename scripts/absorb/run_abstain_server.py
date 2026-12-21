#!/usr/bin/env python3
"""Server runner for sirui-factor-1221 [abstain] v9 on signed wenjie rq1m-full S3 cache.

Strictly Dev-only (<= 2025-09-30), zero SQL, read-only on wenjie S3, freezes minutetarget v8
(20d warmup + 60d init train + 13 expanding folds / 248 eval days), zero per-security exports.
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

from abstain_core import (
    ABSTAIN_ARM_NAMES,
    ABSTAIN_PAIR_SPECS,
    AbstainStockTracker,
    flatten_abstain_day,
    process_abstain_day,
    summarize_abstain_slice,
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


def write_abstain_csvs(
    out_dir: Path,
    records: Sequence[Dict[str, object]],
    summary: Dict[str, object],
) -> List[Path]:
    daily_path = out_dir / "daily_abstain.csv"
    flat_rows = [flatten_abstain_day(r) for r in records]
    cols = list(flat_rows[0].keys())
    tmp_daily = daily_path.with_suffix(".csv.tmp")
    with tmp_daily.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for row in flat_rows:
            w.writerow({k: ("" if row[k] is None else row[k]) for k in cols})
    if SEC_CODE_SCAN_RE.search(tmp_daily.read_text(encoding="utf-8")):
        raise RuntimeError("security-code leak detected in daily_abstain.csv")
    os.replace(tmp_daily, daily_path)

    clk_path = out_dir / "clock_summary.csv"
    clk_cols = [
        "slice", "clock", "label", "mean_eligible_pool",
        "c_selected_total", "t_retained_total", "retention_rate", "active_days_t", "m_shortfall_slots",
        "per_intent_pred_net_c_bp", "per_intent_pred_net_t_bp",
        "arm_c_gross_c", "arm_c_net_c", "arm_c_net_m",
        "arm_t_gross_c", "arm_t_net_c", "arm_t_net_c_t", "arm_t_net_m",
        "arm_drop_gross_c", "arm_drop_net_c", "arm_drop_net_m",
        "arm_m_gross_c", "arm_m_net_c", "arm_m_net_m",
        "arm_a_gross_c", "arm_a_net_c",
        "t_minus_m_gross_c", "t_minus_m_gross_c_t", "t_minus_m_net_c", "t_minus_m_net_c_t", "t_minus_m_net_m",
        "t_minus_c_net_c", "t_minus_c_net_c_t",
        "c_minus_a_net_c",
    ]
    tmp_clk = clk_path.with_suffix(".csv.tmp")
    with tmp_clk.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=clk_cols)
        w.writeheader()
        for sname, sl in summary["slices"].items():
            for k in range(N_CLOCKS):
                ck = sl["clocks"][f"c{k}"]
                cc = ck["arms"]["arm_c_orig"]["hac5"]
                ct = ck["arms"]["arm_t_abstain"]["hac5"]
                cd = ck["arms"]["arm_drop"]["hac5"]
                cm = ck["arms"]["arm_m_matched_a"]["hac5"]
                ca = ck["arms"]["arm_a_orig"]["hac5"]
                p_tm = ck["pairs"]["t_minus_m"]
                p_tc = ck["pairs"]["t_minus_c"]
                p_ca = ck["pairs"]["c_minus_a"]
                row = {
                    "slice": sname, "clock": k, "label": CLOCK_LABELS[k],
                    "mean_eligible_pool": ck["mean_eligible_pool"],
                    "c_selected_total": ck["c_selected_total"],
                    "t_retained_total": ck["t_retained_total"],
                    "retention_rate": ck["retention_rate"],
                    "active_days_t": ck["active_days_t"],
                    "m_shortfall_slots": ck["m_shortfall_slots"],
                    "per_intent_pred_net_c_bp": ck["per_intent_pred_net_c_bp"],
                    "per_intent_pred_net_t_bp": ck["per_intent_pred_net_t_bp"],
                    "arm_c_gross_c": cc["gross_bp_closed"]["mean"],
                    "arm_c_net_c": cc["net_bp_closed"]["mean"],
                    "arm_c_net_m": cc["net_bp_mark"]["mean"],
                    "arm_t_gross_c": ct["gross_bp_closed"]["mean"],
                    "arm_t_net_c": ct["net_bp_closed"]["mean"],
                    "arm_t_net_c_t": ct["net_bp_closed"]["hac_t"],
                    "arm_t_net_m": ct["net_bp_mark"]["mean"],
                    "arm_drop_gross_c": cd["gross_bp_closed"]["mean"],
                    "arm_drop_net_c": cd["net_bp_closed"]["mean"],
                    "arm_drop_net_m": cd["net_bp_mark"]["mean"],
                    "arm_m_gross_c": cm["gross_bp_closed"]["mean"],
                    "arm_m_net_c": cm["net_bp_closed"]["mean"],
                    "arm_m_net_m": cm["net_bp_mark"]["mean"],
                    "arm_a_gross_c": ca["gross_bp_closed"]["mean"],
                    "arm_a_net_c": ca["net_bp_closed"]["mean"],
                    "t_minus_m_gross_c": p_tm["diff_gross_bp_closed"]["mean"],
                    "t_minus_m_gross_c_t": p_tm["diff_gross_bp_closed"]["hac_t"],
                    "t_minus_m_net_c": p_tm["diff_net_bp_closed"]["mean"],
                    "t_minus_m_net_c_t": p_tm["diff_net_bp_closed"]["hac_t"],
                    "t_minus_m_net_m": p_tm["diff_net_bp_mark"]["mean"],
                    "t_minus_c_net_c": p_tc["diff_net_bp_closed"]["mean"],
                    "t_minus_c_net_c_t": p_tc["diff_net_bp_closed"]["hac_t"],
                    "c_minus_a_net_c": p_ca["diff_net_bp_closed"]["mean"],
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
    cur_coefs_g: Optional[List] = None

    records: List[Dict[str, object]] = []
    c_scores_all_list: List[np.ndarray] = []
    c_scores_h1_list: List[np.ndarray] = []
    c_scores_h2_list: List[np.ndarray] = []
    trk_all = AbstainStockTracker()
    trk_h1 = AbstainStockTracker()
    trk_h2 = AbstainStockTracker()
    h1_set = set(dev_dates[INIT_TRAIN_DAYS:INIT_TRAIN_DAYS + 124])
    h2_set = set(dev_dates[INIT_TRAIN_DAYS + 124:])

    total_days_all = len(warmup_dates) + len(target_dev)
    total_bytes_fetched = 0
    input_bucket_sha_chain: List[str] = []

    try:
        with ThreadPoolExecutor(max_workers=args.fetch_workers) as pool:
            step_i = 0
            # 1) 20-day pre-July warmup
            for day in warmup_dates:
                step_i += 1
                bkeys = [(RQ1M_PREFIX + by_date[day][f"{b:03d}"]["path"], by_date[day][f"{b:03d}"]) for b in range(12)]
                raw_buckets = list(pool.map(_fetch_verified_bucket, bkeys))
                total_bytes_fetched += sum(len(x) for x in raw_buckets)
                for _, rec in bkeys:
                    input_bucket_sha_chain.append(str(rec["sha256"]))
                codes, arr = extractor.decode_day(day, raw_buckets) if extractor else decode_day_pyarrow(day, raw_buckets)
                process_abstain_day(
                    day, codes, arr[0], arr[1], arr[2], arr[3], arr[4], arr[5],
                    turn_hist, ridge_state, stage="warmup",
                )
                if step_i == 1 or step_i % 10 == 0:
                    print(f"[{now_bj()}] {step_i}/{total_days_all} stg=warmup day={day} elapsed={time.perf_counter()-t0:.1f}s", flush=True)

            # 2) Dev 308 days: first 60 train_only, then 248 eval across 13 frozen v8 folds
            for dev_idx, day in enumerate(target_dev):
                step_i += 1
                if dev_idx in eval_start_to_fold:
                    fmeta = eval_start_to_fold[dev_idx]
                    # Fit exact v8 ridge; cur_coefs_g holds unrounded float64 vectors!
                    cur_coefs_g, _cur_coefs_n, fsig = ridge_state.fit_fold(fmeta)
                    fold_signatures.append(fsig)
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
                    process_abstain_day(
                        day, codes, arr[0], arr[1], arr[2], arr[3], arr[4], arr[5],
                        turn_hist, ridge_state, stage="train_only",
                    )
                else:
                    day_rec, mem_ev = process_abstain_day(
                        day, codes, arr[0], arr[1], arr[2], arr[3], arr[4], arr[5],
                        turn_hist, ridge_state, stage="eval",
                        fold_id=day_to_fold_id[dev_idx],
                        coefs_gross=cur_coefs_g,
                    )
                    assert day_rec is not None and mem_ev is not None
                    records.append(day_rec)
                    atomic_write_json(ckpt_dir / f"{day}.json", day_rec)
                    c_scores_all_list.append(mem_ev["c_scores"])
                    trk_all.add_day(mem_ev["pool_ids"], mem_ev["arm_events"])
                    if day in h1_set:
                        c_scores_h1_list.append(mem_ev["c_scores"])
                        trk_h1.add_day(mem_ev["pool_ids"], mem_ev["arm_events"])
                    elif day in h2_set:
                        c_scores_h2_list.append(mem_ev["c_scores"])
                        trk_h2.add_day(mem_ev["pool_ids"], mem_ev["arm_events"])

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

    c_scores_all = np.concatenate(c_scores_all_list) if c_scores_all_list else np.empty(0, dtype=np.float64)
    c_scores_h1 = np.concatenate(c_scores_h1_list) if c_scores_h1_list else np.empty(0, dtype=np.float64)
    c_scores_h2 = np.concatenate(c_scores_h2_list) if c_scores_h2_list else np.empty(0, dtype=np.float64)

    slices: Dict[str, object] = {}
    if args.pilot_eval_days:
        slices[f"pilot_eval_{len(records)}"] = summarize_abstain_slice(records, trk_all.summary(), c_scores_all)
    else:
        if len(records) != 248 or len(fold_signatures) != 13:
            raise RuntimeError(f"expected 248 eval days and 13 folds, got {len(records)} / {len(fold_signatures)}")
        slices["eval_248"] = summarize_abstain_slice(records, trk_all.summary(), c_scores_all)
        slices["first_half_124"] = summarize_abstain_slice(records[:124], trk_h1.summary(), c_scores_h1)
        slices["second_half_124"] = summarize_abstain_slice(records[124:], trk_h2.summary(), c_scores_h2)

    fold_sig_sha = sha256_bytes(
        json.dumps(fold_signatures, sort_keys=True, separators=(",", ":")).encode("ascii")
    )
    if args.expected_fold_sig_sha256 and fold_sig_sha != args.expected_fold_sig_sha256:
        raise RuntimeError(
            f"v8 fold_signatures_sha256 parity FAILED: got {fold_sig_sha}, expected {args.expected_fold_sig_sha256}"
        )

    summary = {
        "schema": "sirui-abstain-v9-summary-v1",
        "generated_at": now_bj(),
        "mode": f"pilot_eval_{args.pilot_eval_days}" if args.pilot_eval_days else "full_248",
        "frozen_upstream_ref": "wip/t0live-minutetarget@17e2be30edcab03b028752bdfe5f6c87d43bed4c",
        "diagnostic_only_no_inventory_claim": True,
        "unclosed_not_real_liquidation": True,
        "unrounded_float64_coefficients_used": True,
        "strict_positive_threshold_bp": 0.0,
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

    csv_paths = write_abstain_csvs(out_dir, records, summary)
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
