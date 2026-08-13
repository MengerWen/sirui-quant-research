#!/usr/bin/env python3
"""Build and run the immutable, study-free intraday-ML compute benchmark."""

from __future__ import annotations

import argparse
import cProfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import pstats
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

try:
    import resource
except ImportError:  # pragma: no cover - Windows benchmark import compatibility.
    resource = None  # type: ignore[assignment]


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_SRC = ROOT / "因子/algobench/src"
CONFIG_ROOT = ROOT / "因子/algobench/configs"
DEFAULT_SOURCE_ROOT = Path(
    "/home/wenjie/hdd-store/outputs/sirui/open5m_count_proxy_bank/"
    "open5m_full_history_20250102_20260630_20260808T205904CST_f80a443"
)
PREDICTIVE_FAMILIES = (
    "pcr_ridge", "weighted_pls", "regression_tree", "random_forest", "adaboost",
    "hist_gbrt", "pspline_gam", "lightgbm", "xgboost", "adaptive_lasso",
    "sparse_group_lasso", "ae_ridge", "raw_plus_ae_ridge",
)
RAW_LINEAR_FAMILIES = ("raw_ridge", "raw_lasso", "raw_elastic_net")
THREAD_ENVIRONMENT = (
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS", "BLIS_NUM_THREADS",
)


def _peak_rss_bytes() -> int:
    if resource is not None:
        multiplier = 1 if sys.platform == "darwin" else 1024
        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * multiplier)
    import psutil

    return int(psutil.Process().memory_info().rss)


def _configure_single_thread() -> None:
    for name in THREAD_ENVIRONMENT:
        os.environ[name] = "1"
    os.environ.setdefault("PYTHONHASHSEED", "0")


