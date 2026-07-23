"""Frozen calibration-week L1 turnover liquidity groups for 2026Q2."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import pandas as pd


LIQUIDITY_GROUP_SCHEMA_VERSION = "liquidity-group-2026q2-calibweek-v1"
CALIBRATION_DATES = (
    "2026-03-23",
    "2026-03-24",
    "2026-03-25",
    "2026-03-26",
    "2026-03-27",
)
EVALUATION_START = "2026-04-01"
EVALUATION_END = "2026-06-30"
OBSERVABLE_GROUPS = ("low", "mid", "high")


@dataclass(frozen=True)
class LiquidityGroupResult:
    membership: pd.DataFrame
    evaluation_mapping: pd.DataFrame
    q1: float
    q2: float
    group_counts: Mapping[str, int]
    input_hash: str
    membership_hash: str
    min_valid_dates: int
    min_group_size: int


@dataclass(frozen=True)
class LiquidityGroupArtifactPaths:
    membership: Path
    evaluation_mapping: Path
    manifest: Path


def build_liquidity_groups(
    turnover: pd.DataFrame,
    universe: pd.DataFrame,
    *,
    evaluation_dates: Sequence[str],
    min_valid_dates: int = 3,
    min_group_size: int = 30,
) -> LiquidityGroupResult:
    """Build deterministic low/mid/high groups without reading Q2 turnover."""

    if int(min_valid_dates) != min_valid_dates or not 1 <= int(min_valid_dates) <= 5:
        raise ValueError("min_valid_dates must be an integer in [1, 5]")
    if int(min_group_size) != min_group_size or int(min_group_size) <= 0:
        raise ValueError("min_group_size must be a positive integer")
    _require_columns(turnover, {"date", "code", "turnover_rate"}, "turnover")
    _require_columns(universe, {"date", "code"}, "universe")
    _reject_forbidden_columns(turnover.columns)
    _reject_forbidden_columns(universe.columns)

    turnover_work = turnover.copy()
    turnover_work["date"] = turnover_work["date"].map(_canonical_date)
    turnover_work["code"] = turnover_work["code"].astype("string").str.zfill(6)
    if turnover_work["date"].eq("").any():
        raise ValueError("turnover contains invalid dates")
    outside = sorted(set(turnover_work["date"]).difference(CALIBRATION_DATES))
    if outside:
        raise ValueError(
            "turnover contains rows outside the frozen calibration dates: "
            + ", ".join(outside)
        )
    if turnover_work.duplicated(["date", "code"]).any():
        raise ValueError("turnover requires unique date/code rows")
    turnover_work["turnover_rate"] = pd.to_numeric(
        turnover_work["turnover_rate"], errors="coerce"
    )

    universe_work = universe.copy()
    universe_work["date"] = universe_work["date"].map(_canonical_date)
    universe_work["code"] = universe_work["code"].astype("string").str.zfill(6)
    universe_work = universe_work.loc[universe_work["date"].isin(CALIBRATION_DATES)]
    if universe_work.duplicated(["date", "code"]).any():
        raise ValueError("universe requires unique date/code rows")
    observed_dates = tuple(sorted(universe_work["date"].unique()))
    if observed_dates != CALIBRATION_DATES:
        raise ValueError(
            "universe does not cover every frozen calibration date: "
            f"{observed_dates!r}"
        )
    eligible = pd.Series(True, index=universe_work.index, dtype="boolean")
    if "eligible" in universe_work:
        eligible &= universe_work["eligible"].fillna(False).astype("boolean")
    if "is_tradable" in universe_work:
        eligible &= universe_work["is_tradable"].fillna(False).astype("boolean")
    if "is_suspended" in universe_work:
        eligible &= ~universe_work["is_suspended"].fillna(True).astype("boolean")
    if "is_st" in universe_work:
        eligible &= ~universe_work["is_st"].fillna(True).astype("boolean")
    universe_work["eligible"] = eligible.fillna(False).astype(bool)

    valid_turnover = turnover_work.loc[
        turnover_work["turnover_rate"].notna()
        & np.isfinite(turnover_work["turnover_rate"])
        & turnover_work["turnover_rate"].ge(0.0),
        ["date", "code", "turnover_rate"],
    ]
    eligible_keys = universe_work.loc[universe_work["eligible"], ["date", "code"]]
    valid = valid_turnover.merge(
        eligible_keys,
        on=["date", "code"],
        how="inner",
        validate="one_to_one",
    )
    per_code = valid.groupby("code", sort=True)["turnover_rate"].agg(
        n_valid_dates="count",
        turnover_rate_median="median",
    )
    all_codes = pd.Index(sorted(universe_work["code"].astype(str).unique()), name="code")
    membership = per_code.reindex(all_codes).reset_index()
    membership["n_valid_dates"] = membership["n_valid_dates"].fillna(0).astype("int64")
    observable = membership["n_valid_dates"].ge(int(min_valid_dates))
    values = membership.loc[observable, "turnover_rate_median"]
    if values.empty:
        raise ValueError("no stock has the required calibration-day turnover coverage")
    q1, q2 = (float(value) for value in values.quantile([1.0 / 3.0, 2.0 / 3.0]))
    if not all(math.isfinite(value) for value in (q1, q2)) or q1 > q2:
        raise ValueError("liquidity group quantile boundaries are invalid")
    membership["liquidity_group"] = "unobservable"
    membership.loc[~observable, "turnover_rate_median"] = np.nan
    membership.loc[observable & membership["turnover_rate_median"].le(q1), "liquidity_group"] = "low"
    membership.loc[
        observable
        & membership["turnover_rate_median"].gt(q1)
        & membership["turnover_rate_median"].le(q2),
        "liquidity_group",
    ] = "mid"
    membership.loc[observable & membership["turnover_rate_median"].gt(q2), "liquidity_group"] = "high"
    membership["unobservable_reason"] = pd.NA
    membership.loc[~observable, "unobservable_reason"] = (
        "insufficient_valid_calibration_dates"
    )
    membership["calibration_start"] = CALIBRATION_DATES[0]
    membership["calibration_end"] = CALIBRATION_DATES[-1]
    membership = membership.sort_values("code", kind="mergesort").reset_index(drop=True)

    counts = {
        group: int(membership["liquidity_group"].eq(group).sum())
        for group in (*OBSERVABLE_GROUPS, "unobservable")
    }
    too_small = {
        group: count
        for group, count in counts.items()
        if group in OBSERVABLE_GROUPS and count < int(min_group_size)
    }
    if too_small:
        raise ValueError(
            f"each observable liquidity group requires at least {int(min_group_size)} stocks: "
            f"{too_small}"
        )

    days = tuple(sorted(dict.fromkeys(_canonical_date(value) for value in evaluation_dates)))
    if not days or any(not EVALUATION_START <= day <= EVALUATION_END for day in days):
        raise ValueError("evaluation_dates must be non-empty and inside frozen 2026Q2")
    mapping = pd.MultiIndex.from_product(
        [days, membership["code"].astype(str)], names=["date", "code"]
    ).to_frame(index=False)
    mapping = mapping.merge(
        membership[
            [
                "code",
                "liquidity_group",
                "turnover_rate_median",
                "n_valid_dates",
                "unobservable_reason",
            ]
        ],
        on="code",
        how="left",
        validate="many_to_one",
    ).sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
    input_hash = _frame_set_hash(
        {
            "turnover": turnover_work.sort_values(["date", "code"], kind="mergesort"),
            "universe": universe_work.sort_values(["date", "code"], kind="mergesort"),
        }
    )
    membership_hash = _frame_hash(membership)
    return LiquidityGroupResult(
        membership=membership,
        evaluation_mapping=mapping,
        q1=q1,
        q2=q2,
        group_counts=counts,
        input_hash=input_hash,
        membership_hash=membership_hash,
        min_valid_dates=int(min_valid_dates),
        min_group_size=int(min_group_size),
    )


def write_liquidity_group_artifacts(
    result: LiquidityGroupResult,
    root: str | Path,
    *,
    source_provenance: Mapping[str, object] | None = None,
) -> LiquidityGroupArtifactPaths:
    target = Path(root).expanduser().resolve()
    membership_path = target / "liquidity_group_2026q2_calibweek_v1.parquet"
    mapping_path = target / "liquidity_group_2026q2_dates_v1.parquet"
    manifest_path = target / "MANIFEST.json"
    _atomic_write_parquet(result.membership, membership_path)
    _atomic_write_parquet(result.evaluation_mapping, mapping_path)
    manifest = {
        "schema_version": LIQUIDITY_GROUP_SCHEMA_VERSION,
        "calibration_dates": list(CALIBRATION_DATES),
        "evaluation_start": EVALUATION_START,
        "evaluation_end": EVALUATION_END,
        "source_dataset": "locked_l1_turnover_rate",
        "return_labels_read": False,
        "min_valid_dates": result.min_valid_dates,
        "min_group_size": result.min_group_size,
        "q1": result.q1,
        "q2": result.q2,
        "group_counts": dict(result.group_counts),
        "input_hash": result.input_hash,
        "membership_hash": result.membership_hash,
        "membership_file": membership_path.name,
        "membership_file_sha256": _file_hash(membership_path),
        "evaluation_mapping_file": mapping_path.name,
        "evaluation_mapping_file_sha256": _file_hash(mapping_path),
    }
    if source_provenance is not None:
        manifest["turnover_reconstruction"] = dict(source_provenance)
    _atomic_write_text(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return LiquidityGroupArtifactPaths(
        membership=membership_path,
        evaluation_mapping=mapping_path,
        manifest=manifest_path,
    )


def _require_columns(frame: pd.DataFrame, required: set[str], label: str) -> None:
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise KeyError(f"{label} is missing columns: {missing}")


def _reject_forbidden_columns(columns: Sequence[object]) -> None:
    forbidden = [
        str(column)
        for column in columns
        if any(
            token in str(column).casefold()
            for token in ("return", "label", "target", "future", "ic")
        )
    ]
    if forbidden:
        raise ValueError(f"liquidity calibration contains forbidden columns: {forbidden}")


def _canonical_date(value: object) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(parsed) else pd.Timestamp(parsed).strftime("%Y-%m-%d")


def _frame_hash(frame: pd.DataFrame) -> str:
    canonical = frame.copy()
    for column in canonical.columns:
        if pd.api.types.is_float_dtype(canonical[column]):
            canonical[column] = canonical[column].map(
                lambda value: None if pd.isna(value) else format(float(value), ".17g")
            )
        else:
            canonical[column] = canonical[column].map(
                lambda value: None if pd.isna(value) else str(value)
            )
    payload = canonical.to_dict(orient="records")
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _frame_set_hash(frames: Mapping[str, pd.DataFrame]) -> str:
    encoded = json.dumps(
        {key: _frame_hash(value) for key, value in sorted(frames.items())},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False, compression="zstd")
    os.replace(temporary, path)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
