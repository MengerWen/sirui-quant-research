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
import re
import sqlite3
import sys
from tempfile import TemporaryDirectory
from typing import Any, Sequence

import numpy as np
import pandas as pd
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SRC = ALGOBENCH_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_pairing import (  # noqa: E402
    PAIR_CANDIDATE_FINGERPRINT_VERSION_V2,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    read_pair_candidate_store,
    read_pair_candidates,
)
from algobench.paths import DEFAULT_OUTPUT_ROOT  # noqa: E402


TRAIN_START = "2020-01-02"
TRAIN_END = "2022-12-31"
DEFAULT_SEED = 20260716
PAIR_CANDIDATE_BATCH_SIZE = 250_000
CALIBRATION_DIAGNOSTIC_ROWS = 100_000
FROZEN_SCHEMA_VERSION = "formal_kernel_params_v1"
FROZEN_PARAMS_VERSION = "params_set01_frozen"
FROZEN_PARAMETER_SET_IDS = (
    "params_set10",
    "params_set11",
    "params_set12",
    "params_set13",
    "params_set14",
    "params_set15",
    "params_set17",
    "params_set18",
    "params_set19",
    "params_set20",
    "params_set21",
    "params_set58_pairing",
)
CALIBRATION_BASE_COLUMNS = (
    "date",
    "code",
    "side",
    "cancel_order_id",
    "cancel_seq",
    "cancel_ts",
    "replacement_order_id",
    "replacement_submit_seq",
    "replacement_submit_ts",
    "cancel_event_qty",
    "replacement_submit_qty",
    "cancel_spread_ticks_pre",
)
CALIBRATION_DERIVED_COLUMNS = (
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "abs_log_qty_ratio_cancelled",
    "abs_price_diff_ticks",
    "price_distance_spread_units",
)
REQUIRED_COLUMNS = set(
    (*CALIBRATION_BASE_COLUMNS, *CALIBRATION_DERIVED_COLUMNS)
)
REAL_COLUMNS = (
    "date",
    "code",
    "side",
    "cancel_order_id",
    "cancel_seq",
    "cancel_event_qty",
    "replacement_submit_qty",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "abs_log_qty_ratio_cancelled",
    "price_distance_spread_units",
    "cancel_spread_ticks_pre",
    "cancel_ts",
)
_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))", re.IGNORECASE
)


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
class _PreparationAccumulator:
    real_parts: list[pd.DataFrame]
    candidate_hasher: Any
    training_rows_before_qty: int = 0
    training_rows_after_qty: int = 0
    dropped_nontraining_rows: int = 0
    schema_version: str | None = None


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
) -> CalibrationResult:
    """Estimate frozen scales while retaining at most one source file at a time."""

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
    theta_qty, separation, cutoff = _quantity_separation_scale(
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
    )
    return result


