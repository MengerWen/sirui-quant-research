#!/usr/bin/env python3
"""Build the full-lifecycle result from a validated Development parent."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle
from algobench.ml.development_dag import (
    FULL_LIFECYCLE_REQUIRED_STAGES, validate_full_lifecycle_stage_runs,
    validate_no_rf_study_manifest_identity,
)
from algobench.ml.stage_runtime import (
    Progress, add_common_stage_arguments, configure_stage_runtime,
    load_virtual_stage_context, parent_path,
)

REQUIRED_STAGES = set(FULL_LIFECYCLE_REQUIRED_STAGES)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_stage_arguments(parser)
    args = parser.parse_args()
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage="result_build")
        configure_stage_runtime(args, stage="result_build")
        progress = Progress(context, total_units=1)
        manifest_path = Path("/app/study/STUDY_MANIFEST.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        bundle = load_no_rf_contract_bundle(args.config.parent)
        validate_no_rf_study_manifest_identity(
            manifest, identity=bundle.identity, required_families=bundle.required_families,
        )
        development_validation_path = parent_path(context, "development_validation_result")
        development_validation = json.loads(
            development_validation_path.read_text(encoding="utf-8")
        )
        development_validation_sha256 = sha256_file(development_validation_path)
        prediction = json.loads(
            parent_path(context, "final_prediction_result").read_text(encoding="utf-8")
        )
        evaluation = json.loads(
            parent_path(context, "final_evaluation").read_text(encoding="utf-8")
        )
        if (
            development_validation.get("schema_version")
            != "intraday_ml_development_validation_result_v1"
            or development_validation.get("status") != "pass"
            or development_validation.get("study_id") != manifest["study_id"]
            or development_validation.get("study_identity") != bundle.identity["study_identity"]
            or development_validation.get("PARENT_ELIGIBILITY_SCOPE") != "design_freeze_only"
            or development_validation.get("FINAL_LABEL_CAPABILITY_OPEN") is not False
        ):
            raise ContractError("validated Development parent identity/scope differs")
        if (
            prediction.get("status") != "complete"
            or prediction.get("BRIDGE_EXECUTED") is not False
            or prediction.get("REFIT_SCOPE") != "development_only"
            or evaluation.get("status") != "complete"
            or evaluation.get("evaluation_metric") != "RankIC"
            or evaluation.get("FINAL_EVALUATION_COUNT") != 1
        ):
            raise ContractError("Development-only Final prediction/evaluation contract differs")
        validate_full_lifecycle_stage_runs(
            manifest["runs"],
            development_validation_sha256=development_validation_sha256,
            require_result_build=False,
        )
        result = {
            "schema_version": "intraday_ml_full_lifecycle_study_result_v1", "status": "complete",
            "study_id": manifest["study_id"], "study_manifest_path": str(manifest_path),
            "input_study_manifest_sha256": sha256_file(manifest_path),
            "development_validation_sha256": development_validation_sha256,
            "included_run_ids": [run["run_id"] for run in manifest["runs"]],
            "runs": manifest["runs"],
            "completion_definition": {
                "milestone": "full_lifecycle",
                "required_stage_count": len(FULL_LIFECYCLE_REQUIRED_STAGES),
                "required_stages_after_result_registration": list(FULL_LIFECYCLE_REQUIRED_STAGES),
                "all_required_stages_complete_and_validated": True,
                "manifest_parent_resolution_only": True,
                "final_test_champion_rename_forbidden": True,
                "spike_and_slab_status": "deferred",
                "model_level_cpcv_status": "deferred",
                "required_family_inventory": list(bundle.required_families),
                "excluded_family_inventory": list(bundle.excluded_families),
                "random_forest_missing_semantics": "excluded_not_failed",
                "adaboost_missing_semantics": "excluded_not_failed",
            },
            "study_identity": bundle.identity["study_identity"],
            "DEVELOPMENT_COMPLETE": True,
            "FULL_LIFECYCLE_COMPLETE": True,
            "VALIDATOR_PASSED": False,
            "BRIDGE_EXECUTED": False,
            "REFIT_SCOPE": "development_only",
            "FINAL_EVALUATION_COUNT": 1,
            "random_forest_artifact_count": 0,
            "adaboost_artifact_count": 0,
            "final_label_capability_open": True,
        }
        path = args.output_root / "ML_STUDY_RESULT.json"
        atomic_write_json(path, result)
        progress.update(status="complete", completed_units=1, last_completed_artifact=str(path))
        return 0
    except Exception as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
