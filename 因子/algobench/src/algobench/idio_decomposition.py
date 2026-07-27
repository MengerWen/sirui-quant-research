"""Placebo-free cross-sectional decomposition primitives.

The former f53 stage-2 producer consumed a placebo sufficient artifact and is
therefore intentionally unavailable.  The label-free, same-day
cross-sectional decomposition and publication primitives remain available for
future producers with an explicit non-placebo input contract.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import re
from typing import Iterable, Mapping

import pandas as pd

from .formal_aggregation import CoverageThresholds
from .formal_engine import RegisteredSpecification


IDIO_SCHEMA_VERSION = "idiosyncratic_active_stage2_v1"
IDIO_PROCESSOR_ID = "idiosyncratic_active_v1"
UNDERLYING_ACTIVE_LOGICS = ("soft_repost", "cancel_urgency")
EVENT_COLUMNS = (
    "date",
    "code",
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "event_ts",
    "market_time_bucket",
    "liquidity_group",
    "state_key",
    "source_logic",
    "raw_score",
    "count_weight",
    "qty_weight",
    "amount_weight",
)
DECOMPOSED_COLUMNS = (
    *EVENT_COLUMNS,
    "common_benchmark",
    "peer_scale",
    "cross_section_size",
    "idio_score",
    "failure_reason",
)
_FORBIDDEN = re.compile(
    r"(?:return|label|target|forward|future|holdout|(^|_)ic($|_))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class IdioDecompositionConfig:
    time_bucket_seconds: int
    min_cross_section: int
    residual_scale: float
    scale_epsilon: float
    coverage_thresholds: CoverageThresholds
    price_tick_scale: float

    def __post_init__(self) -> None:
        for name in ("time_bucket_seconds", "min_cross_section"):
            value = int(getattr(self, name))
            if value <= 0 or float(value) != float(getattr(self, name)):
                raise ValueError(f"{name} must be a positive integer")
            object.__setattr__(self, name, value)
        if self.min_cross_section < 2:
            raise ValueError("min_cross_section must be at least two")
        for name in ("residual_scale", "scale_epsilon", "price_tick_scale"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} must be positive")
            object.__setattr__(self, name, value)
        if not isinstance(self.coverage_thresholds, CoverageThresholds):
            raise TypeError("coverage_thresholds must be CoverageThresholds")

    @property
    def config_hash(self) -> str:
        return _mapping_hash(
            {
                "schema_version": IDIO_SCHEMA_VERSION,
                **asdict(self),
                "coverage_thresholds": asdict(self.coverage_thresholds),
                "underlying_active_logics": UNDERLYING_ACTIVE_LOGICS,
            }
        )


def idio_config_from_document(
    document: Mapping[str, object],
) -> IdioDecompositionConfig:
    del document
    raise RuntimeError(
        "idiosyncratic_active_v1 was removed because its producer depended "
        "on the retired placebo artifact"
    )


def build_idio_events(*args: object, **kwargs: object) -> pd.DataFrame:
    del args, kwargs
    raise RuntimeError(
        "idiosyncratic event construction requires a new placebo-free "
        "producer contract"
    )


def run_idio_decomposition_date(*args: object, **kwargs: object) -> object:
    del args, kwargs
    raise RuntimeError(
        "idiosyncratic_active_v1 is not an active stage-2 processor"
    )


def decompose_idiosyncratic_events(
    events: pd.DataFrame, *, config: IdioDecompositionConfig
) -> pd.DataFrame:
    """Estimate a leave-one-stock-out common benchmark from visible peers."""

    _reject_forbidden(events)
    missing = sorted(set(EVENT_COLUMNS) - set(events.columns))
    extra = sorted(set(events.columns) - set(EVENT_COLUMNS))
    if missing or extra:
        raise ValueError(
            f"idio event schema mismatch; missing={missing} extra={extra}"
        )
    frame = events.loc[:, EVENT_COLUMNS].copy()
    scores = pd.to_numeric(frame["raw_score"], errors="coerce")
    invalid = scores.notna() & ~scores.between(
        0.0, 1.0, inclusive="both"
    )
    if invalid.any():
        raise ValueError("idio raw scores must be inside [0,1]")
    frame["raw_score"] = scores.astype("float64")
    frame["common_benchmark"] = math.nan
    frame["peer_scale"] = math.nan
    frame["cross_section_size"] = 0
    frame["idio_score"] = math.nan
    frame["failure_reason"] = ""
    keys = [
        "date",
        "market_time_bucket",
        "liquidity_group",
        "state_key",
        "source_logic",
    ]
    for _, group in frame.groupby(keys, sort=True, dropna=False):
        if (
            group["liquidity_group"].astype(str).eq("unobservable").any()
            or group["state_key"].astype(str).eq("unobservable").any()
        ):
            frame.loc[
                group.index, "failure_reason"
            ] = "unobservable_group_or_state"
            continue
        stock_values = (
            group.loc[group["raw_score"].notna()]
            .assign(code=lambda value: value["code"].astype(str))
            .groupby("code", sort=True, dropna=False)["raw_score"]
            .mean()
        )
        distinct = int(stock_values.index.nunique())
        for index, row in group.iterrows():
            if pd.isna(row["raw_score"]):
                frame.at[
                    index, "failure_reason"
                ] = "unobservable_raw_active_logic"
                continue
            peers = stock_values.loc[
                stock_values.index.astype(str) != str(row["code"])
            ]
            frame.at[index, "cross_section_size"] = distinct
            if (
                distinct < config.min_cross_section
                or int(peers.index.nunique())
                < config.min_cross_section - 1
            ):
                frame.at[
                    index, "failure_reason"
                ] = "insufficient_cross_section"
                continue
            benchmark = float(peers.mean())
            scale = float(peers.std(ddof=0))
            if not math.isfinite(benchmark) or not math.isfinite(scale):
                frame.at[
                    index, "failure_reason"
                ] = "unidentifiable_common_benchmark"
                continue
            residual = max(float(row["raw_score"]) - benchmark, 0.0)
            denominator = config.residual_scale * max(
                scale, config.scale_epsilon
            )
            frame.at[index, "common_benchmark"] = benchmark
            frame.at[index, "peer_scale"] = scale
            frame.at[index, "idio_score"] = min(
                max(1.0 - math.exp(-residual / denominator), 0.0),
                1.0,
            )
    result = frame.loc[:, DECOMPOSED_COLUMNS].sort_values(
        [
            "date",
            "market_time_bucket",
            "liquidity_group",
            "state_key",
            "code",
            "source_logic",
        ],
        kind="mergesort",
    ).reset_index(drop=True)
    _validate_scores(result, ("idio_score",))
    return result


def build_idio_panel(
    decomposed: pd.DataFrame,
    *,
    raw_specification: RegisteredSpecification,
    idio_specification: RegisteredSpecification,
    config: IdioDecompositionConfig,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Publish reciprocal raw/idiosyncratic count, qty, and amount columns."""

    missing = sorted(set(DECOMPOSED_COLUMNS) - set(decomposed.columns))
    if missing:
        raise KeyError(f"decomposed events missing columns: {missing}")
    rows: list[dict[str, object]] = []
    failures: dict[str, int] = {}
    for (date, code), stock in decomposed.groupby(
        ["date", "code"], sort=True
    ):
        context_keys = [
            "channel_no",
            "cancel_order_id",
            "cancel_seq",
            "event_ts",
            "market_time_bucket",
            "liquidity_group",
            "state_key",
        ]
        raw_context: list[tuple[float, float, float, float]] = []
        idio_context: list[tuple[float, float, float, float]] = []
        for _, context in stock.groupby(
            context_keys, sort=True, dropna=False
        ):
            by_logic = context.set_index("source_logic")
            if not set(UNDERLYING_ACTIVE_LOGICS).issubset(by_logic.index):
                continue
            raw_score = _geometric_mean(
                float(by_logic.loc[logic, "raw_score"])
                for logic in UNDERLYING_ACTIVE_LOGICS
            )
            idio_score = _geometric_mean(
                float(by_logic.loc[logic, "idio_score"])
                for logic in UNDERLYING_ACTIVE_LOGICS
            )
            first = context.iloc[0]
            weights = (
                float(first["count_weight"]),
                float(first["qty_weight"]),
                float(first["amount_weight"]),
            )
            raw_context.append((raw_score, *weights))
            idio_context.append((idio_score, *weights))
        raw_values = _weighted_publication(
            raw_context, config.coverage_thresholds
        )
        idio_values = _weighted_publication(
            idio_context, config.coverage_thresholds
        )
        row: dict[str, object] = {
            "date": str(date),
            "code": str(code).zfill(6),
            "stage2_schema_version": IDIO_SCHEMA_VERSION,
            "config_hash": config.config_hash,
        }
        for aggregation, column in raw_specification.formal_columns.items():
            row[column] = raw_values[aggregation]
        for aggregation, column in idio_specification.formal_columns.items():
            row[column] = idio_values[aggregation]
        rows.append(row)
        for reason, count in (
            stock["failure_reason"].value_counts().to_dict().items()
        ):
            if str(reason):
                failures[str(reason)] = failures.get(
                    str(reason), 0
                ) + int(count)
    columns = [
        "date",
        "code",
        "stage2_schema_version",
        "config_hash",
        *raw_specification.formal_columns.values(),
        *idio_specification.formal_columns.values(),
    ]
    panel = pd.DataFrame(rows, columns=columns)
    _validate_scores(panel, columns[4:])
    group_keys = [
        "date",
        "market_time_bucket",
        "liquidity_group",
        "state_key",
        "source_logic",
    ]
    group_total = int(decomposed[group_keys].drop_duplicates().shape[0])
    valid_groups = int(
        decomposed.loc[
            decomposed["idio_score"].notna(), group_keys
        ].drop_duplicates().shape[0]
    )
    manifest = {
        "schema_version": IDIO_SCHEMA_VERSION,
        "config_hash": config.config_hash,
        "event_rows": int(len(decomposed)),
        "stock_rows": int(len(panel)),
        "group_count": group_total,
        "identified_group_count": valid_groups,
        "group_coverage": (
            valid_groups / group_total if group_total else math.nan
        ),
        "failure_reasons": failures,
        "underlying_active_logics": list(UNDERLYING_ACTIVE_LOGICS),
        "return_labels_read": False,
        "l2_replay_count": 0,
        "producer_status": "pure_primitive_only",
    }
    return panel, manifest