def write_calibration_outputs_from_root(
    root: str | Path,
    *,
    yaml_path: str | Path,
    report_path: str | Path,
    plot_path: str | Path,
    seed: int = DEFAULT_SEED,
) -> CalibrationResult:
    """Stream candidate files and atomically write all calibration artifacts."""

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
) -> None:
    yaml_target = Path(yaml_path)
    report_target = Path(report_path)
    plot_target = Path(plot_path)
    _write_distribution_plot(prepared, result, plot_target)
    _atomic_write_text(
        yaml_target,
        yaml.safe_dump(
            _frozen_document(result),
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
    paths = sorted(source.rglob("components.parquet"))
    if not paths:
        raise FileNotFoundError(f"no pair candidate artifacts below {source}")
    frames: list[pd.DataFrame] = []
    for path in paths:
        frames.append(read_pair_candidates(path))
    return pd.concat(frames, ignore_index=True)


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
    paths = sorted(source.rglob("components.parquet"))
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
    theta_qty, separation, cutoff = _sqlite_quantity_separation_scale(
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
) -> tuple[float, float, float]:
    real_count = int(
        connection.execute(
            "SELECT COUNT(*) FROM quantity_values WHERE kind = 0"
        ).fetchone()[0]
    )
    permuted_count = int(
        connection.execute(
            "SELECT COUNT(*) FROM quantity_values WHERE kind = 1"
        ).fetchone()[0]
    )
    if real_count == 0 or permuted_count == 0:
        raise ValueError(
            "quantity calibration requires real and permuted distributions"
        )
    thresholds = sorted(
        {
            _sqlite_quantile(
                connection,
                table="quantity_values",
                column="value",
                quantile=float(level),
            )
            for level in np.linspace(0.05, 0.95, 91)
        }
    )
    best_cutoff = max(
        _sqlite_positive_median(
            connection,
            table="quantity_values",
            column="value",
            fallback=1.0,
            where="kind = 0",
        ),
        1e-6,
    )
    best_separation = -math.inf
    for threshold in thresholds:
        cutoff = max(float(threshold), 1e-6)
        real_below = int(
            connection.execute(
                """
                SELECT COUNT(*)
                FROM quantity_values
                WHERE kind = 0 AND value <= ?
                """,
                (cutoff,),
            ).fetchone()[0]
        )
        permuted_below = int(
            connection.execute(
                """
                SELECT COUNT(*)
                FROM quantity_values
                WHERE kind = 1 AND value <= ?
                """,
                (cutoff,),
            ).fetchone()[0]
        )
        separation = (
            real_below / real_count - permuted_below / permuted_count
        )
        if separation > best_separation + 1e-15:
            best_separation = separation
            best_cutoff = cutoff
    if not math.isfinite(best_separation):
        best_separation = 0.0
    theta = max(best_cutoff / math.log(2.0), 1e-6)
    return theta, max(best_separation, 0.0), best_cutoff


def _accumulator_candidate_hash(
    accumulated: _PreparationAccumulator,
) -> str:
    digest = accumulated.candidate_hasher.hexdigest()
    if accumulated.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION:
        return f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}:{digest}"
    return digest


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
    return _PreparationAccumulator(real_parts=[], candidate_hasher=hashlib.sha256())


def _prepare_one_file(
    candidates: pd.DataFrame,
    *,
    accumulators: _PreparationAccumulator,
    append_real: bool = True,
) -> pd.DataFrame:
    forbidden = sorted(
        column for column in candidates.columns if _FORBIDDEN_COLUMN.search(str(column))
    )
    if forbidden:
        raise ValueError(f"forbidden label/return/target/IC columns: {forbidden}")
    missing = sorted(REQUIRED_COLUMNS - set(candidates.columns))
    if missing:
        raise KeyError(f"candidate table is missing calibration columns: {missing}")
    versions = (
        candidates["schema_version"].dropna().astype(str).unique().tolist()
        if "schema_version" in candidates
        else []
    )
    if len(versions) > 1:
        raise ValueError(f"candidate table mixes schema versions: {versions}")
    if versions:
        _set_accumulator_schema(accumulators, versions[0])
    elif accumulators.schema_version is None:
        _set_accumulator_schema(accumulators, "pair_candidates_v1")
    work = candidates.copy()
    dates = pd.to_datetime(work["date"], errors="coerce")
    if dates.isna().any():
        raise ValueError("candidate table contains invalid dates")
    train_mask = dates.between(pd.Timestamp(TRAIN_START), pd.Timestamp(TRAIN_END))
    accumulators.dropped_nontraining_rows += int((~train_mask).sum())
    training = work.loc[train_mask].copy()
    accumulators.training_rows_before_qty += int(len(training))
    if training.empty:
        return training.loc[:, REAL_COLUMNS]
    for column in (
        "abs_delta_t_seconds",
        "abs_delta_event_count",
        "cancel_event_qty",
        "replacement_submit_qty",
        "abs_log_qty_ratio_cancelled",
        "abs_price_diff_ticks",
        "price_distance_spread_units",
        "cancel_spread_ticks_pre",
    ):
        training[column] = pd.to_numeric(training[column], errors="coerce")
    invalid_qty = training["cancel_event_qty"].le(0) | training[
        "replacement_submit_qty"
    ].le(0)
    training = training.loc[~invalid_qty].copy()
    accumulators.training_rows_after_qty += int(len(training))
    if training.empty:
        return training.loc[:, REAL_COLUMNS]
    columns = (
        tuple(sorted(REQUIRED_COLUMNS))
        if accumulators.schema_version != PAIR_CANDIDATE_SCHEMA_VERSION
        else (*CALIBRATION_BASE_COLUMNS, *CALIBRATION_DERIVED_COLUMNS)
    )
    payload = (
        pd.util.hash_pandas_object(
            training.loc[:, list(columns)],
            index=False,
        ).to_numpy().tobytes()
    )
    accumulators.candidate_hasher.update(payload)
    local_best = training.sort_values(
        [
            "abs_delta_t_seconds",
            "abs_delta_event_count",
            "replacement_submit_seq",
            "replacement_order_id",
        ],
        kind="mergesort",
    ).drop_duplicates(["date", "code", "cancel_order_id", "cancel_seq"], keep="first")
    real = local_best.loc[:, REAL_COLUMNS]
    if append_real and not real.empty:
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
    value = str(schema_version)
    if accumulated.schema_version is None:
        accumulated.schema_version = value
        if value == PAIR_CANDIDATE_SCHEMA_VERSION:
            accumulated.candidate_hasher.update(
                f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}\0".encode("utf-8")
            )
    elif accumulated.schema_version != value:
        raise ValueError(
            "calibration candidate files mix schema versions: "
            f"{accumulated.schema_version!r} and {value!r}"
        )


