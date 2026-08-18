#!/usr/bin/env python3
"""Bind two full-real structural-diagnosis repeats into admission evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import logical_hash


ELAPSED = re.compile(
    r"Elapsed \(wall clock\) time \(h:mm:ss or m:ss\):\s*([0-9:.]+)"
)
MAX_RSS = re.compile(r"Maximum resident set size \(kbytes\):\s*([0-9]+)")


def _read(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise RuntimeError(f"JSON root is not a mapping: {path}")
    return value


def _elapsed_seconds(path: Path) -> float:
    match = ELAPSED.search(path.read_text(encoding="utf-8"))
    if match is None:
        raise RuntimeError(f"GNU time elapsed field is absent: {path}")
    parts = [float(item) for item in match.group(1).split(":")]
    if len(parts) == 2:
        return parts[0] * 60.0 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600.0 + parts[1] * 60.0 + parts[2]
    raise RuntimeError(f"GNU time elapsed field is invalid: {path}")


def _peak_rss_bytes(path: Path) -> int:
    match = MAX_RSS.search(path.read_text(encoding="utf-8"))
    if match is None:
        raise RuntimeError(f"GNU time maximum RSS field is absent: {path}")
    return int(match.group(1)) * 1024


def _array_file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with np.load(path, allow_pickle=False) as archive:
        for key in sorted(archive.files):
            value = np.ascontiguousarray(archive[key])
            digest.update(key.encode("utf-8"))
            digest.update(value.dtype.str.encode("ascii"))
            digest.update(json.dumps(value.shape).encode("ascii"))
            digest.update(value.view(np.uint8))
    return digest.hexdigest()


def _scientific_hashes(root: Path) -> dict[str, str]:
    diagnostics = root / "diagnostics"
    arrays = {
        str(path.relative_to(root)): _array_file_hash(path)
        for path in sorted(diagnostics.glob("*.npz"))
    }
    cluster = _read(diagnostics / "TRAIN_ONLY_CORRELATION_CLUSTERS.json")
    arrays["diagnostics/TRAIN_ONLY_CORRELATION_CLUSTERS.json"] = logical_hash(
        cluster
    )
    return arrays


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--run", type=Path, action="append", required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if len(args.run) != 2 or len(set(map(str, args.run))) != 2:
        raise RuntimeError("structural timing requires exactly two distinct repeats")
    manifest = _read(args.dataset_manifest)
    if (
        len(args.business_revision) != 40
        or any(item not in "0123456789abcdef" for item in args.business_revision)
        or int(manifest.get("feature_count", 0)) != 127
        or len(manifest.get("development_dates", ())) != 292
    ):
        raise RuntimeError("structural timing frozen identity differs")
    records = []
    scientific = []
    for index, root in enumerate(args.run, start=1):
        summary_path = root / "STRUCTURAL_DIAGNOSIS.json"
        result_path = root / "DEVELOPMENT_RESULT.json"
        summary = _read(summary_path)
        result = _read(result_path)
        if (
            summary.get("status") != "complete"
            or result.get("status") != "complete"
            or result.get("batch") != "structural_diagnosis"
            or int(summary.get("date_count", 0)) < 20
            or int(summary.get("cpu_workers", 0)) < 1
            or len(summary.get("ica", ())) != 12
            or len(summary.get("ipca", ())) != 6
            or len(summary.get("conditional_autoencoder", ())) != 18
            or any(
                item.get("device") != "cuda:0"
                for item in summary.get("conditional_autoencoder", ())
            )
        ):
            raise RuntimeError(f"structural repeat is incomplete: {root}")
        hashes = _scientific_hashes(root)
        scientific.append(hashes)
        records.append({
            "repeat": index,
            "root": str(root.resolve()),
            "summary_sha256": sha256_file(summary_path),
            "result_sha256": sha256_file(result_path),
            "wall_seconds": _elapsed_seconds(root / "TIME.log"),
            "peak_rss_bytes": _peak_rss_bytes(root / "TIME.log"),
            "phase_seconds": dict(summary["phase_seconds"]),
            "cpu_workers": int(summary["cpu_workers"]),
            "row_count": int(summary["row_count"]),
            "date_count": int(summary["date_count"]),
            "scientific_output_logical_hash": logical_hash(hashes),
        })
    same = scientific[0] == scientific[1]
    same_workers = records[0]["cpu_workers"] == records[1]["cpu_workers"]
    payload = {
        "schema_version": "intraday_ml_real_structural_diagnosis_timing_v2",
        "status": "pass" if same and same_workers else "repair_and_recheck",
        "synthetic_or_sampled_data_used": False,
        "all_rows_used": True,
        "dataset_manifest_sha256": sha256_file(args.dataset_manifest),
        "feature_count": 127,
        "development_date_count": 292,
        "business_revision": args.business_revision,
        "backend": {"cpu": "float64_frozen_threads", "conditional_ae": "cuda:0"},
        "runs": records,
        "same_backend_repeatability_bitwise": same and same_workers,
        "maximum_wall_seconds": max(float(item["wall_seconds"]) for item in records),
        "maximum_peak_rss_bytes": max(
            int(item["peak_rss_bytes"]) for item in records
        ),
        "scientific_file_count": len(scientific[0]),
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": payload["status"],
        "maximum_wall_seconds": payload["maximum_wall_seconds"],
        "same_backend_repeatability_bitwise": payload[
            "same_backend_repeatability_bitwise"
        ],
    }, sort_keys=True))
    return 0 if payload["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
