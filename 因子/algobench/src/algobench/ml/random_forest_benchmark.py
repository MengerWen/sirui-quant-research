"""Truthful RandomForest equivalence, scaling, comparison, and cost harness.

The module is intentionally family-local and is invoked with ``python -m``.
It does not connect to the shared production CLI.  Non-500-tree runs are
accepted only as explicitly labelled representative tests and can never set a
production-eligible verdict.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import time
from typing import Any, Mapping, Sequence

import numpy as np
import yaml

from .artifacts import sha256_file
from .contracts import ContractError
from .model_adapters import PredictiveCandidate
from .random_forest_tasks import (
    RF_CANDIDATE_WORKER_LADDER,
    RF_N_ESTIMATORS,
    RF_PRODUCTION_N_JOBS,
    RF_SEEDS,
    RF_TREE_N_JOBS_RESEARCH_LADDER,
    frozen_random_forest_candidates,
)
from .tree_models import fit_random_forest
from .weights import date_balanced_decay_weights


RF_ARTIFACT_FILENAMES = (
    "RF_EXACT_EQUIVALENCE.json",
    "RF_PARALLEL_SCALING.json",
    "RF_COMPARISON.json",
    "RF_COST_FLOOR.json",
)


def _array_sha256(values: np.ndarray) -> str:
    array = np.ascontiguousarray(np.asarray(values))
    return hashlib.sha256(array.tobytes()).hexdigest()


def _tree_structure_sha256(model: Any) -> str:
    digest = hashlib.sha256()
    for estimator in model.estimators_:
        tree = estimator.tree_
        for values, dtype in (
            (tree.children_left, "<i8"),
            (tree.children_right, "<i8"),
            (tree.feature, "<i8"),
            (tree.threshold, "<f8"),
            (tree.value, "<f8"),
            (tree.n_node_samples, "<i8"),
            (tree.weighted_n_node_samples, "<f8"),
        ):
            digest.update(np.asarray(values, dtype=dtype).tobytes())
    return digest.hexdigest()


def _tree_structures_exact(left: Any, right: Any) -> bool:
    if len(left.estimators_) != len(right.estimators_):
        return False
    attributes = (
        "children_left", "children_right", "feature", "threshold", "value",
        "n_node_samples", "weighted_n_node_samples",
    )
    return all(
        all(
            np.array_equal(getattr(lest.tree_, attribute), getattr(rest.tree_, attribute))
            for attribute in attributes
        )
        for lest, rest in zip(left.estimators_, right.estimators_, strict=True)
    )


def serial_forest_prediction(model: Any, x: np.ndarray) -> np.ndarray:
    """Research-only fixed estimator-order prediction; never changes production."""

    features = np.asarray(x, dtype=np.float64)
    if features.ndim != 2 or not np.isfinite(features).all():
        raise ContractError("RF serial prediction input must be a finite matrix")
    total = np.zeros(features.shape[0], dtype=np.float64)
    for estimator in model.estimators_:
        np.add(total, np.asarray(estimator.predict(features), dtype=np.float64), out=total)
    total /= len(model.estimators_)
    return total


def evaluate_equivalence_case(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    base_config: Mapping[str, Any],
    seed: int,
    tree_n_jobs: Sequence[int] = RF_TREE_N_JOBS_RESEARCH_LADDER,
    n_estimators: int = RF_N_ESTIMATORS,
    representative_test: bool = False,
) -> dict[str, Any]:
    """Compare tree identity, prediction reduction, and OOB deferral."""

    tree_n_jobs = tuple(int(item) for item in tree_n_jobs)
    if not tree_n_jobs or tree_n_jobs[0] != 1 or len(set(tree_n_jobs)) != len(tree_n_jobs):
        raise ContractError("RF tree n_jobs ladder must be unique and start with 1")
    if any(item not in RF_TREE_N_JOBS_RESEARCH_LADDER for item in tree_n_jobs):
        raise ContractError("RF tree n_jobs case is outside 1/2/4/8")
    if n_estimators != RF_N_ESTIMATORS and not representative_test:
        raise ContractError("reduced-tree RF equivalence run must be labelled representative")
    if n_estimators <= 0:
        raise ContractError("RF equivalence tree count must be positive")
    if seed not in RF_SEEDS:
        raise ContractError("RF equivalence seed is outside the frozen seed inventory")
    required = {"id", "max_depth", "min_weight_fraction_leaf", "max_features"}
    if set(base_config) != required:
        raise ContractError("RF equivalence base config schema differs")

    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    models: dict[int, Any] = {}
    predictions: dict[int, np.ndarray] = {}
    serial_predictions: dict[int, np.ndarray] = {}
    fit_seconds: dict[str, float] = {}
    for jobs in tree_n_jobs:
        started = time.perf_counter()
        model = fit_random_forest(
            features, target, weight,
            max_depth=base_config["max_depth"],
            min_weight_fraction_leaf=float(base_config["min_weight_fraction_leaf"]),
            max_features=base_config["max_features"], seed32=seed,
            n_estimators=n_estimators, compute_oob_diagnostic=False, n_jobs=jobs,
        )
        fit_seconds[str(jobs)] = time.perf_counter() - started
        models[jobs] = model
        predictions[jobs] = np.asarray(model.predict(features), dtype=np.float64)
        serial_predictions[jobs] = serial_forest_prediction(model, features)

    reference = models[1]
    reference_prediction = predictions[1]
    with_oob = fit_random_forest(
        features, target, weight,
        max_depth=base_config["max_depth"],
        min_weight_fraction_leaf=float(base_config["min_weight_fraction_leaf"]),
        max_features=base_config["max_features"], seed32=seed,
        n_estimators=n_estimators, compute_oob_diagnostic=True, n_jobs=1,
    )
    structure_exact = {
        str(jobs): _tree_structures_exact(reference, models[jobs])
        for jobs in tree_n_jobs
    }
    serial_exact = {
        str(jobs): bool(np.array_equal(predictions[jobs], serial_predictions[jobs]))
        for jobs in tree_n_jobs
    }
    deltas = {
        str(jobs): float(np.max(np.abs(predictions[jobs] - reference_prediction)))
        for jobs in tree_n_jobs
    }
    oob_tree_exact = _tree_structures_exact(reference, with_oob)
    oob_prediction = np.asarray(with_oob.predict(features), dtype=np.float64)
    oob_prediction_exact = bool(np.array_equal(reference_prediction, oob_prediction))
    production_eligible = bool(
        not representative_test
        and n_estimators == RF_N_ESTIMATORS
        and all(structure_exact.values())
        and oob_tree_exact
        and oob_prediction_exact
    )
    return {
        "schema_version": "intraday_ml_rf_equivalence_case_v1",
        "base_id": str(base_config["id"]),
        "base_config": dict(base_config),
        "seed": seed,
        "n_estimators": n_estimators,
        "tree_n_jobs": list(tree_n_jobs),
        "representative_test": representative_test,
        "production_eligible": production_eligible,
        "production_n_jobs_unchanged": RF_PRODUCTION_N_JOBS,
        "tree_structure_sha256": {
            str(jobs): _tree_structure_sha256(models[jobs]) for jobs in tree_n_jobs
        },
        "tree_structures_exact_by_n_jobs": structure_exact,
        "tree_structures_exact": all(structure_exact.values()),
        "prediction_sha256": {
            str(jobs): _array_sha256(predictions[jobs]) for jobs in tree_n_jobs
        },
        "serial_prediction_sha256": {
            str(jobs): _array_sha256(serial_predictions[jobs]) for jobs in tree_n_jobs
        },
        "serial_prediction_exact_by_n_jobs": serial_exact,
        "max_abs_parallel_prediction_delta": deltas,
        "fit_wall_seconds": fit_seconds,
        "oob_deferral_tree_structures_exact": oob_tree_exact,
        "oob_deferral_prediction_exact": oob_prediction_exact,
        "oob_prediction_finite_fraction": float(np.isfinite(with_oob.oob_prediction_).mean()),
        "research_variants_adopted": [],
    }


def _tree_prefix_exact(source: Any, target: Any, target_depth: int) -> bool:
    source_tree, target_tree = source.tree_, target.tree_

    def visit(source_node: int, target_node: int, depth: int) -> bool:
        if not (
            np.array_equal(source_tree.value[source_node], target_tree.value[target_node])
            and source_tree.n_node_samples[source_node] == target_tree.n_node_samples[target_node]
            and source_tree.weighted_n_node_samples[source_node]
            == target_tree.weighted_n_node_samples[target_node]
        ):
            return False
        target_left = int(target_tree.children_left[target_node])
        source_left = int(source_tree.children_left[source_node])
        if target_left == -1:
            return depth == target_depth or source_left == -1
        if source_left == -1 or not (
            source_tree.feature[source_node] == target_tree.feature[target_node]
            and source_tree.threshold[source_node] == target_tree.threshold[target_node]
        ):
            return False
        return visit(source_left, target_left, depth + 1) and visit(
            int(source_tree.children_right[source_node]),
            int(target_tree.children_right[target_node]),
            depth + 1,
        )

    return visit(0, 0, 0)


def compare_depth_prefix_models(
    source_model: Any, target_model: Any, *, source_depth: int | None, target_depth: int,
) -> dict[str, Any]:
    if len(source_model.estimators_) != len(target_model.estimators_):
        exact = False
        mismatches = max(len(source_model.estimators_), len(target_model.estimators_))
    else:
        comparisons = [
            _tree_prefix_exact(source, target, target_depth)
            for source, target in zip(
                source_model.estimators_, target_model.estimators_, strict=True,
            )
        ]
        exact = all(comparisons)
        mismatches = comparisons.count(False)
    return {
        "source_depth": source_depth,
        "target_depth": target_depth,
        "prefix_exact": exact,
        "mismatched_tree_count": mismatches,
    }


def depth_reuse_verdict(comparisons: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Never adopt depth reuse; fail closed to prohibited on one mismatch."""

    if not comparisons:
        return {"status": "not_evaluated", "adopted": False, "reason": "no_comparisons"}
    if any(item.get("prefix_exact") is not True for item in comparisons):
        return {
            "status": "prohibited",
            "adopted": False,
            "reason": "at_least_one_real_or_representative_prefix_comparison_failed",
        }
    return {
        "status": "research_only_not_adopted",
        "adopted": False,
        "reason": "passing_prefix_checks_are_insufficient_to_change_the_research_contract",
    }


