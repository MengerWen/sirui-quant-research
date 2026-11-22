"""Resumable full-sample orchestration for configured formal factor windows.

This module reuses accepted company Doris L1 reference caches, the one-plan-
per-date snapshot scheduler, and the formal single-replay engine.  New formal
quote-tick runs also execute a bounded preflight over Doris daily bars and the
installed RQData implementation before any L2 work starts.
"""

from __future__ import annotations

from .run_spec import (FormalResources, FormalScope, FormalExecution, FormalDependencies,
    FormalPanelSpec, FormalRunSpec, RESEARCH_START, RESEARCH_END, PHASE_BOUNDS,
    _normalise_date, resolve_phase_bounds)

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import time as wall_time
from functools import lru_cache
import hashlib
import gzip
import inspect
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import traceback
from types import MappingProxyType
from typing import Callable, Mapping, Sequence
from uuid import uuid4

import pandas as pd
import pyarrow.parquet as pq

from ..config import BenchConfig
from ..formal_feature_scope import feature_scope_for_transfer, restore_feature_scope_transfer
from ..formal_artifact_commit import COMMIT_SCHEMA_VERSION, FACTOR_BLOCK_SCHEMA_VERSION, begin_artifact_generation, write_factor_block_generation
from .artifacts import Artifact, persisted_artifacts
from ..formal_calibration_sufficient import CALIBRATION_SUFFICIENT_SCHEMA_VERSION, CalibrationSufficientResult, CalibrationSufficientSink, calibration_sufficient_from_store, read_calibration_sufficient, write_calibration_sufficient
from ..formal_candidate_gates import CandidateGateConfig
from ..formal_fixed_candidate_policy import FIXED_CANDIDATE_POLICY
from ..formal_engine import EngineConfig, FormalFactorEngine, PreregisterCatalog, SHARED_ARTIFACT_PHASES
from ..replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions
from ..formal_exactness import frame_exactness_identity, identities_sha256
from ..formal_f40_execution import F40Execution, current_f40_execution, f40_execution
from ..formal_pair_batch_execution import PairBatchExecution, current_pair_batch_execution, pair_batch_execution
from ..formal_pair_shard_execution import PairShardExecution, current_pair_shard_execution, pair_shard_execution
from ..formal_pair_native import PairNativeExecution, current_pair_native_execution, pair_native_execution
from ..formal_array_native import ArrayNativeExecution, current_array_native_execution, array_native_execution
from ..formal_event_replay import EVENT_REPLAY_MODES
from .evaluation import EvaluationBinding, FactorWindowSpec, FormalEvaluationSpecs, FormalLabelSpec, IntradayLabelSpec, default_factor_window_spec, load_formal_evaluation_specs
from ..formal_day_buckets import DEFAULT_DERIVED_BUCKET_COUNT, day_bucket_committed, merge_day_fragments
from ..formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS, write_raw_bank_audit_fragments, CALIBRATION_KIND, GATE_CALIBRATION_KIND, HIST_OBSERVATION_FRAME_TO_KIND, DerivedFragment, GateCalibrationCandidateSink, validate_derived_scratch_root, write_calibration_fragment, write_hist_observation_fragments
from ..formal_order_audit_storage import required_order_audit_kinds
from ..formal_pairing import PAIR_CANDIDATE_BASE_COLUMNS, PAIR_CANDIDATE_DERIVED_COLUMNS, PAIR_CANDIDATE_SCHEMA_VERSION, PairCandidateBuildTarget, PairCandidateStore, read_pair_candidate_store, write_pair_candidates
from ..formal_pair_execution import PAIR_SCORING_MODES, TRAIN_ARTIFACT_MODES, PairExecutionPlan, plan_pair_execution


from ..formal_pair_stream import ReducedPairCandidateSource
from ..formal_response_engine import RESPONSE_EXECUTION_MODES
from ..historical_baselines import load_hist_baseline_bundle
from ..paths import DEFAULT_FORMAL_EVALUATION_CONFIG, DEFAULT_FORMAL_LABEL_CONFIG, DEFAULT_FORMAL_FACTOR_PREREGISTER, DEFAULT_FORMAL_PARAMS_FROZEN, DEFAULT_OUTPUT_ROOT, formal_l2_availability_manifest_path, formal_l2_availability_path, formal_label_shard_manifest_path, formal_label_shard_path, formal_calibration_pair_sufficient_root, formal_pair_candidate_root, formal_panel_root, formal_panel_shard_path, formal_panel_telemetry_path, hist_baseline_frozen_path


FORMAL_PANEL_CONSUMER_NAME = "formal_panel_win0930_1030"
FORMAL_PANEL_RUNNER_SCHEMA_VERSION = "formal_panel_runner_v3"
FORMAL_MULTIWINDOW_RUNNER_SCHEMA_VERSION = "formal_multiwindow_runner_v2"
FORMAL_L2_AVAILABILITY_SCHEMA_VERSION = "formal_l2_availability_v1"
PAIR_SINK_CONTRACT_VERSION = "pair_sink_contract_v1"
UNIVERSE_VERSION = "doris_l1_instruments_szse_cs_pit_v2"
L2_TABLES = ("order", "trade", "cancel")
L2_PROVIDER = "Apache Doris"
DEFAULT_HOT_SCRATCH_WARNING_BYTES = 4 * 1024**3
DEFAULT_HOT_SCRATCH_HARD_LIMIT_BYTES = 8 * 1024**3


def _hot_scratch_limits() -> tuple[int, int]:
    warning = int(
        os.environ.get(
            "SIRUI_HOT_SCRATCH_WARNING_BYTES",
            DEFAULT_HOT_SCRATCH_WARNING_BYTES,
        )
    )
    hard = int(
        os.environ.get(
            "SIRUI_HOT_SCRATCH_HARD_LIMIT_BYTES",
            DEFAULT_HOT_SCRATCH_HARD_LIMIT_BYTES,
        )
    )
    if warning <= 0 or hard <= 0 or warning > hard:
        raise ValueError("hot scratch warning/hard limits are invalid")
    return warning, hard


def _run_scheduler(
    scheduler,
    plans,
    *,
    manifest_path: Path,
    progress_hot_root: Path,
    on_day_complete,
):
    """Use hot progress persistence when supported by the scheduler runtime."""

    kwargs = {
        "manifest_path": manifest_path,
        "on_day_complete": on_day_complete,
    }
    parameters = inspect.signature(scheduler.run).parameters
    if "progress_path" in parameters:
        kwargs.update(
            {
                "progress_path": manifest_path.with_name(
                    f"{manifest_path.stem}.progress.jsonl"
                ),
                "progress_hot_path": (
                    progress_hot_root
                    / "scheduler-progress"
                    / f"{manifest_path.stem}.progress.jsonl"
                ),
                "progress_checkpoint_interval_seconds": 300.0,
            }
        )
    return scheduler.run(plans, **kwargs)


def _resolve_progress_hot_root(
    *,
    derived_scratch_root: str | Path,
    output_root: str | Path,
    run_id: str,
) -> Path:
    """Resolve an isolated local root for high-frequency worker progress."""

    configured = os.environ.get("SIRUI_PROGRESS_HOT_ROOT", "").strip()
    base = (
        Path(configured)
        if configured
        else Path(tempfile.gettempdir()) / "sirui-formal-progress"
    )
    base = validate_derived_scratch_root(base, output_root=output_root)
    scratch = Path(derived_scratch_root).expanduser().resolve()
    if base == scratch or base in scratch.parents or scratch in base.parents:
        raise ValueError(
            "progress hot root must be disjoint from derived scratch root"
        )
    return base / str(run_id)


L2_SOURCE_GATEWAY = "lv2_snapshot_workspace/src/snapshot/io.py"
# Compatibility fallback for the legacy single-window audit helper.  Formal
# single- and multi-window runners derive their query cutoff from window specs.
FORMAL_L2_DATA_TIME_CUTOFF = "10:30:00"
FORMAL_L2_TABLE_PARALLELISM = 3
FORMAL_L2_STREAM_PRIORITY_LIMIT = 64
FORMAL_L2_COLUMNS_BY_TABLE = {
    "order": (
        "seq",
        "channel_no",
        "code",
        "qty",
        "price",
        "data_time",
        "side",
        "order_id",
        "ord_type",
    ),
    "trade": (
        "seq",
        "channel_no",
        "code",
        "qty",
        "price",
        "data_time",
        "side",
        "bid_id",
        "ask_id",
    ),
    "cancel": (
        "seq",
        "channel_no",
        "code",
        "qty",
        "data_time",
        "side",
        "order_id",
    ),
}


@lru_cache(maxsize=32)
def _frozen_activity_priority_rows(
    path_text: str,
) -> tuple[tuple[str, str, float], ...]:
    """Read the small scheduling-only projection of a frozen PIT baseline."""

    path = Path(path_text)
    if not path.is_file():
        return ()
    table = pq.read_table(
        path,
        columns=[
            "code",
            "version_date",
            "fallback_level",
            "activity_rate_median",
        ],
    )
    frame = table.to_pandas()
    frame = frame.loc[
        pd.to_numeric(frame["fallback_level"], errors="coerce").eq(1)
    ].copy()
    if frame.empty:
        return ()
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    frame["version_date"] = frame["version_date"].astype(str)
    frame["activity_rate_median"] = pd.to_numeric(
        frame["activity_rate_median"], errors="coerce"
    )
    frame = frame.dropna(subset=["activity_rate_median"])
    return tuple(
        (str(row.code), str(row.version_date), float(row.activity_rate_median))
        for row in frame.itertuples(index=False)
    )


def _formal_stream_priority_codes(
    output_root: Path,
    day: str,
    expected_codes: Sequence[str],
    *,
    window_tokens: Sequence[str],
    limit: int = FORMAL_L2_STREAM_PRIORITY_LIMIT,
) -> tuple[str, ...]:
    """Select a PIT-safe hot set; lexical order matches the Doris query."""

    expected = set(str(code) for code in expected_codes)
    if not expected or int(limit) <= 0:
        return ()
    cutoff = pd.Timestamp(day)
    combined: defaultdict[str, float] = defaultdict(float)
    for token in dict.fromkeys(str(value) for value in window_tokens):
        path = hist_baseline_frozen_path(
            output_root,
            "activity",
            window_token=token,
        )
        rows = _frozen_activity_priority_rows(str(path.resolve()))
        eligible = [
            (code, score)
            for code, version_date, score in rows
            if code in expected
            and pd.notna(score)
            and pd.Timestamp(version_date) < cutoff
        ]
        if not eligible:
            continue
        per_code: defaultdict[str, float] = defaultdict(float)
        for code, score in eligible:
            per_code[code] += max(0.0, float(score))
        scale = max(per_code.values(), default=0.0)
        if scale <= 0.0:
            continue
        for code, score in per_code.items():
            combined[code] += score / scale
    hottest = sorted(
        combined,
        key=lambda code: (-combined[code], code),
    )[: min(int(limit), len(expected))]
    return tuple(sorted(hottest))


def _engine_historical_baseline_kinds(engine: object) -> tuple[str, ...]:
    """Default custom/test engines to the legacy all-kind dependency set."""

    value = getattr(engine, "historical_baseline_kinds", None)
    return (
        tuple(value)
        if value is not None
        else tuple(HIST_OBSERVATION_FRAME_TO_KIND)
    )


def formal_panel_consumer_name(window_spec: FactorWindowSpec) -> str:
    if not isinstance(window_spec, FactorWindowSpec):
        raise TypeError("window_spec must be a FactorWindowSpec")
    return f"formal_panel_{window_spec.output_token.replace('win_', 'win', 1)}"

_PAIR_CANDIDATE_COUNTER_FIELDS = (
    "pair_raw_time_window_count",
    "pair_qty_gate_rejected_count",
    "pair_limit_price_gate_rejected_count",
    "pair_quantity_unobservable_rejected_count",
    "pair_quantity_distance_rejected_count",
    "pair_ordinary_price_unobservable_rejected_count",
    "pair_ordinary_price_distance_rejected_count",
    "pair_special_price_unobservable_rejected_count",
    "pair_gate_accepted_count",
    "pair_candidate_raw_pair_count",
    "pair_candidate_basic_rejected_count",
    "pair_candidate_overlap_checked_count",
    "pair_candidate_accepted_pair_count",
    "pair_candidate_rows",
    "pair_candidate_batches",
    "pair_candidate_arrow_bytes",
    "pair_candidate_max_raw_pairs",
    "pair_candidate_max_output_batch_rows",
    "pair_candidate_segment_rejected_count",
    "pair_candidate_missing_segment_rejected_count",
    "pair_candidate_replace_first_live_count",
    "pair_candidate_replace_first_traded_count",
    "pair_candidate_batch_row_bound",
)
_STOCK_DAY_PHASE_FIELDS = (
    "input_validation",
    "event_conversion",
    "baseline_lookup",
    *SHARED_ARTIFACT_PHASES,
    "shared_artifact_build_total",
    "baseline_validation",
    "scorer_total",
    "aggregation_total",
    "pair_writer_open",
    "pair_batch_encode",
    "pair_batch_write",
    "pair_writer_close",
    "pair_internal_finalize",
    "pair_external_finalize",
    "pair_finalize_write",
    "worker_total",
)
_SCHEDULER_PHASE_FIELDS = (
    "parent_prepare_and_submit",
    "queue_wait",
    "worker_execution",
    "parent_receive",
)


def _discard_empty_generation(generation_root: Path) -> None:
    """Remove only a current-call generation when it contains no component."""

    try:
        generation_root.rmdir()
    except OSError:
        return
    try:
        generation_root.parent.rmdir()
    except OSError:
        pass


@dataclass(frozen=True)
class FormalPanelRun:
    dates: tuple[str, ...]
    processed_dates: tuple[str, ...]
    skipped_dates: tuple[str, ...]
    failed_dates: tuple[str, ...]
    shard_paths: tuple[Path, ...]
    manifests: tuple[dict[str, object], ...]
    scheduler_run: object | None


@dataclass(frozen=True)
class FormalLabelFamilyRun:
    dates: tuple[str, ...]
    processed_dates: tuple[str, ...]
    skipped_dates: tuple[str, ...]
    failed_dates: tuple[str, ...]
    shard_paths: tuple[Path, ...]
    manifests: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class FormalMultiWindowRun:
    dates: tuple[str, ...]
    window_runs: Mapping[str, FormalPanelRun]
    query_data_time_upper_bound: str
    query_data_time_intervals: Mapping[
        str, tuple[tuple[str | None, str], ...]
    ]
    consumer_order: tuple[str, ...]
    scheduler_run: object | None
    label_runs: Mapping[str, FormalLabelFamilyRun] = field(default_factory=dict)
    complete_manifest_path: Path | None = None
    phase_seconds: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class _DateFilteredConsumer:
    handler: object
    active_dates: frozenset[str]

    @property
    def profile_code(self) -> str:
        return str(getattr(self.handler, "profile_code", ""))

    @property
    def profile_date(self) -> str:
        return str(getattr(self.handler, "profile_date", ""))

    @property
    def profile_output(self) -> object:
        return getattr(self.handler, "profile_output", None)

    def prepare_profile(self, item):
        prepare = getattr(self.handler, 'prepare_profile', None)
        if prepare is not None and str(item.date) in self.active_dates:
            prepare(item)

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput

        if str(item.date) not in self.active_dates:
            return ConsumerOutput(payload={"resume_skipped": True})
        return self.handler(item)


def _pair_candidate_telemetry(store: object) -> dict[str, object]:
    """Project builder counters into the stable stock-day payload contract."""

    if isinstance(store, (PairCandidateStore, ReducedPairCandidateSource)):
        stats = store.stats
        stream_telemetry = dict(store.stream_telemetry)
        replacement_order_ids = store.replacement_order_ids()
        replacement_order_ids_hash = hashlib.sha256(
            replacement_order_ids.astype("<i8", copy=False).tobytes()
        ).hexdigest()
        logical_fingerprint = (
            getattr(store, "_logical_fingerprint", None)
            if isinstance(store, PairCandidateStore)
            else store.logical_fingerprint
        )
        return {
            "pair_raw_time_window_count": int(stats.raw_pair_count),
            "pair_qty_gate_rejected_count": int(
                stats.pair_qty_gate_rejected_count
            ),
            "pair_limit_price_gate_rejected_count": int(
                stats.pair_limit_price_gate_rejected_count
            ),
            "pair_quantity_unobservable_rejected_count": int(
                stats.pair_quantity_unobservable_rejected_count
            ),
            "pair_quantity_distance_rejected_count": int(
                stats.pair_quantity_distance_rejected_count
            ),
            "pair_ordinary_price_unobservable_rejected_count": int(
                stats.pair_ordinary_price_unobservable_rejected_count
            ),
            "pair_ordinary_price_distance_rejected_count": int(
                stats.pair_ordinary_price_distance_rejected_count
            ),
            "pair_special_price_unobservable_rejected_count": int(
                stats.pair_special_price_unobservable_rejected_count
            ),
            "pair_gate_accepted_count": int(
                stats.pair_gate_accepted_count
            ),
            "pair_no_event_cap": bool(
                getattr(store, "_metadata", {}).get(
                    "pair_candidate_window_events"
                )
                is None
            ),
            "pair_gate_seconds": float(stats.pair_gate_seconds),
            "pair_candidate_raw_pair_count": int(stats.raw_pair_count),
            "pair_candidate_basic_rejected_count": int(
                stats.basic_rejected_count
            ),
            "pair_candidate_overlap_checked_count": int(
                stats.overlap_checked_count
            ),
            "pair_candidate_accepted_pair_count": int(
                stats.accepted_pair_count
            ),
            "pair_candidate_rows": int(stats.candidate_row_count),
            "pair_candidate_batches": int(stats.batch_count),
            "pair_candidate_arrow_bytes": int(stats.arrow_bytes),
            "pair_candidate_max_raw_pairs": int(stats.max_raw_pair_count),
            "pair_candidate_max_output_batch_rows": int(
                stats.max_output_batch_rows
            ),
            "pair_candidate_build_seconds": float(stats.build_seconds),
            "pair_candidate_enumerated": True,
            "pair_candidate_materialized": isinstance(
                store, PairCandidateStore
            ),
            "pair_candidate_logical_fingerprint": (
                str(logical_fingerprint) if logical_fingerprint else ""
            ),
            "pair_candidate_replacement_order_id_count": int(
                replacement_order_ids.size
            ),
            "pair_candidate_replacement_order_ids_hash": (
                replacement_order_ids_hash
            ),
            "pair_candidate_store_mode": (
                "parquet"
                if isinstance(store, PairCandidateStore)
                else "summary"
            ),
            "pair_candidate_schema_version": store.schema_version,
            "candidate_policy_schema_version": "fixed_candidate_policy_v1",
            "candidate_policy_hash": FIXED_CANDIDATE_POLICY.policy_hash,
            "quantity_gate_fraction": 0.10,
            "ordinary_price_hard_gate": False,
            "price_semantics_version": "continuous_price_no_hard_gate_v1",
            "pair_candidate_persisted_column_count": len(
                PAIR_CANDIDATE_BASE_COLUMNS
            ),
            "pair_candidate_derived_column_count": len(
                PAIR_CANDIDATE_DERIVED_COLUMNS
            ),
            "pair_candidate_segment_rejected_count": int(
                stats.segment_rejected_count
            ),
            "pair_candidate_missing_segment_rejected_count": int(
                stats.missing_segment_rejected_count
            ),
            "pair_candidate_replace_first_live_count": int(
                stats.replace_first_live_count
            ),
            "pair_candidate_replace_first_traded_count": int(
                stats.replace_first_traded_count
            ),
            "pair_candidate_batch_row_bound": int(store.batch_size),
            "pair_stream_telemetry_enabled": bool(
                stream_telemetry.get("enabled", False)
            ),
            "pair_sink_telemetry": dict(
                stream_telemetry.get("sinks", {})
            ),
            "price_tick_telemetry": dict(
                stream_telemetry.get("price_tick_telemetry", {})
            ),
        }
    # Test doubles and legacy no-data callers may still expose an empty frame.
    if store is None or (isinstance(store, pd.DataFrame) and store.empty):
        return {
            "pair_raw_time_window_count": 0,
            "pair_qty_gate_rejected_count": 0,
            "pair_limit_price_gate_rejected_count": 0,
            "pair_quantity_unobservable_rejected_count": 0,
            "pair_quantity_distance_rejected_count": 0,
            "pair_ordinary_price_unobservable_rejected_count": 0,
            "pair_ordinary_price_distance_rejected_count": 0,
            "pair_special_price_unobservable_rejected_count": 0,
            "pair_gate_accepted_count": 0,
            "pair_no_event_cap": True,
            "pair_gate_seconds": 0.0,
            "pair_candidate_raw_pair_count": 0,
            "pair_candidate_basic_rejected_count": 0,
            "pair_candidate_overlap_checked_count": 0,
            "pair_candidate_accepted_pair_count": 0,
            "pair_candidate_rows": 0,
            "pair_candidate_batches": 0,
            "pair_candidate_arrow_bytes": 0,
            "pair_candidate_max_raw_pairs": 0,
            "pair_candidate_max_output_batch_rows": 0,
            "pair_candidate_build_seconds": 0.0,
            "pair_candidate_enumerated": False,
            "pair_candidate_materialized": False,
            "pair_candidate_logical_fingerprint": "",
            "pair_candidate_replacement_order_id_count": 0,
            "pair_candidate_replacement_order_ids_hash": hashlib.sha256(
                b""
            ).hexdigest(),
            "pair_candidate_store_mode": "parquet",
            "pair_candidate_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "candidate_policy_schema_version": "fixed_candidate_policy_v1",
            "candidate_policy_hash": FIXED_CANDIDATE_POLICY.policy_hash,
            "quantity_gate_fraction": 0.10,
            "ordinary_price_hard_gate": False,
            "price_semantics_version": "continuous_price_no_hard_gate_v1",
            "pair_candidate_persisted_column_count": len(
                PAIR_CANDIDATE_BASE_COLUMNS
            ),
            "pair_candidate_derived_column_count": len(
                PAIR_CANDIDATE_DERIVED_COLUMNS
            ),
            "pair_candidate_segment_rejected_count": 0,
            "pair_candidate_missing_segment_rejected_count": 0,
            "pair_candidate_replace_first_live_count": 0,
            "pair_candidate_replace_first_traded_count": 0,
            "pair_candidate_batch_row_bound": 250_000,
            "pair_stream_telemetry_enabled": True,
            "pair_sink_telemetry": {},
            "price_tick_telemetry": {},
        }
    raise TypeError("pair candidate telemetry requires a PairCandidateStore")


def _pair_candidate_payload_for_day(
    payload: Mapping[str, object],
    *,
    code: str,
) -> dict[str, object]:
    normalized = dict(payload)
    normalized.setdefault(
        "pair_raw_time_window_count",
        normalized.get("pair_candidate_raw_pair_count", 0),
    )
    normalized.setdefault("pair_qty_gate_rejected_count", 0)
    normalized.setdefault("pair_limit_price_gate_rejected_count", 0)
    normalized.setdefault("pair_quantity_unobservable_rejected_count", 0)
    normalized.setdefault(
        "pair_quantity_distance_rejected_count",
        normalized.get("pair_qty_gate_rejected_count", 0),
    )
    normalized.setdefault("pair_ordinary_price_unobservable_rejected_count", 0)
    normalized.setdefault(
        "pair_ordinary_price_distance_rejected_count",
        normalized.get("pair_limit_price_gate_rejected_count", 0),
    )
    normalized.setdefault(
        "pair_special_price_unobservable_rejected_count",
        0,
    )
    normalized.setdefault(
        "pair_gate_accepted_count",
        normalized.get("pair_candidate_overlap_checked_count", 0),
    )
    required = {
        *_PAIR_CANDIDATE_COUNTER_FIELDS,
        "pair_candidate_build_seconds",
        "pair_candidate_store_mode",
        "pair_candidate_schema_version",
        "pair_candidate_persisted_column_count",
        "pair_candidate_derived_column_count",
    }
    missing = sorted(required.difference(normalized))
    if missing:
        raise KeyError(f"missing fields {missing}")
    projected = {"code": str(code)}
    for name in _PAIR_CANDIDATE_COUNTER_FIELDS:
        value = int(normalized[name])
        if value < 0:
            raise ValueError(f"{name} must be non-negative")
        projected[name] = value
    build_seconds = float(normalized["pair_candidate_build_seconds"])
    if build_seconds < 0:
        raise ValueError("pair_candidate_build_seconds must be non-negative")
    projected.update(
        {
            "pair_candidate_build_seconds": build_seconds,
            "pair_candidate_store_mode": str(
                normalized["pair_candidate_store_mode"]
            ),
            "pair_candidate_schema_version": str(
                normalized["pair_candidate_schema_version"]
            ),
            "candidate_policy_schema_version": str(
                normalized.get(
                    "candidate_policy_schema_version",
                    "fixed_candidate_policy_v1",
                )
            ),
            "candidate_policy_hash": str(
                normalized.get(
                    "candidate_policy_hash",
                    FIXED_CANDIDATE_POLICY.policy_hash,
                )
            ),
            "quantity_gate_fraction": float(
                normalized.get("quantity_gate_fraction", 0.10)
            ),
            "ordinary_price_hard_gate": bool(
                normalized.get("ordinary_price_hard_gate", False)
            ),
            "price_semantics_version": str(
                normalized.get(
                    "price_semantics_version",
                    "continuous_price_no_hard_gate_v1",
                )
            ),
            "pair_candidate_persisted_column_count": int(
                normalized["pair_candidate_persisted_column_count"]
            ),
            "pair_candidate_derived_column_count": int(
                normalized["pair_candidate_derived_column_count"]
            ),
            "pair_candidate_enumerated": bool(
                payload.get("pair_candidate_enumerated", True)
            ),
            "pair_candidate_materialized": bool(
                payload.get(
                    "pair_candidate_materialized",
                    str(normalized["pair_candidate_store_mode"]) == "parquet",
                )
            ),
            "pair_candidate_logical_fingerprint": str(
                payload.get("pair_candidate_logical_fingerprint", "")
            ),
            "pair_candidate_replacement_order_id_count": int(
                payload.get("pair_candidate_replacement_order_id_count", 0)
            ),
            "pair_candidate_replacement_order_ids_hash": str(
                payload.get(
                    "pair_candidate_replacement_order_ids_hash",
                    hashlib.sha256(b"").hexdigest(),
                )
            ),
            "pair_stream_telemetry_enabled": bool(
                payload.get("pair_stream_telemetry_enabled", False)
            ),
            "pair_sink_telemetry": dict(
                payload.get("pair_sink_telemetry", {})
            ),
            "price_tick_telemetry": dict(
                payload.get("price_tick_telemetry", {})
            ),
        }
    )
    if projected["pair_candidate_store_mode"] not in {"parquet", "summary"}:
        raise ValueError(
            "pair_candidate_store_mode must be parquet or summary"
        )
    if projected["pair_candidate_materialized"] != (
        projected["pair_candidate_store_mode"] == "parquet"
    ):
        raise ValueError("pair candidate materialization contradicts store mode")
    if (
        projected["pair_candidate_schema_version"]
        != PAIR_CANDIDATE_SCHEMA_VERSION
    ):
        raise ValueError(
            f"pair candidate schema must be {PAIR_CANDIDATE_SCHEMA_VERSION}"
        )
    stock_funnel = _pair_candidate_funnel_payload(
        projected,
        sink_telemetry=projected["pair_sink_telemetry"],
        calibration_sweep_only=False,
    )
    if not (
        stock_funnel["upstream_conserved"]
        and stock_funnel["candidate_conserved"]
        and stock_funnel["all_sink_rows_conserved"]
    ):
        raise ValueError(f"pair candidate funnel is not conserved for {code}")
    projected["pair_candidate_funnel"] = stock_funnel
    return projected


def _stock_response_telemetry_for_day(
    payload: Mapping[str, object],
    *,
    code: str,
) -> dict[str, object]:
    raw = payload.get("pair_reduction_telemetry", {})
    telemetry = raw if isinstance(raw, Mapping) else {}
    evaluator_raw = telemetry.get("response_evaluator", {})
    evaluator = (
        dict(evaluator_raw)
        if isinstance(evaluator_raw, Mapping)
        else {}
    )
    transforms_raw = telemetry.get("transforms", {})
    transforms = (
        {
            str(identity): dict(metrics)
            for identity, metrics in transforms_raw.items()
            if isinstance(metrics, Mapping)
            and bool(metrics.get("response", False))
        }
        if isinstance(transforms_raw, Mapping)
        else {}
    )
    scalar_names = (
        "response_dataframe_build_count",
        "response_dataframe_copy_count",
        "response_dataframe_copy_bytes",
        "response_candidate_dict_count",
        "response_candidate_list_count",
        "response_bounded_output_dataframe_build_count",
        "pair_stock_context_retained_bytes",
        "response_stock_context_retained_bytes",
        "market_impact_index_retained_bytes",
        "market_impacts_dataframe_retained_bytes",
        "pair_response_simultaneous_retained_bytes",
    )
    return {
        "code": str(code),
        "response_execution_mode": str(
            telemetry.get("response_execution_mode", "")
        ),
        **{
            name: telemetry.get(name, 0)
            for name in scalar_names
        },
        "response_evaluator": evaluator,
        "response_transforms": transforms,
    }


def _pair_candidate_funnel_payload(
    values: Mapping[str, object],
    *,
    sink_telemetry: Mapping[str, object],
    calibration_sweep_only: bool,
) -> dict[str, object]:
    """Build the v3 calibration funnel only from upstream builder counters."""

    raw = int(values["pair_candidate_raw_pair_count"])
    basic = int(values["pair_candidate_basic_rejected_count"])
    segment = int(values["pair_candidate_segment_rejected_count"])
    missing_segment = int(
        values["pair_candidate_missing_segment_rejected_count"]
    )
    quantity_unobservable = int(
        values["pair_quantity_unobservable_rejected_count"]
    )
    quantity_distance = int(values["pair_quantity_distance_rejected_count"])
    ordinary_price_unobservable = int(
        values["pair_ordinary_price_unobservable_rejected_count"]
    )
    ordinary_price_distance = int(
        values["pair_ordinary_price_distance_rejected_count"]
    )
    special_price = int(
        values["pair_special_price_unobservable_rejected_count"]
    )
    gate_accepted = int(values["pair_gate_accepted_count"])
    overlap_checked = int(values["pair_candidate_overlap_checked_count"])
    candidate_accepted = int(values["pair_candidate_accepted_pair_count"])
    candidate_rows = int(values["pair_candidate_rows"])
    counters = (
        raw,
        basic,
        segment,
        missing_segment,
        quantity_unobservable,
        quantity_distance,
        ordinary_price_unobservable,
        ordinary_price_distance,
        special_price,
        gate_accepted,
        overlap_checked,
        candidate_accepted,
        candidate_rows,
    )
    if any(value < 0 for value in counters):
        raise ValueError("pair candidate funnel counters must be non-negative")
    if candidate_accepted > overlap_checked:
        raise ValueError("candidate accepted count exceeds overlap checks")
    overlap_rejected = overlap_checked - candidate_accepted
    upstream_conserved = raw == (
        basic
        + segment
        + missing_segment
        + quantity_unobservable
        + quantity_distance
        + ordinary_price_unobservable
        + ordinary_price_distance
        + special_price
        + overlap_checked
    )
    candidate_conserved = (
        gate_accepted == overlap_checked
        and candidate_accepted == candidate_rows
    )
    sink_rows: dict[str, int] = {}
    for name, raw_metrics in sink_telemetry.items():
        if not isinstance(raw_metrics, Mapping):
            raise TypeError(f"pair sink telemetry {name!r} must be a mapping")
        consume_rows = int(raw_metrics.get("consume_rows", -1))
        if consume_rows < 0:
            raise ValueError(
                f"pair sink telemetry {name}.consume_rows must be non-negative"
            )
        sink_rows[str(name)] = consume_rows
    required_sinks = (
        ("calibration", "gate_calibration", "summary")
        if calibration_sweep_only
        else tuple(sorted(sink_rows))
    )
    missing_sinks = tuple(
        name for name in required_sinks if name not in sink_rows
    )
    all_sink_rows_conserved = (
        not missing_sinks
        and all(sink_rows[name] == candidate_rows for name in required_sinks)
    )
    return {
        "schema_version": "pair_candidate_funnel_v2",
        "contract": (
            "fixed_policy_calibration_v1"
            if calibration_sweep_only
            else "fixed_policy_evaluation_v1"
        ),
        "raw_enumerated_pair_count": raw,
        "basic_rejected_count": basic,
        "segment_rejected_count": segment,
        "missing_segment_rejected_count": missing_segment,
        "quantity_unobservable_rejected_count": quantity_unobservable,
        "quantity_distance_rejected_count": quantity_distance,
        "ordinary_price_unobservable_rejected_count": ordinary_price_unobservable,
        "ordinary_price_distance_rejected_count": ordinary_price_distance,
        "special_price_unobservable_rejected_count": special_price,
        "quantity_gate_rejected_count": (
            quantity_unobservable + quantity_distance
        ),
        "limit_price_gate_rejected_count": ordinary_price_distance,
        "price_marketability_gate_rejected_count": special_price,
        "price_hard_gate_applied": False,
        "gate_accepted_count": gate_accepted,
        "overlap_checked_count": overlap_checked,
        "overlap_rejected_count": overlap_rejected,
        "candidate_accepted_count": candidate_accepted,
        "candidate_rows": candidate_rows,
        "sink_consumed_rows": dict(sorted(sink_rows.items())),
        "required_sinks": list(required_sinks),
        "missing_sinks": list(missing_sinks),
        "upstream_conserved": upstream_conserved,
        "candidate_conserved": candidate_conserved,
        "all_sink_rows_conserved": all_sink_rows_conserved,
    }


