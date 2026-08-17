#!/usr/bin/env python3
"""Build typed, deterministic no-RF Development PBO input artifacts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import load_no_rf_contract_bundle, logical_hash
from algobench.ml.development_dag import (
    build_no_rf_development_dag, validate_no_rf_study_manifest_identity,
    validate_stage_parent_roles,
)
from algobench.ml.pbo_inputs import PBO_DAILY_PARENT_FAMILIES, build_pbo_inputs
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
        context = load_virtual_stage_context(args.stage_context, stage="pbo_inputs")
        configure_stage_runtime(args, stage="pbo_inputs")
        validate_stage_parent_roles("pbo_inputs", context["parents"])
        progress = Progress(context, total_units=1)
        bundle = load_no_rf_contract_bundle(args.config.parent)
        study_manifest = json.loads(
            Path("/app/study/STUDY_MANIFEST.json").read_text(encoding="utf-8")
        )
        if (
            study_manifest.get("study_id") != context["study_id"]
            or study_manifest.get("producer_revision") != context["expected_revision"]
            or study_manifest.get("final_label_capability_open") is not False
        ):
            raise ValueError("PBO input producer study/revision/capability identity differs")
        validate_no_rf_study_manifest_identity(
            study_manifest, identity=bundle.identity,
            required_families=bundle.required_families,
        )
        runs_by_id = {
            run["run_id"]: run for run in study_manifest.get("runs", ())
            if not run.get("superseded_by_run_id")
        }
        graph = build_no_rf_development_dag(bundle.required_families)
        producer_run_ids = {}
        for parent in context["parents"]:
            producer = runs_by_id.get(parent["producer_run_id"])
            expected_stage = graph.producer_for(parent["role"]).stage
            if (
                producer is None or producer.get("status") != "complete"
                or producer.get("validator_passed") is not True
                or producer.get("eligible_as_parent") is not True
                or producer.get("study_identity")
                != study_manifest["identities"]["study_identity"]
                or producer.get("stage") != expected_stage
            ):
                raise ValueError(f"PBO input parent is not same-study validated: {parent['role']}")
            producer_run_ids[parent["role"]] = parent["producer_run_id"]
        manifest = build_pbo_inputs(
            {role: parent_path(context, role) for role in PBO_DAILY_PARENT_FAMILIES},
            args.output_root,
            required_families=bundle.required_families,
            selection_universe_hash=bundle.identity["selection_universe_hash"],
            no_rf_contract_hash=bundle.logical_hashes["no_rf_contract"],
            producer_revision=context["expected_revision"],
            study_id=context["study_id"],
            study_identity=study_manifest["identities"]["study_identity"],
            input_parent_producer_run_ids=producer_run_ids,
        )
        result_path = args.output_root / "PBO_INPUTS_RESULT.json"
        atomic_write_json(result_path, {
            "schema_version": "intraday_ml_pbo_inputs_result_v1",
            "status": "complete",
            "stage": "pbo_inputs",
            "pbo_input_manifest_path": str((args.output_root / "PBO_INPUT_MANIFEST.json").resolve()),
            "pbo_input_manifest_sha256": sha256_file(args.output_root / "PBO_INPUT_MANIFEST.json"),
            "matrix_sha256": manifest["matrix_sha256"],
            "pipeline_order_sha256": manifest["pipeline_order_sha256"],
            "selection_universe_hash": bundle.identity["selection_universe_hash"],
            "no_rf_contract_hash": bundle.logical_hashes["no_rf_contract"],
            "producer_revision": context["expected_revision"],
            "random_forest_artifact_count": 0,
            "restricted_label_roles_opened": [],
        })
        progress.update(status="complete", completed_units=1, last_completed_artifact=str(result_path))
        return 0
    except Exception as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
