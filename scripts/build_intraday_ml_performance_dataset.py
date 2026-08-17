#!/usr/bin/env python3
"""Build an auditable real frozen dataset for ML performance admission only."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time


REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_SRC = REPO_ROOT / "因子/algobench/src"
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.data import build_raw_development_dataset, preflight_source
from algobench.ml.development import build_nested_fold_manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--registry-path", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.output_root.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    preflight = preflight_source(args.source_root, args.registry_path)
    preflight_seconds = time.perf_counter() - started
    proposal = preflight.proposal()
    atomic_write_json(args.output_root / "PREFLIGHT_PROPOSAL.json", proposal)
    build_started = time.perf_counter()
    manifest = build_raw_development_dataset(preflight, args.output_root)
    build_seconds = time.perf_counter() - build_started
    manifest_path = args.output_root / "dataset/MANIFEST.json"
    fold_manifest_path = args.output_root / "NESTED_FOLDS.json"
    atomic_write_json(
        fold_manifest_path,
        build_nested_fold_manifest(manifest["accepted_dates"]),
    )
    result = {
        "schema_version": "intraday_ml_real_performance_dataset_v1",
        "status": "complete",
        "purpose": "performance_admission_only",
        "source_root": str(args.source_root.resolve()),
        "source_business_revision": preflight.source_business_revision,
        "source_registry_sha256": preflight.registry_file_sha256,
        "dataset_manifest_path": str(manifest_path.resolve()),
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_manifest_path": str(fold_manifest_path.resolve()),
        "fold_manifest_sha256": sha256_file(fold_manifest_path),
        "accepted_date_count": len(preflight.accepted_dates),
        "development_date_count": len(manifest["development_dates"]),
        "feature_count": len(preflight.selected_factor_ids),
        "preflight_seconds": preflight_seconds,
        "dataset_build_seconds": build_seconds,
        "total_seconds": time.perf_counter() - started,
        "synthetic_or_sampled_data_used": False,
        "development_label_values_opened": True,
        "bridge_final_label_values_opened": False,
        "formal_development_started": False,
    }
    atomic_write_json(args.output_root / "PERFORMANCE_DATASET_RESULT.json", result)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
