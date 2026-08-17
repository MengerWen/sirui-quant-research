#!/usr/bin/env python3
"""Build PBO from manifest-declared aligned Development Outer-OOF artifacts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json
from algobench.ml.artifacts import sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle, logical_hash
from algobench.ml.pbo import compute_pbo, cpcv_status
from algobench.ml.pbo_inputs import validate_pbo_input_bundle
from algobench.ml.development_dag import validate_stage_parent_roles
from algobench.ml.stage_runtime import Progress, add_common_stage_arguments, configure_stage_runtime, load_virtual_stage_context, parent_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_stage_arguments(parser)
    args = parser.parse_args()
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage="pbo")
        configure_stage_runtime(args, stage="pbo")
        progress = Progress(context, total_units=1)
        validate_stage_parent_roles("pbo", context["parents"])
        matrix_path = parent_path(context, "pbo_daily_rankic_matrix")
        order_path = parent_path(context, "pbo_pipeline_order")
        input_manifest_path = parent_path(context, "pbo_input_manifest")
        bundle = load_no_rf_contract_bundle(args.config.parent)
        study_manifest = json.loads(Path("/app/study/STUDY_MANIFEST.json").read_text(encoding="utf-8"))
        order_payload = validate_pbo_input_bundle(
            matrix_path, order_path, input_manifest_path,
            selection_universe_hash=bundle.identity["selection_universe_hash"],
            no_rf_contract_hash=bundle.logical_hashes["no_rf_contract"],
            producer_revision=context["expected_revision"],
            study_id=context["study_id"],
            study_identity=study_manifest["identities"]["study_identity"],
        )
        matrix = np.load(matrix_path, allow_pickle=False)
        if order_payload["selection_universe_hash"] != bundle.identity["selection_universe_hash"]:
            raise ContractError("no-RF PBO selection universe hash differs")
        result = {
            "schema_version": "intraday_ml_pbo_result_v1",
            "status": "complete",
            "stage": "pbo",
            "pbo": compute_pbo(
                matrix, order_payload["pipeline_order"],
                pipeline_families=order_payload["pipeline_families"],
                no_rf_contract=bundle.no_rf,
            ),
            "cpcv": cpcv_status(),
            "selection_universe_hash": bundle.identity["selection_universe_hash"],
            "pbo_input_manifest_sha256": sha256_file(input_manifest_path),
            "random_forest_artifact_count": 0,
        }
        path = args.output_root / "PBO_RESULT.json"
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
