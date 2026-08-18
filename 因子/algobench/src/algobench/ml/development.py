"""Formal manifest-driven Development dataset and protocol execution."""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
from datetime import date
import gc
import json
import multiprocessing as mp
import os
from pathlib import Path
from dataclasses import dataclass
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from .artifacts import atomic_write_json, atomic_write_npz, sha256_file
from .contracts import ContractError, logical_hash
from .deterministic_reducer import DeterministicReducer, commit_task_shard, load_task_shard
from .execution_contracts import TaskSpec, cohort_resource_policy
from .task_graph import TaskGraph
from .bootstrap import paired_one_se
from .linear_models import (
    ELASTIC_FRACTIONS, ELASTIC_L1_RATIOS, LASSO_FRACTIONS, RIDGE_LAMBDAS, LinearFit,
    fit_coordinate_descent_path, fit_coordinate_descent_path_candidates,
    fit_weighted_ridge_path,
)
from .metrics import daily_rankic
from .model_adapters import (
    AutoencoderRepresentationCache, PCARepresentationCache, PSplineDesignCache,
    SparsePrecomputeCache,
    CandidateFailure, CheckpointGroupResult, PredictiveCandidate,
    checkpoint_group_key, fit_checkpoint_group_result, render_predictive_candidates,
)
from .random_forest_execution import (
    random_forest_prediction_hash,
    random_forest_tree_structure_hash,
    rank_random_forest_screening,
)
from .random_forest_screening import (
    RF_BROAD_SEED,
    RF_SCREENING_CANDIDATE_COUNT,
    RF_SCREENING_N_ESTIMATORS,
    random_forest_proxy_task_identity,
    random_forest_selection_universe_hash,
    random_forest_stage2_run_identity,
    validate_random_forest_screening_contract,
)
from .orchestration import materialize_task_inventory
from .splits import Fold, inner_walk_forward, outer_walk_forward, validate_accepted_dates
from .weights import date_balanced_decay_weights
from .autoencoders import (
    fit_conditional_autoencoder, prepare_conditional_ae_data,
)
from .ipca import fit_ipca, prepare_ipca_statistics
from .structural import (
    align_components, equal_date_structural_weights, fit_structural_ica,
    weighted_correlation_clusters, weighted_pca,
)
from .portfolio import (
    continuous_rank_weights, cross_day_weight_churn, decile_returns,
    gross_signal_return, intraday_round_trip_gross_turnover,
)


HALF_LIVES = (120, 60, 40, 20)


# Forked structural-diagnosis workers read these immutable arrays copy-on-write.
# The production host is frozen to Linux; the thread fallback keeps unit tests
# and diagnostic use portable without serializing an 800 MiB panel per task.
_STRUCTURAL_FEATURES: np.ndarray | None = None
_STRUCTURAL_RETURNS: np.ndarray | None = None
_STRUCTURAL_DATE_CODES: np.ndarray | None = None
_STRUCTURAL_ICA_WHITENED: np.ndarray | None = None
_STRUCTURAL_IPCA_STATISTICS: Any | None = None


def _fit_structural_cpu_unit(kind: str, dimension: int, seed: int | None) -> Any:
    started = time.perf_counter()
    features = _STRUCTURAL_FEATURES
    returns = _STRUCTURAL_RETURNS
    codes = _STRUCTURAL_DATE_CODES
    if features is None or returns is None or codes is None:
        raise ContractError("structural worker immutable panel is absent")
    if kind == "ica":
        if seed is None or _STRUCTURAL_ICA_WHITENED is None:
            raise ContractError("structural ICA worker inputs are absent")
        result = fit_structural_ica(
            features, codes, dimension=dimension, seed=seed,
            whitened_features=_STRUCTURAL_ICA_WHITENED,
            return_sources=False,
        )
    elif kind == "ipca":
        if seed is not None or _STRUCTURAL_IPCA_STATISTICS is None:
            raise ContractError("structural IPCA worker inputs differ")
        result = fit_ipca(
            features, returns, codes, dimension=dimension,
            statistics=_STRUCTURAL_IPCA_STATISTICS,
        )
    else:
        raise ContractError(f"unknown structural CPU work kind: {kind}")
    return result, time.perf_counter() - started


def _parse_dates(values: Sequence[str]) -> tuple[date, ...]:
    try:
        return tuple(date.fromisoformat(str(value)) for value in values)
    except ValueError as exc:
        raise ContractError("dataset manifest contains an invalid date") from exc


def _fold_payload(fold: Fold, *, outer_fold_id: str | None = None) -> dict[str, Any]:
    payload = fold.manifest()
    payload["train_dates"] = [item.isoformat() for item in fold.train_dates]
    payload["validation_dates"] = [item.isoformat() for item in fold.validation_dates]
    if outer_fold_id is not None:
        payload["outer_fold_id"] = outer_fold_id
    return payload


def build_nested_fold_manifest(accepted_dates: Sequence[str]) -> dict[str, Any]:
    parsed = _parse_dates(accepted_dates)
    role_counts = validate_accepted_dates(parsed)
    development = tuple(item for item in parsed if item <= date(2026, 3, 20))
    if len(development) != 292:
        raise ContractError(f"Development date count must be 292, got {len(development)}")
    outer = outer_walk_forward(development)
    inner = [
        _fold_payload(fold, outer_fold_id=outer_fold.fold_id)
        for outer_fold in outer
        for fold in inner_walk_forward(outer_fold.train_dates)
    ]
    oof_dates = [item.isoformat() for fold in outer for item in fold.validation_dates]
    expected_oof = [item.isoformat() for item in development[180:]]
    if oof_dates != expected_oof or len(set(oof_dates)) != len(oof_dates):
        raise ContractError("Development Outer OOF coverage differs")
    result = {
        "schema_version": "intraday_ml_nested_folds_v1",
        "accepted_date_count": len(parsed), "role_counts": role_counts,
        "development_date_count": len(development),
        "outer_folds": [_fold_payload(fold) for fold in outer],
        "inner_folds": inner, "outer_oof_dates": oof_dates,
        "purge_days": 0, "embargo_days": 0, "gap_days": 0,
    }
    result["logical_sha256"] = logical_hash(result)
    return result


def _virtual_shard(root: Path, value: str) -> Path:
    return root / f"date={value}.parquet"


def validate_development_dataset(
    manifest: Mapping[str, Any],
    *,
    feature_root: Path,
    label_root: Path,
) -> tuple[dict[str, int], dict[str, int]]:
    feature_ids = list(manifest.get("feature_ids", []))
    dates = list(manifest.get("development_dates", []))
    if len(feature_ids) != 127 or len(dates) != 292:
        raise ContractError("Development feature/date inventory differs")
    declared_x = {item["date"]: item for item in manifest.get("transformed_feature_shards", [])}
    declared_y = {item["date"]: item for item in manifest.get("development_label_shards", [])}
    if set(declared_x) != set(manifest.get("accepted_dates", [])) or set(declared_y) != set(dates):
        raise ContractError("dataset shard inventory differs")
    row_counts: dict[str, int] = {}
    eligible_counts: dict[str, int] = {}
    for value in dates:
        x_path, y_path = _virtual_shard(feature_root, value), _virtual_shard(label_root, value)
        if not x_path.is_file() or not y_path.is_file():
            raise ContractError(f"Development shard is missing: {value}")
        if sha256_file(x_path) != declared_x[value]["sha256"] or sha256_file(y_path) != declared_y[value]["sha256"]:
            raise ContractError(f"Development shard hash differs: {value}")
        x = pd.read_parquet(x_path, columns=["date", "code", "all_alpha_features_missing", *feature_ids])
        y = pd.read_parquet(y_path, columns=["date", "code", "target_mad_z", "label_valid"])
        if len(x) != int(declared_x[value]["rows"]) or len(y) != int(declared_y[value]["rows"]):
            raise ContractError(f"Development shard row count differs: {value}")
        if x.duplicated(["date", "code"]).any() or y.duplicated(["date", "code"]).any():
            raise ContractError(f"Development shard contains duplicate keys: {value}")
        joined = x[["date", "code", "all_alpha_features_missing"]].merge(
            y, on=["date", "code"], how="outer", indicator=True, validate="one_to_one",
        )
        if not joined["_merge"].eq("both").all():
            raise ContractError(f"Development transformed X/label key mismatch: {value}")
        matrix = x[feature_ids].to_numpy(dtype=np.float64)
        target = y["target_mad_z"].to_numpy(dtype=np.float64)
        if not np.isfinite(matrix).all() or not np.isfinite(target).all():
            raise ContractError(f"transformed Development data is nonfinite: {value}")
        eligible = (~joined["all_alpha_features_missing"].astype(bool)) & joined["label_valid"].astype(bool)
        row_counts[value] = len(joined)
        eligible_counts[value] = int(eligible.sum())
    return row_counts, eligible_counts


def build_weight_audit(folds: Mapping[str, Any], eligible_counts: Mapping[str, int]) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    all_folds = [
        (item["fold_id"], item["train_dates"]) for item in folds["outer_folds"]
    ] + [
        (f"{item['outer_fold_id']}::{item['fold_id']}", item["train_dates"]) for item in folds["inner_folds"]
    ]
    for fold_id, train_dates in all_folds:
        cutoff = len(train_dates) - 1
        for half_life in HALF_LIVES:
            raw_mass = np.asarray([2.0 ** (-(cutoff - index) / half_life) for index in range(len(train_dates))])
            eligible_rows = sum(int(eligible_counts[value]) for value in train_dates)
            if eligible_rows <= 0 or any(int(eligible_counts[value]) <= 0 for value in train_dates):
                raise ContractError(f"fold contains a date without eligible rows: {fold_id}")
            normalization = eligible_rows / float(raw_mass.sum())
            normalized_mass = raw_mass * normalization
            records.append({
                "fold_id": fold_id, "half_life_H": half_life, "fit_cutoff": train_dates[-1],
                "train_date_count": len(train_dates), "eligible_row_count": eligible_rows,
                "normalized_weight_sum": float(normalized_mass.sum()),
                "normalized_weight_mean": float(normalized_mass.sum() / eligible_rows),
                "oldest_date_mass": float(normalized_mass[0]), "newest_date_mass": float(normalized_mass[-1]),
                "date_mass_monotone": bool(np.all(np.diff(normalized_mass) >= 0)),
                "per_row_formula": "date_mass/N_t",
            })
    result = {"schema_version": "intraday_ml_weight_audit_v1", "half_lives": list(HALF_LIVES), "records": records}
    result["logical_sha256"] = logical_hash(result)
    return result


