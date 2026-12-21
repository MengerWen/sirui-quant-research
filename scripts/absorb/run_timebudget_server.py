#!/usr/bin/env python3
"""Server runner for sirui-factor-1221 [timebudget] v6 on signed wenjie rq1m-full S3 cache.

Strictly Dev-only (<= 2025-09-30), zero SQL, read-only on wenjie S3, atomic per-day
anonymous checkpoints, zero per-security exports.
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

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "absorb"))

from absorb_core import Rolling3BarTurnoverHistory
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
from timebudget_core import (
    BLOCK_META,
    N_BLOCKS,
    SliceStockCardinalityTracker,
    evaluate_timebudget_day,
    flatten_day_for_csv,
    summarize_timebudget_slice,
)


def write_timebudget_csvs(
    out_dir: Path,
    records: Sequence[Dict[str, object]],
    summary: Dict[str, object],
) -> List[Path]:
    daily_path = out_dir / "daily_timebudget.csv"
    flat_rows = [flatten_day_for_csv(r) for r in records]
    cols = list(flat_rows[0].keys())
    tmp_daily = daily_path.with_suffix(".csv.tmp")
    with tmp_daily.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for row in flat_rows:
            w.writerow({k: ("" if row[k] is None else row[k]) for k in cols})
    if SEC_CODE_SCAN_RE.search(tmp_daily.read_text(encoding="utf-8")):
        raise RuntimeError("security-code leak detected in daily_timebudget.csv")
    os.replace(tmp_daily, daily_path)

    blk_path = out_dir / "block_summary.csv"
    blk_cols = [
        "slice", "block", "label", "n_minutes", "arm",
        "triggered_total", "covered_days", "full_10_days",
        "budget_slots", "intents", "cash_slots", "priced", "unbought", "unclosed", "missing",
        "net_win_slots_closed",
        "gross_bp_closed_mean", "fee_bp_closed_mean", "tick_bp_closed_mean",
        "after_fee_bp_closed_mean", "net_bp_closed_mean", "net_bp_closed_hac_se", "net_bp_closed_hac_t",
        "net_bp_mark_mean", "net_bp_mark_hac_se", "net_bp_mark_hac_t",
        "agg_be_each_way_ticks_closed", "agg_be_roundtrip_ticks_closed",
        "agg_be_each_way_ticks_mark", "agg_be_roundtrip_ticks_mark",
    ]
    tmp_blk = blk_path.with_suffix(".csv.tmp")
    with tmp_blk.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=blk_cols)
        w.writeheader()
        for sname, sl in summary["slices"].items():
            for k in range(N_BLOCKS):
                bk = sl["blocks"][f"b{k}"]
                for arm in ("split5_bounce", "split5_absorb"):
                    ba = bk["arms"][arm]
                    tot = ba["totals"]
                    h = ba["hac5"]
                    be = ba["agg_breakeven_ticks_after_fee"]
                    w.writerow({
                        "slice": sname,
                        "block": k,
                        "label": bk["meta"]["label"],
                        "n_minutes": bk["meta"]["n_minutes"],
                        "arm": arm,
                        "triggered_total": bk["triggered_total"],
                        "covered_days": bk["covered_days"],
                        "full_10_days": bk["full_10_days"],
                        "budget_slots": tot["budget_slots"],
                        "intents": tot["intents"],
                        "cash_slots": tot["cash_slots"],
                        "priced": tot["priced"],
                        "unbought": tot["unbought"],
                        "unclosed": tot["unclosed"],
                        "missing": tot["missing"],
                        "net_win_slots_closed": tot["net_win_slots_closed"],
                        "gross_bp_closed_mean": h["gross_bp_closed"]["mean"],
                        "fee_bp_closed_mean": h["fee_bp_closed"]["mean"],
                        "tick_bp_closed_mean": h["tick_bp_closed"]["mean"],
                        "after_fee_bp_closed_mean": h["after_fee_bp_closed"]["mean"],
                        "net_bp_closed_mean": h["net_bp_closed"]["mean"],
                        "net_bp_closed_hac_se": h["net_bp_closed"]["hac_se"],
                        "net_bp_closed_hac_t": h["net_bp_closed"]["hac_t"],
                        "net_bp_mark_mean": h["net_bp_mark"]["mean"],
                        "net_bp_mark_hac_se": h["net_bp_mark"]["hac_se"],
                        "net_bp_mark_hac_t": h["net_bp_mark"]["hac_t"],
                        "agg_be_each_way_ticks_closed": be["closed_each_way_ticks"],
                        "agg_be_roundtrip_ticks_closed": be["closed_roundtrip_ticks"],
                        "agg_be_each_way_ticks_mark": be["mark_each_way_ticks"],
                        "agg_be_roundtrip_ticks_mark": be["mark_roundtrip_ticks"],
                    })
    if SEC_CODE_SCAN_RE.search(tmp_blk.read_text(encoding="utf-8")):
        raise RuntimeError("security-code leak detected in block_summary.csv")
    os.replace(tmp_blk, blk_path)
    return [daily_path, blk_path]


def run(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt_dir = out_dir / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    progress_path = out_dir / "server_progress.json"

    by_date, warmup_dates, dev_dates, manifest_hashes = load_verified_manifest()
    target_dev_dates = dev_dates[:args.pilot_days] if args.pilot_days else dev_dates
    all_run_dates = warmup_dates + target_dev_dates
    warmup_set = set(warmup_dates)
    h1_set = set(dev_dates[:154])
    h2_set = set(dev_dates[154:])

    extractor: Optional[CppParquetExtractor] = None
    if args.extractor:
        extractor = CppParquetExtractor(Path(args.extractor))

    history = Rolling3BarTurnoverHistory()
    records: List[Dict[str, object]] = []
    trk_all = SliceStockCardinalityTracker()
    trk_h1 = SliceStockCardinalityTracker()
    trk_h2 = SliceStockCardinalityTracker()

    total_bytes_fetched = 0
    input_bucket_sha_chain: List[str] = []

    try:
        with ThreadPoolExecutor(max_workers=args.fetch_workers) as pool:
            for idx, day in enumerate(all_run_dates, 1):
                is_warmup = day in warmup_set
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

                day_rec, mem_ev = evaluate_timebudget_day(
                    day,
                    codes,
                    arr[0], arr[1], arr[2], arr[3], arr[4], arr[5],
                    history,
                    is_warmup=is_warmup,
                )
                if not is_warmup:
                    assert day_rec is not None and mem_ev is not None
                    records.append(day_rec)
                    atomic_write_json(ckpt_dir / f"{day}.json", day_rec)
                    trk_all.add_day(mem_ev["pool_ids"], mem_ev["trig_ids"], mem_ev["arm_events"])
                    if day in h1_set:
                        trk_h1.add_day(mem_ev["pool_ids"], mem_ev["trig_ids"], mem_ev["arm_events"])
                    elif day in h2_set:
                        trk_h2.add_day(mem_ev["pool_ids"], mem_ev["trig_ids"], mem_ev["arm_events"])

                if idx == 1 or idx % 10 == 0 or idx == len(all_run_dates):
                    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    elapsed = time.perf_counter() - t0
                    atomic_write_json(progress_path, {
                        "at": now_bj(),
                        "state": "running",
                        "phase": "pilot" if args.pilot_days else "full",
                        "days_processed": idx,
                        "total_days": len(all_run_dates),
                        "dev_days_completed": len(records),
                        "last_day": day,
                        "elapsed_sec": round(elapsed, 2),
                        "max_rss_mib": round(rss_kb / 1024.0, 2),
                        "bytes_fetched": total_bytes_fetched,
                    })
                    print(
                        f"[{now_bj()}] {idx}/{len(all_run_dates)} day={day} "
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
        slices[f"pilot_{len(records)}"] = summarize_timebudget_slice(records, trk_all.summary())
    else:
        if len(records) != 308:
            raise RuntimeError(f"expected 308 dev records, got {len(records)}")
        slices["dev_308"] = summarize_timebudget_slice(records, trk_all.summary())
        slices["first_half_154"] = summarize_timebudget_slice(records[:154], trk_h1.summary())
        slices["second_half_154"] = summarize_timebudget_slice(records[154:], trk_h2.summary())

    summary = {
        "schema": "sirui-timebudget-v6-summary-v1",
        "generated_at": now_bj(),
        "mode": f"pilot_{args.pilot_days}" if args.pilot_days else "full_308",
        "diagnostic_only_no_inventory_claim": True,
        "unclosed_not_real_liquidation": True,
        "sql_queries_executed": 0,
        "block_meta": BLOCK_META,
        "manifest_hashes": manifest_hashes,
        "input_bucket_sha256_chain": input_chain_sha256,
        "warmup_calendar": {
            "count": len(warmup_dates),
            "start": warmup_dates[0],
            "end": warmup_dates[-1],
        },
        "dev_calendar": {
            "count": len(target_dev_dates),
            "start": target_dev_dates[0],
            "end": target_dev_dates[-1],
            "calendar_sha256": sha256_bytes("\n".join(target_dev_dates).encode("ascii")),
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

    csv_paths = write_timebudget_csvs(out_dir, records, summary)
    summary_path = out_dir / "summary.json"
    atomic_write_json(summary_path, summary)

    sha_lines = [f"{sha256_file(p)}  {p.name}" for p in [summary_path, *csv_paths]]
    (out_dir / "SHA256SUMS.txt").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    atomic_write_json(progress_path, {
        "at": now_bj(),
        "state": "completed",
        "phase": "pilot" if args.pilot_days else "full",
        "days_processed": len(all_run_dates),
        "total_days": len(all_run_dates),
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
