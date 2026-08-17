#!/usr/bin/env python3
"""Build typed attribution unit specs from same-study Development parents."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import load_no_rf_contract_bundle
from algobench.ml.development_dag import validate_stage_parent_roles
from algobench.ml.selection import build_attribution_unit_specs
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
        context = load_virtual_stage_context(args.stage_context, stage="attribution_inputs")
        configure_stage_runtime(args, stage="attribution_inputs")
        validate_stage_parent_roles("attribution_inputs", context["parents"])
        progress = Progress(context, total_units=1)
        bundle = load_no_rf_contract_bundle(args.config.parent)
        dataset = json.loads(parent_path(context, "dataset_manifest").read_text(encoding="utf-8"))
        folds = json.loads(parent_path(context, "nested_fold_manifest").read_text(encoding="utf-8"))
        selection_roles = (
            "raw_linear_inner_selections", "structural_predictive_inner_selections",
            "nonlinear_inner_selections", "advanced_sparse_inner_selections",
            "autoencoder_inner_selections",
        )
        selections = [
            json.loads(parent_path(context, role).read_text(encoding="utf-8"))
            for role in selection_roles
        ]
        cluster_payload = json.loads(parent_path(context, "correlation_clusters").read_text(encoding="utf-8"))
        specs = build_attribution_unit_specs(
            folds, selections, bundle.candidates,
            feature_hash=dataset["feature_inventory_logical_hash"],
            feature_names=dataset["feature_ids"],
            feature_metadata=dataset["feature_metadata"],
            correlation_clusters=cluster_payload.get("folds", cluster_payload),
            family_priority=bundle.required_families,
            no_rf_contract=bundle.no_rf,
        )
        specs_path = args.output_root / "ATTRIBUTION_UNIT_SPECS.json"
        atomic_write_json(specs_path, specs)
        result_path = args.output_root / "ATTRIBUTION_INPUTS_RESULT.json"
        atomic_write_json(result_path, {
            "schema_version": "intraday_ml_attribution_inputs_result_v1",
            "status": "complete", "stage": "attribution_inputs",
            "unit_specs_path": str(specs_path.resolve()),
            "unit_specs_sha256": sha256_file(specs_path),
            "selection_universe_hash": bundle.identity["selection_universe_hash"],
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
