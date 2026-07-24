#!/usr/bin/env python3
"""Freeze PLAN kernel scales from training-period pairing components only.

This entry point never opens Doris and never reads a return, label, target, or
IC column.  It consumes the scale-free component parquet files emitted by the
formal day engine, filters the fixed training split, and writes the frozen
parameter overlay plus an auditable Markdown/plot report.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from typing import Sequence

import numpy as np
import pandas as pd
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SRC = ALGOBENCH_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_pairing import (  # noqa: E402
    PAIR_CANDIDATE_SCHEMA_VERSION,
    read_pair_candidate_store,
    read_pair_candidates,
)
from algobench.formal_artifact_commit import resolve_artifact_components  # noqa: E402
from algobench.formal_calibration_sufficient import (  # noqa: E402
    CALIBRATION_BASE_COLUMNS,
    CALIBRATION_DERIVED_COLUMNS,
    REAL_COLUMNS,
    REQUIRED_COLUMNS,
    TRAIN_END,
    TRAIN_START,
    CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
    CalibrationSelectionState as _PreparationAccumulator,
    merge_structural_local_best,
    set_calibration_schema,
    update_calibration_selection,
    read_calibration_sufficient,
)
from algobench.formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION  # noqa: E402
from algobench.formal_derived_fragments import CALIBRATION_KIND  # noqa: E402
from algobench.formal_evaluation_specs import (  # noqa: E402
    FactorWindowSpec,
    load_formal_evaluation_specs,
)
from algobench.formal_parameter_semantics import (  # noqa: E402
    reject_forbidden_calibration_columns,
    validate_resolved_active_parameters,
)
from algobench.formal_preregister_loader import (  # noqa: E402
    load_preregister_document,
    select_study_registry,
)
from algobench.paths import (  # noqa: E402
    DEFAULT_FORMAL_EVALUATION_CONFIG,
    DEFAULT_OUTPUT_ROOT,
    formal_calibration_pair_sufficient_root,
    formal_derived_day_bucket_window_root,
)


DEFAULT_SEED = 20260716
PAIR_CANDIDATE_BATCH_SIZE = 250_000
CALIBRATION_DIAGNOSTIC_ROWS = 100_000
FROZEN_SCHEMA_VERSION = "formal_kernel_params_v2"
PARAMETER_MANIFEST_SCHEMA_VERSION = "formal_parameter_manifest_v1"
FROZEN_PARAMS_VERSION = "params_set01_frozen"
FROZEN_PARAMETER_SET_IDS = (
    "params_set01",
    "params_set02",
    "params_set03c",
    "params_set04b",
    "params_set05",
    "params_set06",
    "params_set07",
    "params_set08",
    "params_set09",
    "params_set10",
    "params_set11",
    "params_set12",
    "params_set13",
    "params_set14",
    "params_set15",
    "params_set16",
    "params_set17",
    "params_set18",
    "params_set19",
    "params_set20",
    "params_set21",
    "params_set22",
    "params_set23",
    "params_set24",
    "params_set25",
    "params_set26",
    "params_set27",
    "params_set28",
    "params_set29",
    "params_set30",
    "params_set31",
    "params_set32",
    "params_set33",
    "params_set34",
    "params_set35",
    "params_set36",
    "params_set37",
    "params_set38",
    "params_set40",
    "params_set41",
    "params_set42",
    "params_set43",
    "params_set43_formal_v2",
    "params_set44",
    "params_set45",
    "params_set46",
    "params_set47",
    "params_set50",
    "params_set51",
    "params_set52",
    "params_set53",
    "params_set54",
    "params_set55",
    "params_set56",
    "params_set57",
    "params_set58",
    "params_set58_pairing",
    "params_set58_simple",
)
STABLE_PLATEAU_QUANTILES = tuple(round(value / 100, 2) for value in range(10, 91, 5))
STABLE_PLATEAU_FRACTION = 0.95
HALF_SATURATION_LOG2 = math.log(2.0)


@dataclass(frozen=True)
class StructuralScaleResult:
    scale: float
    x_star: float | None
    source_level: str
    n_events: int
    n_stock_days: int
    n_distinct_dates: int
    separation: float | None = None
    quantiles: tuple[float, ...] = STABLE_PLATEAU_QUANTILES
    plateau_fraction: float = STABLE_PLATEAU_FRACTION
    fallback_default_not_calibrated: bool = False


def half_saturation_scale(x_star: float) -> float:
    value = float(x_star)
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError("half-saturation point must be finite and positive")
    return value / HALF_SATURATION_LOG2


def stable_plateau_half_saturation(
    real: pd.Series,
    placebo: pd.Series,
    *,
    separation_kind: str,
    fallback_default: float | None = None,
) -> StructuralScaleResult:
    """Select the smallest positive point on the fixed 95% plateau."""

    if separation_kind not in {"cdf", "survival"}:
        raise ValueError("separation_kind must be cdf or survival")
    real_values = _positive_finite_values(real)
    placebo_values = _positive_finite_values(placebo)
    if real_values.size == 0 or placebo_values.size == 0:
        if fallback_default is None:
            raise ValueError("stable plateau calibration requires positive distributions")
        return _default_structural_scale(fallback_default)
    candidates = np.unique(
        np.quantile(real_values, np.asarray(STABLE_PLATEAU_QUANTILES, dtype="float64"))
    )
    candidates = candidates[np.isfinite(candidates) & (candidates > 0.0)]
    separations: list[float] = []
    for cutoff in candidates:
        if separation_kind == "cdf":
            value = float(
                np.mean(real_values <= cutoff) - np.mean(placebo_values <= cutoff)
            )
        else:
            value = float(
                np.mean(real_values >= cutoff) - np.mean(placebo_values >= cutoff)
            )
        separations.append(max(value, 0.0))
    selected, maximum = _smallest_contiguous_plateau_cutoff(
        candidates, separations
    )
    return StructuralScaleResult(
        scale=half_saturation_scale(selected),
        x_star=selected,
        source_level="market_placebo",
        n_events=int(real_values.size),
        n_stock_days=0,
        n_distinct_dates=0,
        separation=maximum,
    )


def robust_stock_day_half_saturation(
    observations: pd.DataFrame,
    *,
    value_column: str,
    fallback_default: float | None = None,
) -> StructuralScaleResult:
    required = {"date", "code", value_column}
    missing = sorted(required.difference(observations.columns))
    if missing:
        raise KeyError(f"structural observations are missing columns: {missing}")
    frame = observations.loc[:, ["date", "code", value_column]].copy()
    frame[value_column] = pd.to_numeric(frame[value_column], errors="coerce")
    frame = frame.loc[
        frame[value_column].notna()
        & np.isfinite(frame[value_column])
        & frame[value_column].gt(0.0)
    ]
    if frame.empty:
        if fallback_default is None:
            raise ValueError("structural calibration has no positive observations")
        return _default_structural_scale(fallback_default)
    stock_day = frame.groupby(["date", "code"], sort=True)[value_column].median()
    x_star = float(stock_day.median())
    return StructuralScaleResult(
        scale=half_saturation_scale(x_star),
        x_star=x_star,
        source_level="market_stock_day_robust_center",
        n_events=int(len(frame)),
        n_stock_days=int(len(stock_day)),
        n_distinct_dates=int(frame["date"].astype(str).nunique()),
    )


def _default_structural_scale(value: float) -> StructuralScaleResult:
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError("registered structural default must be finite and positive")
    return StructuralScaleResult(
        scale=number,
        x_star=None,
        source_level="registered_default",
        n_events=0,
        n_stock_days=0,
        n_distinct_dates=0,
        fallback_default_not_calibrated=True,
    )


def _positive_finite_values(values: pd.Series) -> np.ndarray:
    numeric = pd.to_numeric(values, errors="coerce").to_numpy(dtype="float64")
    return numeric[np.isfinite(numeric) & (numeric > 0.0)]


def _smallest_contiguous_plateau_cutoff(
    candidates: Sequence[float], separations: Sequence[float]
) -> tuple[float, float]:
    if len(candidates) == 0 or len(candidates) != len(separations):
        raise ValueError("stable plateau candidates and separations are invalid")
    values = np.asarray(separations, dtype="float64")
    maximum = float(np.max(values))
    threshold = maximum * STABLE_PLATEAU_FRACTION
    maximizer = int(np.argmax(values))
    start = maximizer
    while start > 0 and values[start - 1] + 1e-15 >= threshold:
        start -= 1
    selected = float(candidates[start])
    if not math.isfinite(selected) or selected <= 0.0:
        raise ValueError("stable plateau did not produce a positive cutoff")
    return selected, maximum


@dataclass(frozen=True)
class CalibrationResult:
    training_rows: int
    dropped_nontraining_rows: int
    real_pair_rows: int
    scale_short_seconds: float
    scale_mid_seconds: float
    scale_long_seconds: float
    scale_short_events: float
    scale_mid_events: float
    scale_long_events: float
    theta_qty: float
    theta_qty_fallback_default_not_calibrated: bool
    quantity_separation: float
    quantity_cutoff: float
    theta_price: float
    theta_bbo_ticks: float
    seed: int
    candidate_hash: str


@dataclass(frozen=True)
class _PreparedCalibration:
    training_rows: int
    real_pairs: pd.DataFrame
    permuted_abs_log_qty: pd.Series
    candidate_hash: str
    dropped_nontraining_rows: int


@dataclass
class _ExternalPreparation:
    accumulated: _PreparationAccumulator
    connection: sqlite3.Connection
    real_pair_rows: int


def calibrate_from_candidates(
    candidates: pd.DataFrame,
    *,
    seed: int = DEFAULT_SEED,
) -> CalibrationResult:
    """Estimate frozen scales without reading any outcome information."""

    prepared = _prepare_candidates(candidates, seed=seed)
    return _calibration_result_from_prepared(prepared, seed=seed)


def calibrate_from_candidate_root(
    root: str | Path,
    *,
    seed: int = DEFAULT_SEED,
    window_spec: FactorWindowSpec | None = None,
) -> CalibrationResult:
    """Estimate frozen scales while retaining at most one source file at a time."""

    _validate_candidate_root_window(root, window_spec)
    sufficient = _prepare_sufficient_root(
        root, seed=seed, window_spec=window_spec
    )
    if sufficient is not None:
        return _calibration_result_from_prepared(sufficient, seed=seed)

    with TemporaryDirectory(prefix="algobench-calibration-") as directory:
        external = _prepare_candidate_root_external(
            root,
            seed=seed,
            database_path=Path(directory) / "calibration.sqlite3",
        )
        try:
            return _calibration_result_from_external(external, seed=seed)
        finally:
            external.connection.close()


def _calibration_result_from_prepared(
    prepared: _PreparedCalibration,
    *,
    seed: int,
) -> CalibrationResult:
    real = prepared.real_pairs
    wall = pd.to_numeric(real["abs_delta_t_seconds"], errors="coerce").dropna()
    events = pd.to_numeric(real["abs_delta_event_count"], errors="coerce").dropna()
    if wall.empty or events.empty:
        raise ValueError("training candidates have no finite time distances")
    short_wall, mid_wall, long_wall = _three_quantiles(wall)
    short_events, mid_events, long_events = _three_quantiles(events)

    real_qty = pd.to_numeric(
        real["abs_log_qty_ratio_cancelled"], errors="coerce"
    ).dropna()
    permuted_qty = prepared.permuted_abs_log_qty.dropna()
    theta_qty, separation, cutoff, theta_qty_fallback = _quantity_separation_scale(
        real_qty, permuted_qty
    )
    price_distance = pd.to_numeric(
        real["price_distance_spread_units"], errors="coerce"
    ).dropna()
    spread = pd.to_numeric(real["cancel_spread_ticks_pre"], errors="coerce")
    spread = spread.loc[spread.gt(0)].dropna()
    theta_price = _positive_median(price_distance, fallback=1.0)
    theta_bbo = max(_positive_median(spread, fallback=1.0), 1.0)
    return CalibrationResult(
        training_rows=prepared.training_rows,
        dropped_nontraining_rows=prepared.dropped_nontraining_rows,
        real_pair_rows=int(len(real)),
        scale_short_seconds=short_wall,
        scale_mid_seconds=mid_wall,
        scale_long_seconds=long_wall,
        scale_short_events=short_events,
        scale_mid_events=mid_events,
        scale_long_events=long_events,
        theta_qty=theta_qty,
        theta_qty_fallback_default_not_calibrated=theta_qty_fallback,
        quantity_separation=separation,
        quantity_cutoff=cutoff,
        theta_price=theta_price,
        theta_bbo_ticks=theta_bbo,
        seed=int(seed),
        candidate_hash=prepared.candidate_hash,
    )


def write_calibration_outputs(
    candidates: pd.DataFrame,
    *,
    yaml_path: str | Path,
    report_path: str | Path,
    plot_path: str | Path,
    seed: int = DEFAULT_SEED,
    window_spec: FactorWindowSpec | None = None,
) -> CalibrationResult:
    """Atomically write the frozen overlay, report, and distribution plot."""

    prepared = _prepare_candidates(candidates, seed=seed)
    result = _calibration_result_from_prepared(prepared, seed=seed)
    _write_calibration_artifacts(
        prepared,
        result,
        yaml_path=Path(yaml_path),
        report_path=Path(report_path),
        plot_path=Path(plot_path),
        window_spec=window_spec,
    )
    return result


def write_calibration_outputs_from_root(
    root: str | Path,
    *,
    yaml_path: str | Path,
    report_path: str | Path,
    plot_path: str | Path,
    seed: int = DEFAULT_SEED,
    window_spec: FactorWindowSpec | None = None,
) -> CalibrationResult:
    """Stream candidate files and atomically write all calibration artifacts."""

    _validate_candidate_root_window(root, window_spec)
    sufficient = _prepare_sufficient_root(
        root, seed=seed, window_spec=window_spec
    )
    if sufficient is not None:
        result = _calibration_result_from_prepared(sufficient, seed=seed)
        _write_calibration_artifacts(
            sufficient,
            result,
            yaml_path=Path(yaml_path),
            report_path=Path(report_path),
            plot_path=Path(plot_path),
            window_spec=window_spec,
        )
        return result

    with TemporaryDirectory(prefix="algobench-calibration-") as directory:
        external = _prepare_candidate_root_external(
            root,
            seed=seed,
            database_path=Path(directory) / "calibration.sqlite3",
        )
        try:
            result = _calibration_result_from_external(external, seed=seed)
            prepared = _external_diagnostic_sample(external)
            _write_calibration_artifacts(
                prepared,
                result,
                yaml_path=Path(yaml_path),
                report_path=Path(report_path),
                plot_path=Path(plot_path),
                window_spec=window_spec,
            )
            return result
        finally:
            external.connection.close()


def _write_calibration_artifacts(
    prepared: _PreparedCalibration,
    result: CalibrationResult,
    *,
    yaml_path: Path,
    report_path: Path,
    plot_path: Path,
    window_spec: FactorWindowSpec | None = None,
) -> None:
    yaml_target = Path(yaml_path)
    report_target = Path(report_path)
    plot_target = Path(plot_path)
    _write_distribution_plot(prepared, result, plot_target)
    _atomic_write_text(
        yaml_target,
        yaml.safe_dump(
            _frozen_document(result, window_spec=window_spec),
            allow_unicode=True,
            sort_keys=False,
        ),
    )
    _atomic_write_text(
        report_target,
        _markdown_report(prepared, result, plot_target, report_target),
    )


def load_candidate_root(root: str | Path) -> pd.DataFrame:
    """Load every persisted component parquet below one output root.

    Kept for callers that explicitly need a DataFrame; production calibration
    uses :func:`calibrate_from_candidate_root` instead.
    """

    source = Path(root)
    sufficient = _prepare_sufficient_root(source, seed=DEFAULT_SEED)
    if sufficient is not None:
        return sufficient.real_pairs.copy()
    paths = _pair_component_paths(source)
    if not paths:
        raise FileNotFoundError(f"no pair candidate artifacts below {source}")
    frames: list[pd.DataFrame] = []
    for path in paths:
        frames.append(read_pair_candidates(path))
    return pd.concat(frames, ignore_index=True)


def _validate_candidate_root_window(
    root: str | Path,
    window_spec: FactorWindowSpec | None,
) -> None:
    """Fail closed when an explicitly windowed calibration crosses artifacts."""

    if window_spec is None:
        return
    source = Path(root).expanduser().resolve()
    if source.name != window_spec.output_token:
        raise ValueError(
            "candidate root window token mismatch: "
            f"expected {window_spec.output_token!r}, found {source.name!r}"
        )
    manifest_paths: list[Path] = []
    supported_schemas = {
        PAIR_CANDIDATE_SCHEMA_VERSION,
        CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
        DAY_BUCKET_SCHEMA_VERSION,
    }
    for manifest_path in sorted(source.rglob("manifest.json")):
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        if payload.get("artifact_schema_version") in supported_schemas:
            manifest_paths.append(manifest_path)
    if not manifest_paths:
        raise ValueError(
            "windowed calibration requires committed input artifact metadata below "
            f"{source}"
        )
    expected = {
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
        "return_labels_read": False,
    }
    for manifest_path in manifest_paths:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError(f"calibration input metadata is missing: {manifest_path}")
        mismatches = {
            key: (value, metadata.get(key))
            for key, value in expected.items()
            if metadata.get(key) != value
        }
        if mismatches:
            raise ValueError(
                f"calibration input window identity mismatch at {manifest_path}: "
                f"{mismatches}"
            )


def _validate_candidate_source_date_coverage(
    root: str | Path,
    *,
    window_spec: FactorWindowSpec,
) -> None:
    source = Path(root).expanduser().resolve()
    expected_dates = tuple(
        day.date().isoformat()
        for day in pd.date_range(TRAIN_START, TRAIN_END, freq="D")
    )
    observed_dates: set[str] = set()
    for manifest_path in sorted(source.rglob("manifest.json")):
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        if payload.get("artifact_schema_version") not in {
            PAIR_CANDIDATE_SCHEMA_VERSION,
            CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
            DAY_BUCKET_SCHEMA_VERSION,
        }:
            continue
        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError(
                f"candidate source metadata is missing: {manifest_path}"
            )
        day = str(metadata.get("date", "")).strip()
        if day:
            observed_dates.add(day)
    if tuple(sorted(observed_dates)) != expected_dates:
        raise ValueError(
            "candidate source calibration date coverage mismatch: "
            f"expected {expected_dates}, found {tuple(sorted(observed_dates))}"
        )


def _prepare_sufficient_root(
    root: str | Path,
    *,
    seed: int,
    window_spec: FactorWindowSpec | None = None,
) -> _PreparedCalibration | None:
    source = Path(root)
    manifests: list[Path] = []
    day_bucket_entries: list[tuple[Path, str, str]] = []
    direct = source if source.name == "manifest.json" else source / "manifest.json"
    candidates = [direct] if direct.exists() else sorted(source.rglob("manifest.json"))
    for manifest in candidates:
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if payload.get("artifact_schema_version") == CALIBRATION_SUFFICIENT_SCHEMA_VERSION:
            manifests.append(manifest)
        elif payload.get("artifact_schema_version") == DAY_BUCKET_SCHEMA_VERSION:
            metadata = payload.get("metadata")
            entries = metadata.get("entries") if isinstance(metadata, dict) else None
            calibration_entries = (
                entries.get(CALIBRATION_KIND)
                if isinstance(entries, dict)
                else None
            )
            day = str(metadata.get("date", "")) if isinstance(metadata, dict) else ""
            if isinstance(calibration_entries, dict):
                day_bucket_entries.extend(
                    (manifest, day, str(code).zfill(6))
                    for code in sorted(calibration_entries)
                )
    if not manifests and not day_bucket_entries:
        return None
    rows: list[pd.DataFrame] = []
    hashes: list[str] = []
    training_rows = 0
    dropped_rows = 0
    for manifest in manifests:
        result, _ = read_calibration_sufficient(
            manifest, window_spec=window_spec
        )
        frame = result.rows.to_pandas()
        missing = sorted(set(REAL_COLUMNS) - set(frame.columns))
        if missing:
            raise KeyError(
                f"calibration sufficient rows are missing columns: {missing}"
            )
        rows.append(frame.loc[:, REAL_COLUMNS])
        hashes.append(result.candidate_hash)
        training_rows += result.training_rows_after_qty
        dropped_rows += result.dropped_nontraining_rows
    for manifest, day, code in day_bucket_entries:
        metadata = json.loads(manifest.read_text(encoding="utf-8"))["metadata"]
        token = str(metadata["factor_window_token"])
        parts = manifest.resolve().parts
        bucket_index = max(
            index
            for index, part in enumerate(parts)
            if part == "derived_day_buckets"
        )
        output_root = Path(*parts[:bucket_index])
        logical_root = formal_calibration_pair_sufficient_root(
            output_root,
            code,
            day,
            window_token=token,
        )
        result, _ = read_calibration_sufficient(
            logical_root, window_spec=window_spec
        )
        frame = result.rows.to_pandas()
        missing = sorted(set(REAL_COLUMNS) - set(frame.columns))
        if missing:
            raise KeyError(
                f"calibration sufficient rows are missing columns: {missing}"
            )
        rows.append(frame.loc[:, REAL_COLUMNS])
        hashes.append(result.candidate_hash)
        training_rows += result.training_rows_after_qty
        dropped_rows += result.dropped_nontraining_rows
    real = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=REAL_COLUMNS)
    real = real.sort_values(
        ["date", "code", "side", "cancel_order_id", "cancel_seq"],
        kind="mergesort",
    ).reset_index(drop=True)
    if real.empty:
        raise ValueError("training candidates contain no structural local pairs")
    rng = np.random.default_rng(int(seed))
    permuted = pd.Series(index=real.index, dtype="float64")
    for _, indices in real.groupby(["date", "code", "side"], sort=True).groups.items():
        positions = np.asarray(list(indices), dtype="int64")
        values = real.loc[
            positions, "replacement_submit_qty"
        ].to_numpy(dtype="float64")
        permuted_values = values[rng.permutation(len(values))]
        cancelled = real.loc[positions, "cancel_event_qty"].to_numpy(dtype="float64")
        permuted.loc[positions] = np.abs(
            np.log((permuted_values + 1e-12) / (cancelled + 1e-12))
        )
    candidate_hash = (
        hashes[0]
        if len(hashes) == 1
        else "calibration_sufficient_set_v1:"
        + hashlib.sha256("\n".join(hashes).encode("utf-8")).hexdigest()
    )
    return _PreparedCalibration(
        training_rows=training_rows,
        real_pairs=real,
        permuted_abs_log_qty=permuted.astype("float64"),
        candidate_hash=candidate_hash,
        dropped_nontraining_rows=dropped_rows,
    )


def _prepare_candidates(candidates: pd.DataFrame, *, seed: int) -> _PreparedCalibration:
    accumulated = _new_accumulator()
    _prepare_one_file(candidates, accumulators=accumulated)
    return _finalize_prepared(accumulated, seed=seed)


def _prepare_candidate_root_external(
    root: str | Path,
    *,
    seed: int,
    database_path: Path,
) -> _ExternalPreparation:
    """Spool exact structural pairs to SQLite instead of retaining them in RAM."""

    source = Path(root)
    paths = _pair_component_paths(source)
    if not paths:
        raise FileNotFoundError(f"no pair candidate artifacts below {source}")
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA journal_mode=OFF")
    connection.execute("PRAGMA synchronous=OFF")
    connection.execute("PRAGMA temp_store=FILE")
    connection.execute(
        """
        CREATE TABLE real_pairs (
            pair_id INTEGER PRIMARY KEY,
            date TEXT NOT NULL,
            code TEXT NOT NULL,
            side TEXT NOT NULL,
            cancel_order_id INTEGER NOT NULL,
            cancel_seq INTEGER NOT NULL,
            cancel_event_qty REAL,
            replacement_submit_qty REAL,
            abs_delta_t_seconds REAL,
            abs_delta_event_count REAL,
            abs_log_qty_ratio_cancelled REAL,
            price_distance_spread_units REAL,
            cancel_spread_ticks_pre REAL,
            cancel_ts TEXT,
            permuted_abs_log_qty REAL
        )
        """
    )
    accumulated = _new_accumulator()
    real_pair_rows = 0
    try:
        for file_number, path in enumerate(paths, start=1):
            try:
                store = read_pair_candidate_store(path)
            except ValueError as exc:
                raise ValueError(
                    f"pair candidate columns mismatch for {path}: {exc}"
                ) from exc
            try:
                _set_accumulator_schema(accumulated, store.schema_version)
                if store.date and store.code:
                    _assert_partition_identity(store.date, store.code, path)
                file_best: pd.DataFrame | None = None
                for batch in store.iter_record_batches(
                    columns=(
                        *CALIBRATION_BASE_COLUMNS,
                        *CALIBRATION_DERIVED_COLUMNS,
                    ),
                    batch_size=PAIR_CANDIDATE_BATCH_SIZE,
                ):
                    frame = batch.to_pandas()
                    _assert_file_identity(frame, path)
                    batch_best = _prepare_one_file(
                        frame,
                        accumulators=accumulated,
                        append_real=False,
                    )
                    file_best = _merge_structural_local_best(
                        file_best,
                        batch_best,
                    )
                if file_best is not None and not file_best.empty:
                    selected = file_best.loc[:, REAL_COLUMNS]
                    connection.executemany(
                        """
                        INSERT INTO real_pairs (
                            date, code, side, cancel_order_id, cancel_seq,
                            cancel_event_qty, replacement_submit_qty,
                            abs_delta_t_seconds, abs_delta_event_count,
                            abs_log_qty_ratio_cancelled,
                            price_distance_spread_units,
                            cancel_spread_ticks_pre, cancel_ts
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            (
                                str(row.date),
                                str(row.code).zfill(6),
                                str(row.side),
                                int(row.cancel_order_id),
                                int(row.cancel_seq),
                                _sqlite_float(row.cancel_event_qty),
                                _sqlite_float(row.replacement_submit_qty),
                                _sqlite_float(row.abs_delta_t_seconds),
                                _sqlite_float(row.abs_delta_event_count),
                                _sqlite_float(row.abs_log_qty_ratio_cancelled),
                                _sqlite_float(row.price_distance_spread_units),
                                _sqlite_float(row.cancel_spread_ticks_pre),
                                (
                                    None
                                    if pd.isna(row.cancel_ts)
                                    else pd.Timestamp(row.cancel_ts).isoformat()
                                ),
                            )
                            for row in selected.itertuples(index=False)
                        ),
                    )
                    real_pair_rows += int(len(selected))
            finally:
                store.close(remove_owned_staging=False)
            if file_number % 200 == 0:
                print(
                    "progress "
                    f"files={file_number}/{len(paths)} "
                    f"real_rows={real_pair_rows} "
                    f"rss_gib={_vmrss_gib():.3f}",
                    file=sys.stderr,
                )
        _validate_preparation_counts(accumulated, real_pair_rows=real_pair_rows)
        _populate_permuted_quantities(connection, seed=seed)
        connection.execute(
            """
            CREATE TABLE quantity_values (
                value REAL NOT NULL,
                kind INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO quantity_values(value, kind)
            SELECT abs_log_qty_ratio_cancelled, 0
            FROM real_pairs
            WHERE abs_log_qty_ratio_cancelled IS NOT NULL
            """
        )
        connection.execute(
            """
            INSERT INTO quantity_values(value, kind)
            SELECT permuted_abs_log_qty, 1
            FROM real_pairs
            WHERE permuted_abs_log_qty IS NOT NULL
            """
        )
        connection.execute(
            "CREATE INDEX idx_quantity_values_value ON quantity_values(value)"
        )
        for column in (
            "abs_delta_t_seconds",
            "abs_delta_event_count",
            "price_distance_spread_units",
            "cancel_spread_ticks_pre",
        ):
            connection.execute(
                f"CREATE INDEX idx_real_{column} ON real_pairs({column})"
            )
        connection.commit()
        return _ExternalPreparation(
            accumulated=accumulated,
            connection=connection,
            real_pair_rows=real_pair_rows,
        )
    except BaseException:
        connection.close()
        raise


