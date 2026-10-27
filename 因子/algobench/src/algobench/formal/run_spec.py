"""正式运行配置：按职责分组，在启动计算前校验。

冻结配置字段并复制日期/代码序列；engine、loader 和外部数据对象仍由调用方管理，
不把这些运行依赖声称为深度不可变对象。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import time as wall_time
from pathlib import Path
from typing import Callable, Mapping, Sequence, TYPE_CHECKING

import pandas as pd

from ..config import BenchConfig
from ..paths import (DEFAULT_FORMAL_EVALUATION_CONFIG, DEFAULT_FORMAL_LABEL_CONFIG,
                     DEFAULT_FORMAL_FACTOR_PREREGISTER)
from ..formal_day_buckets import DEFAULT_DERIVED_BUCKET_COUNT
from ..formal_pair_execution import TRAIN_ARTIFACT_MODES, PAIR_SCORING_MODES
from ..formal_event_replay import EVENT_REPLAY_MODES
from ..formal_response_engine import RESPONSE_EXECUTION_MODES

if TYPE_CHECKING:
    from ..formal_engine import FormalFactorEngine
    from ..formal_candidate_gates import CandidateGateConfig
    from .evaluation import FormalEvaluationSpecs, FactorWindowSpec, EvaluationBinding

RESEARCH_START = "2020-01-02"
RESEARCH_END = "2026-07-01"
PHASE_BOUNDS: Mapping[str, tuple[str, str]] = {
    "all": (RESEARCH_START, RESEARCH_END),
    "train": ("2020-01-02", "2022-12-31"),
    "validation": ("2023-01-01", "2024-12-31"),
    "holdout": ("2025-01-01", "2026-07-01"),
    "calibration": ("0001-01-01", "9999-12-31"),
    "evaluation": ("0001-01-01", "9999-12-31"),
}


def _normalise_date(value: object) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(parsed) else parsed.date().isoformat()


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


@dataclass(frozen=True, kw_only=True)
class FormalResources:
    """工作进程、解析与有界队列配置。"""
    workers: int = 2
    compute_workers: int | None = 16
    compute_queue_depth: int | None = None
    parser_threads_per_stream: int = 4
    materialized_day_limit: int = 2
    worker_internal_threads: int = 1
    release_worker_memory: bool = False
    worker_reclaim_threshold_bytes: int = 0
    streaming_day_bucket_bytes: int = 0

    def __post_init__(self):
        if int(self.workers) <= 0:
            raise ValueError("workers must be positive")


@dataclass(frozen=True, kw_only=True)
class FormalScope:
    """研究时间、股票范围与处理顺序。"""
    start: str = RESEARCH_START
    end: str = RESEARCH_END
    phase: str = 'all'
    dates: Sequence[str] | None = None
    excluded_dates: Sequence[str] = ()
    codes: Sequence[str] | None = None
    priority_dates: Sequence[str] = ()
    range_priority_codes_by_date: Mapping[str, Sequence[str]] | None = None

    def __post_init__(self):
        resolve_phase_bounds(self.start, self.end, self.phase)
        for name in ("dates", "excluded_dates", "codes", "priority_dates"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, tuple(value))


@dataclass(frozen=True, kw_only=True)
class FormalExecution:
    """执行模式和产物选项；保留既有默认值。"""
    emit_stock_day_progress: bool = False
    train_artifact_mode: str = 'full'
    pair_scoring_mode: str = 'store'
    event_replay_mode: str = 'legacy'
    response_execution_mode: str = 'legacy'
    stock_scoring_mode: str = 'reference'
    share_depth_replay: bool = False
    order_audit_storage: str = 'full'
    capture_exactness_evidence: bool = False
    derived_scratch_root: str | Path | None = None
    derived_bucket_count: int = DEFAULT_DERIVED_BUCKET_COUNT
    research_queries: bool = False
    profile_code: str = ''
    profile_date: str = ''
    profile_output: str | Path | None = None
    require_quote_tick_daily_validation: bool = False
    retain_full_day_manifests: bool = True
    compress_day_manifests: bool = False

    def __post_init__(self):
        if type(self.share_depth_replay) is not bool:
            raise TypeError("share_depth_replay must be boolean")
        for name, allowed in (("train_artifact_mode", TRAIN_ARTIFACT_MODES),
                              ("pair_scoring_mode", PAIR_SCORING_MODES),
                              ("event_replay_mode", EVENT_REPLAY_MODES),
                              ("response_execution_mode", RESPONSE_EXECUTION_MODES),
                              ("stock_scoring_mode", ("reference", "matrix")),
                              ("order_audit_storage", ("full", "summary", "both"))):
            value = str(getattr(self, name)).strip().lower()
            if value not in allowed:
                raise ValueError(name + " must be one of: " + ", ".join(sorted(allowed)))
            object.__setattr__(self, name, value)


@dataclass(frozen=True, kw_only=True)
class FormalDependencies:
    """调用方注入的运行依赖，独立于研究参数。"""
    universe_loader: Callable[[BenchConfig, Sequence[str]], pd.DataFrame] | None = None
    date_loader: Callable[..., Sequence[str]] | None = None
    scheduler_factory: object = None
    settings_factory: object = None
    quote_tick_validation_loader: Callable[[pd.DataFrame, Sequence[str]], Mapping[str, Mapping[str, object]]] | None = None
    day_finalizer: object = None
    day_manifest_ready: object = None


@dataclass(frozen=True, kw_only=True)
class FormalPanelSpec:
    """单窗口正式运行配置。"""
    cfg: BenchConfig
    resources: FormalResources = field(default_factory=FormalResources)
    scope: FormalScope = field(default_factory=FormalScope)
    execution: FormalExecution = field(default_factory=FormalExecution)
    dependencies: FormalDependencies = field(default_factory=FormalDependencies)
    resume: bool = False
    output_root: str | Path | None = None
    engine: FormalFactorEngine | None = None
    extra_consumers: Sequence[tuple[str, object]] = ()
    query_data_time_upper_bound: wall_time | str | None = None
    sse_clock_profiles_by_date: Mapping[str, Mapping[int, object]] | None = None
    candidate_gate_config: CandidateGateConfig | None = None
    frozen_gate_bundle_hash: str = ''
    frozen_calibration_replay_through_date: str = ''

    def __post_init__(self):
        for name, kind in (("resources", FormalResources), ("scope", FormalScope),
                           ("execution", FormalExecution), ("dependencies", FormalDependencies)):
            if not isinstance(getattr(self, name), kind):
                raise TypeError(name + " has an incompatible configuration type")
        object.__setattr__(self, "extra_consumers", tuple(self.extra_consumers))


@dataclass(frozen=True, kw_only=True)
class FormalRunSpec:
    """共享取数的多窗口正式运行配置。"""
    cfg: BenchConfig
    resources: FormalResources = field(default_factory=FormalResources)
    scope: FormalScope = field(default_factory=FormalScope)
    execution: FormalExecution = field(default_factory=FormalExecution)
    dependencies: FormalDependencies = field(default_factory=FormalDependencies)
    evaluation_config: str | Path | FormalEvaluationSpecs = DEFAULT_FORMAL_EVALUATION_CONFIG
    evaluation_ids: Sequence[str] | None = None
    window_specs: Sequence[FactorWindowSpec] | None = None
    evaluation_specs: Sequence[EvaluationBinding] | None = None
    label_consumers: Sequence[tuple[str, object]] = ()
    build_labels: bool = False
    sse_clock_profiles_by_date: Mapping[str, Mapping[int, object]] | None = None
    object_publication: object = None
    formal_label_price_batch: object | None = None
    formal_label_config_path: str | Path = DEFAULT_FORMAL_LABEL_CONFIG
    formal_label_audit_report: Mapping[str, object] | None = None
    resume: bool = False
    output_root: str | Path | None = None
    engines: Mapping[str, FormalFactorEngine] | None = None
    preregister_path: str | Path = DEFAULT_FORMAL_FACTOR_PREREGISTER
    feature_manifest_path: str | Path | None = None
    scope_runtime_contrast: str | None = None
    frozen_parameters_by_window: Mapping[str, str | Path | None] | None = None
    candidate_gate_configs_by_window: Mapping[str, CandidateGateConfig] | None = None
    frozen_gate_bundle_hashes_by_window: Mapping[str, str] | None = None
    frozen_calibration_replay_through_date: str = ''

    def __post_init__(self):
        for name, kind in (("resources", FormalResources), ("scope", FormalScope),
                           ("execution", FormalExecution), ("dependencies", FormalDependencies)):
            if not isinstance(getattr(self, name), kind):
                raise TypeError(name + " has an incompatible configuration type")
        for name in ("evaluation_ids", "window_specs", "evaluation_specs", "label_consumers"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, tuple(value))
