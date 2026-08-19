#!/usr/bin/env python3
"""Run the explicitly requested non-confirmatory all-14 Final analysis."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import load_no_rf_contract_bundle
from algobench.ml.data import atomic_write_parquet
from algobench.ml.final_pipeline import fit_development_only_and_generate_final_predictions
from algobench.ml.posthoc_final import (
    REQUIRED_ALL14_FAMILIES, build_all14_posthoc_spec,
    evaluate_all14_predictions, validate_posthoc_result,
)


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _progress(path: Path, **values: object) -> None:
    current = _json(path) if path.is_file() else {}
    current.update(values)
    atomic_write_json(path, current)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--original-freeze", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--development-feature-root", type=Path, required=True)
    parser.add_argument("--development-label-root", type=Path, required=True)
    parser.add_argument("--final-feature-root", type=Path, required=True)
    parser.add_argument("--final-label-root", type=Path, required=True)
    parser.add_argument("--formal-prediction-root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--progress", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    args = parser.parse_args()

    if args.output_root.exists():
        raise SystemExit(f"refusing to overwrite output root: {args.output_root}")
    args.output_root.mkdir(parents=True)
    args.progress.parent.mkdir(parents=True, exist_ok=True)
    _progress(args.progress, status="running", phase="build_posthoc_spec", completed_families=0)

    selection = _json(args.selection)
    original_freeze = _json(args.original_freeze)
    spec = build_all14_posthoc_spec(selection, original_freeze)
    spec.update({
        "business_revision": args.business_revision,
        "selection_path": str(args.selection.resolve()),
        "selection_sha256": sha256_file(args.selection),
        "original_freeze_path": str(args.original_freeze.resolve()),
        "original_freeze_file_sha256": sha256_file(args.original_freeze),
    })
    spec_path = args.output_root / "ALL14_POSTHOC_SPEC.json"
    atomic_write_json(spec_path, spec)

    bundle = load_no_rf_contract_bundle(args.config.parent)
    runtime = bundle.stages["runtime_compute"]
    pspline = bundle.numerical["numerical_contract"]["pspline_chunked_gram"]
    _progress(args.progress, status="running", phase="development_only_refit_and_prediction")
    prediction_result = fit_development_only_and_generate_final_predictions(
        spec, args.dataset_manifest,
        development_feature_root=args.development_feature_root,
        development_label_root=args.development_label_root,
        final_feature_root=args.final_feature_root,
        output_root=args.output_root / "prediction_build",
        ae_device=runtime["gpu"]["device"],
        pspline_gram_row_block_size=int(pspline["row_block_size"]),
    )

    refit = _json(Path(prediction_result["development_only_refit_manifest_path"]))
    by_family = {
        str(item["family"]): Path(item["prediction_path"])
        for item in refit["pipelines"]
    }
    if tuple(family for family in REQUIRED_ALL14_FAMILIES if family in by_family) != REQUIRED_ALL14_FAMILIES:
        raise RuntimeError("all14 refit manifest family inventory differs")
    prediction_artifacts = [
        *by_family.values(), Path(prediction_result["single_factor_prediction_path"]),
    ]
    for path in prediction_artifacts:
        os.chmod(path, 0o444)
    if any(path.stat().st_mode & stat.S_IWUSR for path in prediction_artifacts):
        raise RuntimeError("post-hoc predictions were not made read-only before label evaluation")

    # The four formally frozen models are rerun with the same Development-only
    # fit contract.  Compare their score arrays to the pre-label sealed files;
    # the post-hoc binding column intentionally differs.
    formal_equivalence = {}
    original_by_candidate = {
        str(item["candidate_id"]): str(pipeline_id)
        for pipeline_id, item in original_freeze["pipeline_specs"].items()
    }
    import numpy as np
    import pandas as pd
    for family in REQUIRED_ALL14_FAMILIES:
        candidate = spec["pipeline_specs"][
            next(p for p in spec["final_pipelines"] if spec["family_by_pipeline"][p] == family)
        ]["candidate_id"]
        if candidate not in original_by_candidate:
            continue
        formal_path = args.formal_prediction_root / f"{original_by_candidate[candidate]}.parquet"
        formal = pd.read_parquet(formal_path).sort_values(["date", "code"], kind="stable")
        posthoc = pd.read_parquet(by_family[family]).sort_values(["date", "code"], kind="stable")
        keys_equal = formal[["date", "code"]].reset_index(drop=True).equals(
            posthoc[["date", "code"]].reset_index(drop=True)
        )
        a = formal["continuous_score"].to_numpy(dtype=np.float64)
        b = posthoc["continuous_score"].to_numpy(dtype=np.float64)
        formal_equivalence[family] = {
            "keys_equal": bool(keys_equal),
            "scores_bitwise_equal": bool(np.array_equal(a, b)),
            "max_abs_score_difference": float(np.max(np.abs(a - b))),
            "formal_prediction_path": str(formal_path.resolve()),
            "formal_prediction_sha256": sha256_file(formal_path),
        }

    _progress(args.progress, status="running", phase="posthoc_final_evaluation", completed_families=14)
    result, daily = evaluate_all14_predictions(
        spec, by_family, final_label_root=args.final_label_root,
    )
    result.update({
        "business_revision": args.business_revision,
        "posthoc_spec_path": str(spec_path.resolve()),
        "posthoc_spec_file_sha256": sha256_file(spec_path),
        "prediction_result": prediction_result,
        "formal_frozen_prediction_equivalence": formal_equivalence,
    })
    daily_path = args.output_root / "ALL14_FINAL_DAILY_METRICS.parquet"
    atomic_write_parquet(daily, daily_path)
    result.update({
        "daily_metrics_path": str(daily_path.resolve()),
        "daily_metrics_sha256": sha256_file(daily_path),
    })
    result_path = args.output_root / "ALL14_FINAL_EVALUATION_RESULT.json"
    atomic_write_json(result_path, result)

    validation = validate_posthoc_result(spec, result, daily)
    validation.update({
        "result_path": str(result_path.resolve()),
        "result_sha256": sha256_file(result_path),
        "spec_path": str(spec_path.resolve()),
        "spec_sha256": sha256_file(spec_path),
        "daily_metrics_path": str(daily_path.resolve()),
        "daily_metrics_sha256": sha256_file(daily_path),
        "prediction_files_read_only": all(
            not (path.stat().st_mode & stat.S_IWUSR) for path in by_family.values()
        ),
    })
    if not validation["prediction_files_read_only"]:
        validation["status"] = "failed"
        validation["validator_passed"] = False
        validation["failures"].append("prediction_file_is_writable")
    validation_path = args.output_root / "ALL14_VALIDATION_RESULT.json"
    atomic_write_json(validation_path, validation)
    evidence = [spec_path, result_path, daily_path, validation_path]
    sums_path = args.output_root / "SHA256SUMS"
    sums_path.write_text(
        "".join(f"{sha256_file(path)}  {path.name}\n" for path in evidence),
        encoding="utf-8",
    )
    os.chmod(sums_path, 0o444)
    _progress(
        args.progress,
        status="complete" if validation["validator_passed"] else "failed",
        phase="complete", completed_families=14,
        result_path=str(result_path.resolve()),
        validation_path=str(validation_path.resolve()),
    )
    return 0 if validation["validator_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
