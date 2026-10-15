"""Leakage-safe date-versioned PLAN historical baseline artifacts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta
from functools import lru_cache
import hashlib
import heapq
import json
import math
import os
from pathlib import Path
import re
from typing import Mapping, Sequence
from uuid import uuid4

import numpy as np
import pandas as pd

from .liquidity_groups import CALIBRATION_DATES
from .paths import (
    hist_baseline_frozen_manifest_path,
    hist_baseline_frozen_path,
    hist_baseline_frozen_size_reference_path,
    hist_baseline_manifest_path,
    hist_baseline_path,
)
from .formal_evaluation_specs import FactorWindowSpec


HIST_BASELINE_SCHEMA_VERSION = "hist_baseline_v1"
HIST_OBSERVATION_SCHEMA_VERSION = "hist_observations_v1"
TRAIN_START = "2020-01-02"
TRAIN_END = "2022-12-31"
RESEARCH_START = "2020-01-02"
RESEARCH_END = "2026-07-01"
STOCK_CALIBRATION = "calib_histmed_stock"
LIQUIDITY_FALLBACK_CALIBRATION = "calib_histmed_liqfallback"
RESPONSE_HISTORY_CALIBRATION = "calib_histmed_response"
BASELINE_KINDS = ("activity", "cancel_intensity", "lifetime", "response_latency")
_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))",
    re.IGNORECASE,
)


def _normalise_baseline_kinds(values: Sequence[str]) -> tuple[str, ...]:
    selected = tuple(str(value).strip() for value in values)
    if not selected:
        raise ValueError("historical baseline kinds cannot be empty")
    if len(selected) != len(set(selected)):
        raise ValueError("historical baseline kinds contain duplicates")
    unknown = sorted(set(selected).difference(BASELINE_KINDS))
    if unknown:
        raise ValueError(
            "unsupported historical baseline kinds: " + ", ".join(unknown)
        )
    return tuple(kind for kind in BASELINE_KINDS if kind in selected)


def baseline_kind_statuses(
    included_kinds: Sequence[str],
) -> dict[str, dict[str, str]]:
    """Describe every supported kind without creating omitted placeholders."""

    included = set(_normalise_baseline_kinds(included_kinds))
    return {
        kind: (
            {"status": "included", "reason": "active_study_consumer"}
            if kind in included
            else {
                "status": "omitted",
                "reason": "no_active_study_consumer",
            }
        )
        for kind in BASELINE_KINDS
    }

# Fixed once for hist_baseline_v1.  The exact conditional median is stored
# separately; these bins provide a compact monotone CDF approximation.
LIFETIME_HISTOGRAM_EDGES_SECONDS = tuple(
    [0.0, *np.geomspace(1e-3, 3600.0, 63).astype("float64").tolist()]
)
RESPONSE_LATENCY_HISTOGRAM_EDGES_SECONDS = LIFETIME_HISTOGRAM_EDGES_SECONDS

CONDITION_COLUMNS = (
    "intraday_bucket",
    "side",
    "spread_bucket",
    "size_bucket",
    "bbo_bucket",
)
SIZE_REFERENCE_COLUMNS = (
    "stock_size_reference_qty",
    "group_size_reference_qty",
)
FROZEN_LOOKUP_MODE = "calibration_frozen_lookup_v1"

GENERAL_FALLBACK_LADDER = (
    (1, "stock_60s_side_spread_size_bbo"),
    (2, "liquidity_60s_side_spread_size_bbo"),
    (3, "liquidity_60s_side_spread"),
    (4, "liquidity_5m_side"),
    (5, "liquidity_window_side"),
    (6, "unavailable"),
)
RESPONSE_FALLBACK_LADDER = (
    (1, "liquidity_60s_side_spread_size_bbo_kind_direction_consistency"),
    (2, "liquidity_60s_side_spread_size_bbo_kind_direction"),
    (3, "liquidity_60s_side_spread_size_kind_direction"),
    (4, "liquidity_60s_side_spread_kind_direction"),
    # Level 5 deliberately retains the same registered key as level 4.  It is
    # a distinct preregistered identity and reuses the same aggregation.
    (5, "liquidity_60s_side_spread_kind_direction"),
    (6, "liquidity_5m_side_kind_direction"),
    (7, "liquidity_window_side_kind_direction"),
    (8, "unavailable"),
)

ACTIVITY_OBSERVATION_COLUMNS = {
    "date",
    "code",
    "liquidity_group",
    "intraday_bucket",
    "event_count",
    "bucket_seconds",
}
CANCEL_OBSERVATION_COLUMNS = {
    "date",
    "code",
    "liquidity_group",
    "order_id",
    "cancel_seq",
    "cancel_intensity",
    *CONDITION_COLUMNS,
}
LIFETIME_OBSERVATION_COLUMNS = {
    "date",
    "code",
    "liquidity_group",
    "order_id",
    "lifetime_seconds",
    *CONDITION_COLUMNS,
}
RESPONSE_LATENCY_OBSERVATION_COLUMNS = {
    "date",
    "code",
    "liquidity_group",
    "order_id",
    "response_seq",
    "response_kind",
    "response_direction",
    "response_latency_seconds",
    "action_consistency",
    *CONDITION_COLUMNS,
}

OBSERVATION_COLUMNS = {
    "activity": (
        "date", "code", "window", "liquidity_group", "intraday_bucket",
        "side", "spread_bucket", "size_bucket", "bbo_bucket",
        "event_count", "bucket_seconds",
    ),
    "cancel_intensity": (
        "date", "code", "window", "liquidity_group", "order_id",
        "cancel_seq", "intraday_bucket", "side", "spread_bucket",
        "size_bucket", "bbo_bucket", *SIZE_REFERENCE_COLUMNS,
        "cancel_intensity",
    ),
    "lifetime": (
        "date", "code", "window", "liquidity_group", "order_id",
        "intraday_bucket", "side", "spread_bucket", "size_bucket",
        "bbo_bucket", *SIZE_REFERENCE_COLUMNS, "lifetime_seconds",
    ),
    "response_latency": (
        "date", "code", "window", "liquidity_group", "order_id",
        "response_seq", "intraday_bucket", "side", "spread_bucket",
        "size_bucket", "bbo_bucket", *SIZE_REFERENCE_COLUMNS, "response_kind",
        "response_direction", "response_latency_seconds",
        "action_consistency",
    ),
}

HIST_OBSERVATION_PRIMITIVE_SCHEMA_VERSION = "hist_observation_primitives_v1"
HIST_OBSERVATION_PRIMITIVE_COLUMNS = {
    "activity": (
        "date", "code", "window", "intraday_bucket", "side",
        "spread_bucket", "size_bucket", "bbo_bucket", "event_count",
        "bucket_seconds",
    ),
    "cancel_intensity": (
        "date", "code", "window", "order_id", "cancel_seq",
        "intraday_bucket", "side", "_spread_ticks", "_qty", "_price_tick",
        "_best_bid_tick", "_best_ask_tick", "cancel_intensity",
    ),
    "lifetime": (
        "date", "code", "window", "order_id", "intraday_bucket", "side",
        "_spread_ticks", "_qty", "_price_tick", "_best_bid_tick",
        "_best_ask_tick", "lifetime_seconds",
    ),
    "response_latency": (
        "date", "code", "window", "order_id", "response_seq",
        "intraday_bucket", "side", "_spread_ticks", "_qty", "_price_tick",
        "_best_bid_tick", "_best_ask_tick", "response_kind",
        "response_direction", "response_latency_seconds", "action_consistency",
    ),
}

RESPONSE_STRENGTH_RULES = (
    ("own_bbo_aggressive_strength", "aggressive", "own_bbo_aggressive"),
    ("own_bbo_retreat_strength", "retreat", "own_bbo_retreat"),
    ("opponent_bbo_away_strength", "aggressive", "opponent_bbo_away"),
    ("opponent_bbo_toward_strength", "retreat", "opponent_bbo_toward"),
    ("queue_dilution_strength", "queue", "queue_dilution"),
    (
        "aggressive_trade_pressure_strength",
        "aggressive",
        "trade_pressure_aggressive",
    ),
    ("retreat_trade_pressure_strength", "retreat", "trade_pressure_retreat"),
    ("spread_narrowing_strength", "aggressive", "spread_narrowing"),
    ("spread_widening_strength", "retreat", "spread_widening"),
    (
        "aggressive_imbalance_flip_strength",
        "aggressive",
        "imbalance_flip_aggressive",
    ),
    (
        "retreat_imbalance_flip_strength",
        "retreat",
        "imbalance_flip_retreat",
    ),
    ("volatility_jump_strength", "retreat", "volatility_jump"),
)

BASE_COLUMNS = (
    "baseline_schema_version",
    "effective_date",
    "version_date",
    "code",
    "liquidity_group",
    "calibration",
    "history_observations",
    "fallback_level",
    "fallback_key_json",
    "n_observations",
    "n_events",
    "n_stock_days",
    "n_distinct_dates",
    "baseline_value",
)
ACTIVITY_BASELINE_COLUMNS = BASE_COLUMNS + (
    "intraday_bucket",
    "activity_rate_median",
)
CANCEL_BASELINE_COLUMNS = BASE_COLUMNS + (
    "order_id",
    "cancel_seq",
    *CONDITION_COLUMNS,
    "cancel_intensity_mean",
    "cancel_intensity_std",
)
LIFETIME_BASELINE_COLUMNS = BASE_COLUMNS + (
    "order_id",
    *CONDITION_COLUMNS,
    "lifetime_median_seconds",
    "lifetime_hist_counts_json",
)
RESPONSE_LATENCY_BASELINE_COLUMNS = BASE_COLUMNS + (
    "order_id",
    "response_seq",
    *CONDITION_COLUMNS,
    "response_kind",
    "response_direction",
    "consistency_bucket",
    "response_latency_median_seconds",
    "response_latency_hist_counts_json",
)

FROZEN_BASELINE_EXTRA_COLUMNS = (
    "lookup_mode",
    "record_type",
    "time_bucket_5m",
)
FROZEN_SIZE_REFERENCE_COLUMNS = (
    "lookup_mode",
    "reference_scope",
    "version_date",
    "code",
    "liquidity_group",
    "side",
    "size_reference_qty",
)


@dataclass(frozen=True)
class BaselineBuildConfig:
    """Pre-output sufficiency rules; every selected rule is written to manifest."""

    min_stock_activity_days: int = 3
    min_group_activity_days: int = 100
    min_stock_condition_observations: int = 50
    min_group_condition_observations: int = 200
    min_stock_activity_distinct_dates: int = 3
    min_group_activity_distinct_dates: int = 3
    min_stock_condition_distinct_dates: int = 3
    min_group_condition_distinct_dates: int = 3
    train_start: str = TRAIN_START
    train_end: str = TRAIN_END
    research_start: str = RESEARCH_START
    research_end: str = RESEARCH_END

    def __post_init__(self) -> None:
        for name in (
            "min_stock_activity_days",
            "min_group_activity_days",
            "min_stock_condition_observations",
            "min_group_condition_observations",
            "min_stock_activity_distinct_dates",
            "min_group_activity_distinct_dates",
            "min_stock_condition_distinct_dates",
            "min_group_condition_distinct_dates",
        ):
            value = int(getattr(self, name))
            if value <= 0 or float(value) != float(getattr(self, name)):
                raise ValueError(f"{name} must be a positive integer")
            object.__setattr__(self, name, value)
        dates = {
            name: pd.Timestamp(getattr(self, name)).date().isoformat()
            for name in ("train_start", "train_end", "research_start", "research_end")
        }
        if dates["train_start"] > dates["train_end"]:
            raise ValueError("train_start cannot be after train_end")
        if dates["research_start"] > dates["research_end"]:
            raise ValueError("research_start cannot be after research_end")
        for name, value in dates.items():
            object.__setattr__(self, name, value)


@dataclass(frozen=True)
class HistoricalBaselineResult:
    activity: pd.DataFrame
    cancel_intensity: pd.DataFrame
    lifetime: pd.DataFrame
    response_latency: pd.DataFrame
    config: BaselineBuildConfig

    def bundle_for(self, *, date: str, code: str) -> dict[str, pd.DataFrame]:
        day = pd.Timestamp(date).date().isoformat()
        stock = str(code).zfill(6)
        return {
            kind: frame.loc[
                frame["effective_date"].eq(day) & frame["code"].eq(stock)
            ].reset_index(drop=True)
            for kind, frame in self.frames().items()
        }

    def frames(self) -> dict[str, pd.DataFrame]:
        return {
            "activity": self.activity,
            "cancel_intensity": self.cancel_intensity,
            "lifetime": self.lifetime,
            "response_latency": self.response_latency,
        }


@dataclass(frozen=True)
class HistoricalObservationResult:
    """Selected window-bound, outcome-free calibration observation tables."""

    activity: pd.DataFrame
    cancel_intensity: pd.DataFrame
    lifetime: pd.DataFrame
    response_latency: pd.DataFrame
    window_spec: FactorWindowSpec
    included_kinds: tuple[str, ...] = BASELINE_KINDS

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "included_kinds", _normalise_baseline_kinds(self.included_kinds)
        )

    def frames(self) -> dict[str, pd.DataFrame]:
        frames = {
            "activity": self.activity,
            "cancel_intensity": self.cancel_intensity,
            "lifetime": self.lifetime,
            "response_latency": self.response_latency,
        }
        return {kind: frames[kind] for kind in self.included_kinds}


@dataclass(frozen=True)
class HistoricalObservationPrimitives:
    """Small causal rows emitted during the one formal stock-day replay."""

    activity: pd.DataFrame
    cancel_intensity: pd.DataFrame
    lifetime: pd.DataFrame
    response_latency: pd.DataFrame
    window_spec: FactorWindowSpec
    included_kinds: tuple[str, ...] = BASELINE_KINDS

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "included_kinds", _normalise_baseline_kinds(self.included_kinds)
        )

    def frames(self) -> dict[str, pd.DataFrame]:
        frames = {
            "activity": self.activity,
            "cancel_intensity": self.cancel_intensity,
            "lifetime": self.lifetime,
            "response_latency": self.response_latency,
        }
        return {kind: frames[kind] for kind in self.included_kinds}


def empty_hist_observation_primitives(
    window_spec: FactorWindowSpec,
    *,
    included_kinds: Sequence[str] = BASELINE_KINDS,
) -> HistoricalObservationPrimitives:
    selected = _normalise_baseline_kinds(included_kinds)
    frames = {
        kind: pd.DataFrame(columns=columns)
        for kind, columns in HIST_OBSERVATION_PRIMITIVE_COLUMNS.items()
    }
    return HistoricalObservationPrimitives(
        activity=frames["activity"],
        cancel_intensity=frames["cancel_intensity"],
        lifetime=frames["lifetime"],
        response_latency=frames["response_latency"],
        window_spec=window_spec,
        included_kinds=selected,
    )


def window_bucket_boundaries(
    window_spec: FactorWindowSpec,
    *,
    bucket_seconds: int,
) -> tuple[tuple[time, time], ...]:
    """Return left-closed buckets clipped to the registered evidence window."""

    seconds = int(bucket_seconds)
    if seconds <= 0 or float(seconds) != float(bucket_seconds):
        raise ValueError("bucket_seconds must be a positive integer")
    anchor = datetime.combine(pd.Timestamp("2000-01-01").date(), window_spec.evidence_start)
    finish = datetime.combine(
        pd.Timestamp("2000-01-01").date(), window_spec.evidence_end_exclusive
    )
    boundaries: list[tuple[time, time]] = []
    cursor = anchor
    while cursor < finish:
        end = min(cursor + timedelta(seconds=seconds), finish)
        boundaries.append((cursor.time(), end.time()))
        cursor = end
    return tuple(boundaries)


def build_hist_observations(
    event_prestate: pd.DataFrame,
    lifecycle: pd.DataFrame,
    market_impacts: pd.DataFrame,
    liquidity_membership: pd.DataFrame,
    *,
    window_spec: FactorWindowSpec,
    included_kinds: Sequence[str] = BASELINE_KINDS,
) -> HistoricalObservationResult:
    """Build normalized observations from one replay's causal derived tables.

    Inputs may contain several calibration stock-days, but are filtered to the
    registered factor window.  The producer deliberately accepts no label or
    return table and rejects outcome-looking columns on every input surface.
    """

    primitives = build_hist_observation_primitives(
        event_prestate,
        lifecycle,
        market_impacts,
        window_spec=window_spec,
        included_kinds=included_kinds,
    )
    return finalize_hist_observation_primitives(
        primitives,
        liquidity_membership,
    )


def build_hist_observation_primitives(
    event_prestate: pd.DataFrame,
    lifecycle: pd.DataFrame,
    market_impacts: pd.DataFrame,
    *,
    window_spec: FactorWindowSpec,
    included_kinds: Sequence[str] = BASELINE_KINDS,
) -> HistoricalObservationPrimitives:
    """Derive compact rows while event pre-state and lifecycle are in memory."""

    selected = _normalise_baseline_kinds(included_kinds)
    required_inputs = [
        ("event_prestate", event_prestate),
        ("lifecycle", lifecycle),
    ]
    if "response_latency" in selected:
        required_inputs.append(("market_impacts", market_impacts))
    for name, frame in required_inputs:
        if not isinstance(frame, pd.DataFrame):
            raise TypeError(f"{name} must be a pandas DataFrame")
        _reject_forbidden_observation_columns(frame, name)
    events = _prepare_event_observation_source(event_prestate, window_spec)
    builders = {
        "activity": lambda: _build_activity_observations(events, window_spec),
        "cancel_intensity": lambda: _build_cancel_observations(
            events, window_spec
        ),
        "lifetime": lambda: _build_lifetime_observations(
            lifecycle, events, window_spec
        ),
        "response_latency": lambda: _build_response_observations(
            market_impacts, events, window_spec
        ),
    }
    normalized = {
        kind: (
            builders[kind]()
            .loc[:, HIST_OBSERVATION_PRIMITIVE_COLUMNS[kind]]
            .reset_index(drop=True)
            if kind in selected
            else pd.DataFrame(columns=HIST_OBSERVATION_PRIMITIVE_COLUMNS[kind])
        )
        for kind in BASELINE_KINDS
    }
    return HistoricalObservationPrimitives(
        activity=normalized["activity"],
        cancel_intensity=normalized["cancel_intensity"],
        lifetime=normalized["lifetime"],
        response_latency=normalized["response_latency"],
        window_spec=window_spec,
        included_kinds=selected,
    )


def finalize_hist_observation_primitives(
    primitives: HistoricalObservationPrimitives,
    liquidity_membership: pd.DataFrame,
) -> HistoricalObservationResult:
    """Attach the frozen groups and compute cross-day size references once."""

    if not isinstance(primitives, HistoricalObservationPrimitives):
        raise TypeError("primitives must be HistoricalObservationPrimitives")
    if not isinstance(liquidity_membership, pd.DataFrame):
        raise TypeError("liquidity_membership must be a pandas DataFrame")
    _reject_forbidden_observation_columns(
        liquidity_membership, "liquidity_membership"
    )
    groups = _prepare_liquidity_membership(liquidity_membership)
    raw_frames = {
        kind: _attach_liquidity_group(frame.copy(), groups)
        for kind, frame in primitives.frames().items()
    }
    selected_finalized = _encode_observation_conditions(
        raw_frames, primitives.window_spec
    )
    finalized = {
        kind: selected_finalized.get(
            kind, pd.DataFrame(columns=OBSERVATION_COLUMNS[kind])
        )
        for kind in BASELINE_KINDS
    }
    for kind, frame in selected_finalized.items():
        _validate_observation_output(kind, frame, primitives.window_spec)
    return HistoricalObservationResult(
        activity=finalized["activity"],
        cancel_intensity=finalized["cancel_intensity"],
        lifetime=finalized["lifetime"],
        response_latency=finalized["response_latency"],
        window_spec=primitives.window_spec,
        included_kinds=primitives.included_kinds,
    )


def write_hist_observations(
    result: HistoricalObservationResult,
    root: str | Path,
    *,
    source_revision: str | None = None,
    liquidity_membership_hash: str | None = None,
) -> tuple[Path, ...]:
    """Atomically publish parquet tables and their schema/hash/count manifest."""

    target = Path(root).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    tables: dict[str, dict[str, object]] = {}
    for kind, frame in result.frames().items():
        _validate_observation_output(kind, frame, result.window_spec)
        path = target / f"{kind}.parquet"
        temporary = target / f".{kind}-{uuid4().hex[:12]}.tmp.parquet"
        try:
            frame.to_parquet(temporary, index=False)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        file_hash = _file_sha256(path)
        tables[kind] = {
            "path": path.name,
            "row_count": int(len(frame)),
            "columns": list(frame.columns),
            "dtypes": {column: str(dtype) for column, dtype in frame.dtypes.items()},
            "sha256": file_hash,
            "logical_hash": _observation_frame_hash(frame),
        }
        written.append(path)
    minute_buckets = window_bucket_boundaries(result.window_spec, bucket_seconds=60)
    response_buckets = window_bucket_boundaries(
        result.window_spec, bucket_seconds=300
    )
    manifest = {
        "schema_version": HIST_OBSERVATION_SCHEMA_VERSION,
        "status": "complete",
        "return_labels_read": False,
        "factor_window_id": result.window_spec.window_id,
        "factor_window_token": result.window_spec.output_token,
        "factor_window_spec_hash": result.window_spec.spec_hash,
        "evidence_start": result.window_spec.evidence_start.isoformat(),
        "evidence_end_exclusive": result.window_spec.evidence_end_exclusive.isoformat(),
        "minute_bucket_count": len(minute_buckets),
        "response_bucket_seconds": 300,
        "response_bucket_count": len(response_buckets),
        "response_bucket_end_exclusive": [
            end.isoformat() for _, end in response_buckets
        ],
        "liquidity_membership_hash": liquidity_membership_hash,
        "source_revision": source_revision,
        "baseline_kinds": list(result.included_kinds),
        "excluded_baseline_kinds": [
            kind for kind in BASELINE_KINDS if kind not in result.included_kinds
        ],
        "baseline_kind_status": baseline_kind_statuses(result.included_kinds),
        "tables": tables,
    }
    manifest["observation_bundle_hash"] = _stable_mapping_hash(manifest)
    manifest_path = target / "MANIFEST.json"
    temporary_manifest = target / f".manifest-{uuid4().hex[:12]}.tmp"
    try:
        temporary_manifest.write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary_manifest, manifest_path)
    finally:
        temporary_manifest.unlink(missing_ok=True)
    written.append(manifest_path)
    return tuple(written)


@dataclass(frozen=True)
class BaselineKindWriteSummary:
    """Small per-kind metadata retained after the large frames are released."""

    kind: str
    paths: tuple[Path, ...]
    row_counts: Mapping[str, int]
    version_dates: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class _IndexedBaselineDay:
    """One effective-date bundle with a one-time kind/code row index."""

    frames: Mapping[str, pd.DataFrame]
    positions_by_kind_code: Mapping[str, Mapping[str, np.ndarray]]

    def bundle_for(self, stock: str) -> dict[str, pd.DataFrame]:
        selected: dict[str, pd.DataFrame] = {}
        for kind, frame in self.frames.items():
            positions = self.positions_by_kind_code[kind].get(stock)
            if positions is None:
                selected[kind] = frame.iloc[0:0].copy().reset_index(drop=True)
            else:
                selected[kind] = frame.iloc[positions].reset_index(drop=True)
        return selected


class _MedianAccumulator:
    def __init__(self) -> None:
        self.lower: list[float] = []
        self.upper: list[float] = []
        self.count = 0
        self.event_count = 0
        self.distinct_dates: set[str] = set()
        self.stock_days: set[tuple[str, str]] = set()
        self.version_date: str | None = None

    def add(
        self,
        value: float,
        date: str,
        *,
        code: str | None = None,
        event_count: int = 1,
    ) -> None:
        number = _non_negative(value, "historical value")
        if not self.lower or number <= -self.lower[0]:
            heapq.heappush(self.lower, -number)
        else:
            heapq.heappush(self.upper, number)
        if len(self.lower) > len(self.upper) + 1:
            heapq.heappush(self.upper, -heapq.heappop(self.lower))
        elif len(self.upper) > len(self.lower):
            heapq.heappush(self.lower, -heapq.heappop(self.upper))
        self.count += 1
        self.event_count += int(event_count)
        self.distinct_dates.add(str(date))
        self.stock_days.add((str(code or ""), str(date)))
        self.version_date = date

    @property
    def median(self) -> float:
        if not self.count:
            raise ValueError("median requires historical observations")
        if len(self.lower) == len(self.upper):
            return (-self.lower[0] + self.upper[0]) / 2.0
        return -self.lower[0]


class _MomentAccumulator:
    def __init__(self) -> None:
        self.count = 0
        self.event_count = 0
        self.distinct_dates: set[str] = set()
        self.stock_days: set[tuple[str, str]] = set()
        self.mean = 0.0
        self.m2 = 0.0
        self.version_date: str | None = None

    def add(
        self, value: float, date: str, *, code: str | None = None
    ) -> None:
        number = _non_negative(value, "cancel_intensity")
        self.count += 1
        self.event_count += 1
        self.distinct_dates.add(str(date))
        self.stock_days.add((str(code or ""), str(date)))
        delta = number - self.mean
        self.mean += delta / self.count
        self.m2 += delta * (number - self.mean)
        self.version_date = date

    @property
    def std(self) -> float:
        return math.sqrt(max(self.m2 / self.count, 0.0)) if self.count else math.nan


class _LifetimeAccumulator:
    def __init__(self) -> None:
        self.median_state = _MedianAccumulator()
        self.histogram = np.zeros(
            len(LIFETIME_HISTOGRAM_EDGES_SECONDS) - 1, dtype="int64"
        )

    @property
    def count(self) -> int:
        return self.median_state.count

    @property
    def version_date(self) -> str | None:
        return self.median_state.version_date

    @property
    def median(self) -> float:
        return self.median_state.median

    @property
    def event_count(self) -> int:
        return self.median_state.event_count

    @property
    def distinct_dates(self) -> set[str]:
        return self.median_state.distinct_dates

    @property
    def stock_days(self) -> set[tuple[str, str]]:
        return self.median_state.stock_days

    def add(
        self, value: float, date: str, *, code: str | None = None
    ) -> None:
        number = _non_negative(value, "lifetime_seconds")
        self.median_state.add(number, date, code=code)
        position = int(
            np.searchsorted(LIFETIME_HISTOGRAM_EDGES_SECONDS, number, side="right") - 1
        )
        position = min(max(position, 0), len(self.histogram) - 1)
        self.histogram[position] += 1


class _ResponseLatencyAccumulator:
    def __init__(self) -> None:
        self.median_state = _MedianAccumulator()
        self.histogram = np.zeros(
            len(RESPONSE_LATENCY_HISTOGRAM_EDGES_SECONDS) - 1, dtype="int64"
        )

    @property
    def count(self) -> int:
        return self.median_state.count

    @property
    def version_date(self) -> str | None:
        return self.median_state.version_date

    @property
    def median(self) -> float:
        return self.median_state.median

    @property
    def event_count(self) -> int:
        return self.median_state.event_count

    @property
    def distinct_dates(self) -> set[str]:
        return self.median_state.distinct_dates

    @property
    def stock_days(self) -> set[tuple[str, str]]:
        return self.median_state.stock_days

    def add(
        self, value: float, date: str, *, code: str | None = None
    ) -> None:
        number = _non_negative(value, "response_latency_seconds")
        self.median_state.add(number, date, code=code)
        position = int(
            np.searchsorted(
                RESPONSE_LATENCY_HISTOGRAM_EDGES_SECONDS, number, side="right"
            )
            - 1
        )
        position = min(max(position, 0), len(self.histogram) - 1)
        self.histogram[position] += 1


def build_hist_baselines(
    activity_observations: pd.DataFrame,
    cancel_observations: pd.DataFrame,
    lifetime_observations: pd.DataFrame,
    *,
    response_observations: pd.DataFrame | None = None,
    config: BaselineBuildConfig | None = None,
) -> HistoricalBaselineResult:
    """Build causal baselines for every observed target context."""

    cfg = config or BaselineBuildConfig()
    response_source = (
        response_observations
        if response_observations is not None
        else pd.DataFrame(columns=sorted(RESPONSE_LATENCY_OBSERVATION_COLUMNS))
    )
    return HistoricalBaselineResult(
        activity=build_hist_baseline_kind(
            "activity", activity_observations, config=cfg
        ),
        cancel_intensity=build_hist_baseline_kind(
            "cancel_intensity", cancel_observations, config=cfg
        ),
        lifetime=build_hist_baseline_kind(
            "lifetime", lifetime_observations, config=cfg
        ),
        response_latency=build_hist_baseline_kind(
            "response_latency", response_source, config=cfg
        ),
        config=cfg,
    )


def build_hist_baseline_kind(
    kind: str,
    observations: pd.DataFrame,
    *,
    config: BaselineBuildConfig | None = None,
) -> pd.DataFrame:
    """Build one independent baseline kind so other observations can be released."""

    if kind not in BASELINE_KINDS:
        raise ValueError(f"unsupported historical baseline kind: {kind!r}")
    cfg = config or BaselineBuildConfig()
    required_columns = {
        "activity": ACTIVITY_OBSERVATION_COLUMNS,
        "cancel_intensity": CANCEL_OBSERVATION_COLUMNS,
        "lifetime": LIFETIME_OBSERVATION_COLUMNS,
        "response_latency": RESPONSE_LATENCY_OBSERVATION_COLUMNS,
    }[kind]
    frame = _prepare_observations(observations, required_columns, kind)
    if kind == "activity":
        _validate_activity_units(frame)
    elif kind == "cancel_intensity":
        _validate_non_negative_column(frame, "cancel_intensity")
    elif kind == "lifetime":
        _validate_non_negative_column(frame, "lifetime_seconds")
    else:
        frame["consistency_bucket"] = frame["action_consistency"].map(
            response_consistency_bucket
        )
        _validate_non_negative_column(frame, "response_latency_seconds")
        _validate_response_observations(frame)

    dates = sorted(set(frame["date"]))
    dates = [
        day for day in dates if cfg.research_start <= day <= cfg.research_end
    ]
    if kind == "activity":
        stock_state: dict[tuple[object, ...], _MedianAccumulator] = {}
        group_state: dict[tuple[object, ...], _MedianAccumulator] = {}
        rows: list[dict[str, object]] = []
        for day in dates:
            day_frame = frame.loc[frame["date"].eq(day)]
            rows.extend(
                _activity_targets(
                    day_frame,
                    day,
                    stock_state,
                    group_state,
                    cfg,
                )
            )
            if cfg.train_start <= day <= cfg.train_end:
                _add_activity_history(
                    day_frame, day, stock_state, group_state
                )
        return pd.DataFrame(rows, columns=ACTIVITY_BASELINE_COLUMNS)

    if kind in {"cancel_intensity", "lifetime"}:
        condition_states: tuple[dict[tuple[object, ...], object], ...] = (
            {}, {}, {}, {}, {}
        )
        condition_rows: list[dict[str, object]] = []
        for day in dates:
            day_frame = frame.loc[frame["date"].eq(day)]
            condition_rows.extend(
                _condition_targets(
                    day_frame,
                    day,
                    condition_states,
                    cfg,
                    kind=kind,
                )
            )
            if cfg.train_start <= day <= cfg.train_end:
                _add_condition_history(
                    day_frame,
                    day,
                    condition_states,
                    kind=kind,
                )
        columns = (
            CANCEL_BASELINE_COLUMNS
            if kind == "cancel_intensity"
            else LIFETIME_BASELINE_COLUMNS
        )
        return pd.DataFrame(condition_rows, columns=columns)

    response_states: tuple[
        dict[tuple[object, ...], _ResponseLatencyAccumulator], ...
    ] = ({}, {}, {}, {}, {}, {}, {})
    response_rows: list[dict[str, object]] = []
    for day in dates:
        day_frame = frame.loc[frame["date"].eq(day)]
        response_rows.extend(
            _response_targets(
                day_frame,
                day,
                response_states,
                cfg,
            )
        )
        if cfg.train_start <= day <= cfg.train_end:
            _add_response_history(day_frame, day, response_states)
    return pd.DataFrame(
        response_rows,
        columns=RESPONSE_LATENCY_BASELINE_COLUMNS,
    )


def build_frozen_hist_baseline_kind(
    kind: str,
    observations: pd.DataFrame,
    *,
    config: BaselineBuildConfig,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build a calibration-only lookup table for unseen evaluation events.

    Unlike :func:`build_hist_baseline_kind`, this production form never needs
    target-period event identities.  It freezes every sufficient registered
    condition distribution from the training interval and resolves the ladder
    against causal event pre-state at evaluation time.
    """

    if kind not in BASELINE_KINDS:
        raise ValueError(f"unsupported historical baseline kind: {kind!r}")
    required_columns = {
        "activity": ACTIVITY_OBSERVATION_COLUMNS,
        "cancel_intensity": CANCEL_OBSERVATION_COLUMNS,
        "lifetime": LIFETIME_OBSERVATION_COLUMNS,
        "response_latency": RESPONSE_LATENCY_OBSERVATION_COLUMNS,
    }[kind]
    frame = _prepare_observations(observations, required_columns, kind)
    frame = frame.loc[
        frame["date"].between(config.train_start, config.train_end)
    ].reset_index(drop=True)
    if frame.empty:
        raise ValueError(
            f"{kind} has no observations inside the frozen training interval"
        )
    if kind == "activity":
        _validate_activity_units(frame)
    elif kind == "cancel_intensity":
        _validate_non_negative_column(frame, "cancel_intensity")
    elif kind == "lifetime":
        _validate_non_negative_column(frame, "lifetime_seconds")
    else:
        frame["consistency_bucket"] = frame["action_consistency"].map(
            response_consistency_bucket
        )
        _validate_non_negative_column(frame, "response_latency_seconds")
        _validate_response_observations(frame)

    rows: list[dict[str, object]] = []
    if kind == "activity":
        stock_state: dict[tuple[object, ...], _MedianAccumulator] = {}
        group_state: dict[tuple[object, ...], _MedianAccumulator] = {}
        for day in sorted(frame["date"].unique()):
            _add_activity_history(
                frame.loc[frame["date"].eq(day)],
                str(day),
                stock_state,
                group_state,
            )
        for key, accumulator in sorted(stock_state.items(), key=lambda item: repr(item[0])):
            if not _coverage_passes(
                accumulator,
                min_count=config.min_stock_activity_days,
                min_dates=config.min_stock_activity_distinct_dates,
            ):
                continue
            code, minute = key
            rows.append(
                _frozen_lookup_row(
                    accumulator,
                    config=config,
                    code=str(code),
                    liquidity_group="",
                    calibration=STOCK_CALIBRATION,
                    fallback_level=1,
                    fallback_key={"code": code, "time_bucket_60s": minute},
                    baseline_value=accumulator.median,
                    intraday_bucket=int(minute),
                    activity_rate_median=accumulator.median,
                )
            )
        for key, accumulator in sorted(group_state.items(), key=lambda item: repr(item[0])):
            if not _coverage_passes(
                accumulator,
                min_count=1,
                min_dates=config.min_group_activity_distinct_dates,
                min_stock_days=config.min_group_activity_days,
            ):
                continue
            group, minute = key
            rows.append(
                _frozen_lookup_row(
                    accumulator,
                    config=config,
                    code="",
                    liquidity_group=str(group),
                    calibration=LIQUIDITY_FALLBACK_CALIBRATION,
                    fallback_level=2,
                    fallback_key={
                        "liquidity_group": group,
                        "time_bucket_60s": minute,
                    },
                    baseline_value=accumulator.median,
                    intraday_bucket=int(minute),
                    activity_rate_median=accumulator.median,
                )
            )
    elif kind in {"cancel_intensity", "lifetime"}:
        states: tuple[dict[tuple[object, ...], object], ...] = ({}, {}, {}, {}, {})
        for day in sorted(frame["date"].unique()):
            _add_condition_history(
                frame.loc[frame["date"].eq(day)],
                str(day),
                states,
                kind=kind,
            )
        for level, state in enumerate(states, start=1):
            for key, accumulator in sorted(state.items(), key=lambda item: repr(item[0])):
                is_stock = level == 1
                if not _coverage_passes(
                    accumulator,
                    min_count=(
                        config.min_stock_condition_observations
                        if is_stock
                        else config.min_group_condition_observations
                    ),
                    min_dates=(
                        config.min_stock_condition_distinct_dates
                        if is_stock
                        else config.min_group_condition_distinct_dates
                    ),
                ):
                    continue
                identity = GENERAL_FALLBACK_LADDER[level - 1][1]
                decoded = _decode_general_lookup_key(level, key)
                baseline = (
                    accumulator.mean
                    if kind == "cancel_intensity"
                    else accumulator.median
                )
                values: dict[str, object] = {
                    **decoded,
                    "calibration": (
                        STOCK_CALIBRATION
                        if is_stock
                        else LIQUIDITY_FALLBACK_CALIBRATION
                    ),
                    "fallback_level": level,
                    "fallback_key": {
                        "identity": identity,
                        "values": list(key),
                    },
                    "baseline_value": baseline,
                }
                if kind == "cancel_intensity":
                    values.update(
                        cancel_intensity_mean=baseline,
                        cancel_intensity_std=accumulator.std,
                    )
                else:
                    values.update(
                        lifetime_median_seconds=baseline,
                        lifetime_hist_counts_json=json.dumps(
                            accumulator.histogram.tolist(), separators=(",", ":")
                        ),
                    )
                rows.append(
                    _frozen_lookup_row(
                        accumulator,
                        config=config,
                        **values,
                    )
                )
        for key, accumulator in sorted(states[-1].items(), key=lambda item: repr(item[0])):
            if _coverage_passes(
                accumulator,
                min_count=config.min_group_condition_observations,
                min_dates=config.min_group_condition_distinct_dates,
            ):
                continue
            group, side = key
            values = dict(
                code="",
                liquidity_group=group,
                side=side,
                calibration=LIQUIDITY_FALLBACK_CALIBRATION,
                fallback_level=6,
                fallback_key={"identity": "unavailable", "values": []},
                baseline_value=math.nan,
            )
            if kind == "cancel_intensity":
                values.update(
                    cancel_intensity_mean=math.nan,
                    cancel_intensity_std=math.nan,
                )
            else:
                values.update(
                    lifetime_median_seconds=math.nan,
                    lifetime_hist_counts_json=json.dumps(
                        np.zeros_like(accumulator.histogram).tolist(),
                        separators=(",", ":"),
                    ),
                )
            rows.append(
                _frozen_lookup_row(accumulator, config=config, **values)
            )
    else:
        states: tuple[dict[tuple[object, ...], _ResponseLatencyAccumulator], ...] = (
            {}, {}, {}, {}, {}, {}, {}
        )
        for day in sorted(frame["date"].unique()):
            _add_response_history(frame.loc[frame["date"].eq(day)], str(day), states)
        for level, state in enumerate(states, start=1):
            for key, accumulator in sorted(state.items(), key=lambda item: repr(item[0])):
                if not _coverage_passes(
                    accumulator,
                    min_count=config.min_group_condition_observations,
                    min_dates=config.min_group_condition_distinct_dates,
                ):
                    continue
                decoded = _decode_response_lookup_key(level, key)
                rows.append(
                    _frozen_lookup_row(
                        accumulator,
                        config=config,
                        **decoded,
                        calibration=RESPONSE_HISTORY_CALIBRATION,
                        fallback_level=level,
                        fallback_key={
                            "identity": RESPONSE_FALLBACK_LADDER[level - 1][1],
                            "values": list(key),
                        },
                        baseline_value=accumulator.median,
                        response_latency_median_seconds=accumulator.median,
                        response_latency_hist_counts_json=json.dumps(
                            accumulator.histogram.tolist(), separators=(",", ":")
                        ),
                    )
                )
        for key, accumulator in sorted(states[-1].items(), key=lambda item: repr(item[0])):
            if _coverage_passes(
                accumulator,
                min_count=config.min_group_condition_observations,
                min_dates=config.min_group_condition_distinct_dates,
            ):
                continue
            group, side, response_kind, response_direction = key
            rows.append(
                _frozen_lookup_row(
                    accumulator,
                    config=config,
                    code="",
                    liquidity_group=group,
                    side=side,
                    response_kind=response_kind,
                    response_direction=response_direction,
                    calibration=RESPONSE_HISTORY_CALIBRATION,
                    fallback_level=8,
                    fallback_key={"identity": "unavailable", "values": []},
                    baseline_value=math.nan,
                    response_latency_median_seconds=math.nan,
                    response_latency_hist_counts_json=json.dumps(
                        np.zeros_like(accumulator.histogram).tolist(),
                        separators=(",", ":"),
                    ),
                )
            )

    baseline = pd.DataFrame(rows)
    if baseline.empty:
        raise ValueError(f"{kind} produced no sufficient frozen lookup rows")
    baseline = baseline.sort_values(
        ["fallback_level", "code", "liquidity_group", "intraday_bucket", "side"],
        kind="mergesort",
    ).reset_index(drop=True)
    references = _frozen_size_references(frame)
    return baseline, references


