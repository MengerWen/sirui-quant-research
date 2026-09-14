"""Canonical readers and retention records for historical factor results."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd


FACTOR_BLOCK_SCHEMA = "open5m_factor_blocks_v2"
TELEMETRY_RETENTION_SCHEMA = "historical_factor_telemetry_retention_v1"
CONTEXT_QUALITY_SCHEMA = "open5m_l3_context_quality_v1"
CONTEXT_IDS = tuple(f"x{index:02d}" for index in range(1, 29))
DAY_SUMMARY_FIELDS = (
    "status",
    "registry_hash",
    "quantity_gate_fraction",
    "limit_price_gate_ticks",
    "pair_candidate_window_seconds",
    "pair_candidate_window_events",
    "response_lookback_seconds",
    "frozen_gate_bundle_hash",
    "factor_block_manifest",
    "pair_qty_gate_rejected_count",
    "run_kind",
    "start",
    "end",
    "config_hash",
    "schema_version",
    "business_revision",
    "runtime_content_sha256",
    "structural_parameter_content_sha256",
)


class RetentionContractError(ValueError):
    """Raised when retained data does not meet its declared contract."""


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def logical_hash(value: Any) -> str:
    payload = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise RetentionContractError(f"JSON root must be an object: {path}")
    return payload


def validate_unique_keys(
    frame: pd.DataFrame, *, expected_date: str | None = None
) -> None:
    if not {"date", "code"}.issubset(frame.columns):
        raise RetentionContractError("date/code key columns missing")
    dates = pd.to_datetime(frame["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    if dates.isna().any() or (
        expected_date is not None and not dates.eq(expected_date).all()
    ):
        raise RetentionContractError("date key differs")
    if frame["code"].isna().any() or frame.duplicated(["date", "code"]).any():
        raise RetentionContractError("duplicate/null (date,code) key")


def available_factor_dates(factor_block_root: str | Path) -> tuple[str, ...]:
    root = Path(factor_block_root)
    dates = []
    for manifest in root.glob("date=*/manifest.json"):
        token = manifest.parent.name
        if token.startswith("date="):
            dates.append(token[5:])
    return tuple(sorted(dates))


def read_factor_block_day(
    factor_block_root: str | Path,
    value: str,
    selected_factor_ids: Sequence[str],
) -> pd.DataFrame:
    """Read selected columns from the manifest-selected generation for one day."""

    selected_ids = tuple(str(item) for item in selected_factor_ids)
    if not selected_ids or len(selected_ids) != len(set(selected_ids)):
        raise RetentionContractError("selected factors must be non-empty and unique")
    base = Path(factor_block_root) / f"date={value}"
    manifest = _read_json(base / "manifest.json")
    if manifest.get("artifact_schema_version") != FACTOR_BLOCK_SCHEMA:
        raise RetentionContractError(f"factor block schema differs on {value}")
    generation = str(manifest.get("generation_id", ""))
    blocks = manifest.get("metadata", {}).get("blocks")
    components = manifest.get("components")
    if not generation or not isinstance(blocks, list) or not isinstance(components, list):
        raise RetentionContractError(f"factor block manifest is incomplete on {value}")
    if len(blocks) != len(components):
        raise RetentionContractError(f"factor block component count differs on {value}")

    selected = set(selected_ids)
    found: set[str] = set()
    pieces: list[pd.DataFrame] = []
    for block, component in zip(blocks, components, strict=True):
        factor_ids = [str(item) for item in block.get("factor_ids", ())]
        columns = [item for item in factor_ids if item in selected]
        if not columns:
            continue
        relative = str(component.get("relative_path", ""))
        path = base / "generations" / generation / relative
        piece = pd.read_parquet(path, columns=["date", "code", *columns])
        validate_unique_keys(piece, expected_date=value)
        pieces.append(piece)
        found.update(columns)
    missing = [item for item in selected_ids if item not in found]
    if missing:
        raise RetentionContractError(
            f"selected factors are absent on {value}: {missing[:5]}"
        )

    key_columns = ["date", "code"]
    base_keys = pd.MultiIndex.from_frame(pieces[0][key_columns])
    columns = [pieces[0][key_columns].reset_index(drop=True)]
    value_pieces: dict[str, pd.Series] = {}
    for piece in pieces:
        keys = pd.MultiIndex.from_frame(piece[key_columns])
        if keys.equals(base_keys):
            aligned = piece.reset_index(drop=True)
        else:
            indexer = keys.get_indexer(base_keys)
            if len(keys) != len(base_keys) or (indexer < 0).any():
                raise RetentionContractError(f"factor block key drift on {value}")
            aligned = piece.iloc[indexer].reset_index(drop=True)
        for column in aligned.columns[2:]:
            if column in value_pieces:
                raise RetentionContractError(
                    f"factor appears in multiple blocks on {value}: {column}"
                )
            value_pieces[column] = aligned[column]
    columns.extend(value_pieces[item].rename(item) for item in selected_ids)
    merged = pd.concat(columns, axis=1)
    if list(merged.columns) != [*key_columns, *selected_ids]:
        raise RetentionContractError(f"selected factor order differs on {value}")
    return merged


def compact_telemetry_document(
    document: Mapping[str, Any],
    *,
    date: str,
    source_key: str,
    source_size: int,
    source_etag: str,
    source_sha256: str,
    include_context_quality: bool = True,
) -> tuple[dict[str, Any], pd.DataFrame | None]:
    """Extract the retained day contract and optional 495-bank context quality."""

    summary: dict[str, Any] = {
        "retention_schema": TELEMETRY_RETENTION_SCHEMA,
        "date": date,
        "source_key": source_key,
        "source_size": int(source_size),
        "source_etag": source_etag,
        "source_sha256": source_sha256,
    }
    for field in DAY_SUMMARY_FIELDS:
        value = document.get(field)
        if isinstance(value, (dict, list)):
            summary[f"{field}_json"] = json.dumps(
                value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
        else:
            summary[field] = value
    formal_columns = document.get("formal_columns")
    if isinstance(formal_columns, list):
        normalized = [str(item) for item in formal_columns]
        summary["formal_column_count"] = len(normalized)
        summary["formal_columns_sha256"] = logical_hash(normalized)
    else:
        summary["formal_column_count"] = None
        summary["formal_columns_sha256"] = None

    timing = document.get("timing_seconds")
    summary["timing_seconds_json"] = json.dumps(
        timing if isinstance(timing, dict) else {},
        sort_keys=True,
        separators=(",", ":"),
    )
    execution = document.get("multi_window_execution")
    summary["multi_window_execution_json"] = json.dumps(
        execution if isinstance(execution, dict) else {},
        sort_keys=True,
        separators=(",", ":"),
    )

    stock_rows = document.get("stock_proxy_bank_telemetry")
    if not include_context_quality:
        stock_rows = None
    if not isinstance(stock_rows, list):
        summary["stock_day_count"] = None
        summary["stock_codes_sha256"] = None
        return summary, None

    quality_rows: list[dict[str, Any]] = []
    codes: list[str] = []
    context_union: set[str] = set()
    for raw in stock_rows:
        if not isinstance(raw, Mapping):
            raise RetentionContractError(f"invalid stock telemetry row on {date}")
        code = str(raw.get("code", "")).zfill(6)
        contexts = raw.get("order_contexts")
        if not code or not isinstance(contexts, Mapping):
            raise RetentionContractError(f"stock context contract missing on {date}")
        missing = contexts.get("missing_by_context")
        if not isinstance(missing, Mapping):
            raise RetentionContractError(f"missing_by_context absent on {date}/{code}")
        context_union.update(str(key) for key in missing)
        row: dict[str, Any] = {
            "retention_schema": CONTEXT_QUALITY_SCHEMA,
            "date": date,
            "code": code,
            "all_order_denominator": int(round(float(raw["all_order_denominator"]))),
            "unknown_side_order_count": int(raw.get("unknown_side_order_count", 0)),
            "post_cutoff_input_count": int(contexts.get("post_cutoff_input_count", 0)),
        }
        for key, value in missing.items():
            row[f"missing__{key}"] = int(value)
        quality_rows.append(row)
        codes.append(code)
    if len(codes) != len(set(codes)):
        raise RetentionContractError(f"duplicate stock code in telemetry on {date}")
    if len(context_union) != 28:
        raise RetentionContractError(
            f"expected 28 context columns on {date}, got {len(context_union)}"
        )
    ordered_contexts = sorted(context_union)
    ordered_columns = [
        "retention_schema",
        "date",
        "code",
        "all_order_denominator",
        "unknown_side_order_count",
        "post_cutoff_input_count",
        *(f"missing__{item}" for item in ordered_contexts),
    ]
    quality = pd.DataFrame(quality_rows).loc[:, ordered_columns]
    validate_unique_keys(quality, expected_date=date)
    summary["stock_day_count"] = len(quality)
    summary["stock_codes_sha256"] = logical_hash(sorted(codes))
    summary["context_ids_json"] = json.dumps(ordered_contexts, separators=(",", ":"))
    return summary, quality


def aggregate_context_quality(
    quality: pd.DataFrame, context_ids: Sequence[str]
) -> dict[str, np.ndarray | int]:
    count = len(context_ids)
    order_total = np.zeros(count, dtype=np.int64)
    observed_total = np.zeros(count, dtype=np.int64)
    stock_days = np.full(count, len(quality), dtype=np.int64)
    complete = np.zeros(count, dtype=np.int64)
    below_99 = np.zeros(count, dtype=np.int64)
    below_90 = np.zeros(count, dtype=np.int64)
    zero = np.zeros(count, dtype=np.int64)
    minimum = np.ones(count, dtype=np.float64)
    denominator = quality["all_order_denominator"].to_numpy(np.int64)
    for position, name in enumerate(context_ids):
        column = f"missing__{name}"
        if column not in quality.columns:
            raise RetentionContractError(f"context quality column missing: {column}")
        missing = quality[column].to_numpy(np.int64)
        if (missing < 0).any() or (missing > denominator).any():
            raise RetentionContractError(f"invalid missing count: {name}")
        observed = denominator - missing
        coverage = np.divide(
            observed,
            denominator,
            out=np.zeros(len(quality), dtype=np.float64),
            where=denominator != 0,
        )
        order_total[position] = denominator.sum(dtype=np.int64)
        observed_total[position] = observed.sum(dtype=np.int64)
        complete[position] = np.count_nonzero(missing == 0)
        below_99[position] = np.count_nonzero(coverage < 0.99)
        below_90[position] = np.count_nonzero(coverage < 0.90)
        zero[position] = np.count_nonzero(observed == 0)
        minimum[position] = float(coverage.min()) if len(coverage) else 1.0
    return {
        "order_total": order_total,
        "observed_total": observed_total,
        "stock_days": stock_days,
        "complete": complete,
        "below_99": below_99,
        "below_90": below_90,
        "zero": zero,
        "minimum": minimum,
        "unknown_side_orders": int(quality["unknown_side_order_count"].sum()),
        "post_cutoff_inputs": int(quality["post_cutoff_input_count"].sum()),
    }


def read_retained_day_summaries(path: str | Path) -> pd.DataFrame:
    frame = pd.read_parquet(path)
    required = {
        "retention_schema",
        "date",
        "source_key",
        "source_size",
        "source_sha256",
    }
    if not required.issubset(frame.columns):
        raise RetentionContractError("retained day summary columns are incomplete")
    if not frame["retention_schema"].eq(TELEMETRY_RETENTION_SCHEMA).all():
        raise RetentionContractError("retained day summary schema differs")
    if frame["source_key"].duplicated().any():
        raise RetentionContractError("retained day summary has duplicate source keys")
    return frame
