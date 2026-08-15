#!/usr/bin/env python3
"""Run one frozen Development batch without restricted-label capability."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_contract_bundle, logical_hash
from algobench.ml.development import (
    PREDICTIVE_BATCH_FAMILIES, build_predictive_task_graph, run_predictive_batch,
    run_protocol_core, run_raw_linear,
    run_structural_diagnosis,
    run_combinations_portfolios,
)
from algobench.ml.runner import DEVELOPMENT_BATCHES
from algobench.ml.family_execution import family_adapter_registry_record
from algobench.ml.random_forest_screening import (
    build_random_forest_design_contract_hash,
    build_random_forest_study_identity,
)
from algobench.ml.attribution import build_attribution_work_manifest, run_attribution_work_manifest
from algobench.ml.stage_runtime import (
    Progress, add_common_stage_arguments, capability_path, configure_runtime_compute,
    load_virtual_stage_context, parent_path,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", choices=DEVELOPMENT_BATCHES, required=True)
    add_common_stage_arguments(parser)
    args = parser.parse_args()
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage=args.batch)
        registry = {
            **family_adapter_registry_record(),
            "business_run_revision": context["expected_revision"],
            "entrypoint": "scripts/run_intraday_ml_development.py",
        }
        registry_path = args.output_root / "FAMILY_ADAPTER_REGISTRY.json"
        atomic_write_json(registry_path, registry)
        predictive_batch = args.batch in PREDICTIVE_BATCH_FAMILIES
        bundle = load_contract_bundle(args.config.parent)
        configure_runtime_compute(
            bundle.stages, stage=args.batch, output_root=args.output_root,
        )
        dataset_manifest_path = parent_path(context, "dataset_manifest")
        dataset_manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
        if dataset_manifest.get("feature_count") != 127 or len(dataset_manifest.get("development_dates", [])) < 200:
            raise ContractError("Development dataset manifest coverage is invalid")
        predictive_graph = None
        rf_study_identity = None
        if predictive_batch:
            fold_manifest_path = parent_path(context, "nested_fold_manifest")
            if args.batch == "nonlinear":
                rf_input_hashes = {
                    "dataset_manifest": sha256_file(dataset_manifest_path),
                    "fold_manifest": sha256_file(fold_manifest_path),
                    "candidate_table": logical_hash(bundle.candidates),
                    "numerical_contract": logical_hash(
                        bundle.numerical["numerical_contract"]
                    ),
                    "runtime_compute": logical_hash(bundle.stages["runtime_compute"]),
                }
                rf_study_identity = build_random_forest_study_identity(
                    candidate_table_hash=bundle.logical_hashes[
                        "intraday_ml_candidate_tables_v2"
                    ],
                    design_contract_hash=build_random_forest_design_contract_hash(
                        base_design_hash=bundle.logical_hashes[
                            "intraday_ml_open5m_total127_v1"
                        ],
                        candidate_table_hash=bundle.logical_hashes[
                            "intraday_ml_candidate_tables_v2"
                        ],
                        protocol_contract_hash=bundle.logical_hashes[
                            "intraday_ml_stage_contracts_v2"
                        ],
                        screening_contract_hash=bundle.logical_hashes[
                            "intraday_ml_rf_screening_contract_v1"
                        ],
                    ),
                    protocol_contract_hash=bundle.logical_hashes[
                        "intraday_ml_stage_contracts_v2"
                    ],
                    screening_contract_hash=bundle.logical_hashes[
                        "intraday_ml_rf_screening_contract_v1"
                    ],
                    numerical_contract_hash=bundle.logical_hashes[
                        "intraday_ml_numerical_algorithms_v1"
                    ],
                    producer_revision=context["expected_revision"],
                    input_hashes=rf_input_hashes,
                )
            predictive_graph = build_predictive_task_graph(
                args.batch, dataset_manifest_path, fold_manifest_path, bundle.candidates,
                numerical_contract=bundle.numerical["numerical_contract"],
                runtime_compute=bundle.stages["runtime_compute"],
                producer_revision=context["expected_revision"],
                rf_screening_contract=(
                    bundle.screening if args.batch == "nonlinear" else None
                ),
                rf_study_identity=rf_study_identity,
            )
            progress = Progress(
                context,
                total_units=predictive_graph.total_units,
                unit_costs={
                    task.task_id: task.estimated_cost for task in predictive_graph.tasks
                },
            )
        else:
            progress = Progress(context, total_units=1)
        if args.batch == "protocol_core":
            result = run_protocol_core(
                dataset_manifest_path,
                feature_root=capability_path(context, "development_features"),
                label_root=capability_path(context, "development_labels"),
                output_root=args.output_root,
            )
            progress.update(
                status="complete", completed_units=1,
                last_completed_artifact=str(args.output_root / "DEVELOPMENT_RESULT.json"),
            )
            return 0
        if args.batch == "raw_linear":
            run_raw_linear(
                dataset_manifest_path,
                parent_path(context, "nested_fold_manifest"),
                bundle.candidates,
                feature_root=capability_path(context, "development_features"),
                label_root=capability_path(context, "development_labels"),
                output_root=args.output_root,
                business_revision=context["expected_revision"],
            )
            progress.update(
                status="complete", completed_units=1,
                last_completed_artifact=str(args.output_root / "DEVELOPMENT_RESULT.json"),
            )
            return 0
        if args.batch in PREDICTIVE_BATCH_FAMILIES:
            def task_progress(event: str, unit: dict[str, object]) -> None:
                if event == "start":
                    progress.start_unit(unit)
                elif event == "finish":
                    progress.finish_unit(str(unit["task_id"]))
                elif event == "retry":
                    progress.retry_unit(str(unit["task_id"]))
                elif event == "heartbeat":
                    progress.heartbeat()
                else:
                    raise ContractError(f"unknown task progress event: {event}")

            run_predictive_batch(
                args.batch,
                dataset_manifest_path,
                fold_manifest_path,
                bundle.candidates,
                feature_root=capability_path(context, "development_features"),
                label_root=capability_path(context, "development_labels"),
                output_root=args.output_root,
                business_revision=context["expected_revision"],
                numerical_contract=bundle.numerical["numerical_contract"],
                runtime_compute=bundle.stages["runtime_compute"],
                task_callback=task_progress,
                task_graph=predictive_graph,
                rf_screening_contract=(
                    bundle.screening if args.batch == "nonlinear" else None
                ),
                rf_study_identity=rf_study_identity,
            )
            progress.update(
                status="complete", completed_units=progress.completed_units,
                last_completed_artifact=str(args.output_root / "DEVELOPMENT_RESULT.json"),
            )
            return 0
        if args.batch == "structural_diagnosis":
            run_structural_diagnosis(
                dataset_manifest_path,
                parent_path(context, "nested_fold_manifest"),
                feature_root=capability_path(context, "development_features"),
                label_root=capability_path(context, "development_labels"),
                output_root=args.output_root,
            )
            progress.update(
                status="complete", completed_units=1,
                last_completed_artifact=str(args.output_root / "DEVELOPMENT_RESULT.json"),
            )
            return 0
        if args.batch == "combinations_portfolios":
            roles = (
                "raw_linear_oof_predictions", "structural_predictive_oof_predictions",
                "nonlinear_oof_predictions", "advanced_sparse_oof_predictions",
                "autoencoder_oof_predictions",
            )
            run_combinations_portfolios(
                [parent_path(context, role) for role in roles],
                dataset_manifest_path,
                feature_root=capability_path(context, "development_features"),
                label_root=capability_path(context, "development_labels"),
                output_root=args.output_root,
            )
            progress.update(
                status="complete", completed_units=1,
                last_completed_artifact=str(args.output_root / "DEVELOPMENT_RESULT.json"),
            )
            return 0
        if args.batch == "attribution":
            work_manifest = build_attribution_work_manifest(
                parent_path(context, "attribution_unit_specs"), dataset_manifest_path,
                feature_root=capability_path(context, "development_features"),
                label_root=capability_path(context, "development_labels"),
                output_root=args.output_root,
            )
            run_attribution_work_manifest(
                work_manifest, args.output_root,
            )
            progress.update(
                status="complete", completed_units=1,
                last_completed_artifact=str(args.output_root / "DEVELOPMENT_RESULT.json"),
            )
            return 0
        if args.batch == "pbo":
            raise ContractError("PBO must use the isolated build_intraday_ml_pbo.py entrypoint")
        raise ContractError(
            f"batch is not executable through the Development entrypoint: {args.batch}"
        )
    except (ContractError, OSError, ValueError) as exc:
        if progress is not None:
            progress.update(
                status="failed", completed_units=progress.completed_units,
                active_units=list(progress.active.values()), error_code=type(exc).__name__,
            )
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