def _sqlite_float(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _validate_preparation_counts(
    accumulated: _PreparationAccumulator,
    *,
    real_pair_rows: int,
) -> None:
    if accumulated.training_rows_before_qty == 0:
        raise ValueError("candidate table has no rows in the fixed training period")
    if accumulated.training_rows_after_qty == 0:
        raise ValueError("training candidates have no positive pair quantities")
    if real_pair_rows == 0:
        raise ValueError("training candidates contain no structural local pairs")


def _populate_permuted_quantities(
    connection: sqlite3.Connection,
    *,
    seed: int,
) -> None:
    rng = np.random.default_rng(int(seed))
    groups = connection.execute(
        """
        SELECT DISTINCT date, code, side
        FROM real_pairs
        ORDER BY date, code, side
        """
    ).fetchall()
    for date, code, side in groups:
        rows = connection.execute(
            """
            SELECT pair_id, replacement_submit_qty, cancel_event_qty
            FROM real_pairs
            WHERE date = ? AND code = ? AND side = ?
            ORDER BY cancel_order_id, cancel_seq
            """,
            (date, code, side),
        ).fetchall()
        replacement = np.asarray(
            [float(row[1]) for row in rows],
            dtype="float64",
        )
        cancelled = np.asarray(
            [float(row[2]) for row in rows],
            dtype="float64",
        )
        permuted = replacement[rng.permutation(len(replacement))]
        values = np.abs(
            np.log((permuted + 1e-12) / (cancelled + 1e-12))
        )
        connection.executemany(
            """
            UPDATE real_pairs
            SET permuted_abs_log_qty = ?
            WHERE pair_id = ?
            """,
            (
                (float(value), int(row[0]))
                for value, row in zip(values, rows, strict=True)
            ),
        )


def _calibration_result_from_external(
    external: _ExternalPreparation,
    *,
    seed: int,
) -> CalibrationResult:
    connection = external.connection
    wall = tuple(
        max(
            _sqlite_quantile(
                connection,
                table="real_pairs",
                column="abs_delta_t_seconds",
                quantile=level,
            ),
            1e-9,
        )
        for level in (0.25, 0.5, 0.75)
    )
    events = tuple(
        max(
            _sqlite_quantile(
                connection,
                table="real_pairs",
                column="abs_delta_event_count",
                quantile=level,
            ),
            1e-9,
        )
        for level in (0.25, 0.5, 0.75)
    )
    theta_qty, separation, cutoff, theta_qty_fallback = _sqlite_quantity_separation_scale(
        connection
    )
    theta_price = _sqlite_positive_median(
        connection,
        table="real_pairs",
        column="price_distance_spread_units",
        fallback=1.0,
    )
    theta_bbo = max(
        _sqlite_positive_median(
            connection,
            table="real_pairs",
            column="cancel_spread_ticks_pre",
            fallback=1.0,
        ),
        1.0,
    )
    accumulated = external.accumulated
    return CalibrationResult(
        training_rows=accumulated.training_rows_after_qty,
        dropped_nontraining_rows=accumulated.dropped_nontraining_rows,
        real_pair_rows=external.real_pair_rows,
        scale_short_seconds=wall[0],
        scale_mid_seconds=wall[1],
        scale_long_seconds=wall[2],
        scale_short_events=events[0],
        scale_mid_events=events[1],
        scale_long_events=events[2],
        theta_qty=theta_qty,
        theta_qty_fallback_default_not_calibrated=theta_qty_fallback,
        quantity_separation=separation,
        quantity_cutoff=cutoff,
        theta_price=theta_price,
        theta_bbo_ticks=theta_bbo,
        seed=int(seed),
        candidate_hash=_accumulator_candidate_hash(accumulated),
    )


def _sqlite_quantile(
    connection: sqlite3.Connection,
    *,
    table: str,
    column: str,
    quantile: float,
    where: str = "",
    parameters: tuple[object, ...] = (),
) -> float:
    allowed = {
        ("real_pairs", "abs_delta_t_seconds"),
        ("real_pairs", "abs_delta_event_count"),
        ("real_pairs", "price_distance_spread_units"),
        ("real_pairs", "cancel_spread_ticks_pre"),
        ("quantity_values", "value"),
    }
    if (table, column) not in allowed:
        raise ValueError("unsupported external calibration quantile column")
    condition = f"{column} IS NOT NULL"
    if where:
        condition = f"{condition} AND ({where})"
    count = int(
        connection.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {condition}",
            parameters,
        ).fetchone()[0]
    )
    if count == 0:
        raise ValueError("training candidates have no finite calibration values")
    position = (count - 1) * float(quantile)
    lower = int(math.floor(position))
    upper = int(math.ceil(position))

    def value_at(offset: int) -> float:
        row = connection.execute(
            f"""
            SELECT {column}
            FROM {table}
            WHERE {condition}
            ORDER BY {column}
            LIMIT 1 OFFSET ?
            """,
            (*parameters, offset),
        ).fetchone()
        return float(row[0])

    low_value = value_at(lower)
    if lower == upper:
        return low_value
    high_value = value_at(upper)
    return low_value + (high_value - low_value) * (position - lower)


