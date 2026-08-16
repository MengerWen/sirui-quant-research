#!/usr/bin/env python3
"""Fail-closed validator for manifest-declared ML study outputs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file, verify_declared_artifact
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle
from algobench.ml.no_rf_contract import contains_random_forest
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
        manifest_path = Path("/app/study/STUDY_MANIFEST.json")
        result_path = parent_path(context, "ml_study_result")
        registry_path = parent_path(context, "study_registry")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        result = json.loads(result_path.read_text(encoding="utf-8"))
        bundle = load_no_rf_contract_bundle(args.config.parent)
        if (
            manifest.get("schema_version") != "intraday_ml_no_rf_study_manifest_v1"
            or manifest.get("identities") != dict(bundle.identity)
            or manifest.get("required_family_inventory") != list(bundle.required_families)
            or manifest.get("excluded_family_inventory") != ["random_forest"]
            or manifest.get("final_label_capability_open") is not False
        ):
            raise ContractError("no-RF manifest contract/identity differs")
        if result.get("status") != "complete" or result.get("study_id") != manifest.get("study_id"):
            raise ContractError("study result identity/status differs")
        included = list(result.get("included_run_ids", []))
        current_ids = [run["run_id"] for run in manifest["runs"]]
        if not included or current_ids[:len(included)] != included:
            raise ContractError("study result is not an exact prefix of the append-only manifest")
        trailing = manifest["runs"][len(included):]
        if len(trailing) != 1 or trailing[0].get("stage") != "result_build":
            raise ContractError("validator requires exactly the registered result-build run after the result prefix")
        if trailing[0].get("result_sha256") != sha256_file(result_path):
            raise ContractError("registered result-build hash differs from the declared study result")
        included_runs = manifest["runs"][:len(included)]
        if contains_random_forest(included_runs) or contains_random_forest(result):
            raise ContractError("random_forest artifact/result appeared in no-RF study")
        required = {
            "source_preflight", "dataset_build", "protocol_core", "raw_linear", "structural_predictive",
            "nonlinear", "advanced_sparse", "autoencoder", "structural_diagnosis", "combinations_portfolios",
            "attribution", "pbo", "freeze", "final_prediction", "final_evaluation",
        }
        completed = {
            run["stage"] for run in included_runs
            if run.get("status") == "complete" and run.get("validator_passed") and not run.get("superseded_by_run_id")
        }
        if completed != required:
            raise ContractError(f"validated terminal stage set differs: missing={sorted(required-completed)} extra={sorted(completed-required)}")
        stage_position = {run["stage"]: index for index, run in enumerate(included_runs) if run["stage"] in required}
        ordered_tail = ["freeze", "final_prediction", "final_evaluation"]
        if [stage_position[item] for item in ordered_tail] != sorted(stage_position[item] for item in ordered_tail):
            raise ContractError("freeze/prediction/evaluation temporal order differs")
        observed_families = {
            family for run in included_runs
            for family in run.get("family_inventory", [])
        }
        if observed_families != set(bundle.required_families):
            raise ContractError("no-RF required-family validator inventory differs")
        eligible_by_id = {
            run["run_id"]: run for run in manifest["runs"] if run.get("eligible_as_parent")
        }
        for run in manifest["runs"]:
            if not Path(run["result_path"]).is_file() or sha256_file(run["result_path"]) != run["result_sha256"]:
                raise ContractError(f"registered run result differs: {run['run_id']}")
            for parent in run.get("parent_artifacts", []):
                producer = eligible_by_id.get(parent.get("producer_run_id"))
                if producer is None or producer["registered_at_utc"] >= run["registered_at_utc"]:
                    raise ContractError(f"parent producer is absent/ineligible/non-prior: {run['run_id']}")
                verify_declared_artifact(parent)
            for artifact in run["artifacts"]:
                verify_declared_artifact(artifact)
        event_count = validate_registry(registry_path)
        if event_count != len(manifest["runs"]):
            raise ContractError("registry event count differs from registered terminated runs")
        validation = {
            "schema_version": "intraday_ml_completion_validation_v1", "status": "pass",
            "study_id": manifest["study_id"], "study_result_sha256": sha256_file(result_path),
            "current_manifest_sha256": sha256_file(manifest_path),
            "included_run_count": len(included), "registered_run_count": len(manifest["runs"]),
            "registry_events": event_count, "required_stages": sorted(required),
            "manifest_prefix_and_parent_chain_valid": True,
            "freeze_prediction_evaluation_order_valid": True,
            "required_family_inventory": list(bundle.required_families),
            "excluded_family_inventory": ["random_forest"],
            "random_forest_missing_semantics": "excluded_not_failed",
            "random_forest_artifact_count": 0,
            "random_forest_parent_artifact_count": 0,
            "study_identity": bundle.identity["study_identity"],
            "final_label_capability_open": False,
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