def build_candidate_scaling_cases(
    candidates: Sequence[PredictiveCandidate],
) -> tuple[dict[str, Any], ...]:
    candidates = tuple(candidates)
    if len(candidates) != 72 or len({item.base_id for item in candidates}) != 18:
        raise ContractError("RF scaling inventory must contain all 72 frozen candidates")
    return tuple({
        "candidate_id": item.candidate_id,
        "candidate_order": item.order,
        "base_id": item.base_id,
        "half_life_H": item.half_life,
        "base_config": {"id": item.base_id, **dict(item.hyperparameters)},
        "seed": RF_SEEDS[0],
        "n_estimators": RF_N_ESTIMATORS,
        "n_jobs": RF_PRODUCTION_N_JOBS,
        "compute_oob_diagnostic": False,
    } for item in candidates)


def _load_context(path: str | Path) -> tuple[np.ndarray, np.ndarray, tuple[date, ...]]:
    with np.load(Path(path), allow_pickle=False) as arrays:
        x = np.asarray(arrays["x"], dtype=np.float64)
        y = np.asarray(arrays["y"], dtype=np.float64)
        row_dates = tuple(date.fromisoformat(str(item)) for item in arrays["row_dates"])
    if x.ndim != 2 or y.shape != (len(x),) or len(row_dates) != len(x):
        raise ContractError("RF benchmark context arrays are unaligned")
    return x, y, row_dates


