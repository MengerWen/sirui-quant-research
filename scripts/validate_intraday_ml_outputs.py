#!/usr/bin/env python3
"""Fail-closed validator for the full lifecycle after Development validation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file, verify_declared_artifact
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle
from algobench.ml.development_dag import (
    FULL_LIFECYCLE_REQUIRED_STAGES, validate_full_lifecycle_stage_runs,
    validate_no_rf_study_manifest_identity,
)
from algobench.ml.no_rf_contract import contains_adaboost, contains_random_forest
from algobench.ml.registry import validate_registry
from algobench.ml.stage_runtime import Progress, add_common_stage_arguments, configure_stage_runtime, load_virtual_stage_context, parent_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_stage_arguments(parser)
    args = parser.parse_args()
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage="validate")
        configure_stage_runtime(args, stage="validate")
        progress = Progress(context, total_units=1)
        host_study_root = Path(str(context["study_root"]))
        virtual_study_root = Path("/app/study_tree")

        def study_path(value: str | Path) -> Path:
            path = Path(value)
            try:
                return virtual_study_root / path.relative_to(host_study_root)
            except ValueError:
                return path

        manifest_path = Path("/app/study/STUDY_MANIFEST.json")
        result_path = parent_path(context, "ml_study_result")
        registry_path = Path("/app/study/registry.jsonl")
        development_validation_path = parent_path(context, "development_validation_result")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        result = json.loads(result_path.read_text(encoding="utf-8"))
        bundle = load_no_rf_contract_bundle(args.config.parent)
        validate_no_rf_study_manifest_identity(
            manifest, identity=bundle.identity, required_families=bundle.required_families,
        )
        development_validation = json.loads(
            development_validation_path.read_text(encoding="utf-8")
        )
        development_validation_sha256 = sha256_file(development_validation_path)
        if (
            result.get("schema_version") != "intraday_ml_full_lifecycle_study_result_v1"
            or result.get("status") != "complete"
            or result.get("study_id") != manifest.get("study_id")
            or result.get("development_validation_sha256") != development_validation_sha256
            or development_validation.get("schema_version")
            != "intraday_ml_development_validation_result_v1"
            or development_validation.get("status") != "pass"
            or development_validation.get("PARENT_ELIGIBILITY_SCOPE") != "design_freeze_only"
            or result.get("BRIDGE_EXECUTED") is not False
            or result.get("REFIT_SCOPE") != "development_only"
            or result.get("FINAL_EVALUATION_COUNT") != 1
        ):
            raise ContractError("study result identity/status differs")
        included = list(result.get("included_run_ids", []))
        current_ids = [run["run_id"] for run in manifest["runs"]]
        if not included or current_ids[:len(included)] != included:
            raise ContractError("study result is not an exact prefix of the append-only manifest")
        trailing = manifest["runs"][len(included):]
        if (
            not trailing
            or trailing[0].get("stage") != "result_build"
            or trailing[0].get("status") != "complete"
            or any(
                item.get("stage") != "validate"
                or item.get("status") != "failed"
                or item.get("validator_passed") is not False
                for item in trailing[1:]
            )
        ):
            raise ContractError(
                "result prefix tail must be one result-build followed only by failed validator evidence"
            )
        if trailing[0].get("result_sha256") != sha256_file(result_path):
            raise ContractError("registered result-build hash differs from the declared study result")
        included_runs = manifest["runs"][:len(included)]
        if any(
            contains_random_forest(value) or contains_adaboost(value)
            for value in (included_runs, result)
        ):
            raise ContractError("user-excluded artifact/result appeared in study")
        semantics = validate_full_lifecycle_stage_runs(
            manifest["runs"],
            development_validation_sha256=development_validation_sha256,
        )
        for failed_evaluation in (
            run for run in manifest["runs"]
            if run.get("stage") == "final_evaluation"
            and run.get("status") == "failed"
        ):
            failed_output = study_path(str(failed_evaluation["result_path"])).parent
            access_log = failed_output / "final_access_log.jsonl"
            if any(path.exists() for path in (
                failed_output / "FINAL_EVALUATION_RESULT.json",
                failed_output / "evaluation_joined/FINAL_EVALUATION_JOINED.parquet",
                failed_output / "evaluation/FINAL_DAILY_RANKIC.parquet",
            )):
                raise ContractError(
                    "failed Final evaluation produced metric output"
                )
        active = manifest.get("active_artifacts", {})
        prediction_artifact = active.get("final_prediction_result", {})
        refit_artifact = active.get("development_only_refit_manifest", {})
        evaluation_artifact = active.get("final_evaluation", {})
        prediction_payload = json.loads(
            study_path(str(prediction_artifact.get("path", ""))).read_text(encoding="utf-8")
        )
        refit_payload = json.loads(
            study_path(str(refit_artifact.get("path", ""))).read_text(encoding="utf-8")
        )
        evaluation_payload = json.loads(
            study_path(str(evaluation_artifact.get("path", ""))).read_text(encoding="utf-8")
        )
        final_prediction_runs = [
            run for run in manifest["runs"]
            if run.get("stage") == "final_prediction"
            and run.get("status") == "complete"
            and run.get("validator_passed") is True
        ]
        if (
            len(final_prediction_runs) != 1
            or any(
                "bridge" in str(item.get("role", "")).lower()
                for item in (
                    *final_prediction_runs[0].get("parent_artifacts", ()),
                    *final_prediction_runs[0].get("artifacts", ()),
                )
            )
            or prediction_payload.get("BRIDGE_EXECUTED") is not False
            or prediction_payload.get("REFIT_SCOPE") != "development_only"
            or refit_payload.get("BRIDGE_EXECUTED") is not False
            or refit_payload.get("REFIT_SCOPE") != "development_only"
            or refit_payload.get("fit_date_count") != 292
            or evaluation_payload.get("evaluation_metric") != "RankIC"
            or evaluation_payload.get("FINAL_EVALUATION_COUNT") != 1
        ):
            raise ContractError("Development-only refit/evaluation artifacts differ")
        eligible_by_id = {
            run["run_id"]: run for run in manifest["runs"] if run.get("eligible_as_parent")
        }
        for run in manifest["runs"]:
            run_result = study_path(str(run["result_path"]))
            if not run_result.is_file() or sha256_file(run_result) != run["result_sha256"]:
                raise ContractError(f"registered run result differs: {run['run_id']}")
            for parent in run.get("parent_artifacts", []):
                producer = eligible_by_id.get(parent.get("producer_run_id"))
                if producer is None or producer["registered_at_utc"] >= run["registered_at_utc"]:
                    raise ContractError(f"parent producer is absent/ineligible/non-prior: {run['run_id']}")
                verify_declared_artifact(
                    parent, path_override=study_path(str(parent["path"])),
                )
            for artifact in run["artifacts"]:
                verify_declared_artifact(
                    artifact, path_override=study_path(str(artifact["path"])),
                )
        event_count = validate_registry(registry_path)
        if event_count != len(manifest["runs"]):
            raise ContractError("registry event count differs from registered terminated runs")
        validation = {
            "schema_version": "intraday_ml_full_lifecycle_validation_v1", "status": "pass",
            "study_id": manifest["study_id"], "study_result_sha256": sha256_file(result_path),
            "current_manifest_sha256": sha256_file(manifest_path),
            "included_run_count": len(included), "registered_run_count": len(manifest["runs"]),
            "registry_events": event_count,
            "required_stages": list(FULL_LIFECYCLE_REQUIRED_STAGES),
            "manifest_prefix_and_parent_chain_valid": True,
            "freeze_prediction_evaluation_order_valid": True,
            "BRIDGE_EXECUTED": False,
            "REFIT_SCOPE": "development_only",
            "FINAL_EVALUATION_COUNT": 1,
            **semantics,
            "required_family_inventory": list(bundle.required_families),
            "excluded_family_inventory": list(bundle.excluded_families),
            "random_forest_missing_semantics": "excluded_not_failed",
            "random_forest_artifact_count": 0,
            "random_forest_parent_artifact_count": 0,
            "adaboost_missing_semantics": "excluded_not_failed",
            "adaboost_artifact_count": 0,
            "adaboost_parent_artifact_count": 0,
            "study_identity": bundle.identity["study_identity"],
            "final_label_capability_open": True,
        }
        validation_path = args.output_root / "VALIDATION_RESULT.json"
        atomic_write_json(validation_path, validation)
        print(json.dumps(validation, sort_keys=True))
        progress.update(status="complete", completed_units=1, last_completed_artifact=str(validation_path))
        return 0
    except Exception as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