def _merge_structural_local_best(
    current: pd.DataFrame | None,
    batch: pd.DataFrame,
) -> pd.DataFrame:
    if current is None or current.empty:
        return batch.copy()
    if batch.empty:
        return current
    return (
        pd.concat([current, batch], ignore_index=True)
        .sort_values(
            [
                "abs_delta_t_seconds",
                "abs_delta_event_count",
                "replacement_submit_seq",
                "replacement_order_id",
            ],
            kind="mergesort",
        )
        .drop_duplicates(
            ["date", "code", "cancel_order_id", "cancel_seq"],
            keep="first",
        )
        .reset_index(drop=True)
    )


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
    expected_date = path.parent.name.removeprefix("date=")
    expected_code = path.parent.parent.name.removeprefix("code=")
    dates = frame["date"].astype(str).unique().tolist()
    codes = frame["code"].astype(str).unique().tolist()
    if (
        not path.parent.name.startswith("date=")
        or not path.parent.parent.name.startswith("code=")
        or dates != [expected_date]
        or codes != [expected_code]
    ):
        raise ValueError(
            "candidate file identity does not match partition path: "
            f"path={path} dates={dates} codes={codes}"
        )


def _assert_partition_identity(date: str, code: str, path: Path) -> None:
    expected_date = path.parent.name.removeprefix("date=")
    expected_code = path.parent.parent.name.removeprefix("code=")
    if (
        not path.parent.name.startswith("date=")
        or not path.parent.parent.name.startswith("code=")
        or str(date) != expected_date
        or str(code).zfill(6) != expected_code
    ):
        raise ValueError(
            "candidate file identity does not match partition path: "
            f"path={path} dates={[date]} codes={[code]}"
        )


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
) -> tuple[float, float, float]:
    if real.empty or permuted.empty:
        raise ValueError("quantity calibration requires real and permuted distributions")
    combined = pd.concat([real, permuted], ignore_index=True).astype("float64")
    thresholds = np.unique(combined.quantile(np.linspace(0.05, 0.95, 91)).to_numpy())
    best_cutoff = max(_positive_median(real, fallback=1.0), 1e-6)
    best_separation = -math.inf
    real_values = real.to_numpy(dtype="float64")
    permuted_values = permuted.to_numpy(dtype="float64")
    for threshold in thresholds:
        cutoff = max(float(threshold), 1e-6)
        separation = float(
            np.mean(real_values <= cutoff) - np.mean(permuted_values <= cutoff)
        )
        if separation > best_separation + 1e-15:
            best_separation = separation
            best_cutoff = cutoff
    if not math.isfinite(best_separation):
        best_separation = 0.0
    # Freeze theta so the maximum-separation cutoff receives Kq=0.5.
    theta = max(best_cutoff / math.log(2.0), 1e-6)
    return theta, max(best_separation, 0.0), best_cutoff


def _positive_median(values: pd.Series, *, fallback: float) -> float:
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    positive = numeric.loc[numeric.gt(0)]
    if positive.empty:
        return float(fallback)
    return max(float(positive.median()), 1e-6)


def _frozen_document(result: CalibrationResult) -> dict[str, object]:
    common = {
        "theta_time": result.scale_mid_seconds,
        "theta_wall_seconds": result.scale_mid_seconds,
        "theta_events": result.scale_mid_events,
        "theta_qty": result.theta_qty,
        "theta_price": result.theta_price,
        "theta_bbo_ticks": result.theta_bbo_ticks,
        "theta_marketability_ticks": result.theta_bbo_ticks,
        "theta_other": result.scale_mid_seconds,
        "p": 1.0,
        "w_t": 1.0,
        "w_q": 1.0,
        "w_p": 1.0,
        "c_price": result.theta_price,
        "c_group": 1.0,
        "group_max_orders": 6,
        "same_level_theta_ticks": 1.0,
    }
    return {
        "schema_version": FROZEN_SCHEMA_VERSION,
        "params_version": FROZEN_PARAMS_VERSION,
        "calibration": {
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
        },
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--candidate-root",
        default=str(DEFAULT_OUTPUT_ROOT / "pair_candidates"),
        help="root containing win_0930_1030/code=*/date=*/components.parquet",
    )
    parser.add_argument(
        "--yaml-output",
        default=str(ALGOBENCH_ROOT / "configs" / "params_set01_frozen.yaml"),
    )
    parser.add_argument(
        "--report-output",
        default=str(ALGOBENCH_ROOT / "reports" / "PARAMS_SET01_CALIBRATION.md"),
    )
    parser.add_argument(
        "--plot-output",
        default=str(
            ALGOBENCH_ROOT
            / "reports"
            / "calibration"
            / "params_set01_frozen_distributions.png"
        ),
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args(argv)
    try:
        result = write_calibration_outputs_from_root(
            args.candidate_root,
            yaml_path=args.yaml_output,
            report_path=args.report_output,
            plot_path=args.plot_output,
            seed=args.seed,
        )
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        print(f"calibration failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(result), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
