"""Immutable raw-linear path tasks and read-only worker execution.

This module owns model-family work only.  Dispatch, retry, progress and resource
accounting remain in the common execution core.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from threadpoolctl import threadpool_limits

from .artifacts import sha256_file
from .contracts import ContractError
from .execution_contracts import FrozenMapping, TaskSpec
from .linear_models import (
    ELASTIC_FRACTIONS,
    ELASTIC_L1_RATIOS,
    LASSO_FRACTIONS,
    RIDGE_LAMBDAS,
    CoordinateDescentPrecompute,
    LinearFit,
    WeightedSufficientStatistics,
    fit_coordinate_descent_path_candidates,
    fit_weighted_ridge_from_statistics,
    fit_weighted_ridge_path_from_statistics,
    prepare_weighted_sufficient_statistics,
    weighted_lambda_max_from_statistics,
)
from .metrics import daily_rankic
from .task_graph import TaskGraph
from .weights import HALF_LIVES


RAW_LINEAR_FAMILIES = ("raw_ridge", "raw_lasso", "raw_elastic_net")


@dataclass(frozen=True)
class RawLinearCandidateSpec:
    candidate_id: str
    family: str
    base_id: str
    half_life: int
    hyperparameters: Mapping[str, Any]
    order: int

    def __post_init__(self) -> None:
        if (
            not self.candidate_id or self.family not in RAW_LINEAR_FAMILIES
            or self.half_life not in HALF_LIVES or not self.base_id
            or not isinstance(self.order, int) or self.order < 0
        ):
            raise ContractError("raw-linear candidate identity is invalid")
        object.__setattr__(self, "hyperparameters", FrozenMapping(dict(self.hyperparameters)))

    @classmethod
    def from_candidate(cls, candidate: Any) -> "RawLinearCandidateSpec":
        return cls(
            candidate_id=str(candidate.candidate_id), family=str(candidate.family),
            base_id=str(candidate.base_id), half_life=int(candidate.half_life),
            hyperparameters=dict(candidate.hyperparameters), order=int(candidate.order),
        )


@dataclass(frozen=True)
class RawLinearValidationDay:
    value: str
    features: np.ndarray
    raw_return: np.ndarray
    evaluation_mask: np.ndarray
    data_valid: bool

    def __post_init__(self) -> None:
        features = np.asarray(self.features)
        raw_return = np.asarray(self.raw_return)
        mask = np.asarray(self.evaluation_mask)
        if (
            not self.value or features.ndim != 2
            or raw_return.shape != (features.shape[0],)
            or mask.shape != raw_return.shape or mask.dtype != np.bool_
        ):
            raise ContractError("raw-linear validation day arrays do not align")


@dataclass(frozen=True)
class RawLinearFoldInput:
    inner_fold: str
    x: np.ndarray
    y: np.ndarray
    weights: Mapping[int, np.ndarray]
    validation_days: tuple[RawLinearValidationDay, ...]

    def __post_init__(self) -> None:
        x, y = np.asarray(self.x), np.asarray(self.y)
        weights = {
            int(key): value if isinstance(value, np.ndarray) else np.asarray(value)
            for key, value in self.weights.items()
        }
        if not self.inner_fold or x.ndim != 2 or y.shape != (x.shape[0],) or not weights:
            raise ContractError("raw-linear fold fit arrays do not align")
        if any(H not in HALF_LIVES or value.shape != y.shape for H, value in weights.items()):
            raise ContractError("raw-linear fold weight arrays do not align")
        if not self.validation_days:
            raise ContractError("raw-linear selection fold has no validation days")
        object.__setattr__(self, "weights", FrozenMapping(weights))
        object.__setattr__(self, "validation_days", tuple(self.validation_days))


@dataclass(frozen=True)
class RawLinearContextInput:
    context_id: str
    kind: str
    outer_fold: str | None
    folds: tuple[RawLinearFoldInput, ...]

    def __post_init__(self) -> None:
        folds = tuple(self.folds)
        if not self.context_id or self.kind not in {"outer_oof", "full_development"} or not folds:
            raise ContractError("raw-linear selection context is invalid")
        if self.kind == "outer_oof" and not self.outer_fold:
            raise ContractError("outer OOF raw-linear context requires an outer fold")
        if self.kind == "full_development" and self.outer_fold is not None:
            raise ContractError("full-development raw-linear context must be independent of outer folds")
        if len({fold.inner_fold for fold in folds}) != len(folds):
            raise ContractError("raw-linear context inner folds must be unique")
        axes = {tuple(int(H) for H in fold.weights) for fold in folds}
        if len(axes) != 1:
            raise ContractError("raw-linear context H inventory differs by inner fold")
        object.__setattr__(self, "folds", folds)


def _array_order(values: np.ndarray) -> str:
    return "F" if values.flags.f_contiguous and not values.flags.c_contiguous else "C"


def _array_identity(values: np.ndarray) -> tuple[str, str]:
    """Hash logical array bytes in bounded chunks without ``tobytes()``."""

    array = np.asarray(values)
    order = _array_order(array)
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(repr(tuple(int(item) for item in array.shape)).encode("ascii"))
    digest.update(order.encode("ascii"))
    iterator = np.nditer(
        array,
        flags=["external_loop", "buffered", "zerosize_ok"],
        op_flags=["readonly"],
        order=order,
        buffersize=1_048_576,
    )
    for chunk in iterator:
        digest.update(memoryview(np.asarray(chunk)).cast("B"))
    return digest.hexdigest(), order


class _HashingWriter:
    def __init__(self, handle) -> None:
        self.handle = handle
        self.digest = hashlib.sha256()

    def write(self, value: bytes) -> int:
        self.digest.update(value)
        return self.handle.write(value)

    def __getattr__(self, name: str):
        return getattr(self.handle, name)


@dataclass(frozen=True)
class ReadOnlyArrayRef:
    path: Path
    sha256: str
    file_sha256: str
    dtype: str
    shape: tuple[int, ...]
    order: str

    def load(self) -> np.ndarray:
        values = np.load(self.path, mmap_mode="r", allow_pickle=False)
        if (
            values.dtype.str != self.dtype or values.shape != self.shape
            or _array_order(values) != self.order or values.flags.writeable
        ):
            raise ContractError(f"shared raw-linear array identity differs: {self.path}")
        return values


def store_read_only_array(root: Path, values: np.ndarray) -> ReadOnlyArrayRef:
    """Content-address an array; identical storage is reused only bit-for-bit."""

    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    source_path = (
        Path(str(values.filename)).resolve()
        if isinstance(values, np.memmap) and getattr(values, "filename", None)
        else None
    )
    array = np.asarray(values)
    if array.dtype.hasobject:
        raise ContractError("shared raw-linear arrays cannot contain Python objects")
    digest, order = _array_identity(array)
    if (
        source_path is not None
        and source_path.suffix == ".npy"
        and source_path.is_file()
        and not values.flags.writeable
    ):
        return ReadOnlyArrayRef(
            source_path, digest, sha256_file(source_path), array.dtype.str,
            tuple(int(item) for item in array.shape), order,
        )
    path = root / f"{digest}.npy"
    file_digest: str | None = None
    if not path.is_file():
        temporary = root / f".{digest}.{os.getpid()}.tmp"
        try:
            with temporary.open("wb") as handle:
                hashing_handle = _HashingWriter(handle)
                np.save(hashing_handle, array, allow_pickle=False)
                handle.flush()
                os.fsync(handle.fileno())
                file_digest = hashing_handle.digest.hexdigest()
            try:
                os.replace(temporary, path)
            except FileExistsError:  # pragma: no cover - concurrent integration preparation.
                temporary.unlink(missing_ok=True)
        finally:
            temporary.unlink(missing_ok=True)
    stored = np.load(path, mmap_mode="r", allow_pickle=False)
    try:
        if (
            stored.dtype != array.dtype or stored.shape != array.shape
            or _array_order(stored) != order or stored.flags.writeable
        ):
            raise ContractError("content-addressed raw-linear array differs")
    finally:
        mapped_file = getattr(stored, "_mmap", None)
        if mapped_file is not None:
            mapped_file.close()
    return ReadOnlyArrayRef(
        path.resolve(), digest, file_digest or sha256_file(path), array.dtype.str,
        tuple(int(item) for item in array.shape), order,
    )


@dataclass(frozen=True)
class StoredRawLinearValidationDay:
    value: str
    features: ReadOnlyArrayRef
    raw_return: ReadOnlyArrayRef
    evaluation_mask: ReadOnlyArrayRef
    data_valid: bool


@dataclass(frozen=True)
class StoredCoordinatePrecompute:
    lambda_max: float
    total_weight: float
    row_count: int
    feature_count: int
    x_mean: ReadOnlyArrayRef
    y_mean: float
    gram: ReadOnlyArrayRef
    rhs: ReadOnlyArrayRef
    y_quadratic: float

    def load(self) -> CoordinateDescentPrecompute:
        statistics = WeightedSufficientStatistics(
            total_weight=float(self.total_weight),
            row_count=int(self.row_count),
            feature_count=int(self.feature_count),
            x_mean=self.x_mean.load(),
            y_mean=float(self.y_mean),
            gram=self.gram.load(),
            rhs=self.rhs.load(),
            y_quadratic=float(self.y_quadratic),
        )
        return CoordinateDescentPrecompute(
            lambda_max=float(self.lambda_max), statistics=statistics,
        )


@contextmanager
def _statistics_file_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if os.name == "nt":  # pragma: no cover - production runtime is Linux.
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
        if os.name == "nt":  # pragma: no cover
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _array_ref_record(value: ReadOnlyArrayRef) -> dict[str, Any]:
    return {
        "path": str(value.path), "sha256": value.sha256,
        "file_sha256": value.file_sha256, "dtype": value.dtype,
        "shape": list(value.shape), "order": value.order,
    }


def _array_ref_from_record(value: Mapping[str, Any]) -> ReadOnlyArrayRef:
    return ReadOnlyArrayRef(
        Path(str(value["path"])), str(value["sha256"]),
        str(value["file_sha256"]), str(value["dtype"]),
        tuple(int(item) for item in value["shape"]), str(value["order"]),
    )


@dataclass(frozen=True)
class LazyStoredCoordinatePrecompute:
    """On-demand, lock-protected statistics shared by every fold/H path."""

    x: ReadOnlyArrayRef
    y: ReadOnlyArrayRef
    weight: ReadOnlyArrayRef
    array_root: Path
    l1_ratio: float

    @property
    def statistics_key(self) -> str:
        digest = hashlib.sha256()
        for value in (self.x.sha256, self.y.sha256, self.weight.sha256):
            digest.update(value.encode("ascii"))
        return digest.hexdigest()

    @property
    def manifest_path(self) -> Path:
        return self.array_root / "sufficient-statistics" / f"{self.statistics_key}.json"

    def load(self) -> CoordinateDescentPrecompute:
        manifest = self.manifest_path
        with _statistics_file_lock(manifest.with_suffix(".lock")):
            if not manifest.is_file():
                with threadpool_limits(limits=1):
                    statistics = prepare_weighted_sufficient_statistics(
                        self.x.load(), self.y.load(), self.weight.load(),
                    )
                root = manifest.parent
                stored = StoredCoordinatePrecompute(
                    lambda_max=weighted_lambda_max_from_statistics(statistics),
                    total_weight=statistics.total_weight,
                    row_count=statistics.row_count,
                    feature_count=statistics.feature_count,
                    x_mean=store_read_only_array(root, statistics.x_mean),
                    y_mean=statistics.y_mean,
                    gram=store_read_only_array(root, statistics.gram),
                    rhs=store_read_only_array(root, statistics.rhs),
                    y_quadratic=statistics.y_quadratic,
                )
                record = {
                    "schema_version": "intraday_ml_weighted_sufficient_statistics_v1",
                    "statistics_key": self.statistics_key,
                    "lambda_max_l1_ratio_1": stored.lambda_max,
                    "total_weight": stored.total_weight,
                    "row_count": stored.row_count,
                    "feature_count": stored.feature_count,
                    "x_mean": _array_ref_record(stored.x_mean),
                    "y_mean": stored.y_mean,
                    "gram": _array_ref_record(stored.gram),
                    "rhs": _array_ref_record(stored.rhs),
                    "y_quadratic": stored.y_quadratic,
                }
                temporary = manifest.with_name(f".{manifest.name}.{os.getpid()}.tmp")
                temporary.write_text(
                    json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n",
                    encoding="utf-8",
                )
                with temporary.open("r+b") as handle:
                    os.fsync(handle.fileno())
                os.replace(temporary, manifest)
            record = json.loads(manifest.read_text(encoding="utf-8"))
        if (
            record.get("schema_version") != "intraday_ml_weighted_sufficient_statistics_v1"
            or record.get("statistics_key") != self.statistics_key
        ):
            raise ContractError("lazy sufficient-statistics manifest identity differs")
        stored = StoredCoordinatePrecompute(
            lambda_max=float(record["lambda_max_l1_ratio_1"]),
            total_weight=float(record["total_weight"]),
            row_count=int(record["row_count"]),
            feature_count=int(record["feature_count"]),
            x_mean=_array_ref_from_record(record["x_mean"]),
            y_mean=float(record["y_mean"]),
            gram=_array_ref_from_record(record["gram"]),
            rhs=_array_ref_from_record(record["rhs"]),
            y_quadratic=float(record["y_quadratic"]),
        )
        prepared = stored.load()
        return CoordinateDescentPrecompute(
            prepared.lambda_max / self.l1_ratio, prepared.statistics,
        )


@dataclass(frozen=True)
class RawLinearTaskPayload:
    task: TaskSpec
    candidates: tuple[RawLinearCandidateSpec, ...]
    x: ReadOnlyArrayRef
    y: ReadOnlyArrayRef
    weight: ReadOnlyArrayRef
    validation_days: tuple[StoredRawLinearValidationDay, ...]
    precomputed: StoredCoordinatePrecompute | LazyStoredCoordinatePrecompute | None
    l1_ratio: float | None
    mode: str
    array_root: Path

    def __post_init__(self) -> None:
        candidates = tuple(self.candidates)
        if (
            self.mode not in {"selection", "refit"} or not candidates
            or any(item.family != self.task.family or item.half_life != self.task.H for item in candidates)
        ):
            raise ContractError("raw-linear path payload differs from task identity")
        if self.task.family == "raw_elastic_net" and self.l1_ratio not in ELASTIC_L1_RATIOS:
            raise ContractError("raw-linear Elastic Net task l1_ratio is invalid")
        if self.task.family != "raw_elastic_net" and self.l1_ratio is not None:
            raise ContractError("non-Elastic raw-linear task cannot carry l1_ratio")
        if self.precomputed is None:
            raise ContractError("raw-linear task has no weighted sufficient statistics")
        object.__setattr__(self, "candidates", candidates)
        object.__setattr__(self, "validation_days", tuple(self.validation_days))

    @property
    def path_is_strong_to_weak(self) -> bool:
        key = "normalized_lambda" if self.task.family == "raw_ridge" else "lambda_max_fraction"
        values = tuple(float(item.hyperparameters[key]) for item in self.candidates)
        return values == tuple(sorted(values, reverse=True))


@dataclass(frozen=True, eq=False)
class RawLinearCandidateEvaluation:
    candidate_id: str
    fit: LinearFit
    daily_rankic: tuple[float, ...]

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, RawLinearCandidateEvaluation):
            return NotImplemented
        left, right = self.fit, other.fit
        return (
            self.candidate_id == other.candidate_id
            and self.daily_rankic == other.daily_rankic
            and left.family == right.family
            and np.array_equal(left.coefficient, right.coefficient)
            and left.intercept == right.intercept
            and left.normalized_lambda == right.normalized_lambda
            and left.raw_alpha == right.raw_alpha
            and left.converged == right.converged
            and left.iterations == right.iterations
            and left.dual_gap == right.dual_gap
            and left.residual == right.residual
            and left.nonzero_count == right.nonzero_count
            and left.diagnostic_only == right.diagnostic_only
        )


@dataclass(frozen=True)
class RawLinearTaskFailure:
    candidate_ids: tuple[str, ...]
    error_type: str
    error: str


@dataclass(frozen=True)
class RawLinearTaskOutput:
    task_id: str
    evaluations: tuple[RawLinearCandidateEvaluation, ...] = ()
    failures: tuple[RawLinearTaskFailure, ...] = ()
    diagnostic_failure: bool = False


@dataclass(frozen=True)
class RawLinearTaskPlan:
    graph: TaskGraph
    payloads: Mapping[str, RawLinearTaskPayload]
    candidates: tuple[RawLinearCandidateSpec, ...]
    context_ids: tuple[str, ...]
    mode: str
    array_root: Path
    design_reuse_record: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        payloads = dict(self.payloads)
        if set(payloads) != set(self.graph.task_ids) or self.mode not in {"selection", "refit"}:
            raise ContractError("raw-linear plan payload inventory differs")
        object.__setattr__(self, "payloads", FrozenMapping(payloads))
        object.__setattr__(self, "candidates", tuple(self.candidates))
        object.__setattr__(self, "context_ids", tuple(self.context_ids))
        object.__setattr__(self, "design_reuse_record", FrozenMapping(dict(self.design_reuse_record)))

    def inventory_record(self) -> dict[str, Any]:
        record = self.graph.inventory_record()
        context_units = {context_id: 0 for context_id in self.context_ids}
        for task in self.graph.tasks:
            context_units[str(task.selection_context["context_id"])] += 1
        return {
            **record, "mode": self.mode, "context_units": context_units,
            "design_reuse": dict(self.design_reuse_record),
        }


def validate_full_candidate_axes(
    candidates: Sequence[RawLinearCandidateSpec], half_lives: Sequence[int],
) -> None:
    candidate_tuple = tuple(candidates)
    if len({item.candidate_id for item in candidate_tuple}) != len(candidate_tuple):
        raise ContractError("raw-linear candidate IDs must be unique")
    for H in half_lives:
        ridge = tuple(
            float(item.hyperparameters["normalized_lambda"])
            for item in candidate_tuple if item.family == "raw_ridge" and item.half_life == H
        )
        lasso = tuple(
            float(item.hyperparameters["lambda_max_fraction"])
            for item in candidate_tuple if item.family == "raw_lasso" and item.half_life == H
        )
        elastic = {
            ratio: tuple(
                float(item.hyperparameters["lambda_max_fraction"])
                for item in candidate_tuple
                if item.family == "raw_elastic_net" and item.half_life == H
                and float(item.hyperparameters["l1_ratio"]) == ratio
            ) for ratio in ELASTIC_L1_RATIOS
        }
        if set(ridge) != set(RIDGE_LAMBDAS) or len(ridge) != len(RIDGE_LAMBDAS):
            raise ContractError(f"raw Ridge H={H} path differs from the frozen complete grid")
        expected_lasso = LASSO_FRACTIONS[1:]
        if set(lasso) != set(expected_lasso) or len(lasso) != len(expected_lasso):
            raise ContractError(f"raw Lasso H={H} path differs from the frozen complete grid")
        if any(set(values) != set(ELASTIC_FRACTIONS) or len(values) != len(ELASTIC_FRACTIONS) for values in elastic.values()):
            raise ContractError(f"raw Elastic Net H={H} path differs from the frozen complete grid")


def _candidate_failure(candidate_id: str, exc: Exception) -> RawLinearTaskFailure:
    return RawLinearTaskFailure((candidate_id,), type(exc).__name__, str(exc))


def _fit_path(payload: RawLinearTaskPayload) -> tuple[dict[str, LinearFit], list[RawLinearTaskFailure], bool]:
    x, y, weight = payload.x.load(), payload.y.load(), payload.weight.load()
    family = payload.task.family
    candidates = payload.candidates
    failures: list[RawLinearTaskFailure] = []
    if family == "raw_ridge":
        precomputed = payload.precomputed.load()
        stats = precomputed.statistics
        requested = tuple(float(item.hyperparameters["normalized_lambda"]) for item in candidates)
        try:
            path = fit_weighted_ridge_path_from_statistics(
                stats, normalized_lambdas=requested,
            )
            return {item.candidate_id: fit for item, fit in zip(candidates, path, strict=True)}, failures, False
        except ContractError:
            # A path-level sufficient-statistic failure may still be lambda-local.
            fits: dict[str, LinearFit] = {}
            for item in candidates:
                try:
                    fits[item.candidate_id] = fit_weighted_ridge_from_statistics(
                        stats,
                        normalized_lambda=float(item.hyperparameters["normalized_lambda"]),
                    )
                except ContractError as exc:  # candidate failure is evidence, not task loss.
                    failures.append(_candidate_failure(item.candidate_id, exc))
            return fits, failures, False

    precomputed = payload.precomputed.load() if payload.precomputed is not None else None
    if family == "raw_lasso":
        fractions = (1.0, *(float(item.hyperparameters["lambda_max_fraction"]) for item in candidates))
        try:
            result = fit_coordinate_descent_path_candidates(
                x, y, weight, family="raw_lasso", fractions=fractions,
                precomputed=precomputed,
            )
        except ContractError as exc:
            return {}, [RawLinearTaskFailure(
                tuple(item.candidate_id for item in candidates), type(exc).__name__, str(exc),
            )], True
        diagnostic = next((item for item in result.failures if item.fraction == 1.0), None)
        if diagnostic is not None:
            return {}, [RawLinearTaskFailure(
                tuple(item.candidate_id for item in candidates), "ContractError", diagnostic.error,
            )], True
        lookup = {float(item.hyperparameters["lambda_max_fraction"]): item for item in candidates}
        fits = {lookup[fraction].candidate_id: fit for fraction, fit in result.fits if fraction in lookup}
        failures.extend(
            RawLinearTaskFailure((lookup[item.fraction].candidate_id,), "ContractError", item.error)
            for item in result.failures if item.fraction in lookup
        )
        return fits, failures, False

    fractions = tuple(float(item.hyperparameters["lambda_max_fraction"]) for item in candidates)
    try:
        result = fit_coordinate_descent_path_candidates(
            x, y, weight, family="raw_elastic_net", fractions=fractions,
            l1_ratio=float(payload.l1_ratio), precomputed=precomputed,
        )
    except ContractError as exc:
        return {}, [RawLinearTaskFailure(
            tuple(item.candidate_id for item in candidates), type(exc).__name__, str(exc),
        )], False
    lookup = {float(item.hyperparameters["lambda_max_fraction"]): item for item in candidates}
    fits = {lookup[fraction].candidate_id: fit for fraction, fit in result.fits}
    failures.extend(
        RawLinearTaskFailure((lookup[item.fraction].candidate_id,), "ContractError", item.error)
        for item in result.failures
    )
    return fits, failures, False


def _evaluate_candidates(
    ordered_fits: Sequence[tuple[str, LinearFit]],
    validation_days: Sequence[StoredRawLinearValidationDay],
) -> tuple[RawLinearCandidateEvaluation, ...]:
    if not ordered_fits:
        return ()
    coefficient = np.column_stack([fit.coefficient for _, fit in ordered_fits])
    intercept = np.asarray([fit.intercept for _, fit in ordered_fits], dtype=np.float64)
    values: list[list[float]] = [[] for _ in ordered_fits]
    for day in validation_days:
        if not day.data_valid:
            continue
        features = day.features.load()
        raw_return = day.raw_return.load()
        mask = day.evaluation_mask.load()
        scores = features[mask] @ coefficient + intercept[None, :]
        observed = raw_return[mask]
        for column, target_values in enumerate(values):
            target_values.append(daily_rankic(scores[:, column], observed))
    return tuple(
        RawLinearCandidateEvaluation(candidate_id, fit, tuple(values[index]))
        for index, (candidate_id, fit) in enumerate(ordered_fits)
    )


def execute_raw_linear_task(payload: RawLinearTaskPayload) -> RawLinearTaskOutput:
    """Run exactly one complete path with every numerical library limited to one thread."""

    with threadpool_limits(limits=1):
        fits, failures, diagnostic_failure = _fit_path(payload)
        failed_ids = {candidate_id for failure in failures for candidate_id in failure.candidate_ids}
        evaluations: list[RawLinearCandidateEvaluation] = []
        if payload.mode == "selection" and not diagnostic_failure:
            ordered_fits = tuple(
                (candidate.candidate_id, fits[candidate.candidate_id])
                for candidate in payload.candidates
                if candidate.candidate_id not in failed_ids and candidate.candidate_id in fits
            )
            try:
                evaluations.extend(_evaluate_candidates(ordered_fits, payload.validation_days))
            except Exception as exc:
                failures.extend(
                    _candidate_failure(candidate_id, exc) for candidate_id, _ in ordered_fits
                )
        elif payload.mode == "refit" and not diagnostic_failure:
            evaluations.extend(
                RawLinearCandidateEvaluation(candidate.candidate_id, fits[candidate.candidate_id], ())
                for candidate in payload.candidates
                if candidate.candidate_id in fits and candidate.candidate_id not in failed_ids
            )
        return RawLinearTaskOutput(
            task_id=payload.task.task_id, evaluations=tuple(evaluations),
            failures=tuple(failures), diagnostic_failure=diagnostic_failure,
        )