def _sqlite_positive_median(
    connection: sqlite3.Connection,
    *,
    table: str,
    column: str,
    fallback: float,
    where: str = "",
    parameters: tuple[object, ...] = (),
) -> float:
    positive_where = f"{column} > 0"
    if where:
        positive_where = f"({where}) AND {positive_where}"
    count = int(
        connection.execute(
            f"""
            SELECT COUNT(*)
            FROM {table}
            WHERE {column} IS NOT NULL AND {positive_where}
            """,
            parameters,
        ).fetchone()[0]
    )
    if count == 0:
        return float(fallback)
    return max(
        _sqlite_quantile(
            connection,
            table=table,
            column=column,
            quantile=0.5,
            where=positive_where,
            parameters=parameters,
        ),
        1e-6,
    )


def _sqlite_quantity_separation_scale(
    connection: sqlite3.Connection,
) -> tuple[float, float, float, bool]:
    real_count = int(
        connection.execute(
            "SELECT COUNT(*) FROM quantity_values WHERE kind = 0 AND value > 0"
        ).fetchone()[0]
    )
    permuted_count = int(
        connection.execute(
            "SELECT COUNT(*) FROM quantity_values WHERE kind = 1 AND value > 0"
        ).fetchone()[0]
    )
    if real_count == 0 or permuted_count == 0:
        return 1.0, 0.0, HALF_SATURATION_LOG2, True
    thresholds = sorted(
        {
            _sqlite_quantile(
                connection,
                table="quantity_values",
                column="value",
                quantile=float(level),
                where="kind = 0 AND value > 0",
            )
            for level in STABLE_PLATEAU_QUANTILES
        }
    )
    separations: list[float] = []
    for threshold in thresholds:
        cutoff = max(float(threshold), 1e-6)
        real_below = int(
            connection.execute(
                """
                SELECT COUNT(*)
                FROM quantity_values
                WHERE kind = 0 AND value > 0 AND value <= ?
                """,
                (cutoff,),
            ).fetchone()[0]
        )
        permuted_below = int(
            connection.execute(
                """
                SELECT COUNT(*)
                FROM quantity_values
                WHERE kind = 1 AND value > 0 AND value <= ?
                """,
                (cutoff,),
            ).fetchone()[0]
        )
        separations.append(
            max(real_below / real_count - permuted_below / permuted_count, 0.0)
        )
    best_cutoff, best_separation = _smallest_contiguous_plateau_cutoff(
        thresholds, separations
    )
    theta = max(half_saturation_scale(best_cutoff), 1e-6)
    return theta, best_separation, best_cutoff, False