def _frozen_lookup_row(
    accumulator: object,
    *,
    config: BaselineBuildConfig,
    code: str = "",
    liquidity_group: str = "",
    calibration: str,
    fallback_level: int,
    fallback_key: Mapping[str, object],
    baseline_value: float,
    **values: object,
) -> dict[str, object]:
    version = getattr(accumulator, "version_date", None)
    if version is None or str(version) >= config.research_start:
        raise AssertionError("frozen baseline must be strictly prior to evaluation")
    row: dict[str, object] = {
        "baseline_schema_version": HIST_BASELINE_SCHEMA_VERSION,
        "lookup_mode": FROZEN_LOOKUP_MODE,
        "record_type": "baseline",
        "effective_date": config.research_start,
        "version_date": str(version),
        "code": str(code).zfill(6) if str(code) else "",
        "liquidity_group": str(liquidity_group),
        "calibration": calibration,
        "history_observations": int(accumulator.count),
        "fallback_level": int(fallback_level),
        "fallback_key_json": json.dumps(
            dict(fallback_key),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        "n_observations": int(accumulator.count),
        "n_events": int(getattr(accumulator, "event_count", accumulator.count)),
        "n_stock_days": len(getattr(accumulator, "stock_days", ())),
        "n_distinct_dates": len(getattr(accumulator, "distinct_dates", ())),
        "baseline_value": float(baseline_value),
        "intraday_bucket": -1,
        "time_bucket_5m": -1,
        "side": "",
        "spread_bucket": -1,
        "size_bucket": -1,
        "bbo_bucket": -1,
    }
    row.update(values)
    return row


def _decode_general_lookup_key(
    level: int, key: tuple[object, ...]
) -> dict[str, object]:
    if level == 1:
        code, minute, side, spread, size, bbo = key
        return dict(code=code, liquidity_group="", intraday_bucket=minute, side=side,
                    spread_bucket=spread, size_bucket=size, bbo_bucket=bbo)
    if level == 2:
        group, minute, side, spread, size, bbo = key
        return dict(code="", liquidity_group=group, intraday_bucket=minute, side=side,
                    spread_bucket=spread, size_bucket=size, bbo_bucket=bbo)
    if level == 3:
        group, minute, side, spread = key
        return dict(code="", liquidity_group=group, intraday_bucket=minute, side=side,
                    spread_bucket=spread)
    if level == 4:
        group, bucket, side = key
        return dict(code="", liquidity_group=group, time_bucket_5m=bucket, side=side)
    group, side = key
    return dict(code="", liquidity_group=group, side=side)


def _decode_response_lookup_key(
    level: int, key: tuple[object, ...]
) -> dict[str, object]:
    if level == 1:
        group, minute, side, spread, size, bbo, kind, direction, consistency = key
        return dict(code="", liquidity_group=group, intraday_bucket=minute, side=side,
                    spread_bucket=spread, size_bucket=size, bbo_bucket=bbo,
                    response_kind=kind, response_direction=direction,
                    consistency_bucket=consistency)
    if level == 2:
        group, minute, side, spread, size, bbo, kind, direction = key
        return dict(code="", liquidity_group=group, intraday_bucket=minute, side=side,
                    spread_bucket=spread, size_bucket=size, bbo_bucket=bbo,
                    response_kind=kind, response_direction=direction)
    if level == 3:
        group, minute, side, spread, size, kind, direction = key
        return dict(code="", liquidity_group=group, intraday_bucket=minute, side=side,
                    spread_bucket=spread, size_bucket=size, response_kind=kind,
                    response_direction=direction)
    if level in {4, 5}:
        group, minute, side, spread, kind, direction = key
        return dict(code="", liquidity_group=group, intraday_bucket=minute, side=side,
                    spread_bucket=spread, response_kind=kind,
                    response_direction=direction)
    if level == 6:
        group, bucket, side, kind, direction = key
        return dict(code="", liquidity_group=group, time_bucket_5m=bucket, side=side,
                    response_kind=kind, response_direction=direction)
    group, side, kind, direction = key
    return dict(code="", liquidity_group=group, side=side, response_kind=kind,
                response_direction=direction)


def _frozen_size_references(frame: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    version = str(frame["date"].max())
    for scope, key_columns, value_column in (
        ("stock", ["code", "side"], "stock_size_reference_qty"),
        ("liquidity", ["liquidity_group", "side"], "group_size_reference_qty"),
    ):
        if value_column not in frame:
            continue
        source = frame.loc[:, [*key_columns, value_column]].copy()
        source[value_column] = pd.to_numeric(source[value_column], errors="coerce")
        source = source.loc[np.isfinite(source[value_column]) & source[value_column].gt(0)]
        for key, values in source.groupby(key_columns, sort=True, dropna=False):
            token = key if isinstance(key, tuple) else (key,)
            unique = values[value_column].drop_duplicates()
            if len(unique) != 1:
                raise ValueError(f"{scope} size reference is not frozen within its key")
            identity = dict(zip(key_columns, token))
            rows.append(
                {
                    "lookup_mode": FROZEN_LOOKUP_MODE,
                    "reference_scope": scope,
                    "version_date": version,
                    "code": str(identity.get("code", "")).zfill(6)
                    if identity.get("code") else "",
                    "liquidity_group": str(identity.get("liquidity_group", "")),
                    "side": str(identity["side"]),
                    "size_reference_qty": float(unique.iloc[0]),
                }
            )
    return pd.DataFrame(rows, columns=FROZEN_SIZE_REFERENCE_COLUMNS)


def write_hist_baselines(
    result: HistoricalBaselineResult,
    *,
    output_root: str | Path,
    window_spec: FactorWindowSpec | None = None,
) -> tuple[Path, ...]:
    """Write one immutable baseline partition and manifest per effective date."""

    if not isinstance(result, HistoricalBaselineResult):
        raise TypeError("result must be HistoricalBaselineResult")
    summaries = tuple(
        write_hist_baseline_kind(
            frame,
            kind=kind,
            output_root=output_root,
            window_spec=window_spec,
        )
        for kind, frame in result.frames().items()
    )
    manifest_paths = write_hist_baseline_manifests(
        summaries,
        config=result.config,
        output_root=output_root,
        window_spec=window_spec,
    )
    paths_by_kind_date = {
        (summary.kind, path.parent.name.split("=", 1)[1]): path
        for summary in summaries
        for path in summary.paths
    }
    manifests_by_date = {
        path.parent.name.split("=", 1)[1]: path for path in manifest_paths
    }
    written: list[Path] = []
    for day in sorted(manifests_by_date):
        for kind in BASELINE_KINDS:
            path = paths_by_kind_date.get((kind, day))
            if path is not None:
                written.append(path)
        written.append(manifests_by_date[day])
    return tuple(written)


def write_hist_baseline_kind(
    frame: pd.DataFrame,
    *,
    kind: str,
    output_root: str | Path,
    window_spec: FactorWindowSpec | None = None,
) -> BaselineKindWriteSummary:
    """Write one kind's partitions without retaining any other kind in memory."""

    if kind not in BASELINE_KINDS:
        raise ValueError(f"unsupported historical baseline kind: {kind!r}")
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("historical baseline frame must be a pandas DataFrame")
    required = {"effective_date", "version_date"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise KeyError(f"historical baseline {kind} missing columns: {missing}")
    root = Path(output_root).expanduser().resolve()
    dates = sorted(frame["effective_date"].astype(str).unique())
    paths: list[Path] = []
    row_counts: dict[str, int] = {}
    version_dates: dict[str, tuple[str, ...]] = {}
    for day in dates:
        subset = frame.loc[
            frame["effective_date"].astype(str).eq(day)
        ].reset_index(drop=True)
        if subset.empty:
            continue
        if window_spec is not None:
            _require_window_spec(window_spec)
            subset["factor_window_id"] = window_spec.window_id
            subset["factor_window_token"] = window_spec.output_token
            subset["factor_window_spec_hash"] = window_spec.spec_hash
        path = hist_baseline_path(
            root,
            day,
            kind,
            window_token=(
                window_spec.output_token if window_spec is not None else None
            ),
        )
        _atomic_write_parquet(subset, path)
        paths.append(path)
        row_counts[day] = int(len(subset))
        version_dates[day] = tuple(
            sorted(set(subset["version_date"].astype(str)))
        )
    return BaselineKindWriteSummary(
        kind=kind,
        paths=tuple(paths),
        row_counts=row_counts,
        version_dates=version_dates,
    )


def write_hist_baseline_manifests(
    summaries: tuple[BaselineKindWriteSummary, ...],
    *,
    config: BaselineBuildConfig,
    output_root: str | Path,
    window_spec: FactorWindowSpec | None = None,
) -> tuple[Path, ...]:
    """Finalize manifests after every selected independent kind was written."""

    if not isinstance(config, BaselineBuildConfig):
        raise TypeError("config must be BaselineBuildConfig")
    kinds = [summary.kind for summary in summaries]
    selected_kinds = _normalise_baseline_kinds(kinds)
    if len(kinds) != len(set(kinds)) or set(kinds) != set(selected_kinds):
        raise ValueError("baseline manifests require one summary per selected kind")
    root = Path(output_root).expanduser().resolve()
    all_dates = sorted(
        {
            day
            for summary in summaries
            for day in summary.row_counts
        }
    )
    summary_by_kind = {summary.kind: summary for summary in summaries}
    written: list[Path] = []
    for day in all_dates:
        row_counts = {
            kind: int(summary_by_kind[kind].row_counts[day])
            for kind in selected_kinds
            if day in summary_by_kind[kind].row_counts
        }
        version_dates = sorted(
            {
                version
                for kind in selected_kinds
                for version in summary_by_kind[kind].version_dates.get(
                    day, ()
                )
            }
        )
        manifest_path = hist_baseline_manifest_path(
            root,
            day,
            window_token=(
                window_spec.output_token if window_spec is not None else None
            ),
        )
        payload = {
            "schema_version": HIST_BASELINE_SCHEMA_VERSION,
            "effective_date": day,
            "version_dates": version_dates,
            "strict_prior_day": True,
            "train_start": config.train_start,
            "train_end": config.train_end,
            "return_labels_read": False,
            "baseline_kinds": list(selected_kinds),
            "excluded_baseline_kinds": [
                kind for kind in BASELINE_KINDS if kind not in selected_kinds
            ],
            "baseline_kind_status": baseline_kind_statuses(selected_kinds),
            "row_counts": row_counts,
            "config": asdict(config),
            "fallback_ladders": {
                "general": [
                    {"level": level, "identity": identity}
                    for level, identity in GENERAL_FALLBACK_LADDER
                ],
                **(
                    {
                        "response": [
                            {"level": level, "identity": identity}
                            for level, identity in RESPONSE_FALLBACK_LADDER
                        ]
                    }
                    if "response_latency" in selected_kinds
                    else {}
                ),
            },
        }
        payload["fallback_ladder_hash"] = _stable_mapping_hash(
            payload["fallback_ladders"]
        )
        if window_spec is not None:
            _require_window_spec(window_spec)
            payload.update(
                {
                    "factor_window_id": window_spec.window_id,
                    "factor_window_token": window_spec.output_token,
                    "factor_window_spec_hash": window_spec.spec_hash,
                }
            )
        _atomic_write_json(payload, manifest_path)
        written.append(manifest_path)
    return tuple(written)


def write_frozen_hist_baseline_kind(
    frame: pd.DataFrame,
    size_references: pd.DataFrame,
    *,
    kind: str,
    output_root: str | Path,
    window_spec: FactorWindowSpec,
) -> tuple[Path, Path]:
    """Atomically write one calibration-only lookup and its size references."""

    if kind not in BASELINE_KINDS:
        raise ValueError(f"unsupported historical baseline kind: {kind!r}")
    _require_window_spec(window_spec)
    if frame.empty:
        raise ValueError(f"frozen historical baseline {kind} cannot be empty")
    baseline = frame.copy()
    references = size_references.copy()
    for value in (baseline, references):
        value["factor_window_id"] = window_spec.window_id
        value["factor_window_token"] = window_spec.output_token
        value["factor_window_spec_hash"] = window_spec.spec_hash
    path = hist_baseline_frozen_path(
        output_root, kind, window_token=window_spec.output_token
    )
    reference_path = hist_baseline_frozen_size_reference_path(
        output_root, kind, window_token=window_spec.output_token
    )
    _atomic_write_parquet(baseline, path)
    _atomic_write_parquet(references, reference_path)
    return path, reference_path


def write_frozen_hist_baseline_manifest(
    *,
    output_root: str | Path,
    window_spec: FactorWindowSpec,
    config: BaselineBuildConfig,
    artifacts: Mapping[str, tuple[Path, Path]],
) -> Path:
    """Publish the lookup manifest after every selected kind exists."""

    selected_kinds = _normalise_baseline_kinds(tuple(artifacts))
    if set(artifacts) != set(selected_kinds):
        raise ValueError("frozen baseline manifest has duplicate or invalid kinds")
    tables: dict[str, object] = {}
    for kind in selected_kinds:
        baseline_path, reference_path = artifacts[kind]
        baseline = pd.read_parquet(baseline_path)
        references = pd.read_parquet(reference_path)
        tables[kind] = {
            "baseline_file": baseline_path.name,
            "baseline_sha256": _file_sha256(baseline_path),
            "baseline_rows": int(len(baseline)),
            "size_reference_file": reference_path.name,
            "size_reference_sha256": _file_sha256(reference_path),
            "size_reference_rows": int(len(references)),
            "version_dates": sorted(set(baseline["version_date"].astype(str))),
        }
    payload = {
        "schema_version": HIST_BASELINE_SCHEMA_VERSION,
        "lookup_mode": FROZEN_LOOKUP_MODE,
        "status": "complete",
        "strict_prior_day": True,
        "target_period_observations_read": False,
        "return_labels_read": False,
        "train_start": config.train_start,
        "train_end": config.train_end,
        "evaluation_start": config.research_start,
        "evaluation_end": config.research_end,
        "config": asdict(config),
        "baseline_kinds": list(selected_kinds),
        "excluded_baseline_kinds": [
            kind for kind in BASELINE_KINDS if kind not in selected_kinds
        ],
        "baseline_kind_status": baseline_kind_statuses(selected_kinds),
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
        "fallback_ladders": {
            "general": [
                {"level": level, "identity": identity}
                for level, identity in GENERAL_FALLBACK_LADDER
            ],
            **(
                {
                    "response": [
                        {"level": level, "identity": identity}
                        for level, identity in RESPONSE_FALLBACK_LADDER
                    ]
                }
                if "response_latency" in selected_kinds
                else {}
            ),
        },
        "tables": tables,
    }
    payload["fallback_ladder_hash"] = _stable_mapping_hash(
        payload["fallback_ladders"]
    )
    payload["bundle_hash"] = _stable_mapping_hash(payload)
    path = hist_baseline_frozen_manifest_path(
        output_root, window_token=window_spec.output_token
    )
    _atomic_write_json(payload, path)
    return path


def load_hist_baseline_bundle(
    output_root: str | Path,
    *,
    date: str,
    code: str,
    window_spec: FactorWindowSpec | None = None,
    required_kinds: Sequence[str] | None = None,
) -> dict[str, pd.DataFrame]:
    """Load the current stock-day slice without treating missing kinds as zeros."""

    if required_kinds is not None and len(required_kinds) == 0:
        return {}
    day = pd.Timestamp(date).date().isoformat()
    stock = str(code).zfill(6)
    selected_kinds = (
        BASELINE_KINDS
        if required_kinds is None
        else _normalise_baseline_kinds(required_kinds)
    )
    day_bundle = _load_hist_baseline_day(
        str(Path(output_root).expanduser().resolve()),
        day,
        window_spec.window_id if window_spec is not None else "",
        window_spec.output_token if window_spec is not None else "",
        window_spec.spec_hash if window_spec is not None else "",
    )
    selected = {
        kind: frame
        for kind, frame in day_bundle.bundle_for(stock).items()
        if kind in selected_kinds
    }
    if selected:
        return selected
    if window_spec is None:
        return selected
    return _load_frozen_hist_baseline_bundle(
        Path(output_root).expanduser().resolve(),
        day=day,
        stock=stock,
        window_spec=window_spec,
        required_kinds=selected_kinds,
    )


def _load_frozen_hist_baseline_bundle(
    output_root: Path,
    *,
    day: str,
    stock: str,
    window_spec: FactorWindowSpec,
    required_kinds: Sequence[str],
) -> dict[str, pd.DataFrame]:
    frames, references = _load_frozen_hist_baseline_store(
        str(output_root),
        window_spec.window_id,
        window_spec.output_token,
        window_spec.spec_hash,
    )
    if not frames:
        return {}
    selected_kinds = _normalise_baseline_kinds(required_kinds)
    missing = sorted(set(selected_kinds).difference(frames))
    if missing:
        raise ValueError(
            "frozen historical baseline manifest is missing required kinds: "
            + ", ".join(missing)
        )
    group = _frozen_liquidity_group(str(output_root), day, stock)
    result: dict[str, pd.DataFrame] = {}
    for kind in selected_kinds:
        frame = frames[kind]
        level = pd.to_numeric(frame["fallback_level"], errors="coerce")
        keep = (
            (level.eq(1) & frame["code"].astype(str).str.zfill(6).eq(stock))
            | (level.gt(1) & frame["liquidity_group"].astype(str).eq(group))
        )
        selected = frame.loc[keep].copy().reset_index(drop=True)
        selected["effective_date"] = day
        selected["code"] = stock
        selected["target_liquidity_group"] = group
        ref = references.get(kind, pd.DataFrame())
        stock_refs: dict[str, float] = {}
        group_refs: dict[str, float] = {}
        if not ref.empty:
            stock_rows = ref.loc[
                ref["reference_scope"].astype(str).eq("stock")
                & ref["code"].astype(str).str.zfill(6).eq(stock)
            ]
            group_rows = ref.loc[
                ref["reference_scope"].astype(str).eq("liquidity")
                & ref["liquidity_group"].astype(str).eq(group)
            ]
            stock_refs = {
                str(row.side): float(row.size_reference_qty)
                for row in stock_rows.itertuples(index=False)
            }
            group_refs = {
                str(row.side): float(row.size_reference_qty)
                for row in group_rows.itertuples(index=False)
            }
        selected.attrs.update(
            {
                "lookup_mode": FROZEN_LOOKUP_MODE,
                "target_date": day,
                "target_code": stock,
                "target_liquidity_group": group,
                "stock_size_references": stock_refs,
                "group_size_references": group_refs,
            }
        )
        result[kind] = selected
    return result


@lru_cache(maxsize=8)
def _load_frozen_hist_baseline_store(
    output_root: str,
    window_id: str,
    window_token: str,
    window_spec_hash: str,
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    manifest_path = hist_baseline_frozen_manifest_path(
        output_root, window_token=window_token
    )
    if not manifest_path.exists():
        return {}, {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = {
        "status": "complete",
        "lookup_mode": FROZEN_LOOKUP_MODE,
        "factor_window_id": window_id,
        "factor_window_token": window_token,
        "factor_window_spec_hash": window_spec_hash,
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f"frozen historical baseline manifest {key} mismatch")
    frames: dict[str, pd.DataFrame] = {}
    references: dict[str, pd.DataFrame] = {}
    tables = manifest.get("tables")
    if not isinstance(tables, Mapping):
        raise ValueError("frozen historical baseline manifest table inventory mismatch")
    selected_kinds = _normalise_baseline_kinds(tuple(tables))
    if (
        manifest.get("baseline_kinds") != list(selected_kinds)
        or manifest.get("excluded_baseline_kinds")
        != [kind for kind in BASELINE_KINDS if kind not in selected_kinds]
        or manifest.get("baseline_kind_status")
        != baseline_kind_statuses(selected_kinds)
    ):
        raise ValueError("frozen historical baseline kind inventory mismatch")
    for kind in selected_kinds:
        baseline_path = hist_baseline_frozen_path(
            output_root, kind, window_token=window_token
        )
        reference_path = hist_baseline_frozen_size_reference_path(
            output_root, kind, window_token=window_token
        )
        entry = tables[kind]
        if (
            not baseline_path.exists()
            or not reference_path.exists()
            or _file_sha256(baseline_path) != entry.get("baseline_sha256")
            or _file_sha256(reference_path) != entry.get("size_reference_sha256")
        ):
            raise ValueError(f"frozen historical baseline {kind} hash mismatch")
        frame = pd.read_parquet(baseline_path)
        ref = pd.read_parquet(reference_path)
        _validate_window_columns(
            frame,
            window_id=window_id,
            window_token=window_token,
            window_spec_hash=window_spec_hash,
            label=f"frozen historical baseline {kind}",
        )
        if not ref.empty:
            _validate_window_columns(
                ref,
                window_id=window_id,
                window_token=window_token,
                window_spec_hash=window_spec_hash,
                label=f"frozen historical size references {kind}",
            )
        frames[kind] = frame
        references[kind] = ref
    return frames, references


@lru_cache(maxsize=4)
def _load_frozen_liquidity_mapping(output_root: str) -> pd.DataFrame:
    path = (
        Path(output_root)
        / "calibration"
        / "liquidity"
        / "liquidity_group_2026q2_dates_v1.parquet"
    )
    if not path.exists():
        raise FileNotFoundError(f"missing frozen Q2 liquidity mapping: {path}")
    frame = pd.read_parquet(path, columns=["date", "code", "liquidity_group"])
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.date.astype(str)
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    if frame["date"].eq("NaT").any() or frame.duplicated(["date", "code"]).any():
        raise ValueError("frozen Q2 liquidity mapping has invalid or duplicate keys")
    return frame.set_index(["date", "code"]).sort_index()


@lru_cache(maxsize=4)
def _load_frozen_liquidity_membership(output_root: str) -> pd.DataFrame:
    path = (
        Path(output_root)
        / "calibration"
        / "liquidity"
        / "liquidity_group_2026q2_calibweek_v1.parquet"
    )
    if not path.exists():
        raise FileNotFoundError(
            f"missing frozen calibration-week liquidity membership: {path}"
        )
    frame = pd.read_parquet(path, columns=["code", "liquidity_group"])
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    if frame["code"].duplicated().any():
        raise ValueError(
            "frozen calibration-week liquidity membership has duplicate codes"
        )
    return frame.set_index("code").sort_index()


def _frozen_liquidity_group(output_root: str, day: str, stock: str) -> str:
    if day in CALIBRATION_DATES:
        membership = _load_frozen_liquidity_membership(output_root)
        try:
            value = membership.loc[stock, "liquidity_group"]
        except KeyError as exc:
            raise ValueError(
                "missing frozen calibration-week liquidity membership for "
                f"{day}/{stock}"
            ) from exc
        if isinstance(value, pd.Series) or pd.isna(value):
            raise ValueError(
                f"ambiguous frozen calibration-week liquidity group for {stock}"
            )
        return str(value)

    mapping = _load_frozen_liquidity_mapping(output_root)
    try:
        value = mapping.loc[(day, stock), "liquidity_group"]
    except KeyError as exc:
        dates = mapping.index.get_level_values("date")
        codes = mapping.index.get_level_values("code")
        if day in dates and stock not in codes:
            # Stocks entering the evaluation universe after the calibration
            # week have no frozen turnover history by construction.
            return "unobservable"
        raise ValueError(
            f"missing frozen liquidity group for evaluation target {day}/{stock}"
        ) from exc
    if isinstance(value, pd.Series) or pd.isna(value):
        raise ValueError(f"ambiguous frozen liquidity group for {day}/{stock}")
    return str(value)


@lru_cache(maxsize=16)
def _load_hist_baseline_day(
    output_root: str,
    day: str,
    window_id: str = "",
    window_token: str = "",
    window_spec_hash: str = "",
) -> _IndexedBaselineDay:
    """Read and index each effective-date parquet once per panel worker."""

    bundle: dict[str, pd.DataFrame] = {}
    positions_by_kind_code: dict[str, dict[str, np.ndarray]] = {}
    for kind in BASELINE_KINDS:
        path = hist_baseline_path(
            output_root,
            day,
            kind,
            window_token=window_token or None,
        )
        if path.exists():
            frame = pd.read_parquet(path)
            if "code" not in frame.columns:
                raise ValueError(
                    f"historical baseline {kind} missing columns: ['code']"
                )
            frame["code"] = frame["code"].astype(str).str.zfill(6)
            if window_token:
                _validate_window_columns(
                    frame,
                    window_id=window_id,
                    window_token=window_token,
                    window_spec_hash=window_spec_hash,
                    label=f"historical baseline {kind}",
                )
            bundle[kind] = frame
            positions_by_kind_code[kind] = {
                str(code): np.asarray(positions, dtype=np.intp)
                for code, positions in frame.groupby(
                    "code",
                    sort=False,
                    observed=True,
                ).indices.items()
            }
    return _IndexedBaselineDay(
        frames=bundle,
        positions_by_kind_code=positions_by_kind_code,
    )


def validate_hist_baseline_bundle(
    bundle: Mapping[str, pd.DataFrame],
    *,
    current_date: str,
    code: str,
    window_spec: FactorWindowSpec | None = None,
    frozen_calibration_replay_through_date: str = "",
) -> None:
    """Enforce causal versions, with one explicit frozen calibration replay bound."""

    day = pd.Timestamp(current_date).date().isoformat()
    stock = str(code).zfill(6)
    replay_through = str(frozen_calibration_replay_through_date).strip()
    replay_bound = None
    if replay_through:
        replay_bound = pd.Timestamp(replay_through)
        if pd.isna(replay_bound) or replay_bound.date().isoformat() != replay_through:
            raise ValueError(
                "frozen calibration replay bound must be a canonical date"
            )
        if replay_bound < pd.Timestamp(day):
            raise ValueError(
                "frozen calibration replay bound precedes the current date"
            )
    for kind, frame in bundle.items():
        if kind not in BASELINE_KINDS:
            raise ValueError(f"unsupported historical baseline kind: {kind!r}")
        if not isinstance(frame, pd.DataFrame):
            raise TypeError(f"historical baseline {kind} must be a pandas DataFrame")
        if frame.empty:
            continue
        required = {
            "baseline_schema_version",
            "effective_date",
            "version_date",
            "code",
            "calibration",
        }
        missing = sorted(required - set(frame.columns))
        if missing:
            raise ValueError(f"historical baseline {kind} missing columns: {missing}")
        if set(frame["baseline_schema_version"].astype(str)) != {
            HIST_BASELINE_SCHEMA_VERSION
        }:
            raise ValueError(f"historical baseline {kind} has an unsupported schema version")
        if set(frame["effective_date"].astype(str)) != {day}:
            raise ValueError(
                f"historical baseline {kind} effective_date must equal current date {day}"
            )
        observed_codes = set(frame["code"].astype(str).str.zfill(6))
        if observed_codes != {stock}:
            raise ValueError(
                f"historical baseline {kind} code must equal current code {stock}"
            )
        versions = pd.to_datetime(frame["version_date"], errors="coerce")
        if versions.isna().any():
            raise ValueError(f"historical baseline {kind} contains invalid version_date")
        if versions.ge(pd.Timestamp(day)).any():
            if replay_bound is None:
                raise ValueError(
                    f"historical baseline {kind} requires version_date < "
                    f"current date {day}"
                )
            if (
                "lookup_mode" not in frame
                or set(frame["lookup_mode"].astype(str)) != {
                    FROZEN_LOOKUP_MODE
                }
            ):
                raise ValueError(
                    "frozen calibration replay requires a frozen lookup table"
                )
            if versions.gt(replay_bound).any():
                raise ValueError(
                    f"frozen calibration replay baseline {kind} exceeds "
                    f"bound {replay_through}"
                )
        if window_spec is not None:
            _validate_window_columns(
                frame,
                window_id=window_spec.window_id,
                window_token=window_spec.output_token,
                window_spec_hash=window_spec.spec_hash,
                label=f"historical baseline {kind}",
            )


def lifetime_cdf_from_histogram(value: float, counts_json: str) -> float:
    """Approximate a conditional CDF monotonically from hist_baseline_v1 bins."""

    lifetime = _non_negative(value, "lifetime_seconds")
    try:
        raw = json.loads(str(counts_json))
    except json.JSONDecodeError as exc:
        raise ValueError("invalid lifetime_hist_counts_json") from exc
    counts = np.asarray(raw, dtype="float64")
    if counts.shape != (len(LIFETIME_HISTOGRAM_EDGES_SECONDS) - 1,):
        raise ValueError("lifetime histogram has an invalid bin count")
    if not np.isfinite(counts).all() or (counts < 0).any():
        raise ValueError("lifetime histogram counts must be finite and non-negative")
    total = float(counts.sum())
    if total <= 0:
        raise ValueError("lifetime histogram requires positive history")
    position = int(
        np.searchsorted(LIFETIME_HISTOGRAM_EDGES_SECONDS, lifetime, side="right") - 1
    )
    position = min(max(position, 0), len(counts) - 1)
    lower = LIFETIME_HISTOGRAM_EDGES_SECONDS[position]
    upper = LIFETIME_HISTOGRAM_EDGES_SECONDS[position + 1]
    fraction = 0.0 if upper <= lower else min(max((lifetime - lower) / (upper - lower), 0.0), 1.0)
    estimated_rank = float(counts[:position].sum()) + fraction * float(counts[position])
    return min(max((estimated_rank + 0.5) / (total + 1.0), 1e-12), 1.0 - 1e-12)


def response_consistency_bucket(value: object) -> int:
    """Map a causal action-consistency score into one of five fixed strata."""

    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("action_consistency must be finite and within [0, 1]") from exc
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise ValueError("action_consistency must be finite and within [0, 1]")
    return min(int(number * 5.0), 4)


def response_latency_cdf_from_histogram(value: float, counts_json: str) -> float:
    """Approximate the strict-prior conditional response-latency CDF."""

    latency = _non_negative(value, "response_latency_seconds")
    try:
        raw = json.loads(str(counts_json))
    except json.JSONDecodeError as exc:
        raise ValueError("invalid response_latency_hist_counts_json") from exc
    counts = np.asarray(raw, dtype="float64")
    if counts.shape != (len(RESPONSE_LATENCY_HISTOGRAM_EDGES_SECONDS) - 1,):
        raise ValueError("response-latency histogram has an invalid bin count")
    if not np.isfinite(counts).all() or (counts < 0).any():
        raise ValueError(
            "response-latency histogram counts must be finite and non-negative"
        )
    total = float(counts.sum())
    if total <= 0:
        raise ValueError("response-latency histogram requires positive history")
    position = int(
        np.searchsorted(
            RESPONSE_LATENCY_HISTOGRAM_EDGES_SECONDS, latency, side="right"
        )
        - 1
    )
    position = min(max(position, 0), len(counts) - 1)
    lower = RESPONSE_LATENCY_HISTOGRAM_EDGES_SECONDS[position]
    upper = RESPONSE_LATENCY_HISTOGRAM_EDGES_SECONDS[position + 1]
    fraction = (
        0.0
        if upper <= lower
        else min(max((latency - lower) / (upper - lower), 0.0), 1.0)
    )
    estimated_rank = float(counts[:position].sum()) + fraction * float(
        counts[position]
    )
    return min(
        max((estimated_rank + 0.5) / (total + 1.0), 1e-12), 1.0 - 1e-12
    )


def resolve_frozen_hist_baseline(
    frame: pd.DataFrame,
    prestate: Mapping[str, object] | pd.Series,
    *,
    intraday_bucket: int,
    side: str,
    response_kind: str | None = None,
    response_direction: str | None = None,
    action_consistency: float | None = None,
) -> pd.Series | None:
    """Resolve one causal event through the preregistered frozen ladder."""

    if frame.empty or "lookup_mode" not in frame.columns:
        return None
    if set(frame["lookup_mode"].astype(str)) != {FROZEN_LOOKUP_MODE}:
        raise ValueError("historical lookup frame mixes lookup modes")
    attrs = frame.attrs
    group = str(attrs.get("target_liquidity_group", ""))
    stock = str(attrs.get("target_code", "")).zfill(6)
    direction = str(side)
    row = pd.Series(dict(prestate))
    spread = _fixed_log_bucket(row.get("spread_ticks_pre"))
    bbo = _bbo_distance_bucket(
        pd.Series(
            {
                "side": direction,
                "_price_tick": row.get("price_tick"),
                "_best_bid_tick": row.get("best_bid_tick_pre"),
                "_best_ask_tick": row.get("best_ask_tick_pre"),
            }
        )
    )
    quantity = pd.to_numeric(pd.Series([row.get("qty")]), errors="coerce").iloc[0]
    reference = attrs.get("stock_size_references", {}).get(direction)
    if reference is None:
        reference = attrs.get("group_size_references", {}).get(direction)
    size = -1
    if (
        reference is not None
        and float(reference) > 0.0
        and not pd.isna(quantity)
        and math.isfinite(float(quantity))
        and float(quantity) > 0.0
    ):
        size = int(
            np.clip(math.floor(math.log2(float(quantity) / float(reference))), -3, 3)
        )
    is_response = response_kind is not None or response_direction is not None
    maximum = 8 if is_response else 6
    consistency = (
        response_consistency_bucket(action_consistency)
        if is_response and action_consistency is not None
        else -1
    )
    for level in range(1, maximum + 1):
        if is_response:
            if response_kind is None or response_direction is None:
                raise ValueError("response lookup requires kind and direction")
            if level <= 2 and (spread < 0 or size < 0 or bbo < 0):
                continue
            if level == 3 and (spread < 0 or size < 0):
                continue
            if level in {4, 5} and spread < 0:
                continue
        else:
            if level <= 2 and (spread < 0 or size < 0 or bbo < 0):
                continue
            if level == 3 and spread < 0:
                continue
        selected = frame.loc[pd.to_numeric(frame["fallback_level"], errors="coerce").eq(level)]
        if level == 1 and not is_response:
            selected = selected.loc[
                selected["code"].astype(str).str.zfill(6).eq(stock)
                & pd.to_numeric(selected["intraday_bucket"], errors="coerce").eq(intraday_bucket)
                & selected["side"].astype(str).eq(direction)
                & pd.to_numeric(selected["spread_bucket"], errors="coerce").eq(spread)
                & pd.to_numeric(selected["size_bucket"], errors="coerce").eq(size)
                & pd.to_numeric(selected["bbo_bucket"], errors="coerce").eq(bbo)
            ]
        elif level == 2 and not is_response:
            selected = selected.loc[
                selected["liquidity_group"].astype(str).eq(group)
                & pd.to_numeric(selected["intraday_bucket"], errors="coerce").eq(intraday_bucket)
                & selected["side"].astype(str).eq(direction)
                & pd.to_numeric(selected["spread_bucket"], errors="coerce").eq(spread)
                & pd.to_numeric(selected["size_bucket"], errors="coerce").eq(size)
                & pd.to_numeric(selected["bbo_bucket"], errors="coerce").eq(bbo)
            ]
        elif level == 3 and not is_response:
            selected = selected.loc[
                selected["liquidity_group"].astype(str).eq(group)
                & pd.to_numeric(selected["intraday_bucket"], errors="coerce").eq(intraday_bucket)
                & selected["side"].astype(str).eq(direction)
                & pd.to_numeric(selected["spread_bucket"], errors="coerce").eq(spread)
            ]
        elif level == 4 and not is_response:
            selected = selected.loc[
                selected["liquidity_group"].astype(str).eq(group)
                & pd.to_numeric(selected["time_bucket_5m"], errors="coerce").eq(intraday_bucket // 5)
                & selected["side"].astype(str).eq(direction)
            ]
        elif level in {5, 6} and not is_response:
            selected = selected.loc[
                selected["liquidity_group"].astype(str).eq(group)
                & selected["side"].astype(str).eq(direction)
            ]
        else:
            selected = selected.loc[
                selected["liquidity_group"].astype(str).eq(group)
                & selected["side"].astype(str).eq(direction)
                & selected["response_kind"].astype(str).eq(str(response_kind))
                & selected["response_direction"].astype(str).eq(str(response_direction))
            ]
            if level <= 5:
                selected = selected.loc[
                    pd.to_numeric(selected["intraday_bucket"], errors="coerce").eq(intraday_bucket)
                    & pd.to_numeric(selected["spread_bucket"], errors="coerce").eq(spread)
                ]
            if level <= 3:
                selected = selected.loc[
                    pd.to_numeric(selected["size_bucket"], errors="coerce").eq(size)
                ]
            if level <= 2:
                selected = selected.loc[
                    pd.to_numeric(selected["bbo_bucket"], errors="coerce").eq(bbo)
                ]
            if level == 1:
                selected = selected.loc[
                    pd.to_numeric(selected["consistency_bucket"], errors="coerce").eq(consistency)
                ]
            if level == 6:
                selected = selected.loc[
                    pd.to_numeric(selected["time_bucket_5m"], errors="coerce").eq(intraday_bucket // 5)
                ]
        if len(selected) > 1:
            raise ValueError(f"ambiguous frozen historical baseline at fallback level {level}")
        if len(selected) == 1:
            result = selected.iloc[0].copy()
            result.attrs["resolved_fallback_level"] = level
            return result
    return None


def _activity_targets(
    frame: pd.DataFrame,
    day: str,
    stock_state: Mapping[tuple[object, ...], _MedianAccumulator],
    group_state: Mapping[tuple[object, ...], _MedianAccumulator],
    config: BaselineBuildConfig,
) -> list[dict[str, object]]:
    targets = frame.loc[:, ["code", "liquidity_group", "intraday_bucket"]].drop_duplicates()
    rows: list[dict[str, object]] = []
    for target in targets.itertuples(index=False):
        exact = stock_state.get((target.code, target.intraday_bucket))
        fallback = group_state.get((target.liquidity_group, target.intraday_bucket))
        if _coverage_passes(
            exact,
            min_count=config.min_stock_activity_days,
            min_dates=config.min_stock_activity_distinct_dates,
        ):
            selected, calibration, level, key = (
                exact,
                STOCK_CALIBRATION,
                1,
                {"code": target.code, "time_bucket_60s": target.intraday_bucket},
            )
        elif _coverage_passes(
            fallback,
            min_count=1,
            min_dates=config.min_group_activity_distinct_dates,
            min_stock_days=config.min_group_activity_days,
        ):
            selected, calibration, level, key = (
                fallback,
                LIQUIDITY_FALLBACK_CALIBRATION,
                2,
                {
                    "liquidity_group": target.liquidity_group,
                    "time_bucket_60s": target.intraday_bucket,
                },
            )
        else:
            selected = fallback or exact
            calibration, level, key = LIQUIDITY_FALLBACK_CALIBRATION, 6, {}
        if selected is None:
            continue
        baseline = selected.median if level != 6 else math.nan
        rows.append(
            {
                **_base_row(
                    target,
                    day,
                    selected,
                    calibration,
                    fallback_level=level,
                    fallback_key=key,
                    baseline_value=baseline,
                ),
                "intraday_bucket": target.intraday_bucket,
                "activity_rate_median": baseline,
            }
        )
    return rows


def _condition_targets(
    frame: pd.DataFrame,
    day: str,
    states: Sequence[Mapping[tuple[object, ...], object]],
    config: BaselineBuildConfig,
    *,
    kind: str,
) -> list[dict[str, object]]:
    identity = [
        "code",
        "liquidity_group",
        "order_id",
        *( ["cancel_seq"] if kind == "cancel_intensity" else [] ),
        *CONDITION_COLUMNS,
    ]
    targets = frame.loc[:, identity].drop_duplicates()
    rows: list[dict[str, object]] = []
    for target in targets.itertuples(index=False):
        keys = _general_fallback_keys(target)
        candidates = tuple(state.get(key) for state, key in zip(states, keys))
        selected, level, fallback_key = _resolve_event_fallback(
            candidates,
            keys,
            config=config,
            stock_level=True,
        )
        if selected is None:
            continue
        calibration = (
            STOCK_CALIBRATION if level == 1 else LIQUIDITY_FALLBACK_CALIBRATION
        )
        baseline = (
            selected.mean
            if kind == "cancel_intensity" and level != 6
            else selected.median
            if kind == "lifetime" and level != 6
            else math.nan
        )
        row = {
            **_base_row(
                target,
                day,
                selected,
                calibration,
                fallback_level=level,
                fallback_key=fallback_key,
                baseline_value=baseline,
            ),
            "order_id": int(target.order_id),
            **{column: getattr(target, column) for column in CONDITION_COLUMNS},
        }
        if kind == "cancel_intensity":
            row.update(
                {
                    "cancel_seq": int(target.cancel_seq),
                    "cancel_intensity_mean": baseline,
                    "cancel_intensity_std": (
                        selected.std if level != 6 else math.nan
                    ),
                }
            )
        else:
            row.update(
                {
                    "lifetime_median_seconds": baseline,
                    "lifetime_hist_counts_json": json.dumps(
                        (
                            selected.histogram.tolist()
                            if level != 6
                            else np.zeros_like(selected.histogram).tolist()
                        ),
                        separators=(",", ":"),
                    ),
                }
            )
        rows.append(row)
    return rows


def _response_targets(
    frame: pd.DataFrame,
    day: str,
    states: Sequence[Mapping[tuple[object, ...], _ResponseLatencyAccumulator]],
    config: BaselineBuildConfig,
) -> list[dict[str, object]]:
    identity = [
        "code",
        "liquidity_group",
        "order_id",
        "response_seq",
        *CONDITION_COLUMNS,
        "response_kind",
        "response_direction",
        "consistency_bucket",
    ]
    targets = frame.loc[:, identity].drop_duplicates()
    rows: list[dict[str, object]] = []
    for target in targets.itertuples(index=False):
        keys = _response_fallback_keys(target)
        candidates = tuple(state.get(key) for state, key in zip(states, keys))
        selected, level, fallback_key = _resolve_event_fallback(
            candidates,
            keys,
            config=config,
            stock_level=False,
        )
        if selected is None:
            continue
        baseline = selected.median if level != 8 else math.nan
        rows.append(
            {
                **_base_row(
                    target,
                    day,
                    selected,
                    RESPONSE_HISTORY_CALIBRATION,
                    fallback_level=level,
                    fallback_key=fallback_key,
                    baseline_value=baseline,
                ),
                "order_id": int(target.order_id),
                "response_seq": int(target.response_seq),
                **{
                    column: getattr(target, column)
                    for column in CONDITION_COLUMNS
                },
                "response_kind": str(target.response_kind),
                "response_direction": str(target.response_direction),
                "consistency_bucket": int(target.consistency_bucket),
                "response_latency_median_seconds": baseline,
                "response_latency_hist_counts_json": json.dumps(
                    (
                        selected.histogram.tolist()
                        if level != 8
                        else np.zeros_like(selected.histogram).tolist()
                    ),
                    separators=(",", ":"),
                ),
            }
        )
    return rows


def _add_activity_history(
    frame: pd.DataFrame,
    day: str,
    stock_state: dict[tuple[object, ...], _MedianAccumulator],
    group_state: dict[tuple[object, ...], _MedianAccumulator],
) -> None:
    unique = frame.copy()
    unique["activity_rate"] = unique["event_count"] / unique["bucket_seconds"]
    keys = ["date", "code", "liquidity_group", "intraday_bucket"]
    conflicting = unique.groupby(keys, dropna=False)["activity_rate"].nunique()
    if conflicting.gt(1).any():
        raise ValueError("activity observations conflict within one stock-date bucket")
    for row in unique.drop_duplicates(keys).itertuples(index=False):
        stock_state.setdefault(
            (row.code, row.intraday_bucket), _MedianAccumulator()
        ).add(
            row.activity_rate,
            day,
            code=row.code,
            event_count=int(row.event_count),
        )
        group_state.setdefault(
            (row.liquidity_group, row.intraday_bucket), _MedianAccumulator()
        ).add(
            row.activity_rate,
            day,
            code=row.code,
            event_count=int(row.event_count),
        )


def _add_condition_history(
    frame: pd.DataFrame,
    day: str,
    states: Sequence[dict[tuple[object, ...], object]],
    *,
    kind: str,
) -> None:
    value_column = "cancel_intensity" if kind == "cancel_intensity" else "lifetime_seconds"
    accumulator_type = _MomentAccumulator if kind == "cancel_intensity" else _LifetimeAccumulator
    for row in frame.itertuples(index=False):
        for level, (state, key) in enumerate(
            zip(states, _general_fallback_keys(row)), start=1
        ):
            if not _condition_level_observable(row, level=level, response=False):
                continue
            state.setdefault(key, accumulator_type()).add(
                getattr(row, value_column), day, code=row.code
            )


def _add_response_history(
    frame: pd.DataFrame,
    day: str,
    states: Sequence[
        dict[tuple[object, ...], _ResponseLatencyAccumulator]
    ],
) -> None:
    for row in frame.itertuples(index=False):
        for level, (state, key) in enumerate(
            zip(states, _response_fallback_keys(row)), start=1
        ):
            if not _condition_level_observable(row, level=level, response=True):
                continue
            state.setdefault(key, _ResponseLatencyAccumulator()).add(
                row.response_latency_seconds, day, code=row.code
            )


def _general_fallback_keys(row: object) -> tuple[tuple[object, ...], ...]:
    minute = int(getattr(row, "intraday_bucket"))
    side = getattr(row, "side")
    spread = getattr(row, "spread_bucket")
    size = getattr(row, "size_bucket")
    bbo = getattr(row, "bbo_bucket")
    group = getattr(row, "liquidity_group")
    return (
        (getattr(row, "code"), minute, side, spread, size, bbo),
        (group, minute, side, spread, size, bbo),
        (group, minute, side, spread),
        (group, minute // 5, side),
        (group, side),
    )


def _response_fallback_keys(row: object) -> tuple[tuple[object, ...], ...]:
    minute = int(getattr(row, "intraday_bucket"))
    base = (
        getattr(row, "liquidity_group"),
        minute,
        getattr(row, "side"),
    )
    tail = (getattr(row, "response_kind"), getattr(row, "response_direction"))
    spread = getattr(row, "spread_bucket")
    size = getattr(row, "size_bucket")
    bbo = getattr(row, "bbo_bucket")
    return (
        (*base, spread, size, bbo, *tail, int(getattr(row, "consistency_bucket"))),
        (*base, spread, size, bbo, *tail),
        (*base, spread, size, *tail),
        (*base, spread, *tail),
        (*base, spread, *tail),
        (base[0], minute // 5, base[2], *tail),
        (base[0], base[2], *tail),
    )


def _condition_level_observable(
    row: object, *, level: int, response: bool
) -> bool:
    required: tuple[str, ...]
    if response:
        required = {
            1: ("spread_bucket", "size_bucket", "bbo_bucket"),
            2: ("spread_bucket", "size_bucket", "bbo_bucket"),
            3: ("spread_bucket", "size_bucket"),
            4: ("spread_bucket",),
            5: ("spread_bucket",),
        }.get(level, ())
    else:
        required = {
            1: ("spread_bucket", "size_bucket", "bbo_bucket"),
            2: ("spread_bucket", "size_bucket", "bbo_bucket"),
            3: ("spread_bucket",),
        }.get(level, ())
    for column in required:
        value = getattr(row, column)
        if pd.isna(value):
            return False
        try:
            if float(value) == -1.0:
                return False
        except (TypeError, ValueError):
            if not str(value).strip():
                return False
    return True


def _resolve_event_fallback(
    candidates: Sequence[object | None],
    keys: Sequence[tuple[object, ...]],
    *,
    config: BaselineBuildConfig,
    stock_level: bool,
) -> tuple[object | None, int, Mapping[str, object]]:
    for index, (candidate, key) in enumerate(zip(candidates, keys), start=1):
        is_stock = stock_level and index == 1
        minimum = (
            config.min_stock_condition_observations
            if is_stock
            else config.min_group_condition_observations
        )
        dates = (
            config.min_stock_condition_distinct_dates
            if is_stock
            else config.min_group_condition_distinct_dates
        )
        if _coverage_passes(candidate, min_count=minimum, min_dates=dates):
            name = (
                GENERAL_FALLBACK_LADDER[index - 1][1]
                if stock_level
                else RESPONSE_FALLBACK_LADDER[index - 1][1]
            )
            return candidate, index, {"identity": name, "values": list(key)}
    widest = next((candidate for candidate in reversed(candidates) if candidate is not None), None)
    unavailable = 6 if stock_level else 8
    return widest, unavailable, {"identity": "unavailable", "values": []}


def _coverage_passes(
    accumulator: object | None,
    *,
    min_count: int,
    min_dates: int,
    min_stock_days: int | None = None,
) -> bool:
    if accumulator is None:
        return False
    count = int(getattr(accumulator, "event_count", accumulator.count))
    dates = len(getattr(accumulator, "distinct_dates", ()))
    stock_days = len(getattr(accumulator, "stock_days", ()))
    return (
        count >= int(min_count)
        and dates >= int(min_dates)
        and (
            min_stock_days is None
            or stock_days >= int(min_stock_days)
        )
    )


def _base_row(
    target,
    day: str,
    accumulator,
    calibration: str,
    *,
    fallback_level: int,
    fallback_key: Mapping[str, object],
    baseline_value: float,
) -> dict[str, object]:
    if accumulator.version_date is None or accumulator.version_date >= day:
        raise AssertionError("historical baseline version must be strictly prior to target day")
    return {
        "baseline_schema_version": HIST_BASELINE_SCHEMA_VERSION,
        "effective_date": day,
        "version_date": accumulator.version_date,
        "code": str(target.code).zfill(6),
        "liquidity_group": str(target.liquidity_group),
        "calibration": calibration,
        "history_observations": int(accumulator.count),
        "fallback_level": int(fallback_level),
        "fallback_key_json": json.dumps(
            dict(fallback_key), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ),
        "n_observations": int(accumulator.count),
        "n_events": int(getattr(accumulator, "event_count", accumulator.count)),
        "n_stock_days": len(getattr(accumulator, "stock_days", ())),
        "n_distinct_dates": len(getattr(accumulator, "distinct_dates", ())),
        "baseline_value": float(baseline_value),
    }


def _reject_forbidden_observation_columns(frame: pd.DataFrame, label: str) -> None:
    forbidden = sorted(
        str(column)
        for column in frame.columns
        if _FORBIDDEN_COLUMN.search(str(column))
    )
    if forbidden:
        raise ValueError(
            f"{label} contains forbidden outcome/future columns: {forbidden}"
        )


def _prepare_event_observation_source(
    frame: pd.DataFrame, window_spec: FactorWindowSpec
) -> pd.DataFrame:
    required = {
        "date", "code", "seq", "ts", "event_leg", "action_order_id",
        "action_side", "price_tick", "qty", "spread_ticks_pre",
        "best_bid_tick_pre", "best_ask_tick_pre",
    }
    missing = sorted(required - set(frame.columns))
    if missing:
        raise KeyError(f"event_prestate missing observation columns: {missing}")
    work = frame.copy()
    work["date"] = pd.to_datetime(work["date"], errors="coerce").dt.date.astype(str)
    work["code"] = work["code"].astype(str).str.zfill(6)
    work["ts"] = pd.to_datetime(work["ts"], errors="coerce")
    if work["ts"].isna().any() or work["date"].eq("NaT").any():
        raise ValueError("event_prestate contains invalid dates or timestamps")
    seconds = (
        work["ts"].dt.hour * 3600
        + work["ts"].dt.minute * 60
        + work["ts"].dt.second
        + work["ts"].dt.microsecond / 1_000_000.0
    )
    start = _time_seconds(window_spec.evidence_start)
    end = _time_seconds(window_spec.evidence_end_exclusive)
    work = work.loc[seconds.ge(start) & seconds.lt(end)].copy()
    work["intraday_bucket"] = ((seconds.loc[work.index] - start) // 60).astype(
        "int64"
    )
    work["action_side"] = work["action_side"].astype(str)
    return work.sort_values(
        ["date", "code", "seq", "event_leg", "action_order_id"],
        kind="mergesort",
    ).reset_index(drop=True)


def _prepare_liquidity_membership(frame: pd.DataFrame) -> pd.DataFrame:
    required = {"code", "liquidity_group"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise KeyError(f"liquidity membership missing columns: {missing}")
    columns = ["code", "liquidity_group"]
    if "date" in frame.columns:
        columns.insert(0, "date")
    work = frame.loc[:, columns].copy()
    work["code"] = work["code"].astype(str).str.zfill(6)
    if "date" in work:
        work["date"] = pd.to_datetime(work["date"], errors="coerce").dt.date.astype(str)
        if work["date"].eq("NaT").any():
            raise ValueError("liquidity membership contains invalid dates")
    if work["liquidity_group"].isna().any():
        raise ValueError("liquidity membership contains missing groups")
    keys = ["date", "code"] if "date" in work else ["code"]
    if work.duplicated(keys).any():
        raise ValueError("liquidity membership contains duplicate keys")
    return work


def _attach_liquidity_group(frame: pd.DataFrame, groups: pd.DataFrame) -> pd.DataFrame:
    keys = ["date", "code"] if "date" in groups else ["code"]
    result = frame.merge(groups, on=keys, how="left", sort=False, validate="many_to_one")
    if result["liquidity_group"].isna().any():
        missing = result.loc[result["liquidity_group"].isna(), ["date", "code"]]
        raise ValueError(
            "missing frozen liquidity group for observations: "
            f"{missing.drop_duplicates().to_dict(orient='records')[:5]}"
        )
    return result


def _build_activity_observations(
    events: pd.DataFrame,
    window_spec: FactorWindowSpec,
) -> pd.DataFrame:
    columns = [
        "date", "code", "window", "intraday_bucket",
        "side", "spread_bucket", "size_bucket", "bbo_bucket",
        "event_count", "bucket_seconds",
    ]
    if events.empty:
        return pd.DataFrame(columns=columns)
    unique_events = events.drop_duplicates(["date", "code", "seq"])
    counts = (
        unique_events.groupby(
            ["date", "code", "intraday_bucket"], sort=True
        ).size().rename("event_count")
    )
    identities = unique_events.loc[:, ["date", "code"]].drop_duplicates()
    bucket_count = len(window_bucket_boundaries(window_spec, bucket_seconds=60))
    grid = identities.merge(
        pd.DataFrame({"intraday_bucket": range(bucket_count)}), how="cross"
    )
    grid = grid.merge(
        counts.reset_index(),
        on=["date", "code", "intraday_bucket"],
        how="left",
        validate="one_to_one",
    )
    grid["event_count"] = grid["event_count"].fillna(0).astype("int64")
    grid["bucket_seconds"] = 60.0
    grid["window"] = window_spec.window_id
    grid["side"] = "ALL"
    grid["spread_bucket"] = -1
    grid["size_bucket"] = -1
    grid["bbo_bucket"] = -1
    return grid.loc[:, columns]


def _raw_condition_rows(frame: pd.DataFrame) -> pd.DataFrame:
    result = pd.DataFrame(index=frame.index)
    result["date"] = frame["date"].astype(str)
    result["code"] = frame["code"].astype(str).str.zfill(6)
    result["intraday_bucket"] = pd.to_numeric(
        frame["intraday_bucket"], errors="raise"
    ).astype("int64")
    result["side"] = frame["action_side"].astype(str)
    for source, target in (
        ("spread_ticks_pre", "_spread_ticks"),
        ("qty", "_qty"),
        ("price_tick", "_price_tick"),
        ("best_bid_tick_pre", "_best_bid_tick"),
        ("best_ask_tick_pre", "_best_ask_tick"),
    ):
        result[target] = pd.to_numeric(frame[source], errors="coerce")
    return result


def _build_cancel_observations(
    events: pd.DataFrame,
    window_spec: FactorWindowSpec,
) -> pd.DataFrame:
    cancel = events.loc[
        events["event_leg"].astype(str).eq("cancel")
        & events["action_side"].astype(str).isin(["B", "S"])
    ].copy()
    if cancel.empty:
        return pd.DataFrame(
            columns=[
                "date", "code", "window", "order_id",
                "cancel_seq", "intraday_bucket", "side", "_spread_ticks",
                "_qty", "_price_tick", "_best_bid_tick", "_best_ask_tick",
                "cancel_intensity",
            ]
        )
    result = _raw_condition_rows(cancel)
    result["order_id"] = pd.to_numeric(
        cancel["action_order_id"], errors="raise"
    ).astype("int64")
    result["cancel_seq"] = pd.to_numeric(cancel["seq"], errors="raise").astype("int64")
    result["cancel_intensity"] = (
        result.groupby(
            ["date", "code", "intraday_bucket", "side"], sort=False
        )["cancel_seq"].transform("size")
        / 60.0
    )
    result["window"] = window_spec.window_id
    return result


def _build_lifetime_observations(
    lifecycle: pd.DataFrame,
    events: pd.DataFrame,
    window_spec: FactorWindowSpec,
) -> pd.DataFrame:
    required = {
        "date", "code", "order_id", "submit_ts", "terminal_ts",
        "observable_for_lifecycle",
    }
    missing = sorted(required - set(lifecycle.columns))
    if missing:
        raise KeyError(f"lifecycle missing observation columns: {missing}")
    submit = events.loc[
        events["event_leg"].astype(str).eq("order")
        & events["action_side"].astype(str).isin(["B", "S"])
    ].drop_duplicates(["date", "code", "action_order_id"], keep="first")
    if submit.empty or lifecycle.empty:
        return pd.DataFrame(
            columns=[
                "date", "code", "window", "order_id",
                "intraday_bucket", "side", "_spread_ticks", "_qty",
                "_price_tick", "_best_bid_tick", "_best_ask_tick",
                "lifetime_seconds",
            ]
        )
    life = lifecycle.copy()
    life["date"] = pd.to_datetime(life["date"], errors="coerce").dt.date.astype(str)
    life["code"] = life["code"].astype(str).str.zfill(6)
    life = life.loc[life["observable_for_lifecycle"].fillna(False).astype(bool)]
    joined = submit.merge(
        life.loc[:, ["date", "code", "order_id", "submit_ts", "terminal_ts"]],
        left_on=["date", "code", "action_order_id"],
        right_on=["date", "code", "order_id"],
        how="inner",
        validate="one_to_one",
    )
    if joined.empty:
        return _build_lifetime_observations(
            lifecycle.iloc[0:0], events.iloc[0:0], window_spec
        )
    submit_ts = pd.to_datetime(joined["submit_ts"], errors="coerce")
    terminal_ts = pd.to_datetime(joined["terminal_ts"], errors="coerce")
    valid = submit_ts.notna() & terminal_ts.notna() & terminal_ts.ge(submit_ts)
    joined = joined.loc[valid].copy()
    result = _raw_condition_rows(joined)
    result["order_id"] = pd.to_numeric(joined["order_id"], errors="raise").astype("int64")
    result["lifetime_seconds"] = (
        terminal_ts.loc[valid] - submit_ts.loc[valid]
    ).dt.total_seconds().astype("float64")
    result["window"] = window_spec.window_id
    return result


def _build_response_observations(
    market_impacts: pd.DataFrame,
    events: pd.DataFrame,
    window_spec: FactorWindowSpec,
) -> pd.DataFrame:
    raw_columns = [
        "date", "code", "window", "order_id",
        "response_seq", "intraday_bucket", "side", "_spread_ticks", "_qty",
        "_price_tick", "_best_bid_tick", "_best_ask_tick", "response_kind",
        "response_direction", "response_latency_seconds", "action_consistency",
    ]
    required = {"date", "code", "shock_seq", "shock_ts", "response_side"}
    missing = sorted(required - set(market_impacts.columns))
    if missing:
        raise KeyError(f"market_impacts missing observation columns: {missing}")
    if market_impacts.empty or events.empty:
        return pd.DataFrame(columns=raw_columns)
    impacts = market_impacts.copy()
    impacts["date"] = pd.to_datetime(impacts["date"], errors="coerce").dt.date.astype(str)
    impacts["code"] = impacts["code"].astype(str).str.zfill(6)
    impacts["shock_ts"] = pd.to_datetime(impacts["shock_ts"], errors="coerce")
    rows: list[dict[str, object]] = []
    action_groups = {
        key: value.sort_values("seq", kind="mergesort").reset_index(drop=True)
        for key, value in events.loc[
            events["action_side"].astype(str).isin(["B", "S"])
        ].groupby(["date", "code", "action_side"], sort=False)
    }
    for impact in impacts.itertuples(index=False):
        key = (str(impact.date), str(impact.code).zfill(6), str(impact.response_side))
        actions = action_groups.get(key)
        if actions is None or actions.empty or pd.isna(impact.shock_ts):
            continue
        sequences = pd.to_numeric(actions["seq"], errors="coerce").to_numpy(dtype="float64")
        position = int(np.searchsorted(sequences, float(impact.shock_seq), side="right"))
        if position >= len(actions):
            continue
        action = actions.iloc[position]
        action_ts = pd.Timestamp(action["ts"])
        latency = (action_ts - pd.Timestamp(impact.shock_ts)).value / 1_000_000_000.0
        if latency < 0.0:
            continue
        for strength_column, direction, response_kind in RESPONSE_STRENGTH_RULES:
            if strength_column not in impacts.columns:
                continue
            strength = pd.to_numeric(
                pd.Series([getattr(impact, strength_column)]), errors="coerce"
            ).iloc[0]
            if pd.isna(strength) or not math.isfinite(float(strength)) or float(strength) <= 0.0:
                continue
            rows.append(
                {
                    "date": str(action["date"]),
                    "code": str(action["code"]).zfill(6),
                    "window": window_spec.window_id,
                    "order_id": int(action["action_order_id"]),
                    "response_seq": int(action["seq"]),
                    "intraday_bucket": int(action["intraday_bucket"]),
                    "side": str(action["action_side"]),
                    "_spread_ticks": action["spread_ticks_pre"],
                    "_qty": action["qty"],
                    "_price_tick": action["price_tick"],
                    "_best_bid_tick": action["best_bid_tick_pre"],
                    "_best_ask_tick": action["best_ask_tick_pre"],
                    "response_kind": response_kind,
                    "response_direction": direction,
                    "response_latency_seconds": float(latency),
                    "action_consistency": min(max(float(strength), 0.0), 1.0),
                }
            )
    result = pd.DataFrame(rows)
    if result.empty:
        return pd.DataFrame(columns=raw_columns)
    return result.loc[:, raw_columns]


def _encode_observation_conditions(
    frames: Mapping[str, pd.DataFrame], window_spec: FactorWindowSpec
) -> dict[str, pd.DataFrame]:
    result = {kind: frame.copy() for kind, frame in frames.items()}
    sources: list[pd.DataFrame] = []
    for kind in ("cancel_intensity", "lifetime", "response_latency"):
        frame = result.get(kind)
        if frame is None:
            continue
        if not frame.empty:
            sources.append(
                frame.loc[:, ["date", "code", "window", "liquidity_group", "side", "_qty"]]
            )
    size_source = (
        pd.concat(sources, ignore_index=True)
        if sources
        else pd.DataFrame(
            columns=["date", "code", "window", "liquidity_group", "side", "_qty"]
        )
    )
    size_source["_qty"] = pd.to_numeric(size_source["_qty"], errors="coerce")
    positive = size_source.loc[
        np.isfinite(size_source["_qty"]) & size_source["_qty"].gt(0.0)
    ]
    stock_refs = _eligible_size_references(
        positive,
        keys=["code", "window", "side"],
        min_events=50,
        min_dates=3,
    )
    group_refs = _eligible_size_references(
        positive,
        keys=["liquidity_group", "window", "side"],
        min_events=200,
        min_dates=3,
    )
    for kind in ("cancel_intensity", "lifetime", "response_latency"):
        frame = result.get(kind)
        if frame is None:
            continue
        if frame.empty:
            result[kind] = pd.DataFrame(columns=OBSERVATION_COLUMNS[kind])
            continue
        frame["stock_size_reference_qty"] = frame.apply(
            lambda row: stock_refs.get(
                (row["code"], row["window"], row["side"]), math.nan
            ),
            axis=1,
        )
        frame["group_size_reference_qty"] = frame.apply(
            lambda row: group_refs.get(
                (row["liquidity_group"], row["window"], row["side"]),
                math.nan,
            ),
            axis=1,
        )
        frame["spread_bucket"] = frame["_spread_ticks"].map(_fixed_log_bucket)
        frame["bbo_bucket"] = frame.apply(_bbo_distance_bucket, axis=1)
        frame["size_bucket"] = frame.apply(
            lambda row: _size_bucket(row, stock_refs, group_refs), axis=1
        )
        result[kind] = frame.loc[:, OBSERVATION_COLUMNS[kind]].sort_values(
            ["date", "code", "intraday_bucket"], kind="mergesort"
        ).reset_index(drop=True)
    if "activity" in result:
        result["activity"] = result["activity"].loc[
            :, OBSERVATION_COLUMNS["activity"]
        ].sort_values(
            ["date", "code", "intraday_bucket"], kind="mergesort"
        ).reset_index(drop=True)
    return result


def _eligible_size_references(
    frame: pd.DataFrame,
    *,
    keys: Sequence[str],
    min_events: int,
    min_dates: int,
) -> dict[tuple[object, ...], float]:
    refs: dict[tuple[object, ...], float] = {}
    for key, values in frame.groupby(list(keys), sort=True, dropna=False):
        token = key if isinstance(key, tuple) else (key,)
        if len(values) >= min_events and values["date"].nunique() >= min_dates:
            refs[token] = float(values["_qty"].median())
    return refs


def _size_bucket(
    row: pd.Series,
    stock_refs: Mapping[tuple[object, ...], float],
    group_refs: Mapping[tuple[object, ...], float],
) -> int:
    quantity = pd.to_numeric(pd.Series([row["_qty"]]), errors="coerce").iloc[0]
    if pd.isna(quantity) or not math.isfinite(float(quantity)) or float(quantity) <= 0.0:
        return -1
    reference = stock_refs.get((row["code"], row["window"], row["side"]))
    if reference is None:
        reference = group_refs.get(
            (row["liquidity_group"], row["window"], row["side"])
        )
    if reference is None or reference <= 0.0:
        return -1
    return int(np.clip(math.floor(math.log2(float(quantity) / reference)), -3, 3))


def _fixed_log_bucket(value: object) -> int:
    numeric = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(numeric) or not math.isfinite(float(numeric)) or float(numeric) < 0.0:
        return -1
    return int(math.floor(math.log2(1.0 + float(numeric))))


def _bbo_distance_bucket(row: pd.Series) -> int:
    price = pd.to_numeric(pd.Series([row["_price_tick"]]), errors="coerce").iloc[0]
    reference_column = "_best_bid_tick" if str(row["side"]) == "B" else "_best_ask_tick"
    reference = pd.to_numeric(pd.Series([row[reference_column]]), errors="coerce").iloc[0]
    if (
        pd.isna(price)
        or pd.isna(reference)
        or not math.isfinite(float(price))
        or not math.isfinite(float(reference))
        or float(price) <= 0.0
        or float(reference) <= 0.0
    ):
        return -1
    return _fixed_log_bucket(abs(float(price) - float(reference)))


def _validate_observation_output(
    kind: str, frame: pd.DataFrame, window_spec: FactorWindowSpec
) -> None:
    expected = OBSERVATION_COLUMNS[kind]
    if tuple(frame.columns) != expected:
        raise ValueError(
            f"{kind} observation schema mismatch: expected {expected}, got {tuple(frame.columns)}"
        )
    _reject_forbidden_observation_columns(frame, f"{kind} observations")
    if not frame.empty and set(frame["window"].astype(str)) != {window_spec.window_id}:
        raise ValueError(f"{kind} observations mix factor windows")
    bucket_count = len(window_bucket_boundaries(window_spec, bucket_seconds=60))
    buckets = pd.to_numeric(frame["intraday_bucket"], errors="coerce")
    if buckets.isna().any() or buckets.lt(0).any() or buckets.ge(bucket_count).any():
        raise ValueError(f"{kind} observations escape the factor window")


def _observation_frame_hash(frame: pd.DataFrame) -> str:
    digest = hashlib.sha256()
    digest.update("\x1f".join(frame.columns).encode("utf-8"))
    stable = frame.copy()
    for column in stable.columns:
        if pd.api.types.is_datetime64_any_dtype(stable[column]):
            stable[column] = stable[column].astype("int64")
    digest.update(
        pd.util.hash_pandas_object(stable, index=False).to_numpy(dtype="uint64").tobytes()
    )
    return digest.hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stable_mapping_hash(value: Mapping[str, object]) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _time_seconds(value: time) -> float:
    return (
        value.hour * 3600
        + value.minute * 60
        + value.second
        + value.microsecond / 1_000_000.0
    )


def _prepare_observations(
    frame: pd.DataFrame, required: set[str], label: str
) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame):
        raise TypeError(f"{label} observations must be a pandas DataFrame")
    forbidden = sorted(
        column for column in frame.columns if _FORBIDDEN_COLUMN.search(str(column))
    )
    if forbidden:
        raise ValueError(
            f"{label} observations contain forbidden outcome/future columns: {forbidden}"
        )
    missing = sorted(required - set(frame.columns))
    if missing:
        raise KeyError(f"{label} observations missing columns: {missing}")
    optional = set(SIZE_REFERENCE_COLUMNS).intersection(frame.columns)
    work = frame.loc[:, sorted(required | optional)].copy()
    dates = pd.to_datetime(work["date"], errors="coerce")
    if dates.isna().any():
        raise ValueError(f"{label} observations contain invalid dates")
    work["date"] = dates.dt.date.astype(str)
    work["code"] = work["code"].astype(str).str.zfill(6)
    if (~work["code"].str.match(r"^[03]\d{5}$")).any():
        raise ValueError(f"{label} observations must explicitly contain SZSE 0/3 codes")
    if work["liquidity_group"].isna().any():
        raise ValueError(f"{label} observations require liquidity_group")
    return work.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)


def _require_window_spec(window_spec: FactorWindowSpec) -> None:
    if not isinstance(window_spec, FactorWindowSpec):
        raise TypeError("window_spec must be a FactorWindowSpec")


def _validate_window_columns(
    frame: pd.DataFrame,
    *,
    window_id: str,
    window_token: str,
    window_spec_hash: str,
    label: str,
) -> None:
    expected = {
        "factor_window_id": window_id,
        "factor_window_token": window_token,
        "factor_window_spec_hash": window_spec_hash,
    }
    missing = sorted(set(expected).difference(frame.columns))
    if missing:
        raise ValueError(f"{label} missing window identity columns: {missing}")
    for column, value in expected.items():
        if set(frame[column].astype(str)) != {value}:
            raise ValueError(f"{label} {column} mismatch")


def _validate_activity_units(frame: pd.DataFrame) -> None:
    _validate_non_negative_column(frame, "event_count")
    seconds = pd.to_numeric(frame["bucket_seconds"], errors="coerce")
    if seconds.isna().any() or ~np.isfinite(seconds).all() or seconds.le(0).any():
        raise ValueError("bucket_seconds must be finite and positive")
    frame["event_count"] = pd.to_numeric(frame["event_count"], errors="raise")
    frame["bucket_seconds"] = seconds.astype("float64")


def _validate_non_negative_column(frame: pd.DataFrame, column: str) -> None:
    numeric = pd.to_numeric(frame[column], errors="coerce")
    if numeric.isna().any() or ~np.isfinite(numeric).all() or numeric.lt(0).any():
        raise ValueError(f"{column} must be finite and non-negative")
    frame[column] = numeric.astype("float64")


def _validate_response_observations(frame: pd.DataFrame) -> None:
    consistency = pd.to_numeric(frame["action_consistency"], errors="coerce")
    if (
        consistency.isna().any()
        or not np.isfinite(consistency).all()
        or consistency.lt(0).any()
        or consistency.gt(1).any()
    ):
        raise ValueError("action_consistency must be finite and within [0, 1]")
    frame["action_consistency"] = consistency.astype("float64")
    if frame["response_kind"].isna().any() or frame["response_kind"].astype(
        str
    ).str.strip().eq("").any():
        raise ValueError("response_kind must be non-empty")
    directions = set(frame["response_direction"].astype(str))
    unsupported = sorted(directions - {"aggressive", "retreat", "queue"})
    if unsupported:
        raise ValueError(f"unsupported response_direction values: {unsupported}")


def _non_negative(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be finite and non-negative") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{name} must be finite and non-negative")
    return number


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    temporary.replace(path)


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)
