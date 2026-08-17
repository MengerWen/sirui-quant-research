#!/usr/bin/env python3
"""Combine native Ada cold/coarse and warm-repeat 600-round real unit evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise RuntimeError(f"evidence root is not a mapping: {path}")
    return value


def _source(path: Path) -> dict[str, str]:
    return {"path": str(path.resolve()), "sha256": _sha256(path)}


def _write_new(path: Path, payload: Mapping[str, Any]) -> None:
    if path.exists():
        raise RuntimeError(f"immutable native Ada unit gate exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coarse", type=Path, required=True)
    parser.add_argument("--warm-repeat", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    coarse = _read(args.coarse)
    warm = _read(args.warm_repeat)
    groups = [
        item for item in coarse.get("group_records", ())
        if item.get("base_id") == "AB03"
    ]
    warm_runs = warm.get("runs")
    if (
        coarse.get("status") != "pass"
        or coarse.get("synthetic_or_sampled_data_used") is not False
        or coarse.get("backend") != "native_cpu"
        or coarse.get("training_rows") != 777_192
        or len(groups) != 1
        or warm.get("status") != "pass"
        or warm.get("synthetic_or_sampled_data_used") is not False
        or warm.get("backend") != "native_cpu_presorted_exact_count"
        or warm.get("training_rows") != 777_192
        or warm.get("checkpoint") != 600
        or warm.get("same_backend_repeatability_bitwise") is not True
        or not isinstance(warm_runs, list) or len(warm_runs) != 2
        or any(item.get("reached_stage_count") != 600 for item in warm_runs)
    ):
        raise RuntimeError("native Ada cold/warm unit evidence is not admitted")
    cold = groups[0]
    if cold.get("checkpoint_group_diagnostics", {}).get(
        "reached_stage_count"
    ) != 600:
        raise RuntimeError("native Ada cold AB03 group did not reach 600 stages")
    runs = [{
        "kind": "cold_registered_coarse_AB03",
        "fit_seconds": float(cold["fit_seconds"]),
        "prediction_and_evaluation_seconds": float(
            cold["prediction_and_evaluation_seconds"]
        ),
        "host_peak_rss_bytes": int(cold["peak_rss_bytes"]),
        "reached_stage_count": 600,
    }]
    runs.extend({
        "kind": f"warm_repeat_{index}",
        "fit_seconds": float(item["fit_seconds"]),
        "prediction_and_evaluation_seconds": float(
            item["prediction_and_evaluation_seconds"]
        ),
        "host_peak_rss_bytes": int(item["host_peak_rss_bytes"]),
        "reached_stage_count": int(item["reached_stage_count"]),
        "model_sha256": item["model_sha256"],
        "prediction_sha256": item["prediction_sha256"],
    } for index, item in enumerate(warm_runs, start=1))
    payload = {
        "schema_version": "intraday_ml_adaboost_native_heaviest_unit_real_v1",
        "status": "pass", "synthetic_or_sampled_data_used": False,
        "training_rows": 777_192, "feature_count": 127,
        "family": "adaboost", "base_id": "AB03", "checkpoint": 600,
        "backend": "native_cpu_presorted_exact_count",
        "cold_run_count": 1, "warm_repeat_count": 2,
        "same_backend_repeatability_bitwise": True,
        "cross_backend_equivalence_claimed": False,
        "runs": runs,
        "maximum_unit_seconds": max(
            item["fit_seconds"] + item["prediction_and_evaluation_seconds"]
            for item in runs
        ),
        "coarse_source": _source(args.coarse),
        "warm_repeat_source": _source(args.warm_repeat),
        "dataset_manifest_sha256": warm["dataset_manifest_sha256"],
        "native_source_sha256": warm["native_source_sha256"],
        "native_library_sha256": warm["native_library_sha256"],
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    _write_new(args.output, payload)
    print(json.dumps({
        "status": "pass", "maximum_unit_seconds": payload["maximum_unit_seconds"],
        "run_seconds": [
            item["fit_seconds"] + item["prediction_and_evaluation_seconds"]
            for item in runs
        ],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