def _accumulator_candidate_hash(
    accumulated: _PreparationAccumulator,
) -> str:
    return accumulated.candidate_hash


def _external_diagnostic_sample(
    external: _ExternalPreparation,
) -> _PreparedCalibration:
    columns = ", ".join((*REAL_COLUMNS, "permuted_abs_log_qty"))
    sample = pd.read_sql_query(
        f"""
        SELECT {columns}
        FROM real_pairs
        ORDER BY date, code, side, cancel_order_id, cancel_seq
        LIMIT ?
        """,
        external.connection,
        params=(CALIBRATION_DIAGNOSTIC_ROWS,),
    )
    if not sample.empty:
        sample["cancel_ts"] = pd.to_datetime(
            sample["cancel_ts"],
            errors="coerce",
        )
    permuted = sample.pop("permuted_abs_log_qty").astype("float64")
    accumulated = external.accumulated
    return _PreparedCalibration(
        training_rows=accumulated.training_rows_after_qty,
        real_pairs=sample.loc[:, REAL_COLUMNS],
        permuted_abs_log_qty=permuted,
        candidate_hash=_accumulator_candidate_hash(accumulated),
        dropped_nontraining_rows=accumulated.dropped_nontraining_rows,
    )


def _new_accumulator() -> _PreparationAccumulator:
    return _PreparationAccumulator.create()


