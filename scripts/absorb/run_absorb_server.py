#!/usr/bin/env python3
"""Server runner for sirui-factor-1221 [absorb] v5 on signed wenjie rq1m-full S3 cache.

Strictly Dev-only (<= 2025-09-30), zero SQL, read-only on wenjie S3, atomic per-day
anonymous checkpoints, zero per-security exports.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import struct
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "absorb"))

from absorb_core import (
    CLOCK,
    DEV_END,
    DEV_START,
    HALF_HOUR_LABELS,
    WARMUP_END,
    WARMUP_START,
    Rolling3BarTurnoverHistory,
    evaluate_day,
    summarize_slice,
)
from storage_lifecycle_cli import NativeS3

BEIJING = timezone(timedelta(hours=8))
RQ1M_PREFIX = "outputs/sirui/published/rqdata-1m/rq1m-full-20261031-r01/"
EXPECTED_SUCCESS_SHA256 = "413162a8fd969cde2b328924524b8c74e867757e521098ec179aaf2a68fbd690"
EXPECTED_TRANSFER_MANIFEST_SHA256 = "1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f"
EXPECTED_MINUTE_MANIFEST_SHA256 = "213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed"

SEC_CODE_SCAN_RE = re.compile(r"\b[036]\d{5}\.(?:XSHE|XSHG)\b")

_TLS = threading.local()


def now_bj() -> str:
    return datetime.now(BEIJING).isoformat(timespec="seconds")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_json(path: Path, payload: object) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    if SEC_CODE_SCAN_RE.search(text):
        raise RuntimeError(f"security-code leak detected before writing {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _thread_s3() -> NativeS3:
    client = getattr(_TLS, "s3", None)
    if client is None:
        client = NativeS3("wenjie")
        _TLS.s3 = client
    return client


def _fetch_verified_bucket(item: Tuple[str, Dict[str, object]]) -> bytes:
    key, rec = item
    for attempt in range(4):
        try:
            data = _thread_s3().get(key)
            if data is None:
                raise RuntimeError(f"missing S3 object: {key}")
            if len(data) != int(rec["bytes"]):
                raise RuntimeError(f"size mismatch for {key}: {len(data)} != {rec['bytes']}")
            got_sha = sha256_bytes(data)
            if got_sha != rec["sha256"]:
                raise RuntimeError(f"sha256 mismatch for {key}: {got_sha} != {rec['sha256']}")
            return data
        except Exception:
            if attempt == 3:
                raise
            # Reset thread-local connection on transient HTTP error
            _TLS.s3 = NativeS3("wenjie")
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError("unreachable")


class CppParquetExtractor:
    """Persistent C++20 Arrow/Parquet extractor subprocess."""

    def __init__(self, binary_path: Path):
        self.proc = subprocess.Popen(
            [str(binary_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert self.proc.stdin is not None and self.proc.stdout is not None

    def _read_exact(self, n: int) -> bytes:
        assert self.proc.stdout is not None
        chunks = []
        rem = n
        while rem > 0:
            part = self.proc.stdout.read(rem)
            if not part:
                err = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc.stderr else ""
                raise RuntimeError(f"extractor EOF while reading {n} bytes; stderr={err}")
            chunks.append(part)
            rem -= len(part)
        return b"".join(chunks)

    def decode_day(self, day: str, buckets: Sequence[bytes]) -> Tuple[List[str], np.ndarray]:
        assert self.proc.stdin is not None
        self.proc.stdin.write(struct.pack("<I", len(buckets)))
        self.proc.stdin.write(day.encode("ascii"))
        for raw in buckets:
            self.proc.stdin.write(struct.pack("<I", len(raw)))
            self.proc.stdin.write(raw)
        self.proc.stdin.flush()

        n_stocks = struct.unpack("<I", self._read_exact(4))[0]
        code_bytes = self._read_exact(n_stocks * 11)
        codes = [code_bytes[i * 11:(i + 1) * 11].decode("ascii") for i in range(n_stocks)]
        arr_bytes = self._read_exact(6 * n_stocks * 240 * 8)
        arr = np.frombuffer(arr_bytes, dtype="<f8").reshape(6, n_stocks, 240).copy()
        return codes, arr

    def close(self) -> None:
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.write(struct.pack("<I", 0))
                self.proc.stdin.flush()
                self.proc.stdin.close()
        finally:
            rc = self.proc.wait(timeout=30)
            if rc != 0:
                err = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc.stderr else ""
                raise RuntimeError(f"extractor exited with {rc}: {err}")


def decode_day_pyarrow(day: str, buckets: Sequence[bytes]) -> Tuple[List[str], np.ndarray]:
    """Fallback decoder when pyarrow is installed (used for local synthetic Parquet verification)."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    expected_ts = np.datetime64(day) + CLOCK.astype("timedelta64[m]")
    codes: List[str] = []
    cols_list: List[List[np.ndarray]] = [[] for _ in range(6)]
    field_names = ("open", "high", "low", "close", "volume", "total_turnover")
    for raw in buckets:
        t = pq.ParquetFile(pa.BufferReader(raw)).read(
            columns=["rq_code", "timestamp", *field_names], use_threads=False
        )
        nrows = len(t)
        if nrows % 240 != 0:
            raise ValueError(f"incomplete minute file on {day}: rows={nrows}")
        if nrows == 0:
            continue
        ts = t["timestamp"].to_numpy().reshape(-1, 240)
        if not np.all(ts == expected_ts):
            raise ValueError(f"minute grid mismatch on {day}")
        ids = t["rq_code"].combine_chunks().dictionary_encode()
        keys = ids.indices.to_numpy().reshape(-1, 240)
        if not np.all(keys == keys[:, :1]):
            raise ValueError(f"broken stock block order on {day}")
        codes.extend(ids.dictionary.take(keys[:, 0]).to_pylist())
        for k, name in enumerate(field_names):
            cols_list[k].append(t[name].to_numpy(zero_copy_only=False).astype(np.float64).reshape(-1, 240))
    n_stocks = len(codes)
    if n_stocks == 0:
        return [], np.empty((6, 0, 240), dtype=np.float64)
    arr = np.stack([np.vstack(c) for c in cols_list], axis=0)
    return codes, arr


