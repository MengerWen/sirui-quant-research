"""Audited inputs, keys and cache identity for the 330-factor Open5m study.

The layer is deliberately read-only over the sealed upstream results: it audits
the three sources, resolves the exclusion table into an explicit 330-column
plan, joins one closed trading day at a time on a one-to-one key, and localizes
that day into the hot cache.  Nothing here rescales a factor or reads a factor
value out of a presentation artifact.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from .contracts import ContractError, canonical_json_bytes, logical_hash
from .open5m_330_contract import Open5m330Contract


OLD_BANK_SOURCE_ID = "old_factor_bank"
OLD_BANK_RAW_COLUMN_COUNT = 288
FACTOR_TOKEN_PATTERN = re.compile(r"^(f\d+)_")
DIRECTION_PATTERN = re.compile(r"__side_(buy|sell)__")
DIAGNOSTIC_PATTERN = re.compile(r"__status_(diagnostic)__")
READ_CHUNK_BYTES = 1024 * 1024
FEATURE_PLAN_VERSION = "open5m_330_feature_plan_v1"
HOT_DAY_MARKER = "_COMPLETE.json"


@dataclass(frozen=True)
class ColumnPlan:
    """One model feature and the exact source column it comes from."""

    source_id: str
    source_column: str
    model_column: str
    factor_token: str | None
    direction: str | None


@dataclass(frozen=True)
class FeaturePlan:
    columns: tuple[ColumnPlan, ...]
    dropped: tuple[dict[str, Any], ...]
    key_columns: tuple[str, ...]

    def __post_init__(self) -> None:
        names = [item.model_column for item in self.columns]
        if len(set(names)) != len(names):
            duplicates = sorted({name for name in names if names.count(name) > 1})
            raise ContractError(f"feature plan has duplicate model columns: {duplicates}")
        if set(names) & set(self.key_columns):
            raise ContractError("a model feature must not collide with a key column")

    @property
    def model_columns(self) -> tuple[str, ...]:
        return tuple(item.model_column for item in self.columns)

    def by_source(self, source_id: str) -> tuple[ColumnPlan, ...]:
        return tuple(item for item in self.columns if item.source_id == source_id)

    def manifest(self) -> dict[str, Any]:
        return {
            "schema_version": FEATURE_PLAN_VERSION,
            "expected_column_count": len(self.columns),
            "key_columns": list(self.key_columns),
            "columns": [
                {
                    "source_id": item.source_id,
                    "source_column": item.source_column,
                    "model_column": item.model_column,
                    "factor_token": item.factor_token,
                    "direction": item.direction,
                }
                for item in self.columns
            ],
            "dropped": [dict(row) for row in self.dropped],
        }


def _parse_old_bank_column(column: str) -> tuple[str | None, str | None]:
    token_match = FACTOR_TOKEN_PATTERN.match(column)
    token = token_match.group(1) if token_match else None
    direction_match = DIRECTION_PATTERN.search(column)
    if direction_match:
        return token, direction_match.group(1)
    if DIAGNOSTIC_PATTERN.search(column):
        return token, "diagnostic"
    return token, None


def plan_old_bank_columns(
    contract: Open5m330Contract, columns: Sequence[str],
) -> tuple[tuple[ColumnPlan, ...], tuple[dict[str, Any], ...]]:
    """Apply the exclusion table to the sealed old-factor panel columns."""

    exclusions = contract.features.exclusions
    both = set(exclusions.both_directions)
    single = {(factor, direction) for factor, direction in exclusions.single_direction}
    diagnostic = set(exclusions.diagnostic)
    kept: list[ColumnPlan] = []
    dropped: list[dict[str, Any]] = []
    for column in columns:
        token, direction = _parse_old_bank_column(column)
        if token is None:
            raise ContractError(
                f"old-factor column does not carry a factor token: {column}"
            )
        if direction is None:
            raise ContractError(
                f"old-factor column is neither directional nor diagnostic: {column}"
            )
        if direction == "diagnostic":
            if token in diagnostic:
                dropped.append({"column": column, "reason": "diagnostic"})
            else:
                raise ContractError(
                    f"unexpected diagnostic column outside the exclusion table: {column}"
                )
            continue
        if token in both:
            dropped.append({"column": column, "reason": "both_directions"})
            continue
        if (token, direction) in single:
            dropped.append({"column": column, "reason": "single_direction"})
            continue
        kept.append(ColumnPlan(
            source_id=OLD_BANK_SOURCE_ID, source_column=column, model_column=column,
            factor_token=token, direction=direction,
        ))
    observed_both = {
        FACTOR_TOKEN_PATTERN.match(row["column"]).group(1)
        for row in dropped if row["reason"] == "both_directions"
    }
    if observed_both != both:
        raise ContractError(
            "two-sided exclusion table does not match the panel: "
            f"missing={sorted(both - observed_both)}, extra={sorted(observed_both - both)}"
        )
    if len([row for row in dropped if row["reason"] == "both_directions"]) != (
        exclusions.both_directions_column_count
    ):
        raise ContractError("two-sided exclusions did not remove the declared column count")
    if len([row for row in dropped if row["reason"] == "single_direction"]) != (
        exclusions.single_direction_column_count
    ):
        raise ContractError("one-sided exclusions did not remove the declared column count")
    if len([row for row in dropped if row["reason"] == "diagnostic"]) != len(diagnostic):
        raise ContractError("diagnostic exclusions did not remove the declared columns")
    return tuple(kept), tuple(dropped)


def plan_namespaced_columns(
    source_id: str, direction_namespace: str | None, columns: Sequence[str],
) -> tuple[ColumnPlan, ...]:
    """Name a direction-partitioned source so buy/sell cannot collide on join."""

    planned: list[ColumnPlan] = []
    for column in columns:
        model_column = (
            f"{direction_namespace}__{column}" if direction_namespace else column
        )
        planned.append(ColumnPlan(
            source_id=source_id, source_column=column, model_column=model_column,
            factor_token=None, direction=direction_namespace,
        ))
    return tuple(planned)


def build_feature_plan(
    contract: Open5m330Contract, columns_by_source: Mapping[str, Sequence[str]],
) -> FeaturePlan:
    """Resolve the frozen 330-column model matrix from observed source schemas."""

    key_columns = contract.features.key_columns
    declared = {source.source_id: source for source in contract.features.sources}
    if set(columns_by_source) != set(declared):
        raise ContractError(
            "observed sources differ from the contract: "
            f"{sorted(set(columns_by_source) ^ set(declared))}"
        )
    columns: list[ColumnPlan] = []
    dropped: list[dict[str, Any]] = []
    for source in contract.features.sources:
        observed = [
            column for column in columns_by_source[source.source_id]
            if column not in key_columns
        ]
        if len(set(observed)) != len(observed):
            raise ContractError(f"{source.source_id}: duplicate source columns")
        if source.source_id == OLD_BANK_SOURCE_ID:
            if len(observed) != OLD_BANK_RAW_COLUMN_COUNT:
                raise ContractError(
                    f"old factor panel must expose {OLD_BANK_RAW_COLUMN_COUNT} columns, "
                    f"observed {len(observed)}"
                )
            kept, removed = plan_old_bank_columns(contract, observed)
            dropped.extend(removed)
        else:
            kept = plan_namespaced_columns(
                source.source_id, source.direction_namespace, observed,
            )
        if len(kept) != source.expected_column_count:
            raise ContractError(
                f"{source.source_id} contributes {len(kept)} columns, "
                f"expected {source.expected_column_count}"
            )
        columns.extend(kept)
    if len(columns) != contract.features.expected_column_count:
        raise ContractError(
            f"feature plan has {len(columns)} columns, "
            f"expected {contract.features.expected_column_count}"
        )
    return FeaturePlan(tuple(columns), tuple(dropped), key_columns)


def source_paths_for_date(
    contract: Open5m330Contract, trade_date: date,
    *, path_overrides: Mapping[str, str] | None = None,
) -> dict[str, Path]:
    overrides = dict(path_overrides or {})
    resolved: dict[str, Path] = {}
    for source in contract.features.sources:
        template = overrides.get(source.source_id, source.path_template)
        resolved[source.source_id] = Path(
            template.format(date=trade_date.isoformat())
        )
    return resolved


def file_signature(path: str | Path) -> dict[str, Any]:
    """Content signature that invalidates a cache when a source file changes."""

    target = Path(path)
    if not target.is_file():
        raise ContractError(f"input file is missing: {target}")
    stat = target.stat()
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(READ_CHUNK_BYTES), b""):
            digest.update(chunk)
    return {
        "path": str(target),
        "size_bytes": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "sha256": digest.hexdigest(),
    }


def read_source_day(
    path: str | Path, *, key_columns: Sequence[str],
) -> pd.DataFrame:
    frame = pd.read_parquet(path)
    missing = [column for column in key_columns if column not in frame.columns]
    if missing:
        raise ContractError(f"{path}: missing key columns {missing}")
    return frame


def join_day_panel(
    plan: FeaturePlan, frames: Mapping[str, pd.DataFrame], *, trade_date: date,
) -> pd.DataFrame:
    """One-to-one join of the three sources into the frozen 330-column matrix."""

    key_columns = list(plan.key_columns)
    joined: pd.DataFrame | None = None
    for source_id in dict.fromkeys(item.source_id for item in plan.columns):
        frame = frames.get(source_id)
        if frame is None:
            raise ContractError(f"{trade_date}: source frame is missing: {source_id}")
        selected = plan.by_source(source_id)
        rename = {item.source_column: item.model_column for item in selected}
        missing = [item.source_column for item in selected if item.source_column not in frame.columns]
        if missing:
            raise ContractError(
                f"{trade_date}/{source_id}: planned columns are absent: {missing[:5]}"
            )
        block = frame[key_columns + [item.source_column for item in selected]].rename(
            columns=rename
        )
        if block.duplicated(subset=key_columns).any():
            raise ContractError(f"{trade_date}/{source_id}: duplicate join keys")
        joined = block if joined is None else joined.merge(
            block, on=key_columns, how="inner", validate="one_to_one",
        )
    if joined is None:
        raise ContractError(f"{trade_date}: nothing to join")
    ordered = key_columns + list(plan.model_columns)
    if list(joined.columns) != ordered:
        joined = joined[ordered]
    if joined.duplicated(subset=key_columns).any():
        raise ContractError(f"{trade_date}: joined panel has duplicate keys")
    if len(joined.columns) - len(key_columns) != len(plan.columns):
        raise ContractError(f"{trade_date}: joined panel column count drifted")
    if joined.empty:
        raise ContractError(f"{trade_date}: joined panel is empty")
    return joined.sort_values(key_columns, kind="stable").reset_index(drop=True)


def build_input_manifest(
    contract: Open5m330Contract,
    trade_dates: Sequence[date],
    *,
    path_overrides: Mapping[str, str] | None = None,
    reader: Callable[[Path, Sequence[str]], pd.DataFrame] | None = None,
) -> dict[str, Any]:
    """Read-only inventory of every source file the study will consume."""

    if not trade_dates:
        raise ContractError("input manifest needs at least one trading day")
    load = reader or (lambda path, keys: read_source_day(path, key_columns=keys))
    key_columns = contract.features.key_columns
    days: list[dict[str, Any]] = []
    columns_by_source: dict[str, list[str]] = {}
    universe_counts: list[dict[str, Any]] = []
    for trade_date in trade_dates:
        paths = source_paths_for_date(
            contract, trade_date, path_overrides=path_overrides,
        )
        entry: dict[str, Any] = {"trade_date": trade_date.isoformat(), "sources": {}}
        codes: dict[str, set[Any]] = {}
        for source_id, path in paths.items():
            frame = load(path, key_columns)
            observed = [column for column in frame.columns if column not in key_columns]
            if source_id in columns_by_source:
                if columns_by_source[source_id] != observed:
                    raise ContractError(
                        f"{source_id}: column order changed on {trade_date}"
                    )
            else:
                columns_by_source[source_id] = observed
            if frame.duplicated(subset=list(key_columns)).any():
                raise ContractError(f"{trade_date}/{source_id}: duplicate keys")
            codes[source_id] = set(frame["stock_code"])
            entry["sources"][source_id] = {
                **file_signature(path),
                "row_count": int(len(frame)),
                "column_count": len(observed),
            }
        common = set.intersection(*codes.values())
        entry["common_universe_size"] = len(common)
        entry["per_source_universe_size"] = {
            source_id: len(values) for source_id, values in codes.items()
        }
        days.append(entry)
        universe_counts.append({
            "trade_date": trade_date,
            "common_universe": len(common),
            **{f"n_{source_id}": len(values) for source_id, values in codes.items()},
        })
    plan = build_feature_plan(contract, columns_by_source)
    manifest = {
        "schema_version": "open5m_330_input_manifest_v1",
        "study_id": contract.study_id,
        "contract_hash": contract.contract_hash(),
        "trade_date_count": len(days),
        "trade_date_start": days[0]["trade_date"],
        "trade_date_end": days[-1]["trade_date"],
        "feature_plan_hash": logical_hash(plan.manifest()),
        "days": days,
    }
    manifest["input_hash"] = hashlib.sha256(
        canonical_json_bytes(manifest)
    ).hexdigest()
    return {
        "manifest": manifest,
        "feature_plan": plan,
        "daily_universe_counts": pd.DataFrame(universe_counts),
    }


def hot_day_path(hot_root: str | Path, trade_date: date) -> Path:
    return Path(hot_root) / "panel" / f"date={trade_date.isoformat()}"


def materialize_day(
    plan: FeaturePlan,
    frames: Mapping[str, pd.DataFrame],
    *,
    trade_date: date,
    hot_root: str | Path,
    input_hash: str,
    contract_hash: str,
) -> Path:
    """Publish one closed day into the hot cache behind a completion marker."""

    destination = hot_day_path(hot_root, trade_date)
    marker = destination / HOT_DAY_MARKER
    if marker.is_file():
        existing = json.loads(marker.read_text(encoding="utf-8"))
        if (
            existing.get("input_hash") == input_hash
            and existing.get("contract_hash") == contract_hash
            and existing.get("feature_plan_hash") == logical_hash(plan.manifest())
        ):
            return destination
        raise ContractError(
            f"{trade_date}: hot cache holds a different input identity"
        )
    panel = join_day_panel(plan, frames, trade_date=trade_date)
    destination.mkdir(parents=True, exist_ok=True)
    staging = destination / f".panel.{os.getpid()}.parquet"
    panel.to_parquet(staging, index=False)
    final = destination / "panel.parquet"
    os.replace(staging, final)
    receipt = {
        "trade_date": trade_date.isoformat(),
        "row_count": int(len(panel)),
        "column_count": int(len(plan.columns)),
        "input_hash": input_hash,
        "contract_hash": contract_hash,
        "feature_plan_hash": logical_hash(plan.manifest()),
        "panel_sha256": file_signature(final)["sha256"],
    }
    staging_marker = destination / f".marker.{os.getpid()}.json"
    staging_marker.write_bytes(canonical_json_bytes(receipt))
    os.replace(staging_marker, marker)
    return destination


def read_hot_day(hot_root: str | Path, trade_date: date) -> pd.DataFrame:
    destination = hot_day_path(hot_root, trade_date)
    if not (destination / HOT_DAY_MARKER).is_file():
        raise ContractError(f"{trade_date}: hot cache day is not complete")
    return pd.read_parquet(destination / "panel.parquet")


def dataset_cache_key(
    *,
    contract_hash: str,
    input_hash: str,
    candidate_id: str,
    feature_columns: Sequence[str],
    row_keys_hash: str,
    label_hash: str,
    weight_hash: str,
    group_hash: str | None,
    max_bin: int,
    missing_policy: str,
    lightgbm_version: str,
) -> str:
    """Binary Dataset identity: everything that changes the binned matrix."""

    return logical_hash({
        "schema": "open5m_330_lightgbm_dataset_v1",
        "contract_hash": contract_hash,
        "input_hash": input_hash,
        "candidate_id": candidate_id,
        "feature_columns": list(feature_columns),
        "row_keys_hash": row_keys_hash,
        "label_hash": label_hash,
        "weight_hash": weight_hash,
        "group_hash": group_hash,
        "max_bin": int(max_bin),
        "missing_policy": missing_policy,
        "lightgbm_version": lightgbm_version,
    })


def array_hash(values: Iterable[Any]) -> str:
    array = np.asarray(list(values))
    return hashlib.sha256(
        np.ascontiguousarray(array).tobytes() + str(array.dtype).encode("utf-8")
    ).hexdigest()


# --------------------------------------------------------------------------
# Labels, tradability and the no-lookahead 09:35 selection set
# --------------------------------------------------------------------------

LABEL_AUDIT_COLUMNS = (
    "stock_code", "common_universe", "halted", "new_listing",
    "entry_trade_present", "exit_trade_present", "entry_vwap", "exit_vwap",
    "raw_return", "no_long", "no_short", "label_valid", "exclusion_reason",
)
REFERENCE_COLUMNS = ("stock_code", "limit_up", "limit_down", "halted", "new_listing")
TRADE_COLUMNS = ("stock_code", "timestamp", "price", "volume")


def _window_bounds(window: Sequence[str], trade_date: date) -> tuple[pd.Timestamp, pd.Timestamp]:
    start, end, closed = window
    if closed != "left":
        raise ContractError("VWAP windows must be left-closed")
    stamp = pd.Timestamp(trade_date)
    return stamp + pd.Timedelta(start), stamp + pd.Timedelta(end)


def window_trades(
    trades: pd.DataFrame, *, trade_date: date, window: Sequence[str],
) -> pd.DataFrame:
    """Rows inside one half-open minute window."""

    missing = [name for name in TRADE_COLUMNS if name not in trades.columns]
    if missing:
        raise ContractError(f"trade table is missing columns: {missing}")
    stamps = pd.to_datetime(trades["timestamp"])
    start, end = _window_bounds(window, trade_date)
    inside = (stamps >= start) & (stamps < end)
    block = trades.loc[inside]
    if (block["volume"] < 0).any() or (block["price"] <= 0).any():
        raise ContractError("trade rows must carry positive prices and nonnegative volume")
    return block


def window_vwap(block: pd.DataFrame) -> pd.Series:
    """Volume-weighted price per stock; a zero-volume window has no price."""

    if block.empty:
        return pd.Series(dtype="float64")
    notional = block["price"].astype("float64") * block["volume"].astype("float64")
    grouped = pd.DataFrame({
        "stock_code": block["stock_code"].to_numpy(),
        "notional": notional.to_numpy(),
        "volume": block["volume"].astype("float64").to_numpy(),
    }).groupby("stock_code", sort=True).sum()
    traded = grouped["volume"] > 0
    return (grouped.loc[traded, "notional"] / grouped.loc[traded, "volume"]).astype("float64")


def compute_day_labels(
    contract: Open5m330Contract,
    *,
    trade_date: date,
    trades: pd.DataFrame,
    reference: pd.DataFrame,
    common_universe: Sequence[str],
) -> pd.DataFrame:
    """Raw VWAP label plus every per-stock audit column the study must keep."""

    label = contract.label
    missing = [name for name in REFERENCE_COLUMNS if name not in reference.columns]
    if missing:
        raise ContractError(f"reference table is missing columns: {missing}")
    universe = pd.Index(sorted(dict.fromkeys(common_universe)), name="stock_code")
    if len(universe) != len(list(common_universe)):
        raise ContractError(f"{trade_date}: common universe contains duplicate codes")
    if universe.empty:
        raise ContractError(f"{trade_date}: common universe is empty")
    reference_indexed = reference.drop_duplicates(subset=["stock_code"]).set_index("stock_code")
    if not universe.isin(reference_indexed.index).all():
        absent = sorted(set(universe) - set(reference_indexed.index))
        raise ContractError(f"{trade_date}: reference rows are missing for {absent[:5]}")
    reference_indexed = reference_indexed.reindex(universe)

    entry_block = window_trades(trades, trade_date=trade_date, window=label.entry_window)
    exit_block = window_trades(trades, trade_date=trade_date, window=label.exit_window)
    entry_vwap = window_vwap(entry_block).reindex(universe)
    exit_vwap = window_vwap(exit_block).reindex(universe)

    halted = reference_indexed["halted"].astype(bool).to_numpy()
    new_listing = reference_indexed["new_listing"].astype(bool).to_numpy()
    entry_present = entry_vwap.notna().to_numpy()
    exit_present = exit_vwap.notna().to_numpy()

    tolerance = float(label.limit_band_tolerance)
    limit_up = reference_indexed["limit_up"].astype("float64").to_numpy()
    limit_down = reference_indexed["limit_down"].astype("float64").to_numpy()
    no_long = _band_locked(entry_block, universe, limit_up, tolerance)
    no_short = _band_locked(entry_block, universe, limit_down, tolerance)
    no_long &= entry_present
    no_short &= entry_present

    with np.errstate(invalid="ignore", divide="ignore"):
        raw_return = exit_vwap.to_numpy() / entry_vwap.to_numpy() - 1.0
    label_valid = (~halted) & entry_present & exit_present & np.isfinite(raw_return)
    raw_return = np.where(label_valid, raw_return, np.nan)

    reasons = np.full(len(universe), "", dtype=object)
    reasons[halted] = "halted"
    reasons[(~halted) & (~entry_present)] = "no_entry_trade"
    reasons[(~halted) & entry_present & (~exit_present)] = "no_exit_trade"

    frame = pd.DataFrame({
        "stock_code": universe.to_numpy(),
        "common_universe": True,
        "halted": halted,
        "new_listing": new_listing,
        "entry_trade_present": entry_present,
        "exit_trade_present": exit_present,
        "entry_vwap": entry_vwap.to_numpy(),
        "exit_vwap": exit_vwap.to_numpy(),
        "raw_return": raw_return,
        "no_long": no_long,
        "no_short": no_short,
        "label_valid": label_valid,
        "exclusion_reason": reasons,
    })
    if list(frame.columns) != list(LABEL_AUDIT_COLUMNS):
        raise ContractError("label audit column order drifted")
    return frame


def _band_locked(
    entry_block: pd.DataFrame, universe: pd.Index, band: np.ndarray, tolerance: float,
) -> np.ndarray:
    """True when every entry-minute trade price sits on one price band."""

    locked = np.zeros(len(universe), dtype=bool)
    if entry_block.empty:
        return locked
    position = {code: index for index, code in enumerate(universe)}
    prices = entry_block["price"].astype("float64").to_numpy()
    codes = entry_block["stock_code"].to_numpy()
    seen = np.zeros(len(universe), dtype=bool)
    locked_working = np.ones(len(universe), dtype=bool)
    for code, price in zip(codes, prices, strict=True):
        index = position.get(code)
        if index is None:
            continue
        seen[index] = True
        if abs(price - band[index]) > tolerance:
            locked_working[index] = False
    locked[seen] = locked_working[seen]
    return locked


def selection_set(labels: pd.DataFrame) -> np.ndarray:
    """The 09:35 candidate母集: it must not depend on the 09:45 exit trade."""

    return (
        labels["common_universe"].to_numpy()
        & ~labels["halted"].to_numpy()
        & labels["entry_trade_present"].to_numpy()
    )


def tradable_mask(labels: pd.DataFrame, side: str) -> np.ndarray:
    """Direction exclusion applied after ranking, never before."""

    if side == "long":
        return ~labels["no_long"].to_numpy()
    if side == "short":
        return ~labels["no_short"].to_numpy()
    raise ContractError(f"unknown trading side: {side}")


def assert_daily_label_floor(
    contract: Open5m330Contract, labels: pd.DataFrame, *, trade_date: date,
    universe_size: int,
) -> int:
    """The day fails outright when valid labels fall below the frozen floor."""

    valid = int(labels["label_valid"].sum())
    floor = contract.label.minimum_valid_labels(universe_size)
    if valid < floor:
        raise ContractError(
            f"{trade_date}: valid labels {valid} are below the floor {floor} "
            f"for a common universe of {universe_size}"
        )
    return valid
