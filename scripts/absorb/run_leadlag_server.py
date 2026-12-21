#!/usr/bin/env python3
"""Server runner for sirui-factor-1221 [leadlag] v7 on signed wenjie rq1m-full S3 cache.

Strictly Dev-only (<= 2025-09-30), zero SQL, read-only on wenjie S3, 40-day two-stage
strictly causal warmup (20d turnover + 20d frozen-leader regression), zero per-security exports.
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
from typing import Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "absorb"))

from absorb_core import DEV_END, DEV_START
from leadlag_core import (
    CLOCK_LABELS,
    LEADLAG_STAGE2_START,
    LEADLAG_WARMUP_END,
    LEADLAG_WARMUP_START,
    N_CLOCKS,
    LeadLagHistory,
    LeadLagStockTracker,
    evaluate_leadlag_day,
    flatten_leadlag_day,
    summarize_leadlag_slice,
)
from run_absorb_server import (
    EXPECTED_MINUTE_MANIFEST_SHA256,
    EXPECTED_SUCCESS_SHA256,
    EXPECTED_TRANSFER_MANIFEST_SHA256,
    RQ1M_PREFIX,
    SEC_CODE_SCAN_RE,
    CppParquetExtractor,
    _fetch_verified_bucket,
    atomic_write_json,
    decode_day_pyarrow,
    now_bj,
    sha256_bytes,
    sha256_file,
)
from storage_lifecycle_cli import NativeS3


def load_verified_manifest_40w() -> Tuple[
    Dict[str, Dict[str, Dict[str, object]]],
    List[str],
    List[str],
    List[str],
    Dict[str, str],
]:
    s3 = NativeS3("wenjie")
    success_raw = s3.get(RQ1M_PREFIX + "_SUCCESS")
    tm_raw = s3.get(RQ1M_PREFIX + "TRANSFER_MANIFEST.json")
    man_raw = s3.get(RQ1M_PREFIX + "manifest.json")
    if success_raw is None or tm_raw is None or man_raw is None:
        raise RuntimeError("missing signed rq1m-full manifest files on wenjie S3")

    success_sha = sha256_bytes(success_raw)
    tm_sha = sha256_bytes(tm_raw)
    man_sha = sha256_bytes(man_raw)
    success_doc = json.loads(success_raw.decode("utf-8"))
    if success_sha != EXPECTED_SUCCESS_SHA256:
        raise RuntimeError(f"_SUCCESS sha256 mismatch: {success_sha}")
    if tm_sha != EXPECTED_TRANSFER_MANIFEST_SHA256 or success_doc.get("manifest_sha256") != tm_sha:
        raise RuntimeError(f"TRANSFER_MANIFEST sha256 mismatch: {tm_sha}")
    if man_sha != EXPECTED_MINUTE_MANIFEST_SHA256:
        raise RuntimeError(f"manifest.json sha256 mismatch: {man_sha}")

    man_doc = json.loads(man_raw.decode("utf-8"))
    if not man_doc.get("complete") or man_doc.get("adjust_type") != "none":
        raise RuntimeError("unexpected rq1m-full manifest flags")

    tm_doc = json.loads(tm_raw.decode("utf-8"))
    by_date: Dict[str, Dict[str, Dict[str, object]]] = {}
    for rec in tm_doc["files"]:
        p = rec["path"]
        if not p.startswith("stocks/XSHE/"):
            continue
        parts = p.split("/")
        if len(parts) != 4 or not parts[3].endswith(".parquet"):
            raise RuntimeError(f"unexpected XSHE path: {p}")
        d = parts[3][:-8]
        if LEADLAG_WARMUP_START <= d <= DEV_END:
            by_date.setdefault(d, {})[parts[2]] = rec

    all_dates = sorted(by_date.keys())
    stage1 = [d for d in all_dates if LEADLAG_WARMUP_START <= d < LEADLAG_STAGE2_START]
    stage2 = [d for d in all_dates if LEADLAG_STAGE2_START <= d <= LEADLAG_WARMUP_END]
    dev_dates = [d for d in all_dates if DEV_START <= d <= DEV_END]

    if len(stage1) != 20 or stage1[0] != LEADLAG_WARMUP_START:
        raise RuntimeError(f"unexpected stage1 warmup calendar: len={len(stage1)}")
    if len(stage2) != 20 or stage2[0] != LEADLAG_STAGE2_START or stage2[-1] != LEADLAG_WARMUP_END:
        raise RuntimeError(f"unexpected stage2 warmup calendar: len={len(stage2)}")
    if len(dev_dates) != 308 or dev_dates[0] != DEV_START or dev_dates[-1] != DEV_END:
        raise RuntimeError(f"unexpected dev calendar: len={len(dev_dates)}")

    expected_buckets = {f"{i:03d}" for i in range(12)}
    for d in stage1 + stage2 + dev_dates:
        if set(by_date[d].keys()) != expected_buckets:
            raise RuntimeError(f"incomplete XSHE buckets on {d}")

    hashes = {
        "success_sha256": success_sha,
        "transfer_manifest_sha256": tm_sha,
        "minute_manifest_sha256": man_sha,
    }
    return by_date, stage1, stage2, dev_dates, hashes


def write_leadlag_csvs(
    out_dir: Path,
    records: Sequence[Dict[str, object]],
    summary: Dict[str, object],
) -> List[Path]:
    daily_path = out_dir / "daily_leadlag.csv"
    flat_rows = [flatten_leadlag_day(r) for r in records]
    cols = list(flat_rows[0].keys())
    tmp_daily = daily_path.with_suffix(".csv.tmp")
    with tmp_daily.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for row in flat_rows:
            w.writerow({k: ("" if row[k] is None else row[k]) for k in cols})
    if SEC_CODE_SCAN_RE.search(tmp_daily.read_text(encoding="utf-8")):
        raise RuntimeError("security-code leak detected in daily_leadlag.csv")
    os.replace(tmp_daily, daily_path)

    clk_path = out_dir / "clock_summary.csv"
    clk_cols = [
        "slice", "clock", "label", "triggered_days", "total_days",
        "mean_qualified_pool", "var_degenerate_total", "dup_excluded_a_total", "dup_excluded_b_total",
        "arm_a_intents", "arm_a_cash", "arm_a_priced", "arm_a_unbought", "arm_a_unclosed",
        "arm_a_gross_c", "arm_a_fee_c", "arm_a_tick_c", "arm_a_net_c", "arm_a_net_c_t", "arm_a_net_m",
        "arm_b_intents", "arm_b_cash", "arm_b_priced", "arm_b_unbought", "arm_b_unclosed",
        "arm_b_gross_c", "arm_b_fee_c", "arm_b_tick_c", "arm_b_net_c", "arm_b_net_c_t", "arm_b_net_m",
        "arm_b_be_rt_ticks_c",
        "diff_b_minus_a_net_c", "diff_b_minus_a_net_c_se", "diff_b_minus_a_net_c_t",
        "diff_b_minus_a_net_m", "diff_b_minus_a_net_m_t",
    ]
    tmp_clk = clk_path.with_suffix(".csv.tmp")
    with tmp_clk.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=clk_cols)
        w.writeheader()
        for sname, sl in summary["slices"].items():
            for k in range(N_CLOCKS):
                ck = sl["clocks"][f"c{k}"]
                aa = ck["arms"]["arm_a_reversal"]
                ab = ck["arms"]["arm_b_leadlag"]
                dc = ck["diff_net_bp_closed_hac5"]
                dm = ck["diff_net_bp_mark_hac5"]
                w.writerow({
                    "slice": sname,
                    "clock": k,
                    "label": CLOCK_LABELS[k],
                    "triggered_days": ck["triggered_days"],
                    "total_days": ck["total_days"],
                    "mean_qualified_pool": ck["mean_qualified_pool"],
                    "var_degenerate_total": ck["var_degenerate_total"],
                    "dup_excluded_a_total": ck["dup_excluded_a_total"],
                    "dup_excluded_b_total": ck["dup_excluded_b_total"],
                    "arm_a_intents": aa["totals"]["intents"],
                    "arm_a_cash": aa["totals"]["cash_slots"],
                    "arm_a_priced": aa["totals"]["priced"],
                    "arm_a_unbought": aa["totals"]["unbought"],
                    "arm_a_unclosed": aa["totals"]["unclosed"],
                    "arm_a_gross_c": aa["hac5"]["gross_bp_closed"]["mean"],
                    "arm_a_fee_c": aa["hac5"]["fee_bp_closed"]["mean"],
                    "arm_a_tick_c": aa["hac5"]["tick_bp_closed"]["mean"],
                    "arm_a_net_c": aa["hac5"]["net_bp_closed"]["mean"],
                    "arm_a_net_c_t": aa["hac5"]["net_bp_closed"]["hac_t"],
                    "arm_a_net_m": aa["hac5"]["net_bp_mark"]["mean"],
                    "arm_b_intents": ab["totals"]["intents"],
                    "arm_b_cash": ab["totals"]["cash_slots"],
                    "arm_b_priced": ab["totals"]["priced"],
                    "arm_b_unbought": ab["totals"]["unbought"],
                    "arm_b_unclosed": ab["totals"]["unclosed"],
                    "arm_b_gross_c": ab["hac5"]["gross_bp_closed"]["mean"],
                    "arm_b_fee_c": ab["hac5"]["fee_bp_closed"]["mean"],
                    "arm_b_tick_c": ab["hac5"]["tick_bp_closed"]["mean"],
                    "arm_b_net_c": ab["hac5"]["net_bp_closed"]["mean"],
                    "arm_b_net_c_t": ab["hac5"]["net_bp_closed"]["hac_t"],
                    "arm_b_net_m": ab["hac5"]["net_bp_mark"]["mean"],
                    "arm_b_be_rt_ticks_c": ab["agg_be_roundtrip_ticks_closed"],
                    "diff_b_minus_a_net_c": dc["mean"],
                    "diff_b_minus_a_net_c_se": dc["hac_se"],
                    "diff_b_minus_a_net_c_t": dc["hac_t"],
                    "diff_b_minus_a_net_m": dm["mean"],
                    "diff_b_minus_a_net_m_t": dm["hac_t"],
                })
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

    by_date, stage1, stage2, dev_dates, manifest_hashes = load_verified_manifest_40w()
    target_dev = dev_dates[:args.pilot_days] if args.pilot_days else dev_dates
    schedule = [(d, "warmup_stage1") for d in stage1] + [(d, "warmup_stage2") for d in stage2] + [(d, "dev") for d in target_dev]
    h1_set = set(dev_dates[:154])
    h2_set = set(dev_dates[154:])

    extractor: Optional[CppParquetExtractor] = None
    if args.extractor:
        extractor = CppParquetExtractor(Path(args.extractor))

    history = LeadLagHistory()
    records: List[Dict[str, object]] = []
    trk_all = LeadLagStockTracker()
    trk_h1 = LeadLagStockTracker()
    trk_h2 = LeadLagStockTracker()

    total_bytes_fetched = 0
    input_bucket_sha_chain: List[str] = []

    try:
        with ThreadPoolExecutor(max_workers=args.fetch_workers) as pool:
            for idx, (day, stg) in enumerate(schedule, 1):
                bucket_keys = [
                    (RQ1M_PREFIX + by_date[day][f"{b:03d}"]["path"], by_date[day][f"{b:03d}"])
                    for b in range(12)
                ]
                raw_buckets = list(pool.map(_fetch_verified_bucket, bucket_keys))
                total_bytes_fetched += sum(len(x) for x in raw_buckets)
                for _, rec in bucket_keys:
                    input_bucket_sha_chain.append(str(rec["sha256"]))

                if extractor is not None:
                    codes, arr = extractor.decode_day(day, raw_buckets)
                else:
                    codes, arr = decode_day_pyarrow(day, raw_buckets)

                day_rec, mem_ev = evaluate_leadlag_day(
                    day, codes,
                    arr[0], arr[1], arr[2], arr[3], arr[4], arr[5],
                    history, stage=stg,
                )
                if stg == "dev":
                    assert day_rec is not None and mem_ev is not None
                    records.append(day_rec)
                    atomic_write_json(ckpt_dir / f"{day}.json", day_rec)
                    trk_all.add_day(mem_ev["pool_ids"], mem_ev["arm_events"])
                    if day in h1_set:
                        trk_h1.add_day(mem_ev["pool_ids"], mem_ev["arm_events"])
                    elif day in h2_set:
                        trk_h2.add_day(mem_ev["pool_ids"], mem_ev["arm_events"])

                if idx == 1 or idx % 10 == 0 or idx == len(schedule):
                    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    elapsed = time.perf_counter() - t0
                    atomic_write_json(progress_path, {
                        "at": now_bj(),
                        "state": "running",
                        "phase": "pilot" if args.pilot_days else "full",
                        "stage": stg,
                        "days_processed": idx,
                        "total_days": len(schedule),
                        "dev_days_completed": len(records),
                        "last_day": day,
                        "elapsed_sec": round(elapsed, 2),
                        "max_rss_mib": round(rss_kb / 1024.0, 2),
                        "bytes_fetched": total_bytes_fetched,
                    })
                    print(
                        f"[{now_bj()}] {idx}/{len(schedule)} stg={stg} day={day} "
                        f"dev_done={len(records)} elapsed={elapsed:.1f}s rss={rss_kb/1024:.1f}MiB",
                        flush=True,
                    )
    finally:
        if extractor is not None:
            extractor.close()

    elapsed = time.perf_counter() - t0
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    input_chain_sha256 = sha256_bytes("".join(input_bucket_sha_chain).encode("ascii"))

    slices: Dict[str, object] = {}
    if args.pilot_days:
        slices[f"pilot_{len(records)}"] = summarize_leadlag_slice(records, trk_all.summary())
    else:
        if len(records) != 308:
            raise RuntimeError(f"expected 308 dev records, got {len(records)}")
        slices["dev_308"] = summarize_leadlag_slice(records, trk_all.summary())
        slices["first_half_154"] = summarize_leadlag_slice(records[:154], trk_h1.summary())
        slices["second_half_154"] = summarize_leadlag_slice(records[154:], trk_h2.summary())

    summary = {
        "schema": "sirui-leadlag-v7-summary-v1",
        "generated_at": now_bj(),
        "mode": f"pilot_{args.pilot_days}" if args.pilot_days else "full_308",
        "diagnostic_only_no_inventory_claim": True,
        "unclosed_not_real_liquidation": True,
        "sql_queries_executed": 0,
        "clock_labels": list(CLOCK_LABELS),
        "manifest_hashes": manifest_hashes,
        "input_bucket_sha256_chain": input_chain_sha256,
        "warmup_calendar": {
            "stage1_count": len(stage1),
            "stage1_start": stage1[0],
            "stage1_end": stage1[-1],
            "stage2_count": len(stage2),
            "stage2_start": stage2[0],
            "stage2_end": stage2[-1],
            "total_warmup_days": len(stage1) + len(stage2),
        },
        "dev_calendar": {
            "count": len(target_dev),
            "start": target_dev[0],
            "end": target_dev[-1],
            "calendar_sha256": sha256_bytes("\n".join(target_dev).encode("ascii")),
        },
        "runtime": {
            "elapsed_sec": round(elapsed, 2),
            "max_rss_mib": round(rss_kb / 1024.0, 2),
            "bytes_fetched": total_bytes_fetched,
            "fetch_workers": args.fetch_workers,
            "decoder": "cpp_arrow_parquet" if args.extractor else "pyarrow",
        },
        "slices": slices,
    }

    csv_paths = write_leadlag_csvs(out_dir, records, summary)
    summary_path = out_dir / "summary.json"
    atomic_write_json(summary_path, summary)

    sha_lines = [f"{sha256_file(p)}  {p.name}" for p in [summary_path, *csv_paths]]
    (out_dir / "SHA256SUMS.txt").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    atomic_write_json(progress_path, {
        "at": now_bj(),
        "state": "completed",
        "phase": "pilot" if args.pilot_days else "full",
        "days_processed": len(schedule),
        "total_days": len(schedule),
        "dev_days_completed": len(records),
        "elapsed_sec": round(elapsed, 2),
        "max_rss_mib": round(rss_kb / 1024.0, 2),
        "summary_sha256": sha256_file(summary_path),
    })
    print(json.dumps({"status": "ok", "mode": summary["mode"], "elapsed_sec": round(elapsed, 2)}, ensure_ascii=False), flush=True)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", required=True)
    p.add_argument("--extractor", default=None)
    p.add_argument("--pilot-days", type=int, default=0)
    p.add_argument("--fetch-workers", type=int, default=4)
    args = p.parse_args()
    run(args)


if __name__ == "__main__":
    main()