def load_verified_manifest() -> Tuple[Dict[str, Dict[str, Dict[str, object]]], List[str], List[str], Dict[str, str]]:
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
        if WARMUP_START <= d <= DEV_END:
            by_date.setdefault(d, {})[parts[2]] = rec

    all_dates = sorted(by_date.keys())
    warmup_dates = [d for d in all_dates if WARMUP_START <= d <= WARMUP_END]
    dev_dates = [d for d in all_dates if DEV_START <= d <= DEV_END]
    if len(warmup_dates) != 20 or warmup_dates[0] != WARMUP_START or warmup_dates[-1] != WARMUP_END:
        raise RuntimeError(f"unexpected warmup calendar: len={len(warmup_dates)}")
    if len(dev_dates) != 308 or dev_dates[0] != DEV_START or dev_dates[-1] != DEV_END:
        raise RuntimeError(f"unexpected dev calendar: len={len(dev_dates)}")

    expected_buckets = {f"{i:03d}" for i in range(12)}
    for d in warmup_dates + dev_dates:
        if set(by_date[d].keys()) != expected_buckets:
            raise RuntimeError(f"incomplete XSHE buckets on {d}")

    hashes = {
        "success_sha256": success_sha,
        "transfer_manifest_sha256": tm_sha,
        "minute_manifest_sha256": man_sha,
    }
    return by_date, warmup_dates, dev_dates, hashes