def _scaling_worker(payload: tuple[str, Mapping[str, Any]]) -> dict[str, Any]:
    context_path, case = payload
    x, y, row_dates = _load_context(context_path)
    weights = date_balanced_decay_weights(
        row_dates, np.ones(len(row_dates), dtype=bool),
        half_life=int(case["half_life_H"]),
    ).values
    started_wall, started_cpu = time.perf_counter(), time.process_time()
    model = fit_random_forest(
        x, y, weights,
        max_depth=case["base_config"]["max_depth"],
        min_weight_fraction_leaf=float(case["base_config"]["min_weight_fraction_leaf"]),
        max_features=case["base_config"]["max_features"],
        seed32=int(case["seed"]), n_estimators=int(case["n_estimators"]),
        compute_oob_diagnostic=False, n_jobs=int(case["n_jobs"]),
    )
    prediction = np.asarray(model.predict(x[: min(4096, len(x))]), dtype=np.float64)
    return {
        "candidate_id": case["candidate_id"],
        "candidate_order": case["candidate_order"],
        "wall_seconds": time.perf_counter() - started_wall,
        "cpu_seconds": time.process_time() - started_cpu,
        "prediction_sha256": _array_sha256(prediction),
        "tree_structure_sha256": _tree_structure_sha256(model),
    }