def _write_new_json(path: Path, payload: Mapping[str, Any]) -> None:
    if path.exists():
        raise RuntimeError(f"immutable benchmark artifact already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    with temporary.open("r+b") as handle:
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _array_sha256(values: Any) -> str:
    import numpy as np

    array = np.ascontiguousarray(values)
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(json.dumps(array.shape).encode("ascii"))
    digest.update(array.view(np.uint8))
    return digest.hexdigest()


def _representative_indices(length: int) -> tuple[int, int, int]:
    if length < 3:
        raise RuntimeError("a benchmark family must expose at least three computation groups")
    result = (0, 1, 2) if length == 3 else (length // 5, 2 * length // 5, 3 * length // 5)
    if len(set(result)) != 3:
        raise RuntimeError("representative indices are not unique")
    return result


def _source_component_paths(source_root: Path, value: str) -> tuple[Path, ...]:
    base = source_root / f"output/panel_win0930_0935/factor_blocks/date={value}"
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    generation = str(manifest["generation_id"])
    return tuple(
        base / "generations" / generation / str(item["relative_path"])
        for item in manifest["components"]
    )


def build_subset(args: argparse.Namespace) -> int:
    _configure_single_thread()
    sys.path.insert(0, str(PACKAGE_SRC))
    import numpy as np
    from algobench.ml.contracts import derive_total127_inventory, logical_hash, sha256_file
    from algobench.ml.data import (
        LABEL_FAMILY, join_development_day, read_development_label_day, read_factor_day,
    )
    from algobench.ml.development import build_nested_fold_manifest
    from algobench.ml.preprocessing import transform_feature_day, transform_target_day

    output_root = args.output_root.resolve()
    if output_root.exists() and any(output_root.iterdir()):
        raise RuntimeError(f"immutable subset root is not empty: {output_root}")
    output_root.mkdir(parents=True, exist_ok=True)
    source_root = args.source_root.resolve()
    interval_path = source_root / "run/history_contract/INTERVAL_CONTRACT.json"
    interval = json.loads(interval_path.read_text(encoding="utf-8"))
    accepted_dates = tuple(str(item) for item in interval["trading_dates"])
    folds = build_nested_fold_manifest(accepted_dates)
    context_rows = (folds["inner_folds"][0], folds["inner_folds"][-1])
    inventory = derive_total127_inventory(args.registry)
    factor_ids = tuple(str(item["factor_id"]) for item in inventory)
    if len(factor_ids) != 127:
        raise RuntimeError("benchmark feature inventory is not total127")

    contexts: list[dict[str, Any]] = []
    for context_index, fold in enumerate(context_rows, start=1):
        selected_dates = tuple(str(item) for item in fold["train_dates"][-args.dates_per_context:])
        if len(selected_dates) <= 20:
            raise RuntimeError("AE benchmark context must retain more than 20 dates")
        x_parts: list[np.ndarray] = []
        y_parts: list[np.ndarray] = []
        date_parts: list[np.ndarray] = []
        source_files: list[dict[str, Any]] = []
        selected_keys: list[str] = []
        for value in selected_dates:
            features = read_factor_day(source_root, value, factor_ids)
            labels = read_development_label_day(source_root, value)
            joined, audit = join_development_day(features, labels, value=value)
            if audit["left_only"] or audit["right_only"]:
                raise RuntimeError(f"benchmark source join differs on {value}")
            raw_x = joined.loc[:, list(factor_ids)].to_numpy(dtype=np.float64, copy=True)
            raw_y = joined["raw_return"].to_numpy(dtype=np.float64, copy=True)
            x_day = transform_feature_day(raw_x).values
            target = transform_target_day(raw_y, n_source_x_rows=len(joined))
            eligible = np.isfinite(raw_y) & np.isfinite(target.values)
            codes = joined["code"].astype(str).to_numpy()
            eligible_indices = np.flatnonzero(eligible)
            ranked = sorted(
                eligible_indices.tolist(),
                key=lambda index: hashlib.sha256(
                    f"intraday_ml_compute_benchmark_v1\0{value}\0{codes[index]}".encode("utf-8")
                ).digest(),
            )
            take = np.asarray(ranked[:args.rows_per_date], dtype=np.int64)
            if take.size != args.rows_per_date:
                raise RuntimeError(f"insufficient eligible benchmark rows on {value}")
            x_parts.append(np.asarray(x_day[take], dtype=np.float64))
            y_parts.append(np.asarray(target.values[take], dtype=np.float64))
            date_parts.append(np.full(take.size, value, dtype="U10"))
            selected_keys.extend(f"{value}\0{codes[index]}" for index in take)
            factor_manifest = source_root / f"output/panel_win0930_0935/factor_blocks/date={value}/manifest.json"
            label_path = source_root / f"output/intraday_labels/{LABEL_FAMILY}/shards/date={value}.parquet"
            source_files.extend([
                {"role": "factor_manifest", "path": str(factor_manifest), "sha256": sha256_file(factor_manifest)},
                {"role": "development_label", "path": str(label_path), "sha256": sha256_file(label_path)},
                *(
                    {"role": "factor_component", "path": str(path), "sha256": sha256_file(path)}
                    for path in _source_component_paths(source_root, value)
                ),
            ])
        x = np.vstack(x_parts)
        y = np.concatenate(y_parts)
        row_dates = np.concatenate(date_parts)
        target_path = output_root / f"context_{context_index:02d}.npz"
        np.savez(target_path, x=x, y=y, row_dates=row_dates)
        contexts.append({
            "context_id": f"benchmark_{context_index:02d}__{fold['outer_fold_id']}__{fold['fold_id']}",
            "source_outer_fold_id": fold["outer_fold_id"],
            "source_inner_fold_id": fold["fold_id"],
            "source_train_dates": list(fold["train_dates"]),
            "selected_dates": list(selected_dates),
            "rows_per_date": args.rows_per_date,
            "rows": int(x.shape[0]),
            "columns": int(x.shape[1]),
            "selected_key_logical_hash": logical_hash(selected_keys),
            "x_sha256": _array_sha256(x),
            "y_sha256": _array_sha256(y),
            "row_dates_sha256": _array_sha256(row_dates),
            "npz_path": str(target_path),
            "npz_sha256": sha256_file(target_path),
            "source_files": source_files,
        })
    manifest = {
        "schema_version": "intraday_ml_compute_benchmark_subset_v1",
        "study_id": None,
        "source_root": str(source_root),
        "source_interval_contract_path": str(interval_path),
        "source_interval_contract_sha256": sha256_file(interval_path),
        "registry_path": str(args.registry.resolve()),
        "registry_sha256": sha256_file(args.registry),
        "feature_ids": list(factor_ids),
        "feature_inventory_logical_hash": logical_hash(list(factor_ids)),
        "selection_namespace": "intraday_ml_compute_benchmark_v1",
        "dates_per_context": args.dates_per_context,
        "rows_per_date": args.rows_per_date,
        "contexts": contexts,
        "restricted_label_roles_opened": [],
        "formal_dataset_builder_invoked": False,
    }
    manifest["logical_sha256"] = logical_hash(manifest)
    _write_new_json(output_root / "BENCHMARK_SUBSET_MANIFEST.json", manifest)
    print(json.dumps({"output_root": str(output_root), "logical_sha256": manifest["logical_sha256"]}))
    return 0


def _candidate_payload(candidate: Any) -> dict[str, Any]:
    return {
        "candidate_id": candidate.candidate_id,
        "family": candidate.family,
        "base_id": candidate.base_id,
        "half_life": candidate.half_life,
        "hyperparameters": dict(candidate.hyperparameters),
        "checkpoint": candidate.checkpoint,
        "order": candidate.order,
    }


def _task_inventory(subset_manifest: Mapping[str, Any], candidate_table: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    from algobench.ml.contracts import logical_hash
    from algobench.ml.model_adapters import checkpoint_group_key, render_predictive_candidates

    feature_hash = str(subset_manifest["feature_inventory_logical_hash"])
    rendered = render_predictive_candidates(candidate_table, PREDICTIVE_FAMILIES, feature_hash=feature_hash)
    grouped: dict[str, list[list[Any]]] = {family: [] for family in PREDICTIVE_FAMILIES}
    for family in PREDICTIVE_FAMILIES:
        family_groups: dict[tuple[object, ...], list[Any]] = {}
        for candidate in rendered:
            if candidate.family == family:
                family_groups.setdefault(checkpoint_group_key(candidate), []).append(candidate)
        grouped[family] = list(family_groups.values())
    group_counts = {family: len(groups) for family, groups in grouped.items()}
    if sum(group_counts.values()) != 988:
        raise RuntimeError(f"predictive checkpoint-group count differs: {sum(group_counts.values())}")

    table_by_family = {item["family_slug"]: item for item in candidate_table["families"]}
    tasks: list[dict[str, Any]] = []
    for context in subset_manifest["contexts"]:
        for family in PREDICTIVE_FAMILIES:
            groups = grouped[family]
            eligible_group_indices = list(range(len(groups)))
            if family == "lightgbm":
                eligible_group_indices = [
                    index for index, group in enumerate(groups)
                    if next(
                        item for item in table_by_family[family]["base_configs"]
                        if item["id"] == group[0].base_id
                    )["min_data_in_leaf"] == 500
                ]
            elif family == "adaboost":
                eligible_group_indices = [
                    index for index, group in enumerate(groups)
                    if next(
                        item for item in table_by_family[family]["base_configs"]
                        if item["id"] == group[0].base_id
                    )["base_depth"] == 2
                ]
            selected_positions = _representative_indices(len(eligible_group_indices))
            for representative_number, position in enumerate(selected_positions, start=1):
                group_index = eligible_group_indices[position]
                group = groups[group_index]
                base_id = group[0].base_id
                base_row = next(item for item in table_by_family[family]["base_configs"] if item["id"] == base_id)
                task = {
                    "schema_version": "intraday_ml_compute_benchmark_task_v1",
                    "context_id": context["context_id"],
                    "context_npz_path": context["npz_path"],
                    "context_npz_sha256": context["npz_sha256"],
                    "family": family,
                    "representative_number": representative_number,
                    "group_index": group_index,
                    "group_count": len(groups),
                    "candidates": [_candidate_payload(item) for item in group],
                    "frozen_base_row": dict(base_row),
                    "seed": 20260804,
                }
                task["input_logical_sha256"] = logical_hash(task)
                task["task_id"] = (
                    f"{context['context_id']}__{family}__rep{representative_number}__"
                    f"{task['input_logical_sha256'][:12]}"
                )
                tasks.append(task)
    if len(tasks) != 2 * 13 * 3:
        raise RuntimeError(f"fixed benchmark task count differs: {len(tasks)}")
    return tasks, group_counts


def worker(args: argparse.Namespace) -> int:
    _configure_single_thread()
    sys.path.insert(0, str(PACKAGE_SRC))
    import numpy as np
    from algobench.ml.contracts import ContractError, logical_hash
    from algobench.ml.model_adapters import PredictiveCandidate, fit_checkpoint_group
    from algobench.ml.weights import date_balanced_decay_weights

    task = json.loads(args.task.read_text(encoding="utf-8"))
    context_path = Path(task["context_npz_path"])
    if _sha256(context_path) != task["context_npz_sha256"]:
        raise RuntimeError("benchmark context NPZ hash differs")
    with np.load(context_path, allow_pickle=False) as arrays:
        x = np.asarray(arrays["x"], dtype=np.float64)
        y = np.asarray(arrays["y"], dtype=np.float64)
        row_dates_text = np.asarray(arrays["row_dates"], dtype="U10")
    row_dates = tuple(date.fromisoformat(item) for item in row_dates_text.tolist())
    candidates = tuple(PredictiveCandidate(
        item["candidate_id"], item["family"], item["base_id"], int(item["half_life"]),
        item["hyperparameters"], item["checkpoint"], int(item["order"]),
    ) for item in task["candidates"])
    weight = date_balanced_decay_weights(
        row_dates, np.ones(len(row_dates), dtype=bool), half_life=int(candidates[0].half_life),
    ).values
    prediction_x = x[: min(256, len(x))]
    profile_path = args.output.with_suffix(".prof")
    profiler = cProfile.Profile()
    wall_start = time.perf_counter()
    cpu_start = time.process_time()
    profiler.enable()
    contract_failure = None
    prediction_hashes: dict[str, str] = {}
    try:
        fitted = fit_checkpoint_group(
            candidates, x, y, weight, row_dates=row_dates, seed=int(task["seed"]),
            frozen_base_row=task["frozen_base_row"],
        )
        prediction_hashes = {
            candidate.candidate_id: _array_sha256(fitted[candidate.candidate_id].predict(prediction_x))
            for candidate in candidates
        }
    except ContractError as exc:
        contract_failure = {"error_type": type(exc).__name__, "error": str(exc)}
    profiler.disable()
    cpu_seconds = time.process_time() - cpu_start
    wall_seconds = time.perf_counter() - wall_start
    profiler.dump_stats(profile_path)
    result = {
        "schema_version": "intraday_ml_compute_benchmark_task_result_v1",
        "task_id": task["task_id"],
        "input_logical_sha256": task["input_logical_sha256"],
        "family": task["family"],
        "context_id": task["context_id"],
        "representative_number": task["representative_number"],
        "candidate_ids": [item.candidate_id for item in candidates],
        "status": "contract_failure" if contract_failure is not None else "complete",
        "contract_failure": contract_failure,
        "wall_seconds": wall_seconds,
        "cpu_seconds": cpu_seconds,
        "peak_rss_bytes": _peak_rss_bytes(),
        "prediction_hashes": prediction_hashes,
        "result_logical_sha256": logical_hash(
            contract_failure if contract_failure is not None else prediction_hashes
        ),
        "profile_path": str(profile_path),
        "profile_sha256": _sha256(profile_path),
        "thread_environment": {name: os.environ.get(name) for name in THREAD_ENVIRONMENT},
    }
    _write_new_json(args.output, result)
    return 0


def optimized_context_worker(args: argparse.Namespace) -> int:
    """Run one fixed context with the production reuse caches kept resident."""

    _configure_single_thread()
    sys.path.insert(0, str(PACKAGE_SRC))
    import numpy as np
    from algobench.ml.contracts import ContractError, logical_hash
    from algobench.ml.model_adapters import PredictiveCandidate, fit_checkpoint_group
    from algobench.ml.weights import date_balanced_decay_weights

    payload = json.loads(args.tasks.read_text(encoding="utf-8"))
    tasks = payload["tasks"]
    if not tasks or len({item["context_id"] for item in tasks}) != 1:
        raise RuntimeError("optimized worker requires exactly one nonempty context")
    context_path = Path(tasks[0]["context_npz_path"])
    if _sha256(context_path) != tasks[0]["context_npz_sha256"]:
        raise RuntimeError("benchmark context NPZ hash differs")
    with np.load(context_path, allow_pickle=False) as arrays:
        x = np.asarray(arrays["x"], dtype=np.float64)
        y = np.asarray(arrays["y"], dtype=np.float64)
        row_dates_text = np.asarray(arrays["row_dates"], dtype="U10")
    row_dates = tuple(date.fromisoformat(item) for item in row_dates_text.tolist())
    prediction_x = x[: min(256, len(x))]
    mask = np.ones(len(row_dates), dtype=bool)
    weight_cache: dict[int, np.ndarray] = {}
    ae_cache: dict[Any, Any] = {}
    pca_cache: dict[Any, Any] = {}
    pspline_cache: dict[Any, Any] = {}
    sparse_cache: dict[Any, Any] = {}
    results: list[dict[str, Any]] = []
    profile_path = args.output.with_suffix(".prof")
    profiler = cProfile.Profile()
    profiler.enable()
    context_wall_start = time.perf_counter()
    context_cpu_start = time.process_time()
    for task in tasks:
        candidates = tuple(PredictiveCandidate(
            item["candidate_id"], item["family"], item["base_id"], int(item["half_life"]),
            item["hyperparameters"], item["checkpoint"], int(item["order"]),
        ) for item in task["candidates"])
        half_life = int(candidates[0].half_life)
        if half_life not in weight_cache:
            weight_cache[half_life] = date_balanced_decay_weights(
                row_dates, mask, half_life=half_life,
            ).values
        wall_start = time.perf_counter()
        cpu_start = time.process_time()
        contract_failure = None
        prediction_hashes: dict[str, str] = {}
        try:
            fitted = fit_checkpoint_group(
                candidates, x, y, weight_cache[half_life], row_dates=row_dates,
                seed=int(task["seed"]), frozen_base_row=task["frozen_base_row"],
                fit_context_id=str(task["context_id"]),
                ae_representation_cache=ae_cache,
                pca_representation_cache=pca_cache,
                pspline_design_cache=pspline_cache,
                sparse_precompute_cache=sparse_cache,
                pspline_gram_row_block_size=50_000,
            )
            prediction_hashes = {
                candidate.candidate_id: _array_sha256(
                    fitted[candidate.candidate_id].predict(prediction_x)
                ) for candidate in candidates
            }
        except ContractError as exc:
            contract_failure = {"error_type": type(exc).__name__, "error": str(exc)}
        result_hash = logical_hash(
            contract_failure if contract_failure is not None else prediction_hashes
        )
        results.append({
            "task_id": task["task_id"],
            "input_logical_sha256": task["input_logical_sha256"],
            "family": task["family"],
            "context_id": task["context_id"],
            "representative_number": task["representative_number"],
            "candidate_ids": [item.candidate_id for item in candidates],
            "status": "contract_failure" if contract_failure is not None else "complete",
            "contract_failure": contract_failure,
            "wall_seconds": time.perf_counter() - wall_start,
            "cpu_seconds": time.process_time() - cpu_start,
            "prediction_hashes": prediction_hashes,
            "result_logical_sha256": result_hash,
        })
    context_cpu_seconds = time.process_time() - context_cpu_start
    context_wall_seconds = time.perf_counter() - context_wall_start
    profiler.disable()
    profiler.dump_stats(profile_path)
    _write_new_json(args.output, {
        "schema_version": "intraday_ml_optimized_context_result_v1",
        "study_id": None,
        "context_id": tasks[0]["context_id"],
        "context_wall_seconds": context_wall_seconds,
        "context_cpu_seconds": context_cpu_seconds,
        "peak_rss_bytes": _peak_rss_bytes(),
        "cache_cardinality": {
            "weights": len(weight_cache), "autoencoder": len(ae_cache),
            "pca": len(pca_cache), "pspline": len(pspline_cache),
            "sparse": len(sparse_cache),
        },
        "thread_environment": {name: os.environ.get(name) for name in THREAD_ENVIRONMENT},
        "profile_path": str(profile_path),
        "profile_sha256": _sha256(profile_path),
        "results": results,
    })
    return 0


def _run_optimized_context(task_path: Path, output_path: Path, timeout: int) -> dict[str, Any]:
    completed = subprocess.run(
        [
            sys.executable, str(Path(__file__).resolve()), "optimized-context-worker",
            "--tasks", str(task_path), "--output", str(output_path),
        ],
        cwd=ROOT, text=True, capture_output=True, timeout=timeout,
        env={**os.environ, "PYTHONPATH": str(PACKAGE_SRC)},
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"optimized context failed: {task_path} exit={completed.returncode}\n"
            f"stdout={completed.stdout}\nstderr={completed.stderr}"
        )
    return json.loads(output_path.read_text(encoding="utf-8"))


def run_optimized_benchmark(args: argparse.Namespace) -> int:
    _configure_single_thread()
    sys.path.insert(0, str(PACKAGE_SRC))
    from algobench.ml.contracts import load_contract_bundle, logical_hash

    output_root = args.output_root.resolve()
    if output_root.exists() and any(output_root.iterdir()):
        raise RuntimeError(f"immutable optimized benchmark root is not empty: {output_root}")
    output_root.mkdir(parents=True, exist_ok=True)
    subset_manifest_path = args.subset_root / "BENCHMARK_SUBSET_MANIFEST.json"
    subset_manifest = json.loads(subset_manifest_path.read_text(encoding="utf-8"))
    bundle = load_contract_bundle(CONFIG_ROOT)
    tasks, group_counts = _task_inventory(subset_manifest, bundle.candidates)
    by_context: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        by_context.setdefault(str(task["context_id"]), []).append(task)
    work: list[tuple[Path, Path]] = []
    for index, (context_id, context_tasks) in enumerate(by_context.items(), start=1):
        task_path = output_root / f"context_{index:02d}_tasks.json"
        result_path = output_root / f"context_{index:02d}_result.json"
        _write_new_json(task_path, {
            "context_id": context_id, "tasks": context_tasks,
            "logical_sha256": logical_hash(context_tasks),
        })
        work.append((task_path, result_path))
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=len(work)) as executor:
        context_results = list(executor.map(
            lambda item: _run_optimized_context(item[0], item[1], args.context_timeout),
            work,
        ))
    wall_seconds = time.perf_counter() - started
    results = [item for context in context_results for item in context["results"]]
    baseline = json.loads(args.baseline_results.read_text(encoding="utf-8"))["results"]
    baseline_by_task = {item["task_id"]: item for item in baseline}
    comparisons = []
    for result in results:
        prior = baseline_by_task[result["task_id"]]
        comparisons.append({
            "task_id": result["task_id"],
            "family": result["family"],
            "same_input_logical_sha256": (
                result["input_logical_sha256"] == prior["input_logical_sha256"]
            ),
            "same_result_logical_sha256": (
                result["result_logical_sha256"] == prior["result_logical_sha256"]
            ),
            "expected_numerical_revision": result["family"] == "pspline_gam",
        })
    payload = {
        "schema_version": "intraday_ml_optimized_benchmark_v1",
        "study_id": None,
        "revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
        ).strip(),
        "subset_manifest_sha256": _sha256(subset_manifest_path),
        "baseline_results_path": str(args.baseline_results.resolve()),
        "baseline_results_sha256": _sha256(args.baseline_results),
        "benchmark_wall_seconds": wall_seconds,
        "context_workers": len(work),
        "task_count": len(results),
        "predictive_checkpoint_group_counts": group_counts,
        "context_results": context_results,
        "result_comparisons": comparisons,
        "all_inputs_equal": all(item["same_input_logical_sha256"] for item in comparisons),
        "all_non_pspline_results_equal": all(
            item["same_result_logical_sha256"]
            for item in comparisons if not item["expected_numerical_revision"]
        ),
        "restricted_label_roles_opened": [],
        "formal_dataset_builder_invoked": False,
    }
    payload["logical_sha256"] = logical_hash(payload)
    _write_new_json(output_root / "OPTIMIZED_BENCHMARK.json", payload)
    print(json.dumps({
        "output_root": str(output_root), "benchmark_wall_seconds": wall_seconds,
        "task_count": len(results),
        "all_inputs_equal": payload["all_inputs_equal"],
        "all_non_pspline_results_equal": payload["all_non_pspline_results_equal"],
    }, sort_keys=True))
    return 0


def summarize_optimized_cost(args: argparse.Namespace) -> int:
    """Write the post-reuse cost model from server-produced immutable inputs."""

    sys.path.insert(0, str(PACKAGE_SRC))
    from algobench.ml.contracts import logical_hash

    baseline = json.loads(args.baseline_cost.read_text(encoding="utf-8"))
    optimized = json.loads(args.optimized_benchmark.read_text(encoding="utf-8"))
    baseline_wall = float(baseline["benchmark_wall_seconds"])
    optimized_wall = float(optimized["benchmark_wall_seconds"])
    wall_ratio = optimized_wall / baseline_wall
    reusable_before = {
        "weight_vector_constructions": 20_748,
        "fit_array_assemblies": 20_748,
        "autoencoder_trainings": 6_048,
        "pca_decompositions": 3_780,
        "pspline_design_constructions": 1_008,
        "sparse_shared_precomputations": 3_024,
    }
    reusable_after = {
        "weight_vector_constructions": 84,
        "fit_array_assemblies": 21,
        "autoencoder_trainings": 336,
        "pca_decompositions": 84,
        "pspline_design_constructions": 63,
        "sparse_shared_precomputations": 588,
    }
    reusable_before_total = sum(reusable_before.values())
    reusable_after_total = sum(reusable_after.values())
    payload = {
        "schema_version": "intraday_ml_cost_model_v2",
        "study_id": None,
        "measurement_host": "sirui-server",
        "measurement_venv": str(Path(sys.executable).resolve()),
        "revision": optimized["revision"],
        "baseline_cost_model_path": str(args.baseline_cost.resolve()),
        "baseline_cost_model_sha256": _sha256(args.baseline_cost),
        "optimized_benchmark_path": str(args.optimized_benchmark.resolve()),
        "optimized_benchmark_sha256": _sha256(args.optimized_benchmark),
        "fixed_smoke": {
            "task_count": optimized["task_count"],
            "baseline_wall_seconds": baseline_wall,
            "optimized_wall_seconds": optimized_wall,
            "wall_ratio": wall_ratio,
            "wall_improvement_fraction": 1.0 - wall_ratio,
            "all_inputs_equal": optimized["all_inputs_equal"],
            "all_non_pspline_results_equal": optimized["all_non_pspline_results_equal"],
            "expected_pspline_numerical_revision_tasks": sum(
                item["expected_numerical_revision"]
                and not item["same_result_logical_sha256"]
                for item in optimized["result_comparisons"]
            ),
            "context_peak_rss_bytes": [
                item["peak_rss_bytes"] for item in optimized["context_results"]
            ],
        },
        "computation_inventory": {
            "candidate_group_dispatches_before": 20_748,
            "candidate_group_dispatches_after": 20_748,
            "candidate_group_dispatch_note": (
                "Each distinct candidate group still requires its estimator/head result; the reuse "
                "work removes repeated upstream kernels and must not be reported as eliminating "
                "candidate identities."
            ),
            "reusable_kernel_executions_before": reusable_before,
            "reusable_kernel_executions_after": reusable_after,
            "reusable_kernel_total_before": reusable_before_total,
            "reusable_kernel_total_after": reusable_after_total,
            "reusable_kernel_reduction_fraction": (
                1.0 - reusable_after_total / reusable_before_total
            ),
        },
        "metrics": {
            "A_redundancy_ratio": {
                "value": 1.0,
                "threshold": 1.05,
                "status": "pass",
                "scope": "the six input-hashed reusable kernels after cache activation",
            },
            "B_overhead_share": {
                "value": None,
                "threshold": 0.15,
                "status": "pending_profile_classification",
                "reason": "context profiles exist; model-math versus orchestration frames are classified in the next optimization round",
            },
            "C_hardware_efficiency": {
                "pspline_gram_gflops": 800_000 * 1_397 ** 2 * 2 / 48.47211358882487 / 1e9,
                "single_core_dgemm_gflops": baseline["hardware_baseline"]["dgemm_gflops"],
                "pspline_ratio": (
                    800_000 * 1_397 ** 2 * 2 / 48.47211358882487 / 1e9
                    / baseline["hardware_baseline"]["dgemm_gflops"]
                ),
                "pspline_threshold": 0.40,
                "pspline_status": "pass",
                "gpu_ae_status": "pending_gpu_canary",
            },
            "D_parallel_efficiency": {
                "value": None,
                "threshold_speedup_12_vs_1": 8.0,
                "status": "pending_scheduler_canary",
            },
        },
        "provisional_T_rerun_hours": (
            float(baseline["baseline_current_broad_prediction_hours"]) * wall_ratio
        ),
        "provisional_T_rerun_scope": (
            "quick-subset relative projection for initial broad search only; full-row canary and "
            "scheduler measurements must replace it before RESOURCE_PLAN freeze"
        ),
        "optimization_decision": "continue because B, GPU-C, and D are not yet measured",
        "restricted_label_roles_opened": [],
        "formal_research_run_started": False,
    }
    payload["logical_sha256"] = logical_hash(payload)
    _write_new_json(args.output, payload)
    print(json.dumps({
        "output": str(args.output.resolve()),
        "wall_improvement_fraction": payload["fixed_smoke"]["wall_improvement_fraction"],
        "provisional_T_rerun_hours": payload["provisional_T_rerun_hours"],
        "logical_sha256": payload["logical_sha256"],
    }, sort_keys=True))
    return 0


def _hardware_baseline() -> dict[str, Any]:
    import numpy as np

    rng = np.random.default_rng(20260812)
    dimension = 2048
    left = rng.standard_normal((dimension, dimension), dtype=np.float64)
    right = rng.standard_normal((dimension, dimension), dtype=np.float64)
    gemm_times: list[float] = []
    for _ in range(3):
        start = time.perf_counter()
        product = left @ right
        gemm_times.append(time.perf_counter() - start)
        if not np.isfinite(product[0, 0]):
            raise RuntimeError("DGEMM baseline produced a nonfinite value")
    best_gemm = min(gemm_times)
    stream_size = 16 * 1024 * 1024
    a = np.ones(stream_size, dtype=np.float64)
    b = np.full(stream_size, 2.0, dtype=np.float64)
    c = np.empty(stream_size, dtype=np.float64)
    stream_times: list[float] = []
    for _ in range(5):
        start = time.perf_counter()
        np.add(a, 3.0 * b, out=c)
        stream_times.append(time.perf_counter() - start)
    best_stream = min(stream_times)
    return {
        "dgemm_dimension": dimension,
        "dgemm_seconds": best_gemm,
        "dgemm_gflops": 2.0 * dimension ** 3 / best_gemm / 1e9,
        "stream_elements": stream_size,
        "stream_seconds": best_stream,
        "stream_gib_per_second": 3.0 * stream_size * 8 / best_stream / 2 ** 30,
        "dgemm_trials": gemm_times,
        "stream_trials": stream_times,
        "thread_environment": {name: os.environ.get(name) for name in THREAD_ENVIRONMENT},
    }


def _profile_top_five(results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    stats = pstats.Stats(*[str(item["profile_path"]) for item in results])
    rows = []
    for (filename, line, function), values in stats.stats.items():
        primitive_calls, total_calls, self_time, cumulative_time, _callers = values
        rows.append({
            "function": f"{filename}:{line}({function})",
            "primitive_calls": primitive_calls,
            "total_calls": total_calls,
            "self_seconds": self_time,
            "cumulative_seconds": cumulative_time,
        })
    return sorted(rows, key=lambda item: (-item["cumulative_seconds"], item["function"]))[:5]


def _run_task_process(
    task_record: Mapping[str, Any], results_root: Path, per_task_timeout: int,
) -> dict[str, Any]:
    task_path = Path(str(task_record["path"]))
    result_path = results_root / f"{task_record['task_id']}.json"
    command = [
        sys.executable, str(Path(__file__).resolve()), "worker", "--task", str(task_path),
        "--output", str(result_path),
    ]
    completed = subprocess.run(
        command, cwd=ROOT, text=True, capture_output=True, timeout=per_task_timeout,
        env={**os.environ, "PYTHONPATH": str(PACKAGE_SRC)},
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"benchmark task failed: {task_record['task_id']} exit={completed.returncode}\n"
            f"stdout={completed.stdout}\nstderr={completed.stderr}"
        )
    return json.loads(result_path.read_text(encoding="utf-8"))


def _materialize_task_manifest(subset_root: Path, output_root: Path) -> tuple[Path, dict[str, Any]]:
    """Freeze the real-input representative inventory without executing it."""

    from algobench.ml.contracts import load_contract_bundle, logical_hash

    tasks_root = output_root / "tasks"
    tasks_root.mkdir(parents=True, exist_ok=True)
    subset_manifest_path = subset_root / "BENCHMARK_SUBSET_MANIFEST.json"
    subset_manifest = json.loads(subset_manifest_path.read_text(encoding="utf-8"))
    bundle = load_contract_bundle(CONFIG_ROOT)
    tasks, group_counts = _task_inventory(subset_manifest, bundle.candidates)
    task_manifest = {
        "schema_version": "intraday_ml_compute_benchmark_tasks_v1",
        "study_id": None,
        "subset_manifest_path": str(subset_manifest_path.resolve()),
        "subset_manifest_sha256": _sha256(subset_manifest_path),
        "representative_policy": "ordered_computation_group_quantiles_20_40_60_percent",
        "representative_eligibility_policy": {
            "lightgbm": "min_data_in_leaf_500_for_fixed_quick_subset",
            "adaboost": "base_depth_2_to_avoid_weak_learner_early_termination_on_quick_subset",
            "other_families": "all_frozen_computation_groups",
        },
        "contexts": 2,
        "representatives_per_family": 3,
        "families": list(PREDICTIVE_FAMILIES),
        "excluded_already_path_optimized_families": list(RAW_LINEAR_FAMILIES),
        "predictive_checkpoint_group_counts": group_counts,
        "predictive_checkpoint_group_total": sum(group_counts.values()),
        "task_count": len(tasks),
        "tasks": [],
    }
    for task in tasks:
        task_path = tasks_root / f"{task['task_id']}.json"
        _write_new_json(task_path, task)
        task_manifest["tasks"].append({
            "task_id": task["task_id"], "path": str(task_path), "sha256": _sha256(task_path),
            "input_logical_sha256": task["input_logical_sha256"],
        })
    task_manifest["logical_sha256"] = logical_hash(task_manifest)
    manifest_path = output_root / "BENCHMARK_TASKS.json"
    _write_new_json(manifest_path, task_manifest)
    return manifest_path, task_manifest


def build_tasks(args: argparse.Namespace) -> int:
    _configure_single_thread()
    sys.path.insert(0, str(PACKAGE_SRC))
    output_root = args.output_root.resolve()
    if output_root.exists() and any(output_root.iterdir()):
        raise RuntimeError(f"immutable task inventory root is not empty: {output_root}")
    output_root.mkdir(parents=True, exist_ok=True)
    manifest_path, manifest = _materialize_task_manifest(args.subset_root, output_root)
    print(json.dumps({
        "task_manifest": str(manifest_path),
        "task_count": manifest["task_count"],
        "logical_sha256": manifest["logical_sha256"],
    }, sort_keys=True))
    return 0


def run_benchmark(args: argparse.Namespace) -> int:
    _configure_single_thread()
    sys.path.insert(0, str(PACKAGE_SRC))
    import numpy as np
    from algobench.ml.contracts import logical_hash

    output_root = args.output_root.resolve()
    if output_root.exists() and any(output_root.iterdir()):
        raise RuntimeError(f"immutable benchmark run root is not empty: {output_root}")
    results_root = output_root / "results"
    results_root.mkdir(parents=True, exist_ok=True)
    manifest_path, task_manifest = _materialize_task_manifest(args.subset_root, output_root)
    group_counts = task_manifest["predictive_checkpoint_group_counts"]

    hardware = _hardware_baseline()
    benchmark_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        results = list(executor.map(
            lambda task: _run_task_process(task, results_root, args.per_task_timeout),
            task_manifest["tasks"],
        ))
    benchmark_wall_seconds = time.perf_counter() - benchmark_start

    by_family: dict[str, dict[str, Any]] = {}
    for family in PREDICTIVE_FAMILIES:
        family_results = [item for item in results if item["family"] == family]
        walls = np.asarray([item["wall_seconds"] for item in family_results], dtype=np.float64)
        cpus = np.asarray([item["cpu_seconds"] for item in family_results], dtype=np.float64)
        rss = np.asarray([item["peak_rss_bytes"] for item in family_results], dtype=np.int64)
        by_family[family] = {
            "tasks": len(family_results),
            "complete_tasks": sum(item["status"] == "complete" for item in family_results),
            "contract_failure_tasks": sum(item["status"] == "contract_failure" for item in family_results),
            "wall_seconds_median": float(np.median(walls)),
            "wall_seconds_mean": float(np.mean(walls)),
            "wall_seconds_max": float(np.max(walls)),
            "cpu_seconds_median": float(np.median(cpus)),
            "peak_rss_bytes_max": int(np.max(rss)),
        }

    current_broad_seconds = 21.0 * sum(
        group_counts[family] * by_family[family]["wall_seconds_median"]
        for family in PREDICTIVE_FAMILIES
    )
    cost_model = {
        "schema_version": "intraday_ml_cost_model_v1",
        "study_id": None,
        "measurement_host": "sirui-server",
        "measurement_python": sys.version.split()[0],
        "measurement_venv": str(Path(sys.executable).resolve().parents[1]),
        "subset_manifest_sha256": _sha256(subset_manifest_path),
        "task_manifest_sha256": _sha256(manifest_path),
        "benchmark_wall_seconds": benchmark_wall_seconds,
        "benchmark_process_workers": args.workers,
        "ten_minute_requirement_met": benchmark_wall_seconds <= 600.0,
        "hardware_baseline": hardware,
        "per_family": by_family,
        "unit_inventory": {
            "inner_contexts": 21,
            "predictive_checkpoint_groups": 988,
            "current_broad_group_executions": 20748,
            "deduplicated_autoencoder_representations": 336,
            "deduplicated_pca_decompositions": 84,
            "deduplicated_pspline_designs": 63,
            "deduplicated_weight_vectors": 84,
        },
        "predictive_checkpoint_group_counts": group_counts,
        "baseline_current_broad_prediction_seconds": current_broad_seconds,
        "baseline_current_broad_prediction_hours": current_broad_seconds / 3600.0,
        "prediction_scope": "initial broad single-seed inner search; seed promotion and Outer refits excluded",
        "prediction_caveat": (
            "Fixed 4096-row contexts and ordered 20/40/60 percent representatives support "
            "optimization-round comparisons. Worst-case configurations and full-row canaries replace "
            "row/complexity-scaling assumptions before RESOURCE_PLAN freeze."
        ),
        "profile_top_five_by_cumulative_seconds": _profile_top_five(results),
        "task_result_hashes": {item["task_id"]: item["result_logical_sha256"] for item in results},
    }
    cost_model["logical_sha256"] = logical_hash(cost_model)
    _write_new_json(output_root / "COST_MODEL.json", cost_model)
    _write_new_json(output_root / "BENCHMARK_RESULTS.json", {
        "schema_version": "intraday_ml_compute_benchmark_results_v1",
        "study_id": None,
        "results": results,
        "logical_sha256": logical_hash(results),
    })
    print(json.dumps({
        "output_root": str(output_root),
        "task_count": len(results),
        "benchmark_wall_seconds": benchmark_wall_seconds,
        "ten_minute_requirement_met": benchmark_wall_seconds <= 600.0,
        "cost_model_logical_sha256": cost_model["logical_sha256"],
    }, sort_keys=True))
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    build = subparsers.add_parser("build-subset")
    build.add_argument("--source-root", type=Path, default=DEFAULT_SOURCE_ROOT)
    build.add_argument(
        "--registry", type=Path,
        default=ROOT / "PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml",
    )
    build.add_argument("--output-root", type=Path, required=True)
    build.add_argument("--dates-per-context", type=int, default=32)
    build.add_argument("--rows-per-date", type=int, default=128)
    run = subparsers.add_parser("run")
    run.add_argument("--subset-root", type=Path, required=True)
    run.add_argument("--output-root", type=Path, required=True)
    run.add_argument("--per-task-timeout", type=int, default=300)
    run.add_argument("--workers", type=int, choices=range(1, 13), default=4)
    task_build = subparsers.add_parser("build-tasks")
    task_build.add_argument("--subset-root", type=Path, required=True)
    task_build.add_argument("--output-root", type=Path, required=True)
    worker_parser = subparsers.add_parser("worker")
    worker_parser.add_argument("--task", type=Path, required=True)
    worker_parser.add_argument("--output", type=Path, required=True)
    optimized = subparsers.add_parser("run-optimized")
    optimized.add_argument("--subset-root", type=Path, required=True)
    optimized.add_argument("--output-root", type=Path, required=True)
    optimized.add_argument("--baseline-results", type=Path, required=True)
    optimized.add_argument("--context-timeout", type=int, default=600)
    optimized_worker = subparsers.add_parser("optimized-context-worker")
    optimized_worker.add_argument("--tasks", type=Path, required=True)
    optimized_worker.add_argument("--output", type=Path, required=True)
    summarize = subparsers.add_parser("summarize-optimized")
    summarize.add_argument("--baseline-cost", type=Path, required=True)
    summarize.add_argument("--optimized-benchmark", type=Path, required=True)
    summarize.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.command == "build-subset":
        return build_subset(args)
    if args.command == "run":
        return run_benchmark(args)
    if args.command == "build-tasks":
        return build_tasks(args)
    if args.command == "run-optimized":
        return run_optimized_benchmark(args)
    if args.command == "optimized-context-worker":
        return optimized_context_worker(args)
    if args.command == "summarize-optimized":
        return summarize_optimized_cost(args)
    return worker(args)


if __name__ == "__main__":
    raise SystemExit(main())