def _prepare_one_file(
    candidates: pd.DataFrame,
    *,
    accumulators: _PreparationAccumulator,
    append_real: bool = True,
) -> pd.DataFrame:
    local_best = update_calibration_selection(candidates, accumulators)
    real = local_best.loc[:, REAL_COLUMNS]
    if append_real and not real.empty:
        assert accumulators.real_parts is not None
        accumulators.real_parts.append(real)
    if append_real:
        return real
    return local_best.loc[
        :,
        [
            *REAL_COLUMNS,
            "replacement_submit_seq",
            "replacement_order_id",
        ],
    ]


def _set_accumulator_schema(
    accumulated: _PreparationAccumulator,
    schema_version: str,
) -> None:
    set_calibration_schema(accumulated, schema_version)


def _merge_structural_local_best(
    current: pd.DataFrame | None,
    batch: pd.DataFrame,
) -> pd.DataFrame:
    return merge_structural_local_best(current, batch)


def _finalize_prepared(
    accumulated: _PreparationAccumulator,
    *,
    seed: int,
) -> _PreparedCalibration:
    if accumulated.training_rows_before_qty == 0:
        raise ValueError("candidate table has no rows in the fixed training period")
    if accumulated.training_rows_after_qty == 0:
        raise ValueError("training candidates have no positive pair quantities")
    if not accumulated.real_parts:
        raise ValueError("training candidates contain no structural local pairs")
    real = pd.concat(accumulated.real_parts, ignore_index=True)
    real = real.sort_values(
        ["date", "code", "side", "cancel_order_id", "cancel_seq"],
        kind="mergesort",
    ).reset_index(drop=True)
    if real.empty:
        raise ValueError("training candidates contain no structural local pairs")

    rng = np.random.default_rng(int(seed))
    permuted = pd.Series(index=real.index, dtype="float64")
    for _, indices in real.groupby(["date", "code", "side"], sort=True).groups.items():
        positions = np.asarray(list(indices), dtype="int64")
        values = real.loc[positions, "replacement_submit_qty"].to_numpy(dtype="float64")
        permuted_values = values[rng.permutation(len(values))]
        cancelled = real.loc[positions, "cancel_event_qty"].to_numpy(dtype="float64")
        permuted.loc[positions] = np.abs(
            np.log((permuted_values + 1e-12) / (cancelled + 1e-12))
        )
    return _PreparedCalibration(
        training_rows=accumulated.training_rows_after_qty,
        real_pairs=real,
        permuted_abs_log_qty=permuted.astype("float64"),
        candidate_hash=_accumulator_candidate_hash(accumulated),
        dropped_nontraining_rows=accumulated.dropped_nontraining_rows,
    )