def _write_new_json(path: Path, payload: Mapping[str, Any]) -> None:
    if path.exists():
        raise ContractError(f"immutable RF benchmark artifact already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(payload, sort_keys=True, indent=2, default=str) + "\n", encoding="utf-8",
    )
    os.replace(temporary, path)


def run_parallel_scaling(
    context_npz: Path,
    candidates: Sequence[PredictiveCandidate],
    *,
    candidate_workers: Sequence[int],
) -> dict[str, Any]:
    cases = build_candidate_scaling_cases(candidates)
    worker_ladder = tuple(int(item) for item in candidate_workers)
    if worker_ladder != tuple(item for item in RF_CANDIDATE_WORKER_LADDER if item in worker_ladder):
        raise ContractError("RF candidate worker ladder must be ordered unique subset of 1/2/4/8/12")
    records: list[dict[str, Any]] = []
    for workers in worker_ladder:
        started = time.perf_counter()
        with ProcessPoolExecutor(max_workers=workers) as executor:
            outcomes = tuple(executor.map(
                _scaling_worker,
                ((str(context_npz), case) for case in cases),
            ))
        ordered = sorted(outcomes, key=lambda item: item["candidate_order"])
        records.append({
            "candidate_workers": workers,
            "wall_seconds": time.perf_counter() - started,
            "candidate_count": len(ordered),
            "completed_candidate_ids": [item["candidate_id"] for item in ordered],
            "sum_candidate_wall_seconds": float(sum(item["wall_seconds"] for item in ordered)),
            "sum_candidate_cpu_seconds": float(sum(item["cpu_seconds"] for item in ordered)),
            "outcomes": ordered,
        })
    return {
        "schema_version": "intraday_ml_rf_parallel_scaling_v1",
        "context_npz": str(context_npz.resolve()),
        "context_npz_sha256": sha256_file(context_npz),
        "candidate_worker_ladder": list(worker_ladder),
        "candidate_count_per_wave": 72,
        "n_estimators": RF_N_ESTIMATORS,
        "production_n_jobs": RF_PRODUCTION_N_JOBS,
        "seed": RF_SEEDS[0],
        "records": records,
        "research_contract_changed": False,
        "restricted_label_roles_opened": [],
    }


def _cost_floor(scaling: Mapping[str, Any]) -> dict[str, Any]:
    serial = next(
        item for item in scaling["records"] if item["candidate_workers"] == 1
    )
    fastest = min(scaling["records"], key=lambda item: item["wall_seconds"])
    return {
        "schema_version": "intraday_ml_rf_cost_floor_v1",
        "basis": "one_complete_18_config_x_4_H_broad_seed_fit_wave",
        "candidate_count": 72,
        "n_estimators_per_candidate": RF_N_ESTIMATORS,
        "tree_fit_count": 72 * RF_N_ESTIMATORS,
        "serial_wave_wall_seconds": serial["wall_seconds"],
        "serial_sum_candidate_wall_seconds": serial["sum_candidate_wall_seconds"],
        "fastest_observed_candidate_workers": fastest["candidate_workers"],
        "fastest_observed_wave_wall_seconds": fastest["wall_seconds"],
        "excludes": [
            "additional_inner_or_outer_contexts",
            "promoted_seed_refits",
            "outer_oof_three_seed_refits",
            "full_development_selection_context",
        ],
        "full_study_floor_requires_integration_task_inventory": True,
        "research_contract_changed": False,
    }


def _fit_depth_models(
    x: np.ndarray, y: np.ndarray, weight: np.ndarray, base_rows: Sequence[Mapping[str, Any]],
) -> dict[int | None, Any]:
    output: dict[int | None, Any] = {}
    for base in base_rows:
        output[base["max_depth"]] = fit_random_forest(
            x, y, weight, max_depth=base["max_depth"],
            min_weight_fraction_leaf=float(base["min_weight_fraction_leaf"]),
            max_features=base["max_features"], seed32=RF_SEEDS[0],
            n_estimators=RF_N_ESTIMATORS, compute_oob_diagnostic=False, n_jobs=1,
        )
    return output