def write_anonymous_csvs(out_dir: Path, records: Sequence[Dict[str, object]], summary: Dict[str, object]) -> List[Path]:
    daily_path = out_dir / "daily_absorb.csv"
    scalar_cols = [k for k in records[0].keys() if k != "half_hours"]
    tmp_daily = daily_path.with_suffix(".csv.tmp")
    with tmp_daily.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=scalar_cols)
        w.writeheader()
        for r in records:
            row = {k: ("" if r[k] is None else r[k]) for k in scalar_cols}
            w.writerow(row)
    text = tmp_daily.read_text(encoding="utf-8")
    if SEC_CODE_SCAN_RE.search(text):
        raise RuntimeError("security-code leak detected in daily_absorb.csv")
    os.replace(tmp_daily, daily_path)

    hh_path = out_dir / "half_hour_summary.csv"
    hh_cols = [
        "slice", "bucket", "triggered", "priced", "unbought", "unclosed", "missing",
        "valid_days", "total_days",
        "partial_absorb_ctrl5_mean", "partial_absorb_ctrl5_hac_se", "partial_absorb_ctrl5_hac_t",
        "partial_absorb_ctrl5_ci95_low", "partial_absorb_ctrl5_ci95_high",
        "direct_absorb_mean", "direct_absorb_hac_se", "direct_absorb_hac_t",
        "direct_bounce_mean", "direct_bounce_hac_se", "direct_bounce_hac_t",
    ]
    tmp_hh = hh_path.with_suffix(".csv.tmp")
    with tmp_hh.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=hh_cols)
        w.writeheader()
        for slice_name, sl in summary["slices"].items():
            for label in HALF_HOUR_LABELS:
                b = sl["half_hour_buckets"][label]
                p = b["partial_absorb_ctrl5"]
                da = b["direct_absorb"]
                db = b["direct_bounce"]
                w.writerow({
                    "slice": slice_name,
                    "bucket": label,
                    "triggered": b["triggered"],
                    "priced": b["priced"],
                    "unbought": b["unbought"],
                    "unclosed": b["unclosed"],
                    "missing": b["missing"],
                    "valid_days": b["valid_days"],
                    "total_days": b["total_days"],
                    "partial_absorb_ctrl5_mean": "" if p["mean"] is None else p["mean"],
                    "partial_absorb_ctrl5_hac_se": "" if p["hac_se"] is None else p["hac_se"],
                    "partial_absorb_ctrl5_hac_t": "" if p["hac_t"] is None else p["hac_t"],
                    "partial_absorb_ctrl5_ci95_low": "" if p["ci95_low"] is None else p["ci95_low"],
                    "partial_absorb_ctrl5_ci95_high": "" if p["ci95_high"] is None else p["ci95_high"],
                    "direct_absorb_mean": "" if da["mean"] is None else da["mean"],
                    "direct_absorb_hac_se": "" if da["hac_se"] is None else da["hac_se"],
                    "direct_absorb_hac_t": "" if da["hac_t"] is None else da["hac_t"],
                    "direct_bounce_mean": "" if db["mean"] is None else db["mean"],
                    "direct_bounce_hac_se": "" if db["hac_se"] is None else db["hac_se"],
                    "direct_bounce_hac_t": "" if db["hac_t"] is None else db["hac_t"],
                })
    if SEC_CODE_SCAN_RE.search(tmp_hh.read_text(encoding="utf-8")):
        raise RuntimeError("security-code leak detected in half_hour_summary.csv")
    os.replace(tmp_hh, hh_path)
    return [daily_path, hh_path]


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

    extractor: Optional[CppParquetExtractor] = None
    if args.extractor:
        extractor = CppParquetExtractor(Path(args.extractor))

    history = Rolling3BarTurnoverHistory()
    records: List[Dict[str, object]] = []
    # Track integer unique-stock cardinalities strictly in memory (ZERO stock code export!)
    uniq_trig_all: set = set()
    uniq_trig_h1: set = set()
    uniq_trig_h2: set = set()
    uniq_pool_all: set = set()
    uniq_pool_h1: set = set()
    uniq_pool_h2: set = set()
    h1_set = set(dev_dates[:154])
    h2_set = set(dev_dates[154:])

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

                day_rec, trig_ids = evaluate_day(
                    day,
                    codes,
                    arr[0], arr[1], arr[2], arr[3], arr[4], arr[5],
                    history,
                    is_warmup=is_warmup,
                )
                if not is_warmup:
                    assert day_rec is not None
                    records.append(day_rec)
                    atomic_write_json(ckpt_dir / f"{day}.json", day_rec)
                    pool_ids = history.map_codes(codes)
                    uniq_pool_all.update(int(x) for x in pool_ids)
                    uniq_trig_all.update(int(x) for x in trig_ids)
                    if day in h1_set:
                        uniq_pool_h1.update(int(x) for x in pool_ids)
                        uniq_trig_h1.update(int(x) for x in trig_ids)
                    elif day in h2_set:
                        uniq_pool_h2.update(int(x) for x in pool_ids)
                        uniq_trig_h2.update(int(x) for x in trig_ids)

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
        slices[f"pilot_{len(records)}"] = summarize_slice(
            records,
            unique_triggered_stocks=len(uniq_trig_all),
            unique_pool_stocks=len(uniq_pool_all),
        )
    else:
        if len(records) != 308:
            raise RuntimeError(f"expected 308 dev records, got {len(records)}")
        slices["dev_308"] = summarize_slice(
            records,
            unique_triggered_stocks=len(uniq_trig_all),
            unique_pool_stocks=len(uniq_pool_all),
        )
        slices["first_half_154"] = summarize_slice(
            records[:154],
            unique_triggered_stocks=len(uniq_trig_h1),
            unique_pool_stocks=len(uniq_pool_h1),
        )
        slices["second_half_154"] = summarize_slice(
            records[154:],
            unique_triggered_stocks=len(uniq_trig_h2),
            unique_pool_stocks=len(uniq_pool_h2),
        )

    summary = {
        "schema": "sirui-absorb-v5-summary-v1",
        "generated_at": now_bj(),
        "mode": f"pilot_{args.pilot_days}" if args.pilot_days else "full_308",
        "diagnostic_only_no_inventory_claim": True,
        "sql_queries_executed": 0,
        "price_units": {
            "adjust_type": "none",
            "price_unit": "raw unadjusted CNY per share",
            "tick_cny": 0.01,
            "fees_tax_bp": 6.8,
            "round_trip_tick_cost": "1 tick each way: entry_vwap+0.01, exit_vwap-0.01",
            "net_return_formula": "((exit_vwap - 0.01) / (entry_vwap + 0.01) - 1.0) - 0.00068",
        },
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

    csv_paths = write_anonymous_csvs(out_dir, records, summary)
    summary_path = out_dir / "summary.json"
    atomic_write_json(summary_path, summary)

    sha_lines = []
    for p in [summary_path, *csv_paths]:
        sha_lines.append(f"{sha256_file(p)}  {p.name}")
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
    p.add_argument("--extractor", default=None, help="Path to compiled parquet_minute_extract binary")
    p.add_argument("--pilot-days", type=int, default=0, help="If >0, run only first K dev days after 20d warmup")
    p.add_argument("--fetch-workers", type=int, default=4)
    args = p.parse_args()
    run(args)


if __name__ == "__main__":
    main()