def _assert_file_identity(frame: pd.DataFrame, path: Path) -> None:
    if frame.empty:
        return
    expected_date = _partition_value(path, "date")
    expected_code = _partition_value(path, "code")
    dates = frame["date"].astype(str).unique().tolist()
    codes = frame["code"].astype(str).unique().tolist()
    if (
        expected_date is None
        or expected_code is None
        or dates != [expected_date]
        or codes != [expected_code]
    ):
        raise ValueError(
            "candidate file identity does not match partition path: "
            f"path={path} dates={dates} codes={codes}"
        )


def _assert_partition_identity(date: str, code: str, path: Path) -> None:
    expected_date = _partition_value(path, "date")
    expected_code = _partition_value(path, "code")
    if (
        expected_date is None
        or expected_code is None
        or str(date) != expected_date
        or str(code).zfill(6) != expected_code
    ):
        raise ValueError(
            "candidate file identity does not match partition path: "
            f"path={path} dates={[date]} codes={[code]}"
        )


def _partition_value(path: Path, key: str) -> str | None:
    prefix = f"{key}="
    for parent in path.parents:
        if parent.name.startswith(prefix):
            return parent.name.removeprefix(prefix)
    return None


def _pair_component_paths(source: Path) -> list[Path]:
    committed: list[Path] = []
    artifact_roots: set[Path] = set()
    for manifest_path in sorted(source.rglob("manifest.json")):
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if payload.get("artifact_schema_version") != PAIR_CANDIDATE_SCHEMA_VERSION:
            continue
        artifact_root = manifest_path.parent.resolve()
        component = resolve_artifact_components(
            artifact_root,
            expected_artifact_schema=PAIR_CANDIDATE_SCHEMA_VERSION,
        ).get("components")
        if component is None:
            raise ValueError(f"pair artifact has no components: {artifact_root}")
        artifact_roots.add(artifact_root)
        committed.append(component)
    legacy = [
        path
        for path in sorted(source.rglob("components.parquet"))
        if path.parent.resolve() not in artifact_roots
        and not any(root in path.resolve().parents for root in artifact_roots)
    ]
    return sorted({*committed, *legacy})


def _vmrss_gib() -> float:
    status = Path("/proc/self/status")
    if not status.is_file():
        return math.nan
    for line in status.read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            return float(line.split()[1]) / (1024.0 * 1024.0)
    return math.nan


def _three_quantiles(values: pd.Series) -> tuple[float, float, float]:
    quantiles = values.astype("float64").quantile([0.25, 0.5, 0.75])
    return tuple(max(float(quantiles.loc[level]), 1e-9) for level in (0.25, 0.5, 0.75))


def _quantity_separation_scale(
    real: pd.Series, permuted: pd.Series
) -> tuple[float, float, float, bool]:
    if real.empty or permuted.empty:
        raise ValueError("quantity calibration requires real and permuted distributions")
    result = stable_plateau_half_saturation(
        real,
        permuted,
        separation_kind="cdf",
        fallback_default=1.0,
    )
    if result.x_star is None:
        return result.scale, 0.0, result.scale * HALF_SATURATION_LOG2, True
    assert result.separation is not None
    return result.scale, result.separation, result.x_star, False


def _positive_median(values: pd.Series, *, fallback: float) -> float:
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    positive = numeric.loc[numeric.gt(0)]
    if positive.empty:
        return float(fallback)
    return max(float(positive.median()), 1e-6)