def run_exact_equivalence(
    context_npz: Path,
    candidates: Sequence[PredictiveCandidate],
    *,
    tree_n_jobs: Sequence[int],
) -> dict[str, Any]:
    x, y, row_dates = _load_context(context_npz)
    weights = date_balanced_decay_weights(
        row_dates, np.ones(len(row_dates), dtype=bool), half_life=120,
    ).values
    by_base = {item.base_id: {"id": item.base_id, **dict(item.hyperparameters)} for item in candidates}
    representative_rows = [by_base[item] for item in ("RF01", "RF07", "RF13")]
    cases = [
        evaluate_equivalence_case(
            x, y, weights, base_config=base, seed=RF_SEEDS[0],
            tree_n_jobs=tree_n_jobs, n_estimators=RF_N_ESTIMATORS,
        )
        for base in representative_rows
    ]
    depth_models = _fit_depth_models(x, y, weights, representative_rows)
    depth_comparisons = (
        compare_depth_prefix_models(
            depth_models[None], depth_models[10], source_depth=None, target_depth=10,
        ),
        compare_depth_prefix_models(
            depth_models[None], depth_models[6], source_depth=None, target_depth=6,
        ),
        compare_depth_prefix_models(
            depth_models[10], depth_models[6], source_depth=10, target_depth=6,
        ),
    )
    return {
        "schema_version": "intraday_ml_rf_exact_equivalence_v1",
        "context_npz": str(context_npz.resolve()),
        "context_npz_sha256": sha256_file(context_npz),
        "n_estimators": RF_N_ESTIMATORS,
        "production_n_jobs": RF_PRODUCTION_N_JOBS,
        "tree_n_jobs_research_ladder": list(tree_n_jobs),
        "cases": cases,
        "all_tree_structures_exact": all(item["tree_structures_exact"] for item in cases),
        "all_oob_deferrals_exact": all(
            item["oob_deferral_tree_structures_exact"]
            and item["oob_deferral_prediction_exact"]
            for item in cases
        ),
        "serial_prediction_exact_observations": {
            item["base_id"]: item["serial_prediction_exact_by_n_jobs"] for item in cases
        },
        "parallel_prediction_max_abs_observations": {
            item["base_id"]: item["max_abs_parallel_prediction_delta"] for item in cases
        },
        "depth_reuse_comparisons": list(depth_comparisons),
        "depth_reuse_verdict": depth_reuse_verdict(depth_comparisons),
        "broad_oob_policy": "deferred_not_selection_input",
        "research_variants_adopted": [],
        "research_contract_changed": False,
        "restricted_label_roles_opened": [],
    }


def build_comparison(output_root: Path) -> dict[str, Any]:
    exact_path = output_root / RF_ARTIFACT_FILENAMES[0]
    scaling_path = output_root / RF_ARTIFACT_FILENAMES[1]
    exact = json.loads(exact_path.read_text(encoding="utf-8"))
    scaling = json.loads(scaling_path.read_text(encoding="utf-8"))
    if exact.get("n_estimators") != 500 or scaling.get("candidate_count_per_wave") != 72:
        raise ContractError("RF comparison inputs are not production-scale artifacts")
    fastest = min(scaling["records"], key=lambda item: item["wall_seconds"])
    exact_gate = bool(
        exact["all_tree_structures_exact"] and exact["all_oob_deferrals_exact"]
    )
    return {
        "schema_version": "intraday_ml_rf_comparison_v1",
        "exact_equivalence_sha256": sha256_file(exact_path),
        "parallel_scaling_sha256": sha256_file(scaling_path),
        "exact_equivalence_gate": "pass" if exact_gate else "fail",
        "candidate_process_parallelism": {
            "eligible_for_integration_canary": exact_gate,
            "fastest_observed_workers": fastest["candidate_workers"],
            "production_tree_n_jobs": 1,
        },
        "tree_parallelism": "research_only_not_adopted",
        "unified_serial_prediction": "research_only_not_adopted",
        "parallel_prediction": "research_only_not_adopted",
        "max_depth_reuse": exact["depth_reuse_verdict"],
        "broad_oob": "deferred_with_exact_structure_and_prediction_gate",
        "backend_changed": False,
        "candidate_fold_seed_tree_counts_changed": False,
        "research_contract_changed": False,
        "restricted_label_roles_opened": [],
    }