def _validate_stock_progress_contract(
    *,
    expected_codes: Sequence[str],
    available_codes: Sequence[str],
    no_evidence_codes: Sequence[str],
    stock_phase_rows: Sequence[Mapping[str, object]],
) -> None:
    expected = tuple(str(code) for code in expected_codes)
    available = tuple(str(code) for code in available_codes)
    no_evidence = tuple(str(code) for code in no_evidence_codes)
    progress = tuple(str(row.get("code", "")) for row in stock_phase_rows)
    if len(expected) != len(available) + len(no_evidence):
        raise ValueError(
            "expected stock count must equal available plus no-evidence count"
        )
    if set(available).intersection(no_evidence):
        raise ValueError("available and no-evidence stock sets overlap")
    if len(progress) != len(set(progress)):
        raise ValueError("stock-day progress contains duplicate stock identities")
    if set(progress) != set(expected):
        raise ValueError("stock-day progress differs from expected universe")
    statuses = {
        str(row.get("code", "")): str(row.get("evidence_status", ""))
        for row in stock_phase_rows
    }
    if any(statuses.get(code) != "available" for code in available):
        raise ValueError("available stock progress status is invalid")
    if any(statuses.get(code) != "no_evidence" for code in no_evidence):
        raise ValueError("no-evidence stock progress status is invalid")


