"""Leakage-safe date-versioned PLAN historical baseline artifacts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
import heapq
import json
import math
from pathlib import Path
import re
from typing import Mapping

import numpy as np
import pandas as pd

from .paths import hist_baseline_manifest_path, hist_baseline_path
from .formal_evaluation_specs import FactorWindowSpec


HIST_BASELINE_SCHEMA_VERSION = "hist_baseline_v1"
TRAIN_START = "2020-01-02"
TRAIN_END = "2022-12-31"
RESEARCH_START = "2020-01-02"
RESEARCH_END = "2026-07-01"
STOCK_CALIBRATION = "calib_histmed_stock"
LIQUIDITY_FALLBACK_CALIBRATION = "calib_histmed_liqfallback"
PLACEBO_CALIBRATION = "calib_placebo"
BASELINE_KINDS = ("activity", "cancel_intensity", "lifetime", "response_latency")
_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))",
    re.IGNORECASE,
)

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

BASE_COLUMNS = (
    "baseline_schema_version",
    "effective_date",
    "version_date",
    "code",
    "liquidity_group",
    "calibration",
    "history_observations",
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


@dataclass(frozen=True)
class BaselineBuildConfig:
    """Pre-output sufficiency rules; every selected rule is written to manifest."""

    min_stock_activity_days: int = 20
    min_group_activity_days: int = 100
    min_stock_condition_observations: int = 50
    min_group_condition_observations: int = 200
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
        self.version_date: str | None = None

    def add(self, value: float, date: str) -> None:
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
        self.mean = 0.0
        self.m2 = 0.0
        self.version_date: str | None = None

    def add(self, value: float, date: str) -> None:
        number = _non_negative(value, "cancel_intensity")
        self.count += 1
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

    def add(self, value: float, date: str) -> None:
        number = _non_negative(value, "lifetime_seconds")
        self.median_state.add(number, date)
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

    def add(self, value: float, date: str) -> None:
        number = _non_negative(value, "response_latency_seconds")
        self.median_state.add(number, date)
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
        stock_condition_state: dict[tuple[object, ...], object] = {}
        group_condition_state: dict[tuple[object, ...], object] = {}
        condition_rows: list[dict[str, object]] = []
        for day in dates:
            day_frame = frame.loc[frame["date"].eq(day)]
            condition_rows.extend(
                _condition_targets(
                    day_frame,
                    day,
                    stock_condition_state,
                    group_condition_state,
                    cfg.min_stock_condition_observations,
                    cfg.min_group_condition_observations,
                    kind=kind,
                )
            )
            if cfg.train_start <= day <= cfg.train_end:
                _add_condition_history(
                    day_frame,
                    day,
                    stock_condition_state,
                    group_condition_state,
                    kind=kind,
                )
        columns = (
            CANCEL_BASELINE_COLUMNS
            if kind == "cancel_intensity"
            else LIFETIME_BASELINE_COLUMNS
        )
        return pd.DataFrame(condition_rows, columns=columns)

    response_state: dict[
        tuple[object, ...], _ResponseLatencyAccumulator
    ] = {}
    response_rows: list[dict[str, object]] = []
    for day in dates:
        day_frame = frame.loc[frame["date"].eq(day)]
        response_rows.extend(
            _response_targets(
                day_frame,
                day,
                response_state,
                cfg.min_group_condition_observations,
            )
        )
        if cfg.train_start <= day <= cfg.train_end:
            _add_response_history(day_frame, day, response_state)
    return pd.DataFrame(
        response_rows,
        columns=RESPONSE_LATENCY_BASELINE_COLUMNS,
    )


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
    """Finalize manifests only after all four independent kinds were written."""

    if not isinstance(config, BaselineBuildConfig):
        raise TypeError("config must be BaselineBuildConfig")
    kinds = [summary.kind for summary in summaries]
    if len(kinds) != len(set(kinds)) or set(kinds) != set(BASELINE_KINDS):
        raise ValueError(
            "baseline manifests require exactly one summary for every kind"
        )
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
            for kind in BASELINE_KINDS
            if day in summary_by_kind[kind].row_counts
        }
        version_dates = sorted(
            {
                version
                for kind in BASELINE_KINDS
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
            "row_counts": row_counts,
            "config": asdict(config),
        }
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


def load_hist_baseline_bundle(
    output_root: str | Path,
    *,
    date: str,
    code: str,
    window_spec: FactorWindowSpec | None = None,
) -> dict[str, pd.DataFrame]:
    """Load the current stock-day slice without treating missing kinds as zeros."""

    day = pd.Timestamp(date).date().isoformat()
    stock = str(code).zfill(6)
    day_bundle = _load_hist_baseline_day(
        str(Path(output_root).expanduser().resolve()),
        day,
        window_spec.window_id if window_spec is not None else "",
        window_spec.output_token if window_spec is not None else "",
        window_spec.spec_hash if window_spec is not None else "",
    )
    return day_bundle.bundle_for(stock)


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
) -> None:
    """Enforce effective-date identity and strict version_date < current_date."""

    day = pd.Timestamp(current_date).date().isoformat()
    stock = str(code).zfill(6)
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
            raise ValueError(
                f"historical baseline {kind} requires version_date < current date {day}"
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
        selected, calibration = _select_accumulator(
            exact,
            fallback,
            min_stock=config.min_stock_activity_days,
            min_group=config.min_group_activity_days,
        )
        if selected is None:
            continue
        rows.append(
            {
                **_base_row(target, day, selected, calibration),
                "intraday_bucket": target.intraday_bucket,
                "activity_rate_median": selected.median,
            }
        )
    return rows


def _condition_targets(
    frame: pd.DataFrame,
    day: str,
    stock_state: Mapping[tuple[object, ...], object],
    group_state: Mapping[tuple[object, ...], object],
    min_stock: int,
    min_group: int,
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
        conditions = tuple(getattr(target, column) for column in CONDITION_COLUMNS)
        exact = stock_state.get((target.code, *conditions))
        fallback = group_state.get((target.liquidity_group, *conditions))
        selected, calibration = _select_accumulator(
            exact, fallback, min_stock=min_stock, min_group=min_group
        )
        if selected is None:
            continue
        row = {
            **_base_row(target, day, selected, calibration),
            "order_id": int(target.order_id),
            **{column: getattr(target, column) for column in CONDITION_COLUMNS},
        }
        if kind == "cancel_intensity":
            row.update(
                {
                    "cancel_seq": int(target.cancel_seq),
                    "cancel_intensity_mean": selected.mean,
                    "cancel_intensity_std": selected.std,
                }
            )
        else:
            row.update(
                {
                    "lifetime_median_seconds": selected.median,
                    "lifetime_hist_counts_json": json.dumps(
                        selected.histogram.tolist(), separators=(",", ":")
                    ),
                }
            )
        rows.append(row)
    return rows


def _response_targets(
    frame: pd.DataFrame,
    day: str,
    group_state: Mapping[tuple[object, ...], _ResponseLatencyAccumulator],
    min_group: int,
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
        conditions = tuple(getattr(target, column) for column in CONDITION_COLUMNS)
        key = (
            target.liquidity_group,
            *conditions,
            target.response_kind,
            target.response_direction,
            int(target.consistency_bucket),
        )
        selected = group_state.get(key)
        if selected is None or selected.count < min_group:
            continue
        rows.append(
            {
                **_base_row(target, day, selected, PLACEBO_CALIBRATION),
                "order_id": int(target.order_id),
                "response_seq": int(target.response_seq),
                **{
                    column: getattr(target, column)
                    for column in CONDITION_COLUMNS
                },
                "response_kind": str(target.response_kind),
                "response_direction": str(target.response_direction),
                "consistency_bucket": int(target.consistency_bucket),
                "response_latency_median_seconds": selected.median,
                "response_latency_hist_counts_json": json.dumps(
                    selected.histogram.tolist(), separators=(",", ":")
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
        ).add(row.activity_rate, day)
        group_state.setdefault(
            (row.liquidity_group, row.intraday_bucket), _MedianAccumulator()
        ).add(row.activity_rate, day)


def _add_condition_history(
    frame: pd.DataFrame,
    day: str,
    stock_state: dict[tuple[object, ...], object],
    group_state: dict[tuple[object, ...], object],
    *,
    kind: str,
) -> None:
    value_column = "cancel_intensity" if kind == "cancel_intensity" else "lifetime_seconds"
    accumulator_type = _MomentAccumulator if kind == "cancel_intensity" else _LifetimeAccumulator
    for row in frame.itertuples(index=False):
        conditions = tuple(getattr(row, column) for column in CONDITION_COLUMNS)
        stock_state.setdefault(
            (row.code, *conditions), accumulator_type()
        ).add(getattr(row, value_column), day)
        group_state.setdefault(
            (row.liquidity_group, *conditions), accumulator_type()
        ).add(getattr(row, value_column), day)


def _add_response_history(
    frame: pd.DataFrame,
    day: str,
    group_state: dict[tuple[object, ...], _ResponseLatencyAccumulator],
) -> None:
    for row in frame.itertuples(index=False):
        conditions = tuple(getattr(row, column) for column in CONDITION_COLUMNS)
        key = (
            row.liquidity_group,
            *conditions,
            row.response_kind,
            row.response_direction,
            int(row.consistency_bucket),
        )
        group_state.setdefault(key, _ResponseLatencyAccumulator()).add(
            row.response_latency_seconds, day
        )


def _select_accumulator(exact, fallback, *, min_stock: int, min_group: int):
    if exact is not None and exact.count >= min_stock:
        return exact, STOCK_CALIBRATION
    if fallback is not None and fallback.count >= min_group:
        return fallback, LIQUIDITY_FALLBACK_CALIBRATION
    return None, None


def _base_row(target, day: str, accumulator, calibration: str) -> dict[str, object]:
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
    }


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
    work = frame.loc[:, sorted(required)].copy()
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