def build_server_command_plan(
    *, repo_path: str, context_npz: str, output_root: str,
) -> dict[str, Any]:
    python_path = f"{repo_path}/因子/algobench/src"
    common = (
        f"cd {shlex.quote(repo_path)} && "
        f"PYTHONPATH={shlex.quote(python_path)} python -m "
        "algobench.ml.random_forest_benchmark "
        f"--context-npz {shlex.quote(context_npz)} "
        f"--output-root {shlex.quote(output_root)}"
    )
    return {
        "candidate_worker_ladder": list(RF_CANDIDATE_WORKER_LADDER),
        "tree_n_jobs_research_ladder": list(RF_TREE_N_JOBS_RESEARCH_LADDER),
        "artifacts": list(RF_ARTIFACT_FILENAMES),
        "commands": [
            f"{common} --phase exact --tree-n-jobs 1,2,4,8",
            f"{common} --phase scaling --candidate-workers 1,2,4,8,12",
            f"{common} --phase comparison",
        ],
        "server_checkout_modified": False,
        "heavy_task_started": False,
    }


def _parse_ladder(value: str) -> tuple[int, ...]:
    try:
        return tuple(int(item) for item in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("ladder must be comma-separated integers") from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("exact", "scaling", "comparison", "all"), required=True)
    parser.add_argument("--context-npz", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument(
        "--candidate-table", type=Path,
        default=Path(__file__).resolve().parents[3] / "configs/intraday_ml_candidate_tables_v2.yaml",
    )
    parser.add_argument("--candidate-workers", type=_parse_ladder, default=RF_CANDIDATE_WORKER_LADDER)
    parser.add_argument("--tree-n-jobs", type=_parse_ladder, default=RF_TREE_N_JOBS_RESEARCH_LADDER)
    parser.add_argument("--expected-revision")
    args = parser.parse_args(argv)

    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[4], text=True,
    ).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=Path(__file__).resolve().parents[4], text=True,
    ).strip()
    if args.expected_revision is not None and (
        revision != args.expected_revision or status
    ):
        raise ContractError("RF canary checkout differs or is not clean")

    candidate_table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    candidates = frozen_random_forest_candidates(
        candidate_table, feature_hash="benchmark-context-identity",
    )
    args.output_root.mkdir(parents=True, exist_ok=True)
    phases = ("exact", "scaling", "comparison") if args.phase == "all" else (args.phase,)
    for phase in phases:
        if phase == "exact":
            payload = run_exact_equivalence(
                args.context_npz, candidates, tree_n_jobs=args.tree_n_jobs,
            )
            _write_new_json(args.output_root / RF_ARTIFACT_FILENAMES[0], payload)
        elif phase == "scaling":
            payload = run_parallel_scaling(
                args.context_npz, candidates, candidate_workers=args.candidate_workers,
            )
            _write_new_json(args.output_root / RF_ARTIFACT_FILENAMES[1], payload)
            _write_new_json(args.output_root / RF_ARTIFACT_FILENAMES[3], _cost_floor(payload))
        else:
            payload = build_comparison(args.output_root)
            payload = {
                **payload,
                "status": "pass" if payload["exact_equivalence_gate"] == "pass" else "fail",
                "business_run_revision": revision,
                "observational_comparison_only": True,
            }
            _write_new_json(args.output_root / RF_ARTIFACT_FILENAMES[2], payload)
        print(json.dumps({"phase": phase, "status": "complete"}, sort_keys=True))
    if "comparison" in phases:
        comparison_path = args.output_root / RF_ARTIFACT_FILENAMES[2]
        comparison = json.loads(comparison_path.read_text(encoding="utf-8"))
        passed = comparison["status"] == "pass"
        result_path = args.output_root / "RF_CANARY_RESULT.json"
        _write_new_json(result_path, {
            "schema_version": "intraday_ml_rf_canary_result_v1",
            "status": "complete" if passed else "failed",
            "business_run_revision": revision,
            "exact_equivalence_path": str((args.output_root / RF_ARTIFACT_FILENAMES[0]).resolve()),
            "exact_equivalence_sha256": sha256_file(args.output_root / RF_ARTIFACT_FILENAMES[0]),
            "parallel_scaling_path": str((args.output_root / RF_ARTIFACT_FILENAMES[1]).resolve()),
            "parallel_scaling_sha256": sha256_file(args.output_root / RF_ARTIFACT_FILENAMES[1]),
            "comparison_path": str(comparison_path.resolve()),
            "comparison_sha256": sha256_file(comparison_path),
            "restricted_label_roles_opened": [],
            "eligible_as_parent": False,
            "parent_eligibility": "canary_not_parent",
        })
        return 0 if passed else 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
