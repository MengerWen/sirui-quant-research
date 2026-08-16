#!/usr/bin/env python3
"""Build the final study result only from the sandboxed study manifest."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle
from algobench.ml.no_rf_contract import contains_random_forest
from algobench.ml.stage_runtime import Progress, add_common_stage_arguments, configure_stage_runtime, load_virtual_stage_context

REQUIRED_STAGES = {
    "source_preflight", "dataset_build", "protocol_core", "raw_linear", "structural_predictive",
    "nonlinear", "advanced_sparse", "autoencoder", "structural_diagnosis", "combinations_portfolios",
    "attribution", "pbo", "freeze", "final_prediction", "final_evaluation",
}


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
        if (
            manifest.get("schema_version") != "intraday_ml_no_rf_study_manifest_v1"
            or manifest.get("identities") != dict(bundle.identity)
            or manifest.get("required_family_inventory") != list(bundle.required_families)
            or manifest.get("excluded_family_inventory") != ["random_forest"]
            or manifest.get("final_label_capability_open") is not False
            or contains_random_forest(manifest.get("runs", []))
        ):
            raise ContractError("no-RF study manifest identity/family contract differs")
        complete = {run["stage"] for run in manifest["runs"] if run.get("status") == "complete" and run.get("validator_passed")}
        missing = sorted(REQUIRED_STAGES - complete)
        if missing:
            raise ContractError(f"required complete stages are absent: {missing}")
        observed_families = {
            family for run in manifest["runs"]
            for family in run.get("family_inventory", [])
        }
        if observed_families != set(bundle.required_families):
            raise ContractError("no-RF required-family completion inventory differs")
        result = {
            "schema_version": "intraday_ml_study_result_v1", "status": "complete",
            "study_id": manifest["study_id"], "study_manifest_path": str(manifest_path),
            "input_study_manifest_sha256": sha256_file(manifest_path),
            "included_run_ids": [run["run_id"] for run in manifest["runs"]],
            "runs": manifest["runs"],
            "completion_definition": {
                "required_stage_count": len(REQUIRED_STAGES),
                "all_required_stages_complete_and_validated": True,
                "manifest_parent_resolution_only": True,
                "final_test_champion_rename_forbidden": True,
                "spike_and_slab_status": "deferred",
                "model_level_cpcv_status": "deferred",
                "required_family_inventory": list(bundle.required_families),
                "excluded_family_inventory": ["random_forest"],
                "random_forest_missing_semantics": "excluded_not_failed",
            },
            "study_identity": bundle.identity["study_identity"],
            "random_forest_artifact_count": 0,
            "final_label_capability_open": False,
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