def _frozen_document(
    result: CalibrationResult,
    *,
    window_spec: FactorWindowSpec | None = None,
) -> dict[str, object]:
    common = {
        "theta_wall_seconds": result.scale_mid_seconds,
        "theta_events": result.scale_mid_events,
        "theta_qty": result.theta_qty,
        "theta_price": result.theta_price,
        "theta_bbo_ticks": result.theta_bbo_ticks,
        "theta_marketability_ticks": result.theta_bbo_ticks,
        "p": 1.0,
        "w_t": 1.0,
        "w_q": 1.0,
        "w_p": 1.0,
        "c_price": result.theta_price,
        "c_depth_consumption": 1.0,
        "c_quantity_reduction": 1.0,
        "c_queue_improvement": 1.0,
        "c_level_span": 1.0,
        "theta_incident_strength": 1.0,
        "theta_chain_length": 1.0,
        "c_marketability_gain": 1.0,
        "c_state_response_ratio": 1.0,
        "c_z": 1.0,
        "group_max_orders": 6,
        "same_level_theta_ticks": 1.0,
    }
    calibration_metadata = {
        "train_start": TRAIN_START,
        "train_end": TRAIN_END,
        "source": "scale_free_pair_candidate_components",
        "return_labels_read": False,
        "seed": result.seed,
        "candidate_hash": result.candidate_hash,
        "scale_short_seconds": result.scale_short_seconds,
        "scale_mid_seconds": result.scale_mid_seconds,
        "scale_long_seconds": result.scale_long_seconds,
        "scale_short_events": result.scale_short_events,
        "scale_mid_events": result.scale_mid_events,
        "scale_long_events": result.scale_long_events,
        "frozen_scale": "mid",
        "stable_plateau_quantiles": list(STABLE_PLATEAU_QUANTILES),
        "stable_plateau_fraction": STABLE_PLATEAU_FRACTION,
        "parameter_provenance": {
            "theta_wall_seconds": "data_calibrated_mid_quantile",
            "theta_events": "data_calibrated_mid_quantile",
            "theta_qty": (
                "registered_default_not_calibrated"
                if result.theta_qty_fallback_default_not_calibrated
                else "data_calibrated_stable_plateau"
            ),
            "theta_price": "data_calibrated_positive_median",
            "theta_bbo_ticks": "data_calibrated_positive_median_floor_one",
            "theta_marketability_ticks": "equal_theta_bbo_ticks",
            "c_price": "data_calibrated_positive_median",
            "c_depth_consumption": "registered_default_not_calibrated",
            "c_quantity_reduction": "registered_default_not_calibrated",
            "c_queue_improvement": "registered_default_not_calibrated",
            "c_level_span": "registered_default_not_calibrated",
            "theta_incident_strength": "registered_default_not_calibrated",
            "theta_chain_length": "registered_default_not_calibrated",
            "c_marketability_gain": "registered_default_not_calibrated",
            "c_state_response_ratio": "registered_default_not_calibrated",
            "c_z": "fixed_one",
        },
        "fallback_default_not_calibrated": [
            *(
                ["theta_qty"]
                if result.theta_qty_fallback_default_not_calibrated
                else []
            ),
            "c_depth_consumption",
            "c_quantity_reduction",
            "c_queue_improvement",
            "c_level_span",
            "theta_incident_strength",
            "theta_chain_length",
            "c_marketability_gain",
            "c_state_response_ratio",
        ],
    }
    if window_spec is not None:
        calibration_metadata.update(
            {
                "factor_window_id": window_spec.window_id,
                "factor_window_token": window_spec.output_token,
                "factor_window_spec_hash": window_spec.spec_hash,
            }
        )
    return {
        "schema_version": FROZEN_SCHEMA_VERSION,
        "params_version": FROZEN_PARAMS_VERSION,
        "calibration": calibration_metadata,
        "parameter_sets": {params_id: dict(common) for params_id in FROZEN_PARAMETER_SET_IDS},
    }


