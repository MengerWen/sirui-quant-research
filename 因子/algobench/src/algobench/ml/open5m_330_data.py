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
from .weights import exponential_time_decay, trading_day_ages
from .open5m_330_contract import Open5m330Contract


OLD_BANK_SOURCE_ID = "old_factor_bank"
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


def old_bank_raw_column_count(contract: Open5m330Contract) -> int:
    """Columns the sealed panel must expose: the kept 258 plus the 30 excluded."""

    exclusions = contract.features.exclusions
    kept = next(
        source.expected_column_count for source in contract.features.sources
        if source.source_id == OLD_BANK_SOURCE_ID
    )
    return (
        kept
        + exclusions.both_directions_column_count
        + exclusions.single_direction_column_count
        + len(exclusions.diagnostic)
    )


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
            expected_raw = old_bank_raw_column_count(contract)
            if len(observed) != expected_raw:
                raise ContractError(
                    f"old factor panel must expose {expected_raw} columns "
                    f"(kept plus excluded), observed {len(observed)}"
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
    import pyarrow.parquet as pq
    metadata = {"engine_schema_version", "config_hash", "registry_hash", "scorer_registry_hash"}
    columns = [name for name in pq.ParquetFile(path).schema_arrow.names
               if name not in metadata and not name.startswith("diag__")]
    frame = pd.read_parquet(path, columns=columns)
    for old, canonical in (("date", "trade_date"), ("code", "stock_code")):
        if canonical in key_columns and canonical not in frame and old in frame:
            frame = frame.rename(columns={old: canonical})
    metadata = {"engine_schema_version", "config_hash", "registry_hash", "scorer_registry_hash"}
    frame = frame.drop(columns=[name for name in metadata if name in frame])
    missing = [column for column in key_columns if column not in frame.columns]
    if missing:
        raise ContractError(f"{path}: missing key columns {missing}")
    frame["stock_code"] = frame["stock_code"].astype(str).str.replace(r"\.(XSHE|XSHG)$", "", regex=True).str.zfill(6)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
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
        if not pd.to_datetime(frame["trade_date"]).dt.date.eq(trade_date).all():
            raise ContractError(f"{trade_date}/{source_id}: source contains foreign dates")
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
    marker = json.loads((destination / HOT_DAY_MARKER).read_text(encoding="utf-8"))
    if marker.get("panel_sha256") != file_signature(destination / "panel.parquet")["sha256"]:
        raise ContractError(f"{trade_date}: hot panel content hash mismatch")
    panel = pd.read_parquet(destination / "panel.parquet")
    if len(panel) != marker["row_count"]:
        raise ContractError(f"{trade_date}: hot panel row count mismatch")
    return panel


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
    """09:35 候选只用研究母集；后续成交与整日停牌标记不参与选股。"""

    return labels["common_universe"].to_numpy(dtype=bool)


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


# --------------------------------------------------------------------------
# Same-day robust transforms, soft compression and history sample weights
# --------------------------------------------------------------------------

SCALE_ABSOLUTE_FLOOR = 1.0e-12
SCALE_RELATIVE_MULTIPLIER = 1.0e-10
TRANSFORM_VERSION = "open5m_330_soft_robust_v1"


@dataclass(frozen=True)
class RobustScale:
    values: np.ndarray
    center: float | None
    scale: float | None
    scale_source: str | None
    constant: bool
    finite_count: int
    missing_count: int
    compressed_count: int


def soft_compress(values: np.ndarray, *, threshold: float) -> np.ndarray:
    """Compress the tails instead of clipping them.

    ``|z| <= threshold`` is untouched; beyond it the excess enters through
    ``log(1 + excess)``, so the order of extreme observations survives while
    their leverage does not.
    """

    array = np.asarray(values, dtype=np.float64)
    if threshold <= 0:
        raise ContractError("soft compression threshold must be positive")
    magnitude = np.abs(array)
    tail = magnitude > threshold
    output = array.copy()
    excess = magnitude[tail] - threshold
    output[tail] = np.sign(array[tail]) * (threshold + np.log1p(excess))
    return output


def robust_scale(
    raw: Sequence[float], *, threshold: float, compress: bool = True,
) -> RobustScale:
    """Median/MAD standardization with IQR and std fallbacks, NaN preserved."""

    values = np.asarray(raw, dtype=np.float64)
    if values.ndim != 1:
        raise ContractError("robust_scale expects one dimension")
    finite = np.isfinite(values)
    observed = values[finite]
    output = np.full(values.shape, np.nan, dtype=np.float64)
    if observed.size == 0:
        return RobustScale(output, None, None, None, True, 0, int(values.size), 0)
    center = float(np.median(observed))
    deviations = np.abs(observed - center)
    mad = float(np.median(deviations)) * 1.4826
    q25, q75 = np.quantile(observed, (0.25, 0.75), method="linear")
    iqr = float(q75 - q25) / 1.349
    std = float(np.std(observed, ddof=0))
    magnitude = float(np.max(np.abs(observed)))
    tolerance = max(SCALE_ABSOLUTE_FLOOR, SCALE_RELATIVE_MULTIPLIER * magnitude)
    scale: float | None = None
    source: str | None = None
    for candidate_source, candidate in (("mad", mad), ("iqr", iqr), ("std", std)):
        if np.isfinite(candidate) and candidate > tolerance:
            source, scale = candidate_source, float(candidate)
            break
    if scale is None:
        output[finite] = 0.0
        return RobustScale(
            output, center, None, None, True, int(finite.sum()),
            int((~finite).sum()), 0,
        )
    z = (observed - center) / scale
    compressed = int(np.count_nonzero(np.abs(z) > threshold))
    output[finite] = soft_compress(z, threshold=threshold) if compress else z
    return RobustScale(
        output, center, scale, source, False, int(finite.sum()),
        int((~finite).sum()), compressed,
    )


def standardize_day_features(
    contract: Open5m330Contract, panel: pd.DataFrame, columns: Sequence[str],
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Cross-sectional feature transform that never looks at the label."""

    threshold = contract.preprocessing.soft_compression_threshold
    matrix = np.empty((len(panel), len(columns)), dtype=np.float64)
    telemetry: list[dict[str, Any]] = []
    for index, column in enumerate(columns):
        result = robust_scale(panel[column].to_numpy(dtype=np.float64), threshold=threshold)
        matrix[:, index] = result.values
        telemetry.append({
            "column": column,
            "center": result.center,
            "scale": result.scale,
            "scale_source": result.scale_source,
            "constant": result.constant,
            "finite_count": result.finite_count,
            "missing_count": result.missing_count,
            "compressed_count": result.compressed_count,
        })
    return matrix, telemetry


def standardize_day_label(
    contract: Open5m330Contract, raw_return: Sequence[float],
    valid: Sequence[bool], *, trade_date: date,
) -> np.ndarray:
    """R1-R4 target: the same robust rule applied inside the valid-label set."""

    returns = np.asarray(raw_return, dtype=np.float64)
    mask = np.asarray(valid, dtype=bool)
    if returns.shape != mask.shape:
        raise ContractError("label and validity mask must align")
    if not mask.any():
        raise ContractError(f"{trade_date}: no valid labels to standardize")
    result = robust_scale(
        returns[mask], threshold=contract.preprocessing.soft_compression_threshold,
    )
    if result.constant:
        raise ContractError(
            f"{trade_date}: every valid raw return is identical"
        )
    output = np.full(returns.shape, np.nan, dtype=np.float64)
    output[mask] = result.values
    return output


def average_rank_percentile_label(
    raw_return: Sequence[float], valid: Sequence[bool], *, trade_date: date,
) -> np.ndarray:
    """R5 target: ``(average_rank(raw_return) - 0.5) / N`` inside the day."""

    returns = np.asarray(raw_return, dtype=np.float64)
    mask = np.asarray(valid, dtype=bool)
    if returns.shape != mask.shape:
        raise ContractError("label and validity mask must align")
    observed = returns[mask]
    if observed.size == 0:
        raise ContractError(f"{trade_date}: no valid labels to rank")
    if np.ptp(observed) == 0.0:
        raise ContractError(f"{trade_date}: every valid raw return is identical")
    ranks = _average_rank(observed)
    output = np.full(returns.shape, np.nan, dtype=np.float64)
    output[mask] = (ranks - 0.5) / float(observed.size)
    return output


def _average_rank(values: np.ndarray) -> np.ndarray:
    order = np.argsort(values, kind="stable")
    ranks = np.empty(values.size, dtype=np.float64)
    start = 0
    while start < values.size:
        end = start + 1
        while end < values.size and values[order[end]] == values[order[start]]:
            end += 1
        ranks[order[start:end]] = (start + 1 + end) / 2.0
        start = end
    return ranks


@dataclass(frozen=True)
class HistoryPolicySpec:
    history_id: str
    mode: str
    half_life: int | None
    window: int | None


def training_dates_for_policy(
    calendar: Sequence[date], policy: HistoryPolicySpec,
) -> tuple[date, ...]:
    """Trading days a policy admits, counted on the trading calendar."""

    ordered = tuple(calendar)
    if not ordered or ordered != tuple(sorted(set(ordered))):
        raise ContractError("the training calendar must be unique and increasing")
    if policy.mode == "full":
        return ordered
    if policy.mode == "rolling":
        if not policy.window:
            raise ContractError(f"{policy.history_id}: rolling policy needs a window")
        return ordered[-int(policy.window):]
    raise ContractError(f"unknown history mode: {policy.mode}")


def history_sample_weights(
    row_dates: Sequence[date],
    *,
    policy: HistoryPolicySpec,
    date_weight_alpha: float,
    calendar: Sequence[date],
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(included_mask, weights)`` normalized to mean one.

    ``w[i] ∝ N_t ** (-alpha) * decay(age_t)`` where ``N_t`` is the number of
    admitted rows on that trading day, counted after eligibility filtering.
    """

    dates = tuple(row_dates)
    if not dates:
        raise ContractError("sample weights need at least one row")
    admitted = training_dates_for_policy(calendar, policy)
    admitted_set = set(admitted)
    included = np.fromiter(
        (day in admitted_set for day in dates), dtype=bool, count=len(dates),
    )
    if not included.any():
        raise ContractError(f"{policy.history_id}: no training row survives the window")
    if date_weight_alpha < 0:
        raise ContractError("date_weight_alpha must be nonnegative")

    selected_dates = [day for day, keep in zip(dates, included, strict=True) if keep]
    ages = trading_day_ages(selected_dates, calendar=admitted)
    decay = exponential_time_decay(ages, half_life=policy.half_life)
    counts: dict[date, int] = {}
    for day in selected_dates:
        counts[day] = counts.get(day, 0) + 1
    cross_section = np.fromiter(
        (counts[day] for day in selected_dates), dtype=np.float64, count=len(selected_dates),
    )
    raw = np.power(cross_section, -float(date_weight_alpha)) * decay
    mean = float(raw.mean())
    if not np.isfinite(mean) or mean <= 0:
        raise ContractError(f"{policy.history_id}: sample weights do not normalize")
    weights = np.zeros(len(dates), dtype=np.float64)
    weights[included] = raw / mean
    return included, weights


def history_policy_from_method(method: Mapping[str, Any]) -> HistoryPolicySpec:
    return HistoryPolicySpec(
        history_id=str(method["history_id"]),
        mode=str(method["history_mode"]),
        half_life=method["history_half_life"],
        window=method["history_window"],
    )


def day_transform_cache_key(
    *, contract_hash: str, input_hash: str, trade_date: date,
) -> str:
    """Day transforms are shareable across folds; their identity is not."""

    return logical_hash({
        "schema": TRANSFORM_VERSION,
        "contract_hash": contract_hash,
        "input_hash": input_hash,
        "trade_date": trade_date.isoformat(),
    })


# --------------------------------------------------------------------------
# Labels from server-side window aggregates
#
# Aggregating both VWAP minutes inside the database keeps the study off the
# raw tick stream for 601 days.  The aggregate columns are the ones
# ``scripts/diagnose_label_soft_compression.py`` already proved against the
# server over exactly this date range.
# --------------------------------------------------------------------------

AGGREGATE_COLUMNS = (
    "stock_code", "entry_vwap", "entry_qty", "entry_min", "entry_max",
    "exit_vwap", "exit_qty", "limit_up", "limit_down", "daily_volume",
    "listing_session",
)


def window_aggregate_sql(contract: Open5m330Contract, trade_date: date) -> str:
    """One day of both VWAP minutes, aggregated in the database."""

    source = contract.label_source
    day = trade_date.isoformat()
    entry = contract.label.entry_window
    exit_window = contract.label.exit_window
    entry_predicate = (
        f"data_time >= '{day} {entry[0]}' AND data_time < '{day} {entry[1]}'"
    )
    exit_predicate = (
        f"data_time >= '{day} {exit_window[0]}' AND data_time < '{day} {exit_window[1]}'"
    )
    prefixes = ", ".join(f"'{item}'" for item in source.code_prefixes)

    def aggregates(prefix: str, predicate: str) -> str:
        return (
            f"SUM(IF({predicate}, price * qty, 0)) AS {prefix}_notional, "
            f"SUM(IF({predicate}, qty, 0)) AS {prefix}_qty, "
            f"MIN(IF({predicate}, price, NULL)) AS {prefix}_min, "
            f"MAX(IF({predicate}, price, NULL)) AS {prefix}_max"
        )

    return (
        f"SELECT code, {aggregates('entry', entry_predicate)}, "
        f"{aggregates('exit', exit_predicate)} "
        f"FROM {source.trade_table} "
        f"WHERE date = '{day}' AND LEFT(code, 1) IN ({prefixes}) "
        f"AND (({entry_predicate}) OR ({exit_predicate})) "
        "AND price > 0 AND qty > 0 "
        "GROUP BY code"
    )


def reference_sql(contract: Open5m330Contract, trade_date: date) -> str:
    """Limit prices, listing dates and the daily volume that marks a halt."""

    source = contract.label_source
    day = trade_date.isoformat()
    prefixes = ", ".join(f"'{item}'" for item in source.code_prefixes)
    return (
        "SELECT i.code, i.board_type, i.special_type, i.listed_date, "
        "i.de_listed_date, b.prev_close, b.limit_up, b.limit_down, "
        "b.volume AS daily_volume "
        f"FROM {source.instrument_table} i "
        f"LEFT JOIN {source.daily_bar_table} b "
        f"ON b.date = i.date AND b.code = i.code AND b.exchange = '{source.exchange}' "
        f"WHERE i.date = '{day}' AND i.exchange = '{source.exchange}' "
        f"AND LEFT(i.code, 1) IN ({prefixes}) "
        f"AND LENGTH(i.code) = {source.code_length}"
    )


def labels_from_window_aggregates(
    contract: Open5m330Contract,
    aggregates: pd.DataFrame,
    *,
    trade_date: date,
    common_universe: Sequence[str],
) -> pd.DataFrame:
    """Build the audit frame from pre-aggregated minute windows.

    The frame is column-identical to :func:`compute_day_labels`, so the two
    paths are interchangeable and the tick path stays available as the
    reference implementation the aggregates are checked against.
    """

    label = contract.label
    missing = [name for name in AGGREGATE_COLUMNS if name not in aggregates.columns]
    if missing:
        raise ContractError(f"{trade_date}: window aggregates lack {missing}")
    universe = pd.Index(sorted(dict.fromkeys(common_universe)), name="stock_code")
    if len(universe) != len(list(common_universe)):
        raise ContractError(f"{trade_date}: common universe contains duplicate codes")
    if universe.empty:
        raise ContractError(f"{trade_date}: common universe is empty")
    if aggregates["stock_code"].duplicated().any():
        raise ContractError(f"{trade_date}: duplicate aggregate stock keys")
    frame = aggregates.set_index("stock_code")
    if not universe.isin(frame.index).all():
        absent = sorted(set(universe) - set(frame.index))
        raise ContractError(f"{trade_date}: aggregates are missing {absent[:5]}")
    frame = frame.reindex(universe)

    entry_qty = frame["entry_qty"].astype("float64").fillna(0.0).to_numpy()
    exit_qty = frame["exit_qty"].astype("float64").fillna(0.0).to_numpy()
    entry_vwap = np.where(entry_qty > 0, frame["entry_vwap"].to_numpy(dtype="float64"), np.nan)
    exit_vwap = np.where(exit_qty > 0, frame["exit_vwap"].to_numpy(dtype="float64"), np.nan)
    entry_present = np.isfinite(entry_vwap)
    exit_present = np.isfinite(exit_vwap)
    daily_volume = frame["daily_volume"].astype("float64").to_numpy()
    halted = ~(daily_volume > 0)
    new_listing = (
        (frame["listing_session"].astype("float64").to_numpy() > 0)
        & (frame["listing_session"].astype("float64").to_numpy()
        <= contract.label_source.new_listing_sessions)
    )

    tolerance = float(label.limit_band_tolerance)
    limit_up = frame["limit_up"].astype("float64").to_numpy()
    limit_down = frame["limit_down"].astype("float64").to_numpy()
    known = (limit_up > 0) & (limit_down > 0)
    entry_min = frame["entry_min"].astype("float64").to_numpy()
    entry_max = frame["entry_max"].astype("float64").to_numpy()
    # Every print sits on the band exactly when the cheapest print is already
    # at the ceiling, or the dearest print is already at the floor.
    no_long = known & entry_present & (entry_min >= limit_up - tolerance) & (entry_max <= limit_up + tolerance)
    no_short = known & entry_present & (entry_max <= limit_down + tolerance) & (entry_min >= limit_down - tolerance)

    with np.errstate(invalid="ignore", divide="ignore"):
        raw_return = exit_vwap / entry_vwap - 1.0
    label_valid = (~halted) & entry_present & exit_present & np.isfinite(raw_return)
    raw_return = np.where(label_valid, raw_return, np.nan)

    reasons = np.full(len(universe), "", dtype=object)
    reasons[halted] = "halted"
    reasons[(~halted) & (~entry_present)] = "no_entry_trade"
    reasons[(~halted) & entry_present & (~exit_present)] = "no_exit_trade"

    return pd.DataFrame({
        "stock_code": universe.to_numpy(),
        "common_universe": True,
        "halted": halted,
        "new_listing": new_listing,
        "entry_trade_present": entry_present,
        "exit_trade_present": exit_present,
        "entry_vwap": entry_vwap,
        "exit_vwap": exit_vwap,
        "raw_return": raw_return,
        "no_long": no_long,
        "no_short": no_short,
        "label_valid": label_valid,
        "exclusion_reason": reasons,
    })
