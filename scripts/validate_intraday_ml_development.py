#!/usr/bin/env python3
"""Fail-closed validator for the Development milestone only."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import (
    atomic_write_json, sha256_file, verify_declared_artifact,
)
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle
from algobench.ml.development_dag import (
    DEVELOPMENT_REQUIRED_STAGES, validate_development_stage_runs,
    validate_no_rf_study_manifest_identity, validate_stage_parent_roles,
)
from algobench.ml.registry import validate_registry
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
        context = load_virtual_stage_context(args.stage_context, stage="development_validate")
        configure_stage_runtime(args, stage="development_validate")
        validate_stage_parent_roles("development_validate", context["parents"])
        progress = Progress(context, total_units=1)
        manifest_path = Path("/app/study/STUDY_MANIFEST.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        result_path = parent_path(context, "development_study_result")
        review_path = parent_path(context, "development_review")
        registry_path = Path("/app/study/registry.jsonl")
        result = json.loads(result_path.read_text(encoding="utf-8"))
        review = json.loads(review_path.read_text(encoding="utf-8"))
        bundle = load_no_rf_contract_bundle(args.config.parent)
        validate_no_rf_study_manifest_identity(
            manifest, identity=bundle.identity, required_families=bundle.required_families,
        )
        semantics = validate_development_stage_runs(manifest["runs"], bundle.required_families)
        included = list(result.get("included_run_ids", ()))
        current_ids = [run["run_id"] for run in manifest["runs"]]
        if (
            result.get("schema_version") != "intraday_ml_development_study_result_v1"
            or result.get("status") != "complete"
            or result.get("study_id") != manifest["study_id"]
            or result.get("study_identity") != manifest["identities"]["study_identity"]
            or not included or current_ids[:len(included)] != included
            or len(current_ids) != len(included) + 1
            or manifest["runs"][-1].get("stage") != "development_result_build"
            or manifest["runs"][-1].get("result_sha256") != sha256_file(result_path)
            or review.get("schema_version") != "intraday_ml_development_review_v1"
            or review.get("status") != "advance"
        ):
            raise ContractError("Development result/review/manifest prefix differs")
        eligible = {
            run["run_id"]: run for run in manifest["runs"] if run.get("eligible_as_parent")
        }
        host_study_root = Path(context["study_root"])

        def audit_path(value: object) -> Path:
            try:
                relative = Path(str(value)).relative_to(host_study_root)
            except ValueError as exc:
                raise ContractError("registered artifact escapes the same study") from exc
            return Path("/app/study_tree") / relative

        def verify_registered(item: dict[str, object]) -> None:
            path = audit_path(item["path"])
            verify_declared_artifact(item, path_override=path)

        for run in manifest["runs"]:
            mounted_result = audit_path(run["result_path"])
            result_artifacts = [
                item for item in run.get("artifacts", ())
                if str(item.get("path")) == str(run["result_path"])
            ]
            if len(result_artifacts) == 1:
                verify_declared_artifact(
                    result_artifacts[0], path_override=mounted_result,
                )
                result_identity = str(result_artifacts[0]["sha256"])
            else:
                result_identity = (
                    sha256_file(mounted_result)
                    if mounted_result.is_file() else ""
                )
            if result_identity != run["result_sha256"]:
                raise ContractError(f"registered Development result differs: {run['run_id']}")
            for parent in run.get("parent_artifacts", ()):
                producer = eligible.get(parent.get("producer_run_id"))
                if producer is None or producer["registered_at_utc"] >= run["registered_at_utc"]:
                    raise ContractError(f"Development parent is absent/ineligible/non-prior: {run['run_id']}")
                verify_registered(parent)
            for artifact in run.get("artifacts", ()):
                verify_registered(artifact)
        event_count = validate_registry(registry_path)
        if event_count != len(manifest["runs"]):
            raise ContractError("Development registry event count differs")
        validation = {
            "schema_version": "intraday_ml_development_validation_result_v1",
            "status": "pass",
            "milestone": "development",
            "study_id": manifest["study_id"],
            "study_identity": manifest["identities"]["study_identity"],
            "development_result_sha256": sha256_file(result_path),
            "development_review_sha256": sha256_file(review_path),
            "current_manifest_sha256": sha256_file(manifest_path),
            "registry_events": event_count,
            "required_stages": list(DEVELOPMENT_REQUIRED_STAGES),
            "required_family_inventory": list(bundle.required_families),
            "excluded_family_inventory": list(bundle.excluded_families),
            **semantics,
            "PARENT_ELIGIBILITY_SCOPE": "design_freeze_only",
            "random_forest_candidate_count": 0,
            "random_forest_task_count": 0,
            "random_forest_parent_count": 0,
            "random_forest_artifact_count": 0,
            "adaboost_candidate_count": 0,
            "adaboost_task_count": 0,
            "adaboost_dependency_count": 0,
            "adaboost_dispatched_count": 0,
            "adaboost_artifact_count": 0,
            "adaboost_parent_count": 0,
            "adaboost_output_target_count": 0,
            "restricted_label_roles_opened": [],
        }
        path = args.output_root / "DEVELOPMENT_VALIDATION_RESULT.json"
        atomic_write_json(path, validation)
        print(json.dumps(validation, sort_keys=True))
        progress.update(status="complete", completed_units=1, last_completed_artifact=str(path))
        return 0
    except Exception as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
