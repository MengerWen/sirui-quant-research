#!/usr/bin/env python3
"""Estimate continuous kernel scales from observed, approved-gate candidates."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Iterable, Iterator, Mapping, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import re
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_calibration_sufficient import (  # noqa: E402
    FIXED_POLICY_KERNEL_COLUMNS,
    FIXED_POLICY_KERNEL_OPTIONAL_COLUMNS,
    OPEN5M_KERNEL_CALIBRATION_COLUMNS,
    validate_fixed_policy_kernel_columns,
)
from algobench.formal_candidate_gate_calibration import (  # noqa: E402
    discover_candidate_parquet_files,
)


KERNEL_SCALE_SCHEMA_VERSION = "formal_kernel_scales_intraday_gate_v2"
FIXED_POLICY_KERNEL_SCALE_SCHEMA_VERSION = (
    "formal_kernel_scales_intraday_fixed_policy_v1"
)
FIXED_CANDIDATE_POLICY_SCHEMA_VERSION = "fixed_candidate_policy_v1"
FULL_PERIOD_CALIBRATION_SCHEMA_VERSION = (
    "formal_kernel_calibration_open5m_2024_2026q2_v1"
)
FULL_PERIOD_KERNEL_SCALE_SCHEMA_VERSION = (
    "formal_kernel_scales_open5m_2024_2026q2_v1"
)
FULL_PERIOD_START = "2024-01-02"
FULL_PERIOD_END = "2026-06-30"
FULL_PERIOD_EXPECTED_TRADING_DAYS = 601
FULL_PERIOD_EXPECTED_YEAR_COUNTS = {"2024": 242, "2025": 243, "2026": 116}
CALIBRATION_WINDOW_NANOSECONDS = 3_110_000_000
FIXED_QUANTITY_GATE_FRACTION = 0.10
QUANTITY_GATE_BOUNDARY_RTOL = 1e-12
QUANTITY_GATE_BOUNDARY_ATOL = 1e-15
PRICE_SEMANTICS_VERSION = "continuous_price_no_hard_gate_v1"
# Legacy gate columns remain available only to the diagnostic API below.
GATE_CALIBRATION_COLUMNS = (
    "date",
    "code",
    "cancel_order_id",
    "cancel_seq",
    "replacement_order_id",
    "replacement_submit_seq",
    "sequence_mode",
    "qty_gate_distance_fraction",
    "qty_reference_selected",
    "price_gate_lane",
    "price_gate_distance_ticks",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
)
GATE_CALIBRATION_OPTIONAL_COLUMNS = (
    "liquidity_group",
    "cancel_ts",
    "replacement_submit_ts",
    "replacement_marketability",
    "side",
    "old_price_tick",
    "replacement_best_opponent_tick_pre",
    "replacement_effective_price_tick_pre",
)
HALF_SATURATION_LOG2 = math.log(2.0)
REGISTERED_SCALE_DEFAULTS: Mapping[str, float] = {
    "theta_wall_seconds": 1.0,
    "theta_events": 1.0,
    "theta_qty": 1.0,
    "theta_price_ticks": 1.0,
    "theta_bbo_ticks": 1.0,
    "theta_marketability_ticks": 1.0,
}
_HASH_MASK = (1 << 64) - 1
_FIXED_SCALE_SOURCE_CONTRACT = {
    "theta_wall_seconds": ("abs_delta_t_seconds", "all_accepted"),
    "theta_events": ("abs_delta_event_count", "all_accepted"),
    "theta_qty": (
        "log1p(quantity_distance_fraction)",
        "all_accepted",
    ),
    "theta_price_ticks": (
        "ordinary_price_distance_ticks",
        "ordinary_limit_only",
    ),
    "theta_bbo_ticks": ("bbo_distance_ticks", "ordinary_limit_only"),
    "theta_marketability_ticks": (
        "special_marketability_tick_gap",
        "special_or_marketable_only",
    ),
}


@dataclass(frozen=True)
class FullPeriodCalibrationConfig:
    schema_version: str
    study_id: str
    period: tuple[str, str]
    expected_trading_days: int
    expected_year_counts: Mapping[str, int]
    market: str
    source_universe: str
    code_pattern: str
    evidence_window: tuple[str, str]
    sequence: str
    sequence_pooling: str
    pair_candidate_window_nanoseconds: int
    pair_candidate_window_events: None
    wall_boundary: str
    quantity_gate_fraction: float
    ordinary_price_hard_gate: bool
    estimator_levels: tuple[str, ...]
    positive_distance_only: bool
    kernel: str
    p: int
    anchor_weight: float
    empty_positive_policy: str
    scale_contract: Mapping[str, tuple[str, str]]
    input_labels_and_returns: str
    prior_calibration_results: str
    config_hash: str
    provenance: Mapping[str, object] | None = None

    @property
    def scale_names(self) -> tuple[str, ...]:
        return tuple(self.scale_contract)

    def source_kind(self, name: str) -> str:
        return ('public_order' if self.scale_contract[name][1] == 'public_soft_entry_once'
                else 'accepted_candidate')


def load_full_period_calibration_config(
    path: str | Path,
) -> FullPeriodCalibrationConfig:
    source = Path(path).expanduser().resolve()
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    corrected_schema = "formal_kernel_calibration_open5m_corrected_344_v1"
    corrected = isinstance(raw, dict) and raw.get("schema_version") == corrected_schema
    sse_schema = 'formal_kernel_calibration_sse_public_340_v1'
    entry_schemas = ('formal_kernel_calibration_sse_public_entry_340_v1',
                     'formal_kernel_calibration_sse_public_entry_340_v2')
    entry = isinstance(raw, dict) and raw.get('schema_version') in entry_schemas
    entry_schema = raw['schema_version'] if entry else entry_schemas[0]
    sse = isinstance(raw, dict) and raw.get('schema_version') in (sse_schema, entry_schema)
    root = _strict_mapping(
        raw,
        expected={
            "schema_version",
            "study_id",
            "period",
            "market",
            "evidence_window",
            "candidate_policy",
            "estimator",
            "scales",
            "input_policy",
        } | ({"provenance"} if corrected or sse else set()),
        context="calibration config",
    )
    _require_equal(
        root["schema_version"],
        entry_schema if entry else sse_schema if sse else corrected_schema if corrected else FULL_PERIOD_CALIBRATION_SCHEMA_VERSION,
        "schema_version",
    )

    period = _strict_mapping(
        root["period"],
        expected={"start", "end", "expected_trading_days", "expected_year_counts"},
        context="period",
    )
    start = _iso_date(period["start"], "period.start")
    end = _iso_date(period["end"], "period.end")
    _require_equal(start, FULL_PERIOD_START, "period.start")
    _require_equal(end, FULL_PERIOD_END, "period.end")
    _require_equal(
        period["expected_trading_days"],
        FULL_PERIOD_EXPECTED_TRADING_DAYS,
        "period.expected_trading_days",
    )
    year_counts = _strict_mapping(
        period["expected_year_counts"],
        expected=set(FULL_PERIOD_EXPECTED_YEAR_COUNTS),
        context="period.expected_year_counts",
    )
    normalized_year_counts = {str(key): int(value) for key, value in year_counts.items()}
    _require_equal(
        normalized_year_counts,
        FULL_PERIOD_EXPECTED_YEAR_COUNTS,
        "period.expected_year_counts",
    )

    market = _strict_mapping(
        root["market"],
        expected={"name", "source_universe", "code_pattern"},
        context="market",
    )
    _require_equal(market["name"], "sse" if sse else "szse", "market.name")
    _require_equal(
        market["source_universe"],
        "point_in_time_xshg_ordinary_a_share" if sse else "point_in_time_szse_ordinary_a_share",
        "market.source_universe",
    )
    _require_equal(market["code_pattern"], r'(?:600|601|603|605|688)\d{3}' if sse else r"[03]\d{5}", "market.code_pattern")

    evidence = _strict_mapping(
        root["evidence_window"],
        expected={"start", "end_exclusive"},
        context="evidence_window",
    )
    _require_equal(evidence["start"], "09:30:00", "evidence_window.start")
    _require_equal(
        evidence["end_exclusive"],
        "09:35:00",
        "evidence_window.end_exclusive",
    )

    policy = _strict_mapping(
        root["candidate_policy"],
        expected={
            "sequence",
            "sequence_pooling",
            "pair_candidate_window_seconds",
            "pair_candidate_window_events",
            "wall_boundary",
            "quantity_gate_fraction",
            "ordinary_price_hard_gate",
        },
        context="candidate_policy",
    )
    _require_equal(policy["sequence"], "seq_both", "candidate_policy.sequence")
    _require_equal(
        policy["sequence_pooling"], "shared", "candidate_policy.sequence_pooling"
    )
    if (
        isinstance(policy["pair_candidate_window_seconds"], bool)
        or float(policy["pair_candidate_window_seconds"]) != 3.11
    ):
        raise ValueError("candidate wall window must be exactly 3.11 seconds")
    if policy["pair_candidate_window_events"] is not None:
        raise ValueError("candidate event gate must be null")
    _require_equal(
        policy["wall_boundary"], "inclusive", "candidate_policy.wall_boundary"
    )
    _require_equal(
        float(policy["quantity_gate_fraction"]),
        FIXED_QUANTITY_GATE_FRACTION,
        "candidate_policy.quantity_gate_fraction",
    )
    _require_equal(
        policy["ordinary_price_hard_gate"],
        False,
        "candidate_policy.ordinary_price_hard_gate",
    )

    estimator = _strict_mapping(
        root["estimator"],
        expected={
            "levels",
            "positive_distance_only",
            "kernel",
            "p",
            "anchor_weight",
            "empty_positive_policy",
        },
        context="estimator",
    )
    levels = tuple(str(value) for value in estimator["levels"])
    _require_equal(levels, ("stock_day", "date", "full_period"), "estimator.levels")
    _require_equal(
        estimator["positive_distance_only"], True, "estimator.positive_distance_only"
    )
    _require_equal(estimator["kernel"], "exp(-d/theta)", "estimator.kernel")
    _require_equal(estimator["p"], 1, "estimator.p")
    _require_equal(float(estimator["anchor_weight"]), 0.5, "estimator.anchor_weight")
    _require_equal(
        estimator["empty_positive_policy"], "fail", "estimator.empty_positive_policy"
    )

    scale_names = tuple(name for name in _FIXED_SCALE_SOURCE_CONTRACT
                        if entry or not sse or name != 'theta_marketability_ticks')
    scales = _strict_mapping(
        root["scales"],
        expected=set(scale_names),
        context="scales",
    )
    scale_contract: dict[str, tuple[str, str]] = {}
    for name in scale_names:
        item = _strict_mapping(
            scales[name],
            expected={"source_column", "lane"},
            context=f"scales.{name}",
        )
        actual = (str(item["source_column"]), str(item["lane"]))
        expected_source = _FIXED_SCALE_SOURCE_CONTRACT[name]
        if entry and name == 'theta_marketability_ticks':
            from algobench.formal_public_marketability_calibration import SOURCE_CONTRACT
            expected_source = SOURCE_CONTRACT
        _require_equal(actual, expected_source, f"scales.{name}")
        scale_contract[name] = actual

    input_policy = _strict_mapping(
        root["input_policy"],
        expected={"labels_and_returns", "prior_calibration_results"},
        context="input_policy",
    )
    _require_equal(
        input_policy["labels_and_returns"],
        "forbidden",
        "input_policy.labels_and_returns",
    )
    _require_equal(
        input_policy["prior_calibration_results"],
        "forbidden",
        "input_policy.prior_calibration_results",
    )
    provenance = None
    if sse:
        from algobench.formal_sse_calibration import scope_manifest, BINDING_VERSION
        method_version = 3 if entry_schema == entry_schemas[1] else 1
        provenance = dict(feature_scope_sha256=scope_manifest(method_version=method_version)['content_sha256'],
            public_definition='v5', marketability_binding=BINDING_VERSION,
            evaluation_kind='full_period_observational', return_labels_read=False,
            candidate_retention_policy='none')
        if entry:
            from algobench.formal_public_marketability_calibration import METHOD
            provenance.pop('marketability_binding')
            provenance.update(marketability_method=METHOD, independently_estimated=True,
                scale_sources={name: ('public_order' if name == 'theta_marketability_ticks'
                                      else 'accepted_candidate') for name in scale_names})
        if root.get('provenance') != provenance:
            raise ValueError('SSE kernel calibration provenance differs')
    if corrected:
        from algobench.formal_runtime_corrected344 import scope_identity
        from algobench.replay_options import DEFAULT_REPLAY_OPTIONS
        from algobench.formal_calibration_scope import FULL_DATES_SHA256
        provenance = dict(feature_scope_identity=scope_identity(), replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
                          dates_sha256=FULL_DATES_SHA256, evaluation_kind="full_period_observational",
                          return_labels_read=False, candidate_retention_policy="none")
        if root.get("provenance") != provenance:
            raise ValueError("corrected kernel calibration provenance differs")
    canonical = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return FullPeriodCalibrationConfig(
        schema_version=str(root["schema_version"]),
        study_id=str(root["study_id"]),
        period=(start, end),
        expected_trading_days=FULL_PERIOD_EXPECTED_TRADING_DAYS,
        expected_year_counts=normalized_year_counts,
        market=str(market["name"]),
        source_universe=str(market["source_universe"]),
        code_pattern=str(market["code_pattern"]),
        evidence_window=(str(evidence["start"]), str(evidence["end_exclusive"])),
        sequence=str(policy["sequence"]),
        sequence_pooling=str(policy["sequence_pooling"]),
        pair_candidate_window_nanoseconds=CALIBRATION_WINDOW_NANOSECONDS,
        pair_candidate_window_events=None,
        wall_boundary=str(policy["wall_boundary"]),
        quantity_gate_fraction=float(policy["quantity_gate_fraction"]),
        ordinary_price_hard_gate=bool(policy["ordinary_price_hard_gate"]),
        estimator_levels=levels,
        positive_distance_only=bool(estimator["positive_distance_only"]),
        kernel=str(estimator["kernel"]),
        p=int(estimator["p"]),
        anchor_weight=float(estimator["anchor_weight"]),
        empty_positive_policy=str(estimator["empty_positive_policy"]),
        scale_contract=scale_contract,
        input_labels_and_returns=str(input_policy["labels_and_returns"]),
        prior_calibration_results=str(input_policy["prior_calibration_results"]),
        config_hash=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        provenance=provenance,
    )


def _strict_mapping(
    value: object, *, expected: set[str], context: str
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{context} must be a mapping")
    normalized = {str(key): item for key, item in value.items()}
    unexpected = sorted(set(normalized).difference(expected))
    if unexpected:
        key = unexpected[0]
        lowered = key.lower()
        if re.search(r"return|label|target|future|(^|_)ic($|_)", lowered):
            raise ValueError(f"forbidden label/return/target/IC configuration: {key}")
        if "selection" in lowered:
            raise ValueError(f"selection configuration is forbidden: {key}")
        if "stability" in lowered:
            raise ValueError(f"stability configuration is forbidden: {key}")
        if "acceptance" in lowered or "threshold" in lowered:
            raise ValueError(f"acceptance threshold configuration is forbidden: {key}")
        if "sensitivity" in lowered:
            raise ValueError(f"sensitivity configuration is forbidden: {key}")
        if "default" in lowered or "fallback" in lowered:
            raise ValueError(f"default theta or fallback configuration is forbidden: {key}")
        raise ValueError(f"{context} has unexpected keys: {unexpected}")
    missing = sorted(expected.difference(normalized))
    if missing:
        raise ValueError(f"{context} is missing keys: {missing}")
    return normalized


def _require_equal(actual: object, expected: object, name: str) -> None:
    if actual != expected:
        raise ValueError(f"{name} must equal {expected!r}; got {actual!r}")


def _iso_date(value: object, name: str) -> str:
    try:
        return pd.Timestamp(value).date().isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an ISO date") from exc


@dataclass(frozen=True)
class HierarchicalScaleEstimate:
    theta: float
    full_period_median: float
    source_column: str
    lane: str
    finite_positive_count: int
    zero_count: int
    missing_count: int
    defined_stock_day_count: int
    defined_date_count: int

    def as_serializable(self) -> dict[str, object]:
        return {
            "theta": self.theta,
            "m": self.full_period_median,
            "source_column": self.source_column,
            "lane": self.lane,
            "finite_positive_count": self.finite_positive_count,
            "zero_count": self.zero_count,
            "missing_count": self.missing_count,
            "defined_stock_day_count": self.defined_stock_day_count,
            "defined_date_count": self.defined_date_count,
        }


@dataclass(frozen=True)
class HierarchicalKernelScaleResult:
    expected_dates: tuple[str, ...]
    stock_day_count: int
    date_medians: tuple[Mapping[str, object], ...]
    scales: Mapping[str, HierarchicalScaleEstimate]

    def date_medians_frame(self) -> pd.DataFrame:
        return pd.DataFrame([dict(row) for row in self.date_medians])

    def as_bundle(
        self,
        *,
        config: FullPeriodCalibrationConfig,
        input_manifest_hash: str,
        run_revision: str,
    ) -> dict[str, object]:
        manifest_hash = _sha256_text(input_manifest_hash, "input_manifest_hash")
        revision = str(run_revision).strip()
        if not revision:
            raise ValueError("run_revision must not be empty")
        payload: dict[str, object] = {
            "schema_version": FULL_PERIOD_KERNEL_SCALE_SCHEMA_VERSION,
            "period": list(config.period),
            "candidate_policy": {
                "sequence": config.sequence,
                "sequence_pooling": config.sequence_pooling,
                "pair_candidate_window_nanoseconds": (
                    config.pair_candidate_window_nanoseconds
                ),
                "pair_candidate_window_events": (
                    config.pair_candidate_window_events
                ),
                "wall_boundary": config.wall_boundary,
            },
            "estimator": {
                "levels": list(config.estimator_levels),
                "positive_distance_only": config.positive_distance_only,
                "kernel": config.kernel,
                "p": config.p,
                "anchor_weight": config.anchor_weight,
            },
            "scales": {
                name: self.scales[name].as_serializable()
                for name in REGISTERED_SCALE_DEFAULTS
            },
            "config_hash": config.config_hash,
            "input_manifest_hash": manifest_hash,
            "run_revision": revision,
            "dates": list(self.expected_dates),
            "stock_day_count": self.stock_day_count,
        }
        payload["bundle_sha256"] = bundle_content_sha256(payload)
        return payload


def summarize_open5m_calibration_stock_day(
    frame: pd.DataFrame,
    *,
    config: FullPeriodCalibrationConfig,
) -> dict[str, object]:
    """Reduce one fragment to bounded per-scale stock-day statistics."""

    if not isinstance(config, FullPeriodCalibrationConfig):
        raise TypeError("config must be FullPeriodCalibrationConfig")
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("calibration stock-day must be a pandas DataFrame")
    forbidden = sorted(
        str(column)
        for column in frame.columns
        if re.search(
            r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))",
            str(column),
            re.IGNORECASE,
        )
    )
    if forbidden:
        raise ValueError(f"forbidden label/return/target/IC columns: {forbidden}")
    missing = sorted(set(OPEN5M_KERNEL_CALIBRATION_COLUMNS) - set(frame.columns))
    if missing:
        raise KeyError(f"open5m calibration fragment is missing columns: {missing}")
    if frame.empty:
        raise ValueError("open5m calibration stock-day must not be empty")
    dates = tuple(sorted(frame["date"].astype(str).unique()))
    codes = tuple(sorted(frame["code"].astype(str).str.zfill(6).unique()))
    if len(dates) != 1 or len(codes) != 1:
        raise ValueError("calibration fragment must contain exactly one stock-day")
    sequences = set(frame["sequence_mode"].astype(str))
    if not sequences.issubset({"cancel_first", "replace_first"}):
        raise ValueError("calibration fragment contains unsupported sequence values")
    lanes = frame["price_gate_lane"].astype(str).to_numpy(dtype=object)
    result: dict[str, object] = {
        "date": _iso_date(dates[0], "date"),
        "code": codes[0],
        "candidate_edge_count": int(len(frame)),
        "sequence_cancel_first_count": int(
            frame["sequence_mode"].astype(str).eq("cancel_first").sum()
        ),
        "sequence_replace_first_count": int(
            frame["sequence_mode"].astype(str).eq("replace_first").sum()
        ),
    }
    for name, (source_column, lane) in config.scale_contract.items():
        if name == "theta_qty":
            raw_quantity = pd.to_numeric(
                frame["quantity_distance_fraction"], errors="coerce"
            ).to_numpy(dtype=np.float64)
            if np.any(np.isfinite(raw_quantity) & (raw_quantity < 0.0)):
                raise ValueError("quantity_distance_fraction must be non-negative")
            with np.errstate(invalid="ignore"):
                values = np.log1p(raw_quantity)
        else:
            values = pd.to_numeric(
                frame[source_column], errors="coerce"
            ).to_numpy(dtype=np.float64)
        if lane == "all_accepted":
            eligible = np.ones(len(frame), dtype=bool)
        elif lane == "ordinary_limit_only":
            eligible = lanes == "limit_tick"
        elif lane == "special_or_marketable_only":
            eligible = lanes == "special_or_marketable"
        else:
            raise ValueError(f"unsupported calibration lane: {lane}")
        selected = values[eligible]
        finite = np.isfinite(selected)
        positive = finite & (selected > 0.0)
        zero = finite & (selected == 0.0)
        result[f"{name}__median"] = (
            float(np.median(selected[positive]))
            if bool(positive.any())
            else math.nan
        )
        result[f"{name}__positive_count"] = int(positive.sum())
        result[f"{name}__zero_count"] = int(zero.sum())
        result[f"{name}__missing_count"] = int((~finite).sum())
    return result


def write_stock_day_median_atomic(
    summary: Mapping[str, object], path: str | Path
) -> Path:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        temporary = Path(handle.name)
    try:
        pd.DataFrame([dict(summary)]).to_parquet(temporary, index=False)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def hierarchical_result_from_native(result, dates, config):
    date_rows = []
    for raw in result["date_medians"]:
        row = {"date": raw["date"], "stock_day_count": raw["stock_day_count"]}
        for name in config.scale_names:
            key = name+"__median"
            row[key] = math.nan if raw[key] is None else float(raw[key])
            count = name+"__defined_stock_day_count"
            row[count] = raw[count]
        date_rows.append(row)
    estimates = {}
    for name in config.scale_contract:
        fields = result["scales"][name]
        fields["full_period_median"] = fields.pop("m")
        fields["theta"] = float(fields["theta"])
        estimates[name] = HierarchicalScaleEstimate(**fields)
    return HierarchicalKernelScaleResult(dates, result["stock_day_count"],
                                        tuple(date_rows), estimates)


def calibrate_hierarchical_kernel_scales(
    stock_day_summaries: Iterable[Mapping[str, object]],
    *,
    config: FullPeriodCalibrationConfig,
    expected_dates: Sequence[str],
) -> HierarchicalKernelScaleResult:
    """Estimate stock-day → date → full-period medians from bounded rows."""

    if not isinstance(config, FullPeriodCalibrationConfig):
        raise TypeError("config must be FullPeriodCalibrationConfig")
    dates = tuple(_iso_date(value, "expected_dates") for value in expected_dates)
    if not dates or dates != tuple(sorted(set(dates))):
        raise ValueError("expected_dates must be non-empty, sorted, and unique")
    from algobench.formal_kernel_fit_native import kernel_fit_build, fit_rows
    build = kernel_fit_build()
    if build:
        result = fit_rows(build[0], stock_day_summaries, dates, config.scale_contract, _iso_date)
        return hierarchical_result_from_native(result, dates, config)
    summaries = [dict(value) for value in stock_day_summaries]
    if not summaries:
        raise ValueError("stock-day summaries must not be empty")
    for summary in summaries:
        summary["date"] = _iso_date(summary.get("date"), "stock-day date")
        summary["code"] = str(summary.get("code", "")).zfill(6)
    summaries.sort(key=lambda row: (str(row["date"]), str(row["code"])))
    identities = [(str(row["date"]), str(row["code"])) for row in summaries]
    if len(identities) != len(set(identities)):
        raise ValueError("stock-day summaries contain duplicate identities")
    observed_dates = {day for day, _ in identities}
    missing_dates = sorted(set(dates) - observed_dates)
    unexpected_dates = sorted(observed_dates - set(dates))
    if missing_dates or unexpected_dates:
        raise ValueError(
            "stock-day summary dates do not match expected_dates; "
            f"missing={missing_dates} unexpected={unexpected_dates}"
        )

    date_rows: list[dict[str, object]] = []
    for day in dates:
        members = [row for row in summaries if row["date"] == day]
        date_row: dict[str, object] = {"date": day, "stock_day_count": len(members)}
        for name in config.scale_names:
            values = np.asarray(
                [row[f"{name}__median"] for row in members], dtype=np.float64
            )
            defined = np.isfinite(values) & (values > 0.0)
            date_row[f"{name}__median"] = (
                float(np.median(values[defined]))
                if bool(defined.any())
                else math.nan
            )
            date_row[f"{name}__defined_stock_day_count"] = int(defined.sum())
        date_rows.append(date_row)

    estimates: dict[str, HierarchicalScaleEstimate] = {}
    for name, (source_column, lane) in config.scale_contract.items():
        date_values = np.asarray(
            [row[f"{name}__median"] for row in date_rows], dtype=np.float64
        )
        defined_dates = np.isfinite(date_values) & (date_values > 0.0)
        if not bool(defined_dates.any()):
            raise ValueError(f"{name} has no positive distance in the full period")
        median = float(np.median(date_values[defined_dates]))
        estimates[name] = HierarchicalScaleEstimate(
            theta=half_saturation_scale(median),
            full_period_median=median,
            source_column=source_column,
            lane=lane,
            finite_positive_count=sum(
                int(row[f"{name}__positive_count"]) for row in summaries
            ),
            zero_count=sum(int(row[f"{name}__zero_count"]) for row in summaries),
            missing_count=sum(
                int(row[f"{name}__missing_count"]) for row in summaries
            ),
            defined_stock_day_count=sum(
                math.isfinite(float(row[f"{name}__median"]))
                and float(row[f"{name}__median"]) > 0.0
                for row in summaries
            ),
            defined_date_count=int(defined_dates.sum()),
        )
    return HierarchicalKernelScaleResult(
        expected_dates=dates,
        stock_day_count=len(summaries),
        date_medians=tuple(date_rows),
        scales=estimates,
    )


def bundle_content_sha256(bundle: Mapping[str, object]) -> str:
    portable = {
        str(key): value
        for key, value in bundle.items()
        if str(key) != "bundle_sha256"
    }
    encoded = json.dumps(
        portable,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _sha256_text(value: object, name: str) -> str:
    text = str(value).strip().lower()
    if len(text) != 64 or any(character not in "0123456789abcdef" for character in text):
        raise ValueError(f"{name} must be SHA-256")
    return text


def validate_gate_calibration_columns(columns: object) -> None:
    source = (
        columns
        if isinstance(columns, (pd.Index, list, tuple, set, frozenset))
        else getattr(columns, "names", columns)
    )
    names = tuple(str(value) for value in source)
    forbidden = sorted(
        name
        for name in names
        if re.search(
            r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))",
            name,
            re.IGNORECASE,
        )
    )
    if forbidden:
        raise ValueError(f"forbidden label/return/target/IC columns: {forbidden}")
    missing = sorted(set(GATE_CALIBRATION_COLUMNS) - set(names))
    if missing:
        raise KeyError(
            f"candidate table is missing gate calibration columns: {missing}"
        )


@dataclass(frozen=True)
class ScaleEstimate:
    value: float
    positive_median: float | None
    positive_sample_count: int
    source_column: str
    lane_filter: str
    fallback_default_not_calibrated: bool
    zero_sample_count: int = 0
    missing_sample_count: int = 0


@dataclass(frozen=True)
class GatedKernelScaleResult:
    schema_version: str
    quantity_gate_fraction: float
    limit_price_gate_ticks: int
    candidate_hash: str
    candidate_rows_in_calibration_dates: int
    accepted_edge_count: int
    ordinary_lane_edge_count: int
    special_lane_edge_count: int
    calibration_dates: tuple[str, ...]
    scales: Mapping[str, ScaleEstimate]

    def scale_values(self) -> dict[str, float]:
        return {name: estimate.value for name, estimate in self.scales.items()}

    def as_serializable(self) -> dict[str, object]:
        return {
            **asdict(self),
            "scales": {
                name: asdict(estimate) for name, estimate in self.scales.items()
            },
        }


@dataclass(frozen=True)
class FixedPolicyKernelScaleResult:
    schema_version: str
    candidate_policy_schema_version: str
    candidate_policy_hash: str
    quantity_gate_fraction: float
    ordinary_price_hard_gate: bool
    price_semantics_version: str
    candidate_hash: str
    candidate_rows_in_calibration_dates: int
    accepted_edge_count: int
    ordinary_lane_edge_count: int
    special_lane_edge_count: int
    selection_dates: tuple[str, ...]
    stability_dates: tuple[str, ...]
    calibration_dates: tuple[str, ...]
    theta_stability_ratio_min: float
    theta_stability_ratio_max: float
    selection_scales: Mapping[str, ScaleEstimate]
    stability_scales: Mapping[str, ScaleEstimate]
    scales: Mapping[str, ScaleEstimate]
    stability_ratios: Mapping[str, float]
    stability_status: str
    acceptance_status: str
    acceptance_failures: tuple[str, ...]

    def scale_values(self) -> dict[str, float]:
        return {name: estimate.value for name, estimate in self.scales.items()}

    def as_serializable(self) -> dict[str, object]:
        payload = asdict(self)
        for key in ("selection_scales", "stability_scales", "scales"):
            payload[key] = {
                name: asdict(estimate)
                for name, estimate in getattr(self, key).items()
            }
        return payload


def half_saturation_scale(positive_median: float) -> float:
    value = float(positive_median)
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError("half-saturation median must be finite and positive")
    return value / HALF_SATURATION_LOG2


def observed_positive_half_saturation(
    values: Iterable[float],
    *,
    source_column: str,
    lane_filter: str,
    fallback_default: float,
) -> ScaleEstimate:
    numeric = np.asarray(tuple(values), dtype=np.float64)
    positive = numeric[np.isfinite(numeric) & (numeric > 0.0)]
    if positive.size == 0:
        fallback = float(fallback_default)
        if not math.isfinite(fallback) or fallback <= 0.0:
            raise ValueError("registered scale fallback must be finite and positive")
        return ScaleEstimate(
            value=fallback,
            positive_median=None,
            positive_sample_count=0,
            source_column=source_column,
            lane_filter=lane_filter,
            fallback_default_not_calibrated=True,
        )
    median = float(np.median(positive))
    return ScaleEstimate(
        value=half_saturation_scale(median),
        positive_median=median,
        positive_sample_count=int(positive.size),
        source_column=source_column,
        lane_filter=lane_filter,
        fallback_default_not_calibrated=False,
    )


def calibrate_gated_kernel_scales(
    batches: Iterable[pa.RecordBatch | pa.Table | pd.DataFrame],
    *,
    quantity_gate_fraction: float,
    limit_price_gate_ticks: int,
    calibration_dates: Sequence[str],
    registered_defaults: Mapping[str, float] = REGISTERED_SCALE_DEFAULTS,
) -> GatedKernelScaleResult:
    quantity_gate = float(quantity_gate_fraction)
    if not math.isfinite(quantity_gate) or quantity_gate < 0.0:
        raise ValueError("quantity_gate_fraction must be finite and non-negative")
    if (
        isinstance(limit_price_gate_ticks, bool)
        or int(limit_price_gate_ticks) != limit_price_gate_ticks
        or int(limit_price_gate_ticks) < 0
    ):
        raise ValueError("limit_price_gate_ticks must be a non-negative integer")
    price_gate = int(limit_price_gate_ticks)
    dates = tuple(pd.Timestamp(value).date().isoformat() for value in calibration_dates)
    if not dates or len(set(dates)) != len(dates):
        raise ValueError("calibration_dates must be non-empty and unique")
    if set(registered_defaults) != set(REGISTERED_SCALE_DEFAULTS):
        raise ValueError("registered defaults must cover the frozen scale inventory")

    values: dict[str, list[np.ndarray]] = {
        name: [] for name in REGISTERED_SCALE_DEFAULTS
    }
    candidate_rows = 0
    accepted_edges = 0
    ordinary_edges = 0
    special_edges = 0
    hash_sum = 0
    hash_xor = 0
    hash_count = 0
    for batch in batches:
        frame = _batch_frame(batch)
        work = _normalize_candidate_frame(frame)
        work = work.loc[work["date"].isin(dates)].reset_index(drop=True)
        if work.empty:
            continue
        candidate_rows += len(work)
        row_hashes = pd.util.hash_pandas_object(
            work.loc[:, sorted(GATE_CALIBRATION_COLUMNS)], index=False
        ).to_numpy(dtype=np.uint64)
        hash_count += len(row_hashes)
        hash_sum = (hash_sum + int(row_hashes.sum(dtype=np.uint64))) & _HASH_MASK
        hash_xor ^= int(np.bitwise_xor.reduce(row_hashes))

        quantity_distance = work["qty_gate_distance_fraction"].to_numpy(
            dtype=np.float64
        )
        price_distance = work["price_gate_distance_ticks"].to_numpy(dtype=np.float64)
        lanes = work["price_gate_lane"].astype(str).to_numpy()
        ordinary = lanes == "limit_tick"
        special = lanes == "special_or_marketable"
        accepted = (
            np.isfinite(quantity_distance)
            & (quantity_distance <= quantity_gate)
            & (
                special
                | (
                    ordinary
                    & np.isfinite(price_distance)
                    & (price_distance <= price_gate)
                )
            )
        )
        if not bool(accepted.any()):
            continue
        accepted_edges += int(accepted.sum())
        ordinary_accepted = accepted & ordinary
        special_accepted = accepted & special
        ordinary_edges += int(ordinary_accepted.sum())
        special_edges += int(special_accepted.sum())
        _extend(values["theta_wall_seconds"], work["abs_delta_t_seconds"], accepted)
        _extend(values["theta_events"], work["abs_delta_event_count"], accepted)
        _extend(values["theta_qty"], work["qty_log_distance_best"], accepted)
        _extend(
            values["theta_price_ticks"],
            work["price_gate_distance_ticks"],
            ordinary_accepted,
        )
        bbo_source = (
            work["bbo_distance_ticks"]
            if "bbo_distance_ticks" in work
            else work["price_gate_distance_ticks"]
        )
        _extend(values["theta_bbo_ticks"], bbo_source, ordinary_accepted)
        marketability_source = (
            work["replacement_marketability"]
            if "replacement_marketability" in work
            else pd.Series(np.nan, index=work.index)
        )
        _extend(
            values["theta_marketability_ticks"],
            marketability_source,
            special_accepted,
        )
    if candidate_rows == 0:
        raise ValueError("candidate source has no rows in the calibration dates")
    if accepted_edges == 0:
        raise ValueError("approved gate accepts no calibration edges")

    source_contract = {
        "theta_wall_seconds": ("abs_delta_t_seconds", "all_accepted"),
        "theta_events": ("abs_delta_event_count", "all_accepted"),
        "theta_qty": (
            "log1p(qty_gate_distance_fraction)",
            "all_accepted",
        ),
        "theta_price_ticks": ("price_gate_distance_ticks", "ordinary_limit_only"),
        "theta_bbo_ticks": (
            "bbo_distance_ticks_or_price_gate_distance_ticks",
            "ordinary_limit_only",
        ),
        "theta_marketability_ticks": (
            "replacement_marketability",
            "special_or_marketable_only",
        ),
    }
    estimates = {
        name: _observed_positive_half_saturation_chunks(
            values[name],
            source_column=source_contract[name][0],
            lane_filter=source_contract[name][1],
            fallback_default=float(registered_defaults[name]),
        )
        for name in REGISTERED_SCALE_DEFAULTS
    }
    candidate_hash = _candidate_hash(
        count=hash_count,
        value_sum=hash_sum,
        value_xor=hash_xor,
    )
    return GatedKernelScaleResult(
        schema_version=KERNEL_SCALE_SCHEMA_VERSION,
        quantity_gate_fraction=quantity_gate,
        limit_price_gate_ticks=price_gate,
        candidate_hash=candidate_hash,
        candidate_rows_in_calibration_dates=candidate_rows,
        accepted_edge_count=accepted_edges,
        ordinary_lane_edge_count=ordinary_edges,
        special_lane_edge_count=special_edges,
        calibration_dates=dates,
        scales=estimates,
    )


def calibrate_fixed_policy_kernel_scales(
    batches: Iterable[pa.RecordBatch | pa.Table | pd.DataFrame],
    *,
    selection_dates: Sequence[str],
    stability_dates: Sequence[str],
    theta_stability_ratio_min: float = 0.5,
    theta_stability_ratio_max: float = 2.0,
    scratch_parent: str | Path | None = None,
) -> FixedPolicyKernelScaleResult:
    """Estimate every continuous kernel with bounded, exact disk spooling."""

    selection = _normalized_unique_dates(selection_dates, "selection_dates")
    stability = _normalized_unique_dates(stability_dates, "stability_dates")
    if set(selection) & set(stability):
        raise ValueError("selection_dates and stability_dates must be disjoint")
    all_dates = (*selection, *stability)
    lower = float(theta_stability_ratio_min)
    upper = float(theta_stability_ratio_max)
    if not (math.isfinite(lower) and math.isfinite(upper) and 0 < lower <= upper):
        raise ValueError("theta stability bounds must be finite, positive, and ordered")

    scratch_base = (
        None
        if scratch_parent is None
        else Path(scratch_parent).expanduser().resolve()
    )
    if scratch_base is not None:
        scratch_base.mkdir(parents=True, exist_ok=True)
    periods = ("selection", "stability")
    period_dates = {
        "selection": frozenset(selection),
        "stability": frozenset(stability),
    }
    counters = {
        period: {
            name: {"positive": 0, "zero": 0, "missing": 0}
            for name in REGISTERED_SCALE_DEFAULTS
        }
        for period in periods
    }
    period_rows = {period: 0 for period in periods}
    candidate_rows = 0
    ordinary_edges = 0
    special_edges = 0
    policy_schemas: set[str] = set()
    policy_hashes: set[str] = set()
    hash_count = 0
    hash_sum = 0
    hash_xor = 0

    with tempfile.TemporaryDirectory(
        prefix="kernel-scale-spool-",
        dir=None if scratch_base is None else str(scratch_base),
    ) as temporary:
        spool_root = Path(temporary)
        spool_paths = {
            period: {
                name: spool_root / f"{period}.{name}.float64"
                for name in REGISTERED_SCALE_DEFAULTS
            }
            for period in periods
        }
        handles = {
            period: {
                name: spool_paths[period][name].open("wb")
                for name in REGISTERED_SCALE_DEFAULTS
            }
            for period in periods
        }
        try:
            for batch in batches:
                frame = _fixed_policy_batch_frame(batch)
                work = _normalize_fixed_policy_frame(frame)
                work = work.loc[work["date"].isin(all_dates)].reset_index(
                    drop=True
                )
                if work.empty:
                    continue
                candidate_rows += len(work)
                policy_schemas.update(
                    work["candidate_policy_schema_version"].astype(str)
                )
                policy_hashes.update(work["candidate_policy_hash"].astype(str))
                quantity_gates = work["quantity_gate_fraction"].to_numpy(
                    dtype=np.float64
                )
                if not bool(
                    np.all(
                        np.isfinite(quantity_gates)
                        & np.isclose(
                            quantity_gates,
                            FIXED_QUANTITY_GATE_FRACTION,
                            rtol=0.0,
                            atol=0.0,
                        )
                    )
                ):
                    raise ValueError(
                        "fixed-policy candidates do not bind quantity gate 0.10"
                    )
                if bool(work["price_hard_gate_applied"].astype(bool).any()):
                    raise ValueError(
                        "ordinary price hard gate is forbidden in fixed-policy data"
                    )
                if not bool(
                    work["candidate_accepted_before_overlap"].astype(bool).all()
                    and work["overlap_accepted"].astype(bool).all()
                ):
                    raise ValueError(
                        "kernel sufficient rows must contain accepted overlap "
                        "edges only"
                    )

                row_hashes = pd.util.hash_pandas_object(
                    work.loc[:, sorted(FIXED_POLICY_KERNEL_COLUMNS)],
                    index=False,
                ).to_numpy(dtype=np.uint64)
                hash_count += len(row_hashes)
                hash_sum = (
                    hash_sum + int(row_hashes.sum(dtype=np.uint64))
                ) & _HASH_MASK
                hash_xor ^= int(np.bitwise_xor.reduce(row_hashes))

                ordinary = np.isfinite(
                    work["ordinary_price_distance_ticks"].to_numpy(
                        dtype=np.float64
                    )
                )
                special = np.isfinite(
                    work["special_marketability_tick_gap"].to_numpy(
                        dtype=np.float64
                    )
                )
                ordinary_edges += int(np.count_nonzero(ordinary))
                special_edges += int(np.count_nonzero(special))
                values = {
                    "theta_wall_seconds": work[
                        "abs_delta_t_seconds"
                    ].to_numpy(dtype=np.float64),
                    "theta_events": work["abs_delta_event_count"].to_numpy(
                        dtype=np.float64
                    ),
                    "theta_qty": np.log1p(
                        work["quantity_distance_fraction"].to_numpy(
                            dtype=np.float64
                        )
                    ),
                    "theta_price_ticks": work[
                        "ordinary_price_distance_ticks"
                    ].to_numpy(dtype=np.float64),
                    "theta_bbo_ticks": work["bbo_distance_ticks"].to_numpy(
                        dtype=np.float64
                    ),
                    "theta_marketability_ticks": work[
                        "special_marketability_tick_gap"
                    ].to_numpy(dtype=np.float64),
                }
                lane_masks = {
                    "theta_wall_seconds": np.ones(len(work), dtype=bool),
                    "theta_events": np.ones(len(work), dtype=bool),
                    "theta_qty": np.ones(len(work), dtype=bool),
                    "theta_price_ticks": ordinary,
                    "theta_bbo_ticks": ordinary,
                    "theta_marketability_ticks": special,
                }
                dates = work["date"].astype(str).to_numpy()
                for period in periods:
                    period_mask = np.isin(
                        dates,
                        tuple(period_dates[period]),
                    )
                    period_rows[period] += int(np.count_nonzero(period_mask))
                    for name in REGISTERED_SCALE_DEFAULTS:
                        selected = values[name][period_mask & lane_masks[name]]
                        finite = np.isfinite(selected)
                        positive = selected[finite & (selected > 0.0)]
                        counter = counters[period][name]
                        counter["positive"] += int(positive.size)
                        counter["zero"] += int(
                            np.count_nonzero(finite & (selected == 0.0))
                        )
                        counter["missing"] += int(np.count_nonzero(~finite))
                        if positive.size:
                            np.asarray(
                                positive,
                                dtype="<f8",
                            ).tofile(handles[period][name])
        finally:
            for period_handles in handles.values():
                for handle in period_handles.values():
                    handle.close()

        if candidate_rows == 0:
            raise ValueError(
                "fixed-policy source has no rows in calibration dates"
            )
        if policy_schemas != {FIXED_CANDIDATE_POLICY_SCHEMA_VERSION}:
            raise ValueError(
                "fixed-policy calibration rejects diagnostic/legacy candidates"
            )
        if len(policy_hashes) != 1:
            raise ValueError("fixed-policy candidates mix policy hashes")
        if any(period_rows[period] == 0 for period in periods):
            raise ValueError(
                "selection and stability periods must both contain candidates"
            )

        estimates_by_period = {
            period: {
                name: _fixed_scale_estimate_from_spool(
                    spool_paths[period][name],
                    counters[period][name],
                    name=name,
                )
                for name in REGISTERED_SCALE_DEFAULTS
            }
            for period in periods
        }
        final_estimates: dict[str, ScaleEstimate] = {}
        for name in REGISTERED_SCALE_DEFAULTS:
            all_path = spool_root / f"all.{name}.float64"
            with all_path.open("wb") as destination:
                for period in periods:
                    with spool_paths[period][name].open("rb") as source:
                        shutil.copyfileobj(
                            source,
                            destination,
                            length=16 * 1024 * 1024,
                        )
            combined_counts = {
                key: sum(counters[period][name][key] for period in periods)
                for key in ("positive", "zero", "missing")
            }
            final_estimates[name] = _fixed_scale_estimate_from_spool(
                all_path,
                combined_counts,
                name=name,
            )
            all_path.unlink()
        selection_estimates = estimates_by_period["selection"]
        stability_estimates = estimates_by_period["stability"]

    ratios = {
        name: stability_estimates[name].value / selection_estimates[name].value
        for name in REGISTERED_SCALE_DEFAULTS
    }
    failures = tuple(
        f"{name} stability ratio {ratio:.12g} outside [{lower}, {upper}]"
        for name, ratio in ratios.items()
        if not (lower <= ratio <= upper)
    )
    stable = not failures
    return FixedPolicyKernelScaleResult(
        schema_version=FIXED_POLICY_KERNEL_SCALE_SCHEMA_VERSION,
        candidate_policy_schema_version=FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
        candidate_policy_hash=next(iter(policy_hashes)),
        quantity_gate_fraction=FIXED_QUANTITY_GATE_FRACTION,
        ordinary_price_hard_gate=False,
        price_semantics_version=PRICE_SEMANTICS_VERSION,
        candidate_hash=_fixed_policy_candidate_hash_from_parts(
            count=hash_count,
            value_sum=hash_sum,
            value_xor=hash_xor,
        ),
        candidate_rows_in_calibration_dates=candidate_rows,
        accepted_edge_count=candidate_rows,
        ordinary_lane_edge_count=ordinary_edges,
        special_lane_edge_count=special_edges,
        selection_dates=selection,
        stability_dates=stability,
        calibration_dates=all_dates,
        theta_stability_ratio_min=lower,
        theta_stability_ratio_max=upper,
        selection_scales=selection_estimates,
        stability_scales=stability_estimates,
        scales=final_estimates,
        stability_ratios=ratios,
        stability_status="passed" if stable else "failed",
        acceptance_status="passed" if stable else "failed",
        acceptance_failures=failures,
    )


def iter_fixed_policy_kernel_batches(
    candidate_root: str | Path,
    *,
    batch_size: int = 250_000,
) -> Iterator[pa.RecordBatch]:
    for path in discover_candidate_parquet_files(candidate_root):
        parquet = pq.ParquetFile(path)
        validate_fixed_policy_kernel_columns(parquet.schema_arrow.names)
        optional = [
            column
            for column in FIXED_POLICY_KERNEL_OPTIONAL_COLUMNS
            if column in parquet.schema_arrow.names
        ]
        yield from parquet.iter_batches(
            columns=[*FIXED_POLICY_KERNEL_COLUMNS, *optional],
            batch_size=batch_size,
        )


def calibrate_fixed_policy_kernel_scales_from_root(
    candidate_root: str | Path,
    *,
    selection_dates: Sequence[str],
    stability_dates: Sequence[str],
    theta_stability_ratio_min: float = 0.5,
    theta_stability_ratio_max: float = 2.0,
    scratch_parent: str | Path | None = None,
) -> FixedPolicyKernelScaleResult:
    return calibrate_fixed_policy_kernel_scales(
        iter_fixed_policy_kernel_batches(candidate_root),
        selection_dates=selection_dates,
        stability_dates=stability_dates,
        theta_stability_ratio_min=theta_stability_ratio_min,
        theta_stability_ratio_max=theta_stability_ratio_max,
        scratch_parent=scratch_parent,
    )


def iter_kernel_candidate_batches(
    candidate_root: str | Path,
    *,
    batch_size: int = 250_000,
) -> Iterator[pa.RecordBatch]:
    for path in discover_candidate_parquet_files(candidate_root):
        parquet = pq.ParquetFile(path)
        validate_gate_calibration_columns(parquet.schema_arrow.names)
        optional = list(
            dict.fromkeys(
                column
                for column in (
                    *GATE_CALIBRATION_OPTIONAL_COLUMNS,
                    "qty_log_distance_best",
                    "replacement_marketability",
                    "bbo_distance_ticks",
                )
                if column in parquet.schema_arrow.names
            )
        )
        yield from parquet.iter_batches(
            columns=[*GATE_CALIBRATION_COLUMNS, *optional],
            batch_size=batch_size,
        )


def calibrate_gated_kernel_scales_from_root(
    candidate_root: str | Path,
    *,
    quantity_gate_fraction: float,
    limit_price_gate_ticks: int,
    calibration_dates: Sequence[str],
) -> GatedKernelScaleResult:
    return calibrate_gated_kernel_scales(
        iter_kernel_candidate_batches(candidate_root),
        quantity_gate_fraction=quantity_gate_fraction,
        limit_price_gate_ticks=limit_price_gate_ticks,
        calibration_dates=calibration_dates,
    )


def render_scale_report(result: GatedKernelScaleResult) -> str:
    lines = [
        "# Gated Observed-Pair Kernel Scales",
        "",
        f"- Schema: `{result.schema_version}`",
        f"- Approved quantity gate: `{result.quantity_gate_fraction}`",
        f"- Approved ordinary-limit price gate: `{result.limit_price_gate_ticks}` ticks",
        f"- Candidate hash: `{result.candidate_hash}`",
        f"- Calibration dates: {', '.join(result.calibration_dates)}",
        f"- Accepted edges: {result.accepted_edge_count}",
        f"- Ordinary lane edges: {result.ordinary_lane_edge_count}",
        f"- Special/marketable lane edges: {result.special_lane_edge_count}",
        "- Labels/returns read: **no**",
        "- Randomness or synthetic samples used: **no**",
        "",
        "| Scale | Value | Positive median | N | Source | Lane | Fallback |",
        "|---|---:|---:|---:|---|---|:---:|",
    ]
    for name, estimate in result.scales.items():
        median = (
            "n/a"
            if estimate.positive_median is None
            else f"{estimate.positive_median:.12g}"
        )
        lines.append(
            f"| `{name}` | {estimate.value:.12g} | {median} | "
            f"{estimate.positive_sample_count} | `{estimate.source_column}` | "
            f"`{estimate.lane_filter}` | "
            f"{'yes' if estimate.fallback_default_not_calibrated else 'no'} |"
        )
    lines.append("")
    return "\n".join(lines)


def _legacy_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-root", required=True)
    parser.add_argument("--quantity-gate-fraction", required=True, type=float)
    parser.add_argument("--limit-price-gate-ticks", required=True, type=int)
    parser.add_argument("--calibration-dates", required=True)
    parser.add_argument("--json-output")
    parser.add_argument("--report-output")
    args = parser.parse_args(argv)
    try:
        result = calibrate_gated_kernel_scales_from_root(
            args.candidate_root,
            quantity_gate_fraction=args.quantity_gate_fraction,
            limit_price_gate_ticks=args.limit_price_gate_ticks,
            calibration_dates=_csv(args.calibration_dates),
        )
        payload = result.as_serializable()
        if args.json_output:
            path = Path(args.json_output).expanduser().resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
                + "\n",
                encoding="utf-8",
            )
        if args.report_output:
            path = Path(args.report_output).expanduser().resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render_scale_report(result), encoding="utf-8")
    except (OSError, TypeError, ValueError, KeyError) as exc:
        print(f"gated kernel calibration failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


def _batch_frame(batch: pa.RecordBatch | pa.Table | pd.DataFrame) -> pd.DataFrame:
    if isinstance(batch, pd.DataFrame):
        validate_gate_calibration_columns(batch.columns)
        return batch.copy()
    if isinstance(batch, pa.RecordBatch):
        validate_gate_calibration_columns(batch.schema.names)
        return pa.Table.from_batches([batch]).to_pandas()
    if isinstance(batch, pa.Table):
        validate_gate_calibration_columns(batch.schema.names)
        return batch.to_pandas()
    raise TypeError("candidate batch must be pandas or Arrow")


def _normalize_candidate_frame(frame: pd.DataFrame) -> pd.DataFrame:
    required = set(GATE_CALIBRATION_COLUMNS)
    missing = sorted(required - set(frame))
    if missing:
        raise KeyError(f"candidate table is missing kernel scale columns: {missing}")
    optional = [
        column
        for column in (
            "qty_log_distance_best",
            "replacement_marketability",
            "bbo_distance_ticks",
        )
        if column in frame
    ]
    work = frame.loc[:, [*GATE_CALIBRATION_COLUMNS, *optional]].copy()
    work["date"] = pd.to_datetime(work["date"], errors="coerce").dt.date.astype(str)
    if work["date"].eq("NaT").any():
        raise ValueError("candidate table contains invalid dates")
    work["code"] = work["code"].astype(str).str.zfill(6)
    for column in (
        "cancel_order_id",
        "cancel_seq",
        "replacement_order_id",
        "replacement_submit_seq",
    ):
        numeric = pd.to_numeric(work[column], errors="coerce")
        if numeric.isna().any():
            raise ValueError(f"candidate table contains invalid {column}")
        work[column] = numeric.astype(np.int64)
    for column in (
        "qty_gate_distance_fraction",
        "price_gate_distance_ticks",
        "abs_delta_t_seconds",
        "abs_delta_event_count",
        *optional,
    ):
        work[column] = pd.to_numeric(work[column], errors="coerce")
    quantity_distance = work["qty_gate_distance_fraction"].to_numpy(
        dtype=np.float64
    )
    if bool(np.any(np.isfinite(quantity_distance) & (quantity_distance < 0.0))):
        raise ValueError("candidate table contains negative quantity gate distance")
    with np.errstate(divide="ignore", invalid="ignore"):
        derived_quantity_log_distance = np.log1p(quantity_distance)
    if "qty_log_distance_best" in work:
        explicit_quantity_log_distance = work[
            "qty_log_distance_best"
        ].to_numpy(dtype=np.float64)
        comparable = (
            np.isfinite(explicit_quantity_log_distance)
            & np.isfinite(derived_quantity_log_distance)
        )
        mismatch = comparable & ~np.isclose(
            explicit_quantity_log_distance,
            derived_quantity_log_distance,
            rtol=1e-12,
            atol=1e-15,
        )
        mismatch |= np.isinf(explicit_quantity_log_distance) ^ np.isinf(
            derived_quantity_log_distance
        )
        if bool(np.any(mismatch)):
            raise ValueError(
                "candidate quantity log distance disagrees with "
                "log1p(qty_gate_distance_fraction)"
            )
    work["qty_log_distance_best"] = derived_quantity_log_distance
    lanes = set(work["price_gate_lane"].dropna().astype(str))
    if not lanes.issubset({"limit_tick", "special_or_marketable"}):
        raise ValueError("candidate table contains unsupported price lane")
    return work


def _fixed_policy_batch_frame(
    batch: pa.RecordBatch | pa.Table | pd.DataFrame,
) -> pd.DataFrame:
    if isinstance(batch, pd.DataFrame):
        validate_fixed_policy_kernel_columns(batch.columns)
        return batch.copy()
    if isinstance(batch, pa.RecordBatch):
        validate_fixed_policy_kernel_columns(batch.schema.names)
        return pa.Table.from_batches([batch]).to_pandas()
    if isinstance(batch, pa.Table):
        validate_fixed_policy_kernel_columns(batch.schema.names)
        return batch.to_pandas()
    raise TypeError("fixed-policy candidate batch must be pandas or Arrow")


def _normalize_fixed_policy_frame(frame: pd.DataFrame) -> pd.DataFrame:
    optional = [
        column
        for column in FIXED_POLICY_KERNEL_OPTIONAL_COLUMNS
        if column in frame
    ]
    work = frame.loc[:, [*FIXED_POLICY_KERNEL_COLUMNS, *optional]].copy()
    work["date"] = pd.to_datetime(work["date"], errors="coerce").dt.date.astype(str)
    if work["date"].eq("NaT").any():
        raise ValueError("fixed-policy candidate table contains invalid dates")
    work["code"] = work["code"].astype(str).str.zfill(6)
    for column in (
        "cancel_order_id",
        "cancel_seq",
        "replacement_order_id",
        "replacement_submit_seq",
    ):
        numeric = pd.to_numeric(work[column], errors="coerce")
        if numeric.isna().any():
            raise ValueError(f"fixed-policy candidate table contains invalid {column}")
        work[column] = numeric.astype(np.int64)
    for column in (
        "quantity_gate_fraction",
        "quantity_distance_fraction",
        "ordinary_price_distance_ticks",
        "bbo_distance_ticks",
        "special_marketability_tick_gap",
        "abs_delta_t_seconds",
        "abs_delta_event_count",
    ):
        work[column] = pd.to_numeric(work[column], errors="coerce")
    quantity = work["quantity_distance_fraction"].to_numpy(dtype=np.float64)
    if bool(np.any(np.isfinite(quantity) & (quantity < 0.0))):
        raise ValueError("fixed-policy candidates contain negative quantity distance")
    beyond_quantity_gate = (
        np.isfinite(quantity)
        & (quantity > FIXED_QUANTITY_GATE_FRACTION)
        & ~np.isclose(
            quantity,
            FIXED_QUANTITY_GATE_FRACTION,
            rtol=QUANTITY_GATE_BOUNDARY_RTOL,
            atol=QUANTITY_GATE_BOUNDARY_ATOL,
        )
    )
    if bool(np.any(beyond_quantity_gate)):
        raise ValueError("fixed-policy sufficient row bypasses the 10% quantity gate")
    ordinary = np.isfinite(
        work["ordinary_price_distance_ticks"].to_numpy(dtype=np.float64)
    )
    special = np.isfinite(
        work["special_marketability_tick_gap"].to_numpy(dtype=np.float64)
    )
    if bool(np.any(ordinary == special)):
        raise ValueError(
            "each fixed-policy row must identify exactly one observable price lane"
        )
    for column in (
        "candidate_policy_schema_version",
        "candidate_policy_hash",
        "quantity_selected_source",
        "quote_tick_rule_hash",
    ):
        work[column] = work[column].astype(str)
        if work[column].str.strip().eq("").any():
            raise ValueError(f"fixed-policy candidate table has blank {column}")
    return work


def _estimate_fixed_period(
    frame: pd.DataFrame,
) -> tuple[dict[str, ScaleEstimate], int, int, int]:
    ordinary = np.isfinite(
        frame["ordinary_price_distance_ticks"].to_numpy(dtype=np.float64)
    )
    special = np.isfinite(
        frame["special_marketability_tick_gap"].to_numpy(dtype=np.float64)
    )
    quantity = np.log1p(
        frame["quantity_distance_fraction"].to_numpy(dtype=np.float64)
    )
    inventory = {
        "theta_wall_seconds": (
            frame["abs_delta_t_seconds"].to_numpy(dtype=np.float64),
            np.ones(len(frame), dtype=bool),
            "abs_delta_t_seconds",
            "all_accepted",
        ),
        "theta_events": (
            frame["abs_delta_event_count"].to_numpy(dtype=np.float64),
            np.ones(len(frame), dtype=bool),
            "abs_delta_event_count",
            "all_accepted",
        ),
        "theta_qty": (
            quantity,
            np.ones(len(frame), dtype=bool),
            "log1p(quantity_distance_fraction)",
            "all_accepted",
        ),
        "theta_price_ticks": (
            frame["ordinary_price_distance_ticks"].to_numpy(dtype=np.float64),
            ordinary,
            "ordinary_price_distance_ticks",
            "ordinary_limit_only",
        ),
        "theta_bbo_ticks": (
            frame["bbo_distance_ticks"].to_numpy(dtype=np.float64),
            ordinary,
            "bbo_distance_ticks",
            "ordinary_limit_only",
        ),
        "theta_marketability_ticks": (
            frame["special_marketability_tick_gap"].to_numpy(dtype=np.float64),
            special,
            "special_marketability_tick_gap",
            "special_or_marketable_only",
        ),
    }
    estimates: dict[str, ScaleEstimate] = {}
    for name, (values, lane_mask, source, lane) in inventory.items():
        selected = np.asarray(values, dtype=np.float64)[lane_mask]
        positive = selected[np.isfinite(selected) & (selected > 0.0)]
        if positive.size == 0:
            raise ValueError(
                f"{name} has no positive observations under the fixed policy"
            )
        zero_count = int(np.count_nonzero(np.isfinite(selected) & (selected == 0.0)))
        missing_count = int(np.count_nonzero(~np.isfinite(selected)))
        median = float(np.median(positive))
        estimates[name] = ScaleEstimate(
            value=half_saturation_scale(median),
            positive_median=median,
            positive_sample_count=int(positive.size),
            source_column=source,
            lane_filter=lane,
            fallback_default_not_calibrated=False,
            zero_sample_count=zero_count,
            missing_sample_count=missing_count,
        )
    return estimates, int(ordinary.sum()), int(special.sum()), len(frame)


def _normalized_unique_dates(
    dates: Sequence[str],
    name: str,
) -> tuple[str, ...]:
    normalized = tuple(pd.Timestamp(value).date().isoformat() for value in dates)
    if not normalized or len(set(normalized)) != len(normalized):
        raise ValueError(f"{name} must be non-empty and unique")
    return normalized


def _fixed_policy_candidate_hash(frame: pd.DataFrame) -> str:
    row_hashes = pd.util.hash_pandas_object(
        frame.loc[:, sorted(FIXED_POLICY_KERNEL_COLUMNS)],
        index=False,
    ).to_numpy(dtype=np.uint64)
    return _fixed_policy_candidate_hash_from_parts(
        count=len(row_hashes),
        value_sum=int(row_hashes.sum(dtype=np.uint64)),
        value_xor=int(np.bitwise_xor.reduce(row_hashes)),
    )


def _fixed_policy_candidate_hash_from_parts(
    *,
    count: int,
    value_sum: int,
    value_xor: int,
) -> str:
    payload = (
        f"{FIXED_POLICY_KERNEL_SCALE_SCHEMA_VERSION}\0"
        f"{int(count)}\0"
        f"{int(value_sum) & _HASH_MASK:016x}\0"
        f"{int(value_xor) & _HASH_MASK:016x}"
    )
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def _fixed_scale_estimate_from_spool(
    path: Path,
    counts: Mapping[str, int],
    *,
    name: str,
) -> ScaleEstimate:
    positive_count = int(counts["positive"])
    if positive_count <= 0:
        raise ValueError(
            f"{name} has no positive observations under the fixed policy"
        )
    expected_bytes = positive_count * np.dtype("<f8").itemsize
    if path.stat().st_size != expected_bytes:
        raise ValueError(f"{name} positive-value spool size mismatch")
    values = np.memmap(
        path,
        dtype="<f8",
        mode="r+",
        shape=(positive_count,),
    )
    middle = positive_count // 2
    if positive_count % 2:
        values.partition(middle)
        median = float(values[middle])
    else:
        values.partition((middle - 1, middle))
        median = (float(values[middle - 1]) + float(values[middle])) / 2.0
    values.flush()
    del values
    source_column, lane_filter = _FIXED_SCALE_SOURCE_CONTRACT[name]
    return ScaleEstimate(
        value=half_saturation_scale(median),
        positive_median=median,
        positive_sample_count=positive_count,
        source_column=source_column,
        lane_filter=lane_filter,
        fallback_default_not_calibrated=False,
        zero_sample_count=int(counts["zero"]),
        missing_sample_count=int(counts["missing"]),
    )


def _extend(
    target: list[np.ndarray],
    series: pd.Series,
    mask: np.ndarray,
) -> None:
    selected = pd.to_numeric(series, errors="coerce").to_numpy(
        dtype=np.float64
    )[mask]
    positive = selected[np.isfinite(selected) & (selected > 0.0)]
    if positive.size:
        target.append(np.asarray(positive, dtype=np.float64))


def _observed_positive_half_saturation_chunks(
    chunks: Sequence[np.ndarray],
    *,
    source_column: str,
    lane_filter: str,
    fallback_default: float,
) -> ScaleEstimate:
    if not chunks:
        return observed_positive_half_saturation(
            (),
            source_column=source_column,
            lane_filter=lane_filter,
            fallback_default=fallback_default,
        )
    positive = (
        np.asarray(chunks[0], dtype=np.float64)
        if len(chunks) == 1
        else np.concatenate(chunks)
    )
    median = float(np.median(positive))
    return ScaleEstimate(
        value=half_saturation_scale(median),
        positive_median=median,
        positive_sample_count=int(positive.size),
        source_column=source_column,
        lane_filter=lane_filter,
        fallback_default_not_calibrated=False,
    )


def _candidate_hash(*, count: int, value_sum: int, value_xor: int) -> str:
    payload = (
        "candidate_gate_calibration_v2\0"
        f"{count}\0{value_sum:016x}\0{value_xor:016x}"
    )
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def _csv(value: str) -> tuple[str, ...]:
    values = tuple(part.strip() for part in value.split(",") if part.strip())
    if not values:
        raise ValueError("calibration dates must not be empty")
    return values


def render_fixed_policy_scale_report(
    result: FixedPolicyKernelScaleResult,
) -> str:
    lines = [
        "# Fixed-Policy Continuous Kernel Scales",
        "",
        f"- Schema: `{result.schema_version}`",
        f"- Candidate policy: `{result.candidate_policy_schema_version}`",
        f"- Candidate policy hash: `{result.candidate_policy_hash}`",
        f"- Quantity hard gate: `{result.quantity_gate_fraction}`",
        "- Ordinary price hard gate: **disabled**",
        f"- Price semantics: `{result.price_semantics_version}`",
        f"- Candidate hash: `{result.candidate_hash}`",
        f"- Selection dates: {', '.join(result.selection_dates)}",
        f"- Stability dates: {', '.join(result.stability_dates)}",
        f"- Stability status: **{result.stability_status}**",
        "- Labels/returns read: **no**",
        "- Randomness or synthetic samples used: **no**",
        "",
        "| Scale | Final | Selection | Stability | Ratio | Positive N | Zero N | Missing N |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, estimate in result.scales.items():
        lines.append(
            f"| `{name}` | {estimate.value:.12g} | "
            f"{result.selection_scales[name].value:.12g} | "
            f"{result.stability_scales[name].value:.12g} | "
            f"{result.stability_ratios[name]:.12g} | "
            f"{estimate.positive_sample_count} | {estimate.zero_sample_count} | "
            f"{estimate.missing_sample_count} |"
        )
    if result.acceptance_failures:
        lines.extend(("", "## Acceptance failures", ""))
        lines.extend(f"- {failure}" for failure in result.acceptance_failures)
    lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    legacy_flags = {
        "--quantity-gate-fraction",
        "--limit-price-gate-ticks",
        "--calibration-dates",
    }
    if legacy_flags & set(arguments):
        return _legacy_main(arguments)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-root", required=True)
    parser.add_argument("--selection-dates", required=True)
    parser.add_argument("--stability-dates", required=True)
    parser.add_argument("--theta-stability-ratio-min", type=float, default=0.5)
    parser.add_argument("--theta-stability-ratio-max", type=float, default=2.0)
    parser.add_argument("--scratch-root")
    parser.add_argument("--json-output")
    parser.add_argument("--report-output")
    args = parser.parse_args(arguments)
    try:
        result = calibrate_fixed_policy_kernel_scales_from_root(
            args.candidate_root,
            selection_dates=_csv(args.selection_dates),
            stability_dates=_csv(args.stability_dates),
            theta_stability_ratio_min=args.theta_stability_ratio_min,
            theta_stability_ratio_max=args.theta_stability_ratio_max,
            scratch_parent=args.scratch_root,
        )
        payload = result.as_serializable()
        if args.json_output:
            path = Path(args.json_output).expanduser().resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
                + "\n",
                encoding="utf-8",
            )
        if args.report_output:
            path = Path(args.report_output).expanduser().resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render_fixed_policy_scale_report(result), encoding="utf-8")
    except (OSError, TypeError, ValueError, KeyError) as exc:
        print(f"fixed-policy kernel calibration failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
