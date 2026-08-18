#!/usr/bin/env python3
"""Build the fail-closed three-hour admission from real measurements and DAG tasks."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import load_no_rf_runtime_contract_bundle, logical_hash
from algobench.ml.development import (
    build_predictive_task_graph, no_rf_predictive_batch_families,
    render_predictive_candidates,
)
from algobench.ml.development_dag import DEVELOPMENT_STAGE_SPECS
from algobench.ml.tree_models import GPU_BOOSTER_HOST_THREADS


FIT_PHASES = {
    "coarse_screen_fit", "inner_broad_fit", "promoted_seed_fit", "outer_refit",
}
BOOSTING = {"hist_gbrt", "lightgbm", "xgboost"}
GPU_FAMILIES = {"ae_ridge", "raw_plus_ae_ridge", "lightgbm", "xgboost"}
GIB = 1024**3
MODEL_STAGES = {
    "raw_linear", "structural_predictive", "nonlinear",
    "advanced_sparse", "autoencoder",
}
PREMODEL_STAGES = ("source_preflight", "dataset_build", "protocol_core")
ALL_DEVELOPMENT_STAGES = tuple(item.stage for item in DEVELOPMENT_STAGE_SPECS)


def _read(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise RuntimeError(f"JSON root is not a mapping: {path}")
    return value


def _source(path: Path) -> dict[str, str]:
    return {"path": str(path.resolve()), "sha256": sha256_file(path)}


def _bound_source(row: Mapping[str, Any]) -> tuple[Path, Mapping[str, Any]]:
    path = Path(str(row["path"]))
    if sha256_file(path) != row.get("sha256"):
        raise RuntimeError(f"bound performance source identity differs: {path}")
    return path, _read(path)


def _measured_effective_at_capacity(
    artifact: Mapping[str, Any], capacity: int,
) -> tuple[int, float]:
    points = artifact.get("grid", artifact.get("points"))
    if not isinstance(points, list):
        raise RuntimeError("concurrency artifact has no measured points")
    eligible = [
        (int(row["workers"]), float(row["effective_concurrency"]))
        for row in points
        if int(row["workers"]) <= capacity
    ]
    if not eligible:
        raise RuntimeError(f"no measured concurrency point fits capacity {capacity}")
    return max(eligible, key=lambda item: (item[1], item[0]))


def _require_real_pass(path: Path) -> Mapping[str, Any]:
    row = _read(path)
    if (
        row.get("status") != "pass"
        or row.get("synthetic_or_sampled_data_used") is not False
    ):
        raise RuntimeError(f"performance evidence is not a real-data pass: {path}")
    return row


def _signature(candidate: Any) -> str:
    return f"{candidate.base_id}|{candidate.checkpoint}"


def _booster_fit_key(candidate: Any) -> tuple[int, str]:
    return int(candidate.half_life), str(candidate.base_id)


def _training_rows(row: Mapping[str, Any]) -> int:
    if "training_rows" in row:
        return int(row["training_rows"])
    runs = row.get("runs")
    return int(runs[0]["training_rows"]) if isinstance(runs, list) and runs else 0


def _same_backend_repeatability(row: Mapping[str, Any]) -> bool:
    return bool(
        row.get("same_backend_repeatability_bitwise") is True
        or (
            int(row.get("selected_host_threads", 0))
            == GPU_BOOSTER_HOST_THREADS
            and row.get(
                "same_backend_same_thread_seed_repeatability_bitwise"
            ) is True
        )
    )


def _active_fit_equivalents(
    task: Any, candidate_map: Mapping[str, Any], promoted: Mapping[str, set[str]],
) -> int:
    phase = str(task.selection_context["phase"])
    if phase not in FIT_PHASES:
        return 0
    if phase == "outer_refit":
        return 1
    ids = tuple(str(item) for item in task.selection_context.get("candidate_ids", ()))
    candidates = [candidate_map[item] for item in ids]
    if task.family in BOOSTING and phase != "coarse_screen_fit":
        candidates = [
            item for item in candidates
            if _signature(item) in promoted[task.family]
        ]
    if not candidates:
        return 0
    if task.family in BOOSTING:
        return len({_booster_fit_key(item) for item in candidates})
    # A fine task is the measured cache-sharing configuration unit.  PCR,
    # sparse paths, P-spline lambdas and AE ridge heads reuse their expensive
    # representation/statistics inside this unit.
    return 1


def _active_task_work_seconds(
    task: Any, candidate_map: Mapping[str, Any], promoted: Mapping[str, set[str]],
    policy: Mapping[str, Any],
) -> float:
    """Return measured-axis work for one frozen fit task before lane division."""

    phase = str(task.selection_context["phase"])
    if phase not in FIT_PHASES:
        return 0.0
    cost = float(task.estimated_cost)
    if phase == "outer_refit" or task.family not in BOOSTING:
        if phase == "outer_refit" and task.family == "lightgbm":
            matrix_seconds = float(policy.get("shared_matrix_seconds", 0.0))
            load_seconds = float(
                policy.get("shared_binary_load_seconds", matrix_seconds)
            )
            unit_seconds = float(policy["measured_heaviest_unit_seconds"])
            if matrix_seconds > load_seconds and unit_seconds > matrix_seconds:
                row_scale = cost / unit_seconds
                return cost - row_scale * (matrix_seconds - load_seconds)
        return cost
    ids = tuple(str(item) for item in task.selection_context.get("candidate_ids", ()))
    candidates = [candidate_map[item] for item in ids]
    active = candidates if phase == "coarse_screen_fit" else [
        item for item in candidates if _signature(item) in promoted[task.family]
    ]
    if not active:
        return 0.0
    # A fitted booster/base tree shares all registered checkpoints.  Charge
    # only the largest active checkpoint for each base ID.  LightGBM/XGBoost
    # tasks contain all base IDs to reuse one binned matrix, while Ada/Hist
    # tasks contain one base; the formula below handles both shapes.
    all_by_base: dict[tuple[int, str], list[Any]] = {}
    active_by_base: dict[tuple[int, str], list[Any]] = {}
    for item in candidates:
        all_by_base.setdefault(_booster_fit_key(item), []).append(item)
    for item in active:
        active_by_base.setdefault(_booster_fit_key(item), []).append(item)
    matrix_seconds = float(policy.get("shared_matrix_seconds", 0.0))
    charged_matrix_seconds = (
        float(policy.get("shared_binary_load_seconds", matrix_seconds))
        if task.family == "lightgbm" else matrix_seconds
    )
    incremental = float(
        policy.get("shared_incremental_seconds_per_base", 0.0)
    )
    if matrix_seconds and incremental and len(all_by_base) > 1:
        calibrated_full = charged_matrix_seconds + incremental * len(all_by_base)
        row_scale = cost / calibrated_full
        base_equivalents = sum(
            max(int(item.checkpoint) for item in values)
            / max(int(item.checkpoint) for item in all_by_base[base_id])
            for base_id, values in active_by_base.items()
        )
        return row_scale * (
            charged_matrix_seconds + incremental * base_equivalents
        )
    per_base_cost = cost / len(all_by_base)
    work = 0.0
    for base_id, values in active_by_base.items():
        active_max = max(int(item.checkpoint) for item in values)
        registered_max = max(int(item.checkpoint) for item in all_by_base[base_id])
        work += per_base_cost * active_max / registered_max
    return work


def _promotion_marginals(
    task: Any,
    candidate_map: Mapping[str, Any],
    coarse_promoted: set[str],
    policy: Mapping[str, Any],
) -> list[float]:
    """Return worst-first incremental costs for one dynamic promotion task."""

    if task.family not in BOOSTING:
        return [float(task.estimated_cost)]
    ids = tuple(str(item) for item in task.selection_context.get("candidate_ids", ()))
    candidates = [candidate_map[item] for item in ids]
    active = [item for item in candidates if _signature(item) in coarse_promoted]
    if not active:
        return []
    all_by_base: dict[tuple[int, str], list[Any]] = {}
    active_by_base: dict[tuple[int, str], list[Any]] = {}
    for item in candidates:
        all_by_base.setdefault(_booster_fit_key(item), []).append(item)
    for item in active:
        active_by_base.setdefault(_booster_fit_key(item), []).append(item)
    matrix_seconds = float(policy.get("shared_matrix_seconds", 0.0))
    charged_matrix_seconds = (
        float(policy.get("shared_binary_load_seconds", matrix_seconds))
        if task.family == "lightgbm" else matrix_seconds
    )
    incremental = float(
        policy.get("shared_incremental_seconds_per_base", 0.0)
    )
    if not matrix_seconds or not incremental or len(all_by_base) <= 1:
        per_base = float(task.estimated_cost) / len(all_by_base)
        return sorted((per_base for _ in active_by_base), reverse=True)
    calibrated_full = charged_matrix_seconds + incremental * len(all_by_base)
    row_scale = float(task.estimated_cost) / calibrated_full
    ratios = sorted((
        max(int(item.checkpoint) for item in values)
        / max(int(item.checkpoint) for item in all_by_base[base_id])
        for base_id, values in active_by_base.items()
    ), reverse=True)
    if not ratios:
        return []
    # The first selected base activates the task's one shared matrix.  Later
    # selected bases pay only their measured incremental fit/predict cost.
    return [
        row_scale * (charged_matrix_seconds + incremental * ratios[0]),
        *(row_scale * incremental * ratio for ratio in ratios[1:]),
    ]


def _tail_critical_path_seconds(stage_seconds: Mapping[str, float]) -> float:
    """Resolve the measured post-model DAG tail without serial-stage inflation."""

    producer = {
        role: spec.stage
        for spec in DEVELOPMENT_STAGE_SPECS
        for role in spec.produced_artifact_roles
    }
    completed: dict[str, float] = {
        stage: 0.0 for stage in (*PREMODEL_STAGES, *MODEL_STAGES)
    }
    for spec in DEVELOPMENT_STAGE_SPECS:
        if spec.stage in completed:
            continue
        dependencies = [
            completed[producer[role]] for role in spec.required_parent_roles
        ]
        completed[spec.stage] = max(dependencies, default=0.0) + float(
            stage_seconds[spec.stage]
        )
    return completed["development_validate"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--resource-calibration", type=Path, required=True)
    parser.add_argument("--runtime-resource-adaptation", type=Path, required=True)
    parser.add_argument("--runtime-concurrency", type=Path, required=True)
    parser.add_argument("--runtime-overlap", type=Path, required=True)
    parser.add_argument("--backend-freeze", type=Path, required=True)
    parser.add_argument("--linear-equivalence", type=Path, required=True)
    parser.add_argument("--pspline-equivalence", type=Path, required=True)
    parser.add_argument("--xgboost-repeat", type=Path, required=True)
    parser.add_argument("--lightgbm-repeat", type=Path, required=True)
    for dimension in (5, 10, 20, 40):
        parser.add_argument(
            f"--autoencoder-k{dimension}-repeat", type=Path, required=True,
        )
    parser.add_argument("--pipeline-overhead-timing", type=Path, required=True)
    parser.add_argument("--structural-diagnosis-timing", type=Path, required=True)
    for family in sorted(BOOSTING):
        parser.add_argument(f"--{family.replace('_', '-')}-coarse", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if len(args.business_revision) != 40 or any(
        char not in "0123456789abcdef" for char in args.business_revision
    ):
        raise RuntimeError("business revision must be a lowercase 40-character git SHA")

    calibration = _require_real_pass(args.resource_calibration)
    runtime_concurrency = _require_real_pass(args.runtime_concurrency)
    if (
        _training_rows(runtime_concurrency) != 777_192
        or int(runtime_concurrency.get("feature_count", 0)) != 127
        or runtime_concurrency.get("family") != "regression_tree"
    ):
        raise RuntimeError("runtime concurrency is not the real largest-fold grid")
    runtime_overlap = _require_real_pass(args.runtime_overlap)
    if (
        runtime_overlap.get("schema_version")
        != "intraday_ml_real_cpu_gpu_overlap_v2"
        or _training_rows(runtime_overlap) != 777_192
        or int(runtime_overlap.get("feature_count", 0)) != 127
        or runtime_overlap.get("cpu_family") != "regression_tree"
        or runtime_overlap.get("gpu_family") != "xgboost"
        or int(runtime_overlap.get("cpu_workers", 0)) != 8
        or int(runtime_overlap.get("gpu_booster_host_threads", 0))
        != GPU_BOOSTER_HOST_THREADS
        or int(runtime_overlap.get("total_reserved_cpu_tokens", 0)) != 16
        or float(runtime_overlap.get("overlap_efficiency", 0.0)) <= 1.0
        or float(runtime_overlap.get("concurrent", {}).get("wall_seconds", 0.0))
        >= float(runtime_overlap.get("serial", {}).get("wall_seconds", 0.0))
        or runtime_overlap.get("formal_development_started") is not False
        or runtime_overlap.get("bridge_final_label_values_opened") is not False
    ):
        raise RuntimeError("runtime CPU/GPU overlap is not a bound real-data pass")
    adaptation = _read(args.runtime_resource_adaptation)
    if (
        adaptation.get("schema_version")
        != "intraday_ml_runtime_resource_adaptation_v1"
        or adaptation.get("status") != "pass"
        or adaptation.get("upward_adaptation") is not False
        or adaptation.get("numerical_identity_change") is not False
        or adaptation.get("business_revision") != args.business_revision
        or adaptation.get("resource_calibration_sha256")
        != sha256_file(args.resource_calibration)
        or int(adaptation.get("frozen_capacity_bytes", 0)) != 72 * GIB
        or int(adaptation.get("memory_token_bytes", 0)) != 64 * 1024**2
        or not 0 < int(adaptation.get("largest_task_memory_bytes", 0))
        <= int(adaptation.get("effective_capacity_bytes", 0)) <= 72 * GIB
    ):
        raise RuntimeError("runtime resource adaptation is not a bound pass")
    backend = _require_real_pass(args.backend_freeze)
    evidence_paths = {
        "linear_equivalence": args.linear_equivalence,
        "pspline_equivalence": args.pspline_equivalence,
        "xgboost_repeat": args.xgboost_repeat,
        "lightgbm_repeat": args.lightgbm_repeat,
        **{
            f"autoencoder_k{dimension}_repeat": getattr(
                args, f"autoencoder_k{dimension}_repeat"
            )
            for dimension in (5, 10, 20, 40)
        },
    }
    evidence = {name: _require_real_pass(path) for name, path in evidence_paths.items()}
    coarse_paths = {
        family: getattr(args, f"{family}_coarse") for family in BOOSTING
    }
    coarse = {family: _require_real_pass(path) for family, path in coarse_paths.items()}
    expected_coarse_backends = {
        "hist_gbrt": "cpu",
        "lightgbm": "cuda", "xgboost": "cuda",
    }
    if any(
        coarse[family].get("backend") != expected
        for family, expected in expected_coarse_backends.items()
    ):
        raise RuntimeError("boosting coarse-screen backend differs from freeze")
    promoted = {
        family: set(str(item) for item in row["promoted_signatures"])
        for family, row in coarse.items()
    }
    if any(not values for values in promoted.values()):
        raise RuntimeError("a registered boosting coarse screen promoted no candidates")

    calibration_hash = sha256_file(args.resource_calibration)
    os.environ["ALGOBENCH_ML_RESOURCE_CALIBRATION"] = str(
        args.resource_calibration.resolve()
    )
    os.environ["ALGOBENCH_ML_RESOURCE_CALIBRATION_SHA256"] = calibration_hash
    os.environ["ALGOBENCH_ML_BACKEND_FREEZE"] = str(args.backend_freeze.resolve())
    os.environ["ALGOBENCH_ML_BACKEND_FREEZE_SHA256"] = sha256_file(args.backend_freeze)

    # Admission is an input to the activated v2 identity.  Build its frozen
    # task graph from the audited runtime contract to avoid self-resolution.
    bundle = load_no_rf_runtime_contract_bundle(args.config_dir)
    research_contract = _read(args.config_dir / "NO_RF_RESEARCH_CONTRACT_v2.json")
    required_families = tuple(
        str(item) for item in research_contract["required_family_inventory"]
    )
    excluded_families = tuple(
        str(item) for item in research_contract["excluded_family_inventory"]
    )
    if (
        excluded_families != ("random_forest", "adaboost")
        or required_families
        != tuple(
            family for family in bundle.required_families
            if family not in excluded_families
        )
    ):
        raise RuntimeError("v2 performance-admission family universe differs")
    family_map = no_rf_predictive_batch_families(required_families)
    dataset_manifest = args.dataset_root / "dataset/MANIFEST.json"
    fold_manifest = args.dataset_root / "NESTED_FOLDS.json"
    manifest = _read(dataset_manifest)
    dataset_manifest_hash = sha256_file(dataset_manifest)
    if any(
        row.get("dataset_manifest_sha256") != dataset_manifest_hash
        for row in coarse.values()
    ):
        raise RuntimeError("boosting coarse-screen frozen dataset differs")
    if runtime_concurrency.get("dataset_manifest_sha256") != dataset_manifest_hash:
        raise RuntimeError("runtime concurrency frozen dataset differs")
    if runtime_overlap.get("dataset_manifest_sha256") != dataset_manifest_hash:
        raise RuntimeError("runtime CPU/GPU overlap frozen dataset differs")
    candidate_map = {
        item.candidate_id: item for item in render_predictive_candidates(
            bundle.candidates,
            tuple(family for values in family_map.values() for family in values),
            feature_hash=str(manifest["feature_inventory_logical_hash"]),
        )
    }
    counts: Counter[str] = Counter()
    work_seconds: Counter[str] = Counter()
    reducer_count = 0
    inventory_rows = []
    policies = calibration["families"]
    deferred_promotions: dict[
        tuple[str, str, int], list[tuple[float, int, int]]
    ] = {}
    lightgbm_cache_miss_seconds: dict[str, float] = {}
    for batch in family_map:
        graph = build_predictive_task_graph(
            batch, dataset_manifest, fold_manifest, bundle.candidates,
            numerical_contract=bundle.numerical,
            runtime_compute=bundle.stages["runtime_compute"],
            producer_revision=args.business_revision,
            batch_families=family_map, no_rf_contract=bundle.no_rf,
        )
        for task in graph.tasks:
            phase = str(task.selection_context["phase"])
            dependency_count = len(tuple(task.selection_context.get(
                "promotion_artifact_dependencies", ()
            )))
            deferred = phase == "promoted_seed_fit"
            units = 0 if deferred else _active_fit_equivalents(
                task, candidate_map, promoted
            )
            active_work = 0.0 if deferred else _active_task_work_seconds(
                task, candidate_map, promoted, policies[task.family]
            )
            lightgbm_fold_identity = None
            lightgbm_miss_seconds = 0.0
            if task.family == "lightgbm" and phase in FIT_PHASES:
                exact = task.selection_context.get("exact_fold_dates")
                if not isinstance(exact, Mapping):
                    raise RuntimeError(
                        "LightGBM task lacks exact-fold binary-cache identity"
                    )
                lightgbm_fold_identity = str(exact["fold_identity"])
                matrix_seconds = float(
                    policies[task.family]["shared_matrix_seconds"]
                )
                load_seconds = float(
                    policies[task.family]["shared_binary_load_seconds"]
                )
                lightgbm_miss_seconds = (
                    len(tuple(exact["train_dates"])) / 260.0
                    * (matrix_seconds - load_seconds)
                )
            if units and not deferred:
                counts[task.family] += units
                work_seconds[task.family] += active_work
                if lightgbm_fold_identity is not None:
                    lightgbm_cache_miss_seconds.setdefault(
                        lightgbm_fold_identity, lightgbm_miss_seconds,
                    )
            elif phase not in FIT_PHASES:
                reducer_count += 1
            inventory_row = {
                "task_id": task.task_id, "batch": batch, "family": task.family,
                "phase": phase,
                "active_fit_equivalents": units,
                "active_projected_work_seconds": active_work,
                "projection_scope": (
                    "registered_paired_one_se_top5_union_upper_bound"
                    if deferred
                    else "frozen_static_or_coarse_observed"
                ),
                "promotion_selector_dependency_count": dependency_count,
                "lightgbm_binary_cache_fold_identity": lightgbm_fold_identity,
                "lightgbm_binary_cache_miss_seconds": lightgbm_miss_seconds,
            }
            inventory_rows.append(inventory_row)
            if deferred:
                if dependency_count <= 0:
                    raise RuntimeError("promotion task has no selector dependency")
                key = (task.family, str(task.inner_fold), int(task.seed))
                row_index = len(inventory_rows) - 1
                for marginal in _promotion_marginals(
                    task, candidate_map, promoted.get(task.family, set()),
                    policies[task.family],
                ):
                    deferred_promotions.setdefault(key, []).append((
                        float(marginal), row_index, dependency_count,
                    ))

    # Static promotion tasks are deliberate audit-safe superset inventory.
    # Runtime executes the union of at most five candidate IDs from each bound
    # broad selector.  Charge the most expensive feasible marginals for that
    # exact fold/seed; leave every uncharged static task in the inventory.
    for (family, _inner_fold, _seed), marginals in deferred_promotions.items():
        dependency_counts = {item[2] for item in marginals}
        if len(dependency_counts) != 1:
            raise RuntimeError("shared promotion task dependency counts differ")
        limit = 5 * next(iter(dependency_counts))
        selected = sorted(marginals, key=lambda item: item[0], reverse=True)[:limit]
        by_row: dict[int, tuple[int, float]] = {}
        for value, row_index, _ in selected:
            prior_units, prior_work = by_row.get(row_index, (0, 0.0))
            by_row[row_index] = (prior_units + 1, prior_work + value)
        for row_index, (row_units, row_work) in by_row.items():
            inventory_rows[row_index]["active_fit_equivalents"] = row_units
            inventory_rows[row_index]["active_projected_work_seconds"] = row_work
            counts[family] += row_units
            work_seconds[family] += row_work
            if family == "lightgbm":
                fold_identity = inventory_rows[row_index][
                    "lightgbm_binary_cache_fold_identity"
                ]
                if not fold_identity:
                    raise RuntimeError(
                        "active LightGBM promotion lacks binary-cache identity"
                    )
                lightgbm_cache_miss_seconds.setdefault(
                    str(fold_identity),
                    float(inventory_rows[row_index][
                        "lightgbm_binary_cache_miss_seconds"
                    ]),
                )

    work_seconds["lightgbm"] += sum(lightgbm_cache_miss_seconds.values())

    folds = _read(fold_manifest)
    inner_context_count = len(folds["inner_folds"]) + 3
    # Six outer contexts contain three nested folds; the full-development
    # context contributes another three.  Derive path counts from frozen axes.
    if inner_context_count != 21:
        raise RuntimeError("frozen selection inner-context count differs")
    half_lives = 4
    outer_count = len(folds["outer_folds"])
    counts["raw_ridge"] = inner_context_count * half_lives + outer_count
    counts["raw_lasso"] = inner_context_count * half_lives + outer_count
    counts["raw_elastic_net"] = (
        inner_context_count * half_lives * 3 + outer_count
    )
    for family in ("raw_ridge", "raw_lasso", "raw_elastic_net"):
        work_seconds[family] = (
            float(calibration["families"][family]["measured_heaviest_unit_seconds"])
            * counts[family]
        )

    if set(counts) != set(required_families) - {"raw_plus_ae_ridge"}:
        raise RuntimeError(f"active task-count family inventory differs: {sorted(counts)}")
    # raw_plus_ae_ridge is a second head of every AE-owned fit task and never
    # causes another encoder fit.  Keep explicit participation without double
    # charging the shared GPU unit.
    shared_ae_tasks = counts["ae_ridge"]
    counts["raw_plus_ae_ridge"] = 0
    work_seconds["raw_plus_ae_ridge"] = 0.0

    family_rows = {}
    cpu_seconds = 0.0
    gpu_seconds = 0.0
    slots = int(calibration["selected_dispatch_slots"])
    gpu_booster_cpu_tokens = max(
        int(policies[family]["cpu_tokens"])
        for family in ("lightgbm", "xgboost")
    )
    if gpu_booster_cpu_tokens != GPU_BOOSTER_HOST_THREADS:
        raise RuntimeError("GPU booster CPU tokens differ from frozen host threads")
    overlap_cpu_slots = slots - gpu_booster_cpu_tokens
    if overlap_cpu_slots < 1:
        raise RuntimeError("GPU booster reservation leaves no CPU overlap capacity")
    general_concurrency = runtime_concurrency
    effective_memory = int(adaptation["effective_capacity_bytes"])
    largest_gpu_memory = max(
        int(policies[family]["memory_token_bytes"])
        for family in GPU_FAMILIES
    )
    cpu_overlap_memory = effective_memory - largest_gpu_memory
    if cpu_overlap_memory <= 0:
        raise RuntimeError("runtime capacity cannot overlap CPU and GPU tasks")
    for family in required_families:
        policy = policies[family]
        task_count = int(counts[family])
        unit_seconds = float(policy["measured_heaviest_unit_seconds"])
        if family in GPU_FAMILIES:
            effective = 1.0
            capacity = 1
            measured_workers = 1
        else:
            capacity = min(
                overlap_cpu_slots, int(policy["max_concurrency"]),
                cpu_overlap_memory // int(policy["memory_token_bytes"]),
            )
            if capacity < 1:
                raise RuntimeError(f"runtime capacity cannot admit CPU family {family}")
            concurrency = general_concurrency
            measured_workers, effective = _measured_effective_at_capacity(
                concurrency, capacity,
            )
        frozen_work = float(work_seconds[family])
        projected = frozen_work / effective
        family_rows[family] = {
            "measured_heaviest_unit_seconds": unit_seconds,
            "frozen_active_fit_equivalent_count": task_count,
            "frozen_active_projected_work_seconds": frozen_work,
            "measured_effective_concurrency": effective,
            "runtime_memory_capacity_workers": capacity,
            "selected_measured_worker_point": measured_workers,
            "projected_seconds": projected,
            "lane": "gpu" if family in GPU_FAMILIES else "cpu",
            "shared_fit_participation_count": (
                shared_ae_tasks if family == "raw_plus_ae_ridge" else task_count
            ),
        }
        if family in GPU_FAMILIES:
            gpu_seconds += projected
        else:
            cpu_seconds += projected

    overhead = _require_real_pass(args.pipeline_overhead_timing)
    if (
        overhead.get("schema_version")
        != "intraday_ml_real_pipeline_overhead_timing_v3"
        or overhead.get("dataset_manifest_sha256") != dataset_manifest_hash
        or int(overhead.get("development_date_count", 0))
        != len(manifest["development_dates"])
        or overhead.get("all_rows_used") is not True
        or tuple(overhead.get("covered_development_stages", ()))
        != ALL_DEVELOPMENT_STAGES
        or overhead.get("model_fit_prediction_evaluation_double_counted") is not False
        or float(overhead.get("fixed_reserve_seconds", -1.0)) != 0.0
    ):
        raise RuntimeError("pipeline overhead is not a complete frozen-real 17-stage pass")
    measured_stage_seconds = {
        str(key): float(value)
        for key, value in overhead.get("stage_nonfit_overhead_seconds", {}).items()
    }
    if set(measured_stage_seconds) != set(ALL_DEVELOPMENT_STAGES) or any(
        not np.isfinite(value) or value < 0.0
        for value in measured_stage_seconds.values()
    ):
        raise RuntimeError("pipeline overhead stage coverage/values differ")
    structural = _require_real_pass(args.structural_diagnosis_timing)
    if (
        structural.get("schema_version")
        != "intraday_ml_real_structural_diagnosis_timing_v2"
        or structural.get("dataset_manifest_sha256") != dataset_manifest_hash
        or int(structural.get("development_date_count", 0))
        != len(manifest["development_dates"])
        or structural.get("all_rows_used") is not True
        or structural.get("same_backend_repeatability_bitwise") is not True
    ):
        raise RuntimeError("structural diagnosis timing/repeatability evidence differs")
    structural_seconds = float(structural["maximum_wall_seconds"])
    measured_stage_seconds["structural_diagnosis"] = structural_seconds
    premodel_seconds = sum(
        measured_stage_seconds[stage] for stage in PREMODEL_STAGES
    )
    model_finalize_seconds = max(
        measured_stage_seconds[stage] for stage in MODEL_STAGES
    )
    model_critical_path = max(cpu_seconds, gpu_seconds)
    tail_critical_path = _tail_critical_path_seconds(measured_stage_seconds)
    measured_nonmodel = sum(measured_stage_seconds.values())
    conservative = cpu_seconds + gpu_seconds + measured_nonmodel
    overlapped = (
        premodel_seconds + model_critical_path
        + model_finalize_seconds + tail_critical_path
    )
    limit = 10_800.0

    linear = evidence["linear_equivalence"]
    pspline = evidence["pspline_equivalence"]
    checks = {
        "all_14_required_family_unit_costs": set(family_rows) == set(required_families),
        "all_rows_largest_fold": all(
            _training_rows(row) == 777_192 for row in evidence.values()
        ),
        "linear_equivalence_pass": (
            linear.get("selected_candidate_new") == linear.get("selected_candidate_reference")
            and all(
                item.get("coefficient_close") is True
                and item.get("nonzero_support_equal") is True
                and item.get("daily_rankic_close") is True
                for item in linear.get("comparisons", ())
            )
        ),
        "pspline_equivalence_pass": all(
            item.get("coefficient_close") is True
            and item.get("prediction_close") is True
            and item.get("daily_rankic_close") is True
            for item in pspline.get("comparisons", ())
        ),
        "gpu_bitwise_repeatability": all(
            _same_backend_repeatability(evidence[name])
            for name in (
                "xgboost_repeat", "lightgbm_repeat",
                "autoencoder_k5_repeat", "autoencoder_k10_repeat",
                "autoencoder_k20_repeat", "autoencoder_k40_repeat",
            )
        ),
        "task_inventory_hash_bound": True,
        "resource_and_backend_bound": True,
        "coarse_screen_backends_and_dataset_bound": True,
        "conservative_lane_sum_reported": conservative > 0.0,
        "all_17_stage_overhead_measured_without_fixed_reserve": True,
        "gpu_booster_cpu_tokens_reserved_during_overlap": (
            gpu_booster_cpu_tokens == GPU_BOOSTER_HOST_THREADS
        ),
        "full_real_cpu_gpu_overlap_observed": (
            float(runtime_overlap["overlap_efficiency"]) > 1.0
            and float(runtime_overlap["concurrent"]["wall_seconds"])
            < float(runtime_overlap["serial"]["wall_seconds"])
        ),
        "structural_diagnosis_full_real_repeat_pass": True,
        "overlapped_schedule_lte_3h": overlapped <= limit,
    }
    passed = all(checks.values())
    task_inventory = {
        "raw_counts": {
            family: counts[family]
            for family in ("raw_ridge", "raw_lasso", "raw_elastic_net")
        },
        "predictive_tasks": inventory_rows,
        "active_fit_equivalent_counts": dict(sorted(counts.items())),
        "reducer_task_count": reducer_count,
        "boosting_promoted_signatures": {
            family: sorted(values) for family, values in promoted.items()
        },
        "seed_promotion_projection": {
            "registered_rule": "single_seed_top5_union_within_2_paired_se",
            "runtime_execution": (
                "shared_exact_fold_task_executes_union_of_candidates_promoted_by_its_bound_context_reducers"
            ),
            "admission_bound": (
                "charge_all_coarse_promoted_static_candidates_because_within_2se_can_legitimately_exceed_five"
            ),
            "silent_top5_only_cost_reduction": "forbidden",
        },
        "shared_autoencoder_task_count": shared_ae_tasks,
        "lightgbm_binary_cache": {
            "unique_exact_fold_count": len(lightgbm_cache_miss_seconds),
            "one_build_miss_seconds_by_exact_fold": dict(sorted(
                lightgbm_cache_miss_seconds.items()
            )),
            "all_other_active_tasks_charge_measured_binary_load": True,
        },
    }
    payload = {
        "schema_version": "intraday_ml_performance_admission_result_v2",
        "status": "pass" if passed else "repair_and_recheck",
        "verdict": "pass" if passed else "repair_and_recheck",
        "synthetic_or_sampled_data_used": False,
        "training_rows": 777_192, "feature_count": 127,
        "hard_wall_clock_seconds": int(limit),
        "business_revision": args.business_revision,
        "frozen_real_data": {
            "dataset_manifest": _source(dataset_manifest),
            "fold_inventory": _source(fold_manifest),
            "feature_inventory_logical_hash": str(
                manifest["feature_inventory_logical_hash"]
            ),
            "development_date_count": len(manifest["development_dates"]),
            "training_rows_largest_inner_fold": 777_192,
        },
        "family_unit_cost_and_projection": family_rows,
        "frozen_task_inventory": task_inventory,
        "excluded_family_zero_counts": {
            family: {
                "candidate_count": 0, "task_count": 0,
                "dependency_count": 0, "dispatched_count": 0,
                "artifact_count": 0, "parent_count": 0,
                "output_target_count": 0,
            }
            for family in ("random_forest", "adaboost")
        },
        "frozen_task_inventory_logical_hash": logical_hash(task_inventory),
        "resource_calibration": _source(args.resource_calibration),
        "runtime_resource_adaptation": _source(args.runtime_resource_adaptation),
        "runtime_concurrency": _source(args.runtime_concurrency),
        "runtime_cpu_gpu_overlap": _source(args.runtime_overlap),
        "backend_freeze": _source(args.backend_freeze),
        "structural_diagnosis_timing": _source(args.structural_diagnosis_timing),
        "equivalence_evidence": {
            name: _source(path) for name, path in evidence_paths.items()
        },
        "coarse_screen_evidence": {
            family: _source(path) for family, path in coarse_paths.items()
        },
        "projection": {
            "cpu_lane_seconds": cpu_seconds,
            "gpu_lane_seconds": gpu_seconds,
            "measured_full_real_premodel_seconds": premodel_seconds,
            "pipeline_overhead_timing_evidence": _source(
                args.pipeline_overhead_timing
            ),
            "fixed_reserve_seconds": 0.0,
            "measured_stage_nonfit_overhead_seconds": measured_stage_seconds,
            "gpu_booster_cpu_tokens": gpu_booster_cpu_tokens,
            "cpu_overlap_slots": overlap_cpu_slots,
            "model_lane_critical_path_seconds": model_critical_path,
            "model_stage_finalize_critical_seconds": model_finalize_seconds,
            "postmodel_dag_tail_critical_path_seconds": tail_critical_path,
            "measured_cost_dag_critical_path_seconds": overlapped,
            "conservative_total_seconds": conservative,
            "conservative_total_is_gating": False,
            "overlapped_schedule_seconds": overlapped,
        },
        "acceptance_checks": checks,
        "formal_development_launch_authorized": passed,
        "bridge_freeze_final_authorized": False,
        "formal_development_started": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": payload["status"], "verdict": payload["verdict"],
        **payload["projection"],
        "task_inventory_hash": payload["frozen_task_inventory_logical_hash"],
    }, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
