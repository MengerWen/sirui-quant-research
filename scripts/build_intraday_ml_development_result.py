#!/usr/bin/env python3
"""Build a Development-only result; validation remains a separate milestone."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import load_no_rf_contract_bundle
from algobench.ml.development_dag import (
    DEVELOPMENT_REQUIRED_STAGES, validate_development_result_stage_runs,
    validate_no_rf_study_manifest_identity, validate_stage_parent_roles,
)
from algobench.ml.stage_runtime import (
    Progress, add_common_stage_arguments, configure_stage_runtime,
    load_virtual_stage_context, parent_path,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_stage_arguments(parser)
    args = parser.parse_args()
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage="development_result_build")
        configure_stage_runtime(args, stage="development_result_build")
        validate_stage_parent_roles("development_result_build", context["parents"])
        progress = Progress(context, total_units=1)
        manifest_path = Path("/app/study/STUDY_MANIFEST.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        review_path = parent_path(context, "development_review")
        review = json.loads(review_path.read_text(encoding="utf-8"))
        bundle = load_no_rf_contract_bundle(args.config.parent)
        validate_no_rf_study_manifest_identity(
            manifest, identity=bundle.identity, required_families=bundle.required_families,
        )
        validate_development_result_stage_runs(manifest["runs"], bundle.required_families)
        if (
            review.get("schema_version") != "intraday_ml_development_review_v1"
            or review.get("status") != "advance"
            or review.get("study_id") != manifest["study_id"]
            or review.get("final_label_capability_open") is not False
        ):
            raise ValueError("Development review identity/status differs")
        result = {
            "schema_version": "intraday_ml_development_study_result_v1",
            "status": "complete",
            "milestone": "development",
            "study_id": manifest["study_id"],
            "study_identity": manifest["identities"]["study_identity"],
            "input_study_manifest_sha256": sha256_file(manifest_path),
            "development_review_sha256": sha256_file(review_path),
            "included_run_ids": [run["run_id"] for run in manifest["runs"]],
            "required_stages_after_result_registration": list(DEVELOPMENT_REQUIRED_STAGES),
            "required_family_inventory": list(bundle.required_families),
            "excluded_family_inventory": list(bundle.excluded_families),
            "DEVELOPMENT_STAGES_COMPLETE": True,
            "DEVELOPMENT_COMPLETE": False,
            "FULL_LIFECYCLE_COMPLETE": False,
            "VALIDATOR_PASSED": False,
            "ELIGIBLE_AS_PARENT_FOR_DESIGN_FREEZE": False,
            "ELIGIBLE_AS_PARENT_FOR_BRIDGE": False,
            "ELIGIBLE_AS_PARENT_FOR_FINAL": False,
            "READY_FOR_DESIGN_FREEZE": False,
            "BRIDGE_AUTHORIZED": False,
            "FINAL_AUTHORIZED": False,
            "FINAL_LABEL_CAPABILITY_OPEN": False,
            "random_forest_artifact_count": 0,
            "adaboost_candidate_count": 0,
            "adaboost_task_count": 0,
            "adaboost_dispatched_count": 0,
            "adaboost_artifact_count": 0,
            "adaboost_parent_count": 0,
            "adaboost_output_target_count": 0,
            "restricted_label_roles_opened": [],
        }
        path = args.output_root / "DEVELOPMENT_STUDY_RESULT.json"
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