def _geometric_mean(values: Iterable[float]) -> float:
    numbers = [float(value) for value in values]
    if not numbers or any(
        not math.isfinite(value) or value < 0.0 for value in numbers
    ):
        return math.nan
    if any(value == 0.0 for value in numbers):
        return 0.0
    return math.exp(
        sum(math.log(value) for value in numbers) / len(numbers)
    )


def _weighted_publication(
    values: list[tuple[float, float, float, float]],
    thresholds: CoverageThresholds,
) -> dict[str, float]:
    result: dict[str, float] = {}
    for position, aggregation in enumerate(
        ("count", "qty", "amount"), start=1
    ):
        eligible = [
            item
            for item in values
            if math.isfinite(float(item[position]))
            and item[position] > 0.0
        ]
        total = sum(float(item[position]) for item in eligible)
        determinable = [
            item for item in eligible if math.isfinite(float(item[0]))
        ]
        determined = sum(
            float(item[position]) for item in determinable
        )
        coverage = determined / total if total > 0.0 else math.nan
        threshold = float(getattr(thresholds, aggregation))
        result[aggregation] = (
            sum(
                float(item[0]) * float(item[position])
                for item in determinable
            )
            / determined
            if (
                determined > 0.0
                and math.isfinite(coverage)
                and coverage >= threshold
            )
            else math.nan
        )
    return result


def _reject_forbidden(frame: pd.DataFrame) -> None:
    forbidden = sorted(
        column
        for column in frame.columns
        if _FORBIDDEN.search(str(column))
    )
    if forbidden:
        raise ValueError(
            "idio inputs contain forbidden outcome/future columns: "
            f"{forbidden}"
        )


def _validate_scores(
    frame: pd.DataFrame, columns: Iterable[str]
) -> None:
    for column in columns:
        values = pd.to_numeric(frame[column], errors="coerce")
        if (
            values.notna()
            & ~values.between(0.0, 1.0, inclusive="both")
        ).any():
            raise ValueError(
                f"idio formal score outside [0,1]: {column}"
            )


def _mapping_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        ).encode("utf-8")
    ).hexdigest()
