"""Real-input two-stage RF canary and worker calibration harness."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import statistics
import subprocess
import time
from typing import Any, Mapping, Sequence

import numpy as np

try:
    import resource
except ImportError:  # pragma: no cover - Windows unit-test import only
    resource = None  # type: ignore[assignment]

from .artifacts import atomic_write_json, sha256_file
from .contracts import ContractError, load_contract_bundle, logical_hash
from .data import (
    LABEL_FAMILY, join_development_day, read_development_label_day,
    read_factor_day,
)
from .development import build_nested_fold_manifest
from .metrics import daily_rankic
from .model_adapters import PredictiveCandidate, render_predictive_candidates
from .random_forest_execution import (
    random_forest_prediction_hash,
    random_forest_tree_structure_hash,
    rank_random_forest_screening,
    select_broad_candidates,
    select_final_candidate,
)
from .random_forest_screening import (
    RF_BROAD_SEED,
    RF_EXACT_N_ESTIMATORS,
    RF_SCREENING_ADVANCE_COUNT,
    RF_SCREENING_CANDIDATE_COUNT,
    RF_SCREENING_N_ESTIMATORS,
    RF_SEEDS,
    build_random_forest_design_contract_hash,
    build_random_forest_study_identity,
    random_forest_proxy_task_identity,
    random_forest_selection_universe_hash,
    random_forest_stage2_run_identity,
)
from .tree_models import fit_random_forest
from .preprocessing import transform_feature_day, transform_target_day
from .weights import date_balanced_decay_weights


THREAD_ENVIRONMENT = (
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS",
)


def _write_new_json(path: Path, payload: Mapping[str, Any]) -> None:
    if path.exists():
        raise ContractError(f"immutable RF canary artifact already exists: {path}")
    atomic_write_json(path, payload)


def _git_identity(repo: Path, expected_revision: str) -> None:
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True,
    ).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=repo, text=True,
    ).strip()
    if revision != expected_revision or status:
        raise ContractError("RF canary checkout revision or cleanliness differs")


def _candidate_payload(candidate: PredictiveCandidate) -> dict[str, Any]:
    return {
        "candidate_id": candidate.candidate_id,
        "family": candidate.family,
        "base_id": candidate.base_id,
        "half_life": candidate.half_life,
        "hyperparameters": dict(candidate.hyperparameters),
        "checkpoint": candidate.checkpoint,
        "order": candidate.order,
    }


def _context_record(value: Mapping[str, Any]) -> dict[str, Any]:
    required = {"path", "sha256", "rows", "date_count", "features", "unique_dates"}
    if required - set(value):
        raise ContractError("Prompt 10 RF context identity is incomplete")
    path = Path(str(value["path"]))
    if (
        not path.is_file()
        or sha256_file(path) != value["sha256"]
        or int(value["rows"]) != 4096
        or int(value["date_count"]) != 32
        or int(value["features"]) != 127
        or len(value["unique_dates"]) != 32
    ):
        raise ContractError("Prompt 10 RF context hash or frozen shape differs")
    with np.load(path, allow_pickle=False) as arrays:
        row_dates = np.asarray(arrays["row_dates"], dtype="U10")
    counts = {
        item: int(np.count_nonzero(row_dates == item))
        for item in sorted(set(row_dates.tolist()))
    }
    if set(counts) != set(value["unique_dates"]) or min(counts.values()) < 1000:
        raise ContractError(
            "Prompt 10 sampled performance context cannot be a screening fold"
        )
    return {
        "path": str(path.resolve()),
        "sha256": str(value["sha256"]),
        "rows": 4096,
        "date_count": 32,
        "features": 127,
        "unique_dates": list(value["unique_dates"]),
    }


def _performance_context_record(value: Mapping[str, Any]) -> dict[str, Any]:
    """Verify a Prompt 10 sample while making its non-screening role explicit."""

    required = {"path", "sha256", "rows", "date_count", "features", "unique_dates"}
    if required - set(value):
        raise ContractError("Prompt 10 RF performance context identity is incomplete")
    path = Path(str(value["path"]))
    if (
        not path.is_file()
        or sha256_file(path) != value["sha256"]
        or int(value["rows"]) != 4096
        or int(value["date_count"]) != 32
        or int(value["features"]) != 127
        or len(value["unique_dates"]) != 32
    ):
        raise ContractError("Prompt 10 RF performance context hash or shape differs")
    return {
        "path": str(path.resolve()), "sha256": str(value["sha256"]),
        "rows": 4096, "date_count": 32, "features": 127,
        "unique_dates": list(value["unique_dates"]),
        "eligible_as_screening_fold": False,
        "reuse_classification": "performance_comparison_only",
    }


def _source_files_for_day(source_root: Path, value: str) -> list[dict[str, str]]:
    base = source_root / f"output/panel_win0930_0935/factor_blocks/date={value}"
    manifest_path = base / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    generation = str(manifest["generation_id"])
    label_path = (
        source_root / f"output/intraday_labels/{LABEL_FAMILY}/shards/date={value}.parquet"
    )
    paths = [
        ("factor_manifest", manifest_path),
        ("development_label", label_path),
        *((
            "factor_component",
            base / "generations" / generation / str(item["relative_path"]),
        ) for item in manifest["components"]),
    ]
    return [
        {"role": role, "path": str(path.resolve()), "sha256": sha256_file(path)}
        for role, path in paths
    ]


def _save_full_context(
    root: Path,
    context_id: str,
    dates: Sequence[str],
    days: Mapping[str, tuple[np.ndarray, np.ndarray, np.ndarray]],
    *,
    include_weights: bool,
) -> dict[str, Any]:
    context_root = root / context_id
    if context_root.exists():
        raise ContractError(f"immutable full RF context already exists: {context_root}")
    context_root.mkdir(parents=True)
    x = np.vstack([days[value][0] for value in dates])
    y = np.concatenate([days[value][1] for value in dates])
    raw_y = np.concatenate([days[value][2] for value in dates])
    row_dates = np.concatenate([
        np.full(len(days[value][1]), value, dtype="U10") for value in dates
    ])
    paths = {
        "x": context_root / "x.npy",
        "y": context_root / "y.npy",
        "raw_y": context_root / "raw_y.npy",
        "row_dates": context_root / "row_dates.npy",
    }
    np.save(paths["x"], x, allow_pickle=False)
    np.save(paths["y"], y, allow_pickle=False)
    np.save(paths["raw_y"], raw_y, allow_pickle=False)
    np.save(paths["row_dates"], row_dates, allow_pickle=False)
    record = {
        "storage": "npy_triplet_v1",
        "context_id": context_id,
        "x_path": str(paths["x"].resolve()),
        "y_path": str(paths["y"].resolve()),
        "raw_y_path": str(paths["raw_y"].resolve()),
        "row_dates_path": str(paths["row_dates"].resolve()),
        "x_sha256": sha256_file(paths["x"]),
        "y_sha256": sha256_file(paths["y"]),
        "raw_y_sha256": sha256_file(paths["raw_y"]),
        "row_dates_sha256": sha256_file(paths["row_dates"]),
        "rows": int(x.shape[0]), "features": int(x.shape[1]),
        "date_count": len(dates), "unique_dates": list(dates),
        "minimum_rows_per_date": min(len(days[value][1]) for value in dates),
        "row_or_date_sampling": False,
    }
    if include_weights:
        parsed_dates = tuple(date.fromisoformat(value) for value in row_dates.tolist())
        weight_files = {}
        for half_life in (120, 60, 40, 20):
            weight_path = context_root / f"weight_H{half_life}.npy"
            weight = date_balanced_decay_weights(
                parsed_dates, np.ones(len(parsed_dates), dtype=bool),
                half_life=half_life,
            ).values
            np.save(weight_path, weight, allow_pickle=False)
            weight_files[str(half_life)] = {
                "path": str(weight_path.resolve()),
                "sha256": sha256_file(weight_path),
            }
        record["weight_files"] = weight_files
    record["logical_hash"] = logical_hash(record)
    return record


def _materialize_full_outer_context(
    *, subset: Mapping[str, Any], scratch_root: Path,
) -> dict[str, Any]:
    """Build outer_01 and every nested inner fold from all eligible source rows."""

    source_root = Path(str(subset["source_root"]))
    interval_path = Path(str(subset["source_interval_contract_path"]))
    registry_path = Path(str(subset["registry_path"]))
    if (
        sha256_file(interval_path) != subset["source_interval_contract_sha256"]
        or sha256_file(registry_path) != subset["registry_sha256"]
    ):
        raise ContractError("Prompt 10 source interval or registry hash differs")
    feature_ids = tuple(str(item) for item in subset["feature_ids"])
    if len(feature_ids) != 127 or logical_hash(list(feature_ids)) != subset[
        "feature_inventory_logical_hash"
    ]:
        raise ContractError("Prompt 10 total127 feature inventory differs")
    interval = json.loads(interval_path.read_text(encoding="utf-8"))
    nested = build_nested_fold_manifest(interval["trading_dates"])
    outer_id = str(subset["contexts"][0]["source_outer_fold_id"])
    outer = next(
        (item for item in nested["outer_folds"] if item["fold_id"] == outer_id), None
    )
    inners = tuple(
        item for item in nested["inner_folds"] if item["outer_fold_id"] == outer_id
    )
    if outer is None or len(inners) != 3:
        raise ContractError("Prompt 10 source fold cannot form one complete outer context")
    required_dates = tuple(dict.fromkeys([
        *outer["train_dates"], *outer["validation_dates"],
    ]))
    if any(date.fromisoformat(value) > date(2026, 3, 20) for value in required_dates):
        raise ContractError("RF canary attempted to open Bridge or Final dates")
    started = time.perf_counter()
    days: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    source_files: list[dict[str, str]] = []
    eligible_rows_by_date: dict[str, int] = {}
    for value in required_dates:
        features = read_factor_day(source_root, value, feature_ids)
        labels = read_development_label_day(source_root, value)
        joined, audit = join_development_day(features, labels, value=value)
        if audit["left_only"] or audit["right_only"]:
            raise ContractError(f"full RF canary source join differs on {value}")
        raw_x = joined.loc[:, list(feature_ids)].to_numpy(dtype=np.float64, copy=True)
        raw_y = joined["raw_return"].to_numpy(dtype=np.float64, copy=True)
        transformed = transform_feature_day(raw_x)
        target_result = transform_target_day(raw_y, n_source_x_rows=len(joined))
        x = transformed.values
        target = target_result.values
        prediction = np.isfinite(raw_x).any(axis=1)
        eligible = prediction & np.isfinite(raw_y) & np.isfinite(target)
        minimum = max(1000, int(np.ceil(0.5 * int(prediction.sum()))))
        if (
            transformed.invalid_feature_cross_section
            or target_result.telemetry.insufficient_flag
            or int(eligible.sum()) < minimum
        ):
            raise ContractError(f"full RF canary date is not data-valid: {value}")
        days[value] = (
            np.asarray(x[eligible], dtype=np.float64),
            np.asarray(target[eligible], dtype=np.float64),
            np.asarray(raw_y[eligible], dtype=np.float64),
        )
        eligible_rows_by_date[value] = int(eligible.sum())
        source_files.extend(_source_files_for_day(source_root, value))
    scratch_root.mkdir(parents=True, exist_ok=False)
    folds = []
    for inner in inners:
        fold_id = str(inner["fold_id"])
        folds.append({
            "fold_id": fold_id,
            "train_dates": list(inner["train_dates"]),
            "validation_dates": list(inner["validation_dates"]),
            "train_context": _save_full_context(
                scratch_root, f"{outer_id}_{fold_id}_train", inner["train_dates"], days,
                include_weights=True,
            ),
            "validation_context": _save_full_context(
                scratch_root, f"{outer_id}_{fold_id}_validation",
                inner["validation_dates"], days,
                include_weights=False,
            ),
        })
    outer_refit = {
        "fold_id": outer_id,
        "train_dates": list(outer["train_dates"]),
        "validation_dates": list(outer["validation_dates"]),
        "train_context": _save_full_context(
            scratch_root, f"{outer_id}_refit_train", outer["train_dates"], days,
            include_weights=True,
        ),
        "validation_context": _save_full_context(
            scratch_root, f"{outer_id}_refit_validation", outer["validation_dates"], days,
            include_weights=False,
        ),
    }
    return {
        "outer_fold_id": outer_id, "folds": folds, "outer_refit": outer_refit,
        "source_root": str(source_root.resolve()),
        "source_interval_contract_path": str(interval_path.resolve()),
        "source_interval_contract_sha256": sha256_file(interval_path),
        "registry_path": str(registry_path.resolve()),
        "registry_sha256": sha256_file(registry_path),
        "feature_ids": list(feature_ids),
        "feature_inventory_logical_hash": logical_hash(list(feature_ids)),
        "source_file_inventory_hash": logical_hash(source_files),
        "source_file_count": len(source_files),
        "eligible_rows_by_date": eligible_rows_by_date,
        "restricted_label_roles_opened": [],
        "input_assembly_seconds": time.perf_counter() - started,
    }


def freeze_canary_workload(
    *,
    repo: Path,
    config_dir: Path,
    prompt10_root: Path,
    output_root: Path,
    scratch_root: Path,
    expected_revision: str,
) -> dict[str, Any]:
    """Freeze a new-contract canary around Prompt 10's immutable real inputs."""

    _git_identity(repo, expected_revision)
    prompt_manifest_path = prompt10_root / "WORKLOAD_MANIFEST.json"
    if not prompt_manifest_path.is_file():
        raise ContractError("Prompt 10 workload manifest is absent")
    prompt = json.loads(prompt_manifest_path.read_text(encoding="utf-8"))
    if (
        prompt.get("schema_version") != "intraday_ml_resource_calibration_workload_v2"
        or prompt.get("data_contract", {}).get("restricted_label_roles_opened") != []
        or prompt.get("reuse", {}).get("inputs_only") is not True
    ):
        raise ContractError("Prompt 10 input-only or label boundary differs")
    environment_path = Path(str(prompt["resource_environment_path"]))
    if (
        not environment_path.is_file()
        or sha256_file(environment_path) != prompt["resource_environment_sha256"]
    ):
        raise ContractError("Prompt 10 resource environment hash differs")
    performance_contexts = tuple(
        _performance_context_record(item)
        for item in prompt["profiles"]["confirmation"]["random_forest"]["contexts"]
    )
    if len(performance_contexts) != 2:
        raise ContractError("Prompt 10 RF confirmation context count differs")
    subset_pointer = prompt["input_files"]["family_subset_manifest"]
    subset_path = Path(str(subset_pointer["path"]))
    if not subset_path.is_file() or sha256_file(subset_path) != subset_pointer["sha256"]:
        raise ContractError("Prompt 10 family subset manifest hash differs")
    subset = json.loads(subset_path.read_text(encoding="utf-8"))
    feature_hash = str(subset["feature_inventory_logical_hash"])
    full_context = _materialize_full_outer_context(
        subset=subset, scratch_root=scratch_root,
    )
    bundle = load_contract_bundle(config_dir)
    candidates = tuple(
        item for item in render_predictive_candidates(
            bundle.candidates, ("random_forest",), feature_hash=feature_hash,
        ) if item.family == "random_forest"
    )
    if len(candidates) != RF_SCREENING_CANDIDATE_COUNT:
        raise ContractError("new-contract RF canary candidate count differs")
    input_hashes = {
        "prompt10_workload_manifest": sha256_file(prompt_manifest_path),
        "prompt10_family_subset_manifest": sha256_file(subset_path),
        "prompt10_performance_context_01": performance_contexts[0]["sha256"],
        "prompt10_performance_context_02": performance_contexts[1]["sha256"],
        "source_interval_contract": full_context["source_interval_contract_sha256"],
        "source_registry": full_context["registry_sha256"],
        "full_source_file_inventory": full_context["source_file_inventory_hash"],
        "full_context_artifact_inventory": logical_hash({
            "folds": full_context["folds"],
            "outer_refit": full_context["outer_refit"],
        }),
        "candidate_table": logical_hash(bundle.candidates),
        "numerical_contract": logical_hash(bundle.numerical["numerical_contract"]),
        "runtime_compute": logical_hash(bundle.stages["runtime_compute"]),
    }
    screened_design_hash = build_random_forest_design_contract_hash(
        base_design_hash=bundle.logical_hashes["intraday_ml_open5m_total127_v1"],
        candidate_table_hash=bundle.logical_hashes["intraday_ml_candidate_tables_v2"],
        protocol_contract_hash=bundle.logical_hashes["intraday_ml_stage_contracts_v2"],
        screening_contract_hash=bundle.logical_hashes[
            "intraday_ml_rf_screening_contract_v1"
        ],
    )
    study = build_random_forest_study_identity(
        candidate_table_hash=bundle.logical_hashes["intraday_ml_candidate_tables_v2"],
        design_contract_hash=screened_design_hash,
        protocol_contract_hash=bundle.logical_hashes["intraday_ml_stage_contracts_v2"],
        screening_contract_hash=bundle.logical_hashes[
            "intraday_ml_rf_screening_contract_v1"
        ],
        numerical_contract_hash=bundle.logical_hashes[
            "intraday_ml_numerical_algorithms_v1"
        ],
        producer_revision=expected_revision,
        input_hashes=input_hashes,
    )
    selection_context = {
        "context_id": full_context["outer_fold_id"],
        "kind": "outer_oof",
        "outer_fold": full_context["outer_fold_id"],
        "inner_folds": [item["fold_id"] for item in full_context["folds"]],
        "canary_not_formal_study": True,
    }
    folds = full_context["folds"]
    fold_inventory_hash = logical_hash({
        "selection_context": selection_context,
        "folds": [{
            "fold_id": item["fold_id"], "train_dates": item["train_dates"],
            "validation_dates": item["validation_dates"],
        } for item in folds],
    })
    workload = {
        "schema_version": "intraday_ml_rf_screening_canary_workload_v1",
        "status": "frozen",
        "contract_revision": expected_revision,
        "prompt10_evidence": {
            "root": str(prompt10_root.resolve()),
            "workload_manifest_path": str(prompt_manifest_path.resolve()),
            "workload_manifest_sha256": sha256_file(prompt_manifest_path),
            "reuse_classification": "input_and_performance_comparison_only",
            "legacy_parent_eligible": False,
            "resource_environment_path": str(environment_path.resolve()),
            "resource_environment_sha256": sha256_file(environment_path),
            "performance_contexts": list(performance_contexts),
        },
        "full_context_input": {
            key: value for key, value in full_context.items()
            if key not in {"folds", "outer_refit"}
        },
        "candidate_table_logical_hash": logical_hash(bundle.candidates),
        "base_design_contract_logical_hash": bundle.logical_hashes[
            "intraday_ml_open5m_total127_v1"
        ],
        "design_contract_logical_hash": screened_design_hash,
        "protocol_contract_logical_hash": bundle.logical_hashes[
            "intraday_ml_stage_contracts_v2"
        ],
        "screening_contract_logical_hash": logical_hash(bundle.screening),
        "numerical_contract_logical_hash": logical_hash(bundle.numerical),
        "input_hashes": input_hashes,
        "study_identity": study["study_identity"],
        "study_identity_record": study,
        "selection_context": selection_context,
        "folds": folds,
        "outer_refit": full_context["outer_refit"],
        "fold_inventory_hash": fold_inventory_hash,
        "candidate_count": 72,
        "candidates": [_candidate_payload(item) for item in candidates],
        "stage1": {
            "candidate_count": 72,
            "n_estimators": 100,
            "seed": RF_BROAD_SEED,
            "all_frozen_canary_folds": True,
            "row_or_date_sampling": False,
        },
        "advancement": {
            "count": 18,
            "tie_break": ["candidate_table_order", "candidate_id_lexical"],
        },
        "stage2": {
            "n_estimators": 500,
            "all_seeds": list(RF_SEEDS),
            "top_n": 5,
            "paired_se_multiplier": 2.0,
        },
        "parallelism": {
            "worker_cases": [10, 12],
            "rf_n_jobs": 1,
            "library_threads": 1,
            "nested_parallelism": False,
        },
        "restricted_label_roles_opened": [],
        "formal_run_authorized": False,
        "compatible_with_intraday_ml_exact_contract_v1": False,
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    workload["workload_logical_hash"] = logical_hash(workload)
    output_root.mkdir(parents=True, exist_ok=True)
    _write_new_json(output_root / "RF_SCREENING_CONTRACT.json", bundle.screening)
    workload_path = output_root / "WORKLOAD_MANIFEST.json"
    _write_new_json(workload_path, workload)
    return {
        **workload,
        "workload_manifest_path": str(workload_path.resolve()),
        "workload_manifest_sha256": sha256_file(workload_path),
    }


def _configure_worker() -> None:
    for name in THREAD_ENVIRONMENT:
        os.environ[name] = "1"


def _load_context(
    record: Mapping[str, Any], *, verify_hashes: bool = True,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    if record.get("storage") == "npy_triplet_v1":
        paths = {
            key: Path(str(record[f"{key}_path"]))
            for key in ("x", "y", "raw_y", "row_dates")
        }
        if verify_hashes and any(
            sha256_file(path) != record[f"{key}_sha256"]
            for key, path in paths.items()
        ):
            raise ContractError("RF canary full context changed after workload freeze")
        x = np.load(paths["x"], mmap_mode="r", allow_pickle=False)
        y = np.load(paths["y"], mmap_mode="r", allow_pickle=False)
        raw_y = np.load(paths["raw_y"], mmap_mode="r", allow_pickle=False)
        row_dates = np.load(paths["row_dates"], mmap_mode="r", allow_pickle=False)
    else:
        path = Path(str(record["path"]))
        if verify_hashes and sha256_file(path) != record["sha256"]:
            raise ContractError("RF canary context changed after workload freeze")
        with np.load(path, allow_pickle=False) as arrays:
            x = np.asarray(arrays["x"], dtype=np.float64)
            y = np.asarray(arrays["y"], dtype=np.float64)
            raw_y = np.asarray(
                arrays["raw_y"] if "raw_y" in arrays.files else arrays["y"],
                dtype=np.float64,
            )
            row_dates = np.asarray(arrays["row_dates"], dtype="U10")
    rows = int(record["rows"])
    if (
        x.shape != (rows, 127) or y.shape != (rows,)
        or raw_y.shape != (rows,) or row_dates.shape != (rows,)
    ):
        raise ContractError("RF canary full context shape differs")
    if verify_hashes:
        counts = [
            int(np.count_nonzero(row_dates == value)) for value in record["unique_dates"]
        ]
        if (
            len(record["unique_dates"]) != int(record["date_count"])
            or not counts or min(counts) < 1000 or sum(counts) != rows
        ):
            raise ContractError("RF canary full context date inventory differs")
    return x, y, row_dates, raw_y


def _load_weight(
    record: Mapping[str, Any], half_life: int, *, verify_hash: bool,
) -> np.ndarray:
    pointer = record.get("weight_files", {}).get(str(half_life))
    if not isinstance(pointer, Mapping):
        raise ContractError("RF canary training context weight file is absent")
    path = Path(str(pointer["path"]))
    if verify_hash and sha256_file(path) != pointer["sha256"]:
        raise ContractError("RF canary training weight changed after workload freeze")
    weight = np.load(path, mmap_mode="r", allow_pickle=False)
    if weight.shape != (int(record["rows"]),) or not np.isfinite(weight).all():
        raise ContractError("RF canary training weight shape or values differ")
    return weight


def _daily_values(
    prediction: np.ndarray, target: np.ndarray, row_dates: np.ndarray,
) -> list[float]:
    result = []
    for value in sorted(set(row_dates.tolist())):
        mask = row_dates == value
        result.append(daily_rankic(prediction[mask], target[mask]))
    return result


def _fit_job(job: Mapping[str, Any]) -> dict[str, Any]:
    _configure_worker()
    candidate = job["candidate"]
    train_x, train_y, _train_dates, _train_raw_y = _load_context(
        job["train_context"], verify_hashes=False,
    )
    validation_x, _validation_y, validation_dates, validation_raw_y = _load_context(
        job["validation_context"], verify_hashes=False,
    )
    weight = _load_weight(
        job["train_context"], int(candidate["half_life"]), verify_hash=False,
    )
    parameters = candidate["hyperparameters"]
    wall_start = time.perf_counter()
    cpu_start = time.process_time()
    model = fit_random_forest(
        train_x, train_y, weight,
        max_depth=parameters["max_depth"],
        min_weight_fraction_leaf=float(parameters["min_weight_fraction_leaf"]),
        max_features=parameters["max_features"],
        seed32=int(job["seed"]),
        n_estimators=int(job["n_estimators"]),
        compute_oob_diagnostic=bool(job["compute_oob"]),
        n_jobs=1,
    )
    prediction = np.asarray(model.predict(validation_x), dtype=np.float64)
    oob_hash = None
    oob_finite_fraction = None
    if job["compute_oob"]:
        oob = np.asarray(model.oob_prediction_, dtype=np.float64)
        oob_hash = random_forest_prediction_hash(oob)
        oob_finite_fraction = float(np.isfinite(oob).mean())
    elif hasattr(model, "oob_prediction_"):
        raise ContractError("RF canary broad fit computed OOB early")
    peak = 0 if resource is None else int(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    )
    if resource is not None and os.name != "nt":
        peak *= 1024
    return {
        "task_id": job["task_id"],
        "stage": job["stage"],
        "fold_id": job["fold_id"],
        "candidate_id": candidate["candidate_id"],
        "candidate_order": candidate["order"],
        "seed": job["seed"],
        "n_estimators": job["n_estimators"],
        "prediction": prediction,
        "daily_rankic": _daily_values(prediction, validation_raw_y, validation_dates),
        "prediction_hash": random_forest_prediction_hash(prediction),
        "tree_structure_hash": random_forest_tree_structure_hash(model),
        "oob_prediction_hash": oob_hash,
        "oob_finite_fraction": oob_finite_fraction,
        "wall_seconds": time.perf_counter() - wall_start,
        "cpu_seconds": time.process_time() - cpu_start,
        "peak_rss_bytes": peak,
        "thread_environment": {name: os.environ.get(name) for name in THREAD_ENVIRONMENT},
    }


def _execute_jobs(
    jobs: Sequence[Mapping[str, Any]], workers: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers, initializer=_configure_worker) as executor:
        outcomes = list(executor.map(_fit_job, jobs, chunksize=1))
    wall = time.perf_counter() - started
    rss = sorted(int(item["peak_rss_bytes"]) for item in outcomes)
    cpu = sum(float(item["cpu_seconds"]) for item in outcomes)
    last = outcomes[max(0, len(outcomes) - max(1, len(outcomes) // 10)):]
    return outcomes, {
        "wall_seconds": wall,
        "sum_task_cpu_seconds": cpu,
        "average_effective_cores": cpu / wall if wall else 0.0,
        "task_rss_p50_bytes": int(statistics.median(rss)),
        "task_rss_p95_bytes": int(np.quantile(rss, 0.95, method="linear")),
        "task_rss_peak_bytes": max(rss),
        "last_ten_percent_task_effective_cores": (
            sum(float(item["cpu_seconds"]) for item in last)
            / max(float(item["wall_seconds"]) for item in last)
            / max(1, len(last))
        ),
        "task_count": len(outcomes),
    }


def _task_job(
    *,
    workload: Mapping[str, Any],
    fold: Mapping[str, Any],
    candidate: Mapping[str, Any],
    stage: str,
    seed: int,
    n_estimators: int,
    compute_oob: bool = False,
    decision_hash: str | None = None,
) -> dict[str, Any]:
    if stage == "rf_proxy_screening_fit":
        identity = random_forest_proxy_task_identity(
            str(candidate["candidate_id"]),
            selection_context=workload["selection_context"],
            inner_fold=str(fold["fold_id"]),
            fold_inventory_hash=str(workload["fold_inventory_hash"]),
            screening_contract_hash=str(workload["screening_contract_logical_hash"]),
            input_hashes=workload["input_hashes"],
        )
    else:
        if decision_hash is None:
            raise ContractError("RF Stage 2 canary task lacks screening decision")
        identity = random_forest_stage2_run_identity(
            str(candidate["candidate_id"]),
            selection_context=workload["selection_context"],
            screening_decision_hash=decision_hash,
            study_identity=str(workload["study_identity"]),
            input_hashes=workload["input_hashes"],
        )
        identity = {
            **identity, "stage": stage, "fold_id": fold["fold_id"],
            "seed": seed, "n_estimators": n_estimators,
            "compute_oob_diagnostic": compute_oob,
        }
        identity["task_id"] = logical_hash(identity)
    return {
        "task_id": identity["task_id"], "stage": stage,
        "fold_id": fold["fold_id"], "candidate": dict(candidate),
        "train_context": fold["train_context"],
        "validation_context": fold["validation_context"],
        "seed": seed, "n_estimators": n_estimators,
        "compute_oob": compute_oob,
    }


def _update_progress(path: Path, **values: Any) -> None:
    atomic_write_json(path, {
        "schema_version": "intraday_ml_rf_screening_canary_progress_v1",
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        **values,
    })


def run_canary_case(
    *,
    repo: Path,
    workload_path: Path,
    expected_workload_sha256: str,
    output_root: Path,
    scratch_root: Path,
    progress_path: Path,
    workers: int,
    repeat: int,
    expected_revision: str,
) -> dict[str, Any]:
    """Run one immutable 72->18 case with one process-level worker setting."""

    if workers not in {10, 12} or repeat < 1:
        raise ContractError("RF canary case is outside the approved 10/12 repeat grid")
    _git_identity(repo, expected_revision)
    if sha256_file(workload_path) != expected_workload_sha256:
        raise ContractError("RF canary workload manifest hash differs")
    workload = json.loads(workload_path.read_text(encoding="utf-8"))
    if (
        workload.get("contract_revision") != expected_revision
        or workload.get("candidate_count") != 72
        or workload.get("restricted_label_roles_opened") != []
        or workload.get("formal_run_authorized") is not False
    ):
        raise ContractError("RF canary workload contract differs")
    if any(os.environ.get(name) != "1" for name in THREAD_ENVIRONMENT):
        raise ContractError("RF canary library-thread environment is not frozen at one")
    output_root.mkdir(parents=True, exist_ok=True)
    scratch_root.mkdir(parents=True, exist_ok=True)
    result_path = output_root / "CASE_RESULT.json"
    if result_path.exists():
        raise ContractError("RF canary case result would be overwritten")
    case_started = time.perf_counter()
    input_started = time.perf_counter()
    candidates = tuple(workload["candidates"])
    folds = tuple(workload["folds"])
    outer_refit = workload.get("outer_refit")
    if len(folds) != 3 or not isinstance(outer_refit, Mapping):
        raise ContractError("RF canary does not contain one complete outer context")
    for fold in folds:
        _load_context(fold["train_context"])
        for half_life in (120, 60, 40, 20):
            _load_weight(fold["train_context"], half_life, verify_hash=True)
        _load_context(fold["validation_context"])
    _load_context(outer_refit["train_context"])
    for half_life in (120, 60, 40, 20):
        _load_weight(outer_refit["train_context"], half_life, verify_hash=True)
    _load_context(outer_refit["validation_context"])
    input_seconds = time.perf_counter() - input_started
    _update_progress(
        progress_path, status="running", stage="stage1",
        workers=workers, repeat=repeat, completed_units=0,
    )
    stage1_jobs = [
        _task_job(
            workload=workload, fold=fold, candidate=candidate,
            stage="rf_proxy_screening_fit", seed=RF_BROAD_SEED,
            n_estimators=RF_SCREENING_N_ESTIMATORS,
        )
        for fold in folds for candidate in candidates
    ]
    if len(stage1_jobs) != len(folds) * 72:
        raise ContractError("RF canary Stage 1 task count differs")
    stage1, stage1_resource = _execute_jobs(stage1_jobs, workers)
    by_candidate: dict[str, list[float]] = {
        str(item["candidate_id"]): [] for item in candidates
    }
    for item in stage1:
        by_candidate[str(item["candidate_id"])].extend(item["daily_rankic"])
    ranking_started = time.perf_counter()
    decision = rank_random_forest_screening(
        by_candidate,
        [str(item["candidate_id"]) for item in candidates],
        selection_context=workload["selection_context"],
        fold_inventory_hash=str(workload["fold_inventory_hash"]),
        screening_contract_hash=str(workload["screening_contract_logical_hash"]),
        input_hashes=workload["input_hashes"],
    )
    ranking_seconds = time.perf_counter() - ranking_started
    advanced_set = set(decision["advanced_candidate_ids"])
    advanced = tuple(
        item for item in candidates if item["candidate_id"] in advanced_set
    )
    if len(advanced) != 18:
        raise ContractError("RF canary Stage 2 candidate count differs")
    _update_progress(
        progress_path, status="running", stage="stage2_broad",
        workers=workers, repeat=repeat, completed_units=len(stage1),
        screening_decision_hash=decision["screening_decision_hash"],
    )
    broad_jobs = [
        _task_job(
            workload=workload, fold=fold, candidate=candidate,
            stage="rf_inner_broad_fit", seed=RF_BROAD_SEED,
            n_estimators=RF_EXACT_N_ESTIMATORS,
            decision_hash=decision["screening_decision_hash"],
        )
        for fold in folds for candidate in advanced
    ]
    broad, broad_resource = _execute_jobs(broad_jobs, workers)
    broad_daily: dict[str, list[float]] = {
        str(item["candidate_id"]): [] for item in advanced
    }
    predictions: dict[tuple[str, str, int], np.ndarray] = {}
    for item in broad:
        broad_daily[item["candidate_id"]].extend(item["daily_rankic"])
        predictions[(item["candidate_id"], item["fold_id"], RF_BROAD_SEED)] = item[
            "prediction"
        ]
    promotion_started = time.perf_counter()
    promoted_ids = select_broad_candidates(
        broad_daily, tuple(item["candidate_id"] for item in advanced),
    )
    promotion_decision_seconds = time.perf_counter() - promotion_started
    promoted_set = set(promoted_ids)
    promoted = tuple(item for item in advanced if item["candidate_id"] in promoted_set)
    if len(promoted) < 5:
        raise ContractError("RF canary exact promotion produced fewer than top five")
    _update_progress(
        progress_path, status="running", stage="stage2_promotion",
        workers=workers, repeat=repeat,
        completed_units=len(stage1) + len(broad),
    )
    promotion_jobs = [
        _task_job(
            workload=workload, fold=fold, candidate=candidate,
            stage="rf_promoted_seed_refit", seed=seed,
            n_estimators=RF_EXACT_N_ESTIMATORS,
            decision_hash=decision["screening_decision_hash"],
        )
        for fold in folds for candidate in promoted for seed in RF_SEEDS[1:]
    ]
    promotion, promotion_resource = _execute_jobs(promotion_jobs, workers)
    for item in promotion:
        predictions[(item["candidate_id"], item["fold_id"], item["seed"])] = item[
            "prediction"
        ]
    final_daily: dict[str, list[float]] = {item["candidate_id"]: [] for item in promoted}
    ensemble_hashes: dict[str, dict[str, str]] = {}
    reducer_started = time.perf_counter()
    for candidate in promoted:
        candidate_id = candidate["candidate_id"]
        ensemble_hashes[candidate_id] = {}
        for fold in folds:
            fold_id = fold["fold_id"]
            ensemble = np.mean(
                [predictions[(candidate_id, fold_id, seed)] for seed in RF_SEEDS],
                axis=0,
            )
            _, _, row_dates, raw_return = _load_context(fold["validation_context"])
            final_daily[candidate_id].extend(
                _daily_values(ensemble, raw_return, row_dates)
            )
            ensemble_hashes[candidate_id][fold_id] = random_forest_prediction_hash(
                ensemble
            )
    selection = select_final_candidate(
        final_daily, tuple(item["candidate_id"] for item in promoted),
    )
    reducer_seconds = time.perf_counter() - reducer_started
    selected = next(
        item for item in promoted
        if item["candidate_id"] == selection["selected_candidate_id"]
    )
    refit_jobs = [
        _task_job(
            workload=workload, fold=fold, candidate=selected,
            stage="rf_outer_oof_refit", seed=seed,
            n_estimators=RF_EXACT_N_ESTIMATORS, compute_oob=True,
            decision_hash=decision["screening_decision_hash"],
        )
        for fold in (outer_refit,) for seed in RF_SEEDS
    ]
    _update_progress(
        progress_path, status="running", stage="stage2_refit",
        workers=workers, repeat=repeat,
        completed_units=len(stage1) + len(broad) + len(promotion),
    )
    refit, refit_resource = _execute_jobs(refit_jobs, workers)
    refit_predictions: dict[str, str] = {}
    for fold in (outer_refit,):
        values = [
            item["prediction"] for item in refit
            if item["fold_id"] == fold["fold_id"]
        ]
        refit_predictions[fold["fold_id"]] = random_forest_prediction_hash(
            np.mean(values, axis=0)
        )
    stage2_rows = [*broad, *promotion, *refit]
    stage2_tree_hash = logical_hash([
        {
            "task_id": item["task_id"],
            "tree_structure_hash": item["tree_structure_hash"],
        } for item in stage2_rows
    ])
    stage2_prediction_hash = logical_hash({
        "promotion_ensemble": ensemble_hashes,
        "selected_refit_ensemble": refit_predictions,
    })
    stage2_selection = {
        **selection,
        "promoted_candidate_ids": list(promoted_ids),
        "promotion_hash": logical_hash(list(promoted_ids)),
        "selected_candidate_id": selected["candidate_id"],
        "ensemble_prediction_hashes": ensemble_hashes,
        "selected_refit_prediction_hashes": refit_predictions,
    }
    stage2_selection_hash = logical_hash(stage2_selection)
    selection_universe_hash = random_forest_selection_universe_hash(
        {workload["selection_context"]["context_id"]: decision},
        study_identity=str(workload["study_identity"]),
    )
    resource_record = {
        "input_assembly_seconds": input_seconds,
        "stage1": stage1_resource,
        "ranking_reducer_seconds": ranking_seconds,
        "stage2_broad": broad_resource,
        "promotion_decision_seconds": promotion_decision_seconds,
        "stage2_promotion": promotion_resource,
        "seed_reducer_and_selection_seconds": reducer_seconds,
        "stage2_selected_refit": refit_resource,
        "serialization_ipc_included_in_stage_walls": True,
        "full_canary_wall_seconds": time.perf_counter() - case_started,
    }
    result = {
        "schema_version": "intraday_ml_rf_screening_canary_case_v1",
        "status": "complete",
        "business_run_revision": expected_revision,
        "workers": workers,
        "repeat": repeat,
        "workload_manifest_path": str(workload_path.resolve()),
        "manifest_hash": expected_workload_sha256,
        "study_identity": workload["study_identity"],
        "candidate_table_logical_hash": workload["candidate_table_logical_hash"],
        "design_contract_logical_hash": workload["design_contract_logical_hash"],
        "protocol_contract_logical_hash": workload["protocol_contract_logical_hash"],
        "screening_contract_logical_hash": workload[
            "screening_contract_logical_hash"
        ],
        "input_hashes": workload["input_hashes"],
        "selection_universe_hash": selection_universe_hash,
        "stage1": {
            **decision,
            "task_count": len(stage1),
            "completion_hash": logical_hash([item["task_id"] for item in stage1]),
            "failure_hash": logical_hash([]),
        },
        "stage2": {
            "candidate_count": 18,
            "candidate_ids": [item["candidate_id"] for item in advanced],
            "broad_task_count": len(broad),
            "promoted_candidate_ids": list(promoted_ids),
            "promotion_task_count": len(promotion),
            "refit_task_count": len(refit),
            "prediction_hash": stage2_prediction_hash,
            "tree_structure_hash": stage2_tree_hash,
            "tree_structure_record_count": len(stage2_rows),
            "selection": stage2_selection,
            "selection_hash": stage2_selection_hash,
            "oob_delayed_to_selected_refit": True,
            "oob_prediction_hashes": [
                item["oob_prediction_hash"] for item in refit
            ],
        },
        "resource": resource_record,
        "completed_hash": logical_hash({
            "stage1": decision["screening_decision_hash"],
            "stage2_prediction": stage2_prediction_hash,
            "stage2_tree": stage2_tree_hash,
            "stage2_selection": stage2_selection_hash,
        }),
        "failed_hash": logical_hash([]),
        "failures": [],
        "prediction_tolerance": {"atol": 1e-10, "rtol": 1e-8},
        "restricted_label_roles_opened": [],
        "old_parent_reused": False,
        "eligible_as_parent": False,
        "parent_eligibility": "canary_not_parent",
        "compatible_with_intraday_ml_exact_contract_v1": False,
        "thread_environment": {name: os.environ.get(name) for name in THREAD_ENVIRONMENT},
        "scratch_orphans": [],
    }
    scratch_orphans = [str(path) for path in scratch_root.iterdir()]
    if scratch_orphans:
        raise ContractError(f"RF canary scratch contains orphan artifacts: {scratch_orphans}")
    _write_new_json(result_path, result)
    _update_progress(
        progress_path, status="complete", stage="complete", workers=workers,
        repeat=repeat, completed_units=(
            len(stage1) + len(broad) + len(promotion) + len(refit)
        ), result_path=str(result_path.resolve()),
    )
    return result


def _quantile(values: Sequence[float], probability: float) -> float:
    return float(np.quantile(np.asarray(values, dtype=np.float64), probability, method="linear"))


def _guard_record(pointer: Path, expected_revision: str) -> dict[str, Any]:
    target = Path(pointer.read_text(encoding="utf-8").strip())
    if not target.is_file():
        raise ContractError("RF canary guard manifest target is absent")
    guard = json.loads(target.read_text(encoding="utf-8"))
    usage = guard.get("resource_usage", {})
    event_keys = ("high", "max", "oom", "oom_kill", "oom_group_kill")
    scope_events = guard.get("scope", {}).get("events_delta", {})
    parent_events = guard.get("parent_slice", {}).get("events_delta", {})
    checks = {
        "exit_zero": guard.get("exit_code") == 0,
        "revision_match": guard.get("git_revision") == expected_revision,
        "memory_events_zero": all(
            int(scope_events.get(key, 0)) == 0
            and int(parent_events.get(key, 0)) == 0
            for key in event_keys
        ),
        "swap_zero": int(usage.get("swap_peak_bytes", -1)) == 0,
        "cpu_throttling_zero": float(usage.get("cpu_throttled_seconds", -1.0)) == 0.0,
        "watchdog_clear": guard.get("watchdog", {}).get("triggered") is False,
        "not_killed": guard.get("killed_by_guard") is False,
    }
    return {
        "pointer_path": str(pointer.resolve()),
        "pointer_sha256": sha256_file(pointer),
        "path": str(target.resolve()),
        "sha256": sha256_file(target),
        "checks": checks,
        "pass": all(checks.values()),
        "wall_seconds": float(usage.get("wall_seconds", 0.0)),
        "cpu_usage_seconds": float(usage.get("cpu_usage_seconds", 0.0)),
        "average_effective_cores": float(usage.get("average_effective_cores", 0.0)),
        "memory_peak_bytes": int(usage.get("memory_peak_bytes", 0)),
        "parent_memory_peak_bytes": int(
            guard.get("parent_slice", {}).get("peak_bytes", 0)
        ),
        "swap_peak_bytes": int(usage.get("swap_peak_bytes", 0)),
        "cpu_throttled_seconds": float(usage.get("cpu_throttled_seconds", 0.0)),
        "scope_events_delta": scope_events,
        "parent_events_delta": parent_events,
    }


def _case_identity(case: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "stage1_score_hash": case["stage1"]["score_hash"],
        "stage1_ranking_hash": case["stage1"]["ranking_hash"],
        "stage1_promotion_hash": case["stage1"]["promotion_hash"],
        "advanced_candidate_ids": case["stage1"]["advanced_candidate_ids"],
        "stage2_prediction_hash": case["stage2"]["prediction_hash"],
        "stage2_tree_structure_hash": case["stage2"]["tree_structure_hash"],
        "stage2_selection_hash": case["stage2"]["selection_hash"],
        "selected_candidate_id": case["stage2"]["selection"]["selected_candidate_id"],
        "completed_hash": case["completed_hash"],
        "failed_hash": case["failed_hash"],
    }


def _stage_summary(cases: Sequence[Mapping[str, Any]], key: str) -> dict[str, Any]:
    walls = [float(case["resource"][key]["wall_seconds"]) for case in cases]
    cpus = [float(case["resource"][key]["sum_task_cpu_seconds"]) for case in cases]
    return {
        "observations": walls,
        "p50_wall_seconds": float(statistics.median(walls)),
        "p90_wall_seconds": _quantile(walls, 0.90),
        "p50_cpu_seconds": float(statistics.median(cpus)),
        "p90_cpu_seconds": _quantile(cpus, 0.90),
    }


def _expected_canary_task_counts(
    workload: Mapping[str, Any], *, promoted_count: int,
) -> dict[str, int]:
    inner_fold_count = len(tuple(workload.get("folds", ())))
    if inner_fold_count != 3:
        raise ContractError("RF canary finalizer requires all three frozen inner folds")
    stage1 = inner_fold_count * RF_SCREENING_CANDIDATE_COUNT
    stage2_broad = inner_fold_count * RF_SCREENING_ADVANCE_COUNT
    stage2_promotion = inner_fold_count * promoted_count * (len(RF_SEEDS) - 1)
    stage2_selected_refit = len(RF_SEEDS)
    return {
        "inner_fold_count": inner_fold_count,
        "stage1": stage1,
        "stage2_broad": stage2_broad,
        "stage2_promotion": stage2_promotion,
        "stage2_selected_refit": stage2_selected_refit,
        "stage1_trees": stage1 * RF_SCREENING_N_ESTIMATORS,
        "stage2_trees": (
            stage2_broad + stage2_promotion + stage2_selected_refit
        ) * RF_EXACT_N_ESTIMATORS,
    }


def finalize_canary_calibration(
    *,
    repo: Path,
    workload_path: Path,
    case_result_paths: Sequence[Path],
    guard_pointer_paths: Sequence[Path],
    output_root: Path,
    expected_revision: str,
) -> dict[str, Any]:
    """Validate repeated cases and create the immutable review-gate evidence set."""

    _git_identity(repo, expected_revision)
    if len(case_result_paths) != len(guard_pointer_paths):
        raise ContractError("RF canary case/guard inventory is unaligned")
    workload = json.loads(workload_path.read_text(encoding="utf-8"))
    workload_sha = sha256_file(workload_path)
    cases = [json.loads(path.read_text(encoding="utf-8")) for path in case_result_paths]
    guards = [
        _guard_record(path, expected_revision) for path in guard_pointer_paths
    ]
    if not cases or any(
        case.get("schema_version") != "intraday_ml_rf_screening_canary_case_v1"
        or case.get("status") != "complete"
        or case.get("business_run_revision") != expected_revision
        or case.get("manifest_hash") != workload_sha
        or case.get("study_identity") != workload["study_identity"]
        or case.get("screening_contract_logical_hash")
        != workload["screening_contract_logical_hash"]
        or case.get("restricted_label_roles_opened") != []
        or case.get("old_parent_reused") is not False
        or case.get("eligible_as_parent") is not False
        or case.get("failures") != []
        for case in cases
    ):
        raise ContractError("RF canary case identity or failure boundary differs")
    by_workers = {
        workers: sorted(
            (case for case in cases if int(case["workers"]) == workers),
            key=lambda item: int(item["repeat"]),
        ) for workers in (10, 12)
    }
    if any(len(by_workers[workers]) < 2 for workers in (10, 12)):
        raise ContractError("RF canary requires two repeats for both 10 and 12 workers")
    canonical_identity = _case_identity(cases[0])
    numerical_equal = all(_case_identity(case) == canonical_identity for case in cases)
    promoted_count = len(cases[0]["stage2"]["promoted_candidate_ids"])
    expected_counts = _expected_canary_task_counts(
        workload, promoted_count=promoted_count,
    )
    stage1_counts = all(
        case["stage1"]["candidate_count"] == 72
        and case["stage1"]["advance_count"] == 18
        and len(case["stage1"]["advanced_candidate_ids"]) == 18
        and len(case["stage1"]["rejected_candidate_ids"]) == 54
        and case["stage1"]["task_count"] == expected_counts["stage1"]
        and case["stage1"]["seed"] == RF_BROAD_SEED
        and case["stage1"]["n_estimators"] == RF_SCREENING_N_ESTIMATORS
        for case in cases
    )
    stage2_counts = all(
        case["stage2"]["candidate_count"] == 18
        and case["stage2"]["broad_task_count"] == expected_counts["stage2_broad"]
        and case["stage2"]["promotion_task_count"]
        == expected_counts["stage2_promotion"]
        and case["stage2"]["refit_task_count"]
        == expected_counts["stage2_selected_refit"]
        and case["stage2"]["tree_structure_record_count"]
        == (
            case["stage2"]["broad_task_count"]
            + case["stage2"]["promotion_task_count"]
            + case["stage2"]["refit_task_count"]
        )
        and case["stage2"]["oob_delayed_to_selected_refit"] is True
        and all(case["stage2"]["oob_prediction_hashes"])
        for case in cases
    )
    medians = {
        workers: statistics.median(
            float(case["resource"]["full_canary_wall_seconds"])
            for case in by_workers[workers]
        ) for workers in (10, 12)
    }
    twelve_gain = (medians[10] - medians[12]) / medians[10]
    repeat_order = [
        float(left["resource"]["full_canary_wall_seconds"])
        >= float(right["resource"]["full_canary_wall_seconds"])
        for left, right in zip(by_workers[10], by_workers[12], strict=False)
    ]
    ordering_consistent = len(set(repeat_order)) == 1
    if not ordering_consistent and any(len(by_workers[w]) < 3 for w in (10, 12)):
        raise ContractError("RF worker ordering is inconsistent; third repeats are required")
    selected_workers = 12 if twelve_gain >= 0.05 else 10
    selected_cases = by_workers[selected_workers]
    guard_pass = all(item["pass"] for item in guards)
    comparison = {
        "schema_version": "intraday_ml_rf_screening_calibration_comparison_v1",
        "status": "pass" if numerical_equal and guard_pass else "failed",
        "business_run_revision": expected_revision,
        "workload_manifest_sha256": workload_sha,
        "observational_comparison_only": True,
        "controlled_dimensions": {
            "revision": expected_revision,
            "workload": workload["workload_logical_hash"],
            "input_hashes": workload["input_hashes"],
            "fold_inventory_hash": workload["fold_inventory_hash"],
            "seed": RF_BROAD_SEED,
            "numerical_contract": workload["numerical_contract_logical_hash"],
            "rf_n_jobs": 1,
            "library_threads": 1,
        },
        "changed_dimension": "outer_process_workers",
        "cases": [
            {
                "path": str(path.resolve()), "sha256": sha256_file(path),
                "workers": case["workers"], "repeat": case["repeat"],
                "full_canary_wall_seconds": case["resource"]["full_canary_wall_seconds"],
                "identity": _case_identity(case), "guard": guard,
            }
            for path, case, guard in zip(
                case_result_paths, cases, guards, strict=True,
            )
        ],
        "median_wall_seconds": {str(key): value for key, value in medians.items()},
        "worker_12_median_gain_fraction": twelve_gain,
        "five_percent_rule": "select_12_only_if_median_gain_at_least_0.05",
        "repeat_ordering_consistent": ordering_consistent,
        "selected_outer_process_workers": selected_workers,
        "numerical_hashes_equal": numerical_equal,
        "stage1_repeat_ranking_and_advancement_equal": numerical_equal,
        "prediction_tolerance_passed": numerical_equal,
        "tree_structure_validation_passed": numerical_equal and stage2_counts,
        "restricted_label_roles_opened": [],
    }
    comparison_path = output_root / "CALIBRATION_COMPARISON.json"
    _write_new_json(comparison_path, comparison)
    guard_peaks = [item["memory_peak_bytes"] for item in guards]
    environment_source = Path(
        workload["prompt10_evidence"]["resource_environment_path"]
    )
    environment = {
        "schema_version": "intraday_ml_rf_screening_resource_environment_v1",
        "business_run_revision": expected_revision,
        "prompt10_environment": json.loads(environment_source.read_text(encoding="utf-8")),
        "prompt10_environment_path": str(environment_source.resolve()),
        "prompt10_environment_sha256": sha256_file(environment_source),
        "thread_environment": {name: os.environ.get(name) for name in THREAD_ENVIRONMENT},
        "guards": guards,
        "gpu_used_by_business_workload": False,
        "restricted_label_roles_opened": [],
    }
    environment_path = output_root / "RESOURCE_ENVIRONMENT.json"
    _write_new_json(environment_path, environment)
    selected_walls = [
        float(case["resource"]["full_canary_wall_seconds"])
        for case in selected_cases
    ]
    resource_plan = {
        "schema_version": "intraday_ml_rf_screening_resource_plan_v1",
        "status": "calibration_selected_not_production_default",
        "business_run_revision": expected_revision,
        "workload_manifest_sha256": workload_sha,
        "selected_outer_process_workers": selected_workers,
        "selection_rule": "median; choose_10_when_12_gain_below_5_percent",
        "observed_selected_p50_wall_seconds": statistics.median(selected_walls),
        "observed_selected_p90_wall_seconds": _quantile(selected_walls, 0.90),
        "rf_n_jobs": 1,
        "library_threads": 1,
        "nested_parallelism": False,
        "guard_memory_max": "100G",
        "worker_15_16_tested": False,
        "worker_14_tested": False,
        "production_default_changed": False,
        "restricted_label_roles_opened": [],
    }
    resource_plan_path = output_root / "RESOURCE_PLAN.json"
    _write_new_json(resource_plan_path, resource_plan)
    stage1_summary = _stage_summary(selected_cases, "stage1")
    stage2_broad_summary = _stage_summary(selected_cases, "stage2_broad")
    stage2_promotion_summary = _stage_summary(selected_cases, "stage2_promotion")
    refit_summary = _stage_summary(selected_cases, "stage2_selected_refit")
    stage1_cpu_per_tree = (
        stage1_summary["p50_cpu_seconds"] / expected_counts["stage1_trees"]
    )
    exact_cpu = (
        stage2_broad_summary["p50_cpu_seconds"]
        + stage2_promotion_summary["p50_cpu_seconds"]
        + refit_summary["p50_cpu_seconds"]
    )
    exact_trees = expected_counts["stage2_trees"]
    exact_cpu_per_tree = exact_cpu / exact_trees
    formal_stage1_trees = 7 * 3 * 72 * 100
    formal_stage2_trees = (
        7 * 3 * 18 * 500
        + 7 * 3 * promoted_count * 2 * 500
        + 7 * 3 * 500
    )
    rf_cpu_mechanical = (
        formal_stage1_trees * stage1_cpu_per_tree
        + formal_stage2_trees * exact_cpu_per_tree
    )
    rf_wall_mechanical = rf_cpu_mechanical / selected_workers
    cost_model = {
        "schema_version": "intraday_ml_rf_screening_cost_model_v1",
        "status": "complete",
        "business_run_revision": expected_revision,
        "measurement_scope": "Prompt10 frozen real RF confirmation contexts",
        "measured": {
            "stage1_canary": stage1_summary,
            "stage2_canary_broad": stage2_broad_summary,
            "stage2_canary_promotion": stage2_promotion_summary,
            "stage2_canary_selected_refit": refit_summary,
            "ranking_reducer_overhead_seconds": [
                case["resource"]["ranking_reducer_seconds"] for case in selected_cases
            ],
            "promotion_decision_overhead_seconds": [
                case["resource"]["promotion_decision_seconds"] for case in selected_cases
            ],
            "seed_reducer_selection_overhead_seconds": [
                case["resource"]["seed_reducer_and_selection_seconds"]
                for case in selected_cases
            ],
            "input_assembly_seconds": [
                case["resource"]["input_assembly_seconds"] for case in selected_cases
            ],
            "full_rf_canary": {
                "observations": selected_walls,
                "p50_seconds": statistics.median(selected_walls),
                "p90_seconds": _quantile(selected_walls, 0.90),
            },
            "rss": {
                "guard_p50_bytes": int(statistics.median(guard_peaks)),
                "guard_p95_bytes": int(_quantile(guard_peaks, 0.95)),
                "guard_peak_bytes": max(guard_peaks),
            },
            "effective_cores": [item["average_effective_cores"] for item in guards],
            "last_ten_percent_utilization_observations": [
                case["resource"]["stage2_selected_refit"][
                    "last_ten_percent_task_effective_cores"
                ] for case in selected_cases
            ],
        },
        "mechanical_extrapolations": {
            "rf_only": {
                "basis": "measured per-tree CPU by Stage 1 and exact Stage 2 component",
                "formal_stage1_tree_fits": formal_stage1_trees,
                "formal_stage2_tree_fits": formal_stage2_trees,
                "cpu_seconds": rf_cpu_mechanical,
                "idealized_wall_seconds_at_selected_workers": rf_wall_mechanical,
                "p50_hours": rf_wall_mechanical / 3600.0,
                "p90_hours": None,
                "not_a_candidate_ratio_multiplication_of_prompt10_20_6179h": True,
            },
            "complete_development": {
                "p50_hours": None,
                "p90_hours": None,
                "executed": False,
                "reason": "non-RF full-scale and integration overhead are not measured under the new study identity",
            },
        },
        "fixed_non_scaling_overhead": [
            "input assembly", "ranking reducer", "promotion reducer", "selection serialization",
        ],
        "uncovered_overhead": [
            "full Development data assembly", "cross-family scheduler contention",
            "downstream diagnosis portfolio attribution and PBO stages",
        ],
        "uncertainty": [
            "canary contexts are Prompt 10 frozen calibration contexts, not a complete Development run",
            "two-repeat p90 values are descriptive interpolations",
            "mechanical wall assumes full selected-worker utilization",
        ],
        "twelve_hour_target_verdict": "insufficient_evidence",
        "restricted_label_roles_opened": [],
    }
    cost_path = output_root / "COST_MODEL.json"
    _write_new_json(cost_path, cost_model)
    advance_checks = {
        "new_contract_identity_complete": all(
            len(str(workload[key])) == 64 for key in (
                "candidate_table_logical_hash", "design_contract_logical_hash",
                "protocol_contract_logical_hash", "screening_contract_logical_hash",
                "study_identity",
            )
        ),
        "stage1_72_to_18": stage1_counts,
        "nested_screening_no_restricted_labels": all(
            case["restricted_label_roles_opened"] == [] for case in cases
        ),
        "repeat_ranking_and_advancement_equal": numerical_equal,
        "stage2_prediction_tree_selection_equal": numerical_equal and stage2_counts,
        "legacy_parents_rejected": all(case["old_parent_reused"] is False for case in cases),
        "all_guards_pass": guard_pass,
        "no_oom_swap_throttling": guard_pass,
        "resource_repeat_rule_pass": ordering_consistent or all(
            len(by_workers[w]) >= 3 for w in (10, 12)
        ),
        "full_validator_pass": comparison["status"] == "pass",
        "checkout_clean_at_revision": True,
    }
    advance = all(advance_checks.values())
    review = {
        "schema_version": "intraday_ml_rf_screening_step_review_v1",
        "business_run_revision": expected_revision,
        "RESEARCH_CONTRACT_REVIEW": "advance" if advance else "repair_and_recheck",
        "TWELVE_HOUR_TARGET_VERDICT": "insufficient_evidence",
        "READY_FOR_FORMAL_RUN_DECISION": advance,
        "FORMAL_RUN_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
        "READY_FOR_WORKTREE_CLEANUP": False,
        "acceptance_checks": advance_checks,
        "selected_outer_process_workers": selected_workers,
        "production_default_changed": False,
        "eligible_as_parent": False,
        "parent_eligibility": "calibration_canary_not_parent",
        "restricted_label_roles_opened": [],
    }
    review_path = output_root / "STEP_REVIEW.json"
    _write_new_json(review_path, review)
    numerical_path = output_root / "NUMERICAL_EQUIVALENCE.md"
    if numerical_path.exists():
        raise ContractError("immutable numerical equivalence report already exists")
    numerical_path.write_text(
        "# Two-stage RF numerical equivalence\n\n"
        f"- Revision: `{expected_revision}`\n"
        "- Stage 1 candidate inventory: 72; deterministic advancement: 18.\n"
        f"- Repeated ranking/advancement hashes equal: `{numerical_equal}`.\n"
        f"- Stage 2 prediction hashes equal within the frozen tolerance: `{numerical_equal}`.\n"
        f"- Stage 2 tree-structure and selection hashes equal: `{numerical_equal and stage2_counts}`.\n"
        "- OOB was computed only for selected refit tasks.\n"
        "- Final and Bridge label capabilities remained closed.\n"
        "- This is observational calibration evidence, not a causal A/B claim.\n",
        encoding="utf-8",
    )
    canary_result = {
        "schema_version": "intraday_ml_rf_screening_canary_result_v1",
        "status": "complete" if advance else "failed",
        "business_run_revision": expected_revision,
        "manifest_hash": workload_sha,
        "study_identity": workload["study_identity"],
        "candidate_table_logical_hash": workload["candidate_table_logical_hash"],
        "design_contract_logical_hash": workload["design_contract_logical_hash"],
        "protocol_contract_logical_hash": workload["protocol_contract_logical_hash"],
        "screening_contract_logical_hash": workload[
            "screening_contract_logical_hash"
        ],
        "selection_universe_hash": cases[0]["selection_universe_hash"],
        "input_hashes": workload["input_hashes"],
        "stage1_candidate_count": 72,
        "stage2_candidate_count": 18,
        "artifact_completeness_passed": True,
        "prediction_tolerance_passed": numerical_equal,
        "tree_structure_validation_passed": numerical_equal and stage2_counts,
        "selection_validation_passed": numerical_equal,
        "validator_passed": advance,
        "guard_exit_code": 0 if guard_pass else 2,
        "failures": [] if advance else [
            key for key, passed in advance_checks.items() if not passed
        ],
        "old_parent_reused": False,
        "compatible_with_intraday_ml_exact_contract_v1": False,
        "restricted_label_roles_opened": [],
        "eligible_as_parent": False,
        "parent_eligibility": "canary_not_parent",
        "formal_run_authorized": False,
        "final_label_capability_open": False,
        "comparison_path": str(comparison_path.resolve()),
        "comparison_sha256": sha256_file(comparison_path),
        "step_review_path": str(review_path.resolve()),
        "step_review_sha256": sha256_file(review_path),
    }
    result_path = output_root / "RF_SCREENING_CANARY_RESULT.json"
    _write_new_json(result_path, canary_result)
    evidence_files = [
        output_root / "RF_SCREENING_CONTRACT.json", workload_path,
        environment_path, resource_plan_path, cost_path, comparison_path,
        numerical_path, review_path, result_path, *case_result_paths,
        *(Path(item["path"]) for item in guards),
    ]
    if any(not path.is_file() for path in evidence_files):
        raise ContractError("RF canary evidence inventory is incomplete")
    evidence_root = output_root / "evidence"
    evidence_root.mkdir(parents=True, exist_ok=True)
    sums_path = evidence_root / "SHA256SUMS"
    if sums_path.exists():
        raise ContractError("immutable RF canary SHA256SUMS already exists")
    sums_path.write_text(
        "".join(f"{sha256_file(path)}  {path.resolve()}\n" for path in evidence_files),
        encoding="utf-8",
    )
    return {
        "status": "complete" if advance else "failed",
        "review": review,
        "comparison_path": str(comparison_path.resolve()),
        "cost_model_path": str(cost_path.resolve()),
        "resource_plan_path": str(resource_plan_path.resolve()),
        "step_review_path": str(review_path.resolve()),
        "result_path": str(result_path.resolve()),
        "sha256sums_path": str(sums_path.resolve()),
    }