def run_protocol_core(
    dataset_manifest_path: Path,
    *,
    feature_root: Path,
    label_root: Path,
    output_root: Path,
) -> dict[str, Any]:
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    folds = build_nested_fold_manifest(manifest["accepted_dates"])
    row_counts, eligible_counts = validate_development_dataset(
        manifest, feature_root=feature_root, label_root=label_root,
    )
    weights = build_weight_audit(folds, eligible_counts)
    folds_path = output_root / "NESTED_FOLDS.json"
    weights_path = output_root / "WEIGHT_AUDIT.json"
    atomic_write_json(folds_path, folds)
    atomic_write_json(weights_path, weights)
    result = {
        "schema_version": "intraday_ml_protocol_core_result_v1", "status": "complete",
        "development_complete": False, "completion_scope": "protocol_core_batch",
        "dataset_manifest_sha256": sha256_file(dataset_manifest_path),
        "fold_manifest_path": str(folds_path.resolve()), "fold_manifest_sha256": sha256_file(folds_path),
        "weight_audit_path": str(weights_path.resolve()), "weight_audit_sha256": sha256_file(weights_path),
        "development_date_count": len(row_counts), "development_row_count": sum(row_counts.values()),
        "eligible_row_count": sum(eligible_counts.values()), "outer_fold_count": len(folds["outer_folds"]),
        "inner_fold_count": len(folds["inner_folds"]), "outer_oof_date_count": len(folds["outer_oof_dates"]),
        "restricted_label_roles_opened": [],
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result


@dataclass(frozen=True)
class RawLinearCandidate:
    candidate_id: str
    family: str
    base_id: str
    half_life: int
    hyperparameters: Mapping[str, Any]
    order: int


@dataclass(frozen=True)
class DevelopmentDay:
    value: str
    codes: np.ndarray
    features: np.ndarray
    target: np.ndarray
    raw_return: np.ndarray
    prediction_mask: np.ndarray
    evaluation_mask: np.ndarray
    data_valid: bool
    alpha_feature_valid_count: np.ndarray


@dataclass(frozen=True)
class DevelopmentDayMetadata:
    value: str
    codes: np.ndarray
    raw_return: np.ndarray
    prediction_mask: np.ndarray
    evaluation_mask: np.ndarray
    data_valid: bool
    alpha_feature_valid_count: np.ndarray


@contextmanager
def _portable_file_lock(path: Path):
    """Serialize one immutable cache fill on both server and contract-test hosts."""

    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            if path.stat().st_size == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if os.name == "nt":
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


class DevelopmentDataset:
    def __init__(
        self, manifest: Mapping[str, Any], feature_root: Path, label_root: Path,
        *, shared_weight_cache_root: Path | None = None,
        shared_fit_cache_root: Path | None = None,
    ) -> None:
        self.manifest = manifest
        self.feature_ids = tuple(manifest["feature_ids"])
        self.feature_root = feature_root
        self.label_root = label_root
        self.shared_weight_cache_root = shared_weight_cache_root
        self.shared_fit_cache_root = shared_fit_cache_root
        self._cache: dict[str, DevelopmentDay] = {}
        self._metadata_cache: dict[str, DevelopmentDayMetadata] = {}
        self._weight_cache: dict[tuple[str, int], np.ndarray] = {}
        self._fit_array_cache: OrderedDict[
            str, tuple[np.ndarray, np.ndarray, np.ndarray]
        ] = OrderedDict()

    def release_cached_arrays(
        self, *, clear_days: bool = False, drop_file_cache: bool = False,
    ) -> dict[str, int]:
        """Release reloadable assembly state before process-worker dispatch."""

        arrays: list[np.ndarray] = []
        for values in self._fit_array_cache.values():
            arrays.extend(values)
        arrays.extend(self._weight_cache.values())
        paths = {
            Path(str(value.filename)).resolve()
            for value in arrays
            if isinstance(value, np.memmap) and getattr(value, "filename", None)
        }
        mapped_files = {
            id(mapped): mapped
            for value in arrays
            if (mapped := getattr(value, "_mmap", None)) is not None
        }
        fit_count = len(self._fit_array_cache)
        weight_count = len(self._weight_cache)
        day_count = len(self._cache) if clear_days else 0
        self._fit_array_cache.clear()
        self._weight_cache.clear()
        if clear_days:
            self._cache.clear()
        for mapped in mapped_files.values():
            mapped.close()
        if drop_file_cache and hasattr(os, "posix_fadvise"):
            for path in sorted(paths):
                descriptor = os.open(path, os.O_RDONLY)
                try:
                    os.posix_fadvise(
                        descriptor, 0, 0, os.POSIX_FADV_DONTNEED,
                    )
                finally:
                    os.close(descriptor)
        del arrays
        gc.collect()
        try:
            trim = ctypes.CDLL(None).malloc_trim
        except (AttributeError, OSError):  # pragma: no cover - non-glibc host.
            trimmed = 0
        else:
            trim.argtypes = [ctypes.c_size_t]
            trim.restype = ctypes.c_int
            trimmed = int(trim(0))
        return {
            "released_fit_cache_entries": fit_count,
            "released_weight_cache_entries": weight_count,
            "released_day_cache_entries": day_count,
            "released_mmap_count": len(mapped_files),
            "dropped_file_cache_path_count": len(paths) if drop_file_cache else 0,
            "malloc_trim_result": trimmed,
        }

    def day(self, value: str) -> DevelopmentDay:
        if value in self._cache:
            return self._cache[value]
        x = pd.read_parquet(_virtual_shard(self.feature_root, value), columns=[
            "date", "code", "alpha_feature_valid_count", "all_alpha_features_missing",
            "feature_cross_section_valid", *self.feature_ids,
        ])
        y = pd.read_parquet(_virtual_shard(self.label_root, value), columns=[
            "date", "code", "raw_return", "target_mad_z", "label_valid", "target_cross_section_valid",
        ])
        if x.duplicated(["date", "code"]).any() or y.duplicated(["date", "code"]).any():
            raise ContractError(f"duplicate Development keys: {value}")
        if not x[["date", "code"]].equals(y[["date", "code"]]):
            order = x[["date", "code"]].merge(
                y[["date", "code"]].reset_index(names="_y_index"),
                on=["date", "code"], how="left", validate="one_to_one",
            )["_y_index"]
            if order.isna().any() or len(order) != len(y):
                raise ContractError(f"Development X/y keys differ: {value}")
            y = y.iloc[order.astype(int).to_numpy()].reset_index(drop=True)
        features = x.loc[:, self.feature_ids].to_numpy(dtype=np.float64, copy=True)
        target = y["target_mad_z"].to_numpy(dtype=np.float64, copy=True)
        raw_return = y["raw_return"].to_numpy(dtype=np.float64, copy=True)
        if not np.isfinite(features).all() or not np.isfinite(target).all():
            raise ContractError(f"transformed Development values are nonfinite: {value}")
        prediction_mask = ~x["all_alpha_features_missing"].to_numpy(dtype=bool)
        evaluation_mask = prediction_mask & y["label_valid"].to_numpy(dtype=bool) & np.isfinite(raw_return)
        n_prediction, n_evaluation = int(prediction_mask.sum()), int(evaluation_mask.sum())
        data_valid = (
            bool(x["feature_cross_section_valid"].all())
            and bool(y["target_cross_section_valid"].all())
            and n_evaluation >= max(1000, int(np.ceil(0.5 * n_prediction)))
        )
        day = DevelopmentDay(
            value=value, codes=x["code"].astype(str).to_numpy(), features=features,
            target=target, raw_return=raw_return, prediction_mask=prediction_mask,
            evaluation_mask=evaluation_mask, data_valid=data_valid,
            alpha_feature_valid_count=x["alpha_feature_valid_count"].to_numpy(dtype=np.int16),
        )
        self._cache[value] = day
        return day

    def metadata(self, value: str) -> DevelopmentDayMetadata:
        """Read only keys, returns, and masks for reducers/portfolios."""

        if value in self._metadata_cache:
            return self._metadata_cache[value]
        x = pd.read_parquet(_virtual_shard(self.feature_root, value), columns=[
            "date", "code", "alpha_feature_valid_count",
            "all_alpha_features_missing", "feature_cross_section_valid",
        ])
        y = pd.read_parquet(_virtual_shard(self.label_root, value), columns=[
            "date", "code", "raw_return", "label_valid",
            "target_cross_section_valid",
        ])
        if x.duplicated(["date", "code"]).any() or y.duplicated(["date", "code"]).any():
            raise ContractError(f"duplicate Development metadata keys: {value}")
        if not x[["date", "code"]].equals(y[["date", "code"]]):
            order = x[["date", "code"]].merge(
                y[["date", "code"]].reset_index(names="_y_index"),
                on=["date", "code"], how="left", validate="one_to_one",
            )["_y_index"]
            if order.isna().any() or len(order) != len(y):
                raise ContractError(f"Development metadata keys differ: {value}")
            y = y.iloc[order.astype(int).to_numpy()].reset_index(drop=True)
        raw_return = y["raw_return"].to_numpy(dtype=np.float64, copy=True)
        prediction_mask = ~x["all_alpha_features_missing"].to_numpy(dtype=bool)
        evaluation_mask = (
            prediction_mask & y["label_valid"].to_numpy(dtype=bool)
            & np.isfinite(raw_return)
        )
        n_prediction = int(prediction_mask.sum())
        data_valid = (
            bool(x["feature_cross_section_valid"].all())
            and bool(y["target_cross_section_valid"].all())
            and int(evaluation_mask.sum())
            >= max(1000, int(np.ceil(0.5 * n_prediction)))
        )
        result = DevelopmentDayMetadata(
            value, x["code"].astype(str).to_numpy(), raw_return,
            prediction_mask, evaluation_mask, data_valid,
            x["alpha_feature_valid_count"].to_numpy(dtype=np.int16),
        )
        self._metadata_cache[value] = result
        return result

    def fit_data(self, dates: Sequence[str], half_life: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        fold_dates_hash = logical_hash(list(dates))
        fit_arrays = self._fit_array_cache.get(fold_dates_hash)
        if fit_arrays is None:
            shared_root = self.shared_fit_cache_root
            ready = None if shared_root is None else shared_root / f"{fold_dates_hash}.ready"
            if ready is not None:
                shared_root.mkdir(parents=True, exist_ok=True)
                with _portable_file_lock(shared_root / f"{fold_dates_hash}.lock"):
                    if not ready.is_file():
                        features, target, row_dates = self._assemble_fit_arrays(dates)
                        for suffix, values in (
                            ("x", features), ("y", target),
                            ("dates", np.asarray([item.isoformat() for item in row_dates], dtype="U10")),
                        ):
                            temporary = shared_root / f".{fold_dates_hash}.{suffix}.tmp-{os.getpid()}"
                            with temporary.open("wb") as handle:
                                np.save(handle, values, allow_pickle=False)
                                handle.flush()
                                os.fsync(handle.fileno())
                            os.replace(temporary, shared_root / f"{fold_dates_hash}.{suffix}.npy")
                        ready.write_text("ready\n", encoding="ascii")
                features = np.load(shared_root / f"{fold_dates_hash}.x.npy", mmap_mode="r", allow_pickle=False)
                target = np.load(shared_root / f"{fold_dates_hash}.y.npy", mmap_mode="r", allow_pickle=False)
                stored_dates = np.load(shared_root / f"{fold_dates_hash}.dates.npy", mmap_mode="r", allow_pickle=False)
                row_dates = np.asarray([date.fromisoformat(str(item)) for item in stored_dates], dtype=object)
            else:
                features, target, row_dates = self._assemble_fit_arrays(dates)
            for values in (features, target, row_dates):
                values.setflags(write=False)
            fit_arrays = (features, target, row_dates)
            self._fit_array_cache[fold_dates_hash] = fit_arrays
            if len(self._fit_array_cache) > 2:
                self._fit_array_cache.popitem(last=False)
        else:
            self._fit_array_cache.move_to_end(fold_dates_hash)
        features, target, row_dates = fit_arrays
        weight_key = (fold_dates_hash, int(half_life))
        weight = self._weight_cache.get(weight_key)
        if weight is None:
            shared_path = None
            if self.shared_weight_cache_root is not None:
                shared_path = self.shared_weight_cache_root / f"{fold_dates_hash}_H{int(half_life)}.npy"
            if shared_path is None:
                weight = date_balanced_decay_weights(
                    row_dates, np.ones(len(row_dates), dtype=bool), half_life=half_life,
                ).values
            else:
                shared_path.parent.mkdir(parents=True, exist_ok=True)
                with _portable_file_lock(shared_path.with_suffix(".lock")):
                    if not shared_path.is_file():
                        computed = date_balanced_decay_weights(
                            row_dates, np.ones(len(row_dates), dtype=bool), half_life=half_life,
                        ).values
                        temporary = shared_path.with_name(f".{shared_path.name}.tmp-{os.getpid()}")
                        with temporary.open("wb") as handle:
                            np.save(handle, computed, allow_pickle=False)
                            handle.flush()
                            os.fsync(handle.fileno())
                        os.replace(temporary, shared_path)
                weight = np.load(shared_path, allow_pickle=False, mmap_mode="r")
            weight.setflags(write=False)
            self._weight_cache[weight_key] = weight
        return features, target, weight, row_dates

    def _assemble_fit_arrays(
        self, dates: Sequence[str],
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        x_parts, y_parts, date_parts = [], [], []
        for value in dates:
            day = self.day(value)
            if not day.data_valid:
                continue
            eligible = day.evaluation_mask
            x_parts.append(day.features[eligible])
            y_parts.append(day.target[eligible])
            date_parts.extend([date.fromisoformat(value)] * int(eligible.sum()))
        if not x_parts:
            raise ContractError("fit contains no data-valid Development rows")
        return np.vstack(x_parts), np.concatenate(y_parts), np.asarray(date_parts, dtype=object)

    def fit_arrays(self, dates: Sequence[str], half_life: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        features, target, weight, _ = self.fit_data(dates, half_life)
        return features, target, weight


def render_raw_linear_candidates(candidate_table: Mapping[str, Any], feature_hash: str) -> tuple[RawLinearCandidate, ...]:
    families = {item["family_slug"]: item for item in candidate_table["families"]}
    candidates: list[RawLinearCandidate] = []
    for family in ("raw_ridge", "raw_lasso", "raw_elastic_net"):
        table = families[family]
        for base in table["base_configs"]:
            hyperparameters = {key: value for key, value in base.items() if key != "id"}
            for half_life in table["half_life_H"]:
                payload = {
                    "family": family, "preprocessing_mode": "same_day_robust_z_clip10",
                    "feature_inventory_hash": feature_hash, "representation": "raw",
                    "representation_version": "raw_total127_v1", "dimension": None,
                    "model_hyperparameters": hyperparameters, "half_life_H": int(half_life), "checkpoint": None,
                }
                candidate_id = f"{family}__{logical_hash(payload)[:12]}"
                candidates.append(RawLinearCandidate(
                    candidate_id, family, str(base["id"]), int(half_life), hyperparameters, len(candidates),
                ))
    if len(candidates) != 132 or len({item.candidate_id for item in candidates}) != 132:
        raise ContractError("raw-linear rendered candidate table must contain 132 unique candidates")
    return tuple(candidates)


def _fit_family_path_candidates(
    dataset: DevelopmentDataset,
    train_dates: Sequence[str],
    family: str,
    half_life: int,
    candidates: Sequence[RawLinearCandidate],
) -> tuple[dict[str, LinearFit], dict[str, str]]:
    x, y, weight = dataset.fit_arrays(train_dates, half_life)
    if family == "raw_ridge":
        requested = tuple(sorted(
            (float(item.hyperparameters["normalized_lambda"]) for item in candidates), reverse=True,
        ))
        fits = fit_weighted_ridge_path(x, y, weight, normalized_lambdas=requested)
        lookup = {float(item.hyperparameters["normalized_lambda"]): item for item in candidates}
        return {lookup[fit.normalized_lambda].candidate_id: fit for fit in fits}, {}
    if family == "raw_lasso":
        requested = tuple(sorted(
            (float(item.hyperparameters["lambda_max_fraction"]) for item in candidates), reverse=True,
        ))
        path_fractions = (1.0, *requested)
        result = fit_coordinate_descent_path_candidates(
            x, y, weight, family="raw_lasso", fractions=path_fractions,
        )
        lookup = {float(item.hyperparameters["lambda_max_fraction"]): item for item in candidates}
        diagnostic_failures = [item for item in result.failures if item.fraction == 1.0]
        if diagnostic_failures:
            raise ContractError(diagnostic_failures[0].error)
        fits = {
            lookup[fraction].candidate_id: fit
            for fraction, fit in result.fits if fraction in lookup
        }
        failures = {
            lookup[item.fraction].candidate_id: item.error
            for item in result.failures if item.fraction in lookup
        }
        return fits, failures
    output: dict[str, LinearFit] = {}
    failures: dict[str, str] = {}
    for ratio in ELASTIC_L1_RATIOS:
        subset = [item for item in candidates if float(item.hyperparameters["l1_ratio"]) == ratio]
        if not subset:
            continue
        lookup = {float(item.hyperparameters["lambda_max_fraction"]): item for item in subset}
        requested = tuple(sorted(lookup, reverse=True))
        result = fit_coordinate_descent_path_candidates(
            x, y, weight, family="raw_elastic_net", fractions=requested, l1_ratio=ratio,
        )
        output.update({lookup[fraction].candidate_id: fit for fraction, fit in result.fits})
        failures.update({lookup[item.fraction].candidate_id: item.error for item in result.failures})
    return output, failures


def _fit_family_path(
    dataset: DevelopmentDataset,
    train_dates: Sequence[str],
    family: str,
    half_life: int,
    candidates: Sequence[RawLinearCandidate],
) -> dict[str, LinearFit]:
    fits, failures = _fit_family_path_candidates(
        dataset, train_dates, family, half_life, candidates,
    )
    if failures:
        raise ContractError(next(iter(failures.values())))
    return fits


def _candidate_rankic(day: DevelopmentDay, fit: LinearFit) -> tuple[float, np.ndarray]:
    score = np.full(day.features.shape[0], np.nan, dtype=np.float64)
    score[day.prediction_mask] = fit.predict(day.features[day.prediction_mask])
    if day.data_valid:
        evaluation = score[day.evaluation_mask]
        if not np.isfinite(evaluation).all() or np.ptp(evaluation) <= 1e-12:
            raise ContractError(f"candidate score failed on data-valid date {day.value}")
        value = daily_rankic(evaluation, day.raw_return[day.evaluation_mask])
    else:
        value = np.nan
    return value, score


def _select_family(
    family_candidates: Sequence[RawLinearCandidate],
    daily: Mapping[str, Sequence[float]],
    nonzero: Mapping[str, Sequence[int]],
) -> tuple[RawLinearCandidate, dict[str, Any]]:
    eligible = [item for item in family_candidates if item.candidate_id in daily and len(daily[item.candidate_id]) > 0]
    if not eligible:
        raise ContractError(f"no eligible inner candidate for {family_candidates[0].family}")
    order = [item.candidate_id for item in eligible]
    selector = paired_one_se({key: daily[key] for key in order}, order)
    accepted = set(selector["acceptance_set"])
    if eligible[0].family == "raw_elastic_net":
        chosen = min(
            (item for item in eligible if item.candidate_id in accepted),
            key=lambda item: (
                float(np.mean(nonzero[item.candidate_id])),
                -float(item.hyperparameters["lambda_max_fraction"]),
                ELASTIC_L1_RATIOS.index(float(item.hyperparameters["l1_ratio"])),
                item.order,
            ),
        )
    elif eligible[0].family == "raw_lasso":
        chosen = min(
            (item for item in eligible if item.candidate_id in accepted),
            key=lambda item: (
                float(np.mean(nonzero[item.candidate_id])),
                -float(item.hyperparameters["lambda_max_fraction"]), item.order,
            ),
        )
    else:
        chosen = min((item for item in eligible if item.candidate_id in accepted), key=lambda item: item.order)
    serializable = dict(selector)
    serializable["acceptance_set"] = list(selector["acceptance_set"])
    serializable["seed"] = {
        "payload": selector["seed"].payload, "seed64": selector["seed"].seed64, "seed32": selector["seed"].seed32,
    }
    serializable["selected_candidate_id"] = chosen.candidate_id
    return chosen, serializable


def _raw_inner_selection(
    dataset: DevelopmentDataset,
    inner_folds: Sequence[Mapping[str, Any]],
    by_family: Mapping[str, Sequence[RawLinearCandidate]],
    candidates: Sequence[RawLinearCandidate],
    *,
    failure_stage: str,
) -> tuple[dict[str, RawLinearCandidate], list[dict[str, Any]], list[dict[str, Any]]]:
    inner_daily = {item.candidate_id: [] for item in candidates}
    inner_nonzero = {item.candidate_id: [] for item in candidates}
    failed: set[str] = set()
    failures: list[dict[str, Any]] = []
    for inner in inner_folds:
        validation_days = [dataset.day(value) for value in inner["validation_dates"]]
        for family, family_candidates in by_family.items():
            for half_life in HALF_LIVES:
                subset = [item for item in family_candidates if item.half_life == half_life]
                if not subset or all(item.candidate_id in failed for item in subset):
                    continue
                try:
                    fits, path_failures = _fit_family_path_candidates(
                        dataset, inner["train_dates"], family, half_life, subset,
                    )
                    for candidate_id, error in path_failures.items():
                        if candidate_id in failed:
                            continue
                        failed.add(candidate_id)
                        failures.append({
                            "stage": failure_stage, "inner_fold_id": inner["fold_id"],
                            "candidate_id": candidate_id,
                            "error_type": "ContractError", "error": error,
                        })
                    for candidate_id, fit in fits.items():
                        if candidate_id in failed:
                            continue
                        try:
                            values = [_candidate_rankic(day, fit)[0] for day in validation_days if day.data_valid]
                        except Exception as exc:
                            failed.add(candidate_id)
                            failures.append({
                                "stage": failure_stage, "inner_fold_id": inner["fold_id"],
                                "candidate_id": candidate_id,
                                "error_type": type(exc).__name__, "error": str(exc),
                            })
                            continue
                        inner_daily[candidate_id].extend(values)
                        inner_nonzero[candidate_id].append(fit.nonzero_count)
                except Exception as exc:
                    for item in subset:
                        failed.add(item.candidate_id)
                        failures.append({
                            "stage": failure_stage, "inner_fold_id": inner["fold_id"],
                            "candidate_id": item.candidate_id,
                            "error_type": type(exc).__name__, "error": str(exc),
                        })
    selected: dict[str, RawLinearCandidate] = {}
    records: list[dict[str, Any]] = []
    for family, family_candidates in by_family.items():
        eligible = [item for item in family_candidates if item.candidate_id not in failed and inner_daily[item.candidate_id]]
        lengths = {len(inner_daily[item.candidate_id]) for item in eligible}
        if eligible and len(lengths) != 1:
            raise ContractError(f"{family} raw inner candidate RankIC is not aligned")
        usable = {item.candidate_id: inner_daily[item.candidate_id] for item in eligible}
        chosen, selector = _select_family(family_candidates, usable, inner_nonzero)
        selected[family] = chosen
        records.append({"family": family, **selector})
    return selected, records, failures


def run_raw_linear(
    dataset_manifest_path: Path,
    fold_manifest_path: Path,
    candidate_table: Mapping[str, Any],
    *,
    feature_root: Path,
    label_root: Path,
    output_root: Path,
    business_revision: str,
) -> dict[str, Any]:
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    folds = json.loads(fold_manifest_path.read_text(encoding="utf-8"))
    candidates = render_raw_linear_candidates(candidate_table, manifest["feature_inventory_logical_hash"])
    dataset = DevelopmentDataset(manifest, feature_root, label_root)
    by_family = {family: [item for item in candidates if item.family == family] for family in ("raw_ridge", "raw_lasso", "raw_elastic_net")}
    prediction_parts: list[pd.DataFrame] = []
    daily_records: list[dict[str, Any]] = []
    selections: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    outer_folds = folds["outer_folds"]
    for outer in outer_folds:
        inner_folds = [item for item in folds["inner_folds"] if item["outer_fold_id"] == outer["fold_id"]]
        selected, outer_records, outer_failures = _raw_inner_selection(
            dataset, inner_folds, by_family, candidates, failure_stage="inner",
        )
        selections.extend({"outer_fold_id": outer["fold_id"], **item} for item in outer_records)
        failures.extend({"outer_fold_id": outer["fold_id"], **item} for item in outer_failures)
        validation_days = [dataset.day(value) for value in outer["validation_dates"]]
        for family, chosen in selected.items():
            fits = _fit_family_path(dataset, outer["train_dates"], family, chosen.half_life, [chosen])
            fit = fits[chosen.candidate_id]
            for day in validation_days:
                rankic, score = _candidate_rankic(day, fit)
                prediction_mask = day.prediction_mask
                prediction_parts.append(pd.DataFrame({
                    "date": day.value, "code": day.codes[prediction_mask], "fold_id": outer["fold_id"],
                    "pipeline_id": family, "model_id": family, "representation_id": "raw",
                    "preprocessing_mode": "same_day_robust_z_clip10", "candidate_id": chosen.candidate_id,
                    "seed_ensemble_id": "deterministic", "continuous_score": score[prediction_mask],
                    "alpha_feature_valid_count": day.alpha_feature_valid_count[prediction_mask],
                    "prediction_valid": True, "business_revision": business_revision,
                    "data_manifest_hash": sha256_file(dataset_manifest_path), "design_freeze_hash_nullable": None,
                }))
                if day.data_valid:
                    daily_records.append({
                        "date": day.value, "fold_id": outer["fold_id"], "family": family,
                        "candidate_id": chosen.candidate_id, "daily_rankic": rankic,
                        "n_prediction": int(day.prediction_mask.sum()), "n_evaluation": int(day.evaluation_mask.sum()),
                    })
    predictions = pd.concat(prediction_parts, ignore_index=True)
    prediction_path = output_root / "predictions/RAW_LINEAR_OUTER_OOF.parquet"
    prediction_path.parent.mkdir(parents=True, exist_ok=True)
    predictions.to_parquet(prediction_path, index=False)
    daily_path = output_root / "evaluation/RAW_LINEAR_DAILY_RANKIC.parquet"
    daily_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(daily_records, columns=(None if daily_records else [
        "date", "fold_id", "family", "candidate_id", "daily_rankic",
    ])).to_parquet(daily_path, index=False)
    selection_path = output_root / "RAW_LINEAR_INNER_SELECTIONS.json"
    atomic_write_json(selection_path, {"schema_version": "intraday_ml_raw_linear_inner_selections_v1", "selections": selections})
    final_inner = [
        _fold_payload(item) for item in inner_walk_forward(_parse_dates(manifest["development_dates"]))
    ]
    final_selected, final_records, final_failures = _raw_inner_selection(
        dataset, final_inner, by_family, candidates, failure_stage="full_development_final_config",
    )
    failures.extend(final_failures)
    exact_path = output_root / "RAW_LINEAR_FINAL_CONFIG_SELECTIONS.json"
    atomic_write_json(exact_path, {
        "schema_version": "intraday_ml_full_development_final_config_v1",
        "selection_universe_end": "2026-03-20", "validation_dates": manifest["development_dates"][-60:],
        "selections": [
            {
                **record,
                "candidate": {
                    "candidate_id": final_selected[record["family"]].candidate_id,
                    "family": record["family"], "base_id": final_selected[record["family"]].base_id,
                    "half_life_H": final_selected[record["family"]].half_life,
                    "hyperparameters": dict(final_selected[record["family"]].hyperparameters),
                    "checkpoint": None, "candidate_order": final_selected[record["family"]].order,
                    "base_config": next(
                        dict(item) for family_table in candidate_table["families"]
                        if family_table["family_slug"] == record["family"]
                        for item in family_table["base_configs"]
                        if item["id"] == final_selected[record["family"]].base_id
                    ),
                },
            } for record in final_records
        ],
    })
    failure_path = output_root / "RAW_LINEAR_FAILURES.json"
    atomic_write_json(failure_path, {"schema_version": "intraday_ml_candidate_failures_v1", "failures": failures})
    result = {
        "schema_version": "intraday_ml_development_result_v1", "status": "complete", "batch": "raw_linear",
        "development_complete": False, "completion_scope": "family_batch",
        "candidate_count": len(candidates), "outer_fold_count": len(outer_folds),
        "prediction_row_count": len(predictions), "daily_rankic_row_count": len(daily_records),
        "candidate_failure_count": len({item["candidate_id"] for item in failures}),
        "predictions_path": str(prediction_path.resolve()), "predictions_sha256": sha256_file(prediction_path),
        "daily_rankic_path": str(daily_path.resolve()), "daily_rankic_sha256": sha256_file(daily_path),
        "inner_selections_path": str(selection_path.resolve()), "inner_selections_sha256": sha256_file(selection_path),
        "final_config_selections_path": str(exact_path.resolve()), "final_config_selections_sha256": sha256_file(exact_path),
        "failures_path": str(failure_path.resolve()), "failures_sha256": sha256_file(failure_path),
        "candidate_table_logical_hash": logical_hash(candidate_table), "restricted_label_roles_opened": [],
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result


PREDICTIVE_BATCH_FAMILIES: Mapping[str, tuple[str, ...]] = {
    "structural_predictive": ("pcr_ridge", "weighted_pls"),
    "nonlinear": (
        "regression_tree", "random_forest", "adaboost", "hist_gbrt",
        "pspline_gam", "lightgbm", "xgboost",
    ),
    "advanced_sparse": ("adaptive_lasso", "sparse_group_lasso"),
    "autoencoder": ("ae_ridge", "raw_plus_ae_ridge"),
}


def no_rf_predictive_batch_families(
    required_families: Sequence[str],
) -> Mapping[str, tuple[str, ...]]:
    """Derive batch membership from the frozen map, excluding only RF."""

    from .no_rf_contract import NO_RF_FAMILY

    required = set(str(item) for item in required_families)
    if NO_RF_FAMILY in required:
        raise ContractError("random_forest cannot be required by the no-RF study")
    output = {
        batch: tuple(family for family in families if family in required)
        for batch, families in PREDICTIVE_BATCH_FAMILIES.items()
    }
    covered = {family for families in output.values() for family in families}
    predictive_required = required - {"raw_ridge", "raw_lasso", "raw_elastic_net"}
    if covered != predictive_required:
        raise ContractError(
            f"no-RF predictive batch inventory differs: {sorted(covered ^ predictive_required)}"
        )
    return output
STOCHASTIC_FAMILIES = {"random_forest", "adaboost", "lightgbm", "xgboost", "ae_ridge", "raw_plus_ae_ridge"}
MODEL_SEEDS = (20260804, 20260817, 20260831)
TaskCallback = Callable[[str, Mapping[str, Any]], None]


def _base_row(candidate_table: Mapping[str, Any], candidate: PredictiveCandidate) -> Mapping[str, Any]:
    family = next(item for item in candidate_table["families"] if item["family_slug"] == candidate.family)
    return next(item for item in family["base_configs"] if item["id"] == candidate.base_id)


def _fit_generic(
    dataset: DevelopmentDataset,
    dates: Sequence[str],
    candidate: PredictiveCandidate,
    candidate_table: Mapping[str, Any],
    seed: int,
    *,
    fit_context_id: str,
    ae_representation_cache: AutoencoderRepresentationCache,
    pca_representation_cache: PCARepresentationCache,
    pspline_design_cache: PSplineDesignCache,
    sparse_precompute_cache: SparsePrecomputeCache,
    pspline_gram_row_block_size: int,
    ae_device: str,
    task_callback: TaskCallback | None = None,
    task_identity: Mapping[str, Any] | None = None,
):
    x, y, weight, row_dates = dataset.fit_data(dates, candidate.half_life)
    if candidate.family == "random_forest":
        if task_identity is None:
            raise ContractError("RF selected refit identity is absent")
        unit = {
            "task_id": logical_hash(task_identity), "family": candidate.family,
            "fold": fit_context_id, "candidate": candidate.candidate_id,
            "seed": seed, "contract_identity": dict(task_identity),
        }
    else:
        unit = {"task_id": logical_hash([fit_context_id, candidate.candidate_id, seed]), "family": candidate.family, "fold": fit_context_id, "candidate": candidate.candidate_id, "seed": seed}
    if task_callback is not None:
        task_callback("start", unit)
    try:
        result = fit_checkpoint_group_result(
            (candidate,), x, y, weight, row_dates=row_dates, seed=seed,
            frozen_base_row=_base_row(candidate_table, candidate),
            fit_context_id=fit_context_id,
            ae_representation_cache=ae_representation_cache,
            pca_representation_cache=pca_representation_cache,
            pspline_design_cache=pspline_design_cache,
            sparse_precompute_cache=sparse_precompute_cache,
            pspline_gram_row_block_size=pspline_gram_row_block_size,
            ae_device=ae_device,
            compute_rf_oob_diagnostic=(candidate.family == "random_forest"),
            rf_n_estimators=500,
        )
        if result.failures:
            failure = result.failures[0]
            raise ContractError(
                f"{failure.error_type}: {failure.candidate_id}: {failure.error}"
            )
        return result.predictors[candidate.candidate_id]
    finally:
        if task_callback is not None:
            task_callback("finish", unit)


def _fit_generic_groups(
    dataset: DevelopmentDataset,
    dates: Sequence[str],
    candidates: Sequence[PredictiveCandidate],
    candidate_table: Mapping[str, Any],
    seed: int,
    *,
    fit_context_id: str,
    ae_representation_cache: AutoencoderRepresentationCache,
    pca_representation_cache: PCARepresentationCache,
    pspline_design_cache: PSplineDesignCache,
    sparse_precompute_cache: SparsePrecomputeCache,
    pspline_gram_row_block_size: int,
    ae_device: str,
    task_callback: TaskCallback | None = None,
    rf_n_estimators: int = 500,
    task_identity: Mapping[str, Any] | None = None,
) -> CheckpointGroupResult:
    """Fit aligned checkpoint candidates without restarting the estimator."""
    if not candidates or len({checkpoint_group_key(item) for item in candidates}) != 1:
        raise ContractError("generic checkpoint execution requires one aligned group")
    representative = candidates[0]
    x, y, weight, row_dates = dataset.fit_data(dates, representative.half_life)
    if representative.family == "random_forest":
        unit_identity = {
            "fit_context_id": fit_context_id,
            "candidate_ids": [item.candidate_id for item in candidates],
            "seed": seed,
            "rf_n_estimators": rf_n_estimators,
            "contract_identity": None if task_identity is None else dict(task_identity),
        }
        unit = {
            "task_id": logical_hash(unit_identity), "family": representative.family,
            "fold": fit_context_id, "candidate": representative.candidate_id,
            "seed": seed, "n_estimators": rf_n_estimators,
            "contract_identity": None if task_identity is None else dict(task_identity),
        }
    else:
        unit = {
            "task_id": logical_hash([
                fit_context_id, [item.candidate_id for item in candidates], seed,
            ]),
            "family": representative.family, "fold": fit_context_id,
            "candidate": representative.candidate_id, "seed": seed,
        }
    if task_callback is not None:
        task_callback("start", unit)
    try:
        return fit_checkpoint_group_result(
            candidates, x, y, weight, row_dates=row_dates, seed=seed,
            frozen_base_row=_base_row(candidate_table, representative),
            fit_context_id=fit_context_id,
            ae_representation_cache=ae_representation_cache,
            pca_representation_cache=pca_representation_cache,
            pspline_design_cache=pspline_design_cache,
            sparse_precompute_cache=sparse_precompute_cache,
            pspline_gram_row_block_size=pspline_gram_row_block_size,
            ae_device=ae_device,
            compute_rf_oob_diagnostic=False,
            rf_n_estimators=rf_n_estimators,
        )
    finally:
        if task_callback is not None:
            task_callback("finish", unit)


def _candidate_groups(candidates: Sequence[PredictiveCandidate]) -> tuple[tuple[PredictiveCandidate, ...], ...]:
    grouped: dict[tuple[object, ...], list[PredictiveCandidate]] = {}
    for candidate in candidates:
        grouped.setdefault(checkpoint_group_key(candidate), []).append(candidate)
    return tuple(tuple(value) for value in grouped.values())


def _generic_failure_record(
    failure: CandidateFailure,
    *,
    stage: str,
    outer_fold_id: str,
    inner_fold_id: str,
    fit_result: CheckpointGroupResult | None = None,
) -> dict[str, Any]:
    diagnostics = None if fit_result is None else fit_result.diagnostics
    return {
        "stage": stage,
        "failure_stage": failure.stage,
        "outer_fold_id": outer_fold_id,
        "inner_fold_id": inner_fold_id,
        "candidate_id": failure.candidate_id,
        "checkpoint": failure.checkpoint,
        "error_type": failure.error_type,
        "reason": failure.reason,
        "error": failure.error,
        "requested_checkpoints": (
            [] if diagnostics is None else list(diagnostics.requested_checkpoints)
        ),
        "reached_stage_count": (
            None if diagnostics is None else diagnostics.reached_stage_count
        ),
        "reached_checkpoints": (
            [] if diagnostics is None else list(diagnostics.reached_checkpoints)
        ),
        "unreachable_checkpoints": (
            [] if diagnostics is None else list(diagnostics.unreachable_checkpoints)
        ),
    }


def _daily_prediction_values(
    dataset: DevelopmentDataset,
    validation_dates: Sequence[str],
    predictor: Any,
) -> tuple[list[float], dict[str, np.ndarray]]:
    rankics: list[float] = []
    scores: dict[str, np.ndarray] = {}
    for value in validation_dates:
        day = dataset.day(value)
        rankic, score = _candidate_rankic(day, predictor)
        scores[value] = score
        if day.data_valid:
            rankics.append(rankic)
    return rankics, scores


def _ensemble_seed_scores(seed_scores: Sequence[Mapping[str, np.ndarray]]) -> Mapping[str, np.ndarray]:
    if not seed_scores or len({tuple(sorted(item)) for item in seed_scores}) != 1:
        raise ContractError("seed score maps are absent or unaligned")
    return {
        value: np.mean([item[value] for item in seed_scores], axis=0)
        for value in seed_scores[0]
    }


def _rankics_from_scores(dataset: DevelopmentDataset, scores: Mapping[str, np.ndarray]) -> list[float]:
    values: list[float] = []
    for value, score in scores.items():
        day = dataset.metadata(value)
        if day.data_valid:
            evaluation = score[day.evaluation_mask]
            if not np.isfinite(evaluation).all() or np.ptp(evaluation) <= 1e-12:
                raise ContractError(f"seed-ensemble score failed on {value}")
            values.append(daily_rankic(evaluation, day.raw_return[day.evaluation_mask]))
    return values


def _random_forest_two_stage_selection(
    dataset: DevelopmentDataset,
    inner_folds: Sequence[Mapping[str, Any]],
    family_candidates: Sequence[PredictiveCandidate],
    candidate_table: Mapping[str, Any],
    *,
    outer_fold_id: str,
    ae_representation_cache: AutoencoderRepresentationCache,
    pca_representation_cache: PCARepresentationCache,
    pspline_design_cache: PSplineDesignCache,
    sparse_precompute_cache: SparsePrecomputeCache,
    pspline_gram_row_block_size: int,
    ae_device: str,
    task_callback: TaskCallback | None,
    fit_context_prefix: str | None,
    rf_screening_contract: Mapping[str, Any] | None,
    rf_study_identity: Mapping[str, Any] | None,
    rf_input_hashes: Mapping[str, str] | None,
) -> tuple[PredictiveCandidate | None, dict[str, Any], list[dict[str, Any]]]:
    """Run the approved 100-tree 72->18 proxy before the exact RF selector."""

    if rf_screening_contract is None:
        raise ContractError("RF screening contract is absent")
    validate_random_forest_screening_contract(rf_screening_contract)
    screening_hash = logical_hash(rf_screening_contract)
    if (
        rf_study_identity is None
        or rf_input_hashes is None
        or rf_study_identity.get("screening_contract_logical_hash") != screening_hash
        or rf_study_identity.get("candidate_table_logical_hash")
        != logical_hash(candidate_table)
        or rf_input_hashes.get("candidate_table") != logical_hash(candidate_table)
    ):
        raise ContractError("RF screening study/input identity differs")
    candidates = tuple(family_candidates)
    if (
        len(candidates) != RF_SCREENING_CANDIDATE_COUNT
        or len({item.candidate_id for item in candidates})
        != RF_SCREENING_CANDIDATE_COUNT
        or any(item.family != "random_forest" for item in candidates)
        or candidate_table.get("schema_version") != "intraday_ml_candidate_tables_v2"
    ):
        raise ContractError("RF Stage 1 candidate inventory differs from the frozen 72")
    folds = tuple(inner_folds)
    fold_ids = tuple(str(item.get("fold_id", "")) for item in folds)
    if not folds or any(not item for item in fold_ids) or len(set(fold_ids)) != len(fold_ids):
        raise ContractError("RF Stage 1 frozen inner-fold inventory is invalid")
    full_context = outer_fold_id == "full_development_final_config"
    selection_context = {
        "context_id": "full_development" if full_context else outer_fold_id,
        "kind": "full_development" if full_context else "outer_oof",
        "outer_fold": None if full_context else outer_fold_id,
        "inner_folds": list(fold_ids),
    }
    # The fold-manifest byte hash in rf_input_hashes binds all dates and order;
    # this context-local hash binds the exact selected fold-ID inventory and is
    # identical to RandomForestSelectionContext.fold_inventory_hash.
    fold_inventory_hash = logical_hash(selection_context)
    context_prefix = fit_context_prefix or outer_fold_id
    broad: dict[str, list[float]] = {
        item.candidate_id: [] for item in candidates
    }
    proxy_task_ids: list[str] = []
    for inner in folds:
        inner_fold = str(inner["fold_id"])
        for candidate in candidates:
            proxy_identity = random_forest_proxy_task_identity(
                candidate.candidate_id,
                selection_context=selection_context,
                inner_fold=inner_fold,
                fold_inventory_hash=fold_inventory_hash,
                screening_contract_hash=screening_hash,
                input_hashes=rf_input_hashes,
            )
            proxy_task_ids.append(str(proxy_identity["task_id"]))
            fit_result = _fit_generic_groups(
                dataset, inner["train_dates"], (candidate,), candidate_table,
                RF_BROAD_SEED,
                fit_context_id=f"{context_prefix}:rf_proxy:{inner_fold}",
                ae_representation_cache=ae_representation_cache,
                pca_representation_cache=pca_representation_cache,
                pspline_design_cache=pspline_design_cache,
                sparse_precompute_cache=sparse_precompute_cache,
                pspline_gram_row_block_size=pspline_gram_row_block_size,
                ae_device=ae_device,
                task_callback=task_callback,
                rf_n_estimators=RF_SCREENING_N_ESTIMATORS,
                task_identity=proxy_identity,
            )
            if fit_result.failures or candidate.candidate_id not in fit_result.predictors:
                detail = fit_result.failures[0] if fit_result.failures else None
                raise ContractError(
                    "RF screening candidate failure makes the case ineligible: "
                    f"{candidate.candidate_id}: "
                    f"{'' if detail is None else detail.error}"
                )
            try:
                rankics, _ = _daily_prediction_values(
                    dataset, inner["validation_dates"],
                    fit_result.predictors[candidate.candidate_id],
                )
            except Exception as exc:
                raise ContractError(
                    "RF screening prediction failure makes the case ineligible: "
                    f"{candidate.candidate_id}: {exc}"
                ) from exc
            if not rankics:
                raise ContractError("RF screening fold produced no Development RankIC")
            broad[candidate.candidate_id].extend(rankics)
    candidate_order = tuple(item.candidate_id for item in candidates)
    decision = rank_random_forest_screening(
        broad,
        candidate_order,
        selection_context=selection_context,
        fold_inventory_hash=fold_inventory_hash,
        screening_contract_hash=screening_hash,
        input_hashes=rf_input_hashes,
    )
    decision.pop("screening_decision_hash")
    decision["proxy_task_count"] = len(proxy_task_ids)
    decision["proxy_task_completion_hash"] = logical_hash(proxy_task_ids)
    decision["proxy_task_failure_hash"] = logical_hash([])
    decision["screening_decision_hash"] = logical_hash(decision)
    advanced = set(decision["advanced_candidate_ids"])
    stage2_candidates = tuple(
        item for item in candidates if item.candidate_id in advanced
    )
    if len(stage2_candidates) != 18:
        raise ContractError("RF Stage 2 did not receive exactly 18 candidates")
    chosen, exact_record, failures = _generic_inner_selection(
        dataset, folds, stage2_candidates, candidate_table,
        outer_fold_id=outer_fold_id,
        ae_representation_cache=ae_representation_cache,
        pca_representation_cache=pca_representation_cache,
        pspline_design_cache=pspline_design_cache,
        sparse_precompute_cache=sparse_precompute_cache,
        pspline_gram_row_block_size=pspline_gram_row_block_size,
        ae_device=ae_device,
        task_callback=task_callback,
        fit_context_prefix=f"{context_prefix}:rf_exact",
        rf_screening_contract=rf_screening_contract,
        rf_study_identity=rf_study_identity,
        rf_input_hashes=rf_input_hashes,
        rf_screening_decision=decision,
        _rf_screening_applied=True,
    )
    stage2_ids = [item.candidate_id for item in stage2_candidates]
    stage2_run_identities = {
        candidate_id: random_forest_stage2_run_identity(
            candidate_id,
            selection_context=selection_context,
            screening_decision_hash=decision["screening_decision_hash"],
            study_identity=str(rf_study_identity["study_identity"]),
            input_hashes=rf_input_hashes,
        )["run_identity"]
        for candidate_id in stage2_ids
    }
    exact_hash = logical_hash(exact_record)
    record = {
        **exact_record,
        "rf_two_stage_contract": True,
        "screening": decision,
        "screening_decision_hash": decision["screening_decision_hash"],
        "stage1_candidate_count": 72,
        "stage2_candidate_count": 18,
        "stage2_candidate_ids": stage2_ids,
        "stage2_run_identities": stage2_run_identities,
        "stage2_selection_hash": exact_hash,
        "screening_contract_logical_hash": screening_hash,
        "study_identity": rf_study_identity["study_identity"],
        "rejected_candidate_ids": decision["rejected_candidate_ids"],
    }
    return chosen, record, failures


def _generic_inner_selection(
    dataset: DevelopmentDataset,
    inner_folds: Sequence[Mapping[str, Any]],
    family_candidates: Sequence[PredictiveCandidate],
    candidate_table: Mapping[str, Any],
    *,
    outer_fold_id: str,
    ae_representation_cache: AutoencoderRepresentationCache,
    pca_representation_cache: PCARepresentationCache,
    pspline_design_cache: PSplineDesignCache,
    sparse_precompute_cache: SparsePrecomputeCache,
    pspline_gram_row_block_size: int,
    ae_device: str,
    task_callback: TaskCallback | None = None,
    fit_context_prefix: str | None = None,
    rf_screening_contract: Mapping[str, Any] | None = None,
    rf_study_identity: Mapping[str, Any] | None = None,
    rf_input_hashes: Mapping[str, str] | None = None,
    rf_screening_decision: Mapping[str, Any] | None = None,
    _rf_screening_applied: bool = False,
) -> tuple[PredictiveCandidate | None, dict[str, Any], list[dict[str, Any]]]:
    family = family_candidates[0].family
    context_prefix = fit_context_prefix or outer_fold_id
    if family == "random_forest" and not _rf_screening_applied:
        return _random_forest_two_stage_selection(
            dataset, inner_folds, family_candidates, candidate_table,
            outer_fold_id=outer_fold_id,
            ae_representation_cache=ae_representation_cache,
            pca_representation_cache=pca_representation_cache,
            pspline_design_cache=pspline_design_cache,
            sparse_precompute_cache=sparse_precompute_cache,
            pspline_gram_row_block_size=pspline_gram_row_block_size,
            ae_device=ae_device,
            task_callback=task_callback,
            fit_context_prefix=fit_context_prefix,
            rf_screening_contract=rf_screening_contract,
            rf_study_identity=rf_study_identity,
            rf_input_hashes=rf_input_hashes,
        )
    if family == "random_forest" and (
        rf_screening_decision is None
        or rf_study_identity is None
        or rf_input_hashes is None
    ):
        raise ContractError("RF Stage 2 identity is incomplete")

    def stage2_task_identity(
        candidate: PredictiveCandidate, *, inner_fold: str, seed: int, stage: str,
    ) -> Mapping[str, Any] | None:
        if family != "random_forest":
            return None
        assert rf_screening_decision is not None
        assert rf_study_identity is not None
        assert rf_input_hashes is not None
        identity = random_forest_stage2_run_identity(
            candidate.candidate_id,
            selection_context=dict(rf_screening_decision["selection_context"]),
            screening_decision_hash=str(
                rf_screening_decision["screening_decision_hash"]
            ),
            study_identity=str(rf_study_identity["study_identity"]),
            input_hashes=rf_input_hashes,
        )
        payload = {
            **identity,
            "stage": stage,
            "inner_fold": inner_fold,
            "seed": seed,
            "n_estimators": 500,
        }
        payload["task_id"] = logical_hash(payload)
        return payload
    rf_fit_success_count = 0
    rf_prediction_rows: list[dict[str, Any]] = []
    rf_tree_rows: list[dict[str, Any]] = []

    def record_rf_numerical_evidence(
        candidate: PredictiveCandidate,
        predictor: Any,
        scores: Mapping[str, np.ndarray],
        *,
        inner_fold: str,
        seed: int,
        stage: str,
    ) -> None:
        nonlocal rf_fit_success_count
        if family != "random_forest":
            return
        rf_fit_success_count += 1
        identity = {
            "stage": stage,
            "inner_fold": inner_fold,
            "candidate_id": candidate.candidate_id,
            "seed": seed,
        }
        rf_prediction_rows.append({
            **identity,
            "date_prediction_hashes": {
                value: random_forest_prediction_hash(score)
                for value, score in sorted(scores.items())
            },
        })
        try:
            tree_hash = random_forest_tree_structure_hash(predictor)
        except ContractError:
            return
        rf_tree_rows.append({**identity, "tree_structure_hash": tree_hash})
    failures: list[dict[str, Any]] = []
    broad: dict[str, list[float]] = {item.candidate_id: [] for item in family_candidates}
    broad_seed_scores: dict[tuple[str, str], Mapping[str, np.ndarray]] = {}
    failed: set[str] = set()
    for inner in inner_folds:
        active = [item for item in family_candidates if item.candidate_id not in failed]
        for group in _candidate_groups(active):
            try:
                fit_result = _fit_generic_groups(
                    dataset, inner["train_dates"], group, candidate_table, MODEL_SEEDS[0],
                    fit_context_id=f"{context_prefix}:{inner['fold_id']}",
                    ae_representation_cache=ae_representation_cache,
                    pca_representation_cache=pca_representation_cache,
                    pspline_design_cache=pspline_design_cache,
                    sparse_precompute_cache=sparse_precompute_cache,
                    pspline_gram_row_block_size=pspline_gram_row_block_size,
                    ae_device=ae_device,
                    task_callback=task_callback,
                    rf_n_estimators=500,
                    task_identity=stage2_task_identity(
                        group[0], inner_fold=str(inner["fold_id"]),
                        seed=MODEL_SEEDS[0], stage="rf_inner_broad_fit",
                    ),
                )
            except Exception as exc:
                fit_result = None
                for candidate in group:
                    failed.add(candidate.candidate_id)
                    failures.append({
                        "stage": "inner_broad", "failure_stage": "task",
                        "outer_fold_id": outer_fold_id,
                        "inner_fold_id": inner["fold_id"],
                        "candidate_id": candidate.candidate_id,
                        "checkpoint": candidate.checkpoint,
                        "error_type": type(exc).__name__,
                        "reason": "checkpoint_group_execution_failed",
                        "error": str(exc), "requested_checkpoints": [],
                        "reached_stage_count": None, "reached_checkpoints": [],
                        "unreachable_checkpoints": [],
                    })
                continue
            for failure in fit_result.failures:
                failed.add(failure.candidate_id)
                failures.append(_generic_failure_record(
                    failure, stage="inner_broad", outer_fold_id=outer_fold_id,
                    inner_fold_id=inner["fold_id"], fit_result=fit_result,
                ))
            for candidate in group:
                if candidate.candidate_id in failed:
                    continue
                try:
                    values, scores = _daily_prediction_values(
                        dataset, inner["validation_dates"],
                        fit_result.predictors[candidate.candidate_id],
                    )
                    broad[candidate.candidate_id].extend(values)
                    broad_seed_scores[(inner["fold_id"], candidate.candidate_id)] = scores
                    record_rf_numerical_evidence(
                        candidate,
                        fit_result.predictors[candidate.candidate_id],
                        scores,
                        inner_fold=str(inner["fold_id"]),
                        seed=MODEL_SEEDS[0],
                        stage="rf_inner_broad_fit",
                    )
                except Exception as exc:
                    failed.add(candidate.candidate_id)
                    failures.append({
                        "stage": "inner_broad", "outer_fold_id": outer_fold_id,
                        "inner_fold_id": inner["fold_id"], "candidate_id": candidate.candidate_id,
                        "checkpoint": candidate.checkpoint,
                        "failure_stage": "predict", "error_type": type(exc).__name__,
                        "reason": "candidate_prediction_failed", "error": str(exc),
                        "requested_checkpoints": list(fit_result.diagnostics.requested_checkpoints),
                        "reached_stage_count": fit_result.diagnostics.reached_stage_count,
                        "reached_checkpoints": list(fit_result.diagnostics.reached_checkpoints),
                        "unreachable_checkpoints": list(fit_result.diagnostics.unreachable_checkpoints),
                    })
    aligned = {key: value for key, value in broad.items() if key not in failed and value}
    if not aligned:
        return None, {
            "family": family,
            "status": "unavailable_all_candidates_failed",
            "broad_observed_best": None,
            "promoted_candidate_ids": [],
            "selected_candidate_id": None,
            "final_observed_best": None,
            "final_acceptance_set": [],
            "selection_indices_sha256": None,
        }, failures
    if len({len(value) for value in aligned.values()}) != 1:
        raise ContractError(f"{family} broad candidate RankIC is not aligned")
    order = [item.candidate_id for item in family_candidates if item.candidate_id in aligned]
    broad_selector = paired_one_se(aligned, order, multiplier=2.0)
    means = {key: float(np.mean(value)) for key, value in aligned.items()}
    top_five = sorted(order, key=lambda key: (-means[key], order.index(key)))[:5]
    promoted_ids = set(top_five) | set(broad_selector["acceptance_set"])
    promoted = [item for item in family_candidates if item.candidate_id in promoted_ids]
    final_daily: dict[str, list[float]] = {}
    if family in STOCHASTIC_FAMILIES:
        final_daily = {item.candidate_id: [] for item in promoted}
        promotion_failed: set[str] = set()
        for inner in inner_folds:
            active = [item for item in promoted if item.candidate_id not in promotion_failed]
            per_candidate: dict[str, list[Mapping[str, np.ndarray]]] = {
                item.candidate_id: [broad_seed_scores[(inner["fold_id"], item.candidate_id)]]
                for item in active
            }
            for group in _candidate_groups(active):
                for seed in MODEL_SEEDS[1:]:
                    seed_group = tuple(
                        item for item in group
                        if item.candidate_id not in promotion_failed
                    )
                    if not seed_group:
                        break
                    try:
                        fit_result = _fit_generic_groups(
                            dataset, inner["train_dates"], seed_group, candidate_table, seed,
                            fit_context_id=f"{context_prefix}:{inner['fold_id']}",
                            ae_representation_cache=ae_representation_cache,
                            pca_representation_cache=pca_representation_cache,
                            pspline_design_cache=pspline_design_cache,
                            sparse_precompute_cache=sparse_precompute_cache,
                            pspline_gram_row_block_size=pspline_gram_row_block_size,
                            ae_device=ae_device,
                            task_callback=task_callback,
                            rf_n_estimators=500,
                            task_identity=stage2_task_identity(
                                seed_group[0], inner_fold=str(inner["fold_id"]),
                                seed=seed, stage="rf_promoted_seed_refit",
                            ),
                        )
                    except Exception as exc:
                        for candidate in seed_group:
                            promotion_failed.add(candidate.candidate_id)
                            final_daily.pop(candidate.candidate_id, None)
                            failures.append({
                                "stage": "inner_seed_promotion", "failure_stage": "task",
                                "outer_fold_id": outer_fold_id,
                                "inner_fold_id": inner["fold_id"],
                                "candidate_id": candidate.candidate_id,
                                "checkpoint": candidate.checkpoint,
                                "error_type": type(exc).__name__,
                                "reason": "checkpoint_group_execution_failed",
                                "error": str(exc), "requested_checkpoints": [],
                                "reached_stage_count": None, "reached_checkpoints": [],
                                "unreachable_checkpoints": [],
                            })
                        continue
                    for failure in fit_result.failures:
                        promotion_failed.add(failure.candidate_id)
                        final_daily.pop(failure.candidate_id, None)
                        failures.append(_generic_failure_record(
                            failure, stage="inner_seed_promotion",
                            outer_fold_id=outer_fold_id,
                            inner_fold_id=inner["fold_id"], fit_result=fit_result,
                        ))
                    for candidate in seed_group:
                        if candidate.candidate_id in promotion_failed:
                            continue
                        try:
                            _, scores = _daily_prediction_values(
                                dataset, inner["validation_dates"],
                                fit_result.predictors[candidate.candidate_id],
                            )
                            per_candidate[candidate.candidate_id].append(scores)
                            record_rf_numerical_evidence(
                                candidate,
                                fit_result.predictors[candidate.candidate_id],
                                scores,
                                inner_fold=str(inner["fold_id"]),
                                seed=seed,
                                stage="rf_promoted_seed_refit",
                            )
                        except Exception as exc:
                            promotion_failed.add(candidate.candidate_id)
                            final_daily.pop(candidate.candidate_id, None)
                            failures.append({
                                "stage": "inner_seed_promotion", "failure_stage": "predict",
                                "outer_fold_id": outer_fold_id,
                                "inner_fold_id": inner["fold_id"],
                                "candidate_id": candidate.candidate_id,
                                "checkpoint": candidate.checkpoint,
                                "error_type": type(exc).__name__,
                                "reason": "candidate_prediction_failed", "error": str(exc),
                                "requested_checkpoints": list(fit_result.diagnostics.requested_checkpoints),
                                "reached_stage_count": fit_result.diagnostics.reached_stage_count,
                                "reached_checkpoints": list(fit_result.diagnostics.reached_checkpoints),
                                "unreachable_checkpoints": list(fit_result.diagnostics.unreachable_checkpoints),
                            })
                for candidate in group:
                    if candidate.candidate_id in promotion_failed:
                        continue
                    try:
                        final_daily[candidate.candidate_id].extend(_rankics_from_scores(
                            dataset, _ensemble_seed_scores(per_candidate[candidate.candidate_id]),
                        ))
                    except Exception as exc:
                        promotion_failed.add(candidate.candidate_id)
                        final_daily.pop(candidate.candidate_id, None)
                        failures.append({
                            "stage": "inner_seed_promotion", "failure_stage": "reduction",
                            "outer_fold_id": outer_fold_id,
                            "inner_fold_id": inner["fold_id"], "candidate_id": candidate.candidate_id,
                            "checkpoint": candidate.checkpoint,
                            "error_type": type(exc).__name__,
                            "reason": "candidate_seed_reduction_failed", "error": str(exc),
                            "requested_checkpoints": [], "reached_stage_count": None,
                            "reached_checkpoints": [], "unreachable_checkpoints": [],
                        })
    else:
        final_daily = {item.candidate_id: aligned[item.candidate_id] for item in promoted}
    final_order = [item.candidate_id for item in promoted if item.candidate_id in final_daily]
    if not final_order:
        return None, {
            "family": family,
            "status": "unavailable_all_promoted_candidates_failed",
            "broad_observed_best": broad_selector["observed_best"],
            "promoted_candidate_ids": [item.candidate_id for item in promoted],
            "selected_candidate_id": None,
            "final_observed_best": None,
            "final_acceptance_set": [],
            "selection_indices_sha256": None,
        }, failures
    selector = paired_one_se(final_daily, final_order)
    chosen_id = selector["acceptance_set"][0]
    chosen = next(item for item in promoted if item.candidate_id == chosen_id)
    record = {
        "family": family, "status": "selected",
        "broad_observed_best": broad_selector["observed_best"],
        "promoted_candidate_ids": [item.candidate_id for item in promoted],
        "selected_candidate_id": chosen_id, "final_observed_best": selector["observed_best"],
        "final_acceptance_set": list(selector["acceptance_set"]),
        "selection_indices_sha256": selector["indices_sha256"],
    }
    if family == "random_forest":
        record.update({
            "stage2_fit_success_count": rf_fit_success_count,
            "stage2_prediction_record_count": len(rf_prediction_rows),
            "stage2_tree_structure_record_count": len(rf_tree_rows),
            "stage2_prediction_hash": logical_hash(rf_prediction_rows),
            "stage2_tree_structure_hash": logical_hash(rf_tree_rows),
            "stage2_tree_structure_validation_passed": (
                len(rf_tree_rows) == rf_fit_success_count
            ),
        })
    return chosen, record, failures


def _pspline_gram_row_block_size(numerical_contract: Mapping[str, Any]) -> int:
    """Resolve the mandatory, frozen P-spline accumulation block size."""

    pspline_contract = numerical_contract.get("pspline_chunked_gram")
    if not isinstance(pspline_contract, Mapping):
        raise ContractError("P-spline chunked Gram numerical contract is absent")
    if pspline_contract.get("activation") != "required":
        raise ContractError("P-spline chunked Gram must be active")
    value = pspline_contract.get("row_block_size")
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ContractError("P-spline Gram row block size must be a positive integer")
    return value


def _run_predictive_batch_serial(
    batch: str,
    dataset_manifest_path: Path,
    fold_manifest_path: Path,
    candidate_table: Mapping[str, Any],
    *,
    feature_root: Path,
    label_root: Path,
    output_root: Path,
    business_revision: str,
    numerical_contract: Mapping[str, Any],
    runtime_compute: Mapping[str, Any],
    task_callback: TaskCallback | None = None,
    family_subset: Sequence[str] | None = None,
    shared_weight_cache_root: Path | None = None,
    shared_fit_cache_root: Path | None = None,
    outer_fold_ids: Sequence[str] | None = None,
    include_final_selection: bool = True,
    rf_screening_contract: Mapping[str, Any] | None = None,
    rf_study_identity: Mapping[str, Any] | None = None,
    rf_input_hashes: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    if batch not in PREDICTIVE_BATCH_FAMILIES:
        raise ContractError(f"unknown predictive batch: {batch}")
    pspline_gram_row_block_size = _pspline_gram_row_block_size(numerical_contract)
    gpu = runtime_compute.get("gpu")
    if not isinstance(gpu, Mapping):
        raise ContractError("runtime GPU routing contract is absent")
    allowed_gpu_families = tuple(gpu.get("allowed_families", ()))
    ae_device = str(gpu.get("device")) if batch == "autoencoder" else "cpu"
    if batch == "autoencoder":
        gpu_enabled = int(gpu.get("workers", -1)) == 1
        if gpu_enabled and (
            ae_device != "cuda:0"
            or not {"ae_ridge", "raw_plus_ae_ridge"}.issubset(allowed_gpu_families)
        ):
            raise ContractError("autoencoder CUDA route differs from the backend contract")
        if not gpu_enabled and (ae_device != "cpu" or allowed_gpu_families):
            raise ContractError("legacy autoencoder CPU route is inconsistent")
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    folds = json.loads(fold_manifest_path.read_text(encoding="utf-8"))
    batch_families = PREDICTIVE_BATCH_FAMILIES[batch]
    selected_families = tuple(family_subset or batch_families)
    if not selected_families or any(item not in batch_families for item in selected_families):
        raise ContractError("predictive family subset is empty or outside its batch")
    if "random_forest" in selected_families and (
        rf_screening_contract is None
        or rf_study_identity is None
        or rf_input_hashes is None
    ):
        raise ContractError("RF two-stage runtime identities are absent")
    candidates = render_predictive_candidates(
        candidate_table, selected_families,
        feature_hash=manifest["feature_inventory_logical_hash"],
    )
    dataset = DevelopmentDataset(
        manifest, feature_root, label_root,
        shared_weight_cache_root=shared_weight_cache_root,
        shared_fit_cache_root=shared_fit_cache_root,
    )
    by_family = {
        family: [item for item in candidates if item.family == family]
        for family in selected_families
    }
    predictions: list[pd.DataFrame] = []
    daily_records: list[dict[str, Any]] = []
    seed_diagnostic_records: list[dict[str, Any]] = []
    selections: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    ae_representation_cache: AutoencoderRepresentationCache = {}
    pca_representation_cache: PCARepresentationCache = {}
    pspline_design_cache: PSplineDesignCache = {}
    sparse_precompute_cache: SparsePrecomputeCache = {}
    selected_outer_ids = None if outer_fold_ids is None else set(outer_fold_ids)
    for outer in folds["outer_folds"]:
        if selected_outer_ids is not None and outer["fold_id"] not in selected_outer_ids:
            continue
        inner_folds = [item for item in folds["inner_folds"] if item["outer_fold_id"] == outer["fold_id"]]
        selected: dict[str, PredictiveCandidate] = {}
        selected_records: dict[str, Mapping[str, Any]] = {}
        for family, family_candidates in by_family.items():
            chosen, record, selection_failures = _generic_inner_selection(
                dataset, inner_folds, family_candidates, candidate_table,
                outer_fold_id=outer["fold_id"],
                ae_representation_cache=ae_representation_cache,
                pca_representation_cache=pca_representation_cache,
                pspline_design_cache=pspline_design_cache,
                sparse_precompute_cache=sparse_precompute_cache,
                pspline_gram_row_block_size=pspline_gram_row_block_size,
                ae_device=ae_device, task_callback=task_callback,
                fit_context_prefix=f"outer_selection:{outer['fold_id']}",
                rf_screening_contract=rf_screening_contract,
                rf_study_identity=rf_study_identity,
                rf_input_hashes=rf_input_hashes,
            )
            selections.append({"outer_fold_id": outer["fold_id"], **record})
            failures.extend(selection_failures)
            if chosen is not None:
                selected[family] = chosen
                selected_records[family] = record
        for family, candidate in selected.items():
            seeds = MODEL_SEEDS if family in STOCHASTIC_FAMILIES else MODEL_SEEDS[:1]
            score_maps = []
            try:
                for seed in seeds:
                    task_identity = None
                    if family == "random_forest":
                        selection_record = selected_records[family]
                        identity = random_forest_stage2_run_identity(
                            candidate.candidate_id,
                            selection_context=selection_record["screening"][
                                "selection_context"
                            ],
                            screening_decision_hash=selection_record[
                                "screening_decision_hash"
                            ],
                            study_identity=str(rf_study_identity["study_identity"]),
                            input_hashes=rf_input_hashes,
                        )
                        task_identity = {
                            **identity, "stage": "rf_outer_oof_refit",
                            "outer_fold": outer["fold_id"], "seed": seed,
                            "n_estimators": 500, "compute_oob_diagnostic": True,
                        }
                        task_identity["task_id"] = logical_hash(task_identity)
                    predictor = _fit_generic(
                        dataset, outer["train_dates"], candidate, candidate_table, seed,
                        fit_context_id=f"outer_refit:{outer['fold_id']}",
                        ae_representation_cache=ae_representation_cache,
                        pca_representation_cache=pca_representation_cache,
                        pspline_design_cache=pspline_design_cache,
                        sparse_precompute_cache=sparse_precompute_cache,
                        pspline_gram_row_block_size=pspline_gram_row_block_size,
                        ae_device=ae_device,
                        task_callback=task_callback,
                        task_identity=task_identity,
                    )
                    _, score_map = _daily_prediction_values(dataset, outer["validation_dates"], predictor)
                    score_maps.append(score_map)
            except Exception as exc:
                failures.append({
                    "stage": "outer_refit", "outer_fold_id": outer["fold_id"],
                    "candidate_id": candidate.candidate_id,
                    "error_type": type(exc).__name__, "error": str(exc),
                })
                continue
            ensemble = _ensemble_seed_scores(score_maps)
            for value, score in ensemble.items():
                day = dataset.day(value)
                if day.data_valid:
                    seed_rankics = [
                        daily_rankic(
                            seed_map[value][day.evaluation_mask],
                            day.raw_return[day.evaluation_mask],
                        ) for seed_map in score_maps
                    ]
                    pairwise = [
                        daily_rankic(
                            score_maps[left][value][day.evaluation_mask],
                            score_maps[right][value][day.evaluation_mask],
                        )
                        for left in range(len(score_maps)) for right in range(left + 1, len(score_maps))
                    ]
                    seed_diagnostic_records.append({
                        "date": value, "fold_id": outer["fold_id"], "family": family,
                        "candidate_id": candidate.candidate_id, "seed_count": len(seeds),
                        "seed_mean_rankic_min": float(min(seed_rankics)),
                        "seed_mean_rankic_max": float(max(seed_rankics)),
                        "seed_rankic_range": float(max(seed_rankics) - min(seed_rankics)),
                        "seed_pairwise_score_spearman_median": (
                            float(np.median(pairwise)) if pairwise else 1.0
                        ),
                        **{
                            f"seed_{seed}_daily_rankic": float(rankic)
                            for seed, rankic in zip(seeds, seed_rankics, strict=True)
                        },
                    })
                mask = day.prediction_mask
                predictions.append(pd.DataFrame({
                    "date": value, "code": day.codes[mask], "fold_id": outer["fold_id"],
                    "pipeline_id": family, "model_id": family,
                    "representation_id": {
                        "pcr_ridge": "pca", "weighted_pls": "pls", "ae_ridge": "ae",
                        "raw_plus_ae_ridge": "raw_plus_ae",
                    }.get(family, "raw"),
                    "preprocessing_mode": "same_day_robust_z_clip10",
                    "candidate_id": candidate.candidate_id,
                    "seed_ensemble_id": "three_seed_mean" if len(seeds) == 3 else "deterministic",
                    "continuous_score": score[mask],
                    "alpha_feature_valid_count": day.alpha_feature_valid_count[mask],
                    "prediction_valid": True, "business_revision": business_revision,
                    "data_manifest_hash": sha256_file(dataset_manifest_path),
                    "design_freeze_hash_nullable": None,
                }))
                if day.data_valid:
                    daily_records.append({
                        "date": value, "fold_id": outer["fold_id"], "family": family,
                        "candidate_id": candidate.candidate_id,
                        "daily_rankic": daily_rankic(score[day.evaluation_mask], day.raw_return[day.evaluation_mask]),
                    })
    frame = pd.concat(predictions, ignore_index=True) if predictions else pd.DataFrame(columns=[
        "date", "code", "fold_id", "pipeline_id", "model_id", "representation_id",
        "preprocessing_mode", "candidate_id", "seed_ensemble_id", "continuous_score",
        "alpha_feature_valid_count", "prediction_valid", "business_revision",
        "data_manifest_hash", "design_freeze_hash_nullable",
    ])
    prediction_path = output_root / f"predictions/{batch.upper()}_OUTER_OOF.parquet"
    prediction_path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(prediction_path, index=False)
    daily_path = output_root / f"evaluation/{batch.upper()}_DAILY_RANKIC.parquet"
    daily_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(daily_records).to_parquet(daily_path, index=False)
    seed_diagnostic_path = output_root / f"evaluation/{batch.upper()}_SEED_DIAGNOSTICS.parquet"
    pd.DataFrame(seed_diagnostic_records, columns=(None if seed_diagnostic_records else [
        "date", "fold_id", "family", "candidate_id", "seed_count",
    ])).to_parquet(seed_diagnostic_path, index=False)
    selections_path = output_root / f"{batch.upper()}_INNER_SELECTIONS.json"
    failures_path = output_root / f"{batch.upper()}_FAILURES.json"
    atomic_write_json(selections_path, {"schema_version": "intraday_ml_inner_selections_v1", "batch": batch, "selections": selections})
    full_inner = [_fold_payload(item) for item in inner_walk_forward(_parse_dates(manifest["development_dates"]))]
    exact_records: list[dict[str, Any]] = []
    if include_final_selection:
        for family, family_candidates in by_family.items():
            chosen, record, exact_failures = _generic_inner_selection(
                dataset, full_inner, family_candidates, candidate_table,
                outer_fold_id="full_development_final_config",
                ae_representation_cache=ae_representation_cache,
                pca_representation_cache=pca_representation_cache,
                pspline_design_cache=pspline_design_cache,
                sparse_precompute_cache=sparse_precompute_cache,
                pspline_gram_row_block_size=pspline_gram_row_block_size,
                ae_device=ae_device,
                task_callback=task_callback,
                rf_screening_contract=rf_screening_contract,
                rf_study_identity=rf_study_identity,
                rf_input_hashes=rf_input_hashes,
            )
            failures.extend(exact_failures)
            if chosen is None:
                exact_records.append(record)
                continue
            exact_records.append({
                **record,
                "candidate": {
                    "candidate_id": chosen.candidate_id, "family": chosen.family,
                    "base_id": chosen.base_id, "half_life_H": chosen.half_life,
                    "hyperparameters": dict(chosen.hyperparameters), "checkpoint": chosen.checkpoint,
                    "candidate_order": chosen.order, "base_config": dict(_base_row(candidate_table, chosen)),
                },
            })
    exact_path = output_root / f"{batch.upper()}_FINAL_CONFIG_SELECTIONS.json"
    atomic_write_json(exact_path, {
        "schema_version": "intraday_ml_full_development_final_config_v1", "batch": batch,
        "selection_universe_end": "2026-03-20", "validation_dates": manifest["development_dates"][-60:],
        "selections": exact_records,
    })
    atomic_write_json(failures_path, {"schema_version": "intraday_ml_candidate_failures_v1", "batch": batch, "failures": failures})
    result = {
        "schema_version": "intraday_ml_development_result_v1", "status": "complete", "batch": batch,
        "development_complete": False, "completion_scope": "family_batch",
        "candidate_count": len(candidates), "prediction_row_count": len(frame),
        "daily_rankic_row_count": len(daily_records),
        "candidate_failure_count": len({item["candidate_id"] for item in failures}),
        "predictions_path": str(prediction_path.resolve()), "predictions_sha256": sha256_file(prediction_path),
        "daily_rankic_path": str(daily_path.resolve()), "daily_rankic_sha256": sha256_file(daily_path),
        "seed_diagnostics_path": str(seed_diagnostic_path.resolve()),
        "seed_diagnostics_sha256": sha256_file(seed_diagnostic_path),
        "inner_selections_path": str(selections_path.resolve()), "inner_selections_sha256": sha256_file(selections_path),
        "final_config_selections_path": str(exact_path.resolve()), "final_config_selections_sha256": sha256_file(exact_path),
        "failures_path": str(failures_path.resolve()), "failures_sha256": sha256_file(failures_path),
        "candidate_table_logical_hash": logical_hash(candidate_table), "restricted_label_roles_opened": [],
        "rf_screening_contract_logical_hash": (
            None if rf_screening_contract is None else logical_hash(rf_screening_contract)
        ),
        "rf_study_identity": (
            None if rf_study_identity is None else rf_study_identity["study_identity"]
        ),
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result


def _predictive_resource_request(families: Sequence[str]) -> tuple[int, int, int]:
    """Return frozen CPU, host-memory and GPU tokens for one family cohort."""

    request = cohort_resource_policy(families).request
    return request.cpu_tokens, request.memory_bytes, request.gpu_tokens


def _predictive_family_cohorts(
    batch: str,
    batch_families: Mapping[str, Sequence[str]] | None = None,
) -> tuple[tuple[str, ...], ...]:
    """Keep only representations with a real cross-family cache in one worker."""

    source = PREDICTIVE_BATCH_FAMILIES if batch_families is None else batch_families
    if batch not in source:
        raise ContractError(f"unknown predictive batch: {batch}")
    families = tuple(str(item) for item in source[batch])
    if not families:
        raise ContractError(f"predictive batch family inventory is empty: {batch}")
    if batch == "autoencoder":
        # The two ridge heads must share the same (fold, H, K, seed) AE fit.
        return (families,)
    return tuple((family,) for family in families)


def _run_predictive_cohort(
    batch: str,
    dataset_manifest_path: Path,
    fold_manifest_path: Path,
    candidate_table: Mapping[str, Any],
    feature_root: Path,
    label_root: Path,
    output_root: Path,
    business_revision: str,
    numerical_contract: Mapping[str, Any],
    runtime_compute: Mapping[str, Any],
    families: tuple[str, ...],
    shared_weight_cache_root: Path,
    shared_fit_cache_root: Path,
    outer_fold_ids: tuple[str, ...],
    include_final_selection: bool,
    task_spec: TaskSpec,
    rf_screening_contract: Mapping[str, Any] | None,
    rf_study_identity: Mapping[str, Any] | None,
    rf_input_hashes: Mapping[str, str] | None,
) -> dict[str, Any]:
    result = _run_predictive_batch_serial(
        batch, dataset_manifest_path, fold_manifest_path, candidate_table,
        feature_root=feature_root, label_root=label_root, output_root=output_root,
        business_revision=business_revision, numerical_contract=numerical_contract,
        runtime_compute=runtime_compute, family_subset=families,
        shared_weight_cache_root=shared_weight_cache_root,
        shared_fit_cache_root=shared_fit_cache_root,
        outer_fold_ids=outer_fold_ids,
        include_final_selection=include_final_selection,
        rf_screening_contract=rf_screening_contract,
        rf_study_identity=rf_study_identity,
        rf_input_hashes=rf_input_hashes,
    )
    shard = commit_task_shard(output_root, task_spec, result=result)
    return {**result, "task_shard_sha256": shard.manifest_sha256}


def _read_predictive_shard(path: Path, batch: str, task_spec: TaskSpec) -> dict[str, Any]:
    load_task_shard(path, task_spec)
    prefix = batch.upper()
    return {
        "predictions": pd.read_parquet(path / f"predictions/{prefix}_OUTER_OOF.parquet"),
        "daily": pd.read_parquet(path / f"evaluation/{prefix}_DAILY_RANKIC.parquet"),
        "seed": pd.read_parquet(path / f"evaluation/{prefix}_SEED_DIAGNOSTICS.parquet"),
        "selections": json.loads((path / f"{prefix}_INNER_SELECTIONS.json").read_text(encoding="utf-8"))["selections"],
        "final": json.loads((path / f"{prefix}_FINAL_CONFIG_SELECTIONS.json").read_text(encoding="utf-8"))["selections"],
        "failures": json.loads((path / f"{prefix}_FAILURES.json").read_text(encoding="utf-8"))["failures"],
    }


def build_predictive_task_graph(
    batch: str,
    dataset_manifest_path: Path,
    fold_manifest_path: Path,
    candidate_table: Mapping[str, Any],
    *,
    numerical_contract: Mapping[str, Any],
    runtime_compute: Mapping[str, Any],
    producer_revision: str,
    rf_screening_contract: Mapping[str, Any] | None = None,
    rf_study_identity: Mapping[str, Any] | None = None,
    batch_families: Mapping[str, Sequence[str]] | None = None,
    no_rf_contract: Mapping[str, Any] | None = None,
) -> TaskGraph:
    """Build the complete immutable predictive inventory before dispatch."""

    family_map = PREDICTIVE_BATCH_FAMILIES if batch_families is None else batch_families
    if batch not in family_map:
        raise ContractError(f"unknown predictive batch: {batch}")
    selected_families = tuple(str(item) for item in family_map[batch])
    if no_rf_contract is not None:
        from .no_rf_contract import validate_no_rf_family_universe

        validate_no_rf_family_universe(
            selected_families, no_rf_contract, purpose=f"{batch}_task_graph",
        )
        from .predictive_tasks_v2 import build_fine_predictive_task_graph_v2

        manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
        fold_document = json.loads(fold_manifest_path.read_text(encoding="utf-8"))
        rendered = render_predictive_candidates(
            candidate_table, selected_families,
            feature_hash=manifest["feature_inventory_logical_hash"],
        )
        input_hashes = {
            "dataset_manifest": sha256_file(dataset_manifest_path),
            "fold_manifest": sha256_file(fold_manifest_path),
            "candidate_table": logical_hash(candidate_table),
            "numerical_contract": logical_hash(numerical_contract),
            "runtime_compute": logical_hash(runtime_compute),
            "no_rf_contract": logical_hash(no_rf_contract),
        }
        return build_fine_predictive_task_graph_v2(
            stage=batch, dataset_manifest=manifest, fold_manifest=fold_document,
            candidates=rendered, input_hashes=input_hashes,
            producer_revision=producer_revision,
            base_config_path=str(candidate_table.get(
                "schema_version", "intraday_ml_candidate_tables_v2",
            )),
        )
    folds = json.loads(fold_manifest_path.read_text(encoding="utf-8"))
    outer_ids = tuple(str(item["fold_id"]) for item in folds["outer_folds"])
    input_hashes = {
        "dataset_manifest": sha256_file(dataset_manifest_path),
        "fold_manifest": sha256_file(fold_manifest_path),
        "candidate_table": logical_hash(candidate_table),
        "numerical_contract": logical_hash(numerical_contract),
        "runtime_compute": logical_hash(runtime_compute),
    }
    if "random_forest" in selected_families and (
        rf_screening_contract is None or rf_study_identity is None
    ):
        raise ContractError("RF task graph lacks two-stage contract identities")
    tasks: list[TaskSpec] = []
    for cohort_index, families in enumerate(_predictive_family_cohorts(batch, family_map)):
        policy = cohort_resource_policy(families)
        task_input_hashes = input_hashes
        if families == ("random_forest",):
            assert rf_screening_contract is not None
            assert rf_study_identity is not None
            task_input_hashes = {
                **input_hashes,
                "rf_screening_contract": logical_hash(rf_screening_contract),
                "rf_study_identity": str(rf_study_identity["study_identity"]),
            }
        for fold_id in (*outer_ids, "full_development_final_config"):
            is_final = fold_id == "full_development_final_config"
            task_id = logical_hash([batch, fold_id, "family_cohort", list(families)])
            tasks.append(TaskSpec(
                task_id=task_id,
                stage=batch,
                family=families[0],
                selection_context={
                    "kind": "full_development_final_config" if is_final else "outer_oof",
                    "batch": batch,
                    "family_cohort": list(families),
                },
                outer_fold=None if is_final else fold_id,
                inner_fold=None,
                H=None,
                base_config={"family_cohort": list(families)},
                base_config_path=None,
                seed=0,
                checkpoint_group="family_cohort",
                input_hashes=task_input_hashes,
                dependencies=(),
                resource_request=policy.request,
                estimated_cost=policy.estimated_cost,
                producer_revision=producer_revision,
                candidate="family_cohort",
                order=len(tasks),
                max_concurrency=policy.max_concurrency,
            ))
    return TaskGraph(tuple(tasks))


def run_predictive_batch(
    batch: str,
    dataset_manifest_path: Path,
    fold_manifest_path: Path,
    candidate_table: Mapping[str, Any],
    *,
    feature_root: Path,
    label_root: Path,
    output_root: Path,
    scratch_root: Path | None = None,
    business_revision: str,
    numerical_contract: Mapping[str, Any],
    runtime_compute: Mapping[str, Any],
    task_callback: TaskCallback | None = None,
    task_graph: TaskGraph | None = None,
    rf_screening_contract: Mapping[str, Any] | None = None,
    rf_study_identity: Mapping[str, Any] | None = None,
    batch_families: Mapping[str, Sequence[str]] | None = None,
    no_rf_contract: Mapping[str, Any] | None = None,
    family_policy: Mapping[str, Any] | None = None,
    retry_limit: int = 1,
    retry_backoff_seconds: float = 0.0,
) -> dict[str, Any]:
    """Execute independent family cohorts under the frozen three-token scheduler."""

    family_map = PREDICTIVE_BATCH_FAMILIES if batch_families is None else batch_families
    if batch not in family_map:
        raise ContractError(f"unknown predictive batch: {batch}")
    from .resource_scheduler import ResourceRequest, ResourceScheduler, ScheduledTask

    cohorts = _predictive_family_cohorts(batch, family_map)
    selected_families = tuple(str(item) for item in family_map[batch])
    if no_rf_contract is not None:
        from .no_rf_contract import validate_no_rf_family_universe

        validate_no_rf_family_universe(
            selected_families, no_rf_contract, purpose=f"{batch}_execution",
        )
    shard_root = (
        Path(scratch_root) / "predictive_scheduler"
        if scratch_root is not None
        else output_root / ".predictive_scheduler"
    )
    fold_document = json.loads(fold_manifest_path.read_text(encoding="utf-8"))
    outer_ids = tuple(item["fold_id"] for item in fold_document["outer_folds"])
    rf_input_hashes = {
        "dataset_manifest": sha256_file(dataset_manifest_path),
        "fold_manifest": sha256_file(fold_manifest_path),
        "candidate_table": logical_hash(candidate_table),
        "numerical_contract": logical_hash(numerical_contract),
        "runtime_compute": logical_hash(runtime_compute),
    }
    if "random_forest" in selected_families and (
        rf_screening_contract is None or rf_study_identity is None
    ):
        raise ContractError("RF execution lacks two-stage contract identities")
    graph = task_graph or build_predictive_task_graph(
        batch, dataset_manifest_path, fold_manifest_path, candidate_table,
        numerical_contract=numerical_contract, runtime_compute=runtime_compute,
        producer_revision=business_revision,
        rf_screening_contract=rf_screening_contract,
        rf_study_identity=rf_study_identity,
        batch_families=family_map,
        no_rf_contract=no_rf_contract,
    )
    fine_phases = {
        "coarse_screen_fit", "coarse_screen_reducer", "inner_broad_fit",
        "broad_selection_reducer", "promoted_seed_fit",
        "final_selection_reducer", "outer_refit", "outer_oof_reducer",
    }
    observed_phases = {
        str(task.selection_context.get("phase", "")) for task in graph.tasks
    }
    if observed_phases and observed_phases.issubset(fine_phases):
        if scratch_root is None:
            scratch_root = output_root / ".predictive_v2_scratch"
        from .predictive_execution_v2 import run_fine_predictive_batch_v2

        return run_fine_predictive_batch_v2(
            batch=batch, graph=graph,
            dataset_manifest_path=dataset_manifest_path,
            fold_manifest_path=fold_manifest_path,
            candidate_table=candidate_table, selected_families=selected_families,
            feature_root=feature_root, label_root=label_root,
            output_root=output_root, scratch_root=Path(scratch_root),
            business_revision=business_revision,
            runtime_compute=runtime_compute, family_policy=family_policy,
            pspline_row_block_size=_pspline_gram_row_block_size(numerical_contract),
            task_callback=task_callback, retry_limit=retry_limit,
            retry_backoff_seconds=retry_backoff_seconds,
        )
    expected_count = len(cohorts) * (len(outer_ids) + 1)
    if graph.total_units != expected_count:
        raise ContractError("predictive static task inventory count differs")
    inventory_artifact = materialize_task_inventory(graph, output_root)
    tasks = []
    task_context: dict[str, tuple[tuple[str, ...], str]] = {}
    graph_by_id = {item.task_id: item for item in graph.tasks}
    for index, families in enumerate(cohorts):
        for fold_id in (*outer_ids, "full_development_final_config"):
            is_final = fold_id == "full_development_final_config"
            task_id = logical_hash([batch, fold_id, "family_cohort", list(families)])
            spec = graph_by_id.get(task_id)
            if spec is None:
                raise ContractError("predictive task is absent from static inventory")
            cohort_root = shard_root / f"{index:02d}_{'_'.join(families)}_{fold_id}"
            tasks.append(ScheduledTask(
                task_id, families[0], spec.resource_request,
                _run_predictive_cohort,
                (
                    batch, dataset_manifest_path, fold_manifest_path, candidate_table,
                    feature_root, label_root, cohort_root, business_revision,
                    numerical_contract, runtime_compute, families, shard_root / "shared_weights",
                    shard_root / "shared_fit_arrays", () if is_final else (fold_id,), is_final,
                    spec,
                    rf_screening_contract if families == ("random_forest",) else None,
                    rf_study_identity if families == ("random_forest",) else None,
                    rf_input_hashes if families == ("random_forest",) else None,
                ),
                estimated_cost=spec.estimated_cost,
                dependencies=spec.dependencies,
                max_concurrency=spec.max_concurrency,
                task_spec=spec,
            ))
            task_context[task_id] = (families, fold_id)
    scheduler_contract = {"runtime_compute": runtime_compute}
    if family_policy is not None:
        scheduler_contract["family_policy"] = family_policy
    scheduler = ResourceScheduler(
        scheduler_contract, retry_limit=retry_limit,
        retry_backoff_seconds=retry_backoff_seconds,
    )
    progress_active: set[str] = set()

    def scheduler_progress(
        event: str, task: ScheduledTask, detail: Mapping[str, Any],
    ) -> None:
        if task_callback is None:
            return
        if event == "start":
            families, fold_id = task_context[task.task_id]
            task_callback("start", {
                "task_id": task.task_id, "family": "+".join(families),
                "fold": fold_id, "candidate": "family_cohort", "seed": 0,
                "pid": int(detail["pid"]),
            })
            progress_active.add(task.task_id)
        elif event == "complete":
            if task.task_id in progress_active:
                task_callback("finish", {"task_id": task.task_id})
                progress_active.remove(task.task_id)
        elif event == "retry":
            if task.task_id in progress_active:
                task_callback("retry", {"task_id": task.task_id})
                progress_active.remove(task.task_id)
        elif event == "heartbeat":
            if task.task_id in progress_active:
                task_callback("heartbeat", {"task_id": task.task_id})

    scheduled = scheduler.run(tuple(tasks), event_callback=scheduler_progress)

    reducer: DeterministicReducer[dict[str, Any]] = DeterministicReducer(graph)
    for item in scheduled:
        spec = graph.task(item.task_id)
        root = Path(item.value["predictions_path"]).parents[1]
        shard = load_task_shard(root, spec)
        reducer.add(
            item.task_id, _read_predictive_shard(root, batch, spec),
            shard_sha256=shard.manifest_sha256,
        )
    shards = [value for _, value in reducer.ordered_items()]
    family_order = {family: index for index, family in enumerate(selected_families)}
    fold_order = {
        item["fold_id"]: index
        for index, item in enumerate(fold_document["outer_folds"])
    }
    prediction_shards = [item["predictions"] for item in shards if not item["predictions"].empty]
    predictions = pd.concat(prediction_shards, ignore_index=True) if prediction_shards else pd.DataFrame(columns=[
        "date", "code", "fold_id", "pipeline_id", "model_id", "representation_id",
        "preprocessing_mode", "candidate_id", "seed_ensemble_id", "continuous_score",
        "alpha_feature_valid_count", "prediction_valid", "business_revision",
        "data_manifest_hash", "design_freeze_hash_nullable",
    ])
    predictions["__fold_order"] = predictions["fold_id"].map(fold_order)
    predictions["__family_order"] = predictions["pipeline_id"].map(family_order)
    predictions = predictions.sort_values(
        ["__fold_order", "__family_order", "date", "code"], kind="stable",
    ).drop(columns=["__fold_order", "__family_order"]).reset_index(drop=True)
    daily_shards = [item["daily"] for item in shards if not item["daily"].empty]
    daily = pd.concat(daily_shards, ignore_index=True) if daily_shards else pd.DataFrame()
    if not daily.empty:
        daily["__fold_order"] = daily["fold_id"].map(fold_order)
        daily["__family_order"] = daily["family"].map(family_order)
        daily = daily.sort_values(
            ["__fold_order", "__family_order", "date"], kind="stable",
        ).drop(columns=["__fold_order", "__family_order"]).reset_index(drop=True)
    seed_shards = [item["seed"] for item in shards if not item["seed"].empty]
    seed = pd.concat(seed_shards, ignore_index=True) if seed_shards else pd.DataFrame()
    if not seed.empty:
        seed["__fold_order"] = seed["fold_id"].map(fold_order)
        seed["__family_order"] = seed["family"].map(family_order)
        seed = seed.sort_values(
            ["__fold_order", "__family_order", "date"], kind="stable",
        ).drop(columns=["__fold_order", "__family_order"]).reset_index(drop=True)
    selections = [record for item in shards for record in item["selections"]]
    selections.sort(key=lambda item: (fold_order[item["outer_fold_id"]], family_order[item["family"]]))
    exact_records = [record for item in shards for record in item["final"]]
    exact_records.sort(key=lambda item: family_order[item["family"]])
    failures = [record for item in shards for record in item["failures"]]
    failures.sort(key=lambda item: (
        fold_order.get(item["outer_fold_id"], len(fold_order)),
        family_order.get(next((c.family for c in render_predictive_candidates(
            candidate_table, selected_families,
            feature_hash=json.loads(dataset_manifest_path.read_text(encoding="utf-8"))["feature_inventory_logical_hash"],
        ) if c.candidate_id == item["candidate_id"]), ""), len(family_order)),
        item["stage"], item.get("inner_fold_id", ""), item["candidate_id"],
    ))

    rf_screening_path: Path | None = None
    rf_selection_universe_hash: str | None = None
    if "random_forest" in selected_families:
        assert rf_screening_contract is not None
        assert rf_study_identity is not None
        rf_records = [
            item for item in (*selections, *exact_records)
            if item.get("family") == "random_forest"
        ]
        decisions = {
            str(item["screening"]["selection_context"]["context_id"]): item["screening"]
            for item in rf_records
        }
        if len(decisions) != len(outer_ids) + 1:
            raise ContractError("RF screening decision context inventory is incomplete")
        rf_selection_universe_hash = random_forest_selection_universe_hash(
            decisions, study_identity=str(rf_study_identity["study_identity"]),
        )
        rf_screening_path = output_root / "RF_SCREENING_DECISIONS.json"
        atomic_write_json(rf_screening_path, {
            "schema_version": "intraday_ml_rf_screening_result_v1",
            "status": "complete",
            "business_run_revision": business_revision,
            "study_identity": rf_study_identity["study_identity"],
            "screening_contract_logical_hash": logical_hash(rf_screening_contract),
            "selection_universe_hash": rf_selection_universe_hash,
            "contexts": [decisions[key] for key in sorted(decisions)],
            "context_count": len(decisions),
            "validator_passed": False,
            "eligible_as_parent": False,
            "parent_eligibility": "pending_full_validator",
            "restricted_label_roles_opened": [],
            "compatible_with_intraday_ml_exact_contract_v1": False,
        })

    prefix = batch.upper()
    prediction_path = output_root / f"predictions/{prefix}_OUTER_OOF.parquet"
    daily_path = output_root / f"evaluation/{prefix}_DAILY_RANKIC.parquet"
    seed_path = output_root / f"evaluation/{prefix}_SEED_DIAGNOSTICS.parquet"
    for path in (prediction_path, daily_path, seed_path):
        path.parent.mkdir(parents=True, exist_ok=True)
    predictions.to_parquet(prediction_path, index=False)
    daily.to_parquet(daily_path, index=False)
    seed.to_parquet(seed_path, index=False)
    selections_path = output_root / f"{prefix}_INNER_SELECTIONS.json"
    exact_path = output_root / f"{prefix}_FINAL_CONFIG_SELECTIONS.json"
    failures_path = output_root / f"{prefix}_FAILURES.json"
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    atomic_write_json(selections_path, {"schema_version": "intraday_ml_inner_selections_v1", "batch": batch, "selections": selections})
    atomic_write_json(exact_path, {
        "schema_version": "intraday_ml_full_development_final_config_v1", "batch": batch,
        "selection_universe_end": "2026-03-20", "validation_dates": manifest["development_dates"][-60:],
        "selections": exact_records,
    })
    atomic_write_json(failures_path, {"schema_version": "intraday_ml_candidate_failures_v1", "batch": batch, "failures": failures})
    candidates = render_predictive_candidates(
        candidate_table, selected_families,
        feature_hash=manifest["feature_inventory_logical_hash"],
    )
    result = {
        "schema_version": "intraday_ml_development_result_v1", "status": "complete", "batch": batch,
        "development_complete": False, "completion_scope": "family_batch",
        "candidate_count": len(candidates), "prediction_row_count": len(predictions),
        "daily_rankic_row_count": len(daily),
        "candidate_failure_count": len({item["candidate_id"] for item in failures}),
        "predictions_path": str(prediction_path.resolve()), "predictions_sha256": sha256_file(prediction_path),
        "daily_rankic_path": str(daily_path.resolve()), "daily_rankic_sha256": sha256_file(daily_path),
        "seed_diagnostics_path": str(seed_path.resolve()), "seed_diagnostics_sha256": sha256_file(seed_path),
        "inner_selections_path": str(selections_path.resolve()), "inner_selections_sha256": sha256_file(selections_path),
        "final_config_selections_path": str(exact_path.resolve()), "final_config_selections_sha256": sha256_file(exact_path),
        "failures_path": str(failures_path.resolve()), "failures_sha256": sha256_file(failures_path),
        "candidate_table_logical_hash": logical_hash(candidate_table), "restricted_label_roles_opened": [],
        "rf_screening_decisions_path": (
            None if rf_screening_path is None else str(rf_screening_path.resolve())
        ),
        "rf_screening_decisions_sha256": (
            None if rf_screening_path is None else sha256_file(rf_screening_path)
        ),
        "rf_screening_contract_logical_hash": (
            None if rf_screening_contract is None else logical_hash(rf_screening_contract)
        ),
        "rf_selection_universe_hash": rf_selection_universe_hash,
        "rf_study_identity": (
            None if rf_study_identity is None else rf_study_identity["study_identity"]
        ),
        "resource_scheduler": scheduler.contract_record(),
        "task_inventory": graph.inventory_record(),
        "task_inventory_artifact": inventory_artifact,
        "deterministic_reduction": reducer.provenance_record(),
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result


def _diagnosis_arrays(dataset: DevelopmentDataset, values: Sequence[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    x_parts, y_parts, codes = [], [], []
    valid_index = 0
    for value in values:
        day = dataset.day(value)
        if not day.data_valid:
            continue
        mask = day.evaluation_mask
        x_parts.append(day.features[mask])
        y_parts.append(day.raw_return[mask])
        codes.append(np.full(int(mask.sum()), valid_index, dtype=np.int32))
        valid_index += 1
    if valid_index < 20:
        raise ContractError("structural diagnosis requires at least 20 data-valid dates")
    return np.vstack(x_parts), np.concatenate(y_parts), np.concatenate(codes)


def run_structural_diagnosis(
    dataset_manifest_path: Path,
    fold_manifest_path: Path,
    *,
    feature_root: Path,
    label_root: Path,
    output_root: Path,
) -> dict[str, Any]:
    stage_started = time.perf_counter()
    phase_seconds: dict[str, float] = {}
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    folds = json.loads(fold_manifest_path.read_text(encoding="utf-8"))
    dataset = DevelopmentDataset(manifest, feature_root, label_root)
    started = time.perf_counter()
    x, raw_return, date_codes = _diagnosis_arrays(dataset, manifest["development_dates"])
    phase_seconds["assembly"] = time.perf_counter() - started
    started = time.perf_counter()
    weights = equal_date_structural_weights(date_codes)
    pca = weighted_pca(x, weights)
    ica_whitened = pca.transform(x, n_components=40) / np.sqrt(
        np.maximum(pca.eigenvalues[:40], 1e-12)
    )
    pca_path = output_root / "diagnostics/STRUCTURAL_PCA.npz"
    atomic_write_npz(
        pca_path, mean=pca.mean, eigenvalues=pca.eigenvalues, components=pca.components,
    )
    phase_seconds["pca_and_ica_whitening"] = time.perf_counter() - started
    started = time.perf_counter()
    cluster_folds: dict[str, dict[str, list[int]]] = {}
    for outer in folds["outer_folds"]:
        fold_x, _, fold_dates = _diagnosis_arrays(dataset, outer["train_dates"])
        clusters = weighted_correlation_clusters(fold_x, equal_date_structural_weights(fold_dates))
        cluster_folds[outer["fold_id"]] = {
            name: values for name, values in clusters.items() if len(values) >= 2
        }
    cluster_path = output_root / "diagnostics/TRAIN_ONLY_CORRELATION_CLUSTERS.json"
    atomic_write_json(cluster_path, {
        "schema_version": "intraday_ml_train_only_correlation_clusters_v1",
        "distance": "1-abs(weighted_corr)", "linkage": "average", "cut_distance": 0.30,
        "folds": cluster_folds,
    })
    phase_seconds["correlation_clusters"] = time.perf_counter() - started
    started = time.perf_counter()
    ipca_statistics = prepare_ipca_statistics(x, raw_return, date_codes)
    phase_seconds["ipca_statistics"] = time.perf_counter() - started

    global _STRUCTURAL_FEATURES, _STRUCTURAL_RETURNS, _STRUCTURAL_DATE_CODES
    global _STRUCTURAL_ICA_WHITENED, _STRUCTURAL_IPCA_STATISTICS
    _STRUCTURAL_FEATURES = x
    _STRUCTURAL_RETURNS = raw_return
    _STRUCTURAL_DATE_CODES = date_codes
    _STRUCTURAL_ICA_WHITENED = ica_whitened
    _STRUCTURAL_IPCA_STATISTICS = ipca_statistics
    cpu_workers = int(os.environ.get("ALGOBENCH_ML_STRUCTURAL_CPU_WORKERS", "1"))
    cpu_tokens = int(os.environ.get(
        "ALGOBENCH_ML_STRUCTURAL_CPU_TOKENS", str(cpu_workers),
    ))
    memory_token_bytes = int(os.environ.get(
        "ALGOBENCH_ML_STRUCTURAL_MEMORY_TOKEN_BYTES", str(8 * 1024**3),
    ))
    if cpu_workers < 1 or cpu_workers > 16:
        raise ContractError("structural CPU workers must be real-data calibrated in [1,16]")
    if cpu_tokens != cpu_workers or memory_token_bytes <= 0:
        raise ContractError("structural resource tokens differ from calibration")
    cpu_units = tuple(
        [("ica", dimension, seed) for dimension in (5, 10, 20, 40) for seed in MODEL_SEEDS]
        + [("ipca", dimension, None) for dimension in (1, 2, 3, 5, 8, 10)]
    )
    executor_type: Any
    executor_kwargs: dict[str, Any] = {"max_workers": cpu_workers}
    if os.name == "posix" and "fork" in mp.get_all_start_methods():
        executor_type = ProcessPoolExecutor
        executor_kwargs["mp_context"] = mp.get_context("fork")
    else:  # pragma: no cover - formal execution is the frozen Linux host.
        executor_type = ThreadPoolExecutor
    cae_records: list[dict[str, Any]] = []
    from .execution_contracts import ResourceRequest
    from .resource_scheduler import _GlobalTokenLease

    cpu_started = time.perf_counter()
    with _GlobalTokenLease(ResourceRequest(
        cpu_tokens, memory_token_bytes, 1,
    )):
        executor = executor_type(**executor_kwargs)
        futures = {
            unit: executor.submit(_fit_structural_cpu_unit, *unit)
            for unit in cpu_units
        }
        cae_started = time.perf_counter()
        try:
            cae_data = prepare_conditional_ae_data(
                x, raw_return, date_codes, device="cuda:0",
            )
            for dimension in (1, 2, 3, 5, 8, 10):
                for seed in MODEL_SEEDS:
                    fit = fit_conditional_autoencoder(
                        x, raw_return, date_codes, latent_dimension=dimension,
                        seed=seed, device="cuda:0", prepared=cae_data,
                    )
                    path = output_root / f"diagnostics/CAE_K{dimension}_SEED{seed}.npz"
                    atomic_write_npz(
                        path, beta=fit["beta"], factors=fit["factors"],
                        reconstruction=fit["reconstruction"], objective_history=np.asarray(fit["objective_history"]),
                    )
                    cae_records.append({
                        "dimension": dimension, "seed": seed, "epochs": fit["epochs"],
                        "role": fit["role"], "prediction_eligible": fit["prediction_eligible"],
                        "device": fit["device"],
                        "path": str(path.resolve()), "sha256": sha256_file(path),
                    })
            phase_seconds["conditional_autoencoder_gpu"] = (
                time.perf_counter() - cae_started
            )
            fitted_cpu = {unit: futures[unit].result() for unit in cpu_units}
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
    phase_seconds["ica_ipca_cpu_overlapped_wall"] = time.perf_counter() - cpu_started
    phase_seconds["ica_ipca_cpu_work"] = sum(
        float(record[1]) for record in fitted_cpu.values()
    )

    ica_records: list[dict[str, Any]] = []
    for dimension in (5, 10, 20, 40):
        reference = None
        for seed in MODEL_SEEDS:
            fit, unit_seconds = fitted_cpu[("ica", dimension, seed)]
            components = np.asarray(fit["components"], dtype=np.float64).T
            if reference is None:
                reference = components
                order = np.arange(dimension)
                aligned = components
            else:
                aligned, order = align_components(reference, components)
            path = output_root / f"diagnostics/ICA_K{dimension}_SEED{seed}.npz"
            atomic_write_npz(path, components=aligned, alignment_order=order)
            ica_records.append({
                "dimension": dimension, "seed": seed,
                "iterations": int(fit["iterations"]), "wall_seconds": unit_seconds,
                "path": str(path.resolve()), "sha256": sha256_file(path),
            })
    ipca_records: list[dict[str, Any]] = []
    for dimension in (1, 2, 3, 5, 8, 10):
        fit, unit_seconds = fitted_cpu[("ipca", dimension, None)]
        path = output_root / f"diagnostics/IPCA_K{dimension}.npz"
        atomic_write_npz(
            path, gamma=fit.gamma, factors=fit.factors, intercepts=fit.intercepts,
            objective_history=np.asarray(fit.objective_history),
        )
        ipca_records.append({
            "dimension": dimension, "iterations": len(fit.objective_history),
            "final_objective": fit.objective_history[-1], "role": fit.role,
            "wall_seconds": unit_seconds,
            "path": str(path.resolve()), "sha256": sha256_file(path),
        })
    phase_seconds["stage_wall_seconds"] = time.perf_counter() - stage_started
    summary = {
        "schema_version": "intraday_ml_structural_diagnosis_v1", "status": "complete",
        "row_count": len(x), "date_count": int(np.unique(date_codes).size),
        "pca": {
            "path": str(pca_path.resolve()), "sha256": sha256_file(pca_path),
            "numerical_rank": pca.numerical_rank, "condition_number": pca.condition_number,
            "participation_ratio": pca.participation_ratio, "effective_rank": pca.effective_rank,
            "cumulative_dimensions": pca.cumulative_dimensions,
        },
        "ica": ica_records, "ipca": ipca_records, "conditional_autoencoder": cae_records,
        "cpu_workers": cpu_workers, "cpu_tokens": cpu_tokens,
        "memory_token_bytes": memory_token_bytes,
        "gpu_tokens": 1, "phase_seconds": phase_seconds,
        "prediction_artifacts_created": False,
        "correlation_clusters_path": str(cluster_path.resolve()),
        "correlation_clusters_sha256": sha256_file(cluster_path),
        "restricted_label_roles_opened": [],
    }
    summary_path = output_root / "STRUCTURAL_DIAGNOSIS.json"
    atomic_write_json(summary_path, summary)
    result = {
        "schema_version": "intraday_ml_development_result_v1", "status": "complete",
        "development_complete": False, "completion_scope": "diagnosis_batch",
        "batch": "structural_diagnosis", "diagnosis_path": str(summary_path.resolve()),
        "diagnosis_sha256": sha256_file(summary_path), "restricted_label_roles_opened": [],
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result


def run_combinations_portfolios(
    prediction_paths: Sequence[Path],
    dataset_manifest_path: Path,
    *,
    feature_root: Path,
    label_root: Path,
    output_root: Path,
    no_rf_contract: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    dataset = DevelopmentDataset(manifest, feature_root, label_root)
    if not prediction_paths:
        raise ContractError("portfolio batch requires manifest-declared OOF predictions")
    required = {"date", "code", "pipeline_id", "continuous_score", "prediction_valid"}
    records: list[dict[str, Any]] = []
    previous_weights: dict[str, dict[str, float]] = {}
    observed_families: list[str] = []
    for prediction_path in prediction_paths:
        predictions = pd.read_parquet(
            prediction_path, columns=sorted(required),
        )
        if (
            required - set(predictions)
            or predictions.duplicated(["date", "code", "pipeline_id"]).any()
        ):
            raise ContractError("OOF prediction schema/keys are invalid for portfolios")
        observed_families.extend(
            str(value).split("__", 1)[0]
            for value in predictions["pipeline_id"].drop_duplicates()
        )
        for value, date_frame in predictions.groupby("date", sort=True):
            day = dataset.metadata(str(value))
            if not day.data_valid:
                continue
            code_index = pd.Index(day.codes.astype(str))
            for pipeline, frame in date_frame.groupby("pipeline_id", sort=True):
                positions = code_index.get_indexer(frame["code"].astype(str))
                if np.any(positions < 0):
                    raise ContractError(
                        f"portfolio label join failed: {value}/{pipeline}"
                    )
                raw_return = day.raw_return[positions]
                label_valid = day.evaluation_mask[positions]
                continuous_score = frame["continuous_score"].to_numpy(
                    dtype=np.float64
                )
                prediction_universe = (
                    frame["prediction_valid"].to_numpy(dtype=bool)
                    & np.isfinite(continuous_score)
                )
                evaluation = prediction_universe & label_valid
                scores = continuous_score[evaluation]
                returns = raw_return[evaluation]
                deciles = decile_returns(scores, returns)
                all_scores = continuous_score[prediction_universe]
                all_codes = frame["code"].astype(str).to_numpy()[
                    prediction_universe
                ]
                weights = continuous_rank_weights(all_scores)
                valid_return = raw_return[prediction_universe]
                valid_mask = label_valid[prediction_universe]
                gross = gross_signal_return(
                    weights, np.where(valid_mask, valid_return, np.nan)
                )
                current = {
                    code: float(weight)
                    for code, weight in zip(all_codes, weights, strict=True)
                }
                previous = previous_weights.get(str(pipeline), {})
                records.append({
                    "date": str(value), "pipeline_id": str(pipeline),
                    "n_prediction": int(prediction_universe.sum()),
                    "n_evaluation": int(evaluation.sum()),
                    "q10_minus_q1_raw": deciles["raw_q10_minus_q1"],
                    "q10_minus_q1_gross1": deciles["gross1_q10_minus_q1"],
                    "continuous_gross_return": gross["gross_return"],
                    "missing_label_weight_mass": gross[
                        "unobserved_absolute_weight"
                    ],
                    "cross_day_weight_churn": (
                        cross_day_weight_churn(previous, current)
                        if previous else None
                    ),
                    "intraday_round_trip_gross_turnover": (
                        intraday_round_trip_gross_turnover(weights)
                    ),
                    "tradable_or_net_fields_created": False,
                })
                previous_weights[str(pipeline)] = current
        del predictions
    if no_rf_contract is not None:
        from .no_rf_contract import NO_RF_FAMILY, validate_no_rf_family_universe

        families = tuple(dict.fromkeys(observed_families))
        if NO_RF_FAMILY in families:
            raise ContractError("random_forest is forbidden in no-RF portfolio inputs")
        validate_no_rf_family_universe(
            families, no_rf_contract, purpose="combinations_portfolios",
        )
    result_frame = pd.DataFrame(records)
    path = output_root / "PORTFOLIO_DIAGNOSTICS.parquet"
    result_frame.to_parquet(path, index=False)
    result = {
        "schema_version": "intraday_ml_development_result_v1", "status": "complete",
        "development_complete": False, "completion_scope": "portfolio_batch",
        "batch": "combinations_portfolios", "portfolio_path": str(path.resolve()),
        "portfolio_sha256": sha256_file(path), "row_count": len(result_frame),
        "pipeline_count": int(result_frame["pipeline_id"].nunique()),
        "tradable_or_net_fields_created": False, "restricted_label_roles_opened": [],
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result
