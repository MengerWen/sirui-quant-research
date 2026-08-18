#!/usr/bin/env python3
"""Extract immutable pre-model wall time from a full-real Development study."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping


STAMP = re.compile(r"_(\d{8}T\d{6}Z)_[0-9a-f]{8}$")
MODEL_PREFIXES = (
    "raw_linear_", "structural_predictive_", "nonlinear_",
    "advanced_sparse_", "autoencoder_",
)


def _read(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise RuntimeError(f"JSON root is not a mapping: {path}")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stamp(path: Path) -> datetime:
    match = STAMP.search(path.name)
    if match is None:
        raise RuntimeError(f"run directory has no UTC timestamp: {path}")
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(
        tzinfo=timezone.utc,
    )


def _single(paths: list[Path], label: str) -> Path:
    if len(paths) != 1:
        raise RuntimeError(f"expected exactly one {label}, found {len(paths)}")
    return paths[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--frozen-dataset-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    study = args.study_root.resolve()
    runs = study / "runs"
    controller = _single(
        [path for path in runs.iterdir() if path.name.startswith("mlnorf_controller_")],
        "controller run",
    )
    model_runs = sorted(
        path for path in runs.iterdir()
        if path.is_dir() and path.name.startswith(MODEL_PREFIXES)
    )
    if not model_runs:
        raise RuntimeError("study never launched a model stage")
    dataset_runs = [
        path for path in runs.iterdir()
        if path.is_dir() and path.name.startswith("dataset_build_")
    ]
    formal_dataset_manifest = (
        _single(dataset_runs, "dataset-build run") / "output/dataset/MANIFEST.json"
    )
    progress_path = study / "runtime/DEVELOPMENT_PROGRESS.json"
    progress = _read(progress_path)
    required_completed = {"source_preflight", "dataset_build", "protocol_core"}
    if not required_completed.issubset(set(progress.get("completed_stages", ()))):
        raise RuntimeError("full-real pre-model stages were not all completed")

    frozen = _read(args.frozen_dataset_manifest)
    formal = _read(formal_dataset_manifest)
    identity_fields = (
        "feature_inventory_logical_hash", "factor_manifest_logical_hash",
        "accepted_date_count", "feature_count", "development_dates",
    )
    if any(formal.get(field) != frozen.get(field) for field in identity_fields):
        raise RuntimeError("formal study and frozen performance dataset identities differ")
    if (
        int(frozen.get("feature_count", 0)) != 127
        or len(frozen.get("development_dates", ())) != 292
        or formal.get("final_label_values_materialized") is not False
    ):
        raise RuntimeError("formal study is not the frozen full Development dataset")

    started = _stamp(controller)
    model_started = min(_stamp(path) for path in model_runs)
    wall = (model_started - started).total_seconds()
    if wall <= 0:
        raise RuntimeError("pre-model wall interval is not positive")
    payload = {
        "schema_version": "intraday_ml_real_nonmodel_timing_v2",
        "status": "pass",
        "synthetic_or_sampled_data_used": False,
        "all_rows_used": True,
        "study_root": str(study),
        "study_manifest_sha256": _sha256(study / "STUDY_MANIFEST.json"),
        "progress_artifact": {
            "path": str(progress_path.resolve()), "sha256": _sha256(progress_path),
        },
        "dataset_manifest_sha256": _sha256(args.frozen_dataset_manifest),
        "formal_dataset_manifest": {
            "path": str(formal_dataset_manifest.resolve()),
            "sha256": _sha256(formal_dataset_manifest),
        },
        "feature_inventory_logical_hash": frozen["feature_inventory_logical_hash"],
        "feature_count": 127,
        "development_date_count": 292,
        "completed_premodel_stages": sorted(required_completed),
        "controller_started_at_utc": started.isoformat(),
        "first_model_stage_started_at_utc": model_started.isoformat(),
        "first_model_run": min(model_runs, key=_stamp).name,
        "premodel_wall_seconds": wall,
        "timing_rule": (
            "controller run UTC identity through earliest predictive model run UTC identity"
        ),
        "formal_development_result_claimed": False,
        "bridge_freeze_final_authorized": False,
    }
    if args.output.exists():
        raise RuntimeError(f"immutable timing artifact already exists: {args.output}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(f".{args.output.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, args.output)
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
