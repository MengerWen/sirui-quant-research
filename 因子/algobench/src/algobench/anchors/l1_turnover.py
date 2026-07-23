"""Run-scoped, audited L1 reconstruction of calibration turnover rate.

This module is fetch-stage only.  Downstream liquidity calibration consumes
the immutable parquet plus its validated manifest and never opens Doris.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from . import l1_io
from .l1_fetch import PROVIDER, build_turnover_rate


TURNOVER_SCHEMA_VERSION = "l1-turnover-rate-reconstruction-v1"
TURNOVER_FORMULA = "daily_bar.volume / share_structure.circulation_a"
TURNOVER_SOURCE = "l1.daily_bar+share_structure"
TURNOVER_APPROVAL = "user_instruction_2026-07-23"
TURNOVER_PARQUET = "l1_turnover_rate_2026q2_calibweek_v1.parquet"
TURNOVER_QUERY = "l1_turnover_rate_2026q2_calibweek_v1.sql"
TURNOVER_MANIFEST = "MANIFEST.json"
CALIBRATION_DATES = (
    "2026-03-23",
    "2026-03-24",
    "2026-03-25",
    "2026-03-26",
    "2026-03-27",
)
TURNOVER_COLUMNS = (
    "code",
    "date",
    "turnover_rate",
    "source",
    "provider",
    "schema_version",
    "fetched_at",
)


@dataclass(frozen=True)
class L1TurnoverArtifactPaths:
    parquet: Path
    query: Path
    manifest: Path


def fetch_l1_turnover_artifact(
    *,
    output_root: str | Path,
    start_date: str,
    end_date: str,
    runner: l1_io.QueryRunner | None = None,
    login_path: str | None = None,
    database: str | None = None,
    fetched_at: str | None = None,
) -> L1TurnoverArtifactPaths:
    """Query the approved L1 fields once and freeze a run-scoped artifact."""

    if (str(start_date), str(end_date)) != (
        CALIBRATION_DATES[0],
        CALIBRATION_DATES[-1],
    ):
        raise ValueError(
            "turnover reconstruction is frozen to 2026-03-23..2026-03-27"
        )
    selected_database = database or l1_io.default_database()
    if selected_database != "l1":
        raise ValueError(
            "turnover reconstruction requires database 'l1': "
            f"{selected_database!r}"
        )
    query = l1_io.sql_turnover_rate(start=start_date, end=end_date) + ";\n"
    if runner is None:
        runner = lambda sql: l1_io.run_l1_query(
            sql,
            login_path=login_path,
            database=selected_database,
        )
    frame = build_turnover_rate(runner(query))
    observed_dates = tuple(sorted(frame["date"].dropna().astype(str).unique()))
    if observed_dates != CALIBRATION_DATES:
        raise ValueError(
            "L1 turnover reconstruction does not cover every frozen date: "
            f"{observed_dates!r}"
        )
    if frame.empty:
        raise ValueError("L1 turnover reconstruction returned no rows")

    timestamp = fetched_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    parsed_timestamp = pd.to_datetime(timestamp, errors="coerce", utc=True)
    if pd.isna(parsed_timestamp):
        raise ValueError(f"invalid fetched_at timestamp: {timestamp!r}")
    frozen = frame.copy()
    frozen["source"] = TURNOVER_SOURCE
    frozen["provider"] = PROVIDER
    frozen["schema_version"] = TURNOVER_SCHEMA_VERSION
    frozen["fetched_at"] = str(timestamp)
    frozen = frozen.loc[:, TURNOVER_COLUMNS]

    target = Path(output_root).expanduser().resolve()
    paths = L1TurnoverArtifactPaths(
        parquet=target / TURNOVER_PARQUET,
        query=target / TURNOVER_QUERY,
        manifest=target / TURNOVER_MANIFEST,
    )
    for path in (paths.parquet, paths.query, paths.manifest):
        if path.exists():
            raise FileExistsError(f"refusing to reuse turnover artifact path: {path}")
    _atomic_write_text(paths.query, query)
    _atomic_write_parquet(frozen, paths.parquet)
    valid = pd.to_numeric(frozen["turnover_rate"], errors="coerce")
    manifest: dict[str, Any] = {
        "status": "complete",
        "schema_version": TURNOVER_SCHEMA_VERSION,
        "provider": PROVIDER,
        "source_database": "l1",
        "source_tables": ["daily_bar", "share_structure"],
        "join_type": "left",
        "join_keys": ["order_book_id", "date"],
        "numerator": "daily_bar.volume",
        "denominator": "share_structure.circulation_a",
        "formula": TURNOVER_FORMULA,
        "unit": "fraction",
        "free_circulation_allowed": False,
        "total_turnover_allowed": False,
        "q2_backfill_allowed": False,
        "return_labels_read": False,
        "human_approval": TURNOVER_APPROVAL,
        "semantic_validation": "official_turnover_rate_example_rounding_match",
        "calibration_dates": list(CALIBRATION_DATES),
        "fetched_at": str(timestamp),
        "rows": int(len(frozen)),
        "valid_rows": int(valid.notna().sum()),
        "undefined_denominator_rows": int(valid.isna().sum()),
        "date_rows": {
            str(day): int(count)
            for day, count in frozen.groupby("date", sort=True).size().items()
        },
        "columns": list(TURNOVER_COLUMNS),
        "parquet_file": paths.parquet.name,
        "parquet_sha256": _sha256(paths.parquet),
        "query_file": paths.query.name,
        "query_sha256": _sha256(paths.query),
    }
    _atomic_write_text(
        paths.manifest,
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return paths


def load_l1_turnover_artifact(manifest_path: str | Path) -> pd.DataFrame:
    """Validate a frozen turnover artifact and return only calibration fields."""

    manifest_file = Path(manifest_path).expanduser().resolve()
    if not manifest_file.is_file():
        raise FileNotFoundError(f"turnover reconstruction manifest is missing: {manifest_file}")
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid turnover reconstruction manifest: {exc}") from exc
    expected = {
        "status": "complete",
        "schema_version": TURNOVER_SCHEMA_VERSION,
        "provider": PROVIDER,
        "source_database": "l1",
        "source_tables": ["daily_bar", "share_structure"],
        "join_type": "left",
        "join_keys": ["order_book_id", "date"],
        "numerator": "daily_bar.volume",
        "denominator": "share_structure.circulation_a",
        "formula": TURNOVER_FORMULA,
        "unit": "fraction",
        "free_circulation_allowed": False,
        "total_turnover_allowed": False,
        "q2_backfill_allowed": False,
        "return_labels_read": False,
        "human_approval": TURNOVER_APPROVAL,
        "semantic_validation": "official_turnover_rate_example_rounding_match",
        "calibration_dates": list(CALIBRATION_DATES),
        "columns": list(TURNOVER_COLUMNS),
    }
    mismatches = {
        key: (manifest.get(key), value)
        for key, value in expected.items()
        if manifest.get(key) != value
    }
    if mismatches:
        raise ValueError(f"turnover reconstruction manifest mismatch: {mismatches}")

    parquet_path = _manifest_child(
        manifest_file.parent, manifest.get("parquet_file"), label="parquet"
    )
    query_path = _manifest_child(
        manifest_file.parent, manifest.get("query_file"), label="query"
    )
    for path, field in (
        (parquet_path, "parquet_sha256"),
        (query_path, "query_sha256"),
    ):
        if _sha256(path) != str(manifest.get(field, "")):
            raise ValueError(f"turnover reconstruction hash mismatch: {path}")
    expected_query = l1_io.sql_turnover_rate(
        start=CALIBRATION_DATES[0], end=CALIBRATION_DATES[-1]
    ) + ";\n"
    if query_path.read_text(encoding="utf-8") != expected_query:
        raise ValueError("turnover reconstruction query contract mismatch")
    names = pq.ParquetFile(parquet_path).schema_arrow.names
    if names != list(TURNOVER_COLUMNS):
        raise ValueError(
            f"turnover reconstruction schema mismatch: got={names!r} "
            f"expected={list(TURNOVER_COLUMNS)!r}"
        )
    frozen = pd.read_parquet(parquet_path)
    if int(manifest.get("rows", -1)) != len(frozen):
        raise ValueError("turnover reconstruction manifest row count mismatch")
    if frozen.duplicated(["date", "code"]).any():
        raise ValueError("turnover reconstruction contains duplicate date/code rows")
    for column, expected_value in (
        ("source", TURNOVER_SOURCE),
        ("provider", PROVIDER),
        ("schema_version", TURNOVER_SCHEMA_VERSION),
    ):
        values = set(frozen[column].dropna().astype(str).unique())
        if values != {expected_value}:
            raise ValueError(
                f"turnover reconstruction {column} mismatch: {sorted(values)!r}"
            )
    fetched_at_values = set(frozen["fetched_at"].dropna().astype(str).unique())
    if fetched_at_values != {str(manifest.get("fetched_at", ""))}:
        raise ValueError(
            "turnover reconstruction fetched_at mismatch: "
            f"{sorted(fetched_at_values)!r}"
        )
    observed_dates = tuple(sorted(frozen["date"].dropna().astype(str).unique()))
    if observed_dates != CALIBRATION_DATES:
        raise ValueError(
            f"turnover reconstruction date mismatch: {observed_dates!r}"
        )
    values = pd.to_numeric(frozen["turnover_rate"], errors="coerce")
    invalid = values.notna() & ((~np.isfinite(values)) | values.lt(0))
    if invalid.any():
        raise ValueError("turnover reconstruction contains invalid turnover_rate values")
    return frozen.loc[:, ["code", "date", "turnover_rate"]].reset_index(drop=True)


def _manifest_child(root: Path, value: object, *, label: str) -> Path:
    name = str(value or "")
    if not name:
        raise ValueError(f"turnover reconstruction manifest has no {label} file")
    path = (root / name).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(
            f"turnover reconstruction {label} escapes its root: {path}"
        ) from exc
    if not path.is_file():
        raise FileNotFoundError(f"turnover reconstruction {label} is missing: {path}")
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False, compression="zstd")
    os.replace(temporary, path)


def _atomic_write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(value, encoding="utf-8", newline="\n")
    os.replace(temporary, path)
