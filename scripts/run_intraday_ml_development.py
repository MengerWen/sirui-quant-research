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
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle
from algobench.ml.development import (
    build_predictive_task_graph, no_rf_predictive_batch_families, run_predictive_batch,
    run_protocol_core,
    run_structural_diagnosis,
    run_combinations_portfolios,
)
from algobench.ml.raw_linear_runtime import (
    raw_linear_execution_unit_count, run_raw_linear_scheduled,
)
from algobench.ml.runner import DEVELOPMENT_BATCHES
from algobench.ml.family_execution import family_adapter_registry_record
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
        retry_policy = context.get("execution_policy", {}).get("transient_retry", {})
        retry_limit = int(retry_policy.get("max_retries_per_task", -1))
        retry_backoff_seconds = float(retry_policy.get("backoff_seconds", -1))
        if retry_limit != 2 or retry_backoff_seconds != 30:
            raise ContractError("formal transient retry contract must be exactly 2 retries with 30-second backoff")
        registry = {
            **family_adapter_registry_record(),
            "business_run_revision": context["expected_revision"],
            "entrypoint": "scripts/run_intraday_ml_development.py",
        }
        registry_path = args.output_root / "FAMILY_ADAPTER_REGISTRY.json"
        atomic_write_json(registry_path, registry)
        bundle = load_no_rf_contract_bundle(args.config.parent)
        predictive_families = no_rf_predictive_batch_families(bundle.required_families)
        predictive_batch = args.batch in predictive_families
        configure_runtime_compute(
            bundle.stages, stage=args.batch, output_root=args.output_root,
        )
        dataset_manifest_path = parent_path(context, "dataset_manifest")
        dataset_manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
        if dataset_manifest.get("feature_count") != 127 or len(dataset_manifest.get("development_dates", [])) < 200:
            raise ContractError("Development dataset manifest coverage is invalid")
        predictive_graph = None
        fold_manifest_path = None
        if predictive_batch:
            fold_manifest_path = parent_path(context, "nested_fold_manifest")
            predictive_graph = build_predictive_task_graph(
                args.batch, dataset_manifest_path, fold_manifest_path, bundle.candidates,
                numerical_contract=bundle.numerical["numerical_contract"],
                runtime_compute=bundle.stages["runtime_compute"],
                producer_revision=context["expected_revision"],
                batch_families=predictive_families,
                no_rf_contract=bundle.no_rf,
            )
            progress = Progress(
                context,
                total_units=predictive_graph.total_units,
                unit_costs={
                    task.task_id: task.estimated_cost for task in predictive_graph.tasks
                },
            )
        elif args.batch == "raw_linear":
            fold_manifest_path = parent_path(context, "nested_fold_manifest")
            progress = Progress(
                context,
                total_units=raw_linear_execution_unit_count(
                    dataset_manifest_path, fold_manifest_path, bundle.candidates,
                ),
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
            runtime_compute = bundle.stages
            scratch_root = args.scratch_root

            def task_progress(event, task, detail) -> None:
                task_spec = task.task_spec
                if task_spec is None:
                    raise ContractError("raw-linear scheduler task has no frozen TaskSpec")
                unit = {
                    "task_id": task.task_id,
                    "family": task.family,
                    "fold": task_spec.inner_fold or task_spec.outer_fold or "full_development",
                    "candidate": task_spec.candidate,
                    "seed": task_spec.seed,
                    **dict(detail),
                }
                if event == "start":
                    progress.start_unit(unit)
                elif event == "complete":
                    progress.finish_unit(task.task_id)
                elif event == "retry":
                    progress.retry_unit(task.task_id)
                elif event == "heartbeat":
                    progress.heartbeat()
                else:
                    raise ContractError(f"unknown raw-linear task progress event: {event}")

            run_raw_linear_scheduled(
                dataset_manifest_path,
                fold_manifest_path,
                bundle.candidates,
                feature_root=capability_path(context, "development_features"),
                label_root=capability_path(context, "development_labels"),
                output_root=args.output_root,
                scratch_root=scratch_root,
                business_revision=context["expected_revision"],
                stage_contract=runtime_compute,
                numerical_contract=bundle.numerical["numerical_contract"],
                retry_limit=retry_limit,
                retry_backoff_seconds=retry_backoff_seconds,
                task_callback=task_progress,
            )
            progress.update(
                status="complete", completed_units=progress.completed_units,
                last_completed_artifact=str(args.output_root / "DEVELOPMENT_RESULT.json"),
            )
            return 0
        if args.batch in predictive_families:
            def task_progress(event: str, unit: dict[str, object]) -> None:
                if event == "start":
                    progress.start_unit(unit)
                elif event == "finish":
                    progress.finish_unit(str(unit["task_id"]))
                elif event == "restore":
                    progress.restore_unit(str(unit["task_id"]))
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
                scratch_root=args.scratch_root,
                business_revision=context["expected_revision"],
                numerical_contract=bundle.numerical["numerical_contract"],
                runtime_compute=bundle.stages["runtime_compute"],
                task_callback=task_progress,
                task_graph=predictive_graph,
                batch_families=predictive_families,
                no_rf_contract=bundle.no_rf,
                family_policy=bundle.stages["family_policy"],
                retry_limit=retry_limit,
                retry_backoff_seconds=retry_backoff_seconds,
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
                no_rf_contract=bundle.no_rf,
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
                outer_refit_model_bundles=[
                    parent_path(context, role) for role in (
                        "raw_linear_outer_refit_models",
                        "structural_predictive_outer_refit_models",
                        "nonlinear_outer_refit_models",
                        "advanced_sparse_outer_refit_models",
                        "autoencoder_outer_refit_models",
                    )
                ],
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