def _write_distribution_plot(
    prepared: _PreparedCalibration,
    result: CalibrationResult,
    path: Path,
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    path.parent.mkdir(parents=True, exist_ok=True)
    figure, axes = plt.subplots(1, 3, figsize=(14, 4))
    real = prepared.real_pairs
    axes[0].hist(real["abs_delta_t_seconds"], bins=30, color="#3b82f6", alpha=0.8)
    for value, label in (
        (result.scale_short_seconds, "short"),
        (result.scale_mid_seconds, "mid"),
        (result.scale_long_seconds, "long"),
    ):
        axes[0].axvline(value, linestyle="--", label=label)
    axes[0].set_title("|Δt| structural pairs")
    axes[0].set_xlabel("seconds")
    axes[0].legend()
    axes[1].hist(
        real["abs_log_qty_ratio_cancelled"], bins=30, alpha=0.65, label="observed"
    )
    axes[1].hist(
        prepared.permuted_abs_log_qty, bins=30, alpha=0.55, label="time-permuted"
    )
    axes[1].axvline(result.quantity_cutoff, linestyle="--", color="black")
    axes[1].set_title("|log quantity ratio|")
    axes[1].legend()
    axes[2].hist(real["price_distance_spread_units"].dropna(), bins=30, color="#10b981")
    axes[2].axvline(result.theta_price, linestyle="--", color="black", label="theta_p")
    axes[2].set_title("price distance / max(tick, spread)")
    axes[2].legend()
    figure.tight_layout()
    temporary = path.with_name(f".{path.stem}.tmp{path.suffix}")
    figure.savefig(temporary, dpi=160)
    plt.close(figure)
    temporary.replace(path)


def _markdown_report(
    prepared: _PreparedCalibration,
    result: CalibrationResult,
    plot_path: Path,
    report_path: Path,
) -> str:
    try:
        plot_link = plot_path.relative_to(report_path.parent).as_posix()
    except ValueError:
        plot_link = f"calibration/{plot_path.name}"
    real = prepared.real_pairs.copy()
    real["minute"] = pd.to_datetime(real["cancel_ts"]).dt.strftime("%H:%M")
    real["spread_bucket"] = pd.cut(
        real["cancel_spread_ticks_pre"],
        bins=[-math.inf, 1, 2, math.inf],
        labels=["<=1", "(1,2]", ">2"],
    ).astype(str)
    conditions = (
        real.groupby(["code", "minute", "spread_bucket"], observed=True)[
            "abs_delta_t_seconds"
        ]
        .agg(["count", "median"])
        .reset_index()
        .head(20)
    )
    condition_lines = ["| code | minute | spread bucket | n | median |", "| --- | --- | --- | ---: | ---: |"]
    condition_lines.extend(
        f"| {row.code} | {row.minute} | {row.spread_bucket} | {int(row.count)} | {float(row.median):.6g} |"
        for row in conditions.itertuples(index=False)
    )
    diagnostic_note = (
        "- Distribution plots and the condition table use a bounded "
        f"{len(real):,}-row diagnostic sample; every frozen statistic is "
        "computed exactly from the SQLite external table."
        if len(real) < result.real_pair_rows
        else "- Distribution diagnostics cover every structural local pair."
    )
    return "\n".join(
        [
            diagnostic_note,
            "",
            "# params_set01_frozen 订单流核尺度定标报告",
            "",
            f"- 固定训练期：{TRAIN_START} ~ {TRAIN_END}",
            "- 数据边界：只读 formal pairing 的尺度无关候选分量；未读取任何收益标签、target 或 IC。",
            f"- 训练候选边：{result.training_rows:,}；结构性 local pair：{result.real_pair_rows:,}；训练期外剔除：{result.dropped_nontraining_rows:,}。",
            f"- 候选内容哈希：`{result.candidate_hash}`；置换 seed：`{result.seed}`。",
            "",
            f"![定标分布]({plot_link})",
            "",
            "## 冻结数值",
            "",
            "| parameter | short | mid (本批冻结) | long |",
            "| --- | ---: | ---: | ---: |",
            f"| wall seconds | {result.scale_short_seconds:.8g} | {result.scale_mid_seconds:.8g} | {result.scale_long_seconds:.8g} |",
            f"| event count | {result.scale_short_events:.8g} | {result.scale_mid_events:.8g} | {result.scale_long_events:.8g} |",
            "",
            f"- `theta_q={result.theta_qty:.8g}`：真实对 vs 时点置换对最大 CDF 分离度 `{result.quantity_separation:.8g}`，分离 cutoff `{result.quantity_cutoff:.8g}` 对应 `K_q=0.5`。",
            f"- `theta_p={result.theta_price:.8g}`：按 `|Δprice ticks| / max(1, spread_pre ticks)` 的正值中位结构冻结。",
            f"- `theta_bbo={result.theta_bbo_ticks:.8g}` ticks：按撤单动作前 spread 的正值中位结构冻结，下限 1 tick。",
            "",
            "## 条件时间分布抽样（code × 撤单分钟 × pre-spread 桶）",
            "",
            *condition_lines,
            "",
            "## 审计结论",
            "",
            "本脚本只冻结 `scale_mid`；short/long 仅写入审计元数据，未注册为本批正式列。所有参数来自订单流结构，未进行任何收益择优。",
            "",
        ]
    )


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def freeze_window_parameter_directory(
    parameter_root: str | Path,
    *,
    window_spec: FactorWindowSpec,
    preregister_path: str | Path,
    result: CalibrationResult,
    revision: str | None = None,
) -> Path:
    """Validate, hash, manifest, and make one window's parameters read-only."""

    root = Path(parameter_root).expanduser().resolve()
    yaml_path = root / "params_frozen.yaml"
    report_path = root / "PARAMETER_CALIBRATION.md"
    plot_path = root / "parameter_distributions.png"
    for path in (yaml_path, report_path, plot_path):
        if not path.is_file() or path.stat().st_size <= 0:
            raise FileNotFoundError(path)
    document = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("frozen parameter document must be a mapping")
    calibration = document.get("calibration")
    expected = {
        "train_start": TRAIN_START,
        "train_end": TRAIN_END,
        "return_labels_read": False,
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
    }
    if not isinstance(calibration, dict) or any(
        calibration.get(key) != value for key, value in expected.items()
    ):
        raise ValueError("frozen parameter dates/window identity are invalid")
    parameter_sets = document.get("parameter_sets")
    if not isinstance(parameter_sets, dict):
        raise ValueError("frozen parameter_sets must be a mapping")
    selection = select_study_registry(
        load_preregister_document(preregister_path)
    )
    active_parameter_set_ids = selection.active_parameter_set_ids
    missing_parameter_sets = sorted(
        set(active_parameter_set_ids).difference(parameter_sets)
    )
    if missing_parameter_sets:
        raise ValueError(
            "frozen calibration is missing active parameter sets: "
            + ", ".join(missing_parameter_sets)
        )
    parameter_sets = {
        parameter_set_id: parameter_sets[parameter_set_id]
        for parameter_set_id in active_parameter_set_ids
    }
    document["parameter_sets"] = parameter_sets
    _atomic_write_text(
        yaml_path,
        yaml.safe_dump(
            document,
            allow_unicode=True,
            sort_keys=False,
        ),
    )
    validate_resolved_active_parameters(
        selection, resolved_parameter_sets=parameter_sets
    )
    forbidden_legacy = {
        "theta_time", "theta_other", "c_x", "c_group", "c_depth",
        "c_queue", "c_levels",
    }
    for parameter_set_id in active_parameter_set_ids:
        values = parameter_sets[parameter_set_id]
        disabled = sorted(forbidden_legacy.intersection(values))
        if disabled:
            raise ValueError(
                f"active parameter set {parameter_set_id} contains disabled fields: "
                f"{disabled}"
            )
    reject_forbidden_calibration_columns(
        REAL_COLUMNS,
        forbidden_patterns=("return", "label", "target", "future"),
    )
    if any(
        str(column).casefold() == "ic"
        or str(column).casefold().startswith("ic_")
        or str(column).casefold().endswith("_ic")
        for column in REAL_COLUMNS
    ):
        raise ValueError("calibration schema contains a forbidden IC field")
    files = {
        path.name: {
            "sha256": _sha256_file(path),
            "bytes": int(path.stat().st_size),
        }
        for path in (yaml_path, report_path, plot_path)
    }
    manifest = {
        "schema_version": PARAMETER_MANIFEST_SCHEMA_VERSION,
        "status": "complete",
        "return_labels_read": False,
        "calibration_dates": [TRAIN_START, TRAIN_END],
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
        "revision": str(revision or ""),
        "candidate_hash": result.candidate_hash,
        "active_parameter_set_count": len(active_parameter_set_ids),
        "active_parameter_set_ids": list(active_parameter_set_ids),
        "excluded_record_ids": list(selection.excluded_record_ids),
        "files": files,
    }
    manifest["manifest_payload_hash"] = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    manifest_path = root / "PARAMETER_MANIFEST.json"
    _atomic_write_text(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    )
    for path in (yaml_path, report_path, plot_path, manifest_path):
        path.chmod(0o444)
    root.chmod(0o555)
    return manifest_path


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--candidate-root",
        default=None,
        help=(
            "read-only candidate source; with --window-id it must be the "
            "matching committed window root"
        ),
    )
    parser.add_argument(
        "--yaml-output",
        default=None,
    )
    parser.add_argument(
        "--report-output",
        default=None,
    )
    parser.add_argument(
        "--plot-output",
        default=None,
    )
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
    )
    parser.add_argument("--window-id", default=None)
    parser.add_argument(
        "--registry",
        type=Path,
        default=REPO_ROOT / "PLAN" / "factor_preregister_2026q2_logic.yaml",
    )
    parser.add_argument("--revision", default=None)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args(argv)
    try:
        window_spec = None
        if args.window_id is not None:
            free_paths = {
                "yaml-output": args.yaml_output,
                "report-output": args.report_output,
                "plot-output": args.plot_output,
            }
            supplied = sorted(key for key, value in free_paths.items() if value)
            if supplied:
                raise ValueError(
                    "--window-id cannot be combined with free artifact paths: "
                    + ", ".join(f"--{value}" for value in supplied)
                )
            specs = load_formal_evaluation_specs(args.evaluation_config)
            try:
                window_spec = specs.factor_windows[str(args.window_id)]
            except KeyError as exc:
                raise ValueError(f"unknown --window-id: {args.window_id!r}") from exc
            calibration_root = (
                Path(args.output_root)
                / "calibration"
                / window_spec.window_id
                / "parameters"
            )
            candidate_root = (
                Path(args.candidate_root).expanduser().resolve()
                if args.candidate_root is not None
                else formal_derived_day_bucket_window_root(
                    args.output_root,
                    window_token=window_spec.output_token,
                )
            )
            if args.candidate_root is not None:
                _validate_candidate_root_window(candidate_root, window_spec)
                _validate_candidate_source_date_coverage(
                    candidate_root,
                    window_spec=window_spec,
                )
            yaml_output = calibration_root / "params_frozen.yaml"
            report_output = calibration_root / "PARAMETER_CALIBRATION.md"
            plot_output = calibration_root / "parameter_distributions.png"
        else:
            candidate_root = args.candidate_root or (
                DEFAULT_OUTPUT_ROOT / "pair_candidates"
            )
            yaml_output = args.yaml_output or (
                ALGOBENCH_ROOT / "configs" / "params_set01_frozen.yaml"
            )
            report_output = args.report_output or (
                ALGOBENCH_ROOT / "reports" / "PARAMS_SET01_CALIBRATION.md"
            )
            plot_output = args.plot_output or (
                ALGOBENCH_ROOT
                / "reports"
                / "calibration"
                / "params_set01_frozen_distributions.png"
            )
        result = write_calibration_outputs_from_root(
            candidate_root,
            yaml_path=yaml_output,
            report_path=report_output,
            plot_path=plot_output,
            seed=args.seed,
            window_spec=window_spec,
        )
        if window_spec is not None:
            freeze_window_parameter_directory(
                calibration_root,
                window_spec=window_spec,
                preregister_path=args.registry,
                result=result,
                revision=args.revision,
            )
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        print(f"calibration failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(result), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
