#!/usr/bin/env python3
"""Build the Development-only milestone review without opening later capabilities."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json
from algobench.ml.contracts import load_no_rf_contract_bundle
from algobench.ml.development_dag import (
    DEVELOPMENT_WORK_STAGES, validate_development_work_stage_runs,
    validate_no_rf_study_manifest_identity, validate_stage_parent_roles,
)
from algobench.ml.stage_runtime import (
    Progress, add_common_stage_arguments, configure_stage_runtime,
    load_virtual_stage_context,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_stage_arguments(parser)
    args = parser.parse_args()
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage="development_review")
        configure_stage_runtime(args, stage="development_review")
        validate_stage_parent_roles("development_review", context["parents"])
        progress = Progress(context, total_units=1)
        manifest = json.loads(Path("/app/study/STUDY_MANIFEST.json").read_text(encoding="utf-8"))
        bundle = load_no_rf_contract_bundle(args.config.parent)
        validate_no_rf_study_manifest_identity(
            manifest, identity=bundle.identity, required_families=bundle.required_families,
        )
        summary = validate_development_work_stage_runs(
            manifest["runs"], bundle.required_families,
        )
        review = {
            "schema_version": "intraday_ml_development_review_v1",
            "status": "advance",
            "milestone": "development",
            "study_id": manifest["study_id"],
            "business_revision": context["expected_revision"],
            "required_stages": list(DEVELOPMENT_WORK_STAGES),
            "required_family_inventory": list(bundle.required_families),
            "excluded_family_inventory": list(bundle.excluded_families),
            **summary,
            "development_work_complete": True,
            "ready_for_development_result_build": True,
            "ready_for_design_freeze": False,
            "bridge_authorized": False,
            "final_authorized": False,
            "final_label_capability_open": False,
            "random_forest_candidate_count": 0,
            "random_forest_task_count": 0,
            "random_forest_parent_count": 0,
            "random_forest_artifact_count": 0,
            "adaboost_candidate_count": 0,
            "adaboost_task_count": 0,
            "adaboost_parent_count": 0,
            "adaboost_artifact_count": 0,
            "adaboost_output_target_count": 0,
            "restricted_label_roles_opened": [],
        }
        path = args.output_root / "DEVELOPMENT_REVIEW.json"
        atomic_write_json(path, review)
        progress.update(status="complete", completed_units=1, last_completed_artifact=str(path))
        return 0
    except Exception as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