def _aggregate_price_tick_telemetry(
    stocks: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    bins = ("0", "1", "2", "3", "4", "5", "6-10", "11+")

    def lane_total() -> dict[str, object]:
        return {
            "checked_rows": 0,
            "observable_rows": 0,
            "unobservable_rows": 0,
            "alignment_failure_count": 0,
            "raw_distance_sum": 0,
            "raw_distance_max": 0,
            "raw_price_distance_histogram": {},
            "normalized_tick_distance_histogram": {
                name: 0 for name in bins
            },
            "marketability_underflow_count": 0,
            "scalar_vector_reconciliation_count": 0,
            "scalar_vector_mismatch_count": 0,
        }

    lanes = {
        "ordinary": lane_total(),
        "special_or_marketable": lane_total(),
    }
    by_stock: dict[str, object] = {}
    quote_hashes: set[str] = set()
    quote_rules: set[str] = set()
    metadata_schemas: set[str] = set()
    raw_units: set[int] = set()
    missing = 0
    conflicting = 0
    ordinary_lane_count = 0
    special_lane_count = 0
    unclassified_lane_count = 0
    for stock in stocks:
        code = str(stock.get("code", ""))
        raw = stock.get("price_tick_telemetry")
        if not isinstance(raw, Mapping) or not raw:
            missing += 1
            continue
        quote_hash = str(raw.get("quote_metadata_hash", ""))
        rule_hash = str(raw.get("quote_rule_sha256", ""))
        metadata_schema = str(
            raw.get("quote_metadata_schema_version", "")
        )
        raw_unit = int(raw.get("raw_units_per_tick", 0))
        valid_hashes = all(
            len(value) == 64
            and all(character in "0123456789abcdef" for character in value)
            for value in (quote_hash, rule_hash)
        )
        if (
            raw.get("price_unit_semantics")
            != "normalized_quote_tick_v1"
            or metadata_schema != "formal_quote_tick_metadata_v1"
            or not valid_hashes
            or raw_unit <= 0
        ):
            conflicting += 1
            continue
        by_stock[code] = dict(raw)
        quote_hashes.add(quote_hash)
        quote_rules.add(rule_hash)
        metadata_schemas.add(metadata_schema)
        raw_units.add(raw_unit)
        ordinary_lane_count += int(raw.get("ordinary_lane_count", 0))
        special_lane_count += int(
            raw.get("special_or_marketable_lane_count", 0)
        )
        unclassified_lane_count += int(
            raw.get("unclassified_lane_count", 0)
        )
        for lane_name, total in lanes.items():
            source = raw.get(lane_name)
            if not isinstance(source, Mapping):
                raise ValueError(
                    f"price tick telemetry lane is missing for {code}"
                )
            for name in (
                "checked_rows",
                "observable_rows",
                "unobservable_rows",
                "alignment_failure_count",
                "raw_distance_sum",
                "marketability_underflow_count",
                "scalar_vector_reconciliation_count",
                "scalar_vector_mismatch_count",
            ):
                total[name] = int(total[name]) + int(source.get(name, 0))
            total["raw_distance_max"] = max(
                int(total["raw_distance_max"]),
                int(source.get("raw_distance_max", 0)),
            )
            for histogram_name in (
                "raw_price_distance_histogram",
                "normalized_tick_distance_histogram",
            ):
                target_histogram = total[histogram_name]
                source_histogram = source.get(histogram_name)
                if not isinstance(
                    target_histogram, dict
                ) or not isinstance(source_histogram, Mapping):
                    raise ValueError("price distance histogram is missing")
                histogram_bins = (
                    tuple(source_histogram)
                    if histogram_name == "raw_price_distance_histogram"
                    else bins
                )
                for bin_name in histogram_bins:
                    target_histogram[bin_name] = int(
                        target_histogram.get(bin_name, 0)
                    ) + int(source_histogram.get(bin_name, 0))
    covered = len(by_stock)
    expected = len(stocks)
    alignment_failures = sum(
        int(value["alignment_failure_count"]) for value in lanes.values()
    )
    scalar_mismatches = sum(
        int(value["scalar_vector_mismatch_count"])
        for value in lanes.values()
    )
    marketability_underflow = sum(
        int(value["marketability_underflow_count"])
        for value in lanes.values()
    )
    failures = []
    if covered + missing + conflicting != expected:
        failures.append("quote_metadata_reconciliation_mismatch")
    if missing:
        failures.append("quote_metadata_missing")
    if conflicting:
        failures.append("quote_metadata_conflicting")
    if alignment_failures:
        failures.append("tick_alignment_failure")
    if scalar_mismatches:
        failures.append("scalar_vector_tick_mismatch")
    if marketability_underflow:
        failures.append("marketability_underflow")
    return {
        "quote_tick_contract": {
            "schema_version": "formal_quote_tick_contract_telemetry_v1",
            "price_unit_semantics": "normalized_quote_tick_v1",
            "expected_stock_count": expected,
            "metadata_covered_count": covered,
            "metadata_missing_count": missing,
            "metadata_conflicting_count": conflicting,
            "metadata_reconciled": (
                covered + missing + conflicting == expected
            ),
            "quote_metadata_schema_versions": sorted(metadata_schemas),
            "quote_metadata_hashes": sorted(quote_hashes),
            "quote_rule_sha256": sorted(quote_rules),
            "raw_units_per_tick": sorted(raw_units),
            "rule_hit_count": covered,
            "rule_uncovered_count": missing + conflicting,
            "alignment_failure_count": alignment_failures,
            "marketability_underflow_count": marketability_underflow,
            "scalar_vector_mismatch_count": scalar_mismatches,
            "failures": failures,
            "status": "passed" if not failures else "failed",
        },
        "price_distance_histograms": lanes,
        "price_tick_telemetry_by_stock": dict(sorted(by_stock.items())),
        "ordinary_lane_count": ordinary_lane_count,
        "special_or_marketable_lane_count": special_lane_count,
        "unclassified_lane_count": unclassified_lane_count,
    }


def _aggregate_pair_candidate_telemetry(
    stocks: Sequence[Mapping[str, object]],
    *,
    calibration_sweep_only: bool = True,
) -> dict[str, object]:
    sink_telemetry: dict[str, dict[str, int | float]] = {}
    integer_sink_fields = (
        "instance_count",
        "consume_calls",
        "consume_rows",
        "retained_bytes",
        "market_impact_index_retained_bytes",
    )
    float_sink_fields = ("consume_seconds", "finish_seconds")
    for stock in stocks:
        for raw_kind, raw_metrics in dict(
            stock.get("pair_sink_telemetry", {})
        ).items():
            kind = str(raw_kind)
            metrics = dict(raw_metrics)
            target = sink_telemetry.setdefault(kind, {})
            for name in integer_sink_fields:
                value = int(metrics.get(name, 0))
                if value < 0:
                    raise ValueError(
                        f"pair sink telemetry {kind}.{name} must be non-negative"
                    )
                target[name] = int(target.get(name, 0)) + value
            for name in float_sink_fields:
                value = float(metrics.get(name, 0.0))
                if value < 0.0:
                    raise ValueError(
                        f"pair sink telemetry {kind}.{name} must be non-negative"
                    )
                target[name] = float(target.get(name, 0.0)) + value
            for name, raw_value in metrics.items():
                if name in integer_sink_fields or name in float_sink_fields:
                    continue
                if str(name).startswith("pair_"):
                    value = float(raw_value)
                    if value < 0.0:
                        raise ValueError(
                            f"pair sink telemetry {kind}.{name} must be non-negative"
                        )
                    target[str(name)] = float(target.get(str(name), 0.0)) + value
    heavy = sorted(
        (
            {
                "code": str(stock["code"]),
                "rows": int(stock["pair_candidate_rows"]),
                "arrow_bytes": int(stock["pair_candidate_arrow_bytes"]),
                "batches": int(stock["pair_candidate_batches"]),
                "max_output_batch_rows": int(
                    stock["pair_candidate_max_output_batch_rows"]
                ),
                "raw_pair_count": int(
                    stock["pair_candidate_raw_pair_count"]
                ),
                "accepted_pair_count": int(
                    stock["pair_candidate_accepted_pair_count"]
                ),
                "raw_to_accepted_ratio": (
                    int(stock["pair_candidate_raw_pair_count"])
                    / int(stock["pair_candidate_accepted_pair_count"])
                    if int(stock["pair_candidate_accepted_pair_count"]) > 0
                    else None
                ),
            }
            for stock in stocks
        ),
        key=lambda value: (
            -int(value["rows"]),
            -int(value["arrow_bytes"]),
            str(value["code"]),
        ),
    )
    store_modes = sorted(
        {str(stock["pair_candidate_store_mode"]) for stock in stocks}
    )
    logical_fingerprints = {
        str(stock["code"]): str(stock["pair_candidate_logical_fingerprint"])
        for stock in stocks
        if str(stock.get("pair_candidate_logical_fingerprint", ""))
    }
    replacement_id_evidence = {
        str(stock["code"]): {
            "count": int(
                stock["pair_candidate_replacement_order_id_count"]
            ),
            "hash": str(
                stock["pair_candidate_replacement_order_ids_hash"]
            ),
        }
        for stock in stocks
    }
    price_tick = _aggregate_price_tick_telemetry(stocks)
    payload = {
        **price_tick,
        "pair_stream_telemetry_enabled": all(
            bool(stock.get("pair_stream_telemetry_enabled", False))
            for stock in stocks
        ),
        "pair_sink_telemetry": sink_telemetry,
        "parquet_sink_instance_count": int(
            sink_telemetry.get("parquet", {}).get("instance_count", 0)
        ),
        "pair_candidate_enumerated_stock_count": sum(
            bool(stock.get("pair_candidate_enumerated", False))
            for stock in stocks
        ),
        "pair_candidate_materialized_stock_count": sum(
            bool(stock.get("pair_candidate_materialized", False))
            for stock in stocks
        ),
        "pair_candidate_logical_fingerprints": logical_fingerprints,
        "pair_candidate_logical_fingerprints_hash": hashlib.sha256(
            json.dumps(
                logical_fingerprints,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        "pair_candidate_replacement_order_ids": replacement_id_evidence,
        "pair_candidate_replacement_order_ids_hash": hashlib.sha256(
            json.dumps(
                replacement_id_evidence,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        "pair_raw_time_window_count": sum(
            int(stock["pair_raw_time_window_count"]) for stock in stocks
        ),
        "pair_qty_gate_rejected_count": sum(
            int(stock["pair_qty_gate_rejected_count"]) for stock in stocks
        ),
        "pair_limit_price_gate_rejected_count": sum(
            int(stock["pair_limit_price_gate_rejected_count"])
            for stock in stocks
        ),
        "pair_quantity_unobservable_rejected_count": sum(
            int(stock["pair_quantity_unobservable_rejected_count"])
            for stock in stocks
        ),
        "pair_quantity_distance_rejected_count": sum(
            int(stock["pair_quantity_distance_rejected_count"])
            for stock in stocks
        ),
        "pair_ordinary_price_unobservable_rejected_count": sum(
            int(stock["pair_ordinary_price_unobservable_rejected_count"])
            for stock in stocks
        ),
        "pair_ordinary_price_distance_rejected_count": sum(
            int(stock["pair_ordinary_price_distance_rejected_count"])
            for stock in stocks
        ),
        "pair_special_price_unobservable_rejected_count": sum(
            int(stock["pair_special_price_unobservable_rejected_count"])
            for stock in stocks
        ),
        "pair_gate_accepted_count": sum(
            int(stock["pair_gate_accepted_count"]) for stock in stocks
        ),
        "pair_candidate_raw_pair_count": sum(
            int(stock["pair_candidate_raw_pair_count"]) for stock in stocks
        ),
        "pair_candidate_basic_rejected_count": sum(
            int(stock["pair_candidate_basic_rejected_count"])
            for stock in stocks
        ),
        "pair_candidate_overlap_checked_count": sum(
            int(stock["pair_candidate_overlap_checked_count"])
            for stock in stocks
        ),
        "pair_candidate_accepted_pair_count": sum(
            int(stock["pair_candidate_accepted_pair_count"])
            for stock in stocks
        ),
        "pair_candidate_rows": sum(
            int(stock["pair_candidate_rows"]) for stock in stocks
        ),
        "pair_candidate_batches": sum(
            int(stock["pair_candidate_batches"]) for stock in stocks
        ),
        "pair_candidate_arrow_bytes": sum(
            int(stock["pair_candidate_arrow_bytes"]) for stock in stocks
        ),
        "pair_candidate_max_stock_rows": max(
            (int(stock["pair_candidate_rows"]) for stock in stocks),
            default=0,
        ),
        "pair_candidate_max_stock_arrow_bytes": max(
            (int(stock["pair_candidate_arrow_bytes"]) for stock in stocks),
            default=0,
        ),
        "pair_candidate_max_output_batch_rows": max(
            (
                int(stock["pair_candidate_max_output_batch_rows"])
                for stock in stocks
            ),
            default=0,
        ),
        "pair_candidate_max_raw_pairs": max(
            (int(stock["pair_candidate_max_raw_pairs"]) for stock in stocks),
            default=0,
        ),
        "pair_candidate_build_seconds": sum(
            float(stock["pair_candidate_build_seconds"]) for stock in stocks
        ),
        "pair_candidate_store_mode": (
            store_modes[0] if len(store_modes) == 1 else "mixed"
        ),
        "pair_candidate_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
        "candidate_policy_schema_version": "fixed_candidate_policy_v1",
        "candidate_policy_hash": FIXED_CANDIDATE_POLICY.policy_hash,
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
        "price_semantics_version": "continuous_price_no_hard_gate_v1",
        "pair_candidate_persisted_column_count": len(
            PAIR_CANDIDATE_BASE_COLUMNS
        ),
        "pair_candidate_derived_column_count": len(
            PAIR_CANDIDATE_DERIVED_COLUMNS
        ),
        "pair_candidate_segment_rejected_count": sum(
            int(stock["pair_candidate_segment_rejected_count"])
            for stock in stocks
        ),
        "pair_candidate_missing_segment_rejected_count": sum(
            int(stock["pair_candidate_missing_segment_rejected_count"])
            for stock in stocks
        ),
        "pair_candidate_replace_first_live_count": sum(
            int(stock["pair_candidate_replace_first_live_count"])
            for stock in stocks
        ),
        "pair_candidate_replace_first_traded_count": sum(
            int(stock["pair_candidate_replace_first_traded_count"])
            for stock in stocks
        ),
        "pair_candidate_batch_bound_respected": all(
            int(stock["pair_candidate_max_output_batch_rows"])
            <= int(stock["pair_candidate_batch_row_bound"])
            for stock in stocks
        ),
        "pair_candidate_top_20_heavy_stocks": heavy[:20],
    }
    payload["pair_candidate_funnel"] = _pair_candidate_funnel_payload(
        payload,
        sink_telemetry=sink_telemetry,
        calibration_sweep_only=calibration_sweep_only,
    )
    funnel = payload["pair_candidate_funnel"]
    if not (
        funnel["upstream_conserved"]
        and funnel["candidate_conserved"]
        and funnel["all_sink_rows_conserved"]
    ):
        raise ValueError(
            "pair candidate funnel or sink telemetry is not conserved"
        )
    return payload


@dataclass(frozen=True)
class FormalPanelConsumer:
    """Picklable stock-day consumer backed by one cached engine per worker."""

    cfg: BenchConfig
    output_root: Path
    preregister_path: Path = DEFAULT_FORMAL_FACTOR_PREREGISTER
    feature_manifest_path: Path | None = None
    scope_runtime_contrast: str | None = None
    frozen_parameters_path: Path | None = DEFAULT_FORMAL_PARAMS_FROZEN
    phase: str = "all"
    emit_progress: bool = False
    train_artifact_mode: str = "full"
    pair_scoring_mode: str = "store"
    event_replay_mode: str = "legacy"
    response_execution_mode: str = "legacy"
    stock_scoring_mode: str = "reference"
    share_depth_replay: bool = False
    order_audit_storage: str = "full"
    capture_exactness_evidence: bool = False
    derived_scratch_root: Path | None = None
    derived_run_id: str = ""
    profile_code: str = ""
    profile_date: str = ""
    profile_output: Path | None = None
    window_spec: FactorWindowSpec = field(default_factory=default_factor_window_spec)
    candidate_gate_config: CandidateGateConfig = field(
        default_factory=CandidateGateConfig
    )
    frozen_gate_bundle_hash: str = ""
    frozen_calibration_replay_through_date: str = ""
    f40_resources: F40Execution = field(default_factory=current_f40_execution)
    pair_batch_resources: PairBatchExecution = field(default_factory=current_pair_batch_execution)
    pair_shard_resources: PairShardExecution = field(default_factory=current_pair_shard_execution)
    pair_native_resources: PairNativeExecution = field(default_factory=current_pair_native_execution)
    array_native_resources: ArrayNativeExecution = field(default_factory=current_array_native_execution)
    release_worker_memory: bool = False
    worker_reclaim_threshold_bytes: int = 0
    sse_clock_profiles_by_date: Mapping[str, Mapping[int, object]] = field(default_factory=dict)
    sse_phase_statuses_by_date: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS
    bounded_runtime_sha256: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.array_native_resources, ArrayNativeExecution):
            raise TypeError('array_native_resources must be ArrayNativeExecution')
        if not isinstance(self.pair_native_resources, PairNativeExecution):
            raise TypeError('pair_native_resources must be PairNativeExecution')
        if self.pair_native_resources.enabled and (self.pair_shard_resources.enabled or self.pair_batch_resources.workers != 1):
            raise ValueError('native pairing cannot overlap pair sharding or batch threads')
        if not isinstance(self.replay_options, ReplayOptions):
            raise TypeError('replay_options must be ReplayOptions')
        if self.worker_reclaim_threshold_bytes < 0:
            raise ValueError("worker reclaim threshold must be nonnegative")
        if not isinstance(self.window_spec, FactorWindowSpec):
            raise TypeError("window_spec must be a FactorWindowSpec")
        if not isinstance(self.candidate_gate_config, CandidateGateConfig):
            raise TypeError("candidate_gate_config must be a CandidateGateConfig")
        mode = str(self.train_artifact_mode).strip().lower()
        if mode not in TRAIN_ARTIFACT_MODES:
            raise ValueError(
                "train_artifact_mode must be one of: "
                + ", ".join(TRAIN_ARTIFACT_MODES)
            )
        object.__setattr__(self, "train_artifact_mode", mode)
        scoring_mode = str(self.pair_scoring_mode).strip().lower()
        if scoring_mode not in PAIR_SCORING_MODES:
            raise ValueError(
                "pair_scoring_mode must be one of: "
                + ", ".join(PAIR_SCORING_MODES)
            )
        object.__setattr__(self, "pair_scoring_mode", scoring_mode)
        replay_mode = str(self.event_replay_mode).strip().lower()
        if replay_mode not in EVENT_REPLAY_MODES:
            raise ValueError(
                "event_replay_mode must be one of: "
                + ", ".join(EVENT_REPLAY_MODES)
            )
        object.__setattr__(self, "event_replay_mode", replay_mode)
        if self.order_audit_storage not in ("full", "summary", "both"):
            raise ValueError("unsupported order audit storage mode")
        if type(self.share_depth_replay) is not bool:
            raise TypeError("share_depth_replay must be boolean")
        stock_mode = str(self.stock_scoring_mode).strip().lower()
        if stock_mode not in ("reference", "matrix"):
            raise ValueError("stock_scoring_mode must be reference or matrix")
        object.__setattr__(self, "stock_scoring_mode", stock_mode)
        response_mode = str(
            self.response_execution_mode
        ).strip().lower()
        if response_mode not in RESPONSE_EXECUTION_MODES:
            raise ValueError(
                "response_execution_mode must be one of: "
                + ", ".join(sorted(RESPONSE_EXECUTION_MODES))
            )
        object.__setattr__(
            self,
            "response_execution_mode",
            response_mode,
        )
        object.__setattr__(
            self,
            "capture_exactness_evidence",
            bool(self.capture_exactness_evidence),
        )
        profile_code = str(self.profile_code).strip()
        profile_date = str(self.profile_date).strip()
        profile_output = self.profile_output
        profiler_fields = (
            bool(profile_code),
            bool(profile_date),
            profile_output is not None,
        )
        if any(profiler_fields) and not all(profiler_fields):
            raise ValueError(
                "worker profiler requires profile_code, profile_date, and "
                "profile_output"
            )
        if all(profiler_fields):
            normalized_code = assert_formal_codes(
                (profile_code,), label="worker profiler code", allow_sse=bool(self.sse_clock_profiles_by_date)
            )[0]
            normalized_date = _normalise_date(profile_date)
            if not normalized_date:
                raise ValueError("worker profiler date is invalid")
            object.__setattr__(self, "profile_code", normalized_code)
            object.__setattr__(self, "profile_date", normalized_date)
            object.__setattr__(
                self,
                "profile_output",
                Path(profile_output).expanduser().resolve(),
            )
        durable = persisted_artifacts(_engine_phase(self.phase))
        if Artifact.PAIRS in durable:
            if self.derived_scratch_root is None:
                raise ValueError(
                    "derived_scratch_root is required for formal derived fragments"
                )
            scratch = validate_derived_scratch_root(
                self.derived_scratch_root,
                output_root=self.output_root,
            )
            object.__setattr__(self, "derived_scratch_root", scratch)
            if not str(self.derived_run_id).strip():
                raise ValueError("derived_run_id is required")

    def prepare_profile(self, item):
        self._load_engine()

    def _load_engine(self):
        return _cached_engine(
            str(Path(self.output_root).resolve()),
            str(Path(self.preregister_path).resolve()),
            (
                str(Path(self.frozen_parameters_path).resolve())
                if self.frozen_parameters_path is not None
                else None
            ),
            self.phase,
            self.train_artifact_mode,
            self.pair_scoring_mode,
            self.event_replay_mode,
            self.response_execution_mode,
            self.window_spec,
            self.capture_exactness_evidence,
            self.candidate_gate_config.pair_horizon_seconds,
            self.candidate_gate_config.event_horizon,
            self.candidate_gate_config.quantity_gate_fraction,
            self.candidate_gate_config.limit_price_gate_ticks,
            self.candidate_gate_config.response_lookback_seconds,
            self.frozen_gate_bundle_hash,
            self.frozen_calibration_replay_through_date,
            feature_manifest_path=str(self.feature_manifest_path.resolve()) if self.feature_manifest_path else None,
            scope_runtime_contrast=self.scope_runtime_contrast,
            bounded_runtime_sha256=self.bounded_runtime_sha256,
            stock_scoring_mode=self.stock_scoring_mode,
            order_audit_storage=self.order_audit_storage,
            replay_options=self.replay_options,
        )

    def __call__(self, item):
        from dataclasses import replace
        from contextlib import nullcontext
        from ..formal_shared_depth_replay import capture_depth_replay
        shared = (capture_depth_replay(item, self.replay_options)
            if self.share_depth_replay and not str(item.code).startswith("6") else nullcontext())
        from ..formal_worker_memory import begin_worker_stock
        lifecycle = begin_worker_stock(item.date)
        # Serialized consumer state works with spawn and persistent forkserver workers.
        with f40_execution(replace(self.f40_resources, stock=f"{item.date}/{item.code}")), pair_batch_execution(self.pair_batch_resources), pair_shard_execution(replace(self.pair_shard_resources, input_rows=item.input_rows)), pair_native_execution(self.pair_native_resources), array_native_execution(self.array_native_resources), shared:
            try:
                result = self._consume(item)
            finally:
                if self.release_worker_memory:
                    from ..formal_worker_memory import reclaim_worker_memory
                    from snapshot.scheduler import update_worker_progress
                    reclaimed = reclaim_worker_memory(minimum_resident_bytes=self.worker_reclaim_threshold_bytes)
                    lifecycle.update(allocator_reclaim_attempted=True,
                        allocator_reclaimed=reclaimed['reclaimed'], reclaim_seconds=reclaimed['reclaim_seconds'])
                    update_worker_progress(phase="worker_memory_reclaim", **reclaimed)
        return replace(result, payload={**result.payload, 'worker_lifecycle': lifecycle})

    def _consume(self, item):
        from snapshot.scheduler import ConsumerOutput, update_worker_progress

        from ..data import events_from_tables

        worker_started = time.perf_counter()
        durable = persisted_artifacts(_engine_phase(self.phase))
        validation_started = time.perf_counter()
        item, adapter_diagnostics = prepare_formal_input(
            item, window_spec=self.window_spec,
            profiles=self.sse_clock_profiles_by_date.get(item.date, {}))
        from snapshot.order_semantics import is_adapted_frame
        adapted = is_adapted_frame(item.order) or adapter_diagnostics is not None
        assert_formal_codes((item.code,), label="formal scheduler task", allow_sse=adapted)
        for table, frame in (
            ("order", item.order),
            ("trade", item.trade),
            ("cancel", item.cancel),
        ):
            assert_szse_extracted_frame(
                frame, expected_code=item.code, table=table, allow_sse=adapted
            )
        input_validation_seconds = time.perf_counter() - validation_started
        from ..formal_exactness import frame_input_identities
        input_identities = (
            {
                table: frame_input_identities(frame)
                for table, frame in (
                    ("order", item.order),
                    ("trade", item.trade),
                    ("cancel", item.cancel),
                )
            }
            if self.capture_exactness_evidence
            else {}
        )
        input_exactness = {table: identities['ordered'] for table, identities in input_identities.items()}

        event_started = time.perf_counter()
        events = events_from_tables(
            item.order,
            item.trade,
            item.cancel,
            self.cfg,
            continuous_only=False,
            passthrough_vendor_side=True,
        )
        if not events.empty:
            assert_formal_codes(
                events["code"].astype(str).unique(),
                label="post-extraction formal events",
                allow_sse=adapted,
            )
        event_seconds = time.perf_counter() - event_started
        update_worker_progress(
            event_type="consumer_progress",
            immediate=True,
            phase="event_conversion",
            event_rows=int(len(events)),
            input_rows=int(
                getattr(
                    item,
                    "input_rows",
                    len(item.order) + len(item.trade) + len(item.cancel),
                )
            ),
        )

        engine = self._load_engine()
        pair_execution = engine.pair_execution_plan().require_valid()
        baseline_started = time.perf_counter()
        historical_baselines = load_hist_baseline_bundle(
            self.output_root,
            date=item.date,
            code=item.code,
            window_spec=self.window_spec,
            required_kinds=_engine_historical_baseline_kinds(engine),
        )
        baseline_lookup_seconds = time.perf_counter() - baseline_started
        pair_root: Path | None = None
        pair_generation = None
        pair_target: PairCandidateBuildTarget | None = None
        if pair_execution.create_parquet_sink:
            pair_root = formal_pair_candidate_root(
                self.output_root,
                item.code,
                item.date,
                window_token=self.window_spec.output_token,
            )
            pair_generation = begin_artifact_generation(pair_root)
            pair_target = PairCandidateBuildTarget(
                path=pair_generation.component_path("components.parquet"),
                is_uncommitted_unique_component=True,
            )
        calibration_sink = (
            CalibrationSufficientSink()
            if pair_execution.create_calibration_sink
            else None
        )
        gate_calibration_sink = (
            GateCalibrationCandidateSink(
                self.derived_scratch_root,
                run_id=self.derived_run_id,
                date=item.date,
                code=item.code,
                artifact_metadata={
                    "factor_window_id": self.window_spec.window_id,
                    "factor_window_token": self.window_spec.output_token,
                    "factor_window_spec_hash": self.window_spec.spec_hash,
                    "return_labels_read": False,
                },
            )
            if pair_execution.create_calibration_sink
            else None
        )
        from ..formal_production_source_gaps import registered_input_gap, REASON as SOURCE_GAP_REASON
        source_gap = registered_input_gap(item,
            getattr(getattr(engine, "catalog", None), "_document", {}).get("production_source_gap_registry"), self.replay_options)
        if source_gap is not None and _engine_phase(self.phase) != "score":
            raise ValueError("registered production gap requires factor-only scoring")
        try:
            public_kwargs = {}
            if str(item.code).startswith('6') and not events.empty:
                from ..sse_public_adapter import build_public_input
                index = self.sse_clock_profiles_by_date[item.date][int(events.channel_no.iloc[0])]
                public, public_diagnostics = build_public_input(events, window_spec=self.window_spec,
                    channel_index=index, variant='px',
                    phase=self.sse_phase_statuses_by_date.get(item.date, {}).get(item.code))
                public_kwargs['factor_input'] = public
                adapter_diagnostics = {**(adapter_diagnostics or {}), **public_diagnostics}
            result = engine._static_skipped_stock_day_result(item.code, item.date,
                skip_reasons={spec.specification_id: SOURCE_GAP_REASON for spec in engine.specifications},
                phase_seconds={}) if source_gap is not None else engine.run_stock_day(
                events,
                code=item.code,
                date=item.date,
                historical_baselines=historical_baselines,
                pair_candidate_staging_path=pair_target,
                pair_candidate_sinks=tuple(
                    sink
                    for sink in (calibration_sink, gate_calibration_sink)
                    if sink is not None
                ),
                **public_kwargs,
            )
        except BaseException:
            traceback.print_exc()
            raise
        if adapter_diagnostics is not None:
            from dataclasses import replace
            result = replace(result, proxy_bank_telemetry={**result.proxy_bank_telemetry,
                                                         "sse_adapter": adapter_diagnostics})
        artifact_paths: list[str] = []
        pair_finalize_seconds = 0.0
        persist_full_pairs = pair_execution.persist_full_pairs
        if (
            isinstance(result.pair_candidates, PairCandidateStore)
            and Artifact.PAIRS in durable
            and persist_full_pairs
        ):
            if pair_root is None:
                raise RuntimeError(
                    "materialized pair source is missing its artifact root"
                )
            pair_finalize_started = time.perf_counter()
            pair_manifest = write_pair_candidates(
                result.pair_candidates,
                pair_root,
                artifact_metadata={
                    "factor_window_id": self.window_spec.window_id,
                    "factor_window_token": self.window_spec.output_token,
                    "factor_window_spec_hash": self.window_spec.spec_hash,
                    "return_labels_read": False,
                },
            )
            pair_finalize_seconds = time.perf_counter() - pair_finalize_started
            artifact_paths.append(str(pair_manifest))
        calibration_result = (
            calibration_sink.result if calibration_sink is not None else None
        )
        if calibration_result is not None:
            if result.pair_candidates is None:
                raise ValueError(
                    "calibration sufficient sink completed without a pair source"
                )
            if self.train_artifact_mode == "shadow":
                if not isinstance(result.pair_candidates, PairCandidateStore):
                    raise RuntimeError(
                        "shadow calibration requires its materialized reference"
                    )
                _assert_calibration_sufficient_equivalent(
                    calibration_result,
                    calibration_sufficient_from_store(result.pair_candidates),
                )
            calibration_fragment = write_calibration_fragment(
                self.derived_scratch_root,
                run_id=self.derived_run_id,
                date=item.date,
                code=item.code,
                result=calibration_result,
                artifact_metadata={
                    "factor_window_id": self.window_spec.window_id,
                    "factor_window_token": self.window_spec.output_token,
                    "factor_window_spec_hash": self.window_spec.spec_hash,
                    "return_labels_read": False,
                },
            )
        else:
            calibration_fragment = None
        pair_telemetry = _pair_candidate_telemetry(result.pair_candidates)
        pair_stats = getattr(result.pair_candidates, "stats", None)
        derived_fragments: list[DerivedFragment] = []
        if getattr(engine, "raw_bank", False) and _engine_phase(self.phase) == "score":
            from ..formal_order_audit_storage import write_stock_order_audits
            derived_fragments.extend(write_stock_order_audits(
                self.derived_scratch_root, run_id=self.derived_run_id, date=item.date, code=item.code,
                tables=result.audit_tables, stock=dict(result.proxy_bank_telemetry),
                mode=self.order_audit_storage, metadata={"factor_window_id": self.window_spec.window_id,
                    "factor_window_token": self.window_spec.output_token, "return_labels_read": False,
                    "input_status": SOURCE_GAP_REASON if source_gap else "available",
                    **({"registered_source_gap": source_gap} if source_gap else {}),
                    "f63_scale_specifications": {} if source_gap else {key: result.proxy_bank_telemetry["f63_scale_comparison"][key]
                        for key in ("reference", "current", "reference_spec_hash", "current_spec_hash")},
                    "consensus_groups": result.proxy_bank_telemetry.get("mechanism_audit", {}).get("order_audit_group_order", []),
                    "canonical_members": {group: row["canonical_members"] for group, row in
                        result.proxy_bank_telemetry.get("mechanism_audit", {}).get("directional_maxima", {}).items()}}))
        if calibration_fragment is not None:
            derived_fragments.append(calibration_fragment)
        if gate_calibration_sink is not None:
            if gate_calibration_sink.result is None:
                raise RuntimeError(
                    "gate calibration sink completed without a derived fragment"
                )
            derived_fragments.append(gate_calibration_sink.result)
        if result.historical_observation_primitives is not None:
            derived_fragments.extend(
                write_hist_observation_fragments(
                    self.derived_scratch_root,
                    run_id=self.derived_run_id,
                    date=item.date,
                    code=item.code,
                    primitives=result.historical_observation_primitives,
                    artifact_metadata={
                        "factor_window_id": self.window_spec.window_id,
                        "factor_window_token": self.window_spec.output_token,
                        "factor_window_spec_hash": self.window_spec.spec_hash,
                        "return_labels_read": False,
                    },
                )
            )
        if result.pair_candidates is not None:
            result.pair_candidates.close(
                remove_owned_staging=(
                    Artifact.PAIRS not in durable or not persist_full_pairs
                )
            )
        elif pair_generation is not None:
            _discard_empty_generation(pair_generation.generation_root)
        engine_phases = dict(getattr(result, "phase_seconds", {}))
        stock_day_phases = {
            "input_validation": float(input_validation_seconds),
            "event_conversion": float(event_seconds),
            "baseline_lookup": float(baseline_lookup_seconds),
            "shared_artifact_build_total": float(
                engine_phases.get("shared_artifact_build_total", 0.0)
            ),
            "baseline_validation": float(
                engine_phases.get("baseline_validation", 0.0)
            ),
            "scorer_total": float(engine_phases.get("scorer_total", 0.0)),
            "aggregation_total": float(
                engine_phases.get("aggregation_total", 0.0)
            ),
            "pair_writer_open": float(
                getattr(pair_stats, "writer_open_seconds", 0.0)
            ),
            "pair_batch_encode": float(
                getattr(pair_stats, "arrow_encode_seconds", 0.0)
            ),
            "pair_batch_write": float(
                getattr(pair_stats, "parquet_write_seconds", 0.0)
            ),
            "pair_writer_close": float(
                getattr(pair_stats, "writer_close_seconds", 0.0)
            ),
            "pair_internal_finalize": float(
                getattr(pair_stats, "internal_finalize_seconds", 0.0)
            ),
            "pair_external_finalize": float(pair_finalize_seconds),
            "pair_finalize_write": float(pair_finalize_seconds),
        }
        stock_day_phases.update(
            {
                phase: float(engine_phases.get(phase, 0.0))
                for phase in SHARED_ARTIFACT_PHASES
            }
        )
        factor_seconds = float(
            sum(
                value
                for phase, value in stock_day_phases.items()
                if phase not in SHARED_ARTIFACT_PHASES
            )
        )
        stock_day_phases["worker_total"] = float(
            time.perf_counter() - worker_started
        )
        if self.emit_progress:
            print(
                f"[formal][stock-day-factor] date={item.date} code={item.code} "
                f"status=complete seconds={stock_day_phases['worker_total']:.3f} "
                f"shared={stock_day_phases['shared_artifact_build_total']:.3f} "
                f"scorer={stock_day_phases['scorer_total']:.3f} "
                f"aggregation={stock_day_phases['aggregation_total']:.3f}",
                flush=True,
            )
        factor_telemetry = tuple(
            asdict(value) for value in result.telemetry
        )
        pair_reduction_telemetry = dict(
            getattr(result, "pair_reduction_telemetry", {})
        )
        exactness_evidence: dict[str, object] = {}
        if self.capture_exactness_evidence:
            # 引擎接收同一 events 对象，完整工件已绑定其输入身份。
            shared_exactness = dict(getattr(result, "exactness_evidence", {}))
            event_exactness = shared_exactness.get("artifacts", {}).get("input_events")
            if event_exactness is None:
                event_exactness = frame_exactness_identity(events)
            exactness_payload = {
                "input_tables": input_exactness,
                "input_tables_sha256": identities_sha256(
                    input_exactness
                ),
                "factor_events": event_exactness,
                "shared_artifacts": shared_exactness,
                "response_winners": pair_reduction_telemetry.get(
                    "response_winner_exactness_evidence", {}
                ),
                "response_winners_sha256": pair_reduction_telemetry.get(
                    "response_winner_exactness_sha256", ""
                ),
                "factor_telemetry_sha256": identities_sha256(
                    {
                        "records": factor_telemetry,
                    }
                ),
            }
            exactness_evidence = {
                "schema_version": "formal-stock-day-exactness-v1",
                **exactness_payload,
                "stock_day_sha256": identities_sha256(
                    exactness_payload
                ),
                "input_table_multisets": {table: identities['multiset'] for table, identities in input_identities.items()},
            }
        return ConsumerOutput(
            artifact_paths=tuple(artifact_paths),
            payload={
                "row": result.row,
                **({"registered_source_gap": source_gap} if source_gap else {}),
                "factor_telemetry": factor_telemetry,
                "table_rows": {
                    "order": int(len(item.order)),
                    "trade": int(len(item.trade)),
                    "cancel": int(len(item.cancel)),
                },
                "event_seconds": float(event_seconds),
                "factor_seconds": float(factor_seconds),
                "stock_day_phases": stock_day_phases,
                "scorer_phase_seconds": dict(
                    getattr(result, "scorer_phase_seconds", {})
                ),
                "cache_counts": dict(getattr(result, "cache_counts", {})),
                "artifact_commit_schema": COMMIT_SCHEMA_VERSION,
                "durable_artifact_manifests": tuple(artifact_paths),
                "derived_fragments": tuple(
                    fragment.as_payload() for fragment in derived_fragments
                ),
                "train_artifact_mode": self.train_artifact_mode,
                "train_artifact_schema": (
                    CALIBRATION_SUFFICIENT_SCHEMA_VERSION
                    if calibration_result is not None
                    else PAIR_CANDIDATE_SCHEMA_VERSION
                ),
                "train_artifact_approval_status": (
                    "safe_default_full"
                    if self.train_artifact_mode == "full"
                    else "explicit_nondefault_pending_default_approval"
                ),
                "pair_scoring_mode": self.pair_scoring_mode,
                "pair_execution_plan": asdict(pair_execution),
                "pair_reduction_counts": dict(
                    getattr(result, "pair_reduction_counts", {})
                ),
                "pair_reduction_telemetry": pair_reduction_telemetry,
                "proxy_bank_telemetry": feature_scope_for_transfer(
                    getattr(result, "proxy_bank_telemetry", {}),
                    scope=getattr(engine, "feature_scope", None),
                    scope_sha256=getattr(engine, "feature_scope_sha256", None)),
                "exactness_evidence": exactness_evidence,
                "retained_bytes_by_cache": dict(
                    getattr(result, "retained_bytes_by_cache", {})
                ),
                **pair_telemetry,
                "factor_window_id": self.window_spec.window_id,
                "factor_window_token": self.window_spec.output_token,
                "factor_window_spec_hash": self.window_spec.spec_hash,
            },
        )


def _assert_calibration_sufficient_equivalent(
    streamed: CalibrationSufficientResult,
    replayed: CalibrationSufficientResult,
) -> None:
    scalar_fields = (
        "candidate_hash",
        "training_rows_before_qty",
        "training_rows_after_qty",
        "dropped_nontraining_rows",
    )
    mismatched = [
        name
        for name in scalar_fields
        if getattr(streamed, name) != getattr(replayed, name)
    ]
    if mismatched or not streamed.rows.equals(replayed.rows):
        raise ValueError(
            "calibration sufficient shadow mismatch: "
            + ", ".join(mismatched or ("rows",))
        )


@lru_cache(maxsize=4)
def _cached_engine(
    output_root: str,
    preregister_path: str,
    frozen_parameters_path: str | None,
    phase: str,
    train_artifact_mode: str,
    pair_scoring_mode: str = "store",
    event_replay_mode: str = "legacy",
    response_execution_mode: str = "legacy",
    window_spec: FactorWindowSpec = default_factor_window_spec(),
    capture_exactness_evidence: bool = False,
    pair_candidate_window_seconds: float = 3.0,
    pair_candidate_window_events: int | None = None,
    quantity_gate_fraction: float | None = None,
    limit_price_gate_ticks: int | None = None,
    response_lookback_seconds: float = 1.0,
    frozen_gate_bundle_hash: str = "",
    frozen_calibration_replay_through_date: str = "",
    capture_order_scores: bool = False,
    feature_manifest_path: str | None = None,
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS,
    scope_runtime_contrast: str | None = None,
    stock_scoring_mode: str = "reference",
    order_audit_storage: str = "full",
    bounded_runtime_sha256: str | None = None,
) -> FormalFactorEngine:
    from ..formal_scorers import build_formal_scorer_registry

    return FormalFactorEngine(
        catalog=PreregisterCatalog.from_path(
            preregister_path,
            frozen_parameters_path=frozen_parameters_path,
            window_spec=window_spec,
            feature_manifest_path=feature_manifest_path,
            scope_runtime_contrast=scope_runtime_contrast,
            bounded_runtime_sha256=bounded_runtime_sha256,
        ),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=Path(output_root),
            phase=_engine_phase(phase),
            train_artifact_mode=train_artifact_mode,
            pair_scoring_mode=pair_scoring_mode,
            event_replay_mode=event_replay_mode,
            response_execution_mode=response_execution_mode,
            stock_scoring_mode=stock_scoring_mode,
            order_audit_storage=order_audit_storage,
            capture_exactness_evidence=capture_exactness_evidence,
            capture_order_scores=capture_order_scores,
            replay_options=replay_options,
            pair_candidate_window_seconds=pair_candidate_window_seconds,
            pair_candidate_window_events=pair_candidate_window_events,
            quantity_gate_fraction=quantity_gate_fraction,
            limit_price_gate_ticks=limit_price_gate_ticks,
            response_lookback_seconds=response_lookback_seconds,
            frozen_gate_bundle_hash=frozen_gate_bundle_hash,
            frozen_calibration_replay_through_date=(
                frozen_calibration_replay_through_date
            ),
            window_spec=window_spec,
        ),
    )


def assert_szse_codes(codes: Sequence[object], *, label: str) -> tuple[str, ...]:
    """Validate the formal SZSE A-share code scope (0/3 six-digit prefixes)."""

    normalised: list[str] = []
    invalid: list[str] = []
    for value in codes:
        text = str(value).strip()
        if text.endswith(".0") and text[:-2].isdigit():
            text = text[:-2]
        for prefix in ("sz", "SZ"):
            if text.startswith(prefix):
                text = text[2:]
        text = text.zfill(6) if text.isdigit() else text
        if len(text) != 6 or not text.isdigit() or not text.startswith(("0", "3")):
            invalid.append(str(value))
        else:
            normalised.append(text)
    if invalid:
        raise ValueError(f"{label} violates explicit SZSE 0/3 code scope: {invalid[:10]}")
    return tuple(dict.fromkeys(normalised))


def assert_formal_codes(codes: Sequence[object], *, label: str, allow_sse: bool = False) -> tuple[str, ...]:
    if not allow_sse:
        return assert_szse_codes(codes, label=label)
    normalised = []
    for code in codes:
        text = str(code).strip()
        if text.endswith(".0") and text[:-2].isdigit():
            text = text[:-2]
        for prefix in ("sz", "SZ", "sh", "SH"):
            if text.startswith(prefix):
                text = text[2:]
        text = text.zfill(6) if text.isdigit() else text
        if len(text) != 6 or not text.isdigit() or not text.startswith(("0", "3", "6")):
            raise ValueError(f"{label} violates explicit A-share code scope: {code!r}")
        normalised.append(text)
    return tuple(dict.fromkeys(normalised))


def exclude_sse_suspended(universe):
    """每天取一次阶段码，调度回放前排除整股票日并保留原因。"""
    from snapshot.external_snapshot import load_sse_phase_codes
    from ..sse_phase import phase_statuses
    statuses, audits, excluded = {}, {}, []
    keep = pd.Series(True, index=universe.index)
    for day, frame in universe.loc[universe.code.astype(str).str.startswith('6')].groupby('date', sort=False):
        phases, audit = load_sse_phase_codes(str(day), sorted(frame.code.astype(str).unique()))
        statuses[str(day)] = phase_statuses(phases, frame.code.astype(str).unique())
        for c, status in statuses[str(day)].items():
            if status.excluded:
                keep &= ~(universe.date.eq(day) & universe.code.astype(str).eq(c))
                excluded.append(dict(date=str(day), code=c, reason='停牌（阶段码）'))
        audits[str(day)] = audit
    return universe.loc[keep].copy(), statuses, dict(days=audits, excluded=excluded)


def prepare_formal_input(item, *, window_spec, profiles):
    """核对原生沪市 v5 入口及通道身份；深市原表直接返回。"""
    from ..paths import ensure_reuse_paths
    ensure_reuse_paths()
    from snapshot.order_semantics import table_semantics
    from ..sse_channel_sequence import ChannelSequenceIndex, EQUITY_CLOCK
    marked = table_semantics(item.order, item.trade, item.cancel)
    if not str(item.code).startswith("6"):
        if marked is not None:
            raise ValueError("SSE adapter marker requires an SSE stock identity")
        return item, None
    for name in ("order", "trade", "cancel"):
        assert_szse_extracted_frame(getattr(item, name), expected_code=item.code, table=name,
                                    allow_sse=bool(profiles) or marked is not None)
    if marked is not None:
        raise ValueError('legacy SSE adapter tables cannot enter the native public v5 formal path')
    nonempty = [frame for frame in (item.order, item.trade, item.cancel) if not frame.empty]
    if not nonempty:
        return item, dict(contract='sse-native-v2-public-v5', source_rows=0)
    channels = pd.concat([f.channel_no for f in nonempty]).unique()
    if len(channels) != 1 or int(channels[0]) not in profiles:
        raise ValueError(f"missing stock-day SSE Q_equity channel index: {item.date}/{item.code}/{channels}")
    index=profiles[int(channels[0])]
    if not isinstance(index,ChannelSequenceIndex) or index.clock!=EQUITY_CLOCK:
        raise ValueError('formal SSE input requires Q_equity channel index')
    if index.day != item.date or index.channel_no != int(channels[0]):
        raise ValueError('formal SSE channel identity differs from stock-day')
    cutoff = str(pd.Timestamp(f'{item.date} {window_spec.evidence_end_exclusive}'))
    if index.completeness.get('cutoff_exclusive') != cutoff:
        raise ValueError('formal SSE channel cutoff differs from factor window')
    return item, dict(contract='sse-native-v2-public-v5', clock=index.identity)


def assert_szse_extracted_frame(
    frame: pd.DataFrame,
    *,
    expected_code: str,
    table: str,
    allow_sse: bool = False,
) -> None:
    """Second-line assertion applied after the existing Doris gateway returns."""

    expected = assert_formal_codes(
        (expected_code,), label="post-extraction expected code", allow_sse=allow_sse
    )[0]
    if frame.empty:
        return
    if "code" not in frame.columns:
        raise ValueError(f"post-extraction {table} frame is missing code")
    observed = assert_formal_codes(
        frame["code"].astype(str).unique(),
        label=f"post-extraction {table}",
        allow_sse=allow_sse,
    )
    unexpected = sorted(set(observed).difference({expected}))
    if unexpected:
        raise ValueError(
            f"post-extraction {table} contains rows outside task {expected}: {unexpected[:10]}"
        )




def _engine_phase(phase: str) -> str:
    token = str(phase).strip().lower()
    if token == "calibration":
        return "train"
    if token == "evaluation":
        return "score"
    if token in {"validation", "holdout"}:
        return "score"
    if token not in {"all", "train", "score"}:
        raise ValueError(f"unsupported formal phase: {phase!r}")
    return token


def _load_quote_tick_daily_validations(
    universe: pd.DataFrame,
    requested_dates: Sequence[str],
    *,
    required: bool,
    loader: (
        Callable[
            [pd.DataFrame, Sequence[str]],
            Mapping[str, Mapping[str, object]],
        ]
        | None
    ),
) -> dict[str, dict[str, object]]:
    if not required:
        return {}
    if loader is None:
        from ..formal_quote_tick_evidence import build_formal_quote_tick_daily_validations

        loader = build_formal_quote_tick_daily_validations
    raw = loader(universe.copy(), tuple(requested_dates))
    if not isinstance(raw, Mapping):
        raise TypeError("quote tick validation loader must return a mapping")
    expected_dates = tuple(sorted(dict.fromkeys(str(day) for day in requested_dates)))
    if set(raw) != set(expected_dates):
        raise ValueError(
            "quote tick daily validation dates differ from formal run dates"
        )
    payloads: dict[str, dict[str, object]] = {}
    for day in expected_dates:
        value = raw[day]
        if not isinstance(value, Mapping):
            raise TypeError(
                f"quote tick daily validation must be a mapping for {day}"
            )
        payload = dict(value)
        expected_stock_count = int(
            universe.loc[universe["date"].eq(day), "code"].nunique()
        )
        if (
            payload.get("schema_version")
            != "formal_quote_tick_daily_validation_v1"
            or payload.get("price_unit_semantics")
            != "normalized_quote_tick_v1"
            or payload.get("status") != "passed"
            or int(payload.get("expected_stock_count", -1))
            != expected_stock_count
            or len(str(payload.get("validation_hash", ""))) != 64
            or any(
                character not in "0123456789abcdef"
                for character in str(payload.get("validation_hash", ""))
            )
        ):
            raise ValueError(
                f"quote tick daily validation did not pass its formal contract: {day}"
            )
        payloads[day] = payload
    return payloads


def run_formal_panel(
    cfg: BenchConfig,
    *,
    start: str = RESEARCH_START,
    end: str = RESEARCH_END,
    workers: int = 2,
    compute_workers: int | None = 16,
    compute_queue_depth: int | None = None,
    parser_threads_per_stream: int = 4,
    materialized_day_limit: int = 2,
    worker_internal_threads: int = 1,
    resume: bool = False,
    phase: str = "all",
    output_root: str | Path | None = None,
    dates: Sequence[str] | None = None,
    excluded_dates: Sequence[str] = (),
    codes: Sequence[str] | None = None,
    universe_loader: Callable[[BenchConfig, Sequence[str]], pd.DataFrame] | None = None,
    date_loader: Callable[..., Sequence[str]] | None = None,
    scheduler_factory=None,
    settings_factory=None,
    engine: FormalFactorEngine | None = None,
    extra_consumers: Sequence[tuple[str, object]] = (),
    emit_stock_day_progress: bool = False,
    train_artifact_mode: str = "full",
    pair_scoring_mode: str = "store",
    event_replay_mode: str = "legacy",
    response_execution_mode: str = "legacy",
    share_depth_replay: bool = False,
    stock_scoring_mode: str = "reference",
    order_audit_storage: str = "full",
    capture_exactness_evidence: bool = False,
    derived_scratch_root: str | Path | None = None,
    derived_bucket_count: int = DEFAULT_DERIVED_BUCKET_COUNT,
    query_data_time_upper_bound: wall_time | str | None = None,
    research_queries: bool = False,
    sse_clock_profiles_by_date: Mapping[str, Mapping[int, object]] | None = None,
    profile_code: str = "",
    profile_date: str = "",
    profile_output: str | Path | None = None,
    candidate_gate_config: CandidateGateConfig | None = None,
    frozen_gate_bundle_hash: str = "",
    frozen_calibration_replay_through_date: str = "",
    require_quote_tick_daily_validation: bool = False,
    quote_tick_validation_loader: (
        Callable[
            [pd.DataFrame, Sequence[str]],
            Mapping[str, Mapping[str, object]],
        ]
        | None
    ) = None,
) -> FormalPanelRun:
    """兼容旧关键字入口；新调用可直接传入分组配置。"""
    return run_panel(FormalPanelSpec(
        cfg=cfg,
        resources=FormalResources(
            workers=workers,
            compute_workers=compute_workers,
            compute_queue_depth=compute_queue_depth,
            parser_threads_per_stream=parser_threads_per_stream,
            materialized_day_limit=materialized_day_limit,
            worker_internal_threads=worker_internal_threads,
        ),
        scope=FormalScope(
            start=start,
            end=end,
            phase=phase,
            dates=dates,
            excluded_dates=excluded_dates,
            codes=codes,
        ),
        execution=FormalExecution(
            emit_stock_day_progress=emit_stock_day_progress,
            train_artifact_mode=train_artifact_mode,
            pair_scoring_mode=pair_scoring_mode,
            event_replay_mode=event_replay_mode,
            response_execution_mode=response_execution_mode,
            stock_scoring_mode=stock_scoring_mode,
            share_depth_replay=share_depth_replay,
            order_audit_storage=order_audit_storage,
            capture_exactness_evidence=capture_exactness_evidence,
            derived_scratch_root=derived_scratch_root,
            derived_bucket_count=derived_bucket_count,
            research_queries=research_queries,
            profile_code=profile_code,
            profile_date=profile_date,
            profile_output=profile_output,
            require_quote_tick_daily_validation=require_quote_tick_daily_validation,
        ),
        dependencies=FormalDependencies(
            universe_loader=universe_loader,
            date_loader=date_loader,
            scheduler_factory=scheduler_factory,
            settings_factory=settings_factory,
            quote_tick_validation_loader=quote_tick_validation_loader,
        ),
        resume=resume,
        output_root=output_root,
        engine=engine,
        extra_consumers=extra_consumers,
        query_data_time_upper_bound=query_data_time_upper_bound,
        sse_clock_profiles_by_date=sse_clock_profiles_by_date,
        candidate_gate_config=candidate_gate_config,
        frozen_gate_bundle_hash=frozen_gate_bundle_hash,
        frozen_calibration_replay_through_date=frozen_calibration_replay_through_date,
    ))


def run_panel(spec: FormalPanelSpec) -> FormalPanelRun:
    """按已校验的分组配置执行，科学计算与签收流程沿用现有实现。"""
    return _PanelExecution(
        spec=spec,
    ).run()


def resolve_day_manifest(record: Mapping[str, object], *, object_publication=None, staging_root=None,
                         share_feature_scopes=False) -> Mapping[str, object]:
    """Read a committed day manifest and verify its bound content identity."""
    if "manifest_reference" not in record:
        return record
    reference = record["manifest_reference"]
    path = Path(reference["path"])
    from ..formal_accepted_detail_retention import record as summary_record, matches_identity, summary_payload
    payload = summary_payload(path)
    if payload is not None:
        pass
    elif object_publication is None:
        payload = path.read_bytes()
    else:
        from tempfile import TemporaryDirectory
        if staging_root is None:
            raise ValueError("object day manifest requires owned local readback staging")
        Path(staging_root).mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="day-manifest-readback-", dir=staging_root) as temporary:
            local = Path(temporary) / path.name
            expected = reference["sha256"]
            if summary_record(path):
                expected = object_publication.readback_sha256(path)
                if not matches_identity(path, reference["sha256"], expected):
                    raise ValueError("committed day summary differs from its accepted identity")
            object_publication.stage_verified(path, local, expected_sha256=expected,
                                              maximum_bytes=512 * 1024**2)
            payload = local.read_bytes()
    if not matches_identity(path, reference["sha256"], hashlib.sha256(payload).hexdigest()):
        raise ValueError("committed day manifest hash differs from its reference")
    if reference.get("compression") == "gzip":
        payload = gzip.decompress(payload)
    elif reference.get("compression") is not None:
        raise ValueError("unsupported day manifest compression")
    from ..formal_day_manifest_codec import restore_day_manifest
    manifest = restore_day_manifest(json.loads(payload), in_place=True, share_feature_scopes=share_feature_scopes)
    if manifest["date"] != record["date"]:
        raise ValueError("committed day manifest date differs from its reference")
    return manifest


def _day_manifest_record(manifest, path, retain_full, *, file_sha256=None):
    if retain_full:
        return manifest
    from ..formal_accepted_detail_retention import current_hash
    return {"date": manifest["date"], "manifest_reference": {
        "path": str(Path(path).resolve()), "sha256": file_sha256 or current_hash(Path(path)),
        **({"compression": "gzip"} if Path(path).suffix == ".gz" else {})}}


def run_formal_windows(
    cfg: BenchConfig,
    *,
    evaluation_config: str | Path | FormalEvaluationSpecs = (
        DEFAULT_FORMAL_EVALUATION_CONFIG
    ),
    evaluation_ids: Sequence[str] | None = None,
    window_specs: Sequence[FactorWindowSpec] | None = None,
    evaluation_specs: Sequence[EvaluationBinding] | None = None,
    label_consumers: Sequence[tuple[str, object]] = (),
    build_labels: bool = False,
    research_queries: bool = False,
    sse_clock_profiles_by_date: Mapping[str, Mapping[int, object]] | None = None,
    retain_full_day_manifests: bool = True,
    object_publication=None,
    compress_day_manifests: bool = False,
    release_worker_memory: bool = False,
    worker_reclaim_threshold_bytes: int = 0,
    formal_label_price_batch: object | None = None,
    formal_label_config_path: str | Path = DEFAULT_FORMAL_LABEL_CONFIG,
    formal_label_audit_report: Mapping[str, object] | None = None,
    start: str = RESEARCH_START,
    end: str = RESEARCH_END,
    workers: int = 2,
    compute_workers: int | None = 16,
    compute_queue_depth: int | None = None,
    parser_threads_per_stream: int = 4,
    materialized_day_limit: int = 2,
    worker_internal_threads: int = 1,
    resume: bool = False,
    phase: str = "all",
    output_root: str | Path | None = None,
    dates: Sequence[str] | None = None,
    excluded_dates: Sequence[str] = (),
    codes: Sequence[str] | None = None,
    universe_loader: Callable[[BenchConfig, Sequence[str]], pd.DataFrame] | None = None,
    date_loader: Callable[..., Sequence[str]] | None = None,
    scheduler_factory=None,
    settings_factory=None,
    engines: Mapping[str, FormalFactorEngine] | None = None,
    day_finalizer=None,
    day_manifest_ready=None,
    preregister_path: str | Path = DEFAULT_FORMAL_FACTOR_PREREGISTER,
    feature_manifest_path: str | Path | None = None,
    scope_runtime_contrast: str | None = None,
    priority_dates: Sequence[str] = (),
    range_priority_codes_by_date: Mapping[str, Sequence[str]] | None = None,
    frozen_parameters_by_window: Mapping[str, str | Path | None] | None = None,
    candidate_gate_configs_by_window: (
        Mapping[str, CandidateGateConfig] | None
    ) = None,
    frozen_gate_bundle_hashes_by_window: Mapping[str, str] | None = None,
    emit_stock_day_progress: bool = False,
    train_artifact_mode: str = "full",
    pair_scoring_mode: str = "store",
    event_replay_mode: str = "legacy",
    response_execution_mode: str = "legacy",
    share_depth_replay: bool = False,
    stock_scoring_mode: str = "reference",
    order_audit_storage: str = "full",
    capture_exactness_evidence: bool = False,
    frozen_calibration_replay_through_date: str = "",
    derived_scratch_root: str | Path | None = None,
    derived_bucket_count: int = DEFAULT_DERIVED_BUCKET_COUNT,
    streaming_day_bucket_bytes: int = 0,
    profile_code: str = "",
    profile_date: str = "",
    profile_output: str | Path | None = None,
    require_quote_tick_daily_validation: bool = False,
    quote_tick_validation_loader: (
        Callable[
            [pd.DataFrame, Sequence[str]],
            Mapping[str, Mapping[str, object]],
        ]
        | None
    ) = None,
) -> FormalMultiWindowRun:
    """兼容旧关键字入口；新调用可直接传入分组配置。"""
    return run_windows(FormalRunSpec(
        cfg=cfg,
        resources=FormalResources(
            release_worker_memory=release_worker_memory,
            worker_reclaim_threshold_bytes=worker_reclaim_threshold_bytes,
            workers=workers,
            compute_workers=compute_workers,
            compute_queue_depth=compute_queue_depth,
            parser_threads_per_stream=parser_threads_per_stream,
            materialized_day_limit=materialized_day_limit,
            worker_internal_threads=worker_internal_threads,
            streaming_day_bucket_bytes=streaming_day_bucket_bytes,
        ),
        scope=FormalScope(
            start=start,
            end=end,
            phase=phase,
            dates=dates,
            excluded_dates=excluded_dates,
            codes=codes,
            priority_dates=priority_dates,
            range_priority_codes_by_date=range_priority_codes_by_date,
        ),
        execution=FormalExecution(
            research_queries=research_queries,
            retain_full_day_manifests=retain_full_day_manifests,
            compress_day_manifests=compress_day_manifests,
            emit_stock_day_progress=emit_stock_day_progress,
            train_artifact_mode=train_artifact_mode,
            pair_scoring_mode=pair_scoring_mode,
            event_replay_mode=event_replay_mode,
            response_execution_mode=response_execution_mode,
            stock_scoring_mode=stock_scoring_mode,
            share_depth_replay=share_depth_replay,
            order_audit_storage=order_audit_storage,
            capture_exactness_evidence=capture_exactness_evidence,
            derived_scratch_root=derived_scratch_root,
            derived_bucket_count=derived_bucket_count,
            profile_code=profile_code,
            profile_date=profile_date,
            profile_output=profile_output,
            require_quote_tick_daily_validation=require_quote_tick_daily_validation,
        ),
        dependencies=FormalDependencies(
            universe_loader=universe_loader,
            date_loader=date_loader,
            scheduler_factory=scheduler_factory,
            settings_factory=settings_factory,
            day_finalizer=day_finalizer,
            day_manifest_ready=day_manifest_ready,
            quote_tick_validation_loader=quote_tick_validation_loader,
        ),
        evaluation_config=evaluation_config,
        evaluation_ids=evaluation_ids,
        window_specs=window_specs,
        evaluation_specs=evaluation_specs,
        label_consumers=label_consumers,
        build_labels=build_labels,
        sse_clock_profiles_by_date=sse_clock_profiles_by_date,
        object_publication=object_publication,
        formal_label_price_batch=formal_label_price_batch,
        formal_label_config_path=formal_label_config_path,
        formal_label_audit_report=formal_label_audit_report,
        resume=resume,
        output_root=output_root,
        engines=engines,
        preregister_path=preregister_path,
        feature_manifest_path=feature_manifest_path,
        scope_runtime_contrast=scope_runtime_contrast,
        frozen_parameters_by_window=frozen_parameters_by_window,
        candidate_gate_configs_by_window=candidate_gate_configs_by_window,
        frozen_gate_bundle_hashes_by_window=frozen_gate_bundle_hashes_by_window,
        frozen_calibration_replay_through_date=frozen_calibration_replay_through_date,
    ))


def run_windows(spec: FormalRunSpec) -> FormalMultiWindowRun:
    """按已校验的分组配置执行，科学计算与签收流程沿用现有实现。"""
    return _WindowExecution(
        spec=spec,
    ).run()


def _finalize_formal_day(
    *,
    root: Path,
    phase: str,
    durable: frozenset[Artifact] | set[Artifact],
    current_engine: FormalFactorEngine,
    preflight_pair_execution: PairExecutionPlan,
    formal_columns: Sequence[str],
    context: Mapping[str, object],
    date_record: object,
    day_tasks: Sequence[object],
    query_records: Sequence[object],
    scheduler_settings: object,
    day_preflight_seconds: float,
    day_universe_prepare_seconds: float,
    derived_scratch_root: Path,
    derived_bucket_count: int,
    derived_run_id: str,
    object_publication=None,
    publication_pipeline=None,
    consumer_name: str = FORMAL_PANEL_CONSUMER_NAME,
    window_spec: FactorWindowSpec = default_factor_window_spec(),
    query_data_time_upper_bound: str | None = None,
    query_data_time_intervals_by_table: Mapping[
        str, Sequence[object]
    ] | None = None,
) -> dict[str, object]:
    """Validate, publish, and release one completed scheduler day."""

    day = str(getattr(date_record, "date"))
    expected_codes = list(context["expected_codes"])
    task_records = {
        str(task.code): task
        for task in day_tasks
        if task.consumer == consumer_name
    }
    day_result_validation_started = time.perf_counter()
    rows: list[pd.DataFrame] = []
    stock_seconds: list[float] = []
    stock_phase_values: dict[str, list[float]] = {
        name: [] for name in _STOCK_DAY_PHASE_FIELDS
    }
    stock_phase_rows: list[dict[str, object]] = []
    scheduler_phase_values: dict[str, list[float]] = {
        name: [] for name in _SCHEDULER_PHASE_FIELDS
    }
    scheduler_phase_rows: list[dict[str, object]] = []
    cache_counts: Counter[str] = Counter()
    cache_retained_bytes: Counter[str] = Counter()
    cache_retained_rows: list[dict[str, object]] = []
    pair_reduction_counts: Counter[str] = Counter()
    pair_reduction_scalars: Counter[str] = Counter()
    pair_reduction_signatures: dict[str, Counter[str]] = defaultdict(Counter)
    pair_reduction_transforms: dict[str, dict[str, object]] = {}
    scorer_phase_totals: Counter[str] = Counter()
    table_rows: Counter[str] = Counter()
    table_codes: dict[str, set[str]] = {table: set() for table in L2_TABLES}
    available_codes: list[str] = []
    no_evidence_codes: list[str] = []
    factor_counts: dict[str, Counter[str]] = defaultdict(Counter)
    pending_calibration_count = 0
    pair_candidate_stocks: list[dict[str, object]] = []
    stock_response_telemetry: list[dict[str, object]] = []
    stock_proxy_bank_telemetry: list[dict[str, object]] = []
    registered_source_gaps: list[dict[str, object]] = []
    stock_day_exactness_evidence: list[dict[str, object]] = []
    artifact_commit_contract_complete = True
    derived_fragments: list[DerivedFragment] = []

    for code in expected_codes:
        task = task_records.get(code)
        if task is None:
            raise RuntimeError(
                f"missing formal scheduler task for {day} {code}"
            )
        if task.status == "done":
            payload = task.payload
            if not isinstance(payload, Mapping):
                raise RuntimeError(
                    f"formal scheduler payload is missing for {day} {code}"
                )
            artifact_commit_contract_complete = (
                artifact_commit_contract_complete
                and payload.get("artifact_commit_schema")
                == COMMIT_SCHEMA_VERSION
            )
            row = payload["row"].copy()
            payload_table_rows = {
                str(table): int(count)
                for table, count in payload.get("table_rows", {}).items()
            }
            unexpected_tables = sorted(
                set(payload_table_rows).difference(L2_TABLES)
            )
            if unexpected_tables:
                raise RuntimeError(
                    f"unexpected L2 table counts for {day} {code}: "
                    f"{unexpected_tables}"
                )
            complete_table_rows = {
                table: payload_table_rows.get(table, 0) for table in L2_TABLES
            }
            if (
                any(count < 0 for count in complete_table_rows.values())
                or sum(complete_table_rows.values()) <= 0
                or sum(complete_table_rows.values()) != int(task.input_rows)
            ):
                raise RuntimeError(
                    f"inconsistent L2 row counts for {day} {code}: "
                    f"task={task.input_rows} tables={complete_table_rows}"
                )
            available_codes.append(code)
            if payload.get("registered_source_gap") is not None:
                from ..formal_production_source_gaps import validate_gap_rows
                proof = payload["registered_source_gap"]
                if proof.get("code") != code:
                    raise ValueError("registered source-gap task identity differs")
                validate_gap_rows(row, formal_columns, [proof], day)
                registered_source_gaps.append(proof)
            for table, count in complete_table_rows.items():
                table_rows[table] += count
                if count:
                    table_codes[table].add(code)
            payload_phases = {
                str(name): float(value)
                for name, value in payload.get("stock_day_phases", {}).items()
                if name in _STOCK_DAY_PHASE_FIELDS
            }
            if "worker_total" not in payload_phases:
                payload_phases["worker_total"] = float(
                    payload.get("factor_seconds", task.elapsed_seconds)
                )
            stock_seconds.append(payload_phases["worker_total"])
            phase_row: dict[str, object] = {
                "code": code,
                "worker_lifecycle": dict(payload.get('worker_lifecycle', {})),
                "evidence_status": "registered_source_gap" if payload.get("registered_source_gap") else "available",
                "event_rows": int(task.input_rows),
                "order_rows": int(complete_table_rows["order"]),
                "trade_rows": int(complete_table_rows["trade"]),
                "cancel_rows": int(complete_table_rows["cancel"]),
                "raw_pair_count": int(
                    payload.get("pair_candidate_raw_pair_count", 0)
                ),
                "accepted_pair_count": int(
                    payload.get("pair_candidate_accepted_pair_count", 0)
                ),
            }
            for phase_name in _STOCK_DAY_PHASE_FIELDS:
                value = float(payload_phases.get(phase_name, 0.0))
                stock_phase_values[phase_name].append(value)
                phase_row[phase_name] = value
            stock_phase_rows.append(phase_row)
            for name, value in payload.get("cache_counts", {}).items():
                cache_counts[str(name)] += int(value)
            retained = {
                str(name): int(value)
                for name, value in payload.get(
                    "retained_bytes_by_cache", {}
                ).items()
            }
            cache_retained_bytes.update(retained)
            cache_retained_rows.append(
                {
                    "code": code,
                    "total_bytes": sum(retained.values()),
                    "by_cache": retained,
                }
            )
            for name, value in payload.get(
                "pair_reduction_counts", {}
            ).items():
                pair_reduction_counts[str(name)] += int(value)
            _accumulate_pair_reduction_telemetry(
                payload.get("pair_reduction_telemetry", {}),
                scalars=pair_reduction_scalars,
                signatures=pair_reduction_signatures,
                transforms=pair_reduction_transforms,
            )
            for name, value in payload.get(
                "scorer_phase_seconds", {}
            ).items():
                scorer_phase_totals[str(name)] += float(value)
            scheduler_phase_row: dict[str, object] = {"code": code}
            for phase_name in _SCHEDULER_PHASE_FIELDS:
                value = getattr(task, phase_name, None)
                if value is not None:
                    scheduler_phase_values[phase_name].append(float(value))
                    scheduler_phase_row[phase_name] = float(value)
            scheduler_phase_rows.append(scheduler_phase_row)
            pair_candidate_stocks.append(
                _pair_candidate_payload_for_day(payload, code=code)
            )
            stock_response_telemetry.append(
                _stock_response_telemetry_for_day(
                    payload,
                    code=code,
                )
            )
            raw_proxy_telemetry = payload.get("proxy_bank_telemetry", {})
            if isinstance(raw_proxy_telemetry, Mapping) and raw_proxy_telemetry:
                stock_proxy_bank_telemetry.append(
                    {"code": code, **restore_feature_scope_transfer(raw_proxy_telemetry,
                        scope=getattr(current_engine, "feature_scope", None),
                        scope_sha256=getattr(current_engine, "feature_scope_sha256", None))}
                )
            raw_exactness = payload.get("exactness_evidence", {})
            if isinstance(raw_exactness, Mapping) and raw_exactness:
                stock_day_exactness_evidence.append(
                    {
                        "code": code,
                        **dict(raw_exactness),
                    }
                )
            derived_fragments.extend(
                DerivedFragment.from_payload(value)
                for value in payload.get("derived_fragments", ())
            )
            for value in payload.get("factor_telemetry", ()):
                factor_counts[str(value.get("specification_id", ""))][
                    str(value.get("status", "unknown"))
                ] += 1
                if str(value.get("reason", "")) == "pending_calibration":
                    pending_calibration_count += 1
        elif task.status == "skipped_no_data":
            pair_root: Path | None = None
            pair_generation = None
            pair_target: PairCandidateBuildTarget | None = None
            if preflight_pair_execution.create_parquet_sink:
                pair_root = formal_pair_candidate_root(
                    root,
                    code,
                    day,
                    window_token=window_spec.output_token,
                )
                pair_generation = begin_artifact_generation(pair_root)
                pair_target = PairCandidateBuildTarget(
                    path=pair_generation.component_path("components.parquet"),
                    is_uncommitted_unique_component=True,
                )
            empty_calibration_sink = (
                CalibrationSufficientSink()
                if preflight_pair_execution.create_calibration_sink
                else None
            )
            empty_gate_calibration_sink = (
                GateCalibrationCandidateSink(
                    derived_scratch_root,
                    run_id=derived_run_id,
                    date=day,
                    code=code,
                    artifact_metadata={
                        "factor_window_id": window_spec.window_id,
                        "factor_window_token": window_spec.output_token,
                        "factor_window_spec_hash": window_spec.spec_hash,
                        "return_labels_read": False,
                    },
                )
                if preflight_pair_execution.create_calibration_sink
                else None
            )
            empty_kwargs: dict[str, object] = {"code": code, "date": day}
            if pair_target is not None:
                empty_kwargs["pair_candidate_staging_path"] = pair_target
            empty_sinks = tuple(
                sink
                for sink in (
                    empty_calibration_sink,
                    empty_gate_calibration_sink,
                )
                if sink is not None
            )
            if empty_sinks:
                empty_kwargs["pair_candidate_sinks"] = empty_sinks
            empty = current_engine.empty_stock_day_result(**empty_kwargs)
            row = empty.row.copy()
            if getattr(current_engine, "raw_bank", False) and _engine_phase(phase) == "score":
                from ..formal_order_audit_storage import write_stock_order_audits
                derived_fragments.extend(write_stock_order_audits(
                    derived_scratch_root, run_id=derived_run_id, date=day, code=code, tables={}, stock={},
                    mode=getattr(current_engine.config, "order_audit_storage", "full"), metadata={"factor_window_id": window_spec.window_id,
                        "factor_window_token": window_spec.output_token,
                        "return_labels_read": False, "input_status": "no_evidence"}))
            if (
                isinstance(empty.pair_candidates, PairCandidateStore)
                and Artifact.PAIRS in durable
                and preflight_pair_execution.persist_full_pairs
            ):
                if pair_root is None:
                    raise RuntimeError(
                        "empty materialized source is missing artifact root"
                    )
                write_pair_candidates(
                    empty.pair_candidates,
                    pair_root,
                    artifact_metadata={
                        "factor_window_id": window_spec.window_id,
                        "factor_window_token": window_spec.output_token,
                        "factor_window_spec_hash": window_spec.spec_hash,
                        "return_labels_read": False,
                    },
                )
            if (
                empty_calibration_sink is not None
                and empty_calibration_sink.result is not None
            ):
                derived_fragments.append(
                    write_calibration_fragment(
                        derived_scratch_root,
                        run_id=derived_run_id,
                        result=empty_calibration_sink.result,
                        date=day,
                        code=code,
                        artifact_metadata={
                            "factor_window_id": window_spec.window_id,
                            "factor_window_token": window_spec.output_token,
                            "factor_window_spec_hash": window_spec.spec_hash,
                            "return_labels_read": False,
                        },
                    )
                )
            if empty_gate_calibration_sink is not None:
                if empty_gate_calibration_sink.result is None:
                    raise RuntimeError(
                        "empty gate calibration sink did not publish its fragment"
                    )
                derived_fragments.append(empty_gate_calibration_sink.result)
            if getattr(empty, "historical_observation_primitives", None) is not None:
                derived_fragments.extend(
                    write_hist_observation_fragments(
                        derived_scratch_root,
                        run_id=derived_run_id,
                        date=day,
                        code=code,
                        primitives=empty.historical_observation_primitives,
                        artifact_metadata={
                            "factor_window_id": window_spec.window_id,
                            "factor_window_token": window_spec.output_token,
                            "factor_window_spec_hash": window_spec.spec_hash,
                            "return_labels_read": False,
                        },
                    )
                )
            pair_candidate_stocks.append(
                {
                    "code": code,
                    **_pair_candidate_telemetry(empty.pair_candidates),
                }
            )
            if hasattr(empty.pair_candidates, "close"):
                empty.pair_candidates.close(
                    remove_owned_staging=(
                        Artifact.PAIRS not in durable
                        or not preflight_pair_execution.persist_full_pairs
                    )
                )
            elif pair_generation is not None:
                _discard_empty_generation(pair_generation.generation_root)
            no_evidence_codes.append(code)
            stock_seconds.append(0.0)
            stock_phase_rows.append(
                {
                    "code": code,
                    "evidence_status": "no_evidence",
                    "event_rows": 0,
                    "order_rows": 0,
                    "trade_rows": 0,
                    "cancel_rows": 0,
                    "raw_pair_count": 0,
                    "accepted_pair_count": 0,
                    **dict.fromkeys(_STOCK_DAY_PHASE_FIELDS, 0.0),
                }
            )
            for phase_name in _STOCK_DAY_PHASE_FIELDS:
                stock_phase_values[phase_name].append(0.0)
            for value in empty.telemetry:
                factor_counts[value.specification_id][value.status] += 1
        else:
            raise RuntimeError(
                f"formal task failed for {day} {code}: {task.error}"
            )
        _validate_stock_day_row(
            row,
            expected_code=code,
            expected_date=day,
            formal_columns=formal_columns,
        )
        rows.append(row)

    l2_audit = _validate_l2_query_audit(
        day=day,
        query_records=query_records,
        expected_codes=expected_codes,
        available_codes=available_codes,
        no_evidence_codes=no_evidence_codes,
        table_rows=table_rows,
        table_codes=table_codes,
        query_data_time_upper_bound=query_data_time_upper_bound,
        query_data_time_intervals_by_table=(
            query_data_time_intervals_by_table
        ),
    )
    publication_workers = int(getattr(scheduler_settings, "derived_publication_workers",
        min(4, int(getattr(scheduler_settings, "compute_workers", 1) or 1))) or 1)
    concurrent_publication = bool(object_publication is not None and derived_fragments
        and publication_pipeline is None and publication_workers >= 4)

    def publish_buckets():
        if derived_fragments:
            day_bucket_started = time.perf_counter()
            day_bucket_commit = merge_day_fragments(
                derived_fragments,
                output_root=root,
                scratch_root=derived_scratch_root,
                date=day,
                bucket_count=derived_bucket_count,
                window_token=window_spec.output_token,
                window_id=window_spec.window_id,
                window_spec_hash=window_spec.spec_hash,
                object_publication=object_publication,
                publication_workers=(max(1, publication_workers - 2)
                    if concurrent_publication else publication_workers),
                scratch_hard_limit_bytes=_hot_scratch_limits()[1],
                publication_pipeline=publication_pipeline,
            )
            day_bucket_seconds = time.perf_counter() - day_bucket_started
        else:
            day_bucket_commit, day_bucket_seconds = None, 0.0
        return day_bucket_commit, day_bucket_seconds

    panel = pd.concat(rows, ignore_index=True)
    panel = panel.sort_values(["date", "code"], kind="mergesort").reset_index(
        drop=True
    )
    _validate_day_panel(
        panel,
        expected_codes=expected_codes,
        expected_date=day,
        formal_columns=formal_columns,
    )
    day_result_validation_seconds = (
        time.perf_counter() - day_result_validation_started
    )
    day_manifest_finalize_started = time.perf_counter()

    def publish_outputs():
        panel_sha256 = _atomic_write_parquet(panel, context["shard"],
            object_publication=object_publication, staging_root=derived_scratch_root) or _sha256_file(context["shard"])
        factor_block_manifest = _write_count_proxy_factor_blocks(
            root=root,
            day=day,
            engine=current_engine,
            window_spec=window_spec,
            panel=panel,
            formal_columns=formal_columns,
            stock_telemetry=stock_proxy_bank_telemetry,
            object_publication=object_publication,
            staging_root=derived_scratch_root / "factor-block-publication" if object_publication else None,
        )
        availability = _availability_frame(day, available_codes)
        if registered_source_gaps:
            gap_codes = {row["code"] for row in registered_source_gaps}
            availability["factor_availability_reason"] = [
                "registered_source_gap" if code in gap_codes else "available" for code in availability.code]
        availability_sha256 = _atomic_write_parquet(availability, context["availability"],
            object_publication=object_publication, staging_root=derived_scratch_root) or _sha256_file(context["availability"])
        availability_manifest = {
            "schema_version": FORMAL_L2_AVAILABILITY_SCHEMA_VERSION,
            "status": "success",
            "provider": L2_PROVIDER,
            "database": "l2",
            "source_gateway": L2_SOURCE_GATEWAY,
            "date": day,
            "factor_window_id": window_spec.window_id,
            "factor_window_token": window_spec.output_token,
            "factor_window_spec_hash": window_spec.spec_hash,
            "code_scope": "explicit formal L1 eligible universe",
            "candidate_code_count": len(expected_codes),
            "candidate_codes_hash": _codes_hash(expected_codes),
            "available_code_count": len(available_codes),
            "available_codes_hash": _codes_hash(available_codes),
            "no_evidence_code_count": len(no_evidence_codes),
            "no_evidence_codes_hash": _codes_hash(no_evidence_codes),
            "table_rows": l2_audit["table_rows"],
            "l2_queries_per_table": l2_audit["l2_queries_per_table"],
            "l2_query_count": l2_audit["l2_query_count"],
            "l2_data_time_upper_bound": l2_audit[
                "l2_data_time_upper_bound"
            ],
            "l2_data_time_intervals": l2_audit[
                "l2_data_time_intervals"
            ],
            "l2_data_time_interval_fingerprints": l2_audit[
                "l2_data_time_interval_fingerprints"
            ],
            "l2_query_read_rows": l2_audit["l2_query_read_rows"],
            "l2_query_retained_rows": l2_audit["l2_query_retained_rows"],
            "l2_query_discarded_rows": l2_audit[
                "l2_query_discarded_rows"
            ],
            "l2_table_parallelism": l2_audit["l2_table_parallelism"],
            "l2_replay_count": 0,
            "parquet_sha256": availability_sha256,
            "created_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        }
        _atomic_write_json(
            availability_manifest, context["availability_manifest"],
            object_publication=object_publication, staging_root=derived_scratch_root,
        )
        return panel_sha256, factor_block_manifest, availability_sha256

    write_started = time.perf_counter()
    (day_bucket_commit, day_bucket_seconds), output_publication = _complete_day_publication(
        publish_buckets, publish_outputs, concurrent=concurrent_publication)
    panel_sha256, factor_block_manifest, availability_sha256 = output_publication
    write_seconds = time.perf_counter() - write_started
    output_rows = int(len(panel))
    day_cleanup_started = time.perf_counter()
    rows.clear()
    del panel
    day_cleanup_seconds = time.perf_counter() - day_cleanup_started
    hot_scratch_warning_bytes, hot_scratch_hard_limit_bytes = (
        _hot_scratch_limits()
    )
    derived_scratch_peak_bytes = (
        int(day_bucket_commit.scratch_fragment_bytes)
        if day_bucket_commit is not None
        else 0
    )
    if derived_scratch_peak_bytes > hot_scratch_hard_limit_bytes:
        raise ValueError(
            "derived scratch peak exceeds configured hot scratch hard limit"
        )
    _validate_stock_progress_contract(
        expected_codes=expected_codes,
        available_codes=available_codes,
        no_evidence_codes=no_evidence_codes,
        stock_phase_rows=stock_phase_rows,
    )
    manifest = {
        **context["fingerprint"],
        "schema_version": FORMAL_PANEL_RUNNER_SCHEMA_VERSION,
        "status": "success",
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
        "date": day,
        "phase": phase,
        "engine_phase": _engine_phase(phase),
        "expected_codes": expected_codes,
        "expected_stock_count": len(expected_codes),
        "available_codes": list(available_codes),
        **({"registered_source_gaps": registered_source_gaps} if registered_source_gaps else {}),
        "available_stock_count": len(available_codes),
        "available_codes_hash": _codes_hash(available_codes),
        "no_evidence_codes": list(no_evidence_codes),
        "no_evidence_stock_count": len(no_evidence_codes),
        "no_evidence_codes_hash": _codes_hash(no_evidence_codes),
        "stock_day_progress_count": len(stock_phase_rows),
        "output_rows": output_rows,
        "panel_parquet_sha256": panel_sha256,
        "factor_block_schema_version": (
            FACTOR_BLOCK_SCHEMA_VERSION
            if factor_block_manifest is not None
            else None
        ),
        "factor_block_manifest": (
            str(factor_block_manifest)
            if factor_block_manifest is not None
            else None
        ),
        "formal_columns": list(formal_columns),
        "universe": context["universe"],
        "provider": L2_PROVIDER,
        "database": "l2",
        "source_gateway": L2_SOURCE_GATEWAY,
        "l2_query_status": "success",
        "l2_queries_per_table": l2_audit["l2_queries_per_table"],
        "l2_query_count": l2_audit["l2_query_count"],
        "l2_data_time_upper_bound": l2_audit[
            "l2_data_time_upper_bound"
        ],
        "l2_data_time_intervals": l2_audit[
            "l2_data_time_intervals"
        ],
        "l2_data_time_interval_fingerprints": l2_audit[
            "l2_data_time_interval_fingerprints"
        ],
        "l2_table_parallelism": l2_audit["l2_table_parallelism"],
        "l2_replay_count": 0,
        "table_rows": l2_audit["table_rows"],
        "availability_schema_version": FORMAL_L2_AVAILABILITY_SCHEMA_VERSION,
        "availability_parquet_sha256": availability_sha256,
        "factor_status_counts": {
            key: dict(value)
            for key, value in sorted(factor_counts.items())
            if key
        },
        "stock_day_factor_timing_seconds": _timing_distribution(
            stock_seconds
        ),
        "stock_day_phase_timing_seconds": {
            name: _timing_distribution_with_top_stocks(
                values, stock_phase_rows, phase=name
            )
            for name, values in stock_phase_values.items()
        },
        "scheduler_phase_timing_seconds": {
            name: _timing_distribution_with_top_stocks(
                values, scheduler_phase_rows, phase=name
            )
            for name, values in scheduler_phase_values.items()
        },
        "stock_day_phase_rows": sorted(
            (dict(stock_row) for stock_row in stock_phase_rows),
            key=lambda value: str(value["code"]),
        ),
        "top_slow_stocks": sorted(
            (
                {
                    **stock_row,
                    "raw_to_accepted_ratio": (
                        int(stock_row["raw_pair_count"])
                        / int(stock_row["accepted_pair_count"])
                        if int(stock_row["accepted_pair_count"]) > 0
                        else None
                    ),
                }
                for stock_row in stock_phase_rows
            ),
            key=lambda value: (
                -float(value["worker_total"]),
                str(value["code"]),
            ),
        )[:20],
        "scorer_phase_seconds": dict(sorted(scorer_phase_totals.items())),
        "cache_counts": dict(sorted(cache_counts.items())),
        "cache_retained_bytes": dict(sorted(cache_retained_bytes.items())),
        "top_cache_retained_stocks": sorted(
            cache_retained_rows,
            key=lambda value: (
                -int(value["total_bytes"]),
                str(value["code"]),
            ),
        )[:20],
        "pair_reduction_counts": dict(sorted(pair_reduction_counts.items())),
        "pair_reduction_telemetry": _pair_reduction_telemetry_payload(
            pair_reduction_scalars,
            pair_reduction_signatures,
            pair_reduction_transforms,
        ),
        "stock_response_telemetry": sorted(
            stock_response_telemetry,
            key=lambda value: str(value["code"]),
        ),
        "stock_proxy_bank_telemetry": sorted(
            stock_proxy_bank_telemetry,
            key=lambda value: str(value["code"]),
        ),
        "stock_day_exactness_evidence": sorted(
            stock_day_exactness_evidence,
            key=lambda value: str(value["code"]),
        ),
        "resource_configuration": {
            "cpu_quota": int(scheduler_settings.quota.cpu_cores)
            if hasattr(scheduler_settings, "quota")
            else None,
            "extract_workers": getattr(
                scheduler_settings, "extract_workers", None
            ),
            "compute_workers": getattr(
                scheduler_settings, "compute_workers", None
            ),
            "compute_queue_depth": getattr(
                scheduler_settings, "compute_queue_depth", None
            ),
            "parser_threads_per_stream": getattr(
                scheduler_settings, "parser_threads_per_stream", None
            ),
            "materialized_day_limit": getattr(
                scheduler_settings, "materialized_day_limit", None
            ),
            "worker_internal_threads": getattr(
                scheduler_settings, "worker_internal_threads", None
            ),
            "hot_scratch_warning_bytes": hot_scratch_warning_bytes,
            "hot_scratch_hard_limit_bytes": hot_scratch_hard_limit_bytes,
        },
        "max_compute_tasks_in_flight_observed": int(
            getattr(
                date_record,
                "max_compute_tasks_in_flight_observed",
                0,
            )
        ),
        "max_busy_workers_observed": int(
            getattr(date_record, "max_busy_workers_observed", 0)
        ),
        "retained_accounting_seconds": float(
            getattr(date_record, "retained_accounting_seconds", 0.0)
        ),
        "retained_accounting_measured_frame_count": int(
            getattr(
                date_record,
                "retained_accounting_measured_frame_count",
                0,
            )
        ),
        "scheduler_queue_fill_seconds": float(
            getattr(date_record, "scheduler_queue_fill_seconds", 0.0)
        ),
        "scheduler_initial_queue_fill_seconds": float(
            getattr(
                date_record,
                "scheduler_initial_queue_fill_seconds",
                0.0,
            )
        ),
        "scheduler_queue_ramp_seconds": float(
            getattr(date_record, "scheduler_queue_ramp_seconds", 0.0)
        ),
        "retained_task_payload_bytes": 0,
        "derived_bucket_count": int(derived_bucket_count),
        "order_audit_storage": getattr(current_engine.config, "order_audit_storage", "full"),
        "raw_bank_audit_required": bool(getattr(current_engine, "raw_bank", False) and _engine_phase(phase) == "score"),
        "derived_day_bucket_manifest": (
            str(day_bucket_commit.manifest_path)
            if day_bucket_commit is not None
            else None
        ),
        "derived_day_bucket_component_count": (
            int(day_bucket_commit.component_count)
            if day_bucket_commit is not None
            else 0
        ),
        "derived_day_bucket_row_count": (
            int(day_bucket_commit.row_count)
            if day_bucket_commit is not None
            else 0
        ),
        "derived_scratch_peak_files": (
            int(day_bucket_commit.scratch_fragment_count)
            if day_bucket_commit is not None
            else 0
        ),
        "derived_scratch_peak_bytes": (
            derived_scratch_peak_bytes
        ),
        "derived_scratch_warning_exceeded": (
            derived_scratch_peak_bytes > hot_scratch_warning_bytes
        ),
        "derived_scratch_orphan_files": 0,
        "pending_calibration_specification_count": (
            pending_calibration_count
        ),
        "pair_execution_plan": asdict(preflight_pair_execution),
        "computed_specification_count": sum(
            counts.get("computed", 0) for counts in factor_counts.values()
        ),
        "skipped_specification_count": sum(
            counts.get("skipped", 0) for counts in factor_counts.values()
        ),
        **(
            {
                "quote_tick_daily_validation": context[
                    "quote_tick_daily_validation"
                ]
            }
            if "quote_tick_daily_validation" in context
            else {}
        ),
        **_aggregate_pair_candidate_telemetry(
            pair_candidate_stocks,
            calibration_sweep_only=phase == "calibration",
        ),
        "timing_seconds": {
            "daily_extraction": float(date_record.elapsed_seconds),
            "daily_compute": float(
                getattr(date_record, "compute_seconds", sum(stock_seconds))
            ),
            "factor_sum": float(sum(stock_seconds)),
            "shard_write": float(write_seconds),
            "day_preflight": float(day_preflight_seconds),
            "day_universe_prepare": float(day_universe_prepare_seconds),
            "day_result_validation": float(day_result_validation_seconds),
            "day_callback": 0.0,
            "day_commit": 0.0,
            "day_bucket_merge_commit": float(day_bucket_seconds),
            "day_manifest_finalize": 0.0,
            "day_cleanup": float(day_cleanup_seconds),
        },
        "created_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
    }
    if artifact_commit_contract_complete:
        manifest["artifact_commit_schema"] = COMMIT_SCHEMA_VERSION
    manifest["timing_seconds"]["day_manifest_finalize"] = float(
        time.perf_counter() - day_manifest_finalize_started
    )
    return manifest


def _stable_contract_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_count_proxy_factor_blocks(
    *,
    root: Path,
    day: str,
    engine: FormalFactorEngine,
    window_spec: FactorWindowSpec,
    panel: pd.DataFrame,
    formal_columns: Sequence[str],
    stock_telemetry: Sequence[Mapping[str, object]],
    object_publication=None,
    staging_root: Path | None = None,
) -> Path | None:
    """Publish the count-proxy panel as immutable 64-factor blocks."""

    registry = getattr(engine, "count_proxy_registry", None)
    if registry is None:
        return None
    expected_columns = tuple(registry.factor_ids)
    if tuple(formal_columns) != expected_columns:
        raise ValueError("count proxy block columns differ from the frozen registry")
    denominator_hash = _stable_contract_hash(
        {
            "aggregation": "count",
            "denominator": registry.denominator,
        }
    )
    context_hash = _stable_contract_hash(tuple(registry.contexts))
    for telemetry in stock_telemetry:
        observed_denominator = telemetry.get("denominator_schema_hash")
        observed_context = telemetry.get("context_schema_hash")
        if observed_denominator not in {None, denominator_hash}:
            raise ValueError("stock denominator schema hash differs from panel contract")
        if observed_context not in {None, context_hash}:
            raise ValueError("stock context schema hash differs from panel contract")
        purpose_telemetry = telemetry.get("purposes")
        if not isinstance(purpose_telemetry, Mapping):
            raise ValueError("count proxy stock telemetry is missing purpose telemetry")
        if (
            purpose_telemetry.get("retreat_source")
            != "shared_local_best_response_action_profile"
        ):
            raise ValueError(
                "count proxy factor blocks require the shared local-best retreat profile"
            )
    block_root = (
        formal_panel_root(root, window_token=window_spec.output_token)
        / "factor_blocks"
        / f"date={day}"
    )
    return write_factor_block_generation(
        block_root,
        panel,
        factor_columns=expected_columns,
        registry_hash=registry.registry_hash,
        window_hash=window_spec.spec_hash,
        denominator_schema_hash=denominator_hash,
        context_schema_hash=context_hash,
        block_columns=64,
        object_publication=object_publication,
        staging_root=staging_root,
    )


def _universe_identity(frame: pd.DataFrame) -> dict[str, object]:
    columns = [
        column
        for column in (
            "date",
            "code",
            "exchange",
            "security_type",
            "board_type",
            "listed_date",
            "de_listed_date",
            "is_st",
            "is_new_listing_60d",
        )
        if column in frame.columns
    ]
    stable = frame.loc[:, columns].copy().sort_values(["date", "code"])
    # Convert extension dtypes before filling missing values.  In particular,
    # pandas' nullable BooleanDtype correctly rejects the string sentinel "".
    # The string representation keeps the hash independent of dataframe dtype
    # while preserving unknown PIT status as an explicit empty field.
    stable_text = stable.astype("string").fillna("")
    encoded = stable_text.to_csv(index=False).encode("utf-8")
    return {
        "version": UNIVERSE_VERSION,
        "fingerprint": hashlib.sha256(encoded).hexdigest(),
        "code_count": int(frame["code"].nunique()),
        "source": (
            "accepted company Doris L1 instruments + daily ST status; "
            "no L2 availability prerequisite"
        ),
    }


def _day_fingerprint(
    *,
    date: str,
    phase: str,
    expected_codes: Sequence[str],
    universe_identity: Mapping[str, object],
    engine: FormalFactorEngine,
    formal_columns: Sequence[str],
    train_artifact_mode: str = "full",
    pair_scoring_mode: str = "store",
    derived_bucket_count: int = 0,
    query_data_time_upper_bound: str | None = None,
) -> dict[str, object]:
    bucket_count = int(derived_bucket_count)
    if bucket_count < 0:
        raise ValueError("derived_bucket_count must be non-negative")
    artifact_schema = {
        "full": PAIR_CANDIDATE_SCHEMA_VERSION,
        "shadow": (
            f"{PAIR_CANDIDATE_SCHEMA_VERSION}+"
            f"{CALIBRATION_SUFFICIENT_SCHEMA_VERSION}"
        ),
        "sufficient": CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
    }[str(train_artifact_mode)]
    approval_status = (
        "safe_default_full"
        if train_artifact_mode == "full"
        else "explicit_nondefault_pending_default_approval"
    )
    planner = getattr(engine, "pair_execution_plan", None)
    execution = (
        planner(
            phase=_engine_phase(phase),
            train_artifact_mode=train_artifact_mode,
            pair_scoring_mode=pair_scoring_mode,
        )
        if callable(planner)
        else plan_pair_execution(
            phase=_engine_phase(phase),
            train_artifact_mode=train_artifact_mode,
            pair_scoring_mode=pair_scoring_mode,
            has_active_pair_specs=False,
        )
    ).require_valid()
    sink_contract = {
        "version": PAIR_SINK_CONTRACT_VERSION,
        **asdict(execution),
    }
    artifact_config_hash = hashlib.sha256(
        json.dumps(
            {
                "mode": train_artifact_mode,
                "schema": artifact_schema,
                "approval_status": approval_status,
                "derived_bucket_count": bucket_count,
                "pair_sink_contract": sink_contract,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    window_spec = getattr(
        engine.config, "window_spec", default_factor_window_spec()
    )
    candidate_gate = getattr(engine.config, "candidate_gate_config", None)
    if candidate_gate is None:
        candidate_gate = CandidateGateConfig(
            pair_horizon_seconds=getattr(
                engine.config, "pair_candidate_window_seconds", 3.0
            ),
            event_horizon=getattr(
                engine.config, "pair_candidate_window_events", None
            ),
            quantity_gate_fraction=getattr(
                engine.config, "quantity_gate_fraction", None
            ),
            limit_price_gate_ticks=getattr(
                engine.config, "limit_price_gate_ticks", None
            ),
            response_lookback_seconds=getattr(
                engine.config, "response_lookback_seconds", 1.0
            ),
        )
    payload = {
        "date": date,
        "phase": phase,
        "expected_codes_hash": _codes_hash(expected_codes),
        "universe_version": universe_identity["version"],
        "universe_fingerprint": universe_identity["fingerprint"],
        "engine_config_hash": engine.config.config_hash,
        "pair_candidate_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
        "candidate_gate_config_hash": candidate_gate.config_hash,
        "frozen_gate_bundle_hash": getattr(
            engine.config, "frozen_gate_bundle_hash", ""
        ),
        "pair_candidate_window_seconds": candidate_gate.pair_horizon_seconds,
        "pair_candidate_window_events": candidate_gate.event_horizon,
        "quantity_gate_fraction": candidate_gate.quantity_gate_fraction,
        "limit_price_gate_ticks": candidate_gate.limit_price_gate_ticks,
        "response_lookback_seconds": candidate_gate.response_lookback_seconds,
        "event_replay_mode": str(
            getattr(engine.config, "event_replay_mode", "legacy")
        ),
        "response_execution_mode": str(
            getattr(engine.config, "response_execution_mode", "legacy")
        ),
        "train_artifact_mode": str(train_artifact_mode),
        "train_artifact_schema": artifact_schema,
        "train_artifact_approval_status": approval_status,
        "train_artifact_config_hash": artifact_config_hash,
        "pair_scoring_mode": str(pair_scoring_mode),
        "l2_data_time_upper_bound": query_data_time_upper_bound
        or f"{date} {window_spec.evidence_end_exclusive.isoformat()}",
        "l2_table_parallelism": FORMAL_L2_TABLE_PARALLELISM,
        "derived_bucket_count": bucket_count,
        "pair_sink_contract": sink_contract,
        "registry_hash": engine.catalog.registry_hash,
        "rendered_catalog_hash": getattr(
            engine.catalog, "rendered_catalog_hash", engine.catalog.registry_hash
        ),
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
        "scorer_registry_hash": engine.scorer_registry.registry_hash,
        "historical_baseline_kinds": list(
            _engine_historical_baseline_kinds(engine)
        ),
        "formal_columns_hash": hashlib.sha256(
            "\n".join(formal_columns).encode("utf-8")
        ).hexdigest(),
    }
    for option, default in (("stock_scoring_mode", "reference"), ("order_audit_storage", "full")):
        value = getattr(engine.config, option, default)
        if value != default:
            payload[option] = value
    if "sse_adapter_clock" in universe_identity:
        payload["sse_adapter_clock"] = universe_identity["sse_adapter_clock"]
    if "sse_phase_exclusion" in universe_identity:
        payload["sse_phase_exclusion"] = universe_identity["sse_phase_exclusion"]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return {**payload, "fingerprint": hashlib.sha256(encoded).hexdigest()}


def _validate_l2_query_audit(
    *,
    day: str,
    query_records: Sequence[object],
    expected_codes: Sequence[str],
    available_codes: Sequence[str],
    no_evidence_codes: Sequence[str],
    table_rows: Mapping[str, int],
    table_codes: Mapping[str, set[str]],
    query_data_time_upper_bound: str | None = None,
    query_data_time_intervals_by_table: Mapping[
        str, Sequence[object]
    ] | None = None,
) -> dict[str, object]:
    """Prove one successful whole-day read per L2 table before any success write."""

    expected = list(expected_codes)
    available = list(available_codes)
    no_evidence = list(no_evidence_codes)
    if (
        sorted(available + no_evidence) != expected
        or set(available).intersection(no_evidence)
    ):
        raise ValueError(f"incomplete formal L2 code accounting for {day}")

    records_by_table: dict[str, list[object]] = {
        table: [] for table in L2_TABLES
    }
    for record in query_records:
        if str(getattr(record, "date", "")) != day:
            raise ValueError(f"L2 query telemetry date mismatch for {day}")
        table = str(getattr(record, "table", ""))
        if table not in records_by_table:
            raise ValueError(f"unexpected L2 query telemetry table for {day}: {table}")
        records_by_table[table].append(record)

    queries_per_table = {
        table: sum(int(getattr(record, "query_count", 1)) for record in records_by_table[table])
        for table in L2_TABLES
    }
    if any(len(records_by_table[table]) != 1 for table in L2_TABLES):
        raise ValueError(
            f"formal L2 requires one aggregate query receipt per table for {day}: "
            f"{queries_per_table}"
        )

    complete_table_rows = {
        table: int(table_rows.get(table, 0)) for table in L2_TABLES
    }
    for table, records in records_by_table.items():
        record = records[0]
        if int(getattr(record, "rows", -1)) != complete_table_rows[table]:
            raise ValueError(f"L2 row telemetry mismatch for {day} {table}")
        if int(getattr(record, "code_count", -1)) != len(table_codes[table]):
            raise ValueError(f"L2 code telemetry mismatch for {day} {table}")
        if query_data_time_intervals_by_table is not None:
            expected_intervals = tuple(
                query_data_time_intervals_by_table.get(table, ())
            )
            if getattr(record, "data_time_upper_bound", None) is not None:
                raise ValueError(
                    f"L2 interval query retained a legacy upper bound for "
                    f"{day} {table}"
                )
            if tuple(
                getattr(record, "data_time_intervals", ())
            ) != expected_intervals:
                raise ValueError(
                    f"L2 data_time intervals mismatch for {day} {table}"
                )
        else:
            expected_upper_bound = (
                query_data_time_upper_bound
                or f"{day} {FORMAL_L2_DATA_TIME_CUTOFF}"
            )
            if (
                getattr(record, "data_time_upper_bound", None)
                != expected_upper_bound
            ):
                raise ValueError(
                    f"L2 data_time upper bound mismatch for {day} {table}"
                )
        if (
            int(getattr(record, "table_parallelism", 0))
            not in (1, FORMAL_L2_TABLE_PARALLELISM)
        ):
            raise ValueError(
                f"L2 table parallelism mismatch for {day} {table}"
            )

    interval_payload = (
        {
            table: [
                {
                    "start_inclusive": getattr(
                        interval, "start_inclusive", None
                    ),
                    "end_exclusive": str(
                        getattr(interval, "end_exclusive")
                    ),
                }
                for interval in query_data_time_intervals_by_table.get(
                    table, ()
                )
            ]
            for table in L2_TABLES
        }
        if query_data_time_intervals_by_table is not None
        else {}
    )
    return {
        "table_rows": complete_table_rows,
        "l2_queries_per_table": queries_per_table,
        "l2_query_count": sum(queries_per_table.values()),
        "l2_data_time_upper_bound": query_data_time_upper_bound
        or f"{day} {FORMAL_L2_DATA_TIME_CUTOFF}",
        "l2_data_time_intervals": interval_payload,
        "l2_data_time_interval_fingerprints": {
            table: str(
                getattr(
                    records_by_table[table][0],
                    "data_time_intervals_fingerprint",
                    "",
                )
            )
            for table in L2_TABLES
        },
        "l2_query_pushdown_fallback": {
            table: bool(
                getattr(
                    records_by_table[table][0],
                    "query_pushdown_fallback",
                    False,
                )
            )
            for table in L2_TABLES
        },
        "l2_query_read_rows": {
            table: int(
                getattr(records_by_table[table][0], "read_rows", 0)
            )
            for table in L2_TABLES
        },
        "l2_query_retained_rows": {
            table: int(
                getattr(records_by_table[table][0], "retained_rows", 0)
            )
            for table in L2_TABLES
        },
        "l2_query_discarded_rows": {
            table: int(
                getattr(records_by_table[table][0], "discarded_rows", 0)
            )
            for table in L2_TABLES
        },
        "l2_table_parallelism": max(int(getattr(record, "table_parallelism", 0)) for record in query_records),
        "l2_replay_count": 0,
    }


def _availability_frame(day: str, codes: Sequence[str]) -> pd.DataFrame:
    values = list(codes)
    return pd.DataFrame(
        {
            "code": pd.Series(values, dtype="string"),
            "date": pd.Series([day] * len(values), dtype="string"),
            "provider": pd.Series([L2_PROVIDER] * len(values), dtype="string"),
            "schema_version": pd.Series(
                [FORMAL_L2_AVAILABILITY_SCHEMA_VERSION] * len(values),
                dtype="string",
            ),
        }
    )


def _codes_hash(codes: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(codes).encode("utf-8")).hexdigest()


from ..artifact_io import sha256 as _sha256_file


def _completed_day_matches(
    shard, telemetry_path, availability_path, availability_manifest_path, *, fingerprint,
    expected_codes, formal_columns, object_publication=None,
):
    from ..formal_day_buckets import formal_day_bucket_root
    from ..formal_order_audit_retention import release_record, OrderAuditReleasedError
    bucket = formal_day_bucket_root(shard.parents[2], str(fingerprint["date"]),
        window_token=str(fingerprint.get("factor_window_token", "win_0930_1030")))
    released = release_record(bucket) is not None
    matches = _completed_day_matches_impl(shard, telemetry_path, availability_path, availability_manifest_path,
        fingerprint=fingerprint, expected_codes=expected_codes, formal_columns=formal_columns,
        object_publication=object_publication)
    if released and not matches:
        raise OrderAuditReleasedError("订单已释放且保留文件或续跑契约不完整；请在新目录重新计算")
    return matches


def _completed_day_matches_impl(
    shard: Path,
    telemetry_path: Path,
    availability_path: Path,
    availability_manifest_path: Path,
    *,
    fingerprint: Mapping[str, object],
    expected_codes: Sequence[str],
    formal_columns: Sequence[str],
    object_publication=None,
) -> bool:
    from ..formal_order_audit_retention import release_record, released_day_matches, OrderAuditReleasedError
    from ..formal_day_buckets import formal_day_bucket_root
    bucket = formal_day_bucket_root(shard.parents[2], str(fingerprint["date"]),
        window_token=str(fingerprint.get("factor_window_token", "win_0930_1030")))
    released = release_record(bucket) is not None
    from ..formal_accepted_detail_retention import retained_exists
    if not all(
        retained_exists(path)
        for path in (
            shard,
            telemetry_path,
            availability_path,
            availability_manifest_path,
        )
    ):
        if released:
            raise OrderAuditReleasedError("订单已释放且保留的续跑文件缺失；请在新目录重新计算")
        return False
    try:
        telemetry = (_read_json(telemetry_path, restore_content=False) if released else _read_json(telemetry_path))
        availability_manifest = _read_json(availability_manifest_path)
        parquet = pq.ParquetFile(shard)
        keys = pd.read_parquet(shard, columns=["date", "code"])
        availability_parquet = pq.ParquetFile(availability_path)
        availability = pd.read_parquet(availability_path)
        availability_sha256 = _sha256_file(availability_path)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False
    if list(availability.columns) != [
        "code",
        "date",
        "provider",
        "schema_version",
    ]:
        return False
    expected = list(expected_codes)
    actual_available = sorted(availability["code"].astype(str).tolist())
    actual_no_evidence = sorted(set(expected).difference(actual_available))
    released_matches = released and released_day_matches(shard.parents[2], date=str(fingerprint["date"]),
        window_token=str(telemetry["factor_window_token"]))
    if telemetry.get("raw_bank_audit_required") and not released_matches and not day_bucket_committed(
        shard.parents[2], date=str(fingerprint["date"]), codes=expected,
        required_kinds=required_order_audit_kinds(telemetry.get("order_audit_storage", "full")),
        bucket_count=int(telemetry["derived_bucket_count"]),
        window_token=str(telemetry["factor_window_token"]),
        object_publication=object_publication):
        return False
    query_contract = {table: 1 for table in L2_TABLES}
    if released_matches:
        query_contract = telemetry.get("l2_queries_per_table", {})
        if (set(query_contract) != set(L2_TABLES) or
                any(type(count) is not int or count < 1 for count in query_contract.values())):
            raise OrderAuditReleasedError("订单释放日缺少完整的逐表分页查询计数")
    query_count = sum(query_contract.values())
    artifact_contract_ok = True
    if telemetry.get("artifact_commit_schema") == COMMIT_SCHEMA_VERSION:
        artifact_contract_ok = _durable_artifacts_committed(
            shard.parents[2],
            phase=str(telemetry.get("phase", "")),
            codes=expected,
            day=str(fingerprint["date"]),
            train_artifact_mode=str(
                fingerprint.get("train_artifact_mode", "full")
            ),
            derived_bucket_count=int(
                fingerprint.get("derived_bucket_count", 0)
            ),
            window_token=str(
                fingerprint.get("factor_window_token", "win_0930_1030")
            ),
            historical_baseline_kinds=tuple(
                fingerprint.get("historical_baseline_kinds", ())
            ),
            object_publication=object_publication,
        )
    matches = (
        telemetry.get("schema_version") == FORMAL_PANEL_RUNNER_SCHEMA_VERSION
        and telemetry.get("status") == "success"
        and telemetry.get("fingerprint") == fingerprint.get("fingerprint")
        and telemetry.get("formal_columns") == list(formal_columns)
        and telemetry.get("expected_codes") == expected
        and telemetry.get("output_rows") == len(expected)
        and telemetry.get("available_codes") == actual_available
        and telemetry.get("available_codes_hash") == _codes_hash(actual_available)
        and telemetry.get("no_evidence_codes") == actual_no_evidence
        and telemetry.get("no_evidence_codes_hash")
        == _codes_hash(actual_no_evidence)
        and telemetry.get("provider") == L2_PROVIDER
        and telemetry.get("database") == "l2"
        and telemetry.get("source_gateway") == L2_SOURCE_GATEWAY
        and telemetry.get("l2_query_status") == "success"
        and telemetry.get("l2_queries_per_table") == query_contract
        and telemetry.get("l2_query_count") == query_count
        and telemetry.get("l2_replay_count") == 0
        and artifact_contract_ok
        and telemetry.get("table_rows")
        == availability_manifest.get("table_rows")
        and telemetry.get("availability_schema_version")
        == FORMAL_L2_AVAILABILITY_SCHEMA_VERSION
        and telemetry.get("availability_parquet_sha256")
        == availability_sha256
        and parquet.metadata.num_rows == len(expected)
        and all(column in parquet.schema_arrow.names for column in formal_columns)
        and keys["date"].astype(str).eq(str(fingerprint["date"])).all()
        and sorted(keys["code"].astype(str).tolist()) == expected
        and not keys.duplicated(["date", "code"]).any()
        and availability_manifest.get("schema_version")
        == FORMAL_L2_AVAILABILITY_SCHEMA_VERSION
        and availability_manifest.get("status") == "success"
        and availability_manifest.get("provider") == L2_PROVIDER
        and availability_manifest.get("database") == "l2"
        and availability_manifest.get("source_gateway") == L2_SOURCE_GATEWAY
        and availability_manifest.get("date") == fingerprint.get("date")
        and availability_manifest.get("code_scope")
        == "explicit formal L1 eligible universe"
        and availability_manifest.get("candidate_code_count") == len(expected)
        and availability_manifest.get("candidate_codes_hash")
        == _codes_hash(expected)
        and availability_manifest.get("available_code_count")
        == len(actual_available)
        and availability_manifest.get("available_codes_hash")
        == _codes_hash(actual_available)
        and availability_manifest.get("no_evidence_code_count")
        == len(actual_no_evidence)
        and availability_manifest.get("no_evidence_codes_hash")
        == _codes_hash(actual_no_evidence)
        and availability_manifest.get("l2_queries_per_table") == query_contract
        and availability_manifest.get("l2_query_count") == query_count
        and availability_manifest.get("l2_replay_count") == 0
        and availability_manifest.get("parquet_sha256")
        == availability_sha256
        and availability_parquet.schema_arrow.names
        == ["code", "date", "provider", "schema_version"]
        and availability_parquet.metadata.num_rows == len(actual_available)
        and not availability.duplicated(["date", "code"]).any()
        and set(actual_available).issubset(expected)
        and availability["date"].astype(str).eq(str(fingerprint["date"])).all()
        and availability["provider"].astype(str).eq(L2_PROVIDER).all()
        and availability["schema_version"]
        .astype(str)
        .eq(FORMAL_L2_AVAILABILITY_SCHEMA_VERSION)
        .all()
    )
    if released and not matches:
        raise OrderAuditReleasedError("订单已释放且续跑契约不符；请在新运行目录重新计算")
    return matches


def _durable_artifacts_committed(
    output_root: Path,
    *,
    phase: str,
    codes: Sequence[str],
    day: str,
    train_artifact_mode: str = "full",
    derived_bucket_count: int = DEFAULT_DERIVED_BUCKET_COUNT,
    window_token: str = "win_0930_1030",
    historical_baseline_kinds: Sequence[str] = (),
    object_publication=None,
) -> bool:
    try:
        durable = persisted_artifacts(_engine_phase(phase))
        execution = plan_pair_execution(
            phase=_engine_phase(phase),
            train_artifact_mode=train_artifact_mode,
            pair_scoring_mode="store",
            has_active_pair_specs=False,
        ).require_valid()
        required_bucket_kinds: list[str] = []
        if Artifact.PAIRS in durable and execution.create_calibration_sink:
            required_bucket_kinds.extend(
                (CALIBRATION_KIND, GATE_CALIBRATION_KIND)
            )
        if _engine_phase(phase) == "train":
            required_bucket_kinds.extend(
                HIST_OBSERVATION_FRAME_TO_KIND[kind]
                for kind in historical_baseline_kinds
            )
        bucket_layout = bool(required_bucket_kinds) and day_bucket_committed(
            output_root,
            date=day,
            codes=codes,
            required_kinds=required_bucket_kinds,
            bucket_count=derived_bucket_count,
            window_token=window_token,
            object_publication=object_publication,
        )
        for code in codes:
            if (
                Artifact.PAIRS in durable
                and execution.persist_full_pairs
            ):
                pair_root = formal_pair_candidate_root(
                    output_root,
                    code,
                    day,
                    window_token=window_token,
                )
                pair_manifest = _read_json(pair_root / "manifest.json")
                if pair_manifest.get("commit_schema_version") != COMMIT_SCHEMA_VERSION:
                    return False
                store = read_pair_candidate_store(pair_root)
                try:
                    if store.date != day or store.code != code:
                        return False
                finally:
                    store.close(remove_owned_staging=False)
            if (
                Artifact.PAIRS in durable
                and execution.create_calibration_sink
                and not bucket_layout
            ):
                calibration_root = formal_calibration_pair_sufficient_root(
                    output_root,
                    code,
                    day,
                    window_token=window_token,
                )
                calibration_manifest = _read_json(
                    calibration_root / "manifest.json"
                )
                if (
                    calibration_manifest.get("commit_schema_version")
                    != COMMIT_SCHEMA_VERSION
                ):
                    return False
                _, metadata = read_calibration_sufficient(calibration_root)
                if (
                    str(metadata.get("date")) != day
                    or str(metadata.get("code")) != code
                ):
                    return False
    except (FileNotFoundError, KeyError, OSError, TypeError, ValueError):
        return False
    return True


def _validate_stock_day_row(
    row: pd.DataFrame,
    *,
    expected_code: str,
    expected_date: str,
    formal_columns: Sequence[str],
) -> None:
    required = {"date", "code", *formal_columns}
    missing = sorted(required.difference(row.columns))
    if missing:
        raise ValueError(f"formal column contract missing columns: {missing[:10]}")
    if len(row) != 1:
        raise ValueError("formal stock-day consumer must return exactly one row")
    actual = row.iloc[0]
    if str(actual["code"]) != expected_code or str(actual["date"]) != expected_date:
        raise ValueError(
            "formal stock-day identity mismatch: "
            f"expected={expected_code}/{expected_date} "
            f"actual={actual['code']}/{actual['date']}"
        )
    observed_formal = [column for column in row.columns if column in formal_columns]
    if observed_formal != list(formal_columns):
        raise ValueError("formal column contract order differs from YAML engine order")


def _validate_day_panel(
    panel: pd.DataFrame,
    *,
    expected_codes: Sequence[str],
    expected_date: str,
    formal_columns: Sequence[str],
) -> None:
    if panel.duplicated(["date", "code"]).any():
        raise ValueError(f"duplicate formal panel keys for {expected_date}")
    if not panel["date"].astype(str).eq(expected_date).all():
        raise ValueError(f"formal panel date mismatch for {expected_date}")
    actual_codes = panel["code"].astype(str).tolist()
    assert_formal_codes(actual_codes, label=f"post-extraction panel {expected_date}",
                        allow_sse=any(str(code).startswith("6") for code in expected_codes))
    if actual_codes != list(expected_codes):
        raise ValueError(
            f"formal panel code set mismatch for {expected_date}: "
            f"expected={len(expected_codes)} actual={len(actual_codes)}"
        )
    missing = sorted(set(formal_columns).difference(panel.columns))
    if missing:
        raise ValueError(f"formal column contract missing columns: {missing[:10]}")


_PAIR_REDUCTION_SCALAR_FIELDS = (
    "accepted_batch_count",
    "accepted_pair_rows",
    "arrow_to_pandas_count",
    "pandas_dataframe_build_count",
    "pandas_dataframe_copy_count",
    "pandas_dataframe_copy_estimated_bytes",
    "response_dataframe_build_count",
    "response_dataframe_copy_count",
    "response_dataframe_copy_bytes",
    "response_candidate_dict_count",
    "response_candidate_list_count",
    "response_bounded_output_dataframe_build_count",
    "base_projection_seconds",
    "retained_bytes",
    "market_impact_index_retained_bytes",
    "pair_stock_context_retained_bytes",
    "response_stock_context_retained_bytes",
    "market_impacts_dataframe_retained_bytes",
    "pair_response_simultaneous_retained_bytes",
)


def _accumulate_pair_reduction_telemetry(
    payload: object,
    *,
    scalars: Counter[str],
    signatures: dict[str, Counter[str]],
    transforms: dict[str, dict[str, object]],
) -> None:
    if not isinstance(payload, Mapping):
        return
    for name in _PAIR_REDUCTION_SCALAR_FIELDS:
        value = payload.get(name, 0)
        if isinstance(value, (int, float)):
            scalars[name] += value
    raw_signatures = payload.get("signatures", {})
    if isinstance(raw_signatures, Mapping):
        for signature, metrics in raw_signatures.items():
            if not isinstance(metrics, Mapping):
                continue
            target = signatures[str(signature)]
            for name in (
                "derive_seconds",
                "score_seconds",
                "local_best_seconds",
                "group_seconds",
                "burst_seconds",
                "transform_seconds",
                "response_seconds",
                "retained_bytes",
            ):
                value = metrics.get(name, 0)
                if isinstance(value, (int, float)):
                    target[name] += value
    raw_transforms = payload.get("transforms", {})
    if not isinstance(raw_transforms, Mapping):
        return
    for identity, metrics in raw_transforms.items():
        if not isinstance(metrics, Mapping):
            continue
        key = str(identity)
        base_logic = str(metrics.get("base_logic", ""))
        response = bool(metrics.get("response", False))
        target = transforms.setdefault(
            key,
            {
                "base_logic": base_logic,
                "response": response,
                "calls": 0,
                "edges": 0,
                "seconds": 0.0,
                "errors": 0,
            },
        )
        if (
            str(target["base_logic"]) != base_logic
            or bool(target["response"]) != response
        ):
            raise ValueError(
                f"pair reduction transform identity collision: {key}"
            )
        for name in ("calls", "edges", "errors"):
            value = metrics.get(name, 0)
            if isinstance(value, (int, float)):
                target[name] = int(target[name]) + int(value)
        value = metrics.get("seconds", 0.0)
        if isinstance(value, (int, float)):
            target["seconds"] = float(target["seconds"]) + float(value)


def _pair_reduction_telemetry_payload(
    scalars: Mapping[str, int | float],
    signatures: Mapping[str, Mapping[str, int | float]],
    transforms: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    scalar_payload = {
        name: (
            float(scalars.get(name, 0.0))
            if name.endswith("_seconds")
            else int(scalars.get(name, 0))
        )
        for name in _PAIR_REDUCTION_SCALAR_FIELDS
    }
    return {
        **scalar_payload,
        "signatures": {
            str(signature): {
                name: (int(value) if name == "retained_bytes" else float(value))
                for name, value in sorted(metrics.items())
            }
            for signature, metrics in sorted(signatures.items())
        },
        "transforms": {
            str(identity): {
                "base_logic": str(metrics.get("base_logic", "")),
                "response": bool(metrics.get("response", False)),
                "calls": int(metrics.get("calls", 0)),
                "edges": int(metrics.get("edges", 0)),
                "seconds": float(metrics.get("seconds", 0.0)),
                "errors": int(metrics.get("errors", 0)),
            }
            for identity, metrics in sorted(transforms.items())
        },
    }


def _timing_distribution(values: Sequence[float]) -> dict[str, float]:
    if not values:
        return {
            "count": 0,
            "sum": 0.0,
            "mean": 0.0,
            "p50": 0.0,
            "p90": 0.0,
            "p95": 0.0,
            "max": 0.0,
        }
    series = pd.Series(values, dtype=float)
    return {
        "count": int(len(series)),
        "sum": float(series.sum()),
        "mean": float(series.mean()),
        "p50": float(series.quantile(0.50)),
        "p90": float(series.quantile(0.90)),
        "p95": float(series.quantile(0.95)),
        "max": float(series.max()),
    }


def _timing_distribution_with_top_stocks(
    values: Sequence[float],
    stock_rows: Sequence[Mapping[str, object]],
    *,
    phase: str,
) -> dict[str, object]:
    result: dict[str, object] = dict(_timing_distribution(values))
    ranked = sorted(
        (
            {
                "code": str(row["code"]),
                "seconds": float(row[phase]),
            }
            for row in stock_rows
            if phase in row
        ),
        key=lambda row: (-float(row["seconds"]), str(row["code"])),
    )
    result["top_slow_stocks"] = ranked[:20]
    return result




def _query_cutoff_text(value: wall_time | str) -> str:
    if isinstance(value, wall_time):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = wall_time.fromisoformat(value.strip())
        except ValueError as exc:
            raise ValueError(
                f"query_data_time_upper_bound must be an ISO wall time: {value!r}"
            ) from exc
    else:
        raise TypeError(
            "query_data_time_upper_bound must be datetime.time or an ISO wall time"
        )
    if parsed.tzinfo is not None:
        raise ValueError(
            "query_data_time_upper_bound must be timezone-naive Shanghai wall time"
        )
    return parsed.isoformat()


def _dated_query_intervals(
    day: str,
    intervals_by_table: Mapping[
        str, Sequence[tuple[str | None, str]]
    ],
) -> Mapping[str, tuple[object, ...]]:
    from snapshot.io import DataTimeInterval

    return {
        str(table): tuple(
            DataTimeInterval(
                None if start is None else f"{day} {start}",
                f"{day} {end}",
            )
            for start, end in intervals
        )
        for table, intervals in intervals_by_table.items()
    }


def _query_intervals_payload(
    day: str,
    intervals_by_table: Mapping[
        str, Sequence[tuple[str | None, str]]
    ],
) -> dict[str, list[dict[str, str | None]]]:
    return {
        str(table): [
            {
                "start_inclusive": (
                    None if start is None else f"{day} {start}"
                ),
                "end_exclusive": f"{day} {end}",
            }
            for start, end in intervals
        ]
        for table, intervals in intervals_by_table.items()
    }


def _complete_day_publication(publish_buckets, publish_outputs, *, concurrent):
    if not concurrent:
        return publish_buckets(), publish_outputs()
    # 两个协调任务和至多 workers-2 个桶任务共同受原发布预算约束。
    with ThreadPoolExecutor(max_workers=2) as executor:
        buckets = executor.submit(publish_buckets)
        outputs = executor.submit(publish_outputs)
        return buckets.result(), outputs.result()


def _atomic_write_parquet(frame: pd.DataFrame, path: Path, *, object_publication=None, staging_root=None):
    from ..artifact_io import publication_staging
    digest = None
    with publication_staging(path, object_publication=object_publication, staging_root=staging_root) as local:
        local.parent.mkdir(parents=True, exist_ok=True)
        temporary = local.with_name(f"{local.name}.tmp")
        frame.to_parquet(temporary, index=False)
        os.replace(temporary, local)
        if object_publication is not None:
            digest = _sha256_file(local)
    return digest


def _atomic_write_json(payload: Mapping[str, object], path: Path, *, object_publication=None, staging_root=None) -> str:
    from ..artifact_io import publication_staging
    from ..formal_day_manifest_codec import pack_day_manifest
    payload = pack_day_manifest(payload)
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if path.suffix == ".gz":
        data = gzip.compress(data, compresslevel=1, mtime=0)
    digest = hashlib.sha256(data).hexdigest()
    with publication_staging(path, object_publication=object_publication, staging_root=staging_root) as local:
        local.parent.mkdir(parents=True, exist_ok=True)
        temporary = local.with_name(f"{local.name}.tmp")
        temporary.write_bytes(data)
        os.replace(temporary, local)
    return digest


def _read_json(path: Path, *, restore_content=True) -> dict[str, object]:
    from ..formal_accepted_detail_retention import summary_payload
    payload = summary_payload(path)
    if payload is None:payload = path.read_bytes()
    from ..formal_day_manifest_codec import restore_day_manifest
    value = json.loads(gzip.decompress(payload) if path.suffix == ".gz" else payload)
    if restore_content:
        value = restore_day_manifest(value, in_place=True)
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


@dataclass
class _PanelExecution:
    """单窗口面板的准备、调度和逐日验收发布。"""
    spec: FormalPanelSpec

    def run(self):
        try:
            result = self._prepare_execution()
            if result is not None:
                return result
            result = self._prepare_dates()
            if result is not None:
                return result
            result = self._prepare_universe()
            if result is not None:
                return result
            result = self._run_scheduler()
            if result is not None:
                return result
            result = self._publish_days()
            if result is not None:
                return result
            return self._assemble_result()
        finally:
            # 回调只在本次执行内使用，及时解除状态与闭包的相互引用。
            self.__dict__.clear()

    def _prepare_execution(self):
        self.cfg = self.spec.cfg
        self.start = self.spec.scope.start
        self.end = self.spec.scope.end
        self.workers = self.spec.resources.workers
        self.compute_workers = self.spec.resources.compute_workers
        self.compute_queue_depth = self.spec.resources.compute_queue_depth
        self.parser_threads_per_stream = self.spec.resources.parser_threads_per_stream
        self.materialized_day_limit = self.spec.resources.materialized_day_limit
        self.worker_internal_threads = self.spec.resources.worker_internal_threads
        self.resume = self.spec.resume
        self.phase = self.spec.scope.phase
        self.output_root = self.spec.output_root
        self.dates = self.spec.scope.dates
        self.excluded_dates = self.spec.scope.excluded_dates
        self.codes = self.spec.scope.codes
        self.universe_loader = self.spec.dependencies.universe_loader
        self.date_loader = self.spec.dependencies.date_loader
        self.scheduler_factory = self.spec.dependencies.scheduler_factory
        self.settings_factory = self.spec.dependencies.settings_factory
        self.engine = self.spec.engine
        self.extra_consumers = self.spec.extra_consumers
        self.emit_stock_day_progress = self.spec.execution.emit_stock_day_progress
        self.train_artifact_mode = self.spec.execution.train_artifact_mode
        self.pair_scoring_mode = self.spec.execution.pair_scoring_mode
        self.event_replay_mode = self.spec.execution.event_replay_mode
        self.response_execution_mode = self.spec.execution.response_execution_mode
        self.stock_scoring_mode = self.spec.execution.stock_scoring_mode
        self.share_depth_replay = self.spec.execution.share_depth_replay
        self.order_audit_storage = self.spec.execution.order_audit_storage
        self.capture_exactness_evidence = self.spec.execution.capture_exactness_evidence
        self.derived_scratch_root = self.spec.execution.derived_scratch_root
        self.derived_bucket_count = self.spec.execution.derived_bucket_count
        self.query_data_time_upper_bound = self.spec.query_data_time_upper_bound
        self.research_queries = self.spec.execution.research_queries
        self.sse_clock_profiles_by_date = self.spec.sse_clock_profiles_by_date
        self.profile_code = self.spec.execution.profile_code
        self.profile_date = self.spec.execution.profile_date
        self.profile_output = self.spec.execution.profile_output
        self.candidate_gate_config = self.spec.candidate_gate_config
        self.frozen_gate_bundle_hash = self.spec.frozen_gate_bundle_hash
        self.frozen_calibration_replay_through_date = self.spec.frozen_calibration_replay_through_date
        self.require_quote_tick_daily_validation = self.spec.execution.require_quote_tick_daily_validation
        self.quote_tick_validation_loader = self.spec.dependencies.quote_tick_validation_loader

        self.preflight_started = time.perf_counter()
        self.sse_profiles = dict(self.sse_clock_profiles_by_date or {})
        self.include_sse = bool(self.sse_profiles)
        self.research_queries = bool(self.research_queries or self.include_sse)
        self.start_day, self.end_day = resolve_phase_bounds(self.start, self.end, self.phase)
        self.worker_count = int(self.workers)
        if self.worker_count <= 0:
            raise ValueError("workers must be positive")
        self.root = Path(self.output_root or DEFAULT_OUTPUT_ROOT).expanduser().resolve()
        self.durable = persisted_artifacts(_engine_phase(self.phase))
        self.artifact_mode = str(self.train_artifact_mode).strip().lower()
        if self.artifact_mode not in TRAIN_ARTIFACT_MODES:
            raise ValueError(
                "train_artifact_mode must be one of: "
                + ", ".join(TRAIN_ARTIFACT_MODES)
            )
        self.scoring_mode = str(self.pair_scoring_mode).strip().lower()
        if self.scoring_mode not in PAIR_SCORING_MODES:
            raise ValueError(
                "pair_scoring_mode must be one of: " + ", ".join(PAIR_SCORING_MODES)
            )
        self.replay_mode = str(self.event_replay_mode).strip().lower()
        if self.replay_mode not in EVENT_REPLAY_MODES:
            raise ValueError(
                "event_replay_mode must be one of: " + ", ".join(EVENT_REPLAY_MODES)
            )
        self.response_mode = str(self.response_execution_mode).strip().lower()
        if self.response_mode not in RESPONSE_EXECUTION_MODES:
            raise ValueError(
                "response_execution_mode must be one of: "
                + ", ".join(sorted(RESPONSE_EXECUTION_MODES))
            )
        self.runtime_gate = self.candidate_gate_config or CandidateGateConfig()
        if not isinstance(self.runtime_gate, CandidateGateConfig):
            raise TypeError("candidate_gate_config must be a CandidateGateConfig")
        self.current_engine = self.engine or FormalFactorEngine.from_defaults(
            config=EngineConfig(
                output_root=self.root,
                phase=_engine_phase(self.phase),
                train_artifact_mode=self.artifact_mode,
                pair_scoring_mode=self.scoring_mode,
                event_replay_mode=self.replay_mode,
                response_execution_mode=self.response_mode,
                stock_scoring_mode=self.stock_scoring_mode,
                order_audit_storage=self.order_audit_storage,
                capture_exactness_evidence=bool(
                    self.capture_exactness_evidence
                ),
                pair_candidate_window_seconds=self.runtime_gate.pair_horizon_seconds,
                pair_candidate_window_events=self.runtime_gate.event_horizon,
                quantity_gate_fraction=self.runtime_gate.quantity_gate_fraction,
                limit_price_gate_ticks=self.runtime_gate.limit_price_gate_ticks,
                response_lookback_seconds=self.runtime_gate.response_lookback_seconds,
                frozen_gate_bundle_hash=self.frozen_gate_bundle_hash,
                frozen_calibration_replay_through_date=(
                    self.frozen_calibration_replay_through_date
                ),
            )
        )
        if self.engine is not None and self.candidate_gate_config is not None:
            if self.current_engine.config.candidate_gate_config != self.runtime_gate:
                raise ValueError("provided engine candidate gate differs from runner contract")
            if self.current_engine.config.frozen_gate_bundle_hash != str(
                self.frozen_gate_bundle_hash
            ).strip().lower():
                raise ValueError("provided engine frozen gate hash differs from runner contract")
        self.active_candidate_gate = getattr(
            self.current_engine.config,
            "candidate_gate_config",
            self.runtime_gate,
        )
        self.active_frozen_gate_hash = getattr(
            self.current_engine.config,
            "frozen_gate_bundle_hash",
            str(self.frozen_gate_bundle_hash).strip().lower(),
        )
        self.active_frozen_calibration_replay_through_date = getattr(
            self.current_engine.config,
            "frozen_calibration_replay_through_date",
            str(self.frozen_calibration_replay_through_date).strip(),
        )
        self.window_spec = getattr(
            self.current_engine.config, "window_spec", default_factor_window_spec()
        )
        self.consumer_name = formal_panel_consumer_name(self.window_spec)
        self.query_cutoff = _query_cutoff_text(
            self.query_data_time_upper_bound or self.window_spec.evidence_end_exclusive
        )
        if self.include_sse and self.query_cutoff > "09:35:00":
            raise ValueError("adapted SSE scoring must exclude data at and after 09:35")
        self.engine_planner = getattr(self.current_engine, "pair_execution_plan", None)
        if callable(self.engine_planner):
            self.preflight_pair_execution = self.engine_planner(
                phase=_engine_phase(self.phase),
                train_artifact_mode=self.artifact_mode,
                pair_scoring_mode=self.scoring_mode,
            )
        else:
            self.preflight_pair_execution = plan_pair_execution(
                phase=_engine_phase(self.phase),
                train_artifact_mode=self.artifact_mode,
                pair_scoring_mode=self.scoring_mode,
                has_active_pair_specs=False,
            )
        self.preflight_pair_execution.require_valid()
        self.bucket_count = int(self.derived_bucket_count)
        if self.bucket_count <= 0:
            raise ValueError("derived_bucket_count must be positive")
        self.configured_scratch = self.derived_scratch_root or os.environ.get(
            "SIRUI_DERIVED_SCRATCH_ROOT"
        )
        if self.configured_scratch is None or not str(self.configured_scratch).strip():
            raise ValueError(
                "derived scratch is required: pass --derived-scratch-root or set "
                "SIRUI_DERIVED_SCRATCH_ROOT"
            )
        self.scratch_root = validate_derived_scratch_root(
            self.configured_scratch,
            output_root=self.root,
        )
        self.derived_run_id = f"formal-{uuid4().hex}"
        self.progress_hot_root = _resolve_progress_hot_root(
            derived_scratch_root=self.scratch_root,
            output_root=self.root,
            run_id=self.derived_run_id,
        )


    def _prepare_dates(self):
        if self.date_loader is None:
            from .reference import load_formal_dates as date_loader
            self.date_loader = date_loader
        if self.universe_loader is None:
            from .reference import load_formal_universe as universe_loader
            self.universe_loader = universe_loader
            if self.include_sse:
                from functools import partial
                self.partial = partial
                self.universe_loader = self.partial(self.universe_loader, exchanges=("XSHE", "XSHG"))
        if self.scheduler_factory is None or self.settings_factory is None:
            from ..paths import ensure_reuse_paths
            self.ensure_reuse_paths = ensure_reuse_paths

            self.ensure_reuse_paths(lowlat_src=self.cfg.lowlat_src, snapshot_src=self.cfg.snapshot_src)
            from snapshot.scheduler import DailyScheduler, SchedulerSettings
            self.DailyScheduler = DailyScheduler
            self.SchedulerSettings = SchedulerSettings

            self.scheduler_factory = self.scheduler_factory or self.DailyScheduler
            self.settings_factory = self.settings_factory or self.SchedulerSettings.from_env

        if self.dates is None:
            self.requested_dates = tuple(
                sorted(
                    dict.fromkeys(
                        str(day)
                        for day in self.date_loader(
                            self.cfg, start_date=self.start_day, end_date=self.end_day
                        )
                    )
                )
            )
        else:
            self.requested_dates = tuple(
                sorted(
                    dict.fromkeys(
                        day
                        for day in (_normalise_date(value) for value in self.dates)
                        if day and self.start_day <= day <= self.end_day
                    )
                )
            )
        self.excluded = {
            day
            for day in (_normalise_date(value) for value in self.excluded_dates)
            if day
        }
        self.requested_dates = tuple(day for day in self.requested_dates if day not in self.excluded)
        if not self.requested_dates:
            raise ValueError("formal panel range contains no accepted L1 trading dates")
        self.day_preflight_seconds = time.perf_counter() - self.preflight_started


    def _prepare_universe(self):
        self.universe_prepare_started = time.perf_counter()
        self.universe = self.universe_loader(self.cfg, self.requested_dates).copy()
        self.required_universe = {"code", "date"}
        self.missing_universe = sorted(self.required_universe.difference(self.universe.columns))
        if self.missing_universe:
            raise ValueError(f"formal universe missing columns: {self.missing_universe}")
        self.universe["date"] = self.universe["date"].map(_normalise_date)
        self.universe["code"] = self.universe["code"].astype(str).str.zfill(6)
        assert_formal_codes(self.universe["code"].unique(), label="Doris L1 formal universe", allow_sse=self.include_sse)
        self.requested_code_filter = (
            set(assert_formal_codes(self.codes, label="requested formal codes", allow_sse=self.include_sse))
            if self.codes is not None
            else None
        )
        if self.requested_code_filter is not None:
            self.universe = self.universe[self.universe["code"].isin(self.requested_code_filter)].copy()
        self.quote_tick_daily_validations = _load_quote_tick_daily_validations(
            self.universe,
            self.requested_dates,
            required=bool(self.require_quote_tick_daily_validation),
            loader=self.quote_tick_validation_loader,
        )

        self.formal_columns = tuple(self.current_engine.formal_columns)
        if not self.formal_columns or len(self.formal_columns) != len(set(self.formal_columns)):
            raise ValueError("formal engine must expose unique YAML-backed formal columns")

        self.sse_phase_statuses = {}
        if self.include_sse:
            self.universe, self.sse_phase_statuses, self.sse_phase_audit = exclude_sse_suspended(self.universe)
        self.contexts: dict[str, dict[str, object]] = {}
        self.processed: list[str] = []
        self.skipped: list[str] = []
        self.failed: list[str] = []
        self.shard_paths: list[Path] = []
        self.manifests: list[dict[str, object]] = []
        for self.day in self.requested_dates:
            self.day_universe = self.universe.loc[self.universe["date"].eq(self.day)].copy()
            self.expected_codes = sorted(self.day_universe["code"].astype(str).unique())
            assert_formal_codes(self.expected_codes, label=f"formal universe {self.day}", allow_sse=self.include_sse)
            if not self.expected_codes:
                raise ValueError(f"formal universe is empty for {self.day}")
            if self.requested_code_filter is not None:
                self.missing_codes = sorted(self.requested_code_filter.difference(self.expected_codes))
                if self.missing_codes:
                    raise ValueError(
                        f"requested pilot/formal codes are not eligible on {self.day}: {self.missing_codes}"
                    )
            self.universe_identity = _universe_identity(self.day_universe)
            if self.include_sse:
                from dataclasses import asdict
                self.asdict = asdict
                self.universe_identity = {**self.universe_identity, "sse_adapter_clock": {
                    str(k): v.identity for k, v in self.sse_profiles.get(self.day, {}).items()},
                    "sse_phase_exclusion": dict(
                        statuses={c: asdict(s) for c,s in self.sse_phase_statuses.get(self.day, {}).items()},
                        excluded=[r for r in self.sse_phase_audit['excluded'] if r['date'] == self.day])}
            self.fingerprint = _day_fingerprint(
                date=self.day,
                phase=self.phase,
                expected_codes=self.expected_codes,
                universe_identity=self.universe_identity,
                engine=self.current_engine,
                formal_columns=self.formal_columns,
                train_artifact_mode=self.artifact_mode,
                pair_scoring_mode=self.scoring_mode,
                derived_bucket_count=self.bucket_count,
                query_data_time_upper_bound=f"{self.day} {self.query_cutoff}",
            )
            self.shard = formal_panel_shard_path(
                self.root, self.day, window_token=self.window_spec.output_token
            )
            self.telemetry = formal_panel_telemetry_path(
                self.root, self.day, window_token=self.window_spec.output_token
            )
            self.availability = formal_l2_availability_path(
                self.root, self.day, window_token=self.window_spec.output_token
            )
            self.availability_manifest = formal_l2_availability_manifest_path(
                self.root, self.day, window_token=self.window_spec.output_token
            )
            if self.resume and _completed_day_matches(
                self.shard,
                self.telemetry,
                self.availability,
                self.availability_manifest,
                fingerprint=self.fingerprint,
                expected_codes=self.expected_codes,
                formal_columns=self.formal_columns,
            ):
                self.skipped.append(self.day)
                self.shard_paths.append(self.shard)
                self.manifests.append(_read_json(self.telemetry))
                continue
            self.contexts[self.day] = {
                "expected_codes": self.expected_codes,
                "universe": self.universe_identity,
                "fingerprint": self.fingerprint,
                "shard": self.shard,
                "telemetry": self.telemetry,
                "availability": self.availability,
                "availability_manifest": self.availability_manifest,
                **(
                    {
                        "quote_tick_daily_validation": (
                            self.quote_tick_daily_validations[self.day]
                        )
                    }
                    if self.day in self.quote_tick_daily_validations
                    else {}
                ),
            }
        self.day_universe_prepare_seconds = (
            time.perf_counter() - self.universe_prepare_started
        )
        self.telemetry_day_count = max(1, len(self.requested_dates))
        self.day_preflight_per_day = self.day_preflight_seconds / self.telemetry_day_count
        self.day_universe_prepare_per_day = (
            self.day_universe_prepare_seconds / self.telemetry_day_count
        )


    def _run_scheduler(self):
        self.scheduler_run = None
        self.query_telemetry: dict[str, list[object]] = defaultdict(list)
        self.query_telemetry_lock = threading.Lock()
        self.finalized_days: set[str] = set()
        if self.contexts:
            from snapshot.query_plan import QueryPlan, append_query_telemetry
            self.QueryPlan = QueryPlan
            self.append_query_telemetry = append_query_telemetry

            self.l2_database = os.environ.get("SIRUI_DB_NAME", "l2").strip()
            if self.l2_database != "l2":
                raise ValueError(
                    "formal panel L2 extraction requires SIRUI_DB_NAME=l2, "
                    f"got {self.l2_database!r}"
                )

            def capture_query_telemetry(row: object) -> None:
                self.append_query_telemetry(row, output_root=self.root)
                with self.query_telemetry_lock:
                    self.query_telemetry[str(getattr(row, "date"))].append(row)
            self.capture_query_telemetry = capture_query_telemetry

            self.plans = [
                (self.QueryPlan.for_research(
                    day, context["expected_codes"], tables=("order", "trade", "cancel"),
                    data_time_upper_bound=f"{day} {self.query_cutoff}",
                    columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
                ) if self.research_queries else self.QueryPlan.create(
                    day,
                    context["expected_codes"],
                    priority_codes=_formal_stream_priority_codes(
                        self.root,
                        day,
                        context["expected_codes"],
                        window_tokens=(self.window_spec.output_token,),
                    ),
                    data_time_upper_bound=(
                        f"{day} {self.query_cutoff}"
                    ),
                    columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
                    table_parallelism=FORMAL_L2_TABLE_PARALLELISM,
                ))
                for day, context in self.contexts.items()
            ]
            self.settings = self.settings_factory(
                extract_workers=self.worker_count,
                compute_workers=self.compute_workers,
                compute_queue_depth=self.compute_queue_depth,
                parser_threads_per_stream=self.parser_threads_per_stream,
                materialized_day_limit=self.materialized_day_limit,
                worker_internal_threads=self.worker_internal_threads,
            )
            self.scheduler = self.scheduler_factory(
                self.settings,
                telemetry_sink=self.capture_query_telemetry,
            )
            self.scheduler.register(
                self.consumer_name,
                FormalPanelConsumer(
                    cfg=self.cfg,
                    replay_options=getattr(self.current_engine.config, 'replay_options', DEFAULT_REPLAY_OPTIONS),
                    sse_clock_profiles_by_date=self.sse_profiles,
                    sse_phase_statuses_by_date=self.sse_phase_statuses,
                    output_root=self.root,
                    phase=self.phase,
                    emit_progress=bool(self.emit_stock_day_progress),
                    train_artifact_mode=self.artifact_mode,
                    pair_scoring_mode=self.scoring_mode,
                    event_replay_mode=self.replay_mode,
                    response_execution_mode=self.response_mode,
                    stock_scoring_mode=self.stock_scoring_mode,
                    share_depth_replay=self.share_depth_replay,
                    order_audit_storage=self.order_audit_storage,
                    capture_exactness_evidence=bool(
                        self.capture_exactness_evidence
                    ),
                    derived_scratch_root=self.scratch_root,
                    derived_run_id=self.derived_run_id,
                    profile_code=self.profile_code,
                    profile_date=self.profile_date,
                    profile_output=(
                        Path(self.profile_output) if self.profile_output is not None else None
                    ),
                    window_spec=self.window_spec,
                    candidate_gate_config=self.active_candidate_gate,
                    frozen_gate_bundle_hash=self.active_frozen_gate_hash,
                    frozen_calibration_replay_through_date=(
                        self.active_frozen_calibration_replay_through_date
                    ),
                ),
            )
            for self.name, self.consumer in self.extra_consumers:
                self.scheduler.register(
                    self.name,
                    self.consumer,
                    depends_on_success_of=(self.consumer_name,),
                )
            self.scheduler_manifest = (
                formal_panel_root(self.root, window_token=self.window_spec.output_token)
                / "scheduler"
                / f"scheduler_{min(self.contexts)}_{max(self.contexts)}.jsonl"
            )

            def finalize_completed_day(date_record, day_tasks) -> None:
                day = str(date_record.date)
                context = self.contexts[day]
                callback_started = time.perf_counter()
                manifest = _finalize_formal_day(
                    root=self.root,
                    phase=self.phase,
                    durable=self.durable,
                    current_engine=self.current_engine,
                    preflight_pair_execution=self.preflight_pair_execution,
                    formal_columns=self.formal_columns,
                    context=context,
                    date_record=date_record,
                    day_tasks=day_tasks,
                    query_records=self.query_telemetry.get(day, ()),
                    scheduler_settings=self.settings,
                    day_preflight_seconds=self.day_preflight_per_day,
                    day_universe_prepare_seconds=self.day_universe_prepare_per_day,
                    derived_scratch_root=self.scratch_root,
                    derived_bucket_count=self.bucket_count,
                    derived_run_id=self.derived_run_id,
                    consumer_name=self.consumer_name,
                    window_spec=self.window_spec,
                    query_data_time_upper_bound=f"{day} {self.query_cutoff}",
                )
                callback_elapsed = time.perf_counter() - callback_started
                manifest["timing_seconds"]["day_callback"] = float(
                    callback_elapsed
                )
                manifest["timing_seconds"]["day_commit"] = float(
                    callback_elapsed
                )
                _atomic_write_json(manifest, context["telemetry"])
                self.processed.append(day)
                self.shard_paths.append(context["shard"])
                self.manifests.append(manifest)
                self.finalized_days.add(day)
            self.finalize_completed_day = finalize_completed_day

            self.scheduler_run = _run_scheduler(
                self.scheduler,
                self.plans,
                manifest_path=self.scheduler_manifest,
                progress_hot_root=self.progress_hot_root,
                on_day_complete=self.finalize_completed_day,
            )


    def _publish_days(self):
        self.task_records = (
            {
                (task.date, task.code): task
                for task in self.scheduler_run.tasks
                if task.consumer == self.consumer_name
            }
            if self.scheduler_run is not None
            else {}
        )
        self.date_records = (
            {record.date: record for record in self.scheduler_run.dates}
            if self.scheduler_run is not None
            else {}
        )
        for self.day, self.context in self.contexts.items():
            if self.day in self.finalized_days:
                continue
            self.day_result_validation_started = time.perf_counter()
            self.date_record = self.date_records.get(self.day)
            if self.date_record is None or self.date_record.status == "failed":
                self.failed.append(self.day)
                continue
            self.rows: list[pd.DataFrame] = []
            self.stock_seconds: list[float] = []
            self.stock_phase_values: dict[str, list[float]] = {
                phase: [] for phase in _STOCK_DAY_PHASE_FIELDS
            }
            self.stock_phase_rows: list[dict[str, object]] = []
            self.scheduler_phase_values: dict[str, list[float]] = {
                phase: [] for phase in _SCHEDULER_PHASE_FIELDS
            }
            self.scheduler_phase_rows: list[dict[str, object]] = []
            self.cache_counts: Counter[str] = Counter()
            self.cache_retained_bytes: Counter[str] = Counter()
            self.cache_retained_rows: list[dict[str, object]] = []
            self.pair_reduction_counts: Counter[str] = Counter()
            self.pair_reduction_scalars: Counter[str] = Counter()
            self.pair_reduction_signatures: dict[str, Counter[str]] = defaultdict(Counter)
            self.pair_reduction_transforms: dict[str, dict[str, object]] = {}
            self.scorer_phase_totals: Counter[str] = Counter()
            self.table_rows: Counter[str] = Counter()
            self.table_codes: dict[str, set[str]] = {table: set() for table in L2_TABLES}
            self.available_codes: list[str] = []
            self.no_evidence_codes: list[str] = []
            self.factor_counts: dict[str, Counter[str]] = defaultdict(Counter)
            self.pending_calibration_count = 0
            self.pair_candidate_stocks: list[dict[str, object]] = []
            self.stock_response_telemetry: list[dict[str, object]] = []
            self.stock_proxy_bank_telemetry: list[dict[str, object]] = []
            self.stock_day_exactness_evidence: list[dict[str, object]] = []
            self.artifact_commit_contract_complete = True
            self.day_error = ""
            for self.code in self.context["expected_codes"]:
                if not self._collect_stock_result():
                    break
            if self.day_error:
                self.failed.append(self.day)
                continue

            try:
                self.l2_audit = _validate_l2_query_audit(
                    day=self.day,
                    query_records=self.query_telemetry.get(self.day, ()),
                    expected_codes=self.context["expected_codes"],
                    available_codes=self.available_codes,
                    no_evidence_codes=self.no_evidence_codes,
                    table_rows=self.table_rows,
                    table_codes=self.table_codes,
                    query_data_time_upper_bound=f"{self.day} {self.query_cutoff}",
                )
            except ValueError:
                self.failed.append(self.day)
                continue

            self.panel = pd.concat(self.rows, ignore_index=True)
            self.panel = self.panel.sort_values(["date", "code"], kind="mergesort").reset_index(
                drop=True
            )
            _validate_day_panel(
                self.panel,
                expected_codes=self.context["expected_codes"],
                expected_date=self.day,
                formal_columns=self.formal_columns,
            )
            self.day_result_validation_seconds = (
                time.perf_counter() - self.day_result_validation_started
            )
            self.day_manifest_finalize_started = time.perf_counter()
            self.write_started = time.perf_counter()
            _atomic_write_parquet(self.panel, self.context["shard"])
            self.panel_sha256 = _sha256_file(self.context["shard"])
            self.factor_block_manifest = _write_count_proxy_factor_blocks(
                root=self.root,
                day=self.day,
                engine=self.current_engine,
                window_spec=self.window_spec,
                panel=self.panel,
                formal_columns=self.formal_columns,
                stock_telemetry=self.stock_proxy_bank_telemetry,
            )
            self.availability = _availability_frame(self.day, self.available_codes)
            _atomic_write_parquet(self.availability, self.context["availability"])
            self.availability_sha256 = _sha256_file(self.context["availability"])
            self.availability_manifest = {
                "schema_version": FORMAL_L2_AVAILABILITY_SCHEMA_VERSION,
                "status": "success",
                "provider": L2_PROVIDER,
                "database": "l2",
                "source_gateway": L2_SOURCE_GATEWAY,
                "date": self.day,
                "factor_window_id": self.window_spec.window_id,
                "factor_window_token": self.window_spec.output_token,
                "factor_window_spec_hash": self.window_spec.spec_hash,
                "code_scope": "explicit formal L1 eligible universe",
                "candidate_code_count": len(self.context["expected_codes"]),
                "candidate_codes_hash": _codes_hash(self.context["expected_codes"]),
                "available_code_count": len(self.available_codes),
                "available_codes_hash": _codes_hash(self.available_codes),
                "no_evidence_code_count": len(self.no_evidence_codes),
                "no_evidence_codes_hash": _codes_hash(self.no_evidence_codes),
                "table_rows": self.l2_audit["table_rows"],
                "l2_queries_per_table": self.l2_audit["l2_queries_per_table"],
                "l2_query_count": self.l2_audit["l2_query_count"],
                "l2_data_time_upper_bound": self.l2_audit[
                    "l2_data_time_upper_bound"
                ],
                "l2_data_time_intervals": self.l2_audit[
                    "l2_data_time_intervals"
                ],
                "l2_data_time_interval_fingerprints": self.l2_audit[
                    "l2_data_time_interval_fingerprints"
                ],
                "l2_query_read_rows": self.l2_audit["l2_query_read_rows"],
                "l2_query_retained_rows": self.l2_audit[
                    "l2_query_retained_rows"
                ],
                "l2_query_discarded_rows": self.l2_audit[
                    "l2_query_discarded_rows"
                ],
                "l2_table_parallelism": self.l2_audit["l2_table_parallelism"],
                "l2_replay_count": 0,
                "parquet_sha256": self.availability_sha256,
                "created_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
            }
            _atomic_write_json(
                self.availability_manifest, self.context["availability_manifest"]
            )
            self.write_seconds = time.perf_counter() - self.write_started
            self.output_rows = int(len(self.panel))
            self.day_cleanup_started = time.perf_counter()
            self.rows.clear()
            del self.panel
            self.day_cleanup_seconds = time.perf_counter() - self.day_cleanup_started
            self.hot_scratch_warning_bytes, self.hot_scratch_hard_limit_bytes = (
                _hot_scratch_limits()
            )
            _validate_stock_progress_contract(
                expected_codes=self.context["expected_codes"],
                available_codes=self.available_codes,
                no_evidence_codes=self.no_evidence_codes,
                stock_phase_rows=self.stock_phase_rows,
            )
            self._build_day_manifest()
            if self.artifact_commit_contract_complete:
                self.manifest["artifact_commit_schema"] = COMMIT_SCHEMA_VERSION
            self.manifest["timing_seconds"]["day_manifest_finalize"] = float(
                time.perf_counter() - self.day_manifest_finalize_started
            )
            _atomic_write_json(self.manifest, self.context["telemetry"])
            self.processed.append(self.day)
            self.shard_paths.append(self.context["shard"])
            self.manifests.append(self.manifest)


    def _assemble_result(self):
        self.order = {day: index for index, day in enumerate(self.requested_dates)}
        self.paired = sorted(
            zip(self.shard_paths, self.manifests), key=lambda value: self.order[str(value[1]["date"])]
        )
        return FormalPanelRun(
            dates=self.requested_dates,
            processed_dates=tuple(self.processed),
            skipped_dates=tuple(self.skipped),
            failed_dates=tuple(self.failed),
            shard_paths=tuple(value[0] for value in self.paired),
            manifests=tuple(value[1] for value in self.paired),
            scheduler_run=self.scheduler_run,
        )

    def _collect_stock_result(self):
        self.task = self.task_records.get((self.day, self.code))
        if self.task is None:
            self.day_error = f"missing formal scheduler task for {self.day} {self.code}"
            return False
        if self.task.status == "done":
            self.payload = self.task.payload
            self.artifact_commit_contract_complete = (
                self.artifact_commit_contract_complete
                and self.payload.get("artifact_commit_schema")
                == COMMIT_SCHEMA_VERSION
            )
            self.row = self.payload["row"].copy()
            self.payload_table_rows = {
                str(table): int(count)
                for table, count in self.payload.get("table_rows", {}).items()
            }
            self.unexpected_tables = sorted(
                set(self.payload_table_rows).difference(L2_TABLES)
            )
            if self.unexpected_tables:
                self.day_error = (
                    f"unexpected L2 table counts for {self.day} {self.code}: "
                    f"{self.unexpected_tables}"
                )
                return False
            self.complete_table_rows = {
                table: self.payload_table_rows.get(table, 0) for table in L2_TABLES
            }
            if (
                any(count < 0 for count in self.complete_table_rows.values())
                or sum(self.complete_table_rows.values()) <= 0
                or sum(self.complete_table_rows.values()) != int(self.task.input_rows)
            ):
                self.day_error = (
                    f"inconsistent L2 row counts for {self.day} {self.code}: "
                    f"task={self.task.input_rows} tables={self.complete_table_rows}"
                )
                return False
            self.available_codes.append(self.code)
            for self.table, self.count in self.complete_table_rows.items():
                self.table_rows[self.table] += self.count
                if self.count:
                    self.table_codes[self.table].add(self.code)
            self.payload_phases = {
                str(name): float(value)
                for name, value in self.payload.get("stock_day_phases", {}).items()
                if name in _STOCK_DAY_PHASE_FIELDS
            }
            if "worker_total" not in self.payload_phases:
                self.payload_phases["worker_total"] = float(
                    self.payload.get("factor_seconds", self.task.elapsed_seconds)
                )
            self.stock_seconds.append(self.payload_phases["worker_total"])
            self.phase_row: dict[str, object] = {
                "code": self.code,
                "worker_lifecycle": dict(self.payload.get('worker_lifecycle', {})),
                "evidence_status": "available",
                "event_rows": int(self.task.input_rows),
                "order_rows": int(self.complete_table_rows["order"]),
                "trade_rows": int(self.complete_table_rows["trade"]),
                "cancel_rows": int(self.complete_table_rows["cancel"]),
                "raw_pair_count": int(
                    self.payload.get("pair_candidate_raw_pair_count", 0)
                ),
                "accepted_pair_count": int(
                    self.payload.get("pair_candidate_accepted_pair_count", 0)
                ),
            }
            for self.phase_name in _STOCK_DAY_PHASE_FIELDS:
                self.value = float(self.payload_phases.get(self.phase_name, 0.0))
                self.stock_phase_values[self.phase_name].append(self.value)
                self.phase_row[self.phase_name] = self.value
            self.stock_phase_rows.append(self.phase_row)
            for self.name, self.value in self.payload.get("cache_counts", {}).items():
                self.cache_counts[str(self.name)] += int(self.value)
            self.retained = {
                str(name): int(value)
                for name, value in self.payload.get(
                    "retained_bytes_by_cache", {}
                ).items()
            }
            self.cache_retained_bytes.update(self.retained)
            self.cache_retained_rows.append(
                {
                    "code": self.code,
                    "total_bytes": sum(self.retained.values()),
                    "by_cache": self.retained,
                }
            )
            for self.name, self.value in self.payload.get(
                "pair_reduction_counts", {}
            ).items():
                self.pair_reduction_counts[str(self.name)] += int(self.value)
            _accumulate_pair_reduction_telemetry(
                self.payload.get("pair_reduction_telemetry", {}),
                scalars=self.pair_reduction_scalars,
                signatures=self.pair_reduction_signatures,
                transforms=self.pair_reduction_transforms,
            )
            for self.name, self.value in self.payload.get(
                "scorer_phase_seconds", {}
            ).items():
                self.scorer_phase_totals[str(self.name)] += float(self.value)
            self.scheduler_phase_row: dict[str, object] = {"code": self.code}
            for self.phase_name in _SCHEDULER_PHASE_FIELDS:
                self.value = getattr(self.task, self.phase_name, None)
                if self.value is not None:
                    self.scheduler_phase_values[self.phase_name].append(float(self.value))
                    self.scheduler_phase_row[self.phase_name] = float(self.value)
            self.scheduler_phase_rows.append(self.scheduler_phase_row)
            try:
                self.pair_candidate_stocks.append(
                    _pair_candidate_payload_for_day(self.payload, code=self.code)
                )
            except (KeyError, TypeError, ValueError) as exc:
                self.day_error = (
                    f"invalid pair candidate telemetry for {self.day} {self.code}: {exc}"
                )
                return False
            self.stock_response_telemetry.append(
                _stock_response_telemetry_for_day(
                    self.payload,
                    code=self.code,
                )
            )
            self.raw_proxy_telemetry = self.payload.get("proxy_bank_telemetry", {})
            if isinstance(self.raw_proxy_telemetry, Mapping) and self.raw_proxy_telemetry:
                self.stock_proxy_bank_telemetry.append(
                    {"code": self.code, **restore_feature_scope_transfer(self.raw_proxy_telemetry,
                        scope=getattr(self.current_engine, "feature_scope", None),
                        scope_sha256=getattr(self.current_engine, "feature_scope_sha256", None))}
                )
            self.raw_exactness = self.payload.get("exactness_evidence", {})
            if isinstance(self.raw_exactness, Mapping) and self.raw_exactness:
                self.stock_day_exactness_evidence.append(
                    {
                        "code": self.code,
                        **dict(self.raw_exactness),
                    }
                )
            for self.value in self.payload.get("factor_telemetry", ()):
                self.factor_counts[str(self.value.get("specification_id", ""))][
                    str(self.value.get("status", "unknown"))
                ] += 1
                if str(self.value.get("reason", "")) == "pending_calibration":
                    self.pending_calibration_count += 1
        elif self.task.status == "skipped_no_data":
            self.pair_root: Path | None = None
            self.pair_generation = None
            self.pair_target: PairCandidateBuildTarget | None = None
            if self.preflight_pair_execution.create_parquet_sink:
                self.pair_root = formal_pair_candidate_root(
                    self.root,
                    self.code,
                    self.day,
                    window_token=self.window_spec.output_token,
                )
                self.pair_generation = begin_artifact_generation(self.pair_root)
                self.pair_target = PairCandidateBuildTarget(
                    path=self.pair_generation.component_path(
                        "components.parquet"
                    ),
                    is_uncommitted_unique_component=True,
                )
            self.empty_calibration_sink = (
                CalibrationSufficientSink()
                if self.preflight_pair_execution.create_calibration_sink
                else None
            )
            self.empty_kwargs: dict[str, object] = dict(
                code=self.code,
                date=self.day,
            )
            if self.pair_target is not None:
                self.empty_kwargs["pair_candidate_staging_path"] = self.pair_target
            if self.empty_calibration_sink is not None:
                self.empty_kwargs["pair_candidate_sinks"] = (
                    self.empty_calibration_sink,
                )
            self.empty = self.current_engine.empty_stock_day_result(**self.empty_kwargs)
            self.row = self.empty.row.copy()
            if (
                isinstance(self.empty.pair_candidates, PairCandidateStore)
                and Artifact.PAIRS in self.durable
                and self.preflight_pair_execution.persist_full_pairs
            ):
                if self.pair_root is None:
                    raise RuntimeError(
                        "empty materialized source is missing artifact root"
                    )
                write_pair_candidates(
                    self.empty.pair_candidates,
                    self.pair_root,
                    artifact_metadata={
                        "factor_window_id": self.window_spec.window_id,
                        "factor_window_token": self.window_spec.output_token,
                        "factor_window_spec_hash": self.window_spec.spec_hash,
                        "return_labels_read": False,
                    },
                )
            if (
                self.empty_calibration_sink is not None
                and self.empty_calibration_sink.result is not None
            ):
                write_calibration_sufficient(
                    begin_artifact_generation(
                        formal_calibration_pair_sufficient_root(
                            self.root,
                            self.code,
                            self.day,
                            window_token=self.window_spec.output_token,
                        )
                    ),
                    self.empty_calibration_sink.result,
                    date=self.day,
                    code=self.code,
                    artifact_metadata={
                        "factor_window_id": self.window_spec.window_id,
                        "factor_window_token": self.window_spec.output_token,
                        "factor_window_spec_hash": self.window_spec.spec_hash,
                        "return_labels_read": False,
                    },
                )
            self.pair_candidate_stocks.append(
                {
                    "code": self.code,
                    **_pair_candidate_telemetry(self.empty.pair_candidates),
                }
            )
            if hasattr(self.empty.pair_candidates, "close"):
                self.empty.pair_candidates.close(
                    remove_owned_staging=(
                        Artifact.PAIRS not in self.durable
                        or not self.preflight_pair_execution.persist_full_pairs
                    )
                )
            elif self.pair_generation is not None:
                _discard_empty_generation(self.pair_generation.generation_root)
            self.no_evidence_codes.append(self.code)
            self.stock_seconds.append(0.0)
            self.stock_phase_rows.append(
                {
                    "code": self.code,
                    "evidence_status": "no_evidence",
                    "event_rows": 0,
                    "order_rows": 0,
                    "trade_rows": 0,
                    "cancel_rows": 0,
                    "raw_pair_count": 0,
                    "accepted_pair_count": 0,
                    **dict.fromkeys(_STOCK_DAY_PHASE_FIELDS, 0.0),
                }
            )
            for self.phase_name in _STOCK_DAY_PHASE_FIELDS:
                self.stock_phase_values[self.phase_name].append(0.0)
            for self.value in self.empty.telemetry:
                self.factor_counts[self.value.specification_id][self.value.status] += 1
        else:
            self.day_error = f"formal task failed for {self.day} {self.code}: {self.task.error}"
            return False
        _validate_stock_day_row(
            self.row,
            expected_code=self.code,
            expected_date=self.day,
            formal_columns=self.formal_columns,
        )
        self.rows.append(self.row)
        return True

    def _build_day_manifest(self):
        self.manifest = {
            **self.context["fingerprint"],
            "schema_version": FORMAL_PANEL_RUNNER_SCHEMA_VERSION,
            "status": "success",
            "date": self.day,
            "phase": self.phase,
            "engine_phase": _engine_phase(self.phase),
            "expected_codes": list(self.context["expected_codes"]),
            "expected_stock_count": len(self.context["expected_codes"]),
            "available_codes": list(self.available_codes),
            "available_stock_count": len(self.available_codes),
            "available_codes_hash": _codes_hash(self.available_codes),
            "no_evidence_codes": list(self.no_evidence_codes),
            "no_evidence_stock_count": len(self.no_evidence_codes),
            "no_evidence_codes_hash": _codes_hash(self.no_evidence_codes),
            "stock_day_progress_count": len(self.stock_phase_rows),
            "output_rows": self.output_rows,
            "panel_parquet_sha256": self.panel_sha256,
            "factor_block_schema_version": (
                FACTOR_BLOCK_SCHEMA_VERSION
                if self.factor_block_manifest is not None
                else None
            ),
            "factor_block_manifest": (
                str(self.factor_block_manifest)
                if self.factor_block_manifest is not None
                else None
            ),
            "formal_columns": list(self.formal_columns),
            "universe": self.context["universe"],
            "provider": L2_PROVIDER,
            "database": "l2",
            "source_gateway": L2_SOURCE_GATEWAY,
            "l2_query_status": "success",
            "l2_queries_per_table": self.l2_audit["l2_queries_per_table"],
            "l2_query_count": self.l2_audit["l2_query_count"],
            "l2_data_time_upper_bound": self.l2_audit[
                "l2_data_time_upper_bound"
            ],
            "l2_data_time_intervals": self.l2_audit[
                "l2_data_time_intervals"
            ],
            "l2_data_time_interval_fingerprints": self.l2_audit[
                "l2_data_time_interval_fingerprints"
            ],
            "l2_table_parallelism": self.l2_audit["l2_table_parallelism"],
            "l2_replay_count": 0,
            "table_rows": self.l2_audit["table_rows"],
            "availability_schema_version": FORMAL_L2_AVAILABILITY_SCHEMA_VERSION,
            "availability_parquet_sha256": self.availability_sha256,
            "factor_status_counts": {
                key: dict(value) for key, value in sorted(self.factor_counts.items()) if key
            },
            "stock_day_factor_timing_seconds": _timing_distribution(self.stock_seconds),
            "stock_day_phase_timing_seconds": {
                phase: _timing_distribution_with_top_stocks(
                    values,
                    self.stock_phase_rows,
                    phase=phase,
                )
                for phase, values in self.stock_phase_values.items()
            },
            "scheduler_phase_timing_seconds": {
                phase: _timing_distribution_with_top_stocks(
                    values,
                    self.scheduler_phase_rows,
                    phase=phase,
                )
                for phase, values in self.scheduler_phase_values.items()
            },
            "stock_day_phase_rows": sorted(
                (dict(row) for row in self.stock_phase_rows),
                key=lambda value: str(value["code"]),
            ),
            "top_slow_stocks": sorted(
                (
                    {
                        **row,
                        "raw_to_accepted_ratio": (
                            int(row["raw_pair_count"])
                            / int(row["accepted_pair_count"])
                            if int(row["accepted_pair_count"]) > 0
                            else None
                        ),
                    }
                    for row in self.stock_phase_rows
                ),
                key=lambda value: (
                    -float(value["worker_total"]),
                    str(value["code"]),
                ),
            )[:20],
            "scorer_phase_seconds": dict(sorted(self.scorer_phase_totals.items())),
            "cache_counts": dict(sorted(self.cache_counts.items())),
            "cache_retained_bytes": dict(
                sorted(self.cache_retained_bytes.items())
            ),
            "top_cache_retained_stocks": sorted(
                self.cache_retained_rows,
                key=lambda value: (
                    -int(value["total_bytes"]),
                    str(value["code"]),
                ),
            )[:20],
            "pair_reduction_counts": dict(
                sorted(self.pair_reduction_counts.items())
            ),
            "pair_reduction_telemetry": _pair_reduction_telemetry_payload(
                self.pair_reduction_scalars,
                self.pair_reduction_signatures,
                self.pair_reduction_transforms,
            ),
            "stock_response_telemetry": sorted(
                self.stock_response_telemetry,
                key=lambda value: str(value["code"]),
            ),
            "stock_proxy_bank_telemetry": sorted(
                self.stock_proxy_bank_telemetry,
                key=lambda value: str(value["code"]),
            ),
            "stock_day_exactness_evidence": sorted(
                self.stock_day_exactness_evidence,
                key=lambda value: str(value["code"]),
            ),
            "resource_configuration": {
                "cpu_quota": int(self.scheduler_run.settings.quota.cpu_cores)
                if hasattr(self.scheduler_run.settings, "quota")
                else None,
                "extract_workers": getattr(
                    self.scheduler_run.settings, "extract_workers", None
                ),
                "compute_workers": getattr(
                    self.scheduler_run.settings, "compute_workers", None
                ),
                "compute_queue_depth": getattr(
                    self.scheduler_run.settings, "compute_queue_depth", None
                ),
                "parser_threads_per_stream": getattr(
                    self.scheduler_run.settings, "parser_threads_per_stream", None
                ),
                "materialized_day_limit": getattr(
                    self.scheduler_run.settings, "materialized_day_limit", None
                ),
                "worker_internal_threads": getattr(
                    self.scheduler_run.settings, "worker_internal_threads", None
                ),
                "hot_scratch_warning_bytes": self.hot_scratch_warning_bytes,
                "hot_scratch_hard_limit_bytes": self.hot_scratch_hard_limit_bytes,
            },
            "max_compute_tasks_in_flight_observed": getattr(
                self.scheduler_run, "max_compute_tasks_in_flight_observed", 0
            ),
            "max_busy_workers_observed": getattr(
                self.scheduler_run, "max_busy_workers_observed", 0
            ),
            "retained_accounting_seconds": float(
                getattr(self.scheduler_run, "retained_accounting_seconds", 0.0)
            ),
            "retained_accounting_measured_frame_count": int(
                getattr(
                    self.scheduler_run,
                    "retained_accounting_measured_frame_count",
                    0,
                )
            ),
            "scheduler_queue_fill_seconds": float(
                getattr(self.scheduler_run, "scheduler_queue_fill_seconds", 0.0)
            ),
            "scheduler_initial_queue_fill_seconds": float(
                getattr(
                    self.scheduler_run,
                    "scheduler_initial_queue_fill_seconds",
                    0.0,
                )
            ),
            "scheduler_queue_ramp_seconds": float(
                getattr(self.scheduler_run, "scheduler_queue_ramp_seconds", 0.0)
            ),
            "pending_calibration_specification_count": self.pending_calibration_count,
            "pair_execution_plan": self.asdict(self.preflight_pair_execution),
            "computed_specification_count": sum(
                counts.get("computed", 0) for counts in self.factor_counts.values()
            ),
            "skipped_specification_count": sum(
                counts.get("skipped", 0) for counts in self.factor_counts.values()
            ),
            **(
                {
                    "quote_tick_daily_validation": self.context[
                        "quote_tick_daily_validation"
                    ]
                }
                if "quote_tick_daily_validation" in self.context
                else {}
            ),
            **_aggregate_pair_candidate_telemetry(
                self.pair_candidate_stocks,
                calibration_sweep_only=self.phase == "calibration",
            ),
            "timing_seconds": {
                "daily_extraction": float(self.date_record.elapsed_seconds),
                "daily_compute": float(
                    getattr(self.date_record, "compute_seconds", sum(self.stock_seconds))
                ),
                "factor_sum": float(sum(self.stock_seconds)),
                "shard_write": float(self.write_seconds),
                "day_preflight": float(self.day_preflight_per_day),
                "day_universe_prepare": float(self.day_universe_prepare_per_day),
                "day_result_validation": float(
                    self.day_result_validation_seconds
                ),
                "day_manifest_finalize": 0.0,
                "day_cleanup": float(self.day_cleanup_seconds),
            },
            "created_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        }




@dataclass
class _WindowExecution:
    """多窗口共享取数、标签消费和最终完整提交。"""
    spec: FormalRunSpec

    def run(self):
        phases = {}
        try:
            for name in ("prepare_bindings", "prepare_execution", "prepare_engines",
                         "prepare_dates", "prepare_universe", "run_scheduler", "assemble_result"):
                started = time.perf_counter()
                try:
                    result = getattr(self, "_" + name)()
                finally:
                    phases[name] = time.perf_counter() - started
                    if self.spec.execution.emit_stock_day_progress:
                        print("[formal][run-phase] " + json.dumps(dict(phase=name,
                            wall_seconds=phases[name])), flush=True)
                if result is not None:
                    if isinstance(result, FormalMultiWindowRun):
                        from dataclasses import replace
                        return replace(result, phase_seconds=dict(phases))
                    return result
        finally:
            # 回调只在本次执行内使用，及时解除状态与闭包的相互引用。
            self.__dict__.clear()

    def _prepare_bindings(self):
        self.cfg = self.spec.cfg
        self.evaluation_config = self.spec.evaluation_config
        self.evaluation_ids = self.spec.evaluation_ids
        self.window_specs = self.spec.window_specs
        self.evaluation_specs = self.spec.evaluation_specs
        self.label_consumers = self.spec.label_consumers
        self.build_labels = self.spec.build_labels
        self.research_queries = self.spec.execution.research_queries
        self.sse_clock_profiles_by_date = self.spec.sse_clock_profiles_by_date
        self.retain_full_day_manifests = self.spec.execution.retain_full_day_manifests
        self.object_publication = self.spec.object_publication
        self.compress_day_manifests = self.spec.execution.compress_day_manifests
        self.release_worker_memory = self.spec.resources.release_worker_memory
        self.worker_reclaim_threshold_bytes = self.spec.resources.worker_reclaim_threshold_bytes
        self.formal_label_price_batch = self.spec.formal_label_price_batch
        self.formal_label_config_path = self.spec.formal_label_config_path
        self.formal_label_audit_report = self.spec.formal_label_audit_report
        self.start = self.spec.scope.start
        self.end = self.spec.scope.end
        self.workers = self.spec.resources.workers
        self.compute_workers = self.spec.resources.compute_workers
        self.compute_queue_depth = self.spec.resources.compute_queue_depth
        self.parser_threads_per_stream = self.spec.resources.parser_threads_per_stream
        self.materialized_day_limit = self.spec.resources.materialized_day_limit
        self.worker_internal_threads = self.spec.resources.worker_internal_threads
        self.resume = self.spec.resume
        self.phase = self.spec.scope.phase
        self.output_root = self.spec.output_root
        self.dates = self.spec.scope.dates
        self.excluded_dates = self.spec.scope.excluded_dates
        self.codes = self.spec.scope.codes
        self.universe_loader = self.spec.dependencies.universe_loader
        self.date_loader = self.spec.dependencies.date_loader
        self.scheduler_factory = self.spec.dependencies.scheduler_factory
        self.settings_factory = self.spec.dependencies.settings_factory
        self.engines = self.spec.engines
        self.day_finalizer = self.spec.dependencies.day_finalizer
        self.day_manifest_ready = self.spec.dependencies.day_manifest_ready
        self.preregister_path = self.spec.preregister_path
        self.feature_manifest_path = self.spec.feature_manifest_path
        self.scope_runtime_contrast = self.spec.scope_runtime_contrast
        if self.scope_runtime_contrast is not None:
            from ..formal_scope_runtime import validate_contrast_dates
            validate_contrast_dates(self.scope_runtime_contrast, self.spec.scope.dates or ())
            if self.spec.engines is not None or self.spec.build_labels:
                raise ValueError("Z3-C requires a fresh factor-only engine")
        self.priority_dates = self.spec.scope.priority_dates
        self.range_priority_codes_by_date = self.spec.scope.range_priority_codes_by_date
        self.frozen_parameters_by_window = self.spec.frozen_parameters_by_window
        self.candidate_gate_configs_by_window = self.spec.candidate_gate_configs_by_window
        self.frozen_gate_bundle_hashes_by_window = self.spec.frozen_gate_bundle_hashes_by_window
        self.emit_stock_day_progress = self.spec.execution.emit_stock_day_progress
        self.train_artifact_mode = self.spec.execution.train_artifact_mode
        self.pair_scoring_mode = self.spec.execution.pair_scoring_mode
        self.event_replay_mode = self.spec.execution.event_replay_mode
        self.response_execution_mode = self.spec.execution.response_execution_mode
        self.stock_scoring_mode = self.spec.execution.stock_scoring_mode
        self.share_depth_replay = self.spec.execution.share_depth_replay
        self.order_audit_storage = self.spec.execution.order_audit_storage
        self.capture_exactness_evidence = self.spec.execution.capture_exactness_evidence
        self.frozen_calibration_replay_through_date = self.spec.frozen_calibration_replay_through_date
        self.derived_scratch_root = self.spec.execution.derived_scratch_root
        self.derived_bucket_count = self.spec.execution.derived_bucket_count
        self.streaming_day_bucket_bytes = self.spec.resources.streaming_day_bucket_bytes
        self.profile_code = self.spec.execution.profile_code
        self.profile_date = self.spec.execution.profile_date
        self.profile_output = self.spec.execution.profile_output
        self.require_quote_tick_daily_validation = self.spec.execution.require_quote_tick_daily_validation
        self.quote_tick_validation_loader = self.spec.dependencies.quote_tick_validation_loader

        self.preflight_started = time.perf_counter()
        self.sse_profiles = dict(self.sse_clock_profiles_by_date or {})
        self.include_sse = bool(self.sse_profiles)
        self.research_queries = bool(self.research_queries or self.include_sse)
        if self.include_sse and self.build_labels:
            raise ValueError("SSE adapter scoring requires a separately accepted label contract")
        self.spec_bundle = (
            self.evaluation_config
            if isinstance(self.evaluation_config, FormalEvaluationSpecs)
            else load_formal_evaluation_specs(self.evaluation_config)
        )
        if self.evaluation_specs is not None and self.evaluation_ids is not None:
            raise ValueError(
                "pass evaluation_ids or evaluation_specs, not both"
            )
        if self.streaming_day_bucket_bytes and not self.research_queries:
            raise ValueError("streaming day publication requires the bounded research stream")
        if type(self.streaming_day_bucket_bytes) is not int or not 0 <= self.streaming_day_bucket_bytes <= 512 * 1024**2:
            raise ValueError("streaming day bucket bytes must be an integer within 512 MiB")
        self.bindings = (
            tuple(self.evaluation_specs)
            if self.evaluation_specs is not None
            else self.spec_bundle.selected_evaluations(self.evaluation_ids)
        )
        if not self.bindings:
            raise ValueError("at least one evaluation binding must be active")
        for self.binding in self.bindings:
            if not isinstance(self.binding, EvaluationBinding):
                raise TypeError("evaluation_specs must contain EvaluationBinding values")
            self.configured = self.spec_bundle.evaluation(self.binding.evaluation_id)
            if self.configured != self.binding:
                raise ValueError(
                    f"evaluation binding differs from frozen config: {self.binding.evaluation_id}"
                )

        if self.window_specs is None:
            self.windows = tuple(
                self.spec_bundle.factor_windows[window_id]
                for window_id in dict.fromkeys(
                    binding.factor_window_id for binding in self.bindings
                )
            )
        else:
            self.windows = tuple(self.window_specs)
        if not self.windows or not all(isinstance(value, FactorWindowSpec) for value in self.windows):
            raise ValueError("window_specs must contain at least one FactorWindowSpec")
        self.window_ids = tuple(value.window_id for value in self.windows)
        if len(set(self.window_ids)) != len(self.window_ids):
            raise ValueError("window_specs must have unique window_id values")
        if len({value.output_token for value in self.windows}) != len(self.windows):
            raise ValueError("window_specs must have unique output_token values")
        self.configured_windows = self.spec_bundle.factor_windows
        for self.window in self.windows:
            if self.configured_windows.get(self.window.window_id) != self.window:
                raise ValueError(
                    f"factor window differs from frozen config: {self.window.window_id}"
                )
        self.missing_binding_windows = sorted(
            {binding.factor_window_id for binding in self.bindings}.difference(self.window_ids)
        )
        if self.missing_binding_windows:
            raise ValueError(
                "active evaluations are missing factor windows: "
                + ", ".join(self.missing_binding_windows)
            )

        self.selected_ids = tuple(binding.evaluation_id for binding in self.bindings)
        self.active_label_specs = tuple(
            self.spec_bundle.label_families[family_id]
            for family_id in dict.fromkeys(
                binding.label_family_id for binding in self.bindings
            )
        ) if self.build_labels else ()
        self.query_wall_intervals = self.spec_bundle.consumer_required_time_intervals(
            self.selected_ids,
            build_labels=bool(self.active_label_specs),
        )
        self.query_cutoff = max(
            end
            for intervals in self.query_wall_intervals.values()
            for _, end in intervals
        )
        if self.include_sse and self.query_cutoff > "09:35:00":
            raise ValueError("adapted SSE scoring must exclude data at and after 09:35")

    def _prepare_execution(self):
        self.start_day, self.end_day = resolve_phase_bounds(self.start, self.end, self.phase)
        self.worker_count = int(self.workers)
        if self.worker_count <= 0:
            raise ValueError("workers must be positive")
        self.artifact_mode = str(self.train_artifact_mode).strip().lower()
        if self.artifact_mode not in TRAIN_ARTIFACT_MODES:
            raise ValueError(
                "train_artifact_mode must be one of: "
                + ", ".join(TRAIN_ARTIFACT_MODES)
            )
        self.scoring_mode = str(self.pair_scoring_mode).strip().lower()
        if self.scoring_mode not in PAIR_SCORING_MODES:
            raise ValueError(
                "pair_scoring_mode must be one of: " + ", ".join(PAIR_SCORING_MODES)
            )
        self.replay_mode = str(self.event_replay_mode).strip().lower()
        if self.replay_mode not in EVENT_REPLAY_MODES:
            raise ValueError(
                "event_replay_mode must be one of: " + ", ".join(EVENT_REPLAY_MODES)
            )
        self.response_mode = str(self.response_execution_mode).strip().lower()
        if self.response_mode not in RESPONSE_EXECUTION_MODES:
            raise ValueError(
                "response_execution_mode must be one of: "
                + ", ".join(sorted(RESPONSE_EXECUTION_MODES))
            )
        self.bucket_count = int(self.derived_bucket_count)
        if self.bucket_count <= 0:
            raise ValueError("derived_bucket_count must be positive")
        self.root = Path(self.output_root or DEFAULT_OUTPUT_ROOT).expanduser().resolve()
        self.durable = persisted_artifacts(_engine_phase(self.phase))
        self.configured_scratch = self.derived_scratch_root or os.environ.get(
            "SIRUI_DERIVED_SCRATCH_ROOT"
        )
        if self.configured_scratch is None or not str(self.configured_scratch).strip():
            raise ValueError(
                "derived scratch is required: pass --derived-scratch-root or set "
                "SIRUI_DERIVED_SCRATCH_ROOT"
            )
        self.scratch_root = validate_derived_scratch_root(
            self.configured_scratch, output_root=self.root
        )

        self.formal_label_module = None
        self.intraday_label_module = None
        self.intraday_code_revision = ""
        self.formal_label_runtime: dict[str, object] = {}
        if any(isinstance(value, FormalLabelSpec) for value in self.active_label_specs):
            from .. import formal_label_pipeline as formal_label_module
            self.formal_label_module = formal_label_module

            self.label_cfg = self.formal_label_module.load_formal_label_config(
                self.formal_label_config_path,
                output_root=self.root,
            )
            if self.label_cfg.vwap_source != "rqdata":
                raise ValueError(
                    "shared formal-panel scheduling requires formal9 vwap.source=rqdata; "
                    "a bounded Doris slice is not a full-day VWAP"
                )
            self.price_batch = self.formal_label_price_batch
            if self.price_batch is None:
                self.price_batch = self.formal_label_module.load_rqdata_price_batch(self.label_cfg)
            self.audit_report = self.formal_label_audit_report
            if self.audit_report is None:
                self.audit_report = self.formal_label_module.read_rqdata_vwap_audit(self.root)
            self.formal_label_module._validate_audit(
                self.audit_report,
                self.price_batch.fingerprint,
            )
            self.formal_label_runtime = {
                "config": self.label_cfg,
                "price_batch": self.price_batch,
                "audit_report": self.audit_report,
                "implementation_hash": self.formal_label_module._implementation_hash(),
                "audit_hash": self.formal_label_module._mapping_hash(self.audit_report),
            }
        if any(isinstance(value, IntradayLabelSpec) for value in self.active_label_specs):
            from .. import intraday_label_pipeline as intraday_label_module
            self.intraday_label_module = intraday_label_module

            self.intraday_code_revision = (
                self.intraday_label_module.intraday_label_code_revision()
            )


    def _prepare_engines(self):
        self.provided_engines = dict(self.engines or {})
        self.unknown_engines = sorted(set(self.provided_engines).difference(self.window_ids))
        if self.unknown_engines:
            raise ValueError(
                "engines contains unknown window ids: " + ", ".join(self.unknown_engines)
            )
        self.frozen_by_window = dict(self.frozen_parameters_by_window or {})
        self.unknown_frozen = sorted(set(self.frozen_by_window).difference(self.window_ids))
        if self.unknown_frozen:
            raise ValueError(
                "frozen_parameters_by_window contains unknown window ids: "
                + ", ".join(self.unknown_frozen)
            )
        self.gate_by_window = dict(self.candidate_gate_configs_by_window or {})
        self.unknown_gates = sorted(set(self.gate_by_window).difference(self.window_ids))
        if self.unknown_gates:
            raise ValueError(
                "candidate_gate_configs_by_window contains unknown window ids: "
                + ", ".join(self.unknown_gates)
            )
        self.bundle_hash_by_window = dict(self.frozen_gate_bundle_hashes_by_window or {})
        self.unknown_bundle_hashes = sorted(set(self.bundle_hash_by_window).difference(self.window_ids))
        if self.unknown_bundle_hashes:
            raise ValueError(
                "frozen_gate_bundle_hashes_by_window contains unknown window ids: "
                + ", ".join(self.unknown_bundle_hashes)
            )
        self.active_engines: dict[str, FormalFactorEngine] = {}
        self.pair_plans: dict[str, PairExecutionPlan] = {}
        self.formal_columns_by_window: dict[str, tuple[str, ...]] = {}
        for self.window in self.windows:
            self.engine = self.provided_engines.get(self.window.window_id)
            self.runtime_gate = self.gate_by_window.get(
                self.window.window_id,
                CandidateGateConfig(),
            )
            if not isinstance(self.runtime_gate, CandidateGateConfig):
                raise TypeError(
                    f"candidate gate for {self.window.window_id} must be CandidateGateConfig"
                )
            self.frozen_gate_hash = self.bundle_hash_by_window.get(self.window.window_id, "")
            if self.engine is None:
                from ..formal_scorers import build_formal_scorer_registry
                self.build_formal_scorer_registry = build_formal_scorer_registry

                self.frozen_path = (
                    self.frozen_by_window[self.window.window_id]
                    if self.window.window_id in self.frozen_by_window
                    else DEFAULT_FORMAL_PARAMS_FROZEN
                )
                self.engine = FormalFactorEngine(
                    catalog=PreregisterCatalog.from_path(
                        self.preregister_path,
                        frozen_parameters_path=self.frozen_path,
                        window_spec=self.window,
                        feature_manifest_path=self.feature_manifest_path,
                        scope_runtime_contrast=self.scope_runtime_contrast,
                    ),
                    scorer_registry=self.build_formal_scorer_registry(),
                    config=EngineConfig(
                        output_root=self.root,
                        phase=_engine_phase(self.phase),
                        train_artifact_mode=self.artifact_mode,
                        pair_scoring_mode=self.scoring_mode,
                        event_replay_mode=self.replay_mode,
                        response_execution_mode=self.response_mode,
                        stock_scoring_mode=self.stock_scoring_mode,
                        order_audit_storage=self.order_audit_storage,
                        capture_exactness_evidence=bool(
                            self.capture_exactness_evidence
                        ),
                        pair_candidate_window_seconds=(
                            self.runtime_gate.pair_horizon_seconds
                        ),
                        pair_candidate_window_events=self.runtime_gate.event_horizon,
                        quantity_gate_fraction=self.runtime_gate.quantity_gate_fraction,
                        limit_price_gate_ticks=self.runtime_gate.limit_price_gate_ticks,
                        response_lookback_seconds=(
                            self.runtime_gate.response_lookback_seconds
                        ),
                        frozen_gate_bundle_hash=self.frozen_gate_hash,
                        frozen_calibration_replay_through_date=(
                            self.frozen_calibration_replay_through_date
                        ),
                        window_spec=self.window,
                    ),
                )
            elif self.window.window_id in self.gate_by_window:
                if self.engine.config.candidate_gate_config != self.runtime_gate:
                    raise ValueError(
                        f"engine candidate gate mismatch for {self.window.window_id}"
                    )
                if self.engine.config.frozen_gate_bundle_hash != str(
                    self.frozen_gate_hash
                ).strip().lower():
                    raise ValueError(
                        f"engine frozen gate hash mismatch for {self.window.window_id}"
                    )
            self.engine_window = getattr(self.engine.config, "window_spec", None)
            if self.engine_window != self.window:
                raise ValueError(
                    f"engine window_spec mismatch for {self.window.window_id}"
                )
            self.columns = tuple(self.engine.formal_columns)
            if not self.columns or len(self.columns) != len(set(self.columns)):
                raise ValueError(
                    f"formal engine must expose unique columns for {self.window.window_id}"
                )
            self.planner = getattr(self.engine, "pair_execution_plan", None)
            self.plan = (
                self.planner(
                    phase=_engine_phase(self.phase),
                    train_artifact_mode=self.artifact_mode,
                    pair_scoring_mode=self.scoring_mode,
                )
                if callable(self.planner)
                else plan_pair_execution(
                    phase=_engine_phase(self.phase),
                    train_artifact_mode=self.artifact_mode,
                    pair_scoring_mode=self.scoring_mode,
                    has_active_pair_specs=False,
                )
            ).require_valid()
            self.active_engines[self.window.window_id] = self.engine
            self.pair_plans[self.window.window_id] = self.plan
            self.formal_columns_by_window[self.window.window_id] = self.columns


    def _prepare_dates(self):
        if self.date_loader is None:
            from .reference import load_formal_dates as date_loader
            self.date_loader = date_loader
        if self.universe_loader is None:
            from .reference import load_formal_universe as universe_loader
            self.universe_loader = universe_loader
            if self.include_sse:
                from functools import partial
                self.partial = partial
                self.universe_loader = self.partial(self.universe_loader, exchanges=("XSHE", "XSHG"))
        if self.scheduler_factory is None or self.settings_factory is None:
            from ..paths import ensure_reuse_paths
            self.ensure_reuse_paths = ensure_reuse_paths

            self.ensure_reuse_paths(lowlat_src=self.cfg.lowlat_src, snapshot_src=self.cfg.snapshot_src)
            from snapshot.scheduler import DailyScheduler, SchedulerSettings
            self.DailyScheduler = DailyScheduler
            self.SchedulerSettings = SchedulerSettings

            self.scheduler_factory = self.scheduler_factory or self.DailyScheduler
            self.settings_factory = self.settings_factory or self.SchedulerSettings.from_env

        if self.dates is None:
            self.requested_dates = tuple(
                sorted(
                    dict.fromkeys(
                        str(day)
                        for day in self.date_loader(
                            self.cfg, start_date=self.start_day, end_date=self.end_day
                        )
                    )
                )
            )
        else:
            self.requested_dates = tuple(
                sorted(
                    dict.fromkeys(
                        day
                        for day in (_normalise_date(value) for value in self.dates)
                        if day and self.start_day <= day <= self.end_day
                    )
                )
            )
        self.excluded = {
            day
            for day in (_normalise_date(value) for value in self.excluded_dates)
            if day
        }
        self.requested_dates = tuple(day for day in self.requested_dates if day not in self.excluded)
        if not self.requested_dates:
            raise ValueError("formal panel range contains no accepted L1 trading dates")
        self.day_preflight_seconds = time.perf_counter() - self.preflight_started


    def _prepare_universe(self):
        self.universe_prepare_started = time.perf_counter()
        self.universe = self.universe_loader(self.cfg, self.requested_dates).copy()
        self.missing_universe = sorted({"code", "date"}.difference(self.universe.columns))
        if self.missing_universe:
            raise ValueError(f"formal universe missing columns: {self.missing_universe}")
        self.universe["date"] = self.universe["date"].map(_normalise_date)
        self.universe["code"] = self.universe["code"].astype(str).str.zfill(6)
        assert_formal_codes(self.universe["code"].unique(), label="Doris L1 formal universe", allow_sse=self.include_sse)
        self.requested_code_filter = (
            set(assert_formal_codes(self.codes, label="requested formal codes", allow_sse=self.include_sse))
            if self.codes is not None
            else None
        )
        if self.requested_code_filter is not None:
            self.universe = self.universe[self.universe["code"].isin(self.requested_code_filter)].copy()
        self.quote_tick_daily_validations = _load_quote_tick_daily_validations(
            self.universe,
            self.requested_dates,
            required=bool(self.require_quote_tick_daily_validation),
            loader=self.quote_tick_validation_loader,
        )

        self.sse_phase_statuses = {}
        if self.include_sse:
            self.universe, self.sse_phase_statuses, self.sse_phase_audit = exclude_sse_suspended(self.universe)
        self.contexts: dict[str, dict[str, dict[str, object]]] = {
            window.window_id: {} for window in self.windows
        }
        self.processed: dict[str, list[str]] = {window.window_id: [] for window in self.windows}
        self.skipped: dict[str, list[str]] = {window.window_id: [] for window in self.windows}
        self.failed: dict[str, list[str]] = {window.window_id: [] for window in self.windows}
        self.shard_paths: dict[str, list[Path]] = {window.window_id: [] for window in self.windows}
        self.manifests: dict[str, list[dict[str, object]]] = {
            window.window_id: [] for window in self.windows
        }
        self.label_contexts: dict[str, dict[str, dict[str, object]]] = {
            value.family_id: {} for value in self.active_label_specs
        }
        self.label_processed: dict[str, list[str]] = {
            value.family_id: [] for value in self.active_label_specs
        }
        self.label_skipped: dict[str, list[str]] = {
            value.family_id: [] for value in self.active_label_specs
        }
        self.label_failed: dict[str, list[str]] = {
            value.family_id: [] for value in self.active_label_specs
        }
        self.label_shard_paths: dict[str, list[Path]] = {
            value.family_id: [] for value in self.active_label_specs
        }
        self.label_manifests: dict[str, list[dict[str, object]]] = {
            value.family_id: [] for value in self.active_label_specs
        }
        for self.day in self.requested_dates:
            self.day_universe = self.universe.loc[self.universe["date"].eq(self.day)].copy()
            self.expected_codes = sorted(self.day_universe["code"].astype(str).unique())
            assert_formal_codes(self.expected_codes, label=f"formal universe {self.day}", allow_sse=self.include_sse)
            if not self.expected_codes:
                raise ValueError(f"formal universe is empty for {self.day}")
            if self.requested_code_filter is not None:
                self.missing_codes = sorted(self.requested_code_filter.difference(self.expected_codes))
                if self.missing_codes:
                    raise ValueError(
                        f"requested pilot/formal codes are not eligible on {self.day}: {self.missing_codes}"
                    )
            self.universe_identity = _universe_identity(self.day_universe)
            if self.include_sse:
                from dataclasses import asdict
                self.asdict = asdict
                self.universe_identity = {**self.universe_identity, "sse_adapter_clock": {
                    str(k): v.identity for k, v in self.sse_profiles.get(self.day, {}).items()},
                    "sse_phase_exclusion": dict(
                        statuses={c: asdict(s) for c,s in self.sse_phase_statuses.get(self.day, {}).items()},
                        excluded=[r for r in self.sse_phase_audit['excluded'] if r['date'] == self.day])}
            for self.window in self.windows:
                self.window_id = self.window.window_id
                self.columns = self.formal_columns_by_window[self.window_id]
                self.fingerprint = _day_fingerprint(
                    date=self.day,
                    phase=self.phase,
                    expected_codes=self.expected_codes,
                    universe_identity=self.universe_identity,
                    engine=self.active_engines[self.window_id],
                    formal_columns=self.columns,
                    train_artifact_mode=self.artifact_mode,
                    pair_scoring_mode=self.scoring_mode,
                    derived_bucket_count=self.bucket_count,
                    query_data_time_upper_bound=f"{self.day} {self.query_cutoff}",
                )
                self.shard = formal_panel_shard_path(
                    self.root, self.day, window_token=self.window.output_token
                )
                self.telemetry = formal_panel_telemetry_path(
                    self.root, self.day, window_token=self.window.output_token
                )
                if self.compress_day_manifests:
                    self.telemetry = self.telemetry.with_suffix(".json.gz")
                self.availability = formal_l2_availability_path(
                    self.root, self.day, window_token=self.window.output_token
                )
                self.availability_manifest = formal_l2_availability_manifest_path(
                    self.root, self.day, window_token=self.window.output_token
                )
                if self.resume and _completed_day_matches(
                    self.shard,
                    self.telemetry,
                    self.availability,
                    self.availability_manifest,
                    fingerprint=self.fingerprint,
                    expected_codes=self.expected_codes,
                    formal_columns=self.columns,
                    **({"object_publication": self.object_publication}
                       if self.object_publication is not None else {}),
                ):
                    self.skipped[self.window_id].append(self.day)
                    self.shard_paths[self.window_id].append(self.shard)
                    self.manifests[self.window_id].append(_day_manifest_record(
                        _read_json(self.telemetry), self.telemetry, self.retain_full_day_manifests))
                    continue
                self.contexts[self.window_id][self.day] = {
                    "expected_codes": self.expected_codes,
                    "universe": self.universe_identity,
                    "fingerprint": self.fingerprint,
                    "shard": self.shard,
                    "telemetry": self.telemetry,
                    "availability": self.availability,
                    "availability_manifest": self.availability_manifest,
                    **(
                        {
                            "quote_tick_daily_validation": (
                                self.quote_tick_daily_validations[self.day]
                            )
                        }
                        if self.day in self.quote_tick_daily_validations
                        else {}
                    ),
                }
            for self.label_spec in self.active_label_specs:
                self.family_id = self.label_spec.family_id
                if isinstance(self.label_spec, FormalLabelSpec):
                    assert self.formal_label_module is not None
                    self.label_cfg = self.formal_label_runtime["config"]
                    self.price_batch = self.formal_label_runtime["price_batch"]
                    self.label_fingerprint = self.formal_label_module._day_fingerprint(
                        date=self.day,
                        codes=self.expected_codes,
                        config_hash=self.label_cfg.config_hash,
                        price_batch_fingerprint=self.price_batch.fingerprint,
                        vwap_source="rqdata",
                        implementation_hash=self.formal_label_runtime[
                            "implementation_hash"
                        ],
                        audit_hash=self.formal_label_runtime["audit_hash"],
                    )
                    self.label_fingerprint.update(
                        {
                            "label_family_id": self.family_id,
                            "factor_window_id": self.label_spec.factor_window_id,
                            "label_spec_hash": self.label_spec.spec_hash,
                        }
                    )
                    self.label_fingerprint["fingerprint"] = (
                        self.formal_label_module._mapping_hash(self.label_fingerprint)
                    )
                    self.label_shard = formal_label_shard_path(self.root, self.day)
                    self.label_manifest_path = formal_label_shard_manifest_path(self.root, self.day)
                    self.label_complete = self.formal_label_module._completed_shard_matches(
                        self.label_shard,
                        self.label_manifest_path,
                        self.label_fingerprint,
                        len(self.expected_codes),
                    )
                elif isinstance(self.label_spec, IntradayLabelSpec):
                    assert self.intraday_label_module is not None
                    self.label_fingerprint = self.intraday_label_module._day_fingerprint(
                        date=self.day,
                        codes=self.expected_codes,
                        spec=self.label_spec,
                        code_revision=self.intraday_code_revision,
                    )
                    self.label_shard = self.intraday_label_module.intraday_label_shard_path(
                        self.root, self.family_id, self.day
                    )
                    self.label_manifest_path = (
                        self.intraday_label_module.intraday_label_shard_manifest_path(
                            self.root, self.family_id, self.day
                        )
                    )
                    self.label_complete = self.intraday_label_module._completed_shard_matches(
                        self.label_shard,
                        self.label_manifest_path,
                        expected=self.label_fingerprint,
                        expected_rows=len(self.expected_codes),
                        spec=self.label_spec,
                    )
                else:
                    raise TypeError(f"unsupported label spec: {type(self.label_spec)!r}")
                if self.resume and self.label_complete:
                    self.label_skipped[self.family_id].append(self.day)
                    self.label_shard_paths[self.family_id].append(self.label_shard)
                    self.label_manifests[self.family_id].append(
                        _read_json(self.label_manifest_path)
                    )
                    continue
                self.label_contexts[self.family_id][self.day] = {
                    "expected_codes": self.expected_codes,
                    "fingerprint": self.label_fingerprint,
                    "shard": self.label_shard,
                    "manifest": self.label_manifest_path,
                }
        self.universe_prepare_seconds = time.perf_counter() - self.universe_prepare_started
        self.telemetry_day_count = max(1, len(self.requested_dates))
        self.day_preflight_per_day = self.day_preflight_seconds / self.telemetry_day_count
        self.day_universe_prepare_per_day = self.universe_prepare_seconds / self.telemetry_day_count


    def _run_scheduler(self):
        self.panel_consumer_names = tuple(formal_panel_consumer_name(value) for value in self.windows)
        self.auto_label_consumer_names = tuple(
            (
                self.formal_label_module.CONSUMER_NAME
                if isinstance(value, FormalLabelSpec)
                else self.intraday_label_module.intraday_label_consumer_name(value)
            )
            for value in self.active_label_specs
        )
        self.label_names = self.auto_label_consumer_names + tuple(
            str(name) for name, _ in self.label_consumers
        )
        self.consumer_order = self.panel_consumer_names + self.label_names
        if len(set(self.consumer_order)) != len(self.consumer_order):
            raise ValueError("formal and label consumer names must be unique")
        self.derived_run_ids = {
            window.window_id: f"formal-{window.output_token}-{uuid4().hex}"
            for window in self.windows
        }
        self.progress_hot_root = _resolve_progress_hot_root(
            derived_scratch_root=self.scratch_root,
            output_root=self.root,
            run_id=f"formal-multi-{uuid4().hex}",
        )
        self.plan_days = tuple(
            day
            for day in self.requested_dates
            if (
                any(day in self.contexts[window.window_id] for window in self.windows)
                or any(
                    day in self.label_contexts[value.family_id]
                    for value in self.active_label_specs
                )
            )
        )
        self.scheduler_run = None
        self.finalized: dict[str, set[str]] = {
            window.window_id: set() for window in self.windows
        }
        self.labels_finalized: dict[str, set[str]] = {
            value.family_id: set() for value in self.active_label_specs
        }
        self.query_telemetry: dict[str, list[object]] = defaultdict(list)
        self.query_telemetry_lock = threading.Lock()
        if self.plan_days:
            from snapshot.query_plan import QueryPlan, append_query_telemetry
            self.QueryPlan = QueryPlan
            self.append_query_telemetry = append_query_telemetry

            self.l2_database = os.environ.get("SIRUI_DB_NAME", "l2").strip()
            if self.l2_database != "l2":
                raise ValueError(
                    "formal panel L2 extraction requires SIRUI_DB_NAME=l2, "
                    f"got {self.l2_database!r}"
                )

            def capture_query_telemetry(row: object) -> None:
                self.append_query_telemetry(row, output_root=self.root)
                with self.query_telemetry_lock:
                    self.query_telemetry[str(getattr(row, "date"))].append(row)
            self.capture_query_telemetry = capture_query_telemetry

            self.expected_codes_by_day = {
                day: next(
                    context["expected_codes"]
                    for context in (
                        *(
                            self.contexts[window.window_id][day]
                            for window in self.windows
                            if day in self.contexts[window.window_id]
                        ),
                        *(
                            self.label_contexts[value.family_id][day]
                            for value in self.active_label_specs
                            if day in self.label_contexts[value.family_id]
                        ),
                    )
                )
                for day in self.plan_days
            }
            self.plans = [
                (self.QueryPlan.for_research(
                    day, self.expected_codes_by_day[day], tables=("order", "trade", "cancel"),
                    data_time_intervals_by_table=_dated_query_intervals(day, self.query_wall_intervals),
                    columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
                    range_priority_codes=(self.range_priority_codes_by_date or {}).get(day, ()),
                ) if self.research_queries else self.QueryPlan.create(
                    day,
                    self.expected_codes_by_day[day],
                    priority_codes=_formal_stream_priority_codes(
                        self.root,
                        day,
                        self.expected_codes_by_day[day],
                        window_tokens=tuple(
                            window.output_token for window in self.windows
                        ),
                    ),
                    data_time_intervals_by_table=_dated_query_intervals(
                        day, self.query_wall_intervals
                    ),
                    columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
                    table_parallelism=FORMAL_L2_TABLE_PARALLELISM,
                ))
                for day in self.plan_days
            ]
            if self.priority_dates:
                from ..formal_factor_run_schedule import apply_plan_priority
                self.apply_plan_priority = apply_plan_priority
                self.plans = self.apply_plan_priority(self.plans, self.priority_dates, self.requested_dates)
            self.settings = self.settings_factory(
                extract_workers=self.worker_count,
                compute_workers=self.compute_workers,
                compute_queue_depth=self.compute_queue_depth,
                parser_threads_per_stream=self.parser_threads_per_stream,
                materialized_day_limit=self.materialized_day_limit,
                worker_internal_threads=self.worker_internal_threads,
            )
            self.scheduler = self.scheduler_factory(self.settings, telemetry_sink=self.capture_query_telemetry)
            self.bucket_pipelines = {}
            if self.streaming_day_bucket_bytes:
                from ..formal_day_buckets import DayBucketPipeline
                self.DayBucketPipeline = DayBucketPipeline
                if not hasattr(self.scheduler, "completed_code_sink") or self.scheduler.completed_code_sink is not None:
                    raise ValueError("streaming day publication requires an unused scheduler completion sink")
                def receive_completed_code(records, executor, *, extraction_finished):
                    for task in records:
                        if task.consumer not in self.panel_consumer_names or task.status != "done" or not task.payload:
                            continue
                        fragments = tuple(DerivedFragment.from_payload(value)
                            for value in task.payload.get("derived_fragments", ()))
                        if not fragments:
                            continue
                        window = self.windows[self.panel_consumer_names.index(task.consumer)]
                        key = (str(task.date), window.window_id)
                        if key not in self.bucket_pipelines:
                            self.bucket_pipelines[key] = self.DayBucketPipeline(output_root=self.root, scratch_root=self.scratch_root,
                                date=task.date, bucket_count=self.bucket_count, target_bytes=self.streaming_day_bucket_bytes,
                                scratch_hard_limit_bytes=_hot_scratch_limits()[1], window_token=window.output_token,
                                object_publication=self.object_publication)
                        self.bucket_pipelines[key].observe(fragments, executor, extraction_finished=extraction_finished)
                self.receive_completed_code = receive_completed_code
                self.scheduler.completed_code_sink = self.receive_completed_code
            for self.window, self.consumer_name in zip(self.windows, self.panel_consumer_names):
                self.handler = FormalPanelConsumer(
                    cfg=self.cfg,
                    replay_options=getattr(self.active_engines[self.window.window_id].config, 'replay_options', DEFAULT_REPLAY_OPTIONS),
                    sse_clock_profiles_by_date=self.sse_profiles,
                    sse_phase_statuses_by_date=self.sse_phase_statuses,
                    release_worker_memory=self.release_worker_memory,
                    worker_reclaim_threshold_bytes=self.worker_reclaim_threshold_bytes,
                    output_root=self.root,
                    preregister_path=Path(self.preregister_path),
                    feature_manifest_path=Path(self.feature_manifest_path) if self.feature_manifest_path else None,
                    scope_runtime_contrast=self.scope_runtime_contrast,
                    frozen_parameters_path=Path(
                        (
                            self.frozen_by_window[self.window.window_id]
                            if self.window.window_id in self.frozen_by_window
                            else DEFAULT_FORMAL_PARAMS_FROZEN
                        )
                    )
                    if (
                        self.frozen_by_window[self.window.window_id]
                        if self.window.window_id in self.frozen_by_window
                        else DEFAULT_FORMAL_PARAMS_FROZEN
                    )
                    is not None
                    else None,
                    phase=self.phase,
                    emit_progress=bool(self.emit_stock_day_progress),
                    train_artifact_mode=self.artifact_mode,
                    pair_scoring_mode=self.scoring_mode,
                    event_replay_mode=self.replay_mode,
                    response_execution_mode=self.response_mode,
                    stock_scoring_mode=self.stock_scoring_mode,
                    share_depth_replay=self.share_depth_replay,
                    order_audit_storage=self.order_audit_storage,
                    capture_exactness_evidence=bool(
                        self.capture_exactness_evidence
                    ),
                    derived_scratch_root=self.scratch_root,
                    derived_run_id=self.derived_run_ids[self.window.window_id],
                    profile_code=self.profile_code,
                    profile_date=self.profile_date,
                    profile_output=(
                        Path(self.profile_output) if self.profile_output is not None else None
                    ),
                    window_spec=self.window,
                    candidate_gate_config=getattr(
                        self.active_engines[self.window.window_id].config,
                        "candidate_gate_config",
                        self.gate_by_window.get(
                            self.window.window_id, CandidateGateConfig()
                        ),
                    ),
                    frozen_gate_bundle_hash=getattr(
                        self.active_engines[self.window.window_id].config,
                        "frozen_gate_bundle_hash",
                        self.bundle_hash_by_window.get(self.window.window_id, ""),
                    ),
                    frozen_calibration_replay_through_date=getattr(
                        self.active_engines[self.window.window_id].config,
                        "frozen_calibration_replay_through_date",
                        "",
                    ),
                )
                self.scheduler.register(
                    self.consumer_name,
                    _DateFilteredConsumer(
                        handler=self.handler,
                        active_dates=frozenset(self.contexts[self.window.window_id]),
                    ),
                )
            for self.label_spec, self.consumer_name in zip(
                self.active_label_specs, self.auto_label_consumer_names
            ):
                if isinstance(self.label_spec, FormalLabelSpec):
                    self.handler = self.formal_label_module.FormalLabelPriceConsumer(
                        emit_progress=bool(self.emit_stock_day_progress),
                        include_full_day_vwap=False,
                    )
                else:
                    self.handler = self.intraday_label_module.IntradayLabelPriceConsumer(
                        spec=self.label_spec,
                        emit_progress=bool(self.emit_stock_day_progress),
                    )
                self.scheduler.register(
                    self.consumer_name,
                    _DateFilteredConsumer(
                        handler=self.handler,
                        active_dates=frozenset(
                            self.label_contexts[self.label_spec.family_id]
                        ),
                    ),
                    depends_on_success_of=(
                        formal_panel_consumer_name(
                            self.spec_bundle.factor_windows[
                                self.label_spec.factor_window_id
                            ]
                        ),
                    ),
                )
            for self.name, self.consumer in self.label_consumers:
                self.scheduler.register(
                    str(self.name),
                    self.consumer,
                    depends_on_success_of=self.panel_consumer_names,
                )

            self.scheduler_manifest = (
                self.root
                / "formal_multiwindow"
                / FORMAL_MULTIWINDOW_RUNNER_SCHEMA_VERSION
                / "scheduler"
                / f"scheduler_{min(self.plan_days)}_{max(self.plan_days)}.jsonl"
            )

            def finalize_completed_day(date_record, day_tasks) -> None:
                return self._finalize_completed_day(date_record, day_tasks)
            self.finalize_completed_day = finalize_completed_day

            self.scheduler_run = _run_scheduler(
                self.scheduler,
                self.plans,
                manifest_path=self.scheduler_manifest,
                progress_hot_root=self.progress_hot_root,
                on_day_complete=self.finalize_completed_day,
            )


    def _assemble_result(self):
        self.date_records = (
            {str(record.date): record for record in self.scheduler_run.dates}
            if self.scheduler_run is not None
            else {}
        )
        for self.window in self.windows:
            self.window_id = self.window.window_id
            for self.day in self.contexts[self.window_id]:
                if self.day in self.finalized[self.window_id]:
                    continue
                self.record = self.date_records.get(self.day)
                if self.record is None or str(getattr(self.record, "status", "")) != "done":
                    self.failed[self.window_id].append(self.day)
                else:
                    self.failed[self.window_id].append(self.day)
        for self.label_spec in self.active_label_specs:
            self.family_id = self.label_spec.family_id
            for self.day in self.label_contexts[self.family_id]:
                if self.day in self.labels_finalized[self.family_id]:
                    continue
                self.label_failed[self.family_id].append(self.day)

        self.order = {day: index for index, day in enumerate(self.requested_dates)}
        self.window_runs: dict[str, FormalPanelRun] = {}
        for self.window in self.windows:
            self.window_id = self.window.window_id
            self.paired = sorted(
                zip(self.shard_paths[self.window_id], self.manifests[self.window_id]),
                key=lambda value: self.order[str(value[1]["date"])],
            )
            self.window_runs[self.window_id] = FormalPanelRun(
                dates=self.requested_dates,
                processed_dates=tuple(self.processed[self.window_id]),
                skipped_dates=tuple(self.skipped[self.window_id]),
                failed_dates=tuple(self.failed[self.window_id]),
                shard_paths=tuple(value[0] for value in self.paired),
                manifests=tuple(value[1] for value in self.paired),
                scheduler_run=self.scheduler_run,
            )

        self.label_runs: dict[str, FormalLabelFamilyRun] = {}
        for self.label_spec in self.active_label_specs:
            self.family_id = self.label_spec.family_id
            self.paired = sorted(
                zip(self.label_shard_paths[self.family_id], self.label_manifests[self.family_id]),
                key=lambda value: self.order[str(value[1]["date"])],
            )
            self.label_runs[self.family_id] = FormalLabelFamilyRun(
                dates=self.requested_dates,
                processed_dates=tuple(self.label_processed[self.family_id]),
                skipped_dates=tuple(self.label_skipped[self.family_id]),
                failed_dates=tuple(self.label_failed[self.family_id]),
                shard_paths=tuple(value[0] for value in self.paired),
                manifests=tuple(value[1] for value in self.paired),
            )

        self.complete_manifest_path: Path | None = None
        if not any(run.failed_dates for run in self.window_runs.values()) and not any(
            run.failed_dates for run in self.label_runs.values()
        ):
            self.complete_manifest_path = (
                self.root
                / "formal_multiwindow"
                / FORMAL_MULTIWINDOW_RUNNER_SCHEMA_VERSION
                / f"complete_{min(self.requested_dates)}_{max(self.requested_dates)}.json"
            )
            self.complete_payload = {
                "schema_version": FORMAL_MULTIWINDOW_RUNNER_SCHEMA_VERSION,
                "status": "success",
                "evaluation_config_hash": self.spec_bundle.config_hash,
                "evaluation_ids": list(self.selected_ids),
                "dates": list(self.requested_dates),
                "query_data_time_upper_bound": self.query_cutoff,
                "query_data_time_intervals": {
                    table: [
                        {
                            "start_inclusive": start,
                            "end_exclusive": end,
                        }
                        for start, end in intervals
                    ]
                    for table, intervals in self.query_wall_intervals.items()
                },
                "consumer_order": list(self.consumer_order),
                "raw_extraction_shared": True,
                "windows": {
                    window.window_id: {
                        "output_token": window.output_token,
                        "spec_hash": window.spec_hash,
                        "processed_dates": list(self.processed[window.window_id]),
                        "skipped_dates": list(self.skipped[window.window_id]),
                        "telemetry_paths": [
                            str(value["telemetry"])
                            for value in (
                                self.contexts[window.window_id].get(day, {})
                                for day in self.processed[window.window_id]
                            )
                        ],
                    }
                    for window in self.windows
                },
                "labels": {
                    label_spec.family_id: {
                        "schema_version": label_spec.schema_version,
                        "factor_window_id": label_spec.factor_window_id,
                        "spec_hash": label_spec.spec_hash,
                        "processed_dates": list(
                            self.label_processed[label_spec.family_id]
                        ),
                        "skipped_dates": list(
                            self.label_skipped[label_spec.family_id]
                        ),
                        "manifest_paths": [
                            str(
                                self.label_contexts[label_spec.family_id][day][
                                    "manifest"
                                ]
                            )
                            for day in self.label_processed[label_spec.family_id]
                        ],
                    }
                    for label_spec in self.active_label_specs
                },
                "created_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
            }
            _atomic_write_json(self.complete_payload, self.complete_manifest_path,
                object_publication=self.object_publication, staging_root=self.derived_scratch_root)

        return FormalMultiWindowRun(
            dates=self.requested_dates,
            window_runs=MappingProxyType(self.window_runs),
            query_data_time_upper_bound=self.query_cutoff,
            query_data_time_intervals=self.query_wall_intervals,
            consumer_order=self.consumer_order,
            scheduler_run=self.scheduler_run,
            label_runs=MappingProxyType(self.label_runs),
            complete_manifest_path=self.complete_manifest_path,
        )

    def _finalize_completed_day(self, date_record, day_tasks) -> None:
        day = str(date_record.date)
        for window, consumer_name in zip(self.windows, self.panel_consumer_names):
            window_id = window.window_id
            context = self.contexts[window_id].get(day)
            if context is None:
                continue
            callback_started = time.perf_counter()
            manifest = _finalize_formal_day(
                root=self.root,
                phase=self.phase,
                durable=self.durable,
                current_engine=self.active_engines[window_id],
                preflight_pair_execution=self.pair_plans[window_id],
                formal_columns=self.formal_columns_by_window[window_id],
                context=context,
                date_record=date_record,
                day_tasks=day_tasks,
                query_records=self.query_telemetry.get(day, ()),
                scheduler_settings=self.settings,
                day_preflight_seconds=self.day_preflight_per_day,
                day_universe_prepare_seconds=self.day_universe_prepare_per_day,
                derived_scratch_root=self.scratch_root,
                derived_bucket_count=self.bucket_count,
                derived_run_id=self.derived_run_ids[window_id],
                object_publication=self.object_publication,
                consumer_name=consumer_name,
                window_spec=window,
                query_data_time_upper_bound=f"{day} {self.query_cutoff}",
                publication_pipeline=self.bucket_pipelines.get((day, window_id)),
                query_data_time_intervals_by_table=_dated_query_intervals(
                    day, self.query_wall_intervals
                ),
            )
            callback_elapsed = time.perf_counter() - callback_started
            manifest["timing_seconds"]["day_callback"] = float(
                callback_elapsed
            )
            manifest["timing_seconds"]["day_commit"] = float(
                callback_elapsed
            )
            manifest["multi_window_execution"] = {
                "schema_version": FORMAL_MULTIWINDOW_RUNNER_SCHEMA_VERSION,
                "evaluation_config_hash": self.spec_bundle.config_hash,
                "evaluation_ids": list(self.selected_ids),
                "query_data_time_upper_bound": f"{day} {self.query_cutoff}",
                "query_data_time_intervals": _query_intervals_payload(
                    day, self.query_wall_intervals
                ),
                "raw_extraction_shared": True,
                "consumer_order": list(self.consumer_order),
                "window_consumer_index": self.consumer_order.index(consumer_name),
            }
            if self.day_manifest_ready is not None:
                self.day_manifest_ready(manifest)
            manifest_sha256 = _atomic_write_json(manifest, context["telemetry"],
                object_publication=self.object_publication, staging_root=self.derived_scratch_root)
            self.processed[window_id].append(day)
            self.shard_paths[window_id].append(context["shard"])
            self.manifests[window_id].append(_day_manifest_record(
                manifest, context["telemetry"], self.retain_full_day_manifests, file_sha256=manifest_sha256))
            self.finalized[window_id].add(day)

        for label_spec, consumer_name in zip(
            self.active_label_specs, self.auto_label_consumer_names
        ):
            family_id = label_spec.family_id
            context = self.label_contexts[family_id].get(day)
            if context is None:
                continue
            family_tasks = [
                task
                for task in day_tasks
                if str(getattr(task, "consumer", "")) == consumer_name
            ]
            failed_tasks = [
                task
                for task in family_tasks
                if str(getattr(task, "status", "")) == "failed"
            ]
            if failed_tasks:
                sample = failed_tasks[0]
                raise RuntimeError(
                    f"label consumer failed for {day} {sample.code}: "
                    f"{sample.error}"
                )
            payloads = {
                str(task.code): task.payload
                for task in family_tasks
                if str(getattr(task, "status", "")) == "done"
                and isinstance(getattr(task, "payload", None), Mapping)
                and not task.payload.get("resume_skipped")
            }
            if isinstance(label_spec, FormalLabelSpec):
                labels, label_manifest = (
                    self.formal_label_module.finalize_formal_label_day(
                        output_root=self.root,
                        date=day,
                        expected_codes=context["expected_codes"],
                        payloads=payloads,
                        price_batch=self.formal_label_runtime["price_batch"],
                        vwap_source="rqdata",
                        config_hash=self.formal_label_runtime["config"].config_hash,
                        fingerprint=context["fingerprint"],
                        label_spec=label_spec,
                        write=False,
                    )
                )
            else:
                labels, label_manifest = (
                    self.intraday_label_module.finalize_intraday_label_day(
                        output_root=self.root,
                        date=day,
                        expected_codes=context["expected_codes"],
                        payloads=payloads,
                        spec=label_spec,
                        code_revision=self.intraday_code_revision,
                        query_data_time_upper_bound=f"{day} {self.query_cutoff}",
                        write=False,
                    )
                )
                label_manifest = {
                    **context["fingerprint"],
                    **label_manifest,
                }
            label_manifest["multi_window_execution"] = {
                "schema_version": FORMAL_MULTIWINDOW_RUNNER_SCHEMA_VERSION,
                "evaluation_config_hash": self.spec_bundle.config_hash,
                "evaluation_ids": list(self.selected_ids),
                "query_data_time_upper_bound": f"{day} {self.query_cutoff}",
                "query_data_time_intervals": _query_intervals_payload(
                    day, self.query_wall_intervals
                ),
                "raw_extraction_shared": True,
                "consumer_order": list(self.consumer_order),
                "label_consumer_index": self.consumer_order.index(consumer_name),
            }
            _atomic_write_parquet(labels, context["shard"])
            label_manifest["parquet_sha256"] = _sha256_file(
                context["shard"]
            )
            _atomic_write_json(label_manifest, context["manifest"])
            self.label_processed[family_id].append(day)
            self.label_shard_paths[family_id].append(context["shard"])
            self.label_manifests[family_id].append(label_manifest)
            self.labels_finalized[family_id].add(day)

        if self.day_finalizer is not None:
            # The scheduler releases day payloads after this callback returns.
            self.day_finalizer(date_record, day_tasks, self.settings)
