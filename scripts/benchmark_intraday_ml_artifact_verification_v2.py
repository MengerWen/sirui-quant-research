#!/usr/bin/env python3
"""Measure one-hash sealed verification versus the former triple full scan."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import resource
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-payload", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = args.real_payload.resolve()
    observed = payload.stat()
    if not payload.is_file() or observed.st_size < 200 * 1024**2:
        raise RuntimeError("verification gate requires a large real payload")

    started = time.perf_counter()
    initial_digest = sha256_file(payload)
    one_hash_seconds = time.perf_counter() - started
    sealed_identity = {
        "sha256": initial_digest,
        "size_bytes": int(observed.st_size),
        "mtime_ns": int(observed.st_mtime_ns),
        "mode": int(observed.st_mode & 0o777),
    }
    started = time.perf_counter()
    repeated = [sha256_file(payload) for _ in range(3)]
    triple_hash_seconds = time.perf_counter() - started
    started = time.perf_counter()
    for _ in range(2):
        current = payload.stat()
        if (
            int(current.st_size) != sealed_identity["size_bytes"]
            or int(current.st_mtime_ns) != sealed_identity["mtime_ns"]
        ):
            raise RuntimeError("real payload stat identity changed during gate")
    two_stat_seconds = time.perf_counter() - started
    if len(set([initial_digest, *repeated])) != 1:
        raise RuntimeError("repeated hash identity differs")
    usage = resource.getrusage(resource.RUSAGE_SELF)
    result = {
        "schema_version": "intraday_ml_real_artifact_verification_gate_v2",
        "status": "pass",
        "synthetic_or_sampled_data_used": False,
        "real_payload_path": str(payload),
        "real_payload_bytes": int(observed.st_size),
        "real_payload_sha256": initial_digest,
        "dataset_manifest_sha256": sha256_file(args.dataset_manifest),
        "former_full_scan_count": 3,
        "sealed_full_scan_count": 1,
        "former_bytes_read_by_hash": int(observed.st_size) * 3,
        "sealed_bytes_read_by_hash": int(observed.st_size),
        "bytes_read_reduction": int(observed.st_size) * 2,
        "one_initial_hash_seconds": one_hash_seconds,
        "three_repeated_hash_seconds_warm_cache": triple_hash_seconds,
        "two_stat_verification_seconds": two_stat_seconds,
        "stat_vs_one_hash_speedup": one_hash_seconds / two_stat_seconds,
        "measurement_order": "initial_hash_then_three_hashes_then_two_stats",
        "peak_rss_bytes": int(usage.ru_maxrss) * 1024,
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.output, result)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
