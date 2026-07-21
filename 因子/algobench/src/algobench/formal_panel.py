"""Resumable full-sample orchestration for the formal 09:30--10:30 panel.

This module is an orchestration layer only.  It reuses accepted company Doris
L1 reference caches, the one-plan-per-date snapshot scheduler, and the formal
single-replay engine.  It never opens Doris directly and never uses RQData.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Callable, Mapping, Sequence

import pandas as pd
import pyarrow.parquet as pq

from .config import BenchConfig
from .formal_artifact_commit import (
    ARTIFACT_COMMIT_PHASE_FIELDS,
    COMMIT_SCHEMA_VERSION,
    SUPPORTED_COMMIT_SCHEMA_VERSIONS,
    ArtifactCommitTelemetry,
    begin_artifact_generation,
)
from .formal_artifact_graph import Artifact, persisted_artifacts
from .formal_artifact_compaction import (
    DEFAULT_ARTIFACT_BUCKET_COUNT,
    DailyArtifactCompactor,
)
from .formal_calibration_sufficient import (
    CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
    CalibrationSufficientResult,
    read_calibration_sufficient,
    write_calibration_sufficient,
    write_calibration_sufficient_component,
)
from .formal_day_artifacts import (
    DayArtifactGeneration,
    PendingArtifactDescriptor,
    begin_day_artifact_generation,
    commit_day_artifacts,
    day_artifact_manifest_matches,
    resolve_day_artifact_paths,
)
from .formal_engine import (
    EngineConfig,
    FormalFactorEngine,
    PAIR_MODE_COMBINATIONS,
    PreregisterCatalog,
    SHARED_ARTIFACT_PHASES,
)
from .formal_pairing import (
    PAIR_CANDIDATE_BASE_COLUMNS,
    PAIR_CANDIDATE_DERIVED_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PairCandidateBuildTarget,
    PairCandidateStore,
    read_pair_candidate_store,
    write_pair_candidates,
)
from .formal_pair_stream import PairCandidateStreamSummary
from .formal_placebo import (
    read_placebo_sufficient,
    write_placebo_sufficient,
    write_placebo_sufficient_components,
)
from .historical_baselines import load_hist_baseline_bundle
from .paths import (
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    DEFAULT_FORMAL_PARAMS_FROZEN,
    DEFAULT_OUTPUT_ROOT,
    formal_day_artifact_root,
    formal_l2_availability_manifest_path,
    formal_l2_availability_path,
    formal_calibration_pair_sufficient_root,
    formal_pair_candidate_root,
    formal_placebo_sufficient_root,
    formal_panel_root,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
)


FORMAL_PANEL_CONSUMER_NAME = "formal_panel_win0930_1030"
FORMAL_PANEL_RUNNER_SCHEMA_VERSION = "formal_panel_runner_v2"
FORMAL_L2_AVAILABILITY_SCHEMA_VERSION = "formal_l2_availability_v1"
UNIVERSE_VERSION = "doris_l1_instruments_szse_cs_pit_v2"
L2_TABLES = ("order", "trade", "cancel")
L2_PROVIDER = "Apache Doris"
L2_SOURCE_GATEWAY = "lv2_snapshot_workspace/src/snapshot/io.py"
RESEARCH_START = "2020-01-02"
RESEARCH_END = "2026-07-01"
TRAIN_ARTIFACT_MODES = ("full", "shadow", "sufficient")
PAIR_SCORING_MODES = ("store", "shadow", "stream")
PHASE_BOUNDS: Mapping[str, tuple[str, str]] = {
    "all": (RESEARCH_START, RESEARCH_END),
    "train": ("2020-01-02", "2022-12-31"),
    "validation": ("2023-01-01", "2024-12-31"),
    "holdout": ("2025-01-01", "2026-07-01"),
}

_PAIR_CANDIDATE_COUNTER_FIELDS = (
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
    "pair_replacement_id_collect",
    *(f"pair_commit_{phase}" for phase in ARTIFACT_COMMIT_PHASE_FIELDS),
    "placebo_anchor_encode",
    "placebo_anchor_write",
    "placebo_order_encode",
    "placebo_order_write",
    "placebo_manifest_write",
    "placebo_data_finalize",
    "placebo_component_close",
    "placebo_control",
    "placebo_generation_prepare",
    "placebo_post_write_cleanup",
    *(f"placebo_commit_{phase}" for phase in ARTIFACT_COMMIT_PHASE_FIELDS),
    *(
        f"placebo_manifest_commit_{phase}"
        for phase in ARTIFACT_COMMIT_PHASE_FIELDS
    ),
    "pair_external_finalize_residual",
    "pair_external_finalize_residual_ratio",
    "placebo_manifest_write_residual",
    "placebo_manifest_write_residual_ratio",
    "placebo_write_residual",
    "placebo_write_residual_ratio",
    "pair_finalize_write",
    "placebo_write",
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


def _expected_day_artifact_names(
    *,
    durable: Sequence[Artifact],
    phase: str,
    train_artifact_mode: str,
) -> tuple[str, ...]:
    names: list[str] = []
    if Artifact.PAIRS in durable and train_artifact_mode in {"full", "shadow"}:
        names.append("pair_candidates")
    if (
        Artifact.PAIRS in durable
        and phase in {"train", "all"}
        and train_artifact_mode in {"shadow", "sufficient"}
    ):
        names.append("calibration_sufficient")
    if Artifact.PLACEBO in durable:
        names.extend(("placebo_anchors", "placebo_orders"))
    return tuple(names)


@dataclass(frozen=True)
class FormalPanelRun:
    dates: tuple[str, ...]
    processed_dates: tuple[str, ...]
    skipped_dates: tuple[str, ...]
    failed_dates: tuple[str, ...]
    shard_paths: tuple[Path, ...]
    manifests: tuple[dict[str, object], ...]
    scheduler_run: object | None


def _pair_candidate_telemetry(store: object) -> dict[str, object]:
    """Project builder counters into the stable stock-day payload contract."""

    if isinstance(store, (PairCandidateStore, PairCandidateStreamSummary)):
        stats = store.stats
        persisted = isinstance(store, PairCandidateStore)
        return {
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
            "pair_candidate_store_mode": "parquet" if persisted else "stream",
            "pair_candidate_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "pair_candidate_persisted_column_count": (
                len(PAIR_CANDIDATE_BASE_COLUMNS) if persisted else 0
            ),
            "pair_candidate_derived_column_count": (
                len(PAIR_CANDIDATE_DERIVED_COLUMNS) if persisted else 0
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
            "pair_candidate_batch_row_bound": int(
                store.batch_size if persisted else 250_000
            ),
        }
    # Test doubles and legacy no-data callers may still expose an empty frame.
    if store is None or (isinstance(store, pd.DataFrame) and store.empty):
        return {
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
            "pair_candidate_store_mode": "parquet",
            "pair_candidate_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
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
        }
    raise TypeError(
        "pair candidate telemetry requires a store or stream summary"
    )


def _pair_shadow_gate(result: object) -> dict[str, object]:
    sink_results = tuple(getattr(result, "pair_sink_results", ()))
    calibration_result = next(
        (
            value
            for value in sink_results
            if isinstance(value, CalibrationSufficientResult)
        ),
        None,
    )
    reduction_result = getattr(result, "pair_reduction_result", None)
    summary_fingerprint = getattr(
        getattr(result, "pair_summary", None), "logical_fingerprint", None
    )
    gate = {
        "candidate_fingerprint": summary_fingerprint,
        "calibration_stream_fingerprint": getattr(
            calibration_result, "stream_fingerprint", None
        ),
        "calibration_selected_rows_fingerprint": getattr(
            calibration_result, "selected_rows_fingerprint", None
        ),
        "reducer_stream_fingerprint": getattr(
            reduction_result, "stream_fingerprint", None
        ),
        "reducer_output_fingerprint": getattr(
            reduction_result, "output_fingerprint", None
        ),
    }
    gate["p2_pass"] = bool(
        gate["calibration_stream_fingerprint"] == summary_fingerprint
        and gate["calibration_selected_rows_fingerprint"]
    )
    gate["p3_pass"] = bool(
        gate["reducer_stream_fingerprint"] == summary_fingerprint
        and gate["reducer_output_fingerprint"]
    )
    return gate


def _pair_candidate_fingerprint(result: object) -> str:
    summary_fingerprint = getattr(
        getattr(result, "pair_summary", None), "logical_fingerprint", None
    )
    if not summary_fingerprint:
        raise ValueError("pair stream summary is missing its logical fingerprint")
    return str(summary_fingerprint)


def _p1_artifact_equivalence(result: object) -> bool | None:
    store = getattr(result, "pair_candidates", None)
    if store is None:
        return None
    return bool(
        getattr(store, "_logical_fingerprint", None)
        == _pair_candidate_fingerprint(result)
    )


def _pair_candidate_payload_for_day(
    payload: Mapping[str, object],
    *,
    code: str,
) -> dict[str, object]:
    required = {
        *_PAIR_CANDIDATE_COUNTER_FIELDS,
        "pair_candidate_build_seconds",
        "pair_candidate_store_mode",
        "pair_candidate_schema_version",
        "pair_candidate_persisted_column_count",
        "pair_candidate_derived_column_count",
    }
    missing = sorted(required.difference(payload))
    if missing:
        raise KeyError(f"missing fields {missing}")
    projected = {"code": str(code)}
    for name in _PAIR_CANDIDATE_COUNTER_FIELDS:
        value = int(payload[name])
        if value < 0:
            raise ValueError(f"{name} must be non-negative")
        projected[name] = value
    build_seconds = float(payload["pair_candidate_build_seconds"])
    if build_seconds < 0:
        raise ValueError("pair_candidate_build_seconds must be non-negative")
    projected.update(
        {
            "pair_candidate_build_seconds": build_seconds,
            "pair_candidate_store_mode": str(
                payload["pair_candidate_store_mode"]
            ),
            "pair_candidate_schema_version": str(
                payload["pair_candidate_schema_version"]
            ),
            "pair_candidate_persisted_column_count": int(
                payload["pair_candidate_persisted_column_count"]
            ),
            "pair_candidate_derived_column_count": int(
                payload["pair_candidate_derived_column_count"]
            ),
        }
    )
    if projected["pair_candidate_store_mode"] not in {"parquet", "stream"}:
        raise ValueError("pair_candidate_store_mode must be parquet or stream")
    if (
        projected["pair_candidate_schema_version"]
        != PAIR_CANDIDATE_SCHEMA_VERSION
    ):
        raise ValueError("pair candidate schema must be pair_candidates_v2")
    return projected


def _aggregate_pair_candidate_telemetry(
    stocks: Sequence[Mapping[str, object]],
) -> dict[str, object]:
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
    return {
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
        "pair_candidate_store_mode": "parquet",
        "pair_candidate_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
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


@dataclass(frozen=True)
class FormalPanelConsumer:
    """Picklable stock-day consumer backed by one cached engine per worker."""

    cfg: BenchConfig
    output_root: Path
    preregister_path: Path = DEFAULT_FORMAL_FACTOR_PREREGISTER
    frozen_parameters_path: Path = DEFAULT_FORMAL_PARAMS_FROZEN
    phase: str = "all"
    emit_progress: bool = False
    train_artifact_mode: str = "full"
    train_artifact_approval_id: str = ""
    pair_scoring_mode: str = "store"
    artifact_bucket_count: int = DEFAULT_ARTIFACT_BUCKET_COUNT
    inject_worker_failure_code: str = ""
    day_artifact_generations: tuple[DayArtifactGeneration, ...] = ()

    def __post_init__(self) -> None:
        mode = str(self.train_artifact_mode).strip().lower()
        if mode not in TRAIN_ARTIFACT_MODES:
            raise ValueError(
                "train_artifact_mode must be one of: "
                + ", ".join(TRAIN_ARTIFACT_MODES)
            )
        object.__setattr__(self, "train_artifact_mode", mode)
        object.__setattr__(
            self,
            "train_artifact_approval_id",
            str(self.train_artifact_approval_id).strip(),
        )
        scoring_mode = str(self.pair_scoring_mode).strip().lower()
        if scoring_mode not in PAIR_SCORING_MODES:
            raise ValueError(
                "pair_scoring_mode must be one of: "
                + ", ".join(PAIR_SCORING_MODES)
            )
        object.__setattr__(self, "pair_scoring_mode", scoring_mode)
        if (mode, scoring_mode) not in PAIR_MODE_COMBINATIONS:
            raise ValueError(
                "unsupported train artifact/pair scoring mode combination: "
                f"{mode}/{scoring_mode}"
            )
        bucket_count = int(self.artifact_bucket_count)
        if bucket_count <= 0:
            raise ValueError("artifact_bucket_count must be positive")
        object.__setattr__(self, "artifact_bucket_count", bucket_count)
        failure_code = str(self.inject_worker_failure_code).strip()
        if failure_code:
            failure_code = assert_szse_codes(
                (failure_code,), label="injected worker failure code"
            )[0]
        object.__setattr__(self, "inject_worker_failure_code", failure_code)
        dates = [generation.date for generation in self.day_artifact_generations]
        if len(dates) != len(set(dates)):
            raise ValueError("day artifact generations must have unique dates")

    def _day_generation(self, date: str) -> DayArtifactGeneration | None:
        return next(
            (
                generation
                for generation in self.day_artifact_generations
                if generation.date == str(date)
            ),
            None,
        )

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput

        if self.inject_worker_failure_code == str(item.code):
            raise RuntimeError(
                f"intentional worker failure injection for {item.date} {item.code}"
            )

        from .data import events_from_tables

        worker_started = time.perf_counter()
        durable = persisted_artifacts(self.phase)
        validation_started = time.perf_counter()
        assert_szse_codes((item.code,), label="formal scheduler task")
        for table, frame in (
            ("order", item.order),
            ("trade", item.trade),
            ("cancel", item.cancel),
        ):
            assert_szse_extracted_frame(
                frame, expected_code=item.code, table=table
            )
        input_validation_seconds = time.perf_counter() - validation_started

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
            assert_szse_codes(
                events["code"].astype(str).unique(),
                label="post-extraction formal events",
        )
        event_seconds = time.perf_counter() - event_started

        engine = _cached_engine(
            str(Path(self.output_root).resolve()),
            str(Path(self.preregister_path).resolve()),
            str(Path(self.frozen_parameters_path).resolve()),
            self.phase,
            self.train_artifact_mode,
            self.train_artifact_approval_id,
            self.pair_scoring_mode,
            self.artifact_bucket_count,
        )
        baseline_started = time.perf_counter()
        historical_baselines = load_hist_baseline_bundle(
            self.output_root,
            date=item.date,
            code=item.code,
        )
        baseline_lookup_seconds = time.perf_counter() - baseline_started
        day_generation = self._day_generation(item.date)
        pair_root = (
            formal_pair_candidate_root(self.output_root, item.code, item.date)
            if day_generation is None
            else None
        )
        pair_commit_telemetry = ArtifactCommitTelemetry()
        pair_generation = (
            begin_artifact_generation(
                pair_root,
                telemetry=pair_commit_telemetry,
            )
            if pair_root is not None
            else None
        )
        pair_path = (
            pair_generation.component_path("components.parquet")
            if pair_generation is not None
            else day_generation.pair_path(item.code)
        )
        pair_target = PairCandidateBuildTarget(
            path=pair_path,
            is_uncommitted_unique_component=True,
            artifact_commit_telemetry=pair_commit_telemetry,
        )
        result = engine.run_stock_day(
            events,
            code=item.code,
            date=item.date,
            historical_baselines=historical_baselines,
            pair_candidate_staging_path=pair_target,
        )
        artifact_paths: list[str] = []
        pending_artifacts: list[PendingArtifactDescriptor] = []
        pair_finalize_seconds = 0.0
        pair_commit_phase_seconds = {
            phase: 0.0 for phase in ARTIFACT_COMMIT_PHASE_FIELDS
        }
        persist_full_pairs = self.train_artifact_mode in {"full", "shadow"}
        if (
            result.pair_candidates is not None
            and Artifact.PAIRS in durable
            and persist_full_pairs
        ):
            if day_generation is not None:
                receipt = result.pair_candidates._closed_component
                if receipt is None:
                    raise ValueError("pair component is missing its close receipt")
                receipt = replace(
                    receipt,
                    relative_path=pair_path.relative_to(
                        day_generation.generation_root
                    ).as_posix(),
                )
                pending_artifacts.append(
                    day_generation.pending(
                        artifact="pair_candidates",
                        code=item.code,
                        receipt=receipt,
                    )
                )
            else:
                pair_finalize_started = time.perf_counter()
                commit_before = asdict(pair_commit_telemetry)
                assert pair_root is not None
                pair_manifest = write_pair_candidates(
                    result.pair_candidates,
                    pair_root,
                    artifact_commit_telemetry=pair_commit_telemetry,
                )
                pair_finalize_seconds = time.perf_counter() - pair_finalize_started
                pair_commit_phase_seconds = {
                    phase: float(getattr(pair_commit_telemetry, phase))
                    - float(commit_before[phase])
                    for phase in ARTIFACT_COMMIT_PHASE_FIELDS
                }
                artifact_paths.append(str(pair_manifest))
        calibration_result = next(
            (
                value
                for value in result.pair_sink_results
                if isinstance(value, CalibrationSufficientResult)
            ),
            None,
        )
        if calibration_result is not None:
            if day_generation is not None:
                calibration_path = day_generation.calibration_path(item.code)
                receipt = write_calibration_sufficient_component(
                    calibration_path,
                    calibration_result,
                    relative_path=calibration_path.relative_to(
                        day_generation.scratch_root
                    ).as_posix(),
                )
                pending_artifacts.append(
                    day_generation.pending(
                        artifact="calibration_sufficient",
                        code=item.code,
                        receipt=receipt,
                        is_scratch=True,
                    )
                )
            else:
                calibration_root = formal_calibration_pair_sufficient_root(
                    self.output_root, item.code, item.date
                )
                calibration_manifest = write_calibration_sufficient(
                    begin_artifact_generation(calibration_root),
                    calibration_result,
                    date=item.date,
                    code=item.code,
                )
                artifact_paths.append(str(calibration_manifest))
        pair_control = result.pair_candidates or result.pair_summary
        pair_telemetry = _pair_candidate_telemetry(pair_control)
        pair_candidate_fingerprint = _pair_candidate_fingerprint(result)
        p1_artifact_equivalence_pass = _p1_artifact_equivalence(result)
        pair_stats = getattr(pair_control, "stats", None)
        shadow_gate = (
            _pair_shadow_gate(result)
            if self.pair_scoring_mode == "shadow"
            else {"p2_pass": True, "p3_pass": True}
        )
        artifact_retained_bytes = {
            str(name): int(value)
            for name, value in getattr(
                result, "retained_bytes_by_artifact", {}
            ).items()
        }
        artifact_retained_bytes.setdefault("compaction_buffer_bytes", 0)
        placebo_root = (
            formal_placebo_sufficient_root(self.output_root, item.code, item.date)
            if day_generation is None
            else None
        )
        placebo_write_seconds = 0.0
        placebo_write_telemetry = {
            phase: 0.0
            for phase in (
                "placebo_anchor_encode",
                "placebo_anchor_write",
                "placebo_order_encode",
                "placebo_order_write",
                "placebo_manifest_write",
                "placebo_data_finalize",
                "placebo_component_close",
                "placebo_control",
                "placebo_generation_prepare",
                "placebo_post_write_cleanup",
                *(
                    f"placebo_commit_{name}"
                    for name in ARTIFACT_COMMIT_PHASE_FIELDS
                ),
                *(
                    f"placebo_manifest_commit_{name}"
                    for name in ARTIFACT_COMMIT_PHASE_FIELDS
                ),
            )
        }
        if result.placebo_sufficient is not None and Artifact.PLACEBO in durable:
            placebo_started = time.perf_counter()
            if day_generation is not None:
                anchors_path = day_generation.placebo_anchor_path(item.code)
                orders_path = day_generation.placebo_order_path(item.code)
                anchors_receipt, orders_receipt, _ = (
                    write_placebo_sufficient_components(
                        result.placebo_sufficient,
                        anchors_path=anchors_path,
                        orders_path=orders_path,
                        anchors_relative_path=anchors_path.relative_to(
                            day_generation.scratch_root
                        ).as_posix(),
                        orders_relative_path=orders_path.relative_to(
                            day_generation.scratch_root
                        ).as_posix(),
                        telemetry=placebo_write_telemetry,
                    )
                )
                pending_artifacts.extend(
                    (
                        day_generation.pending(
                            artifact="placebo_anchors",
                            code=item.code,
                            receipt=anchors_receipt,
                            is_scratch=True,
                        ),
                        day_generation.pending(
                            artifact="placebo_orders",
                            code=item.code,
                            receipt=orders_receipt,
                            is_scratch=True,
                        ),
                    )
                )
                placebo_paths = ()
            else:
                assert placebo_root is not None
                placebo_paths = write_placebo_sufficient(
                    result.placebo_sufficient,
                    placebo_root,
                    telemetry=placebo_write_telemetry,
                )
            placebo_write_seconds = time.perf_counter() - placebo_started
            artifact_paths.extend(str(path) for path in placebo_paths)
        if result.pair_candidates is not None:
            result.pair_candidates.close(
                remove_owned_staging=(
                    Artifact.PAIRS not in durable or not persist_full_pairs
                )
            )
        elif pair_generation is not None:
            _discard_empty_generation(pair_generation.generation_root)
        engine_phases = dict(getattr(result, "phase_seconds", {}))
        pair_finalize_residual = max(
            0.0,
            float(pair_finalize_seconds)
            - sum(pair_commit_phase_seconds.values()),
        )
        placebo_manifest_subtotal = sum(
            float(
                placebo_write_telemetry.get(
                    f"placebo_manifest_commit_{phase}",
                    0.0,
                )
            )
            for phase in ARTIFACT_COMMIT_PHASE_FIELDS
        )
        placebo_manifest_seconds = float(
            placebo_write_telemetry.get("placebo_manifest_write", 0.0)
        )
        placebo_manifest_residual = max(
            0.0,
            placebo_manifest_seconds - placebo_manifest_subtotal,
        )
        placebo_top_level_phases = (
            "placebo_generation_prepare",
            "placebo_anchor_encode",
            "placebo_anchor_write",
            "placebo_order_encode",
            "placebo_order_write",
            "placebo_data_finalize",
            "placebo_component_close",
            "placebo_control",
            "placebo_manifest_write",
            "placebo_post_write_cleanup",
        )
        placebo_write_residual = max(
            0.0,
            float(placebo_write_seconds)
            - sum(
                float(placebo_write_telemetry.get(phase, 0.0))
                for phase in placebo_top_level_phases
            ),
        )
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
            "pair_replacement_id_collect": float(
                getattr(pair_stats, "replacement_id_collect_seconds", 0.0)
            ),
            **{
                f"pair_commit_{phase}": float(seconds)
                for phase, seconds in pair_commit_phase_seconds.items()
            },
            **{
                phase: float(seconds)
                for phase, seconds in placebo_write_telemetry.items()
            },
            "pair_finalize_write": float(pair_finalize_seconds),
            "placebo_write": float(placebo_write_seconds),
            "pair_external_finalize_residual": pair_finalize_residual,
            "pair_external_finalize_residual_ratio": (
                pair_finalize_residual / pair_finalize_seconds
                if pair_finalize_seconds > 0.0
                else 0.0
            ),
            "placebo_manifest_write_residual": placebo_manifest_residual,
            "placebo_manifest_write_residual_ratio": (
                placebo_manifest_residual / placebo_manifest_seconds
                if placebo_manifest_seconds > 0.0
                else 0.0
            ),
            "placebo_write_residual": placebo_write_residual,
            "placebo_write_residual_ratio": (
                placebo_write_residual / placebo_write_seconds
                if placebo_write_seconds > 0.0
                else 0.0
            ),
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
        return ConsumerOutput(
            artifact_paths=tuple(artifact_paths),
            pending_artifacts=tuple(pending_artifacts),
            payload={
                "row": result.row,
                "factor_telemetry": tuple(asdict(value) for value in result.telemetry),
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
                "pending_artifacts": tuple(pending_artifacts),
                "train_artifact_mode": self.train_artifact_mode,
                "train_artifact_schema": (
                    CALIBRATION_SUFFICIENT_SCHEMA_VERSION
                    if calibration_result is not None
                    else PAIR_CANDIDATE_SCHEMA_VERSION
                ),
                "train_artifact_approval_status": (
                    "safe_default_full"
                    if self.train_artifact_mode == "full"
                    else "explicit_nondefault_approved"
                    if self.train_artifact_approval_id
                    else "explicit_nondefault_pending_default_approval"
                ),
                "train_artifact_approval_id": self.train_artifact_approval_id,
                "pair_scoring_mode": self.pair_scoring_mode,
                "pair_candidate_fingerprint": pair_candidate_fingerprint,
                "p1_artifact_equivalence_pass": p1_artifact_equivalence_pass,
                "pair_reduction_counts": dict(
                    getattr(result, "pair_reduction_counts", {})
                ),
                "pair_shadow_gate": shadow_gate,
                "retained_bytes_by_cache": dict(
                    getattr(result, "retained_bytes_by_cache", {})
                ),
                "retained_bytes_by_artifact": artifact_retained_bytes,
                **artifact_retained_bytes,
                **pair_telemetry,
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


@lru_cache(maxsize=None)
def _cached_engine(
    output_root: str,
    preregister_path: str,
    frozen_parameters_path: str,
    phase: str,
    train_artifact_mode: str = "full",
    train_artifact_approval_id: str = "",
    pair_scoring_mode: str = "store",
    artifact_bucket_count: int = DEFAULT_ARTIFACT_BUCKET_COUNT,
) -> FormalFactorEngine:
    from .formal_scorers import build_formal_scorer_registry

    return FormalFactorEngine(
        catalog=PreregisterCatalog.from_path(
            preregister_path,
            frozen_parameters_path=frozen_parameters_path,
        ),
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=Path(output_root),
            phase=phase,
            train_artifact_mode=train_artifact_mode,
            train_artifact_approval_id=train_artifact_approval_id,
            pair_scoring_mode=pair_scoring_mode,
            artifact_bucket_count=artifact_bucket_count,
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


def assert_szse_extracted_frame(
    frame: pd.DataFrame,
    *,
    expected_code: str,
    table: str,
) -> None:
    """Second-line assertion applied after the existing Doris gateway returns."""

    expected = assert_szse_codes(
        (expected_code,), label="post-extraction expected code"
    )[0]
    if frame.empty:
        return
    if "code" not in frame.columns:
        raise ValueError(f"post-extraction {table} frame is missing code")
    observed = assert_szse_codes(
        frame["code"].astype(str).unique(),
        label=f"post-extraction {table}",
    )
    unexpected = sorted(set(observed).difference({expected}))
    if unexpected:
        raise ValueError(
            f"post-extraction {table} contains rows outside task {expected}: {unexpected[:10]}"
        )


def resolve_phase_bounds(start: str, end: str, phase: str) -> tuple[str, str]:
    if phase not in PHASE_BOUNDS:
        raise ValueError(f"phase must be one of {sorted(PHASE_BOUNDS)}, got {phase!r}")
    start_day = _normalise_date(start)
    end_day = _normalise_date(end)
    if not start_day or not end_day or start_day > end_day:
        raise ValueError(f"invalid formal panel range: {start!r} to {end!r}")
    phase_start, phase_end = PHASE_BOUNDS[phase]
    resolved = max(start_day, phase_start), min(end_day, phase_end)
    if resolved[0] > resolved[1]:
        raise ValueError(
            f"requested range {start_day}..{end_day} does not overlap phase {phase}"
        )
    return resolved


def run_formal_panel(
    cfg: BenchConfig,
    *,
    start: str = RESEARCH_START,
    end: str = RESEARCH_END,
    workers: int = 2,
    compute_workers: int | None = 16,
    compute_queue_depth: int = 32,
    parser_threads_per_stream: int = 4,
    materialized_day_limit: int = 2,
    worker_internal_threads: int = 1,
    resume: bool = False,
    phase: str = "all",
    output_root: str | Path | None = None,
    dates: Sequence[str] | None = None,
    codes: Sequence[str] | None = None,
    universe_loader: Callable[[BenchConfig, Sequence[str]], pd.DataFrame] | None = None,
    date_loader: Callable[..., Sequence[str]] | None = None,
    scheduler_factory=None,
    settings_factory=None,
    engine: FormalFactorEngine | None = None,
    extra_consumers: Sequence[tuple[str, object]] = (),
    emit_stock_day_progress: bool = False,
    train_artifact_mode: str = "full",
    train_artifact_approval_id: str | None = None,
    pair_scoring_mode: str = "store",
    artifact_bucket_count: int = DEFAULT_ARTIFACT_BUCKET_COUNT,
    inject_worker_failure_code: str | None = None,
) -> FormalPanelRun:
    """Run missing whole-day shards with one explicit SZSE plan per date."""

    preflight_started = time.perf_counter()
    start_day, end_day = resolve_phase_bounds(start, end, phase)
    worker_count = int(workers)
    if worker_count <= 0:
        raise ValueError("workers must be positive")
    root = Path(output_root or DEFAULT_OUTPUT_ROOT).expanduser().resolve()
    durable = persisted_artifacts(phase)
    artifact_mode = str(train_artifact_mode).strip().lower()
    approval_id = str(train_artifact_approval_id or "").strip()
    if artifact_mode not in TRAIN_ARTIFACT_MODES:
        raise ValueError(
            "train_artifact_mode must be one of: "
            + ", ".join(TRAIN_ARTIFACT_MODES)
        )
    scoring_mode = str(pair_scoring_mode).strip().lower()
    if scoring_mode not in PAIR_SCORING_MODES:
        raise ValueError(
            "pair_scoring_mode must be one of: " + ", ".join(PAIR_SCORING_MODES)
        )
    bucket_count = int(artifact_bucket_count)
    if bucket_count <= 0:
        raise ValueError("artifact_bucket_count must be positive")
    failure_code = str(inject_worker_failure_code or "").strip()
    if failure_code:
        failure_code = assert_szse_codes(
            (failure_code,), label="injected worker failure code"
        )[0]

    if date_loader is None:
        from .formal_reference import load_formal_dates as date_loader
    if universe_loader is None:
        from .formal_reference import load_formal_universe as universe_loader
    if scheduler_factory is None or settings_factory is None:
        from .paths import ensure_reuse_paths

        ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
        from snapshot.scheduler import DailyScheduler, SchedulerSettings

        scheduler_factory = scheduler_factory or DailyScheduler
        settings_factory = settings_factory or SchedulerSettings.from_env

    if dates is None:
        requested_dates = tuple(
            sorted(
                dict.fromkeys(
                    str(day)
                    for day in date_loader(
                        cfg, start_date=start_day, end_date=end_day
                    )
                )
            )
        )
    else:
        requested_dates = tuple(
            sorted(
                dict.fromkeys(
                    day
                    for day in (_normalise_date(value) for value in dates)
                    if day and start_day <= day <= end_day
                )
            )
        )
    if not requested_dates:
        raise ValueError("formal panel range contains no accepted L1 trading dates")
    day_preflight_seconds = time.perf_counter() - preflight_started

    universe_prepare_started = time.perf_counter()
    universe = universe_loader(cfg, requested_dates).copy()
    required_universe = {"code", "date"}
    missing_universe = sorted(required_universe.difference(universe.columns))
    if missing_universe:
        raise ValueError(f"formal universe missing columns: {missing_universe}")
    universe["date"] = universe["date"].map(_normalise_date)
    universe["code"] = universe["code"].astype(str).str.zfill(6)
    assert_szse_codes(universe["code"].unique(), label="Doris L1 formal universe")
    requested_code_filter = (
        set(assert_szse_codes(codes, label="requested formal codes"))
        if codes is not None
        else None
    )
    if requested_code_filter is not None:
        universe = universe[universe["code"].isin(requested_code_filter)].copy()

    current_engine = engine or FormalFactorEngine.from_defaults(
        config=EngineConfig(
            output_root=root,
            phase=phase,
            train_artifact_mode=artifact_mode,
            train_artifact_approval_id=approval_id,
            pair_scoring_mode=scoring_mode,
            artifact_bucket_count=bucket_count,
        )
    )
    formal_columns = tuple(current_engine.formal_columns)
    if not formal_columns or len(formal_columns) != len(set(formal_columns)):
        raise ValueError("formal engine must expose unique YAML-backed formal columns")

    contexts: dict[str, dict[str, object]] = {}
    processed: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    shard_paths: list[Path] = []
    manifests: list[dict[str, object]] = []
    for day in requested_dates:
        day_universe = universe.loc[universe["date"].eq(day)].copy()
        expected_codes = sorted(day_universe["code"].astype(str).unique())
        assert_szse_codes(expected_codes, label=f"formal universe {day}")
        if not expected_codes:
            raise ValueError(f"formal universe is empty for {day}")
        if requested_code_filter is not None:
            missing_codes = sorted(requested_code_filter.difference(expected_codes))
            if missing_codes:
                raise ValueError(
                    f"requested pilot/formal codes are not eligible on {day}: {missing_codes}"
                )
        universe_identity = _universe_identity(day_universe)
        fingerprint = _day_fingerprint(
            date=day,
            phase=phase,
            expected_codes=expected_codes,
            universe_identity=universe_identity,
            engine=current_engine,
            formal_columns=formal_columns,
            train_artifact_mode=artifact_mode,
            train_artifact_approval_id=approval_id,
            pair_scoring_mode=scoring_mode,
        )
        shard = formal_panel_shard_path(root, day)
        telemetry = formal_panel_telemetry_path(root, day)
        availability = formal_l2_availability_path(root, day)
        availability_manifest = formal_l2_availability_manifest_path(root, day)
        if resume and _completed_day_matches(
            shard,
            telemetry,
            availability,
            availability_manifest,
            fingerprint=fingerprint,
            expected_codes=expected_codes,
            formal_columns=formal_columns,
        ):
            skipped.append(day)
            shard_paths.append(shard)
            manifests.append(_read_json(telemetry))
            continue
        day_generation = begin_day_artifact_generation(
            formal_day_artifact_root(root, day),
            date=day,
        )
        contexts[day] = {
            "expected_codes": expected_codes,
            "universe": universe_identity,
            "fingerprint": fingerprint,
            "shard": shard,
            "telemetry": telemetry,
            "availability": availability,
            "availability_manifest": availability_manifest,
            "day_artifact_generation": day_generation,
        }
    day_universe_prepare_seconds = (
        time.perf_counter() - universe_prepare_started
    )
    telemetry_day_count = max(1, len(requested_dates))
    day_preflight_per_day = day_preflight_seconds / telemetry_day_count
    day_universe_prepare_per_day = (
        day_universe_prepare_seconds / telemetry_day_count
    )

    scheduler_run = None
    query_telemetry: dict[str, list[object]] = defaultdict(list)
    query_telemetry_lock = threading.Lock()
    if contexts:
        from snapshot.query_plan import QueryPlan, append_query_telemetry

        l2_database = os.environ.get("SIRUI_DB_NAME", "l2").strip()
        if l2_database != "l2":
            raise ValueError(
                "formal panel L2 extraction requires SIRUI_DB_NAME=l2, "
                f"got {l2_database!r}"
            )

        def capture_query_telemetry(row: object) -> None:
            append_query_telemetry(row, output_root=root)
            with query_telemetry_lock:
                query_telemetry[str(getattr(row, "date"))].append(row)

        plans = [
            QueryPlan.create(day, context["expected_codes"])
            for day, context in contexts.items()
        ]
        settings = settings_factory(
            extract_workers=worker_count,
            compute_workers=compute_workers,
            compute_queue_depth=compute_queue_depth,
            parser_threads_per_stream=parser_threads_per_stream,
            materialized_day_limit=materialized_day_limit,
            worker_internal_threads=worker_internal_threads,
        )
        scheduler = scheduler_factory(
            settings,
            telemetry_sink=capture_query_telemetry,
        )
        scheduler.register(
            FORMAL_PANEL_CONSUMER_NAME,
            FormalPanelConsumer(
                cfg=cfg,
                output_root=root,
                phase=phase,
                emit_progress=bool(emit_stock_day_progress),
                train_artifact_mode=artifact_mode,
                train_artifact_approval_id=approval_id,
                pair_scoring_mode=scoring_mode,
                artifact_bucket_count=bucket_count,
                inject_worker_failure_code=failure_code,
                day_artifact_generations=tuple(
                    context["day_artifact_generation"]
                    for context in contexts.values()
                ),
            ),
        )
        for name, consumer in extra_consumers:
            scheduler.register(name, consumer)
        scheduler_manifest = (
            formal_panel_root(root)
            / "scheduler"
            / f"scheduler_{min(contexts)}_{max(contexts)}.jsonl"
        )
        scheduler_run = scheduler.run(plans, manifest_path=scheduler_manifest)

    task_records = (
        {
            (task.date, task.code): task
            for task in scheduler_run.tasks
            if task.consumer == FORMAL_PANEL_CONSUMER_NAME
        }
        if scheduler_run is not None
        else {}
    )
    date_records = (
        {record.date: record for record in scheduler_run.dates}
        if scheduler_run is not None
        else {}
    )
    for day, context in contexts.items():
        day_result_validation_started = time.perf_counter()
        date_record = date_records.get(day)
        if date_record is None or date_record.status == "failed":
            failed.append(day)
            continue
        rows: list[pd.DataFrame] = []
        stock_seconds: list[float] = []
        stock_phase_values: dict[str, list[float]] = {
            phase: [] for phase in _STOCK_DAY_PHASE_FIELDS
        }
        stock_phase_rows: list[dict[str, object]] = []
        scheduler_phase_values: dict[str, list[float]] = {
            phase: [] for phase in _SCHEDULER_PHASE_FIELDS
        }
        scheduler_phase_rows: list[dict[str, object]] = []
        cache_counts: Counter[str] = Counter()
        cache_retained_bytes: Counter[str] = Counter()
        artifact_retained_bytes: Counter[str] = Counter()
        cache_retained_rows: list[dict[str, object]] = []
        pair_reduction_counts: Counter[str] = Counter()
        scorer_phase_totals: Counter[str] = Counter()
        table_rows: Counter[str] = Counter()
        table_codes: dict[str, set[str]] = {table: set() for table in L2_TABLES}
        available_codes: list[str] = []
        no_evidence_codes: list[str] = []
        factor_counts: dict[str, Counter[str]] = defaultdict(Counter)
        pending_calibration_count = 0
        pair_candidate_stocks: list[dict[str, object]] = []
        pair_candidate_fingerprints: dict[str, str] = {}
        p1_artifact_equivalence: list[bool] = []
        pair_shadow_gates: list[dict[str, object]] = []
        pending_artifacts: list[PendingArtifactDescriptor] = []
        artifact_commit_contract_complete = True
        day_error = ""
        for code in context["expected_codes"]:
            task = task_records.get((day, code))
            if task is None:
                day_error = f"missing formal scheduler task for {day} {code}"
                break
            if task.status == "done":
                payload = task.payload
                if scoring_mode == "shadow":
                    gate = payload.get("pair_shadow_gate")
                    if not isinstance(gate, Mapping) or not (
                        bool(gate.get("p2_pass"))
                        and bool(gate.get("p3_pass"))
                    ):
                        day_error = f"P2/P3 shadow gate failed for {day} {code}"
                        break
                    pair_shadow_gates.append(dict(gate))
                pending_artifacts.extend(
                    value
                    for value in getattr(
                        task,
                        "pending_artifacts",
                        payload.get("pending_artifacts", ()),
                    )
                    if isinstance(value, PendingArtifactDescriptor)
                )
                artifact_commit_contract_complete = (
                    artifact_commit_contract_complete
                    and payload.get("artifact_commit_schema")
                    in SUPPORTED_COMMIT_SCHEMA_VERSIONS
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
                    day_error = (
                        f"unexpected L2 table counts for {day} {code}: "
                        f"{unexpected_tables}"
                    )
                    break
                complete_table_rows = {
                    table: payload_table_rows.get(table, 0) for table in L2_TABLES
                }
                if (
                    any(count < 0 for count in complete_table_rows.values())
                    or sum(complete_table_rows.values()) <= 0
                    or sum(complete_table_rows.values()) != int(task.input_rows)
                ):
                    day_error = (
                        f"inconsistent L2 row counts for {day} {code}: "
                        f"task={task.input_rows} tables={complete_table_rows}"
                    )
                    break
                available_codes.append(code)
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
                for phase in _STOCK_DAY_PHASE_FIELDS:
                    value = float(payload_phases.get(phase, 0.0))
                    stock_phase_values[phase].append(value)
                    phase_row[phase] = value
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
                artifact_retained_bytes.update(
                    {
                        str(name): int(value)
                        for name, value in payload.get(
                            "retained_bytes_by_artifact", {}
                        ).items()
                    }
                )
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
                for name, value in payload.get(
                    "scorer_phase_seconds", {}
                ).items():
                    scorer_phase_totals[str(name)] += float(value)
                scheduler_phase_row: dict[str, object] = {"code": code}
                for phase in _SCHEDULER_PHASE_FIELDS:
                    value = getattr(task, phase, None)
                    if value is not None:
                        scheduler_phase_values[phase].append(float(value))
                        scheduler_phase_row[phase] = float(value)
                scheduler_phase_rows.append(scheduler_phase_row)
                try:
                    pair_candidate_stocks.append(
                        _pair_candidate_payload_for_day(payload, code=code)
                    )
                    pair_candidate_fingerprints[code] = str(
                        payload["pair_candidate_fingerprint"]
                    )
                    p1_value = payload.get("p1_artifact_equivalence_pass")
                    if p1_value is not None:
                        p1_artifact_equivalence.append(bool(p1_value))
                except (KeyError, TypeError, ValueError) as exc:
                    day_error = (
                        f"invalid pair candidate telemetry for {day} {code}: {exc}"
                    )
                    break
                for value in payload.get("factor_telemetry", ()):
                    factor_counts[str(value.get("specification_id", ""))][
                        str(value.get("status", "unknown"))
                    ] += 1
                    if str(value.get("reason", "")) == "pending_calibration":
                        pending_calibration_count += 1
            elif task.status == "skipped_no_data":
                day_generation = context["day_artifact_generation"]
                assert isinstance(day_generation, DayArtifactGeneration)
                prebuilt_pending = tuple(
                    value
                    for value in getattr(task, "pending_artifacts", ())
                    if isinstance(value, PendingArtifactDescriptor)
                )
                pending_artifacts.extend(prebuilt_pending)
                empty_kwargs: dict[str, object] = dict(
                    code=code,
                    date=day,
                    pair_candidate_staging_path=PairCandidateBuildTarget(
                        path=day_generation.pair_path(code),
                        is_uncommitted_unique_component=True,
                    ),
                )
                empty = current_engine.empty_stock_day_result(**empty_kwargs)
                if scoring_mode == "shadow":
                    gate = _pair_shadow_gate(empty)
                    if not (gate["p2_pass"] and gate["p3_pass"]):
                        day_error = f"P2/P3 empty shadow gate failed for {day} {code}"
                        break
                    pair_shadow_gates.append(gate)
                row = empty.row.copy()
                if (
                    not prebuilt_pending
                    and isinstance(empty.pair_candidates, PairCandidateStore)
                    and Artifact.PAIRS in durable
                    and artifact_mode in {"full", "shadow"}
                ):
                    receipt = empty.pair_candidates._closed_component
                    if receipt is None:
                        raise ValueError("empty pair component is missing close receipt")
                    pending_artifacts.append(
                        day_generation.pending(
                            artifact="pair_candidates",
                            code=code,
                            receipt=replace(
                                receipt,
                                relative_path=empty.pair_candidates.path.relative_to(
                                    day_generation.generation_root
                                ).as_posix(),
                            ),
                        )
                    )
                if (
                    not prebuilt_pending
                    and any(
                        isinstance(value, CalibrationSufficientResult)
                        for value in getattr(empty, "pair_sink_results", ())
                    )
                ):
                    empty_calibration_result = next(
                        value
                        for value in empty.pair_sink_results
                        if isinstance(value, CalibrationSufficientResult)
                    )
                    calibration_path = day_generation.calibration_path(code)
                    receipt = write_calibration_sufficient_component(
                        calibration_path,
                        empty_calibration_result,
                        relative_path=calibration_path.relative_to(
                            day_generation.scratch_root
                        ).as_posix(),
                    )
                    pending_artifacts.append(
                        day_generation.pending(
                            artifact="calibration_sufficient",
                            code=code,
                            receipt=receipt,
                            is_scratch=True,
                        )
                    )
                if (
                    not prebuilt_pending
                    and empty.placebo_sufficient is not None
                    and Artifact.PLACEBO in durable
                ):
                    anchors_path = day_generation.placebo_anchor_path(code)
                    orders_path = day_generation.placebo_order_path(code)
                    anchors_receipt, orders_receipt, _ = (
                        write_placebo_sufficient_components(
                            empty.placebo_sufficient,
                            anchors_path=anchors_path,
                            orders_path=orders_path,
                            anchors_relative_path=anchors_path.relative_to(
                                day_generation.scratch_root
                            ).as_posix(),
                            orders_relative_path=orders_path.relative_to(
                                day_generation.scratch_root
                            ).as_posix(),
                        )
                    )
                    pending_artifacts.extend(
                        (
                            day_generation.pending(
                                artifact="placebo_anchors",
                                code=code,
                                receipt=anchors_receipt,
                                is_scratch=True,
                            ),
                            day_generation.pending(
                                artifact="placebo_orders",
                                code=code,
                                receipt=orders_receipt,
                                is_scratch=True,
                            ),
                        )
                    )
                pair_candidate_stocks.append(
                    {
                        "code": code,
                        **_pair_candidate_telemetry(
                            empty.pair_candidates
                            if empty.pair_candidates is not None
                            else getattr(empty, "pair_summary", None)
                        ),
                    }
                )
                pair_candidate_fingerprints[code] = _pair_candidate_fingerprint(
                    empty
                )
                empty_p1 = _p1_artifact_equivalence(empty)
                if empty_p1 is not None:
                    p1_artifact_equivalence.append(empty_p1)
                if hasattr(empty.pair_candidates, "close"):
                    empty.pair_candidates.close(
                        remove_owned_staging=(
                            Artifact.PAIRS not in durable
                            or artifact_mode == "sufficient"
                        )
                    )
                no_evidence_codes.append(code)
                stock_seconds.append(0.0)
                stock_phase_rows.append(
                    {
                        "code": code,
                        "event_rows": 0,
                        "order_rows": 0,
                        "trade_rows": 0,
                        "cancel_rows": 0,
                        "raw_pair_count": 0,
                        "accepted_pair_count": 0,
                        **dict.fromkeys(_STOCK_DAY_PHASE_FIELDS, 0.0),
                    }
                )
                for phase in _STOCK_DAY_PHASE_FIELDS:
                    stock_phase_values[phase].append(0.0)
                for value in empty.telemetry:
                    factor_counts[value.specification_id][value.status] += 1
            else:
                day_error = f"formal task failed for {day} {code}: {task.error}"
                break
            _validate_stock_day_row(
                row,
                expected_code=code,
                expected_date=day,
                formal_columns=formal_columns,
            )
            rows.append(row)
        if day_error:
            failed.append(day)
            continue

        try:
            l2_audit = _validate_l2_query_audit(
                day=day,
                query_records=query_telemetry.get(day, ()),
                expected_codes=context["expected_codes"],
                available_codes=available_codes,
                no_evidence_codes=no_evidence_codes,
                table_rows=table_rows,
                table_codes=table_codes,
            )
        except ValueError:
            failed.append(day)
            continue

        panel = pd.concat(rows, ignore_index=True)
        panel = panel.sort_values(["date", "code"], kind="mergesort").reset_index(
            drop=True
        )
        _validate_day_panel(
            panel,
            expected_codes=context["expected_codes"],
            expected_date=day,
            formal_columns=formal_columns,
        )
        day_generation = context["day_artifact_generation"]
        assert isinstance(day_generation, DayArtifactGeneration)
        expected_day_artifacts = _expected_day_artifact_names(
            durable=durable,
            phase=phase,
            train_artifact_mode=artifact_mode,
        )
        compactor = DailyArtifactCompactor(
            day_generation,
            bucket_count=bucket_count,
        )
        committed_descriptors = [
            descriptor
            for descriptor in pending_artifacts
            if not descriptor.is_scratch
        ]
        for descriptor in pending_artifacts:
            if descriptor.is_scratch:
                compactor.add(descriptor)
        compactor.finish()
        committed_descriptors.extend(compactor.pending_descriptors)
        day_artifact_manifest = commit_day_artifacts(
            day_generation,
            committed_descriptors,
            expected_codes=context["expected_codes"],
            expected_artifacts=expected_day_artifacts,
            metadata={
                "universe_fingerprint": context["fingerprint"][
                    "universe_fingerprint"
                ],
                "engine_config_hash": context["fingerprint"][
                    "engine_config_hash"
                ],
                "registry_hash": context["fingerprint"]["registry_hash"],
                "scorer_registry_hash": context["fingerprint"][
                    "scorer_registry_hash"
                ],
                "train_artifact_mode": artifact_mode,
                "pair_scoring_mode": scoring_mode,
                "train_artifact_config_hash": context["fingerprint"][
                    "train_artifact_config_hash"
                ],
                "train_artifact_approval_status": context["fingerprint"][
                    "train_artifact_approval_status"
                ],
                "train_artifact_approval_id": context["fingerprint"][
                    "train_artifact_approval_id"
                ],
                "formal_day_fingerprint": context["fingerprint"]["fingerprint"],
                "artifact_bucket_count": bucket_count,
            },
        )
        visible_day_artifacts = resolve_day_artifact_paths(
            day_generation.artifact_root
        )
        orphan_visibility_audit_pass = all(
            path.resolve().is_relative_to(
                day_generation.generation_root.resolve()
            )
            for path in visible_day_artifacts.values()
        )
        compactor.cleanup_scratch()
        day_result_validation_seconds = (
            time.perf_counter() - day_result_validation_started
        )
        day_manifest_finalize_started = time.perf_counter()
        write_started = time.perf_counter()
        _atomic_write_parquet(panel, context["shard"])
        availability = _availability_frame(day, available_codes)
        _atomic_write_parquet(availability, context["availability"])
        availability_sha256 = _sha256_file(context["availability"])
        availability_manifest = {
            "schema_version": FORMAL_L2_AVAILABILITY_SCHEMA_VERSION,
            "status": "success",
            "provider": L2_PROVIDER,
            "database": "l2",
            "source_gateway": L2_SOURCE_GATEWAY,
            "date": day,
            "code_scope": "explicit formal L1 eligible universe",
            "candidate_code_count": len(context["expected_codes"]),
            "candidate_codes_hash": _codes_hash(context["expected_codes"]),
            "available_code_count": len(available_codes),
            "available_codes_hash": _codes_hash(available_codes),
            "no_evidence_code_count": len(no_evidence_codes),
            "no_evidence_codes_hash": _codes_hash(no_evidence_codes),
            "table_rows": l2_audit["table_rows"],
            "l2_queries_per_table": l2_audit["l2_queries_per_table"],
            "l2_query_count": l2_audit["l2_query_count"],
            "l2_replay_count": 0,
            "parquet_sha256": availability_sha256,
            "created_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        }
        _atomic_write_json(
            availability_manifest, context["availability_manifest"]
        )
        write_seconds = time.perf_counter() - write_started
        output_rows = int(len(panel))
        day_cleanup_started = time.perf_counter()
        rows.clear()
        del panel
        day_cleanup_seconds = time.perf_counter() - day_cleanup_started
        manifest = {
            **context["fingerprint"],
            "schema_version": FORMAL_PANEL_RUNNER_SCHEMA_VERSION,
            "status": "success",
            "date": day,
            "phase": phase,
            "expected_codes": list(context["expected_codes"]),
            "available_codes": list(available_codes),
            "available_codes_hash": _codes_hash(available_codes),
            "no_evidence_codes": list(no_evidence_codes),
            "no_evidence_codes_hash": _codes_hash(no_evidence_codes),
            "output_rows": output_rows,
            "formal_columns": list(formal_columns),
            "universe": context["universe"],
            "provider": L2_PROVIDER,
            "database": "l2",
            "source_gateway": L2_SOURCE_GATEWAY,
            "l2_query_status": "success",
            "l2_queries_per_table": l2_audit["l2_queries_per_table"],
            "l2_query_count": l2_audit["l2_query_count"],
            "l2_replay_count": 0,
            "table_rows": l2_audit["table_rows"],
            "availability_schema_version": FORMAL_L2_AVAILABILITY_SCHEMA_VERSION,
            "availability_parquet_sha256": availability_sha256,
            "day_artifact_manifest": str(day_artifact_manifest),
            "factor_status_counts": {
                key: dict(value) for key, value in sorted(factor_counts.items()) if key
            },
            "stock_day_factor_timing_seconds": _timing_distribution(stock_seconds),
            "stock_day_phase_timing_seconds": {
                phase: _timing_distribution_with_top_stocks(
                    values,
                    stock_phase_rows,
                    phase=phase,
                )
                for phase, values in stock_phase_values.items()
            },
            "scheduler_phase_timing_seconds": {
                phase: _timing_distribution_with_top_stocks(
                    values,
                    scheduler_phase_rows,
                    phase=phase,
                )
                for phase, values in scheduler_phase_values.items()
            },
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
                    for row in stock_phase_rows
                ),
                key=lambda value: (
                    -float(value["worker_total"]),
                    str(value["code"]),
                ),
            )[:20],
            "exclusive_phase_residual_top_20": sorted(
                (
                    {
                        "code": str(row["code"]),
                        "pair_external_finalize_residual_seconds": float(
                            row["pair_external_finalize_residual"]
                        ),
                        "pair_external_finalize_residual_ratio": float(
                            row["pair_external_finalize_residual_ratio"]
                        ),
                        "placebo_manifest_write_residual_seconds": float(
                            row["placebo_manifest_write_residual"]
                        ),
                        "placebo_manifest_write_residual_ratio": float(
                            row["placebo_manifest_write_residual_ratio"]
                        ),
                        "placebo_write_residual_seconds": float(
                            row["placebo_write_residual"]
                        ),
                        "placebo_write_residual_ratio": float(
                            row["placebo_write_residual_ratio"]
                        ),
                    }
                    for row in stock_phase_rows
                    if max(
                        float(row["pair_external_finalize_residual_ratio"]),
                        float(row["placebo_manifest_write_residual_ratio"]),
                        float(row["placebo_write_residual_ratio"]),
                    )
                    > 0.02
                ),
                key=lambda row: (
                    -max(
                        float(
                            row["pair_external_finalize_residual_ratio"]
                        ),
                        float(row["placebo_manifest_write_residual_ratio"]),
                        float(row["placebo_write_residual_ratio"]),
                    ),
                    str(row["code"]),
                ),
            )[:20],
            "scorer_phase_seconds": dict(sorted(scorer_phase_totals.items())),
            "cache_counts": dict(sorted(cache_counts.items())),
            "cache_retained_bytes": dict(
                sorted(cache_retained_bytes.items())
            ),
            "artifact_retained_bytes": dict(
                sorted(artifact_retained_bytes.items())
            ),
            "top_cache_retained_stocks": sorted(
                cache_retained_rows,
                key=lambda value: (
                    -int(value["total_bytes"]),
                    str(value["code"]),
                ),
            )[:20],
            "pair_reduction_counts": dict(
                sorted(pair_reduction_counts.items())
            ),
            "pair_shadow_gate": {
                "required": scoring_mode == "shadow",
                "stock_count": len(pair_shadow_gates),
                "expected_stock_count": len(context["expected_codes"]),
                "p2_pass": bool(
                    scoring_mode != "shadow"
                    or (
                        len(pair_shadow_gates) == len(context["expected_codes"])
                        and all(row["p2_pass"] for row in pair_shadow_gates)
                    )
                ),
                "p3_pass": bool(
                    scoring_mode != "shadow"
                    or (
                        len(pair_shadow_gates) == len(context["expected_codes"])
                        and all(row["p3_pass"] for row in pair_shadow_gates)
                    )
                ),
                "status": (
                    "PASS"
                    if scoring_mode == "shadow"
                    and len(pair_shadow_gates) == len(context["expected_codes"])
                    and all(
                        row["p2_pass"] and row["p3_pass"]
                        for row in pair_shadow_gates
                    )
                    else "NOT_REQUIRED"
                    if scoring_mode != "shadow"
                    else "FAIL"
                ),
            },
            "pair_candidate_fingerprint": hashlib.sha256(
                json.dumps(
                    pair_candidate_fingerprints,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
            "pair_candidate_fingerprints_by_code": dict(
                sorted(pair_candidate_fingerprints.items())
            ),
            "p1_artifact_equivalence_pass": bool(
                len(p1_artifact_equivalence) == len(context["expected_codes"])
                and all(p1_artifact_equivalence)
            ),
            "p2_calibration_equivalence_pass": bool(
                scoring_mode == "shadow"
                and len(pair_shadow_gates) == len(context["expected_codes"])
                and all(row["p2_pass"] for row in pair_shadow_gates)
            ),
            "p3_reducer_equivalence_pass": bool(
                scoring_mode == "shadow"
                and len(pair_shadow_gates) == len(context["expected_codes"])
                and all(row["p3_pass"] for row in pair_shadow_gates)
            ),
            "orphan_visibility_audit_pass": orphan_visibility_audit_pass,
            "raw_l2_artifact_audit_pass": all(
                not descriptor.contains_raw_l2_rows
                and "raw_l2" not in descriptor.artifact.lower()
                for descriptor in committed_descriptors
            ),
            "compaction_buffer_bytes": compactor.retained_bytes(),
            "resource_configuration": {
                "cpu_quota": int(scheduler_run.settings.quota.cpu_cores)
                if hasattr(scheduler_run.settings, "quota")
                else None,
                "extract_workers": getattr(
                    scheduler_run.settings, "extract_workers", None
                ),
                "compute_workers": getattr(
                    scheduler_run.settings, "compute_workers", None
                ),
                "compute_queue_depth": getattr(
                    scheduler_run.settings, "compute_queue_depth", None
                ),
                "parser_threads_per_stream": getattr(
                    scheduler_run.settings, "parser_threads_per_stream", None
                ),
                "materialized_day_limit": getattr(
                    scheduler_run.settings, "materialized_day_limit", None
                ),
                "worker_internal_threads": getattr(
                    scheduler_run.settings, "worker_internal_threads", None
                ),
            },
            "max_compute_tasks_in_flight_observed": getattr(
                scheduler_run, "max_compute_tasks_in_flight_observed", 0
            ),
            "max_busy_workers_observed": getattr(
                scheduler_run, "max_busy_workers_observed", 0
            ),
            "pending_calibration_specification_count": pending_calibration_count,
            "computed_specification_count": sum(
                counts.get("computed", 0) for counts in factor_counts.values()
            ),
            "skipped_specification_count": sum(
                counts.get("skipped", 0) for counts in factor_counts.values()
            ),
            **_aggregate_pair_candidate_telemetry(pair_candidate_stocks),
            "timing_seconds": {
                "daily_extraction": float(date_record.elapsed_seconds),
                "daily_compute": float(
                    getattr(date_record, "compute_seconds", sum(stock_seconds))
                ),
                "factor_sum": float(sum(stock_seconds)),
                "shard_write": float(write_seconds),
                "day_preflight": float(day_preflight_per_day),
                "day_universe_prepare": float(day_universe_prepare_per_day),
                "day_result_validation": float(
                    day_result_validation_seconds
                ),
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
        _atomic_write_json(manifest, context["telemetry"])
        processed.append(day)
        shard_paths.append(context["shard"])
        manifests.append(manifest)

    order = {day: index for index, day in enumerate(requested_dates)}
    paired = sorted(
        zip(shard_paths, manifests), key=lambda value: order[str(value[1]["date"])]
    )
    return FormalPanelRun(
        dates=requested_dates,
        processed_dates=tuple(processed),
        skipped_dates=tuple(skipped),
        failed_dates=tuple(failed),
        shard_paths=tuple(value[0] for value in paired),
        manifests=tuple(value[1] for value in paired),
        scheduler_run=scheduler_run,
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
    train_artifact_approval_id: str = "",
    pair_scoring_mode: str = "store",
) -> dict[str, object]:
    approval_id = str(train_artifact_approval_id).strip()
    artifact_schema = (
        PAIR_CANDIDATE_SCHEMA_VERSION
        if train_artifact_mode == "full"
        else CALIBRATION_SUFFICIENT_SCHEMA_VERSION
    )
    approval_status = (
        "safe_default_full"
        if train_artifact_mode == "full"
        else "explicit_nondefault_approved"
        if approval_id
        else "explicit_nondefault_pending_default_approval"
    )
    artifact_config_hash = hashlib.sha256(
        json.dumps(
            {
                "mode": train_artifact_mode,
                "schema": artifact_schema,
                "approval_status": approval_status,
                "approval_id": approval_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    payload = {
        "date": date,
        "phase": phase,
        "expected_codes_hash": _codes_hash(expected_codes),
        "universe_version": universe_identity["version"],
        "universe_fingerprint": universe_identity["fingerprint"],
        "engine_config_hash": engine.config.config_hash,
        "train_artifact_mode": str(train_artifact_mode),
        "train_artifact_schema": artifact_schema,
        "train_artifact_approval_status": approval_status,
        "train_artifact_approval_id": approval_id,
        "train_artifact_config_hash": artifact_config_hash,
        "pair_scoring_mode": str(pair_scoring_mode),
        "registry_hash": engine.catalog.registry_hash,
        "scorer_registry_hash": engine.scorer_registry.registry_hash,
        "formal_columns_hash": hashlib.sha256(
            "\n".join(formal_columns).encode("utf-8")
        ).hexdigest(),
    }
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
        table: len(records_by_table[table]) for table in L2_TABLES
    }
    if any(count != 1 for count in queries_per_table.values()):
        raise ValueError(
            f"formal L2 requires exactly one successful query per table for {day}: "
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

    return {
        "table_rows": complete_table_rows,
        "l2_queries_per_table": queries_per_table,
        "l2_query_count": sum(queries_per_table.values()),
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


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _completed_day_matches(
    shard: Path,
    telemetry_path: Path,
    availability_path: Path,
    availability_manifest_path: Path,
    *,
    fingerprint: Mapping[str, object],
    expected_codes: Sequence[str],
    formal_columns: Sequence[str],
) -> bool:
    if not all(
        path.exists()
        for path in (
            shard,
            telemetry_path,
            availability_path,
            availability_manifest_path,
        )
    ):
        return False
    try:
        telemetry = _read_json(telemetry_path)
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
    query_contract = {table: 1 for table in L2_TABLES}
    artifact_contract_ok = True
    artifact_commit_schema = telemetry.get("artifact_commit_schema")
    if artifact_commit_schema == COMMIT_SCHEMA_VERSION:
        artifact_contract_ok = day_artifact_manifest_matches(
            formal_day_artifact_root(shard.parents[2], str(fingerprint["date"])),
            date=str(fingerprint["date"]),
            expected_codes=expected,
            expected_metadata={
                "universe_fingerprint": fingerprint["universe_fingerprint"],
                "engine_config_hash": fingerprint["engine_config_hash"],
                "registry_hash": fingerprint["registry_hash"],
                "scorer_registry_hash": fingerprint["scorer_registry_hash"],
                "train_artifact_mode": fingerprint.get(
                    "train_artifact_mode", "full"
                ),
                "pair_scoring_mode": fingerprint.get("pair_scoring_mode", "store"),
                "train_artifact_config_hash": fingerprint[
                    "train_artifact_config_hash"
                ],
                "train_artifact_approval_status": fingerprint[
                    "train_artifact_approval_status"
                ],
                "train_artifact_approval_id": fingerprint[
                    "train_artifact_approval_id"
                ],
                "formal_day_fingerprint": fingerprint["fingerprint"],
            },
        )
    elif artifact_commit_schema in SUPPORTED_COMMIT_SCHEMA_VERSIONS:
        artifact_contract_ok = _durable_artifacts_committed(
            shard.parents[2],
            phase=str(telemetry.get("phase", "")),
            codes=expected,
            day=str(fingerprint["date"]),
            train_artifact_mode=str(
                fingerprint.get("train_artifact_mode", "full")
            ),
        )
    return (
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
        and telemetry.get("l2_query_count") == len(L2_TABLES)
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
        and availability_manifest.get("l2_query_count") == len(L2_TABLES)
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


def _durable_artifacts_committed(
    output_root: Path,
    *,
    phase: str,
    codes: Sequence[str],
    day: str,
    train_artifact_mode: str = "full",
) -> bool:
    try:
        durable = persisted_artifacts(phase)
        for code in codes:
            if (
                Artifact.PAIRS in durable
                and train_artifact_mode in {"full", "shadow"}
            ):
                pair_root = formal_pair_candidate_root(output_root, code, day)
                pair_manifest = _read_json(pair_root / "manifest.json")
                if (
                    pair_manifest.get("commit_schema_version")
                    not in SUPPORTED_COMMIT_SCHEMA_VERSIONS
                ):
                    return False
                store = read_pair_candidate_store(pair_root)
                try:
                    if store.date != day or store.code != code:
                        return False
                finally:
                    store.close(remove_owned_staging=False)
            if (
                Artifact.PAIRS in durable
                and train_artifact_mode in {"shadow", "sufficient"}
            ):
                calibration_root = formal_calibration_pair_sufficient_root(
                    output_root, code, day
                )
                calibration_manifest = _read_json(
                    calibration_root / "manifest.json"
                )
                if (
                    calibration_manifest.get("commit_schema_version")
                    not in SUPPORTED_COMMIT_SCHEMA_VERSIONS
                ):
                    return False
                _, metadata = read_calibration_sufficient(calibration_root)
                if (
                    str(metadata.get("date")) != day
                    or str(metadata.get("code")) != code
                ):
                    return False
            if Artifact.PLACEBO in durable:
                placebo_root = formal_placebo_sufficient_root(
                    output_root,
                    code,
                    day,
                )
                placebo_manifest = _read_json(placebo_root / "manifest.json")
                if (
                    placebo_manifest.get("commit_schema_version")
                    not in SUPPORTED_COMMIT_SCHEMA_VERSIONS
                ):
                    return False
                read_placebo_sufficient(placebo_root)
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
    assert_szse_codes(actual_codes, label=f"post-extraction panel {expected_date}")
    if actual_codes != list(expected_codes):
        raise ValueError(
            f"formal panel code set mismatch for {expected_date}: "
            f"expected={len(expected_codes)} actual={len(actual_codes)}"
        )
    missing = sorted(set(formal_columns).difference(panel.columns))
    if missing:
        raise ValueError(f"formal column contract missing columns: {missing[:10]}")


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


def _normalise_date(value: object) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(parsed) else parsed.date().isoformat()


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, path)


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _read_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value
