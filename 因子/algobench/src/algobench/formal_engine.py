"""Shared PLAN formal-factor engine over one causal stock-day replay.

The engine owns the raw-event boundary.  Scorers receive only the shared
``lifecycle_v1`` and ``event_prestate_v1`` artifacts, so adding factors never
adds another event scan.  Formal share names are read from the frozen YAML;
coverage/activity audit fields use a separate ``diag__`` namespace.
"""

from __future__ import annotations

from .formal_text import normalized_text

from copy import copy, deepcopy
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import time
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, Sequence
from uuid import uuid4

import numpy as np
import pandas as pd
from .formal_datetime import to_datetime

from .cancel_phase_factors import (
    build_cancel_phase_event_table,
    compute_cancel_phase_bank,
)
from .cancel_phase_registry import render_cancel_phase_column
from .event_prestate import build_event_prestate
from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions
from .formal_factor_input import (FactorInput, FactorInputOptions,
    DEFAULT_FACTOR_INPUT_OPTIONS, parameters_for_input)
from .event_windows import (
    CanonicalEventBlock,
    EventWindows,
    canonicalize_event_block,
    split_event_windows,
)
from . import formal_pairing as pairing
from .formal_exactness import frame_exactness_identity, frame_exactness_identities, identities_sha256
from .formal_event_replay import (
    EVENT_REPLAY_MODES,
    FormalEventReplayResult,
    build_formal_event_replay,
)
from .formal_artifact_graph import (
    ALL_ARTIFACTS,
    Artifact,
    ArtifactGraph,
    dependency_closure,
    persisted_artifacts,
)
from .formal_artifact_commit import begin_artifact_generation
from .formal_aggregation import (
    AggregationContext,
    AggregationResult,
    CoverageThresholds,
    HorizonSpec,
    factor_observability,
)
from .formal_contexts import (
    ORDER_CONTEXT_IDS,
    WINDOW_STATE_IDS,
    build_order_context_matrix,
    build_window_state_vector,
)
from .formal_lifecycle import (
    FORMAL_LIFECYCLE_SCHEMA_VERSION,
    PAIR_LIFECYCLE_COLUMNS,
    build_formal_lifecycle,
    build_pair_lifecycle,
)
from .formal_candidate_gates import CandidateGateConfig
from .formal_fixed_candidate_policy import (
    FIXED_CANDIDATE_POLICY,
    FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
    PRICE_SEMANTICS_VERSION,
)
from .formal_evaluation_specs import FactorWindowSpec, default_factor_window_spec
from .formal_naming import render_formal_column_for_window
from .formal_preregister_loader import (
    CountProxyRegistry,
    COUNT_PROXY_RAW_BANK_SCHEMA_VERSION,
    apply_study_exclusions,
    load_count_proxy_registry,
    load_preregister_document,
    load_yaml_document,
)
from .formal_impacts import build_market_impacts
from .historical_baselines import (
    BASELINE_KINDS,
    HistoricalObservationPrimitives,
    build_hist_observation_primitives,
    empty_hist_observation_primitives,
    validate_hist_baseline_bundle,
)
from .formal_pairing import (
    PAIR_CANDIDATE_SCHEMA_VERSION,
    SPECIAL_LANE_SIMILARITY_CONTRACT,
    CalibrationObservabilitySink,
    PairCandidateBatchConfig,
    PairCandidateBuildTarget,
    PairCandidateStore,
    write_pair_candidates,
)
from .formal_pair_execution import (
    PAIR_SCORING_MODES,
    TRAIN_ARTIFACT_MODES,
    PairExecutionPlan,
    plan_pair_execution,
)
from .formal_pair_stream import (
    PAIR_STREAM_TELEMETRY_PHASES,
    PAIR_STREAM_TOP_LEVEL_PHASES,
    PairStreamSummary,
    PairStreamSummarySink,
    ParquetPairCandidateSink,
    PreparedPairCandidateInputs,
    ReplayedPairChildren,
    ReducedPairCandidateSource,
    produce_pair_candidate_stream,
)
from .formal_price_units import (
    QuoteTickMetadata,
    resolve_quote_tick_metadata,
)
from .formal_response_engine import RESPONSE_EXECUTION_MODES
from .formal_proxy_bank import (
    build_formal_proxy_bank,
    build_mechanism_evidence,
)
from .algorithm_purpose_factors import (
    SharedRetreatProfile,
    build_algorithm_purpose_factors,
    build_shared_retreat_profile,
)
from .formal_scoring_workspace import (
    ScoringWorkspace,
    ScorerMatrix,
    score_output_arrays,
    aggregation_cache_key,
    scorer_output_cache_key,
)
from .paths import (
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    DEFAULT_FORMAL_PARAMS_FROZEN,
    DEFAULT_OUTPUT_ROOT,
    formal_pair_candidate_path,
    formal_pair_candidate_staging_root,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
)


FORMAL_ENGINE_SCHEMA_VERSION = "formal_engine_v2"
SHARED_ARTIFACT_EXCLUSIVE_PHASES = (
    "event_window_prepare",
    "event_prestate_build",
    "lifecycle_build",
    *PAIR_STREAM_TOP_LEVEL_PHASES,
    "market_impacts_build",
    "shared_exactness_identity",
    "shared_artifact_unattributed",
)
SHARED_ARTIFACT_PHASES = (
    "event_window_prepare",
    "event_prestate_build",
    "lifecycle_build",
    "event_replay_total",
    "event_replay_shadow_legacy",
    "event_replay_shadow_fused",
    "pair_prepare",
    "pair_parquet_write",
    *PAIR_STREAM_TELEMETRY_PHASES,
    "market_impacts_build",
    "shared_exactness_identity",
    "shared_artifact_unattributed",
)
ACTIVE_PREREGISTER_STATUSES = frozenset({"preregistered", "running", "retained"})

# A two-million-edge score batch can retain several GiB while the pair
# reducers hold all signature projections at once.  The count-proxy bank runs
# sixteen stock workers, so use a cache-sized streaming batch for that path.
# Reducers are associative across batches and the logical fingerprint is
# incremental, making this a performance/memory choice rather than a change
# to factor semantics.
COUNT_PROXY_PAIR_BATCH_CONFIG = PairCandidateBatchConfig(
    cancel_batch_size=2048,
    max_pairs_per_batch=1_000_000,
    parquet_row_group_rows=250_000,
)
AGGREGATIONS = ("count", "qty", "amount")
CANONICAL_STRUCTURAL_SCALE_FIELDS = frozenset(
    {
        "c_depth_consumption",
        "c_quantity_reduction",
        "c_queue_improvement",
        "c_level_span",
        "theta_incident_strength",
        "theta_chain_length",
        "c_marketability_gain",
        "c_state_response_ratio",
        "c_z",
    }
)
AGGREGATION_SHARE_FIELDS = {
    "count": "share_count",
    "qty": "share_qty",
    "amount": "share_amount",
}


def _adapted_sse_events(events):
    from .paths import ensure_reuse_paths
    ensure_reuse_paths()
    from snapshot.order_semantics import is_adapted_frame
    return is_adapted_frame(events)


def _emit_formal_progress(
    *, immediate: bool, **details: object
) -> None:
    try:
        from snapshot.scheduler import update_worker_progress
    except ImportError:
        return
    update_worker_progress(
        event_type="consumer_progress",
        immediate=immediate,
        **details,
    )


class NoEvidenceOrders(ValueError):
    """Raised when a valid stock-day has no order in the formal evidence window."""


class HistoricalBaselineBlocked(ValueError):
    """Raised when a historical scorer cannot resolve its required baseline."""


@dataclass(frozen=True)
class ScoreParameters:
    """Named scorer parameters resolved from one preregistered parameter set."""

    theta_wall_seconds: float
    theta_events: float
    p: float = 1.0
    theta_qty: float = 1.0
    theta_price: float = 1.0
    theta_bbo_ticks: float = 1.0
    theta_marketability_ticks: float | None = None
    c_price: float = 1.0
    display_only: bool = False
    c_depth_consumption: float = 1.0
    c_quantity_reduction: float = 1.0
    c_queue_improvement: float = 1.0
    c_level_span: float = 1.0
    theta_incident_strength: float = 1.0
    theta_chain_length: float = 1.0
    c_marketability_gain: float = 1.0
    c_state_response_ratio: float = 1.0
    c_z: float = 1.0
    same_level_theta_ticks: float = 1.0
    w_t: float = 1.0
    w_q: float = 1.0
    w_p: float = 1.0
    group_max_orders: int = 6
    sequence: str = "seq_cancel_first"
    matching: str = "match_na"
    calibration: str = "calib_na"
    registered_logic: str = ""
    contract_version: int = 1
    tau_hc: float | None = None
    lambda42: float = 0.0

    def __post_init__(self) -> None:
        if self.contract_version not in (1, 2):
            raise ValueError("unsupported scorer contract version")
        if self.tau_hc is not None and not 0 < float(self.tau_hc) < 1:
            raise ValueError("tau_hc must lie in (0, 1)")
        object.__setattr__(self, "lambda42", _non_negative(self.lambda42, "lambda42"))
        positive = (
            "theta_wall_seconds",
            "theta_events",
            "p",
            "theta_qty",
            "theta_price",
            "theta_bbo_ticks",
            "c_price",
            "c_depth_consumption",
            "c_quantity_reduction",
            "c_queue_improvement",
            "c_level_span",
            "theta_incident_strength",
            "theta_chain_length",
            "c_marketability_gain",
            "c_state_response_ratio",
            "c_z",
            "same_level_theta_ticks",
        )
        for name in positive:
            value = _positive(getattr(self, name), name)
            object.__setattr__(self, name, value)
        if self.theta_marketability_ticks is not None:
            object.__setattr__(self, "theta_marketability_ticks", _positive(
                self.theta_marketability_ticks, "theta_marketability_ticks"))
        for name in ("w_t", "w_q", "w_p"):
            value = _non_negative(getattr(self, name), name)
            object.__setattr__(self, name, value)
        group_max = int(self.group_max_orders)
        if group_max < 2 or float(group_max) != float(self.group_max_orders):
            raise ValueError("group_max_orders must be an integer >= 2")
        object.__setattr__(self, "group_max_orders", group_max)
        if self.sequence not in {"seq_cancel_first", "seq_replace_first", "seq_both", "seq_na"}:
            raise ValueError(f"unsupported registered sequence: {self.sequence!r}")
        if self.matching not in {
            "match_local_best",
            "match_mutual_best",
            "match_global1to1",
            "match_na",
        }:
            raise ValueError(f"unsupported registered matching: {self.matching!r}")
        calibration = str(self.calibration).strip()
        if not calibration.startswith("calib_"):
            raise ValueError(f"unsupported registered calibration: {calibration!r}")
        object.__setattr__(self, "calibration", calibration)

    @classmethod
    def from_mapping(
        cls,
        values: Mapping[str, object],
        *,
        registered_scale: str | None = None,
        registered_sequence: str | None = None,
        registered_matching: str | None = None,
        registered_calibration: str | None = None,
        registered_logic: str | None = None,
    ) -> "ScoreParameters":
        if _contains_pending_calibration(values):
            raise ValueError("cannot resolve pending_calibration parameter set")
        artifact_schema_version = str(values.get("__artifact_schema_version", ""))
        ambiguous_legacy = {
            "c_depth",
            "c_queue",
            "c_levels",
            "c_group",
            "c_x",
        }.intersection(values)
        if ambiguous_legacy and artifact_schema_version != "formal_kernel_params_v1":
            raise ValueError(
                "legacy parameter alias requires the explicit formal_kernel_params_v1 "
                f"reader: {sorted(ambiguous_legacy)}"
            )
        theta_time = _mapping_number(values, "theta_time", default=1.0)
        wall = _mapping_number(values, "theta_wall_seconds", default=theta_time)
        scale = str(registered_scale or values.get("registered_scale") or "")
        if scale.startswith("scale_"):
            scale = scale.removeprefix("scale_")
        if scale.endswith("ms"):
            try:
                wall = float(scale.removesuffix("ms")) / 1000.0
            except ValueError as exc:
                raise ValueError(f"invalid registered millisecond scale: {scale!r}") from exc
        elif scale.endswith("s"):
            try:
                wall = float(scale.removesuffix("s"))
            except ValueError as exc:
                raise ValueError(f"invalid registered second scale: {scale!r}") from exc
        return cls(
            theta_wall_seconds=wall,
            theta_events=_mapping_number(values, "theta_events", default=1.0),
            p=_mapping_number(values, "p", default=1.0),
            theta_qty=_mapping_number(values, "theta_qty", default=1.0),
            theta_price=_mapping_number(values, "theta_price", default=1.0),
            theta_bbo_ticks=_mapping_number(
                values,
                "theta_bbo_ticks",
                default=_mapping_number(values, "theta_price", default=1.0),
            ),
            theta_marketability_ticks=(None if values.get("theta_marketability_ticks") is None
                else _mapping_number(values, "theta_marketability_ticks", default=math.nan)),
            c_price=_mapping_number(
                values,
                "c_price",
                default=_mapping_number(values, "theta_price", default=1.0),
            ),
            c_depth_consumption=_canonical_or_legacy_number(
                values,
                "c_depth_consumption",
                legacy="c_depth",
                artifact_schema_version=artifact_schema_version,
            ),
            c_quantity_reduction=_canonical_or_legacy_number(
                values,
                "c_quantity_reduction",
                legacy="c_depth",
                artifact_schema_version=artifact_schema_version,
            ),
            c_queue_improvement=_canonical_or_legacy_number(
                values,
                "c_queue_improvement",
                legacy="c_queue",
                artifact_schema_version=artifact_schema_version,
            ),
            c_level_span=_canonical_or_legacy_number(
                values,
                "c_level_span",
                legacy="c_levels",
                artifact_schema_version=artifact_schema_version,
            ),
            theta_incident_strength=_canonical_or_legacy_number(
                values,
                "theta_incident_strength",
                legacy="c_x",
                artifact_schema_version=artifact_schema_version,
            ),
            theta_chain_length=_canonical_or_legacy_number(
                values,
                "theta_chain_length",
                legacy="c_group",
                artifact_schema_version=artifact_schema_version,
            ),
            c_marketability_gain=_canonical_or_legacy_number(
                values,
                "c_marketability_gain",
                legacy="c_x",
                artifact_schema_version=artifact_schema_version,
            ),
            c_state_response_ratio=_canonical_or_legacy_number(
                values,
                "c_state_response_ratio",
                legacy="c_x",
                artifact_schema_version=artifact_schema_version,
            ),
            c_z=_mapping_number(values, "c_z", default=1.0),
            same_level_theta_ticks=_mapping_number(
                values, "same_level_theta_ticks", default=1.0
            ),
            w_t=_mapping_non_negative(values, "w_t", default=1.0),
            w_q=_mapping_non_negative(values, "w_q", default=1.0),
            w_p=_mapping_non_negative(values, "w_p", default=1.0),
            group_max_orders=_mapping_positive_integer(
                values, "group_max_orders", default=6
            ),
            sequence=str(registered_sequence or values.get("sequence") or "seq_both"),
            matching=str(
                registered_matching or values.get("matching") or "match_local_best"
            ),
            calibration=str(
                registered_calibration or values.get("calibration") or "calib_na"
            ),
            registered_logic=str(registered_logic or values.get("logic") or ""),
            lambda42=_mapping_non_negative(values, "lambda42", default=0.0),
            contract_version=int(values.get("contract_version", 1)),
            tau_hc=float(values["tau_hc"]) if values.get("tau_hc") is not None else None,
        )


@dataclass(frozen=True)
class SharedArtifacts:
    """The only data surface visible to formal scorer functions."""

    code: str
    date: str
    lifecycle: pd.DataFrame
    event_prestate: pd.DataFrame
    order_prestate: pd.DataFrame
    pair_candidates: PairCandidateStore | ReducedPairCandidateSource | None
    quote_tick_metadata: QuoteTickMetadata | None = None
    market_impacts: pd.DataFrame = field(default_factory=pd.DataFrame)
    market_impact_index: object | None = None
    pair_stock_context: object | None = None
    historical_baselines: Mapping[str, pd.DataFrame] = field(
        default_factory=lambda: MappingProxyType({})
    )
    phase_seconds: Mapping[str, float] = field(
        default_factory=lambda: MappingProxyType({})
    )
    factor_window_id: str = "open1h_v1"
    factor_window_token: str = "win_0930_1030"
    factor_window_spec_hash: str = ""
    factor_window_spec: FactorWindowSpec = field(
        default_factory=default_factor_window_spec
    )
    response_lookback_seconds: float = 1.0
    exactness_evidence: Mapping[str, object] = field(
        default_factory=lambda: MappingProxyType({})
    )
    canonical_events: pd.DataFrame = field(default_factory=pd.DataFrame)
    structural_parameters: Mapping[str, object] | None = None
    input_options: FactorInputOptions = DEFAULT_FACTOR_INPUT_OPTIONS


@dataclass(frozen=True)
class ScorerOutput:
    """Scores plus optional factor-specific horizon anchors by order id."""

    scores: pd.Series
    horizon_anchors: pd.Series | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.scores, pd.Series):
            raise TypeError("ScorerOutput.scores must be a pandas Series")
        if self.horizon_anchors is not None and not isinstance(
            self.horizon_anchors, pd.Series
        ):
            raise TypeError("ScorerOutput.horizon_anchors must be a pandas Series")


ScoreFunction = Callable[[SharedArtifacts, ScoreParameters], pd.Series | ScorerOutput]


@dataclass(frozen=True)
class _PlannedScorerRun:
    params: ScoreParameters
    horizon: HorizonSpec
    cache_key: tuple[object, ...]


@dataclass(frozen=True)
class ScorerRegistration:
    base_logic: str
    scorer: ScoreFunction
    horizon_anchor_column: str = "submit_ts"
    clocks: tuple[str, ...] = ()
    scales: tuple[str, ...] = ()
    sequences: tuple[str, ...] = ()
    matchings: tuple[str, ...] = ()
    calibrations: tuple[str, ...] = ()
    baseline_kinds: tuple[str, ...] = ()
    specification_ids: tuple[str, ...] = ()
    artifacts: frozenset[Artifact] = field(
        default_factory=lambda: frozenset(
            {Artifact.PRESTATE, Artifact.LIFECYCLE}
        )
    )

    def __post_init__(self) -> None:
        logic = str(self.base_logic).strip()
        if not logic or "__" in logic:
            raise ValueError("base_logic must be a non-empty formal logic token")
        if not callable(self.scorer):
            raise TypeError("scorer must be callable")
        if not str(self.horizon_anchor_column).strip():
            raise ValueError("horizon_anchor_column is required")
        object.__setattr__(self, "base_logic", logic)
        object.__setattr__(
            self,
            "artifacts",
            frozenset(Artifact(value) for value in self.artifacts),
        )

    def supports(self, specification: "RegisteredSpecification") -> bool:
        if specification.base_logic != self.base_logic:
            return False
        filters = (
            (self.clocks, specification.clock),
            (self.scales, specification.scale),
            (self.sequences, specification.sequence),
            (self.matchings, specification.matching),
            (self.calibrations, specification.calibration),
            (self.specification_ids, specification.specification_id),
        )
        return all(not allowed or actual in allowed for allowed, actual in filters)


class ScorerRegistry(Mapping[str, ScorerRegistration]):
    """Immutable one-registration-per-logic scorer registry."""

    def __init__(self, registrations: Iterable[ScorerRegistration]):
        values: dict[str, ScorerRegistration] = {}
        for registration in registrations:
            if not isinstance(registration, ScorerRegistration):
                raise TypeError("scorer registrations must be ScorerRegistration instances")
            if registration.base_logic in values:
                raise ValueError(f"duplicate scorer registration: {registration.base_logic}")
            values[registration.base_logic] = registration
        self._values = MappingProxyType(values)

    def __getitem__(self, key: str) -> ScorerRegistration:
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    @property
    def registry_hash(self) -> str:
        payload = [
            {
                "base_logic": item.base_logic,
                "horizon_anchor_column": item.horizon_anchor_column,
                "clocks": item.clocks,
                "scales": item.scales,
                "sequences": item.sequences,
                "matchings": item.matchings,
                "calibrations": item.calibrations,
                "baseline_kinds": item.baseline_kinds,
                "specification_ids": item.specification_ids,
                "scorer": f"{item.scorer.__module__}.{item.scorer.__qualname__}",
            }
            for item in self._values.values()
        ]
        return _mapping_hash(payload)


@dataclass(frozen=True)
class RegisteredSpecification:
    specification_id: str
    base_logic: str
    logic: str
    formal_columns: Mapping[str, str]
    params_set_id: str
    parameters: Mapping[str, object]
    status: str
    status_reason: str | None
    clock: str
    scale: str
    sequence: str
    matching: str
    calibration: str
    record_ids: tuple[str, ...]

    @property
    def pending_calibration(self) -> bool:
        return _contains_pending_calibration(self.parameters)


class PreregisterCatalog:
    """Validated engine-facing view of aggregation families in the PLAN YAML."""

    def __init__(
        self,
        *,
        document: Mapping[str, object],
        specifications: Sequence[RegisteredSpecification],
        registry_hash: str | None = None,
        window_spec: FactorWindowSpec | None = None,
        count_proxy_registry: CountProxyRegistry | None = None,
    ) -> None:
        self._document = document
        self.specifications = tuple(specifications)
        self.count_proxy_registry = count_proxy_registry
        self.registry_hash = registry_hash or (
            count_proxy_registry.registry_hash
            if count_proxy_registry is not None
            else _mapping_hash(document)
        )
        self.window_spec = window_spec or default_factor_window_spec()
        if not isinstance(self.window_spec, FactorWindowSpec):
            raise TypeError("window_spec must be a FactorWindowSpec")
        self.rendered_catalog_hash = _mapping_hash(
            {
                "registry_hash": self.registry_hash,
                "factor_window_spec_hash": self.window_spec.spec_hash,
                "formal_columns": list(count_proxy_registry.factor_ids)
                if count_proxy_registry is not None
                else [
                    column
                    for specification in self.specifications
                    for column in specification.formal_columns.values()
                ],
            }
        )

    @classmethod
    def from_path(
        cls,
        path: str | Path = DEFAULT_FORMAL_FACTOR_PREREGISTER,
        *,
        frozen_parameters_path: str | Path | None = DEFAULT_FORMAL_PARAMS_FROZEN,
        window_spec: FactorWindowSpec | None = None,
        feature_manifest_path: str | Path | None = None,
        scope_runtime_contrast: str | None = None,
        bounded_runtime_sha256: str | None = None,
    ) -> "PreregisterCatalog":
        document = load_preregister_document(path)
        count_proxy_registry = (
            load_count_proxy_registry(path)
            if document.get("count_proxy_registry") is not None
            else None
        )
        if document.get("study_exclusions"):
            document = apply_study_exclusions(document)
        manifest = None
        if feature_manifest_path is not None:
            from .formal_feature_scope import dependency_inventory, scoped_registry
            from .formal_model328_manifest import load_feature_manifest
            manifest = load_feature_manifest(feature_manifest_path)
            if manifest.get('schema_version') in ('open5m-corrected-344-scope-v1', 'open5m-corrected-344-scope-v2', 'open5m-corrected-344-scope-v3', 'szse-model328-feature-manifest-v1'):
                count_proxy_registry = load_count_proxy_registry(path, historical_registration=True)
            document["feature_scope"] = dependency_inventory(count_proxy_registry, manifest)
            count_proxy_registry = scoped_registry(count_proxy_registry, manifest)
        if bounded_runtime_sha256 is not None and (window_spec is None or manifest is None
                or scope_runtime_contrast is not None or not frozen_parameters_path):
            raise ValueError("bounded factor readback requires its runtime, window and feature manifest")
        if frozen_parameters_path is not None:
            frozen_path = Path(frozen_parameters_path)
            if bounded_runtime_sha256 is not None or frozen_path.exists():
                if (
                    window_spec is not None
                    and frozen_path.name == "params_frozen.yaml"
                ):
                    _validate_frozen_parameter_artifact(
                        frozen_path, window_spec
                    )
                if bounded_runtime_sha256 is None:
                    frozen_document = load_yaml_document(frozen_path)
                else:
                    from .formal_runtime_corrected344 import bounded_structural_binding
                    frozen_document, _ = _read_bounded_factor_runtime(frozen_path, bounded_runtime_sha256, window_spec)
                    if manifest["content_sha256"] != frozen_document["feature_scope_identity"]["content_sha256"]:
                        raise ValueError("bounded runtime requires its exact corrected feature manifest")
                if scope_runtime_contrast is not None:
                    from .formal_scope_runtime import Z3_CONTRAST, validate_scope_binding
                    from .formal_runtime_v2 import current_replay_parameter_binding
                    if scope_runtime_contrast != Z3_CONTRAST or manifest is None:
                        raise ValueError("unsupported scope/runtime contrast")
                    validate_scope_binding(manifest, current_replay_parameter_binding(frozen_document),
                        runtime_sha256=hashlib.sha256(frozen_path.read_bytes()).hexdigest(),
                        comparison_old_runtime=True)
                    document["scope_runtime_contrast"] = scope_runtime_contrast
                elif frozen_document.get("schema_version") in ("formal_open5m_runtime_parameters_corrected_344_v1", "formal_open5m_runtime_parameters_corrected_344_v2"):
                    if manifest is None or manifest["content_sha256"] != frozen_document.get("feature_scope_identity", {}).get("content_sha256"):
                        raise ValueError("corrected 344 runtime requires its exact feature manifest before replay")
                if bounded_runtime_sha256 is None:
                    if window_spec is not None:
                        _validate_frozen_window(frozen_document, window_spec)
                    document = _merge_frozen_parameters(document, frozen_document)
                else:
                    binding = bounded_structural_binding(frozen_document["structural_calibration"],
                                                         frozen_document["kernel_calibration"])
                    document = _merge_corrected_structural_scales(document, frozen_document, binding)
                    document["bounded_runtime_sha256"] = bounded_runtime_sha256
                    document["bounded_runtime_dates"] = tuple(frozen_document["kernel_calibration"]["dates"])
        if scope_runtime_contrast is not None and "scope_runtime_contrast" not in document:
            raise ValueError("scope/runtime contrast requires a verified frozen runtime")
        catalog = cls.from_document(
            document,
            count_proxy_registry=count_proxy_registry,
        )
        return catalog.for_window(window_spec) if window_spec is not None else catalog

    @classmethod
    def from_document(
        cls,
        document: Mapping[str, object],
        *,
        count_proxy_registry: CountProxyRegistry | None = None,
    ) -> "PreregisterCatalog":
        if not isinstance(document, Mapping):
            raise TypeError("factor preregister document must be a mapping")
        records = document.get("records")
        parameter_sets = document.get("parameter_sets")
        if not isinstance(records, list) or not all(isinstance(row, Mapping) for row in records):
            raise ValueError("factor preregister records must be a list of mappings")
        if not isinstance(parameter_sets, Mapping):
            raise ValueError("factor preregister parameter_sets must be a mapping")

        grouped: dict[str, list[Mapping[str, object]]] = {}
        for record in records:
            grouped.setdefault(str(record.get("specification_id", "")), []).append(record)
        specifications = [
            _build_registered_specification(
                specification_id,
                members,
                parameter_sets,
                aggregations=("count",) if count_proxy_registry is not None else AGGREGATIONS,
            )
            for specification_id, members in grouped.items()
        ]
        return cls(
            document=document,
            specifications=specifications,
            count_proxy_registry=count_proxy_registry,
        )

    def for_window(self, window_spec: FactorWindowSpec) -> "PreregisterCatalog":
        """Return a validated view with only the formal window dimension changed."""

        if not isinstance(window_spec, FactorWindowSpec):
            raise TypeError("window_spec must be a FactorWindowSpec")
        if (
            self.count_proxy_registry is not None
            and window_spec.window_id != self.count_proxy_registry.factor_window_id
        ):
            raise ValueError("count proxy registry can only bind its frozen Open5m window")
        rendered = tuple(
            replace(
                specification,
                formal_columns=MappingProxyType(
                    {
                        aggregation: render_formal_column_for_window(
                            column,
                            window_spec.output_token,
                        )
                        for aggregation, column in specification.formal_columns.items()
                    }
                ),
            )
            for specification in self.specifications
        )
        columns = [
            column
            for specification in rendered
            for column in specification.formal_columns.values()
        ]
        if len(columns) != len(set(columns)):
            raise ValueError(
                f"derived formal columns are not unique for {window_spec.window_id}"
            )
        return PreregisterCatalog(
            document=self._document,
            specifications=rendered,
            registry_hash=self.registry_hash,
            window_spec=window_spec,
            count_proxy_registry=self.count_proxy_registry,
        )

    def supported_specifications(
        self, scorer_registry: ScorerRegistry
    ) -> tuple[RegisteredSpecification, ...]:
        if not isinstance(scorer_registry, ScorerRegistry):
            raise TypeError("scorer_registry must be ScorerRegistry")
        return tuple(
            specification
            for specification in self.specifications
            if specification.base_logic in scorer_registry
            and scorer_registry[specification.base_logic].supports(specification)
        )


def required_historical_baseline_kinds(
    catalog: PreregisterCatalog,
    scorer_registry: ScorerRegistry,
) -> tuple[str, ...]:
    """Infer historical inputs from the active, supported scorer inventory."""

    required = {
        kind
        for specification in catalog.supported_specifications(scorer_registry)
        for kind in scorer_registry[specification.base_logic].baseline_kinds
    }
    unknown = sorted(required.difference(BASELINE_KINDS))
    if unknown:
        raise ValueError(
            "scorer registry requires unsupported historical baselines: "
            + ", ".join(unknown)
        )
    return tuple(kind for kind in BASELINE_KINDS if kind in required)


@dataclass(frozen=True)
class FrozenGateBundle:
    """Validated runtime contract carried by one immutable gate bundle."""

    path: Path
    schema_version: str
    bundle_sha256: str
    candidate_hash: str
    price_unit_semantics: str
    quote_metadata_hashes: tuple[str, ...]
    gate: CandidateGateConfig


def _read_bounded_factor_runtime(path, expected_sha256, window_spec):
    from .artifact_io import ObjectPublication
    from .formal_runtime_corrected344 import validate_bounded_runtime
    publication = ObjectPublication.for_path(path)
    if publication is None:
        raw = path.read_bytes()
        digest, document = hashlib.sha256(raw).hexdigest(), json.loads(raw)
    else:
        document, digest = publication.read_json(path, with_sha256=True)
    if digest != expected_sha256:
        raise ValueError("bounded factor runtime file SHA-256 differs")
    return document, validate_bounded_runtime(document, window_spec=window_spec)


def load_frozen_gate_bundle(
    path: str | Path,
    *,
    window_spec: FactorWindowSpec,
    bounded_runtime_sha256: str | None = None,
) -> FrozenGateBundle:
    """Load the formal fixed-policy bundle without runtime gate defaults."""

    source = Path(path).expanduser().resolve()
    if bounded_runtime_sha256 is not None:
        document, gate = _read_bounded_factor_runtime(source, bounded_runtime_sha256, window_spec)
        return FrozenGateBundle(path=source, schema_version=document["schema_version"],
            bundle_sha256=document["bundle_content_sha256"], candidate_hash=document["kernel_calibration"]["input_manifest_hash"],
            price_unit_semantics="normalized_quote_tick_v1", quote_metadata_hashes=(), gate=gate)
    if not source.is_file():
        raise FileNotFoundError(source)
    document = load_yaml_document(source)
    if not isinstance(document, Mapping):
        raise ValueError("frozen gate bundle must be a mapping")
    schema_version = str(document.get("schema_version", ""))
    if schema_version in ("formal_open5m_runtime_parameters_corrected_344_v1", "formal_open5m_runtime_parameters_corrected_344_v2"):
        from .formal_runtime_corrected344 import validate_runtime_parameters_corrected344
        gate = validate_runtime_parameters_corrected344(document, window_spec=window_spec)
        return FrozenGateBundle(path=source, schema_version=schema_version,
            bundle_sha256=document["bundle_content_sha256"], candidate_hash=document["kernel_calibration"]["input_manifest_hash"],
            price_unit_semantics="normalized_quote_tick_v1", quote_metadata_hashes=(), gate=gate)
    if schema_version == "formal_open5m_runtime_parameters_v2":
        from .formal_runtime_v2 import validate_runtime_parameters_v2
        gate = validate_runtime_parameters_v2(document, window_spec=window_spec)
        return FrozenGateBundle(path=source, schema_version=schema_version,
            bundle_sha256=document["bundle_content_sha256"], candidate_hash=document["kernel_parameter_table"]["manifest_sha256"],
            price_unit_semantics="normalized_quote_tick_v1", quote_metadata_hashes=(), gate=gate)
    if schema_version == "formal_open5m_runtime_parameters_v1":
        from .formal_structural_binding import validate_runtime_parameters
        gate = validate_runtime_parameters(document, window_spec=window_spec)
        return FrozenGateBundle(path=source, schema_version=schema_version,
            bundle_sha256=document["bundle_content_sha256"], candidate_hash=document["kernel_calibration"]["input_manifest_hash"],
            price_unit_semantics="normalized_quote_tick_v1", quote_metadata_hashes=(), gate=gate)
    if schema_version != "formal_kernel_params_intraday_fixed_policy_v1":
        raise ValueError(
            "evaluation requires formal_kernel_params_intraday_fixed_policy_v1"
        )
    expected_contract = {
        "pair_schema": PAIR_CANDIDATE_SCHEMA_VERSION,
        "candidate_policy_schema_version": (
            FIXED_CANDIDATE_POLICY_SCHEMA_VERSION
        ),
        "candidate_policy_hash": FIXED_CANDIDATE_POLICY.policy_hash,
        "price_unit_semantics": "normalized_quote_tick_v1",
        "price_semantics_version": PRICE_SEMANTICS_VERSION,
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
    }
    if any(document.get(key) != value for key, value in expected_contract.items()):
        raise ValueError("frozen fixed-policy bundle schema contract mismatch")
    _validate_frozen_window(document, window_spec)
    gate_document = document.get("candidate_policy")
    if not isinstance(gate_document, Mapping):
        raise ValueError("frozen bundle is missing candidate_policy")
    gate = CandidateGateConfig(
        pair_horizon_seconds=gate_document.get("pair_candidate_window_seconds"),
        event_horizon=gate_document.get("pair_candidate_window_events"),
        quantity_gate_fraction=gate_document.get("quantity_gate_fraction"),
        limit_price_gate_ticks=None,
        response_lookback_seconds=gate_document.get("response_lookback_seconds"),
    )
    if gate.pair_horizon_seconds != 3.0:
        raise ValueError("frozen gate pair horizon must be exactly 3 seconds")
    if gate.event_horizon is not None:
        raise ValueError("frozen gate event horizon must be null")
    if gate.quantity_gate_fraction != 0.10:
        raise ValueError("frozen quantity_gate_fraction must be exactly 0.10")
    if gate.limit_price_gate_ticks is not None:
        raise ValueError("frozen ordinary price hard gate must be disabled")
    if gate.response_lookback_seconds != 1.0:
        raise ValueError("frozen response lookback must be exactly 1 second")
    declared_hash = str(document.get("candidate_gate_config_hash", "")).strip()
    if declared_hash != gate.config_hash:
        raise ValueError("frozen candidate gate config hash mismatch")
    provenance = document.get("provenance")
    candidate_hash = (
        str(provenance.get("kernel_candidate_hash", "")).strip()
        if isinstance(provenance, Mapping)
        else ""
    )
    if len(candidate_hash) != 64 or any(
        character not in "0123456789abcdef" for character in candidate_hash
    ):
        raise ValueError("frozen gate bundle candidate hash is invalid")
    quote_evidence = document.get("quote_tick_evidence")
    if not isinstance(quote_evidence, Mapping) or not quote_evidence:
        raise ValueError("frozen bundle quote tick evidence is missing")
    quote_hashes = _collect_sha256_values(
        quote_evidence,
        keys={"quote_metadata_hash", "sha256"},
    )
    declared_content_hash = str(
        document.get("bundle_content_sha256", "")
    ).strip()
    portable = {
        key: value
        for key, value in document.items()
        if key not in {"created_utc", "bundle_content_sha256"}
    }
    actual_content_hash = hashlib.sha256(
        json.dumps(
            portable,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    if declared_content_hash != actual_content_hash:
        raise ValueError("frozen bundle content hash mismatch")
    return FrozenGateBundle(
        path=source,
        schema_version=str(document["schema_version"]),
        bundle_sha256=declared_content_hash,
        candidate_hash=candidate_hash,
        price_unit_semantics=str(document["price_unit_semantics"]),
        quote_metadata_hashes=tuple(sorted(quote_hashes)),
        gate=gate,
    )


def _collect_sha256_values(
    value: object,
    *,
    keys: set[str],
) -> set[str]:
    values: set[str] = set()
    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            key = str(raw_key)
            if (
                key in keys
                and isinstance(child, str)
                and len(child) == 64
                and all(character in "0123456789abcdef" for character in child)
            ):
                values.add(child)
            values.update(_collect_sha256_values(child, keys=keys))
    elif isinstance(value, (list, tuple)):
        for child in value:
            values.update(_collect_sha256_values(child, keys=keys))
    return values


@dataclass(frozen=True)
class EngineConfig:
    coverage_thresholds: CoverageThresholds = field(
        default_factory=lambda: CoverageThresholds(count=0.0, qty=0.0, amount=0.0)
    )
    price_tick_scale: float = 10000.0
    prestate_top_n: int = 5
    trade_lookback_ms: int = 1000
    event_replay_mode: str = "legacy"
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS
    kernel_floor: float = 0.01
    pair_candidate_window_seconds: float = 3.0
    pair_candidate_window_events: int | None = None
    quantity_gate_fraction: float | None = None
    limit_price_gate_ticks: int | None = None
    response_lookback_seconds: float = 1.0
    frozen_gate_bundle_hash: str = ""
    phase: str = "all"
    train_artifact_mode: str = "full"
    pair_scoring_mode: str = "store"
    response_execution_mode: str = "legacy"
    stock_scoring_mode: str = "reference"
    order_audit_storage: str = "full"
    capture_exactness_evidence: bool = False
    capture_order_scores: bool = False
    capture_version_comparisons: bool = True
    frozen_calibration_replay_through_date: str = ""
    output_root: Path = field(default_factory=lambda: DEFAULT_OUTPUT_ROOT)
    window_spec: FactorWindowSpec = field(default_factory=default_factor_window_spec)

    def __post_init__(self) -> None:
        if not isinstance(self.replay_options, ReplayOptions):
            raise TypeError("replay_options must be ReplayOptions")
        if not isinstance(self.coverage_thresholds, CoverageThresholds):
            raise TypeError("coverage_thresholds must be CoverageThresholds")
        if not isinstance(self.window_spec, FactorWindowSpec):
            raise TypeError("window_spec must be a FactorWindowSpec")
        object.__setattr__(self, "price_tick_scale", _positive(self.price_tick_scale, "price_tick_scale"))
        if int(self.prestate_top_n) <= 0:
            raise ValueError("prestate_top_n must be positive")
        if int(self.trade_lookback_ms) <= 0:
            raise ValueError("trade_lookback_ms must be positive")
        floor = float(self.kernel_floor)
        if not 0.0 < floor < 1.0:
            raise ValueError("kernel_floor must be inside (0, 1)")
        object.__setattr__(self, "prestate_top_n", int(self.prestate_top_n))
        object.__setattr__(self, "trade_lookback_ms", int(self.trade_lookback_ms))
        event_replay_mode = str(self.event_replay_mode).strip().lower()
        if event_replay_mode not in EVENT_REPLAY_MODES:
            raise ValueError(
                "event_replay_mode must be one of: "
                + ", ".join(EVENT_REPLAY_MODES)
            )
        object.__setattr__(self, "event_replay_mode", event_replay_mode)
        object.__setattr__(self, "kernel_floor", floor)
        object.__setattr__(
            self,
            "pair_candidate_window_seconds",
            _positive(self.pair_candidate_window_seconds, "pair_candidate_window_seconds"),
        )
        pair_events = self.pair_candidate_window_events
        if pair_events is not None:
            pair_events = int(pair_events)
            if (
                pair_events <= 0
                or float(pair_events)
                != float(self.pair_candidate_window_events)
            ):
                raise ValueError(
                    "pair_candidate_window_events must be a positive integer "
                    "or None"
                )
        object.__setattr__(self, "pair_candidate_window_events", pair_events)
        gate_config = CandidateGateConfig(
            pair_horizon_seconds=self.pair_candidate_window_seconds,
            event_horizon=pair_events,
            quantity_gate_fraction=self.quantity_gate_fraction,
            limit_price_gate_ticks=self.limit_price_gate_ticks,
            response_lookback_seconds=self.response_lookback_seconds,
        )
        object.__setattr__(
            self,
            "quantity_gate_fraction",
            gate_config.quantity_gate_fraction,
        )
        object.__setattr__(
            self,
            "limit_price_gate_ticks",
            gate_config.limit_price_gate_ticks,
        )
        object.__setattr__(
            self,
            "response_lookback_seconds",
            _positive(
                self.response_lookback_seconds,
                "response_lookback_seconds",
            ),
        )
        frozen_gate_bundle_hash = str(self.frozen_gate_bundle_hash).strip().lower()
        if frozen_gate_bundle_hash and (
            len(frozen_gate_bundle_hash) != 64
            or any(character not in "0123456789abcdef" for character in frozen_gate_bundle_hash)
        ):
            raise ValueError("frozen_gate_bundle_hash must be an empty value or SHA-256")
        object.__setattr__(
            self,
            "frozen_gate_bundle_hash",
            frozen_gate_bundle_hash,
        )
        phase = str(self.phase).strip().lower()
        if phase not in {"all", "train", "score"}:
            raise ValueError("phase must be one of: all, train, score")
        object.__setattr__(self, "phase", phase)
        train_artifact_mode = str(self.train_artifact_mode).strip().lower()
        if train_artifact_mode not in TRAIN_ARTIFACT_MODES:
            raise ValueError(
                "train_artifact_mode must be one of: "
                + ", ".join(TRAIN_ARTIFACT_MODES)
            )
        object.__setattr__(
            self,
            "train_artifact_mode",
            train_artifact_mode,
        )
        pair_scoring_mode = str(self.pair_scoring_mode).strip().lower()
        if pair_scoring_mode not in PAIR_SCORING_MODES:
            raise ValueError(
                "pair_scoring_mode must be one of: "
                + ", ".join(PAIR_SCORING_MODES)
            )
        object.__setattr__(self, "pair_scoring_mode", pair_scoring_mode)
        if self.order_audit_storage not in ('full', 'summary', 'both'):
            raise ValueError('unsupported order audit storage mode')
        stock_scoring_mode = str(self.stock_scoring_mode).strip().lower()
        if stock_scoring_mode not in ('reference', 'matrix'):
            raise ValueError('stock_scoring_mode must be reference or matrix')
        object.__setattr__(self, 'stock_scoring_mode', stock_scoring_mode)
        response_execution_mode = str(
            self.response_execution_mode
        ).strip().lower()
        if response_execution_mode not in RESPONSE_EXECUTION_MODES:
            raise ValueError(
                "response_execution_mode must be one of: "
                + ", ".join(sorted(RESPONSE_EXECUTION_MODES))
            )
        object.__setattr__(
            self,
            "response_execution_mode",
            response_execution_mode,
        )
        object.__setattr__(
            self,
            "capture_exactness_evidence",
            bool(self.capture_exactness_evidence),
        )
        object.__setattr__(
            self,
            "capture_order_scores",
            bool(self.capture_order_scores),
        )
        replay_through = str(
            self.frozen_calibration_replay_through_date
        ).strip()
        if replay_through:
            parsed_replay_through = pd.Timestamp(replay_through)
            if (
                pd.isna(parsed_replay_through)
                or parsed_replay_through.date().isoformat() != replay_through
            ):
                raise ValueError(
                    "frozen_calibration_replay_through_date must be a "
                    "canonical date or empty"
                )
        object.__setattr__(
            self,
            "frozen_calibration_replay_through_date",
            replay_through,
        )
        object.__setattr__(self, "output_root", Path(self.output_root).expanduser().resolve())

    @property
    def config_hash(self) -> str:
        payload = {
            "schema_version": FORMAL_ENGINE_SCHEMA_VERSION,
            "scoring_implementation_contract": SPECIAL_LANE_SIMILARITY_CONTRACT,
            "coverage_thresholds": asdict(self.coverage_thresholds),
            "price_tick_scale": self.price_tick_scale,
            "prestate_top_n": self.prestate_top_n,
            "trade_lookback_ms": self.trade_lookback_ms,
            "event_replay_mode": self.event_replay_mode,
            "kernel_floor": self.kernel_floor,
            "pair_candidate_window_seconds": self.pair_candidate_window_seconds,
            "pair_candidate_window_events": self.pair_candidate_window_events,
            "quantity_gate_fraction": self.quantity_gate_fraction,
            "limit_price_gate_ticks": self.limit_price_gate_ticks,
            "response_lookback_seconds": self.response_lookback_seconds,
            "candidate_gate_config_hash": self.candidate_gate_config.config_hash,
            "frozen_gate_bundle_hash": self.frozen_gate_bundle_hash,
            "train_artifact_mode": self.train_artifact_mode,
            "pair_scoring_mode": self.pair_scoring_mode,
            "response_execution_mode": self.response_execution_mode,
            "capture_order_scores": self.capture_order_scores,
            "frozen_calibration_replay_through_date": (
                self.frozen_calibration_replay_through_date
            ),
            "factor_window_id": self.window_spec.window_id,
            "factor_window_token": self.window_spec.output_token,
            "factor_window_spec_hash": self.window_spec.spec_hash,
        }
        if self.replay_options.enabled:
            payload["replay_options"] = self.replay_options.metadata()
        return _mapping_hash(payload)

    @property
    def candidate_gate_config(self) -> CandidateGateConfig:
        return CandidateGateConfig(
            pair_horizon_seconds=self.pair_candidate_window_seconds,
            event_horizon=self.pair_candidate_window_events,
            quantity_gate_fraction=self.quantity_gate_fraction,
            limit_price_gate_ticks=self.limit_price_gate_ticks,
            response_lookback_seconds=self.response_lookback_seconds,
        )

    @property
    def pair_candidate_window_nanoseconds(self) -> int:
        return self.candidate_gate_config.pair_horizon_nanoseconds


@dataclass(frozen=True)
class FactorTelemetry:
    specification_id: str
    base_logic: str
    status: str
    reason: str
    horizon_anchor_column: str
    horizon_seconds: float | None
    score_na_count: int
    right_censored_count: int


@dataclass(frozen=True)
class FormalStockDayResult:
    row: pd.DataFrame
    telemetry: tuple[FactorTelemetry, ...]
    formal_columns: tuple[str, ...]
    pair_candidates: PairCandidateStore | ReducedPairCandidateSource | None
    historical_observation_primitives: HistoricalObservationPrimitives | None = None
    historical_observation_kinds: tuple[str, ...] = ()
    phase_seconds: Mapping[str, float] = field(default_factory=dict)
    scorer_phase_seconds: Mapping[str, float] = field(default_factory=dict)
    cache_counts: Mapping[str, int] = field(default_factory=dict)
    retained_bytes_by_cache: Mapping[str, int] = field(default_factory=dict)
    pair_reduction_counts: Mapping[str, int] = field(default_factory=dict)
    pair_reduction_telemetry: Mapping[str, object] = field(default_factory=dict)
    exactness_evidence: Mapping[str, object] = field(default_factory=dict)
    proxy_bank_telemetry: Mapping[str, object] = field(default_factory=dict)
    audit_tables: Mapping[str, object] = field(default_factory=dict)
    order_ids: np.ndarray | None = None
    order_scores: Mapping[str, np.ndarray] = field(default_factory=dict)
    order_observable: Mapping[str, np.ndarray] = field(default_factory=dict)
    calibration_primitives: Mapping[str, np.ndarray] = field(default_factory=dict)
    factor_window_id: str = "open1h_v1"
    factor_window_token: str = "win_0930_1030"
    factor_window_spec_hash: str = ""
    replay_metadata: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class FormalDayResult:
    panel: pd.DataFrame
    telemetry: tuple[FactorTelemetry, ...]
    shard_path: Path
    telemetry_path: Path


def _produce_pair_candidate_source(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    execution: PairExecutionPlan,
    pair_scoring_mode: str,
    pair_candidate_staging_path: (
        str | Path | PairCandidateBuildTarget | None
    ),
    pair_candidate_sinks: Sequence[object],
    source_events: pd.DataFrame | None = None,
    max_wall_seconds: float = 3.0,
    max_event_count: int | None = None,
    candidate_gate_config: CandidateGateConfig | None = None,
    date: str,
    code: str,
    window_token: str | None = None,
    quote_tick_metadata: QuoteTickMetadata | None = None,
    batch_config: PairCandidateBatchConfig = PairCandidateBatchConfig(),
    compute_logical_fingerprint: bool = True,
    collect_replacement_order_ids: bool = True,
    full_enumeration_audit: bool = True,
    candidate_batch_workers: int = 1,
    candidate_batch_queue_depth: int | None = None,
    cancel_shard_index: int = 0,
    cancel_shard_count: int = 1,
    cancel_shard_mode: str = "contiguous",
    prepared_inputs: PreparedPairCandidateInputs | None = None,
    projected_columns: Sequence[str] | None = None,
    pair_candidate_replay: object | None = None,
) -> PairCandidateStore | ReducedPairCandidateSource:
    """Produce one pair stream and select a materialized or summary source."""

    summary_sink = PairStreamSummarySink(
        compute_logical_fingerprint=compute_logical_fingerprint,
        collect_replacement_order_ids=collect_replacement_order_ids,
    )
    sinks: list[object] = [summary_sink]
    from .visible_candidate_policy import active_policy
    if active_policy() is not None and not active_policy().online_pair_reduction:
        from .formal_memory_pairs import MemoryPairCandidateSink
        sinks.append(MemoryPairCandidateSink(maximum_bytes=active_policy().candidate_memory_budget))
    if execution.create_parquet_sink:
        target = (
            pair_candidate_staging_path
            if pair_candidate_staging_path is not None
            else _unique_pair_staging_path(
                formal_pair_candidate_staging_root(
                    DEFAULT_OUTPUT_ROOT,
                    window_token=window_token,
                )
                / "components.parquet"
            )
        )
        sinks.append(
            ParquetPairCandidateSink(
                target=target,
                batch_config=batch_config,
            )
        )
    sinks.extend(pair_candidate_sinks)
    from .formal_memory_pairs import CurrentRunPairReplay
    for sink in pair_candidate_sinks:
        if isinstance(sink, CurrentRunPairReplay):
            sink.prepared_inputs = prepared_inputs
    resolved_gate_config = candidate_gate_config or CandidateGateConfig(
        pair_horizon_seconds=max_wall_seconds,
        event_horizon=max_event_count,
    )
    # A complete logical fingerprint consumes the full canonical candidate row.
    if compute_logical_fingerprint or execution.create_parquet_sink:
        projected_columns = None
    if pair_candidate_replay is not None and pair_candidate_replay.ready:
        if execution.create_parquet_sink or compute_logical_fingerprint or collect_replacement_order_ids:
            raise ValueError('current-run candidate replay requires reduced array consumers')
        outcome = pair_candidate_replay.replay(sinks=sinks, lifecycle=lifecycle,
            event_prestate=event_prestate, gate=resolved_gate_config, quote=quote_tick_metadata,
            date=date, code=code, cancel_shard_index=cancel_shard_index,
            cancel_shard_count=cancel_shard_count, cancel_shard_mode=cancel_shard_mode,
            projected_columns=projected_columns)
    else:
        outcome = produce_pair_candidate_stream(
            lifecycle,
            event_prestate,
            sinks=sinks,
            source_events=source_events,
            max_wall_seconds=(
                resolved_gate_config.pair_horizon_nanoseconds / 1_000_000_000
            ),
            max_event_count=max_event_count,
            candidate_gate_config=resolved_gate_config,
            date=date,
            code=code,
            quote_tick_metadata=quote_tick_metadata,
            batch_config=batch_config,
            full_enumeration_audit=full_enumeration_audit,
            candidate_batch_workers=candidate_batch_workers,
            candidate_batch_queue_depth=candidate_batch_queue_depth,
            cancel_shard_index=cancel_shard_index,
            cancel_shard_count=cancel_shard_count,
            cancel_shard_mode=cancel_shard_mode,
            prepared_inputs=prepared_inputs,
            projected_columns=projected_columns,
        )
    summary = next(
        (
            value
            for value in outcome.sink_results
            if isinstance(value, PairStreamSummary)
        ),
        None,
    )
    if summary is None:
        raise RuntimeError("pair stream did not return its required summary")
    reduction_result = next(
        (
            value
            for value in outcome.sink_results
            if type(value).__name__ == "PairReductionResult"
        ),
        None,
    )
    store = next(
        (
            value
            for value in outcome.sink_results
            if isinstance(value, PairCandidateStore)
        ),
        None,
    )
    if execution.create_parquet_sink:
        if store is None:
            raise RuntimeError("pair execution required a materialized source")
        store._pair_scoring_mode = pair_scoring_mode
        store._pair_reduction_result = reduction_result
        store._logical_fingerprint = summary.logical_fingerprint
        return store
    if store is not None and active_policy() is not None:
        store._stream_telemetry = outcome.telemetry.as_payload()
        store._logical_fingerprint = summary.logical_fingerprint
        return store
    if store is not None:
        raise RuntimeError("non-materialized pair execution created a store")
    if active_policy() is not None and active_policy().online_pair_reduction:
        from .visible_stream_execution import VisibleReductionBundle, VisibleReducedPairSource
        bundle = next(value for value in outcome.sink_results if isinstance(value, VisibleReductionBundle))
        return VisibleReducedPairSource(summary=summary,bundle=bundle,policy=active_policy(),
            telemetry=outcome.telemetry.as_payload(),date=date,code=code)
    return ReducedPairCandidateSource(
        summary=summary,
        _pair_scoring_mode=pair_scoring_mode,
        _pair_reduction_result=reduction_result,
        _stream_telemetry=outcome.telemetry.as_payload(),
        date=date,
        code=code,
    )


def make_open5m_kernel_calibration_sink(
    scratch_root: str | Path,
    *,
    run_id: str,
    date: str,
    code: str,
    candidate_window_nanoseconds: int,
    evidence_start: str = "09:30:00",
    evidence_end_exclusive: str = "09:35:00",
    artifact_metadata: Mapping[str, object] | None = None,
) -> CalibrationObservabilitySink:
    """Bind the unbiased calibration fragment sink to its evidence window."""

    from .formal_derived_fragments import Open5mKernelCalibrationSink

    day = pd.Timestamp(date).date().isoformat()
    start_ns = pd.Timestamp(f"{day} {evidence_start}").value
    end_ns = pd.Timestamp(f"{day} {evidence_end_exclusive}").value
    fragment_sink = Open5mKernelCalibrationSink(
        scratch_root,
        run_id=run_id,
        date=day,
        code=code,
        artifact_metadata=artifact_metadata,
    )
    return CalibrationObservabilitySink(
        fragment_sink,
        evidence_start_ns=start_ns,
        evidence_end_exclusive_ns=end_ns,
        candidate_window_ns=candidate_window_nanoseconds,
    )


def _prepare_direct_pair_inputs(
    windows: EventWindows,
    event_prestate: pd.DataFrame,
    *,materialize_lifecycle: bool=True,replayed_children: ReplayedPairChildren | None=None,
) -> tuple[pd.DataFrame | None, PreparedPairCandidateInputs]:
    from .szse_replay import observable_factor_windows
    observable_windows = observable_factor_windows(windows, event_prestate)
    if observable_windows is not windows:
        replayed_children = None
    windows = observable_windows
    if windows.canonical_block is None:
        raise ValueError("direct pair preparation requires a canonical event block")
    block = windows.canonical_block
    events = block.frame.iloc[block.replay_positions] if len(block.future_positions) else block.frame
    if events.empty:
        raise NoEvidenceOrders("formal stock-day has no evidence-window order")
    dates = events["ts"].dt.normalize().drop_duplicates()
    codes = events["code"].astype(str).drop_duplicates()
    channels = events["channel_no"].astype("int64").drop_duplicates()
    if len(dates) != 1 or len(codes) != 1 or len(channels) != 1:
        raise ValueError("direct pair preparation requires one stock-day channel")
    event_seq = events["seq"].to_numpy(dtype=np.int64, copy=False)
    if np.any(event_seq[1:] <= event_seq[:-1]) and len(np.unique(event_seq)) != len(event_seq):
        raise ValueError(
            "formal lifecycle requires unique seq within the stock-day channel"
        )

    kinds = events["etype"].astype(str).to_numpy(copy=False)
    views = events["formal_view"].astype(str).to_numpy(copy=False)
    target_mask = (kinds == "order") & (views == "evidence")
    target_event_positions = np.flatnonzero(target_mask)
    if not target_event_positions.size:
        raise NoEvidenceOrders("formal stock-day has no evidence-window order")
    target_event_positions = target_event_positions[
        np.argsort(event_seq[target_event_positions], kind="stable")
    ]
    order_id = events["order_id"].to_numpy(dtype=np.int64, copy=False)[target_event_positions]
    if len(np.unique(order_id)) != len(order_id):
        raise ValueError("pair candidate lifecycle requires unique order_id")
    submit_seq = event_seq[target_event_positions]

    prestate_orders = event_prestate.loc[
        event_prestate["event_leg"].eq("order"),
        ["seq", "action_order_id", "amount_reference_price_tick_pre", "best_bid_tick_pre", "best_ask_tick_pre"],
    ]
    prestate_seq = pd.to_numeric(prestate_orders["seq"], errors="coerce").to_numpy(dtype=np.int64, copy=False)
    prestate_ids = pd.to_numeric(prestate_orders["action_order_id"], errors="coerce").to_numpy(dtype=np.int64, copy=False)
    prestate_aligned = (np.array_equal(prestate_seq, submit_seq) and np.array_equal(prestate_ids, order_id))
    if not prestate_aligned:
        prestate_keys = pairing._structured_pair_keys(prestate_seq, prestate_ids)
        prestate_sort = np.argsort(prestate_keys, kind="stable")
        prestate_keys = prestate_keys[prestate_sort]
        if prestate_keys.size:
            duplicate = (
                (prestate_keys["seq"][1:] == prestate_keys["seq"][:-1])
                & (prestate_keys["order_id"][1:] == prestate_keys["order_id"][:-1])
            )
            if duplicate.any():
                raise ValueError("duplicate order event pre-state row")
        order_keys = pairing._structured_pair_keys(submit_seq, order_id)

    def prestate_values(column: str) -> np.ndarray:
        values = pd.to_numeric(
            prestate_orders[column], errors="coerce"
        ).to_numpy(dtype=np.float64, copy=True)
        if prestate_aligned:
            return values
        return pairing._lookup_structured_keys(
            prestate_keys,
            values[prestate_sort],
            order_keys,
            missing=np.nan,
        )

    side_text = normalized_text(events["side"].iloc[target_event_positions].astype(str), strip=True).to_numpy()
    side_code = np.where(side_text == "B", 1, np.where(side_text == "S", -1, 0))
    ord_type_text = (
        normalized_text(events["ord_type"].iloc[target_event_positions].astype(str), strip=True).to_numpy()
    )
    ord_type_code = np.where(
        ord_type_text == "L",
        1,
        np.where(ord_type_text == "M", 2, np.where(ord_type_text == "U", 3, 0)),
    ).astype(np.int8)
    submit_price_tick = events["price_tick"].to_numpy(dtype=np.float64, copy=False)[target_event_positions]
    effective_price = prestate_values("amount_reference_price_tick_pre")
    limit_fallback = (ord_type_code == 1) & (
        ~np.isfinite(effective_price) | (effective_price <= 0)
    )
    effective_price[limit_fallback] = submit_price_tick[limit_fallback]
    empty_events = np.empty(len(target_event_positions), dtype=object)
    empty_events.fill(None)
    event_qty = events["qty"].to_numpy(dtype=np.float64, copy=False)
    event_ts_ns = events["ts"].to_numpy(dtype="datetime64[ns]").view(np.int64)
    orders = pairing._OrderColumns(
        date=pd.Timestamp(dates.iloc[0]).date().isoformat(),
        code=str(codes.iloc[0]),
        order_id=order_id,
        submit_seq=submit_seq,
        submit_ts_ns=event_ts_ns[target_event_positions],
        side_code=side_code.astype(np.int8),
        ord_type_code=ord_type_code,
        submit_price_tick=submit_price_tick,
        pre_best_bid_tick=prestate_values("best_bid_tick_pre"),
        pre_best_ask_tick=prestate_values("best_ask_tick_pre"),
        effective_price_tick_pre=effective_price,
        submit_qty=event_qty[target_event_positions],
        channel_no=events["channel_no"].to_numpy(dtype=np.int64, copy=False)[target_event_positions],
        canonical_position=np.arange(len(target_event_positions), dtype=np.int64),
        trade_events=empty_events.copy(),
        cancel_events=empty_events.copy(),
    )
    # The direct path takes one float64 prefix sum across all orders.
    if (not materialize_lifecycle and replayed_children is not None
            and replayed_children.window_spec_hash == windows.window_spec.spec_hash
            and replayed_children.quantity_total <= 2**53):
        reused = replayed_children.bind(orders)
        if reused is not None:
            return None, reused

    id_sort = np.argsort(order_id, kind="stable")
    sorted_ids = order_id[id_sort]

    def lookup_order_positions(ids: np.ndarray) -> np.ndarray:
        query = np.asarray(ids, dtype=np.int64)
        positions = np.searchsorted(sorted_ids, query, side="left")
        valid = positions < len(sorted_ids)
        clipped = np.minimum(positions, len(sorted_ids) - 1)
        valid &= sorted_ids[clipped] == query
        result = np.full(query.shape, -1, dtype=np.int64)
        result[valid] = id_sort[clipped[valid]]
        return result

    trade_positions = np.flatnonzero(kinds == "trade")
    cancel_positions = np.flatnonzero(kinds == "cancel")
    child_order_positions = np.concatenate(
        [
            lookup_order_positions(
                events["bid_id"].to_numpy(dtype=np.int64, copy=False)[trade_positions]
            ),
            lookup_order_positions(
                events["ask_id"].to_numpy(dtype=np.int64, copy=False)[trade_positions]
            ),
            lookup_order_positions(
                events["order_id"].to_numpy(dtype=np.int64, copy=False)[cancel_positions]
            ),
        ]
    )
    child_event_positions = np.concatenate(
        [trade_positions, trade_positions, cancel_positions]
    )
    child_is_trade = np.concatenate(
        [
            np.ones(len(trade_positions) * 2, dtype=np.bool_),
            np.zeros(len(cancel_positions), dtype=np.bool_),
        ]
    )
    valid_child = child_order_positions >= 0
    clipped_child = np.maximum(child_order_positions, 0)
    valid_child &= (
        child_event_positions > target_event_positions[clipped_child]
    )
    child_order_positions = child_order_positions[valid_child]
    child_event_positions = child_event_positions[valid_child]
    child_is_trade = child_is_trade[valid_child]
    child_seq = event_seq[child_event_positions]
    child_qty = event_qty[child_event_positions]
    child_ts_ns = event_ts_ns[child_event_positions]
    valid_quantity = np.isfinite(child_qty) & (child_qty >= 0.0)
    child_order_positions = child_order_positions[valid_quantity]
    child_is_trade = child_is_trade[valid_quantity]
    child_seq = child_seq[valid_quantity]
    child_qty = child_qty[valid_quantity]
    child_ts_ns = child_ts_ns[valid_quantity]
    child_order = np.lexsort((child_seq, child_order_positions))
    child_order_positions = child_order_positions[child_order]
    child_is_trade = child_is_trade[child_order]
    child_seq = child_seq[child_order]
    child_qty = child_qty[child_order]
    child_ts_ns = child_ts_ns[child_order]
    child_counts = np.bincount(
        child_order_positions,
        minlength=len(orders),
    )
    child_offsets = np.concatenate(
        [np.array([0], dtype=np.int64), np.cumsum(child_counts, dtype=np.int64)]
    )
    cumulative_consumed = np.cumsum(child_qty, dtype=np.float64)
    cumulative_trades = np.cumsum(
        child_is_trade & (child_qty > 0.0),
        dtype=np.int64,
    )
    group_prefix_qty = np.zeros(len(orders), dtype=np.float64)
    group_prefix_trades = np.zeros(len(orders), dtype=np.int64)
    noninitial = child_offsets[:-1] > 0
    group_prefix_qty[noninitial] = cumulative_consumed[
        child_offsets[:-1][noninitial] - 1
    ]
    group_prefix_trades[noninitial] = cumulative_trades[
        child_offsets[:-1][noninitial] - 1
    ]
    repeated_prefix_qty = np.repeat(group_prefix_qty, child_counts)
    repeated_prefix_trades = np.repeat(group_prefix_trades, child_counts)
    cumulative_consumed -= repeated_prefix_qty
    cumulative_trades -= repeated_prefix_trades
    csr = pairing._ChildEventCSR(
        child_offsets=child_offsets,
        child_seq=child_seq.astype(np.int64, copy=False),
        child_cum_consumed=cumulative_consumed,
        child_cum_trade_count=cumulative_trades,
    )

    is_cancel = ~child_is_trade
    cancel_old_position = child_order_positions[is_cancel]
    cancel_seq = child_seq[is_cancel].astype(np.int64, copy=False)
    cancel_qty = child_qty[is_cancel]
    cancel_cumulative = cumulative_consumed[is_cancel]
    remaining_before = (
        orders.submit_qty[cancel_old_position]
        - cancel_cumulative
        + cancel_qty
    )
    remaining_after = remaining_before - cancel_qty
    cancel_counts = np.bincount(
        cancel_old_position,
        minlength=len(orders),
    )
    cancel_offsets = np.concatenate(
        [np.array([0], dtype=np.int64), np.cumsum(cancel_counts, dtype=np.int64)]
    )
    cancel_ordinals = np.arange(len(cancel_old_position), dtype=np.int64) - np.repeat(
        cancel_offsets[:-1], cancel_counts
    )
    cancel_ts_ns = child_ts_ns[is_cancel].astype(np.int64, copy=False)
    valid_cancel = (
        (orders.side_code[cancel_old_position] != 0)
        & np.isfinite(remaining_before)
        & np.isfinite(remaining_after)
        & (remaining_before >= 0.0)
        & (remaining_after >= 0.0)
        & (remaining_after <= remaining_before)
        & (cancel_qty > 0.0)
        & (cancel_ts_ns != np.iinfo(np.int64).min)
    )
    cancels = pairing._CancelColumns(
        cancel_old_position=cancel_old_position[valid_cancel],
        cancel_original_ordinal=cancel_ordinals[valid_cancel],
        cancel_seq=cancel_seq[valid_cancel],
        cancel_ts_ns=cancel_ts_ns[valid_cancel],
        remaining_before=remaining_before[valid_cancel],
        cancel_event_qty=cancel_qty[valid_cancel],
    )
    prepared=PreparedPairCandidateInputs(orders=orders,cancels=cancels,child_csr=csr)
    if not materialize_lifecycle:
        return None,prepared
    side_values = np.where(
        orders.side_code == 1,
        "B",
        np.where(orders.side_code == -1, "S", ""),
    )
    ord_type_values = np.select(
        [
            orders.ord_type_code == 1,
            orders.ord_type_code == 2,
            orders.ord_type_code == 3,
        ],
        ["L", "M", "U"],
        default="",
    )
    empty_events = np.empty(len(orders), dtype=object)
    empty_events.fill(None)

    def optional_integer_values(values: np.ndarray):
        finite = np.isfinite(values)
        selected = values[finite]
        if len(values) and np.all(selected >= -(2.**63)) and np.all(selected < 2.**63):
            if finite.all():
                return values.astype(np.int64)
            result = np.empty(len(values), dtype=object)
            result[finite] = selected.astype(np.int64)
            result[~finite] = pd.NA
            return result
        return [
            int(value) if np.isfinite(value) else pd.NA
            for value in values
        ]

    pre_best_bid_values = optional_integer_values(
        orders.pre_best_bid_tick
    )
    pre_best_ask_values = optional_integer_values(
        orders.pre_best_ask_tick
    )
    effective_price_values = optional_integer_values(
        orders.effective_price_tick_pre
    )
    lifecycle = pd.DataFrame(
        {
            "date": np.repeat(orders.date, len(orders)),
            "code": np.repeat(orders.code, len(orders)),
            "channel_no": orders.channel_no,
            "order_id": orders.order_id,
            "submit_seq": orders.submit_seq,
            "submit_ts": events["ts"].to_numpy(copy=False)[target_event_positions],
            "side": side_values,
            "ord_type": ord_type_values,
            "submit_price_tick": events["price_tick"].to_numpy(copy=False)[target_event_positions],
            "submit_qty": events["qty"].to_numpy(copy=False)[target_event_positions],
            "pre_best_bid_tick": pre_best_bid_values,
            "pre_best_ask_tick": pre_best_ask_values,
            "effective_price_tick_pre": effective_price_values,
            "amount_reference_price_tick_pre": effective_price_values,
            "trade_events": empty_events.copy(),
            "cancel_events": empty_events.copy(),
        },
        columns=PAIR_LIFECYCLE_COLUMNS,
    )
    terminal_positions = np.full(len(orders), len(child_seq), dtype=np.int64)
    exhausted = cumulative_consumed >= orders.submit_qty[child_order_positions]
    np.minimum.at(terminal_positions, child_order_positions[exhausted], np.flatnonzero(exhausted))
    closed = terminal_positions < len(child_seq)
    terminal_times = np.full(len(orders), (pd.Timestamp(orders.date) + pd.Timedelta(hours=windows.window_spec.evidence_end_exclusive.hour, minutes=windows.window_spec.evidence_end_exclusive.minute, seconds=windows.window_spec.evidence_end_exclusive.second)).to_datetime64().astype("datetime64[ns]"), dtype="datetime64[ns]")
    terminal_sequences = np.full(len(orders), np.nan)
    terminal_times[closed] = child_ts_ns[terminal_positions[closed]].astype("datetime64[ns]")
    terminal_sequences[closed] = child_seq[terminal_positions[closed]]
    lifecycle["terminal_ts"] = terminal_times
    lifecycle["terminal_seq"] = terminal_sequences
    lifecycle["amount_reference_price_tick_pre"] = pd.array(
        lifecycle["amount_reference_price_tick_pre"], dtype="Int64"
    )
    lifecycle.attrs.update(
        {
            "lifecycle_schema_version": FORMAL_LIFECYCLE_SCHEMA_VERSION,
            "lifecycle_projection": "pair_candidate_columns_v1",
            "factor_window_id": windows.window_spec.window_id,
            "factor_window_spec_hash": windows.window_spec.spec_hash,
            "child_event_window_spec_hash": windows.window_spec.spec_hash,
            "window": windows.window_spec.output_token,
        }
    )
    return lifecycle, prepared


def build_shared_artifacts(
    events: pd.DataFrame | CanonicalEventBlock,
    *,
    prestate_top_n: int = 5,
    trade_lookback_ms: int = 1000,
    event_replay_mode: str = "legacy",
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS,
    replay_plan: object | None = None,
    factor_input: FactorInput | None = None,
    event_prestate_observer: Callable | None = None,
    pair_candidate_window_seconds: float = 3.0,
    pair_candidate_window_events: int | None = None,
    quantity_gate_fraction: float | None = None,
    limit_price_gate_ticks: int | None = None,
    response_lookback_seconds: float = 1.0,
    historical_baselines: Mapping[str, pd.DataFrame] | None = None,
    pair_candidate_staging_path: str | Path | PairCandidateBuildTarget | None = None,
    pair_candidate_sinks: Sequence[object] = (),
    pair_execution_plan: PairExecutionPlan | None = None,
    pair_scoring_mode: str = "store",
    required_artifacts: Iterable[Artifact | str] | None = None,
    window_spec: FactorWindowSpec | None = None,
    retain_market_impacts_dataframe: bool = True,
    capture_exactness_evidence: bool = False,
    compute_pair_logical_fingerprint: bool = True,
    collect_pair_replacement_order_ids: bool = True,
    full_pair_enumeration_audit: bool = True,
    pair_candidate_batch_workers: int = 1,
    pair_candidate_batch_queue_depth: int | None = None,
    pair_cancel_shard_index: int = 0,
    pair_cancel_shard_count: int = 1,
    pair_cancel_shard_mode: str = "contiguous",
    pair_cancel_workers: int = 1,
    pair_cpu_slot_root: str | Path | None = None,
    quote_tick_metadata: QuoteTickMetadata | None = None,
    pair_candidate_batch_config: PairCandidateBatchConfig = PairCandidateBatchConfig(),
    pair_candidate_projected_columns: Sequence[str] | None = None,
    event_prestate_projected_columns: Sequence[str] | None = None,
    event_prestate_emitted_legs: Sequence[str] | None = None,
    prepared_event_prestate: pd.DataFrame | None = None,
    prepared_pair_lifecycle: pd.DataFrame | None = None,
    build_pair_stock_context_on_return: bool = True,
    pair_lifecycle_projection: bool = False,
    pair_direct_preparation: bool = False,
    pair_candidate_replay: object | None = None,
) -> SharedArtifacts:
    """Lazily build the selected shared artifacts once for one stock-day."""
    return _SharedArtifactBuild(
        events=events,
        prestate_top_n=prestate_top_n,
        trade_lookback_ms=trade_lookback_ms,
        event_replay_mode=event_replay_mode,
        replay_options=replay_options,
        replay_plan=replay_plan,
        factor_input=factor_input,
        event_prestate_observer=event_prestate_observer,
        pair_candidate_window_seconds=pair_candidate_window_seconds,
        pair_candidate_window_events=pair_candidate_window_events,
        quantity_gate_fraction=quantity_gate_fraction,
        limit_price_gate_ticks=limit_price_gate_ticks,
        response_lookback_seconds=response_lookback_seconds,
        historical_baselines=historical_baselines,
        pair_candidate_staging_path=pair_candidate_staging_path,
        pair_candidate_sinks=pair_candidate_sinks,
        pair_execution_plan=pair_execution_plan,
        pair_scoring_mode=pair_scoring_mode,
        required_artifacts=required_artifacts,
        window_spec=window_spec,
        retain_market_impacts_dataframe=retain_market_impacts_dataframe,
        capture_exactness_evidence=capture_exactness_evidence,
        compute_pair_logical_fingerprint=compute_pair_logical_fingerprint,
        collect_pair_replacement_order_ids=collect_pair_replacement_order_ids,
        full_pair_enumeration_audit=full_pair_enumeration_audit,
        pair_candidate_batch_workers=pair_candidate_batch_workers,
        pair_candidate_batch_queue_depth=pair_candidate_batch_queue_depth,
        pair_cancel_shard_index=pair_cancel_shard_index,
        pair_cancel_shard_count=pair_cancel_shard_count,
        pair_cancel_shard_mode=pair_cancel_shard_mode,
        pair_cancel_workers=pair_cancel_workers,
        pair_cpu_slot_root=pair_cpu_slot_root,
        quote_tick_metadata=quote_tick_metadata,
        pair_candidate_batch_config=pair_candidate_batch_config,
        pair_candidate_projected_columns=pair_candidate_projected_columns,
        event_prestate_projected_columns=event_prestate_projected_columns,
        event_prestate_emitted_legs=event_prestate_emitted_legs,
        prepared_event_prestate=prepared_event_prestate,
        prepared_pair_lifecycle=prepared_pair_lifecycle,
        build_pair_stock_context_on_return=build_pair_stock_context_on_return,
        pair_lifecycle_projection=pair_lifecycle_projection,
        pair_direct_preparation=pair_direct_preparation,
        pair_candidate_replay=pair_candidate_replay,
    ).run()


class FormalFactorEngine:
    """Run every supported scorer from one shared stock-day artifact bundle."""

    def __init__(
        self,
        *,
        catalog: PreregisterCatalog,
        scorer_registry: ScorerRegistry,
        config: EngineConfig | None = None,
    ) -> None:
        if not isinstance(catalog, PreregisterCatalog):
            raise TypeError("catalog must be PreregisterCatalog")
        if not isinstance(scorer_registry, ScorerRegistry):
            raise TypeError("scorer_registry must be ScorerRegistry")
        self.config = config or EngineConfig()
        self.catalog = catalog.for_window(self.config.window_spec)
        frozen_replay = self.catalog._document.get("frozen_replay_options")
        if frozen_replay is not None:
            options = ReplayOptions(frozen_replay["version"], frozen_replay["post_event_hold"])
            if options.metadata() != frozen_replay or self.config.replay_options not in (DEFAULT_REPLAY_OPTIONS, options):
                raise ValueError("factor replay differs from the frozen parameter contract")
            self.config = replace(self.config, replay_options=options)
        self.feature_scope = self.catalog._document.get("feature_scope")
        self.feature_scope_sha256 = identities_sha256(self.feature_scope) if self.feature_scope is not None else None
        self.scorer_registry = scorer_registry
        self.specifications = self.catalog.supported_specifications(scorer_registry)
        if not self.specifications:
            raise ValueError("no preregistered specifications match the scorer registry")
        self._reset_stock_compilation()
        self.count_proxy_registry = self.catalog.count_proxy_registry
        self.raw_bank = self.count_proxy_registry is not None and self.count_proxy_registry.schema_version == COUNT_PROXY_RAW_BANK_SCHEMA_VERSION
        self.structural_parameters = self.catalog._document.get("open5m_structural_parameters")
        self.stock_day_kernel_reference = self.catalog._document.get("stock_day_kernel_table")
        self._bound_stock_day = None
        self._kernel_table = None
        if self.stock_day_kernel_reference is not None:
            from .formal_grouped_kernel_parameters import table_from_reference
            self._kernel_table = table_from_reference(self.stock_day_kernel_reference)
        if self.raw_bank and self.structural_parameters is None:
            raise ValueError("raw factor bank requires the frozen nine-group structural binding")
        self._count_proxy_alias_by_specification = (
            _count_proxy_alias_by_specification(
                self.catalog._document,
                self.count_proxy_registry,
            )
            if self.count_proxy_registry is not None
            else MappingProxyType({})
        )

    @classmethod
    def from_defaults(cls, *, config: EngineConfig | None = None) -> "FormalFactorEngine":
        from .formal_scorers import build_formal_scorer_registry

        return cls(
            catalog=PreregisterCatalog.from_path(),
            scorer_registry=build_formal_scorer_registry(),
            config=config,
        )

    @property
    def formal_columns(self) -> tuple[str, ...]:
        if self.count_proxy_registry is not None:
            return self.count_proxy_registry.factor_ids
        return tuple(
            column
            for specification in self.specifications
            for column in specification.formal_columns.values()
        )

    @property
    def historical_baseline_kinds(self) -> tuple[str, ...]:
        return required_historical_baseline_kinds(
            self.catalog,
            self.scorer_registry,
        )

    def _reset_stock_compilation(self):
        self._compiled_specifications = {id(spec): spec for spec in self.specifications
            if isinstance(spec.parameters, MappingProxyType)}
        self._compiled_parameters = {}
        self._compiled_pair_coverage = None
        self._compiled_pair_reduction = None

    def _registered_parameters(self, specification, input_options=None):
        identity = id(specification)
        cacheable = identity in self._compiled_specifications
        key = identity, input_options
        if cacheable and key in self._compiled_parameters:
            return self._compiled_parameters[key]
        if input_options is None:
            parameters = ScoreParameters.from_mapping(
                specification.parameters, registered_scale=specification.scale,
                registered_sequence=specification.sequence, registered_matching=specification.matching,
                registered_calibration=specification.calibration, registered_logic=specification.logic,
            )
        else:
            parameters = parameters_for_input(self._registered_parameters(specification),
                specification.base_logic, input_options)
        if cacheable:
            self._compiled_parameters[key] = parameters
        return parameters

    def _stock_pair_reduction(self, specifications, input_options):
        from .formal_pair_reducers import PairReductionPlan

        cacheable = all(id(spec) in self._compiled_specifications for spec in specifications)
        key = self.scorer_registry, tuple(map(id, specifications)), input_options
        cached = self._compiled_pair_reduction if cacheable else None
        if cached is not None and cached[0] == key:
            return cached[1]
        parameters = tuple(
            (spec.base_logic, self._registered_parameters(spec, input_options))
            for spec in specifications
            if Artifact.PAIRS in self.scorer_registry[spec.base_logic].artifacts
        )
        result = parameters, PairReductionPlan.from_parameter_specs(parameters)
        if cacheable:
            self._compiled_pair_reduction = key, result
        return result

    def pair_execution_plan(
        self,
        *,
        active_specifications: Sequence[RegisteredSpecification] | None = None,
        phase: str | None = None,
        train_artifact_mode: str | None = None,
        pair_scoring_mode: str | None = None,
    ) -> PairExecutionPlan:
        """Plan pair sinks without touching stock-day data or the filesystem."""

        from .formal_pair_reducers import PairReductionPlan

        candidates = (
            tuple(active_specifications)
            if active_specifications is not None
            else tuple(
                specification
                for specification in self.specifications
                if _specification_skip_reason(specification) is None
            )
        )
        cacheable = all(id(spec) in self._compiled_specifications for spec in candidates)
        key = self.scorer_registry, tuple(map(id, candidates))
        cached = self._compiled_pair_coverage if cacheable else None
        if cached is not None and cached[0] == key:
            has_pair_specs, stream_coverage_complete = cached[1:]
        else:
            pair_specifications = tuple(spec for spec in candidates
                if Artifact.PAIRS in self.scorer_registry[spec.base_logic].artifacts)
            has_pair_specs = bool(pair_specifications)
            stream_coverage_complete = all(
                PairReductionPlan.from_parameter_specs(
                    ((spec.base_logic, self._registered_parameters(spec)),)
                ).signatures
                for spec in pair_specifications
            )
            if cacheable:
                self._compiled_pair_coverage = key, has_pair_specs, stream_coverage_complete
        return plan_pair_execution(
            phase=phase or self.config.phase,
            train_artifact_mode=(
                train_artifact_mode or self.config.train_artifact_mode
            ),
            pair_scoring_mode=(
                pair_scoring_mode or self.config.pair_scoring_mode
            ),
            has_active_pair_specs=has_pair_specs,
            stream_coverage_complete=stream_coverage_complete,
        )

    def _count_proxy_retreat_profile(
        self,
        artifacts: SharedArtifacts,
    ) -> SharedRetreatProfile:
        """Reuse f10-both's frozen local-best edge without another pair scan."""

        from .formal_scorers import _collect_local_best_pair_edges

        specification = next(
            (
                value
                for value in self.specifications
                if self._count_proxy_alias_by_specification.get(
                    value.specification_id
                )
                == "f10_repost_both_c"
            ),
            None,
        )
        if specification is None:
            raise RuntimeError("count proxy retreat requires f10_repost_both_c")
        parameters = self._registered_parameters(specification)
        matched_edges = _collect_local_best_pair_edges(artifacts, parameters,
            quantity_component="best_of_cancelled_or_residual", include_price=True)
        return build_shared_retreat_profile(
            artifacts.lifecycle,
            matched_edges,
            c_price=float(parameters.c_price),
            c_quantity_reduction=float(parameters.c_quantity_reduction),
        )

    def bind_stock_day_kernels(self, date, code):
        if self._kernel_table is None:
            return self
        key = (str(date)[:10], str(code).zfill(6))
        if self._bound_stock_day == key:
            return self
        if self._bound_stock_day is not None:
            raise ValueError("a bound engine cannot be reused for another stock-day")
        kernels = dict(self._kernel_table.resolve(*key))
        overlay = {**kernels, "theta_price": kernels["theta_price_ticks"]}
        bound = copy(self)
        bound._bound_stock_day = key
        bound.specifications = tuple(replace(spec, parameters=MappingProxyType({**spec.parameters, **overlay}))
                                     for spec in self.specifications)
        bound._reset_stock_compilation()
        return bound

    def run_stock_day(
        self,
        events: pd.DataFrame,
        *,
        code: str | None = None,
        date: str | None = None,
        historical_baselines: Mapping[str, pd.DataFrame] | None = None,
        pair_candidate_staging_path: str | Path | PairCandidateBuildTarget | None = None,
        pair_candidate_sinks: Sequence[object] = (),
        source_projections_only: bool = False,
        replay_plan: object | None = None,
        factor_input: FactorInput | None = None,
        event_prestate_observer: Callable | None = None,
    ) -> FormalStockDayResult:
        if "bounded_runtime_dates" in self.catalog._document:
            _, trade_date = _stock_day_identity(events, code=code, date=date)
            if trade_date not in self.catalog._document["bounded_runtime_dates"]:
                raise ValueError("stock date lies outside the frozen calibration interval")
        if self.catalog._document.get("scope_runtime_contrast"):
            from .formal_scope_runtime import validate_contrast_dates
            _, contrast_date = _stock_day_identity(events, code=code, date=date)
            validate_contrast_dates(self.catalog._document["scope_runtime_contrast"], [contrast_date])
        if self._kernel_table is not None:
            resolved_code, resolved_date = _stock_day_identity(events, code=code, date=date)
            if self._bound_stock_day is None:
                return self.bind_stock_day_kernels(resolved_date, resolved_code).run_stock_day(
                    events, code=code, date=date, historical_baselines=historical_baselines,
                    pair_candidate_staging_path=pair_candidate_staging_path, pair_candidate_sinks=pair_candidate_sinks,
                    source_projections_only=source_projections_only, replay_plan=replay_plan, factor_input=factor_input,
                    event_prestate_observer=event_prestate_observer)
            if self._bound_stock_day != (str(resolved_date)[:10], str(resolved_code).zfill(6)):
                raise ValueError("bound kernel identity differs from replay stock-day")
        from .formal_pair_workload_routing import pair_stock_native_scope
        with pair_stock_native_scope():
            return _StockDayExecution(
                engine=self,
                events=events,
                code=code,
                date=date,
                historical_baselines=historical_baselines,
                pair_candidate_staging_path=pair_candidate_staging_path,
                pair_candidate_sinks=pair_candidate_sinks,
                source_projections_only=source_projections_only,
                replay_plan=replay_plan,
                factor_input=factor_input,
                event_prestate_observer=event_prestate_observer,
            ).run()

    def _static_skipped_stock_day_result(
        self,
        code: str,
        date: str,
        *,
        skip_reasons: Mapping[str, str | None],
        phase_seconds: Mapping[str, float],
    ) -> FormalStockDayResult:
        row: dict[str, object] = {
            "date": date,
            "code": str(code).zfill(6),
            "engine_schema_version": FORMAL_ENGINE_SCHEMA_VERSION,
            "config_hash": self.config.config_hash,
            "registry_hash": self.catalog.registry_hash,
            "scorer_registry_hash": self.scorer_registry.registry_hash,
        }
        telemetry: list[FactorTelemetry] = []
        for specification in self.specifications:
            registration = self.scorer_registry[specification.base_logic]
            reason = skip_reasons.get(specification.specification_id)
            if reason is None:
                raise RuntimeError(
                    "static skipped result received an active specification"
                )
            row.update(
                {
                    column: math.nan
                    for column in specification.formal_columns.values()
                }
            )
            row.update(
                {
                    diagnostic_column(specification.specification_id, name): math.nan
                    for name in _diagnostic_names()
                }
            )
            telemetry.append(
                FactorTelemetry(
                    specification_id=specification.specification_id,
                    base_logic=specification.base_logic,
                    status="skipped",
                    reason=reason,
                    horizon_anchor_column=registration.horizon_anchor_column,
                    horizon_seconds=None,
                    score_na_count=0,
                    right_censored_count=0,
                )
            )
        identity = (
            "date",
            "code",
            "engine_schema_version",
            "config_hash",
            "registry_hash",
            "scorer_registry_hash",
        )
        diagnostics = tuple(
            column for column in row if column.startswith("diag__")
        )
        output = pd.DataFrame(
            [row], columns=[*identity, *self.formal_columns, *diagnostics]
        )
        return FormalStockDayResult(
            row=output,
            telemetry=tuple(telemetry),
            formal_columns=self.formal_columns,
            pair_candidates=None,
            replay_metadata=MappingProxyType(self.config.replay_options.metadata()),
            phase_seconds=MappingProxyType(dict(phase_seconds)),
            factor_window_id=self.config.window_spec.window_id,
            factor_window_token=self.config.window_spec.output_token,
            factor_window_spec_hash=self.config.window_spec.spec_hash,
        )

    def _empty_stock_day_result(
        self,
        code: str,
        date: str,
        *,
        pair_candidate_staging_path: str | Path | PairCandidateBuildTarget | None = None,
        pair_candidate_sinks: Sequence[object] = (),
        pair_execution_plan: PairExecutionPlan | None = None,
        phase_seconds: Mapping[str, float] | None = None,
    ) -> FormalStockDayResult:
        row: dict[str, object] = {
            "date": date,
            "code": code,
            "engine_schema_version": FORMAL_ENGINE_SCHEMA_VERSION,
            "config_hash": self.config.config_hash,
            "registry_hash": self.catalog.registry_hash,
            "scorer_registry_hash": self.scorer_registry.registry_hash,
        }
        telemetry: list[FactorTelemetry] = []
        for specification in self.specifications:
            registration = self.scorer_registry[specification.base_logic]
            row.update({column: math.nan for column in specification.formal_columns.values()})
            row.update(
                {
                    diagnostic_column(specification.specification_id, name): math.nan
                    for name in _diagnostic_names()
                }
            )
            telemetry.append(
                FactorTelemetry(
                    specification_id=specification.specification_id,
                    base_logic=specification.base_logic,
                    status="skipped",
                    reason="no_evidence_orders",
                    horizon_anchor_column=registration.horizon_anchor_column,
                    horizon_seconds=None,
                    score_na_count=0,
                    right_censored_count=0,
                )
            )
        identity = (
            "date",
            "code",
            "engine_schema_version",
            "config_hash",
            "registry_hash",
            "scorer_registry_hash",
        )
        diagnostics = tuple(column for column in row if column.startswith("diag__"))
        output = pd.DataFrame([row], columns=[*identity, *self.formal_columns, *diagnostics])
        execution = (
            pair_execution_plan
            or self.pair_execution_plan()
        ).require_valid()
        empty_pairs = _produce_pair_candidate_source(
            pd.DataFrame(
                columns=[
                    "date", "code", "channel_no", "order_id", "submit_seq",
                    "submit_ts", "side", "submit_price_tick", "submit_qty",
                    "trade_events", "cancel_events",
                ]
            ),
            pd.DataFrame(
                columns=["seq", "event_leg", "action_order_id", "spread_ticks_pre"]
            ),
            execution=execution,
            pair_scoring_mode=self.config.pair_scoring_mode,
            pair_candidate_staging_path=pair_candidate_staging_path,
            pair_candidate_sinks=pair_candidate_sinks,
            date=date,
            code=code,
            window_token=self.config.window_spec.output_token,
        )
        return FormalStockDayResult(
            row=output,
            telemetry=tuple(telemetry),
            formal_columns=self.formal_columns,
            pair_candidates=empty_pairs,
            replay_metadata=MappingProxyType(self.config.replay_options.metadata()),
            historical_observation_primitives=(
                empty_hist_observation_primitives(
                    self.config.window_spec,
                    included_kinds=self.historical_baseline_kinds,
                )
                if self.config.phase == "train"
                else None
            ),
            historical_observation_kinds=(
                self.historical_baseline_kinds
                if self.config.phase == "train"
                else ()
            ),
            phase_seconds=MappingProxyType(dict(phase_seconds or {})),
            factor_window_id=self.config.window_spec.window_id,
            factor_window_token=self.config.window_spec.output_token,
            factor_window_spec_hash=self.config.window_spec.spec_hash,
        )

    def empty_stock_day_result(
        self,
        *,
        code: str,
        date: str,
        pair_candidate_staging_path: str | Path | PairCandidateBuildTarget | None = None,
        pair_candidate_sinks: Sequence[object] = (),
    ) -> FormalStockDayResult:
        """Return the schema-complete row used for an explicit no-data task."""

        resolved_code = str(code).zfill(6)
        resolved_date = pd.Timestamp(date).date().isoformat()
        return self._empty_stock_day_result(
            resolved_code,
            resolved_date,
            pair_candidate_staging_path=pair_candidate_staging_path,
            pair_candidate_sinks=pair_candidate_sinks,
        )

    def run_day(
        self,
        *,
        date: str,
        stock_day_events: Mapping[str, pd.DataFrame],
    ) -> FormalDayResult:
        day = pd.Timestamp(date).date().isoformat()
        results: list[FormalStockDayResult] = []
        telemetry: list[FactorTelemetry] = []
        pair_execution = self.pair_execution_plan().require_valid()
        for expected_code, events in stock_day_events.items():
            pair_path = formal_pair_candidate_path(
                self.config.output_root,
                str(expected_code),
                day,
                window_token=self.config.window_spec.output_token,
            )
            pair_root = pair_path.parent
            pair_generation = (
                begin_artifact_generation(pair_root)
                if pair_execution.create_parquet_sink
                else None
            )
            pair_target = (
                PairCandidateBuildTarget(
                    path=pair_generation.component_path("components.parquet"),
                    is_uncommitted_unique_component=True,
                )
                if pair_generation is not None
                else _unique_pair_staging_path(pair_path)
            )
            result = self.run_stock_day(
                events,
                code=str(expected_code),
                date=day,
                pair_candidate_staging_path=pair_target,
            )
            actual = result.row.iloc[0]
            if str(actual["code"]) != str(expected_code):
                raise ValueError(
                    f"stock-day event code mismatch: expected={expected_code} actual={actual['code']}"
                )
            if str(actual["date"]) != day:
                raise ValueError(f"stock-day date mismatch: expected={day} actual={actual['date']}")
            results.append(result)
            telemetry.extend(result.telemetry)
            if isinstance(result.pair_candidates, PairCandidateStore):
                write_pair_candidates(
                    result.pair_candidates,
                    pair_root if pair_generation is not None else pair_path,
                    artifact_metadata={
                        "factor_window_id": self.config.window_spec.window_id,
                        "factor_window_token": self.config.window_spec.output_token,
                        "factor_window_spec_hash": self.config.window_spec.spec_hash,
                        "return_labels_read": False,
                    },
                )
                if pair_generation is not None and not pair_path.exists():
                    pair_path.parent.mkdir(parents=True, exist_ok=True)
                    os.link(result.pair_candidates.path, pair_path)
            if result.pair_candidates is not None:
                result.pair_candidates.close(remove_owned_staging=False)
        if not results:
            raise ValueError("run_day requires at least one stock-day event frame")

        panel = pd.concat([item.row for item in results], ignore_index=True)
        panel = panel.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
        shard_path = formal_panel_shard_path(
            self.config.output_root,
            day,
            window_token=self.config.window_spec.output_token,
        )
        telemetry_path = formal_panel_telemetry_path(
            self.config.output_root,
            day,
            window_token=self.config.window_spec.output_token,
        )
        _atomic_write_parquet(panel, shard_path)
        manifest = {
            "schema_version": FORMAL_ENGINE_SCHEMA_VERSION,
            "scoring_implementation_contract": SPECIAL_LANE_SIMILARITY_CONTRACT,
            "date": day,
            "config_hash": self.config.config_hash,
            "pair_candidate_window_seconds": (
                self.config.pair_candidate_window_seconds
            ),
            "pair_candidate_window_events": (
                self.config.pair_candidate_window_events
            ),
            "response_lookback_seconds": (
                self.config.response_lookback_seconds
            ),
            "registry_hash": self.catalog.registry_hash,
            "rendered_catalog_hash": self.catalog.rendered_catalog_hash,
            "scorer_registry_hash": self.scorer_registry.registry_hash,
            "factor_window_id": self.config.window_spec.window_id,
            "factor_window_token": self.config.window_spec.output_token,
            "factor_window_spec_hash": self.config.window_spec.spec_hash,
            "output_rows": int(len(panel)),
            "computed_count": sum(item.status == "computed" for item in telemetry),
            "skipped_count": sum(item.status == "skipped" for item in telemetry),
            "formal_columns": list(self.formal_columns),
            "factors": [asdict(item) for item in telemetry],
        }
        _atomic_write_json(manifest, telemetry_path)
        return FormalDayResult(
            panel=panel,
            telemetry=tuple(telemetry),
            shard_path=shard_path,
            telemetry_path=telemetry_path,
        )


def diagnostic_column(specification_id: str, metric: str) -> str:
    return f"diag__{specification_id}__{metric}"


def _build_registered_specification(
    specification_id: str,
    members: Sequence[Mapping[str, object]],
    parameter_sets: Mapping[str, object],
    *,
    aggregations: Sequence[str] = AGGREGATIONS,
) -> RegisteredSpecification:
    if not specification_id:
        raise ValueError("factor record has an empty specification_id")
    by_aggregation = {str(record.get("aggregation")): record for record in members}
    expected_aggregations = tuple(str(value) for value in aggregations)
    if tuple(by_aggregation) != expected_aggregations or len(members) != len(
        expected_aggregations
    ):
        raise ValueError(
            f"{specification_id}: aggregation family must be ordered "
            + ", ".join(expected_aggregations)
        )
    invariant_fields = (
        "base_logic",
        "logic",
        "params_set_id",
        "status",
        "status_reason",
        "clock",
        "scale",
        "sequence",
        "matching",
        "calibration",
    )
    first = members[0]
    for member in members[1:]:
        differences = [field for field in invariant_fields if member.get(field) != first.get(field)]
        if differences:
            raise ValueError(f"{specification_id}: aggregation records differ in {differences}")
    params_set_id = str(first.get("params_set_id", ""))
    parameters = parameter_sets.get(params_set_id)
    if not isinstance(parameters, Mapping):
        raise ValueError(f"{specification_id}: unknown parameter set {params_set_id!r}")
    return RegisteredSpecification(
        specification_id=specification_id,
        base_logic=str(first.get("base_logic", "")),
        logic=str(first.get("logic", "")),
        formal_columns=MappingProxyType(
            {
                aggregation: str(by_aggregation[aggregation].get("formal_column", ""))
                for aggregation in expected_aggregations
            }
        ),
        params_set_id=params_set_id,
        parameters=MappingProxyType(dict(parameters)),
        status=str(first.get("status", "")),
        status_reason=(
            str(first.get("status_reason")) if first.get("status_reason") is not None else None
        ),
        clock=str(first.get("clock", "")),
        scale=str(first.get("scale", "")),
        sequence=str(first.get("sequence", "")),
        matching=str(first.get("matching", "")),
        calibration=str(first.get("calibration", "")),
        record_ids=tuple(
            str(by_aggregation[value].get("record_id", ""))
            for value in expected_aggregations
        ),
    )


def _specification_skip_reason(specification: RegisteredSpecification) -> str | None:
    if specification.status == "blocked":
        suffix = f": {specification.status_reason}" if specification.status_reason else ""
        return f"blocked{suffix}"
    if specification.status not in ACTIVE_PREREGISTER_STATUSES:
        suffix = f": {specification.status_reason}" if specification.status_reason else ""
        return f"status_{specification.status}{suffix}"
    if specification.pending_calibration:
        return "pending_calibration"
    return None


def _historical_baseline_skip_reason(
    artifacts: SharedArtifacts,
    registration: ScorerRegistration,
    specification: RegisteredSpecification,
) -> str | None:
    return _baseline_skip_reason(
        artifacts.historical_baselines, registration, specification
    )


def _baseline_skip_reason(
    baselines: Mapping[str, pd.DataFrame],
    registration: ScorerRegistration,
    specification: RegisteredSpecification,
) -> str | None:
    if not registration.baseline_kinds:
        return None
    for kind in registration.baseline_kinds:
        frame = baselines.get(kind)
        if frame is None or frame.empty:
            return f"blocked: missing_hist_baseline:{kind}"
        if "calibration" not in frame.columns:
            return f"blocked: missing_hist_baseline_calibration:{kind}"
        if not frame["calibration"].astype(str).eq(specification.calibration).any():
            return (
                f"blocked: missing_hist_baseline:{kind}:"
                f"{specification.calibration}"
            )
    return None


def _pre_artifact_skip_reason(
    specification: RegisteredSpecification,
    registration: ScorerRegistration,
    baselines: Mapping[str, pd.DataFrame],
) -> str | None:
    static_reason = _specification_skip_reason(specification)
    baseline_reason = _baseline_skip_reason(
        baselines, registration, specification
    )
    if static_reason is None or (
        static_reason == "pending_calibration" and baseline_reason is not None
    ):
        return baseline_reason
    return static_reason


def _record_scorer_remainder(
    workspace: ScoringWorkspace,
    *,
    base_logic: str,
    elapsed_seconds: float,
    phase_before: float,
) -> None:
    """Attribute only scorer time not already measured by a narrower phase."""

    phase_after = sum(workspace.phase_seconds.values())
    internally_measured = max(0.0, phase_after - phase_before)
    workspace.add_phase(
        "response" if "response" in base_logic else "other_scorer",
        max(0.0, float(elapsed_seconds) - internally_measured),
    )


def _validated_scores(scores: pd.Series) -> pd.Series:
    index_values, values = score_output_arrays(scores)
    if (
        scores.dtype == np.dtype("float64")
        and scores.index.name == "order_id"
        and np.array_equal(
            scores.index.to_numpy(copy=False),
            index_values,
        )
    ):
        return scores
    return pd.Series(
        values,
        index=pd.Index(index_values, name="order_id"),
        dtype="float64",
        name=scores.name,
        copy=False,
    )


def _aligned_capture_scores(
    scores: pd.Series,
    order_ids: np.ndarray,
) -> np.ndarray:
    """Align calibration scores without building the full aggregation context."""

    score_order_ids = scores.index.to_numpy(dtype=np.int64, copy=False)
    score_values = scores.to_numpy(
        dtype=np.float64,
        na_value=np.nan,
        copy=False,
    )
    if len(score_values) == len(order_ids) and np.array_equal(
        score_order_ids, order_ids
    ):
        aligned = score_values.view()
        aligned.setflags(write=False)
        return aligned

    order_position = {
        int(order_id): position for position, order_id in enumerate(order_ids)
    }
    unknown = set(int(value) for value in score_order_ids).difference(order_position)
    if unknown:
        raise KeyError(f"scores reference unknown order ids: {sorted(unknown)}")
    aligned = np.full(len(order_ids), np.nan, dtype=np.float64)
    positions = np.fromiter(
        (order_position[int(order_id)] for order_id in score_order_ids),
        dtype=np.intp,
        count=len(score_order_ids),
    )
    aligned[positions] = score_values
    aligned.setflags(write=False)
    return aligned


def _validated_horizon_anchors(anchors: pd.Series | None) -> pd.Series | None:
    if anchors is None:
        return None
    if anchors.index.duplicated().any():
        raise ValueError("horizon anchor index must contain unique order_ids")
    result = to_datetime(anchors, errors="coerce")
    result.index = (anchors.index.rename("order_id") if anchors.index.dtype == np.dtype("int64")
        else pd.Index([int(value) for value in anchors.index], name="order_id"))
    return result


def _stock_day_identity(
    events: pd.DataFrame,
    *,
    code: str | None,
    date: str | None,
) -> tuple[str, str]:
    resolved_code = str(code).strip() if code is not None else ""
    if not resolved_code:
        if "code" not in events.columns:
            raise ValueError("code is required when an empty stock-day has no code column")
        codes = events["code"].dropna().astype(str).unique().tolist()
        if len(codes) != 1:
            raise ValueError("empty formal stock-day requires exactly one code")
        resolved_code = codes[0]
    resolved_date = pd.Timestamp(date).date().isoformat() if date is not None else ""
    if not resolved_date:
        if "ts" not in events.columns:
            raise ValueError("date is required when an empty stock-day has no ts column")
        timestamps = to_datetime(events["ts"], errors="coerce")
        days = timestamps.dropna().dt.normalize().drop_duplicates()
        if len(days) != 1:
            raise ValueError("empty formal stock-day requires exactly one date")
        resolved_date = pd.Timestamp(days.iloc[0]).date().isoformat()
    return resolved_code, resolved_date


def _diagnostic_names() -> tuple[str, ...]:
    return (*AggregationResult.__dataclass_fields__, "horizon_seconds")


def _contains_pending_calibration(value: object) -> bool:
    if value == "pending_calibration":
        return True
    if isinstance(value, Mapping):
        return any(_contains_pending_calibration(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_pending_calibration(item) for item in value)
    return False


def _validate_frozen_window(
    document: object,
    window_spec: FactorWindowSpec,
) -> None:
    if not isinstance(document, Mapping):
        raise ValueError("frozen parameter document must be a mapping")
    if document.get("schema_version") in ("formal_open5m_runtime_parameters_corrected_344_v1", "formal_open5m_runtime_parameters_corrected_344_v2"):
        from .formal_runtime_corrected344 import validate_runtime_parameters_corrected344
        validate_runtime_parameters_corrected344(document, window_spec=window_spec)
        return
    if document.get("schema_version") == "formal_open5m_runtime_parameters_v2":
        from .formal_runtime_v2 import validate_runtime_parameters_v2
        validate_runtime_parameters_v2(document, window_spec=window_spec)
        return
    if document.get("schema_version") == "formal_open5m_runtime_parameters_v1":
        from .formal_structural_binding import validate_runtime_parameters
        validate_runtime_parameters(document, window_spec=window_spec)
        return
    if document.get("schema_version") in {
        "formal_kernel_params_intraday_gate_v3",
        "formal_kernel_params_intraday_fixed_policy_v1",
    }:
        fixed_policy = (
            document.get("schema_version")
            == "formal_kernel_params_intraday_fixed_policy_v1"
        )
        expected_top_level = {
            "pair_schema": PAIR_CANDIDATE_SCHEMA_VERSION,
            "price_unit_semantics": "normalized_quote_tick_v1",
            "factor_window_id": window_spec.window_id,
            "factor_window_token": window_spec.output_token,
            "factor_window_spec_hash": window_spec.spec_hash,
        }
        if fixed_policy:
            expected_top_level.update(
                {
                    "candidate_policy_schema_version": (
                        FIXED_CANDIDATE_POLICY_SCHEMA_VERSION
                    ),
                    "candidate_policy_hash": (
                        FIXED_CANDIDATE_POLICY.policy_hash
                    ),
                    "price_semantics_version": PRICE_SEMANTICS_VERSION,
                    "quantity_gate_fraction": 0.10,
                    "ordinary_price_hard_gate": False,
                }
            )
        else:
            expected_top_level["candidate_gate_schema"] = (
                "candidate_gate_calibration_v2"
            )
        mismatches = {
            key: (value, document.get(key))
            for key, value in expected_top_level.items()
            if document.get(key) != value
        }
        calibration = document.get("calibration")
        if not isinstance(calibration, Mapping):
            raise ValueError("frozen gate bundle requires calibration metadata")
        if calibration.get("return_labels_read") is not False:
            mismatches["return_labels_read"] = (
                False,
                calibration.get("return_labels_read"),
            )
        if calibration.get("placebo_read") is not False:
            mismatches["placebo_read"] = (
                False,
                calibration.get("placebo_read"),
            )
        if mismatches:
            raise ValueError(f"frozen parameter window identity mismatch: {mismatches}")
        return
    calibration = document.get("calibration")
    if not isinstance(calibration, Mapping):
        raise ValueError("windowed frozen parameters require calibration metadata")
    expected = {
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
        "return_labels_read": False,
    }
    mismatches = {
        key: (value, calibration.get(key))
        for key, value in expected.items()
        if calibration.get(key) != value
    }
    if mismatches:
        raise ValueError(f"frozen parameter window identity mismatch: {mismatches}")


def _validate_frozen_parameter_artifact(
    parameter_path: Path,
    window_spec: FactorWindowSpec,
) -> None:
    manifest_path = parameter_path.parent / "PARAMETER_MANIFEST.json"
    if not manifest_path.is_file():
        raise ValueError("windowed frozen parameters require PARAMETER_MANIFEST.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = {
        "status": "complete",
        "return_labels_read": False,
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
    }
    mismatches = {
        key: (value, manifest.get(key))
        for key, value in expected.items()
        if manifest.get(key) != value
    }
    if mismatches:
        raise ValueError(f"frozen parameter manifest window mismatch: {mismatches}")
    files = manifest.get("files")
    entry = files.get(parameter_path.name) if isinstance(files, Mapping) else None
    if not isinstance(entry, Mapping):
        raise ValueError("frozen parameter manifest is missing the parameter file")
    digest = hashlib.sha256(parameter_path.read_bytes()).hexdigest()
    if entry.get("sha256") != digest:
        raise ValueError("frozen parameter SHA-256 mismatch")
    write_bits = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    if parameter_path.stat().st_mode & write_bits:
        raise ValueError("evaluation requires read-only frozen parameters")


def _merge_corrected_structural_scales(preregister, frozen, binding):
    from .formal_structural_binding import overlay_structural_scales
    from .formal_production_source_gaps import production_source_registry
    template = dict(frozen)
    template.pop("structural_calibration")
    effective = overlay_structural_scales(_merge_intraday_gate_parameters(preregister, template), binding)
    effective["frozen_replay_options"] = deepcopy(frozen["structural_calibration"]["replay_options"])
    registry = production_source_registry(frozen)
    if registry is not None:
        effective["production_source_gap_registry"] = registry
    return effective


def _merge_frozen_parameters(
    preregister: Mapping[str, object], frozen: object
) -> Mapping[str, object]:
    if not isinstance(frozen, Mapping):
        raise ValueError("frozen parameter root must be a mapping")
    schema_version = frozen.get("schema_version")
    if schema_version in ("formal_open5m_runtime_parameters_corrected_344_v1", "formal_open5m_runtime_parameters_corrected_344_v2"):
        from .formal_runtime_corrected344 import validate_runtime_parameters_corrected344, corrected344_structural_binding
        validate_runtime_parameters_corrected344(frozen)
        return _merge_corrected_structural_scales(preregister, frozen,
                                                  corrected344_structural_binding(frozen["structural_calibration"]))
    if schema_version == "formal_open5m_runtime_parameters_v2":
        from .formal_runtime_v2 import validate_runtime_parameters_v2, structural_binding_v2
        from .formal_structural_binding import KERNEL_FIELDS, overlay_structural_scales
        validate_runtime_parameters_v2(frozen)
        # Catalog construction resolves structural fields; actual kernel values are bound before replay.
        template = {**frozen, "parameters": {name: 1. for name in KERNEL_FIELDS}}
        template.pop("structural_calibration", None)
        effective = _merge_intraday_gate_parameters(preregister, template)
        effective = overlay_structural_scales(effective, structural_binding_v2(frozen))
        effective["stock_day_kernel_table"] = deepcopy(frozen["kernel_parameter_table"])
        return effective
    if schema_version == "formal_open5m_runtime_parameters_v1":
        from .formal_structural_binding import validate_runtime_parameters
        validate_runtime_parameters(frozen)
        return _merge_intraday_gate_parameters(preregister, frozen)
    if schema_version in {
        "formal_kernel_params_intraday_gate_v3",
        "formal_kernel_params_intraday_fixed_policy_v1",
    }:
        return _merge_intraday_gate_parameters(preregister, frozen)
    if schema_version not in {"formal_kernel_params_v1", "formal_kernel_params_v2"}:
        raise ValueError("unsupported frozen parameter schema_version")
    calibration = frozen.get("calibration")
    if not isinstance(calibration, Mapping):
        raise ValueError("frozen calibration metadata must be a mapping")
    periods = preregister.get("periods")
    expected_start = "2020-01-02"
    expected_end = "2022-12-31"
    if isinstance(periods, Mapping):
        study_calibration = periods.get("calibration")
        if not isinstance(study_calibration, Mapping):
            raise ValueError("study preregister is missing its calibration period")
        expected_start = str(study_calibration.get("start", ""))
        expected_end = str(study_calibration.get("end", ""))
    if calibration.get("train_start") != expected_start or calibration.get(
        "train_end"
    ) != expected_end:
        raise ValueError("frozen parameters must use the preregistered training split")
    if calibration.get("return_labels_read") is not False:
        raise ValueError("frozen parameters must attest return_labels_read=false")
    overlay_sets = frozen.get("parameter_sets")
    if not isinstance(overlay_sets, Mapping):
        raise ValueError("frozen parameter_sets must be a mapping")

    effective = deepcopy(dict(preregister))
    base_sets = effective.get("parameter_sets")
    if not isinstance(base_sets, dict):
        raise ValueError("preregister parameter_sets must be a mutable mapping")
    for params_id, values in overlay_sets.items():
        if params_id not in base_sets:
            raise ValueError(f"frozen overlay references unknown parameter set {params_id!r}")
        if not isinstance(values, Mapping):
            raise ValueError(f"frozen parameter set {params_id!r} must be a mapping")
        if schema_version == "formal_kernel_params_v2":
            missing_scales = CANONICAL_STRUCTURAL_SCALE_FIELDS.difference(values)
            if missing_scales:
                raise ValueError(
                    f"frozen v2 parameter set {params_id!r} is missing independent "
                    f"scales: {sorted(missing_scales)}"
                )
        base = base_sets[params_id]
        if not isinstance(base, dict):
            raise ValueError(f"preregister parameter set {params_id!r} must be a mapping")
        for key, value in values.items():
            existing = base.get(key)
            if existing not in (None, "pending_calibration") and existing != value:
                raise ValueError(
                    f"frozen overlay cannot replace non-pending {params_id}.{key}"
                )
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"frozen {params_id}.{key} must be numeric")
            number = float(value)
            if not math.isfinite(number) or number < 0:
                raise ValueError(f"frozen {params_id}.{key} must be finite and non-negative")
            base[key] = value
        if schema_version == "formal_kernel_params_v2":
            for legacy in (
                "theta_time",
                "theta_other",
                "c_depth",
                "c_queue",
                "c_levels",
                "c_group",
                "c_x",
            ):
                base.pop(legacy, None)
        base["__artifact_schema_version"] = str(schema_version)
    effective["frozen_parameter_overlay"] = {
        "schema_version": frozen.get("schema_version"),
        "params_version": frozen.get("params_version"),
        "calibration": dict(calibration),
    }
    return effective


def _merge_intraday_gate_parameters(
    preregister: Mapping[str, object],
    frozen: Mapping[str, object],
) -> Mapping[str, object]:
    parameters = frozen.get("parameters")
    if not isinstance(parameters, Mapping):
        raise ValueError("frozen gate bundle is missing parameters")
    expected_fields = {
        "theta_wall_seconds",
        "theta_events",
        "theta_qty",
        "theta_price_ticks",
        "theta_bbo_ticks",
        "theta_marketability_ticks",
    }
    if set(parameters) != expected_fields:
        raise ValueError(
            "frozen gate bundle parameter inventory mismatch: "
            f"{sorted(set(parameters).symmetric_difference(expected_fields))}"
        )
    resolved: dict[str, float] = {}
    for key in sorted(expected_fields):
        value = parameters[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"frozen {key} must be numeric")
        number = float(value)
        if not math.isfinite(number) or number <= 0.0:
            raise ValueError(f"frozen {key} must be finite and positive")
        resolved[key] = number

    effective = deepcopy(dict(preregister))
    base_sets = effective.get("parameter_sets")
    if not isinstance(base_sets, dict):
        raise ValueError("preregister parameter_sets must be a mutable mapping")
    overlay = {
        "theta_wall_seconds": resolved["theta_wall_seconds"],
        "theta_events": resolved["theta_events"],
        "theta_qty": resolved["theta_qty"],
        "theta_price": resolved["theta_price_ticks"],
        "theta_bbo_ticks": resolved["theta_bbo_ticks"],
        "theta_marketability_ticks": resolved["theta_marketability_ticks"],
    }
    for params_id, base in base_sets.items():
        if not isinstance(base, dict):
            raise ValueError(f"preregister parameter set {params_id!r} must be a mapping")
        for legacy in ("theta_time", "theta_qty", "theta_price", "theta_other"):
            existing = base.get(legacy)
            if existing not in (None, "pending_calibration"):
                raise ValueError(
                    f"frozen gate bundle cannot replace non-pending {params_id}.{legacy}"
                )
            base.pop(legacy, None)
        base.update(overlay)
        base["__artifact_schema_version"] = str(frozen["schema_version"])
    effective["frozen_parameter_overlay"] = {
        "schema_version": frozen.get("schema_version"),
        "revision": frozen.get("revision"),
        "candidate_gate_config_hash": frozen.get("candidate_gate_config_hash"),
        "candidate_policy": dict(frozen.get("candidate_policy", {})),
        "calibration": dict(frozen.get("calibration", {})),
        "bundle_content_sha256": frozen.get("bundle_content_sha256"),
    }
    if "structural_calibration" in frozen:
        from .formal_structural_binding import validate_structural_binding, overlay_structural_scales
        binding = validate_structural_binding(frozen["structural_calibration"], benchmark_only=frozen.get("structural_benchmark_only", False))
        if binding["content_sha256"] != frozen.get("structural_calibration_content_sha256"):
            raise ValueError("structural parameter content hash mismatch")
        effective = overlay_structural_scales(effective, binding)
    return effective


def _mapping_number(values: Mapping[str, object], key: str, *, default: float) -> float:
    value = values.get(key, default)
    if value == "pending_calibration":
        raise ValueError(f"{key} is pending_calibration")
    return _positive(value, key)


def _canonical_or_legacy_number(
    values: Mapping[str, object],
    canonical: str,
    *,
    legacy: str,
    artifact_schema_version: str,
    default: float = 1.0,
) -> float:
    if canonical in values:
        return _mapping_number(values, canonical, default=default)
    if legacy in values:
        if artifact_schema_version != "formal_kernel_params_v1":
            raise ValueError(
                f"legacy parameter alias {legacy!r} requires formal_kernel_params_v1"
            )
        return _mapping_number(values, legacy, default=default)
    return _positive(default, canonical)


def _mapping_non_negative(values: Mapping[str, object], key: str, *, default: float) -> float:
    value = values.get(key, default)
    if value == "pending_calibration":
        raise ValueError(f"{key} is pending_calibration")
    return _non_negative(value, key)


def _mapping_positive_integer(
    values: Mapping[str, object], key: str, *, default: int
) -> int:
    value = values.get(key, default)
    if value == "pending_calibration":
        raise ValueError(f"{key} is pending_calibration")
    number = _positive(value, key)
    if not number.is_integer():
        raise ValueError(f"{key} must be a positive integer")
    return int(number)


def _positive(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive number") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a positive number")
    return number


def _non_negative(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a non-negative number") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{name} must be a non-negative number")
    return number


def _count_proxy_alias_by_specification(
    document: Mapping[str, object],
    registry: CountProxyRegistry,
) -> Mapping[str, str]:
    records = document.get("records")
    if not isinstance(records, list):
        raise ValueError("count proxy catalog records must be a list")
    specification_by_record = {
        str(row.get("record_id", "")): str(row.get("specification_id", ""))
        for row in records
        if isinstance(row, Mapping)
    }
    result: dict[str, str] = {}
    for alias, record_id in {
        **dict(registry.source_records),
        **dict(registry.diagnostic_source_records),
    }.items():
        specification_id = specification_by_record.get(record_id, "")
        if not specification_id:
            raise ValueError(f"count proxy record has no specification: {record_id}")
        if specification_id in result:
            raise ValueError(
                "count proxy aliases must map one-to-one to specifications: "
                f"{specification_id}"
            )
        result[specification_id] = alias
    expected = len(registry.source_records) + len(registry.diagnostic_source_records)
    if len(result) != expected:
        raise ValueError(
            f"count proxy engine binding must contain {expected} specifications"
        )
    return MappingProxyType(result)


def _mapping_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _unique_pair_staging_path(final_path: Path) -> Path:
    target = Path(final_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target.with_name(f".pair-{uuid4().hex[:12]}.parquet")


from .artifact_io import write_plain_parquet as _atomic_write_parquet


def _atomic_write_json(value: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    temporary.replace(path)


@dataclass
class _SharedArtifactBuild:
    """一次股票日的惰性产物构建，阶段状态只属于本次调用。"""
    events: pd.DataFrame | CanonicalEventBlock
    prestate_top_n: int
    trade_lookback_ms: int
    event_replay_mode: str
    replay_options: ReplayOptions
    replay_plan: object | None
    factor_input: FactorInput | None
    event_prestate_observer: Callable | None
    pair_candidate_window_seconds: float
    pair_candidate_window_events: int | None
    quantity_gate_fraction: float | None
    limit_price_gate_ticks: int | None
    response_lookback_seconds: float
    historical_baselines: Mapping[str, pd.DataFrame] | None
    pair_candidate_staging_path: str | Path | PairCandidateBuildTarget | None
    pair_candidate_sinks: Sequence[object]
    pair_execution_plan: PairExecutionPlan | None
    pair_scoring_mode: str
    required_artifacts: Iterable[Artifact | str] | None
    window_spec: FactorWindowSpec | None
    retain_market_impacts_dataframe: bool
    capture_exactness_evidence: bool
    compute_pair_logical_fingerprint: bool
    collect_pair_replacement_order_ids: bool
    full_pair_enumeration_audit: bool
    pair_candidate_batch_workers: int
    pair_candidate_batch_queue_depth: int | None
    pair_cancel_shard_index: int
    pair_cancel_shard_count: int
    pair_cancel_shard_mode: str
    pair_cancel_workers: int
    pair_cpu_slot_root: str | Path | None
    quote_tick_metadata: QuoteTickMetadata | None
    pair_candidate_batch_config: PairCandidateBatchConfig
    pair_candidate_projected_columns: Sequence[str] | None
    event_prestate_projected_columns: Sequence[str] | None
    event_prestate_emitted_legs: Sequence[str] | None
    prepared_event_prestate: pd.DataFrame | None
    prepared_pair_lifecycle: pd.DataFrame | None
    build_pair_stock_context_on_return: bool
    pair_lifecycle_projection: bool
    pair_direct_preparation: bool
    pair_candidate_replay: object | None

    def run(self):
        try:
            result = self._prepare_events()
            if result is not None:
                return result
            result = self._build_graph()
            if result is not None:
                return result
            result = self._capture_exactness()
            if result is not None:
                return result
            return self._assemble_artifacts()
        finally:
            # 回调只在本次执行内使用，及时解除状态与闭包的相互引用。
            self.__dict__.clear()

    def _prepare_events(self):
        if self.factor_input is not None:
            self.events = self.factor_input.events
        self.window = self.window_spec or default_factor_window_spec()
        if not isinstance(self.window, FactorWindowSpec):
            raise TypeError("window_spec must be a FactorWindowSpec")
        if self.pair_candidate_replay is not None:
            self.pair_candidate_replay.require_owner(self.factor_input,
                window=self.window,quote=self.quote_tick_metadata)
            if self.pair_candidate_replay.canonical_events is not None:
                self.events=self.pair_candidate_replay.canonical_events
        if self.pair_lifecycle_projection and self.event_replay_mode != "legacy":
            raise ValueError("pair lifecycle projection requires legacy replay mode")
        if self.pair_lifecycle_projection and self.build_pair_stock_context_on_return:
            raise ValueError(
                "pair lifecycle projection cannot build a general pair stock context"
            )
        if (self.prepared_event_prestate is None) != (self.prepared_pair_lifecycle is None):
            raise ValueError(
                "prepared event prestate and pair lifecycle must be supplied together"
            )
        if self.prepared_pair_lifecycle is not None and not self.pair_lifecycle_projection:
            raise ValueError(
                "prepared pair lifecycle requires pair lifecycle projection"
            )
        if self.pair_direct_preparation and not self.pair_lifecycle_projection:
            raise ValueError(
                "direct pair preparation requires pair lifecycle projection"
            )
        self.candidate_gate_config = CandidateGateConfig(
            pair_horizon_seconds=self.pair_candidate_window_seconds,
            event_horizon=self.pair_candidate_window_events,
            quantity_gate_fraction=self.quantity_gate_fraction,
            limit_price_gate_ticks=self.limit_price_gate_ticks,
            response_lookback_seconds=self.response_lookback_seconds,
        )
        self.phase_seconds = {name: 0.0 for name in SHARED_ARTIFACT_PHASES}
        self.phase_started = time.perf_counter()
        if isinstance(self.events, CanonicalEventBlock):
            if self.events.window_spec.spec_hash == self.window.spec_hash:
                self.canonical_events = self.events
            else:
                self.canonical_events = split_event_windows(
                    self.events, window_spec=self.window
                ).canonical_block
                if self.canonical_events is None:
                    raise RuntimeError(
                        "canonical event retargeting lost its source block"
                    )
        else:
            self.canonical_events = canonicalize_event_block(self.events, window_spec=self.window)
        self.windows = split_event_windows(self.canonical_events)
        self.replay_kwargs = dict(replay_options=self.replay_options, replay_plan=self.replay_plan,
            capture_post=self.event_prestate_observer is not None)
        self.phase_seconds["event_window_prepare"] = (
            time.perf_counter() - self.phase_started
        )
        self.selected = dependency_closure(
            ALL_ARTIFACTS if self.required_artifacts is None else self.required_artifacts
        )
        if Artifact.LIFECYCLE not in self.selected:
            raise ValueError("shared artifacts require lifecycle identity")
        self.market_impact_replay_plan = None
        if Artifact.IMPACTS in self.selected:
            def retain_queue_plan(plan):
                from snapshot.replay.visible import OBSERVABLE_IMMEDIATE_RESIDUAL
                if plan.diagnostics.get('cancel_classification') == OBSERVABLE_IMMEDIATE_RESIDUAL:
                    self.market_impact_replay_plan = plan
            self.replay_kwargs['_replay_plan_consumer'] = retain_queue_plan

        self.identity: dict[str, str] = {}
        self.replay_result: FormalEventReplayResult | None = None
        self.pair_stock_context: object | None = None
        self.direct_pair_inputs: PreparedPairCandidateInputs | None = None
        self.order_prestate_positions: np.ndarray | None = None
        self.prestate_column_hashes = {} if self.capture_exactness_evidence else None
        self.lifecycle_column_hashes = {} if self.capture_exactness_evidence else None


    def _build_graph(self):
        def adopt_observable_windows(value):
            from .szse_replay import observable_factor_windows
            projected = observable_factor_windows(self.windows, value)
            if projected is not self.windows:
                self.windows = projected
                if projected.canonical_block is not None:
                    self.canonical_events = projected.canonical_block
            return value

        def resolved_quote_metadata() -> QuoteTickMetadata:
            value = self.quote_tick_metadata or resolve_quote_tick_metadata(
                date=self.identity["date"],
                code=self.identity["code"],
                exchange='XSHG' if self.identity['code'].startswith('6') else 'XSHE',
            )
            if value.date != self.identity["date"] or value.code != self.identity["code"]:
                raise ValueError(
                    "quote tick metadata identity does not match formal stock-day"
                )
            return value
        self.resolved_quote_metadata = resolved_quote_metadata

        def shared_replay() -> FormalEventReplayResult:

            if self.replay_result is None:
                self.replay_result = build_formal_event_replay(
                    self.windows,
                    mode=self.event_replay_mode,
                    top_n=self.prestate_top_n,
                    trade_lookback_ms=self.trade_lookback_ms,
                    projected_columns=self.event_prestate_projected_columns,
                    emitted_event_legs=self.event_prestate_emitted_legs,
                    _column_hashes=self.prestate_column_hashes,
                    _lifecycle_column_hashes=self.lifecycle_column_hashes,
                    **self.replay_kwargs,
                )
                self.phase_seconds.update(self.replay_result.phase_seconds)
            return self.replay_result
        self.shared_replay = shared_replay

        def build_prestate(_: ArtifactGraph) -> pd.DataFrame:
            if self.factor_input is not None:
                return self.factor_input.event_prestate
            if self.prepared_event_prestate is not None:
                return adopt_observable_windows(self.prepared_event_prestate)
            if self.event_replay_mode != "legacy":
                value = adopt_observable_windows(self.shared_replay().event_prestate)
                if self.event_prestate_observer is not None:
                    self.event_prestate_observer(self.windows, value)
                return value
            started = time.perf_counter()
            value = build_event_prestate(
                self.windows,
                top_n=self.prestate_top_n,
                trade_lookback_ms=self.trade_lookback_ms,
                projected_columns=self.event_prestate_projected_columns,
                emitted_event_legs=self.event_prestate_emitted_legs,
                _column_hashes=self.prestate_column_hashes,
                **self.replay_kwargs,
            )
            self.phase_seconds["event_prestate_build"] = time.perf_counter() - started
            value = adopt_observable_windows(value)
            if self.event_prestate_observer is not None:
                self.event_prestate_observer(self.windows, value)
            return value
        self.build_prestate = build_prestate

        def build_lifecycle(graph: ArtifactGraph) -> pd.DataFrame:

            if self.factor_input is not None:
                graph.get(Artifact.PRESTATE)
                value = self.factor_input.lifecycle
                if self.pair_direct_preparation:
                    if self.pair_candidate_replay is not None and self.pair_candidate_replay.prepared_inputs is not None:
                        self.direct_pair_inputs=self.pair_candidate_replay.prepared_inputs
                    else:
                        _, self.direct_pair_inputs = _prepare_direct_pair_inputs(
                            self.windows, self.factor_input.event_prestate, materialize_lifecycle=False,
                            replayed_children=self.factor_input._pair_children)
            elif self.prepared_pair_lifecycle is not None:
                graph.get(Artifact.PRESTATE)
                value = self.prepared_pair_lifecycle
                if self.pair_direct_preparation:
                    _, self.direct_pair_inputs = _prepare_direct_pair_inputs(
                        self.windows, self.prepared_event_prestate,materialize_lifecycle=False)
            elif self.pair_direct_preparation:
                started = time.perf_counter()
                value, self.direct_pair_inputs = _prepare_direct_pair_inputs(
                    self.windows,
                    graph.get(Artifact.PRESTATE),
                )
                self.phase_seconds["lifecycle_build"] = time.perf_counter() - started
            elif self.event_replay_mode != "legacy":
                graph.get(Artifact.PRESTATE)
                value = self.shared_replay().lifecycle
            else:
                started = time.perf_counter()
                value = (
                    build_pair_lifecycle(
                        self.windows, event_prestate=graph.get(Artifact.PRESTATE)
                    )
                    if self.pair_lifecycle_projection
                    else build_formal_lifecycle(
                        self.windows, event_prestate=graph.get(Artifact.PRESTATE),
                        _column_hashes=self.lifecycle_column_hashes,
                    )
                )
                self.phase_seconds["lifecycle_build"] = time.perf_counter() - started
            if value.empty:
                raise NoEvidenceOrders("formal stock-day has no evidence-window order")
            codes = value["code"].astype(str).unique().tolist()
            dates = value["date"].astype(str).unique().tolist()
            if len(codes) != 1 or len(dates) != 1:
                raise ValueError("shared artifacts require exactly one code and date")
            self.identity.update(code=codes[0], date=dates[0])
            from .visible_candidate_policy import active_policy
            visibility = active_policy()
            if visibility is not None:
                value = visibility.lifecycle(value)
            return value
        self.build_lifecycle = build_lifecycle

        def build_order_prestate(graph: ArtifactGraph) -> pd.DataFrame:

            value = graph.get(Artifact.PRESTATE)
            self.order_prestate_positions = np.flatnonzero(value["event_leg"].eq("order").to_numpy())
            result = value.iloc[self.order_prestate_positions].copy()
            if result["action_order_id"].duplicated().any():
                raise ValueError("order prestate must contain one submit row per order_id")
            result = result.set_index("action_order_id", drop=False)
            result.index = pd.Index(result.index.astype("int64"), name="order_id")
            return result
        self.build_order_prestate = build_order_prestate

        self.execution = (
            self.pair_execution_plan
            or plan_pair_execution(
                phase="all",
                train_artifact_mode="full",
                pair_scoring_mode=self.pair_scoring_mode,
                has_active_pair_specs=True,
            )
        ).require_valid()
        from .visible_candidate_policy import active_policy
        self.active_policy = active_policy
        if self.active_policy() is not None:
            self.execution = replace(self.execution, create_parquet_sink=False,
                create_reducer_sink=self.active_policy().online_pair_reduction, persist_full_pairs=False,
                require_exact_shadow_compare=False)

        def build_pairs(
            graph: ArtifactGraph,
        ) -> PairCandidateStore | ReducedPairCandidateSource:

            lifecycle = graph.get(Artifact.LIFECYCLE)
            event_prestate = graph.get(Artifact.PRESTATE)
            from .formal_pair_workload_routing import route_stock_pairs
            prepared = self.direct_pair_inputs if self.pair_direct_preparation else None
            pair_children = self.factor_input._pair_children if self.factor_input is not None else None
            reused_pair_children = (prepared is not None and pair_children is not None
                                    and prepared.child_csr is pair_children.child_csr)
            if prepared is None and self.factor_input is not None and self.active_policy() is None:
                if pair_children is not None:
                    prepared = pair_children.bind(pairing._prepare_order_columns(lifecycle))
                    reused_pair_children = prepared is not None
            prepared_inputs, _ = route_stock_pairs(
                lifecycle,
                prepared,
                self.candidate_gate_config.pair_horizon_nanoseconds / 1_000_000_000,
            )
            from .formal_pair_reducers import PairReducerSink

            reduction_sinks = tuple(
                sink for sink in self.pair_candidate_sinks if isinstance(sink, PairReducerSink)
            )
            if reduction_sinks:
                if "terminal_ts" not in lifecycle and any(sink.plan.bbo_specs for sink in reduction_sinks):
                    full_lifecycle = build_formal_lifecycle(self.windows, event_prestate=event_prestate).set_index("order_id")
                    lifecycle = lifecycle.copy()
                    lifecycle["terminal_ts"] = lifecycle.order_id.map(full_lifecycle.terminal_ts)
                    lifecycle["terminal_seq"] = lifecycle.order_id.map(full_lifecycle.terminal_seq)
                impact_logics = {
                    "best_quote_response",
                    "depletion_or_large_trade_response",
                    "spread_regime_response",
                    "imbalance_flip_response",
                    "volatility_jump_response",
                    "unexpected_response",
                }
                needs_impacts = Artifact.IMPACTS in self.selected or any(
                    spec.base_logic in impact_logics
                    for sink in reduction_sinks
                    for spec in sink.plan.transform_specs
                )
                market_impacts = (
                    graph.get(Artifact.IMPACTS) if needs_impacts else pd.DataFrame()
                )
                transform_context = SharedArtifacts(
                    code=self.identity["code"],
                    date=self.identity["date"],
                    input_options=(self.factor_input.options if self.factor_input is not None else DEFAULT_FACTOR_INPUT_OPTIONS),
                    lifecycle=lifecycle,
                    event_prestate=event_prestate,
                    order_prestate=graph.get(Artifact.ORDER_PRESTATE),
                    pair_candidates=None,
                    quote_tick_metadata=self.resolved_quote_metadata(),
                    market_impacts=market_impacts,
                    historical_baselines=MappingProxyType(
                        {
                            str(kind): frame.copy()
                            for kind, frame in (self.historical_baselines or {}).items()
                        }
                    ),
                    phase_seconds=MappingProxyType(dict(self.phase_seconds)),
                    factor_window_id=self.window.window_id,
                    factor_window_token=self.window.output_token,
                    factor_window_spec_hash=self.window.spec_hash,
                    factor_window_spec=self.window,
                    response_lookback_seconds=(
                        self.candidate_gate_config.response_lookback_seconds
                    ),
                )
                from .formal_response_engine import build_pair_stock_context

                self.pair_stock_context = build_pair_stock_context(transform_context,
                    include_responses=(self.build_pair_stock_context_on_return or
                        any(sink.plan.response_plan.outputs for sink in reduction_sinks)))
                released_market_impacts = market_impacts.iloc[0:0].copy()
                released_market_impacts.attrs.update(market_impacts.attrs)
                transform_context = replace(
                    transform_context,
                    market_impacts=released_market_impacts,
                    pair_stock_context=self.pair_stock_context,
                )
                for sink in reduction_sinks:
                    sink.bind_context(transform_context)
            producer_arguments = dict(
                execution=self.execution,
                pair_scoring_mode=self.pair_scoring_mode,
                pair_candidate_staging_path=self.pair_candidate_staging_path,
                source_events=self.windows.evidence_events,
                max_wall_seconds=self.pair_candidate_window_seconds,
                max_event_count=self.pair_candidate_window_events,
                candidate_gate_config=self.candidate_gate_config,
                date=self.identity["date"],
                code=self.identity["code"],
                window_token=self.window.output_token,
                quote_tick_metadata=self.resolved_quote_metadata(),
                batch_config=self.pair_candidate_batch_config,
                compute_logical_fingerprint=self.compute_pair_logical_fingerprint,
                collect_replacement_order_ids=self.collect_pair_replacement_order_ids,
                full_enumeration_audit=self.full_pair_enumeration_audit,
                candidate_batch_workers=self.pair_candidate_batch_workers,
                candidate_batch_queue_depth=self.pair_candidate_batch_queue_depth,
                prepared_inputs=prepared_inputs,
                projected_columns=self.pair_candidate_projected_columns,
                pair_candidate_replay=self.pair_candidate_replay,
            )
            from .formal_pair_shard_execution import current_pair_shard_execution
            shard_settings = current_pair_shard_execution()
            value = None
            if (shard_settings.enabled and self.pair_cancel_workers == 1
                    and len(reduction_sinks) == 1 and len(self.pair_candidate_sinks) == 1
                    and self.pair_cancel_shard_count == 1):
                from .formal_parallel_production_pairs import produce_parallel_production_pairs
                value = produce_parallel_production_pairs(lifecycle=lifecycle, prestate=event_prestate,
                    context=transform_context, sink=reduction_sinks[0], settings=shard_settings,
                    **producer_arguments)
            if value is not None:
                pass
            elif self.pair_cancel_workers > 1:
                if len(reduction_sinks) != 1 or len(self.pair_candidate_sinks) != 1 or self.pair_cancel_shard_count != 1 or self.execution.create_parquet_sink or self.compute_pair_logical_fingerprint or self.collect_pair_replacement_order_ids:
                    raise ValueError("parallel structural pairs require one support sink and no persisted pair rows")
                from .formal_parallel_structural_pairs import produce_parallel_structural_pairs
                mode = self.pair_cancel_shard_mode
                sink = reduction_sinks[0]
                value = produce_parallel_structural_pairs(lifecycle=lifecycle, prestate=event_prestate,
                    context=transform_context, plan=sink.plan, workers=self.pair_cancel_workers,
                    cpu_slots=self.pair_cpu_slot_root, shard_mode=mode,
                    dual_sink=sink if mode == "interleaved" and hasattr(sink, "accept_structural_shards") else None,
                    **producer_arguments)
            else:
                value = _produce_pair_candidate_source(lifecycle, event_prestate, pair_candidate_sinks=self.pair_candidate_sinks,
                    cancel_shard_index=self.pair_cancel_shard_index, cancel_shard_count=self.pair_cancel_shard_count,
                    cancel_shard_mode=self.pair_cancel_shard_mode, **producer_arguments)
            from .formal_memory_pairs import CurrentRunPairReplay
            for sink in self.pair_candidate_sinks:
                if isinstance(sink, CurrentRunPairReplay) and not sink.overflowed:
                    sink.canonical_events=self.canonical_events
            stats = value.stats
            if reused_pair_children:
                value._stream_telemetry = dict(value.stream_telemetry, pair_child_axes_reused=True)
            stream_telemetry = dict(value.stream_telemetry)
            stream_phases = dict(stream_telemetry.get("phase_seconds", {}))
            self.phase_seconds.update(
                {
                    "pair_prepare": float(stats.prepare_seconds),
                    "pair_parquet_write": float(stats.parquet_write_seconds),
                    **{
                        name: float(stream_phases.get(name, 0.0))
                        for name in PAIR_STREAM_TELEMETRY_PHASES
                    },
                }
            )
            return value
        self.build_pairs = build_pairs

        def build_impacts(graph: ArtifactGraph) -> pd.DataFrame:
            started = time.perf_counter()
            options = ({'public_order_behavior': True} if self.factor_input is not None
                       and self.factor_input.options.public_order_behavior else {})
            if not options:
                from .szse_replay import ReplayPlan
                plan = self.replay_plan
                if plan is None:
                    from .formal_impacts import reusable_queue_plan
                    plan = reusable_queue_plan(self.market_impact_replay_plan, self.canonical_events.frame)
                if plan is None:
                    from .replay_options import evidence_cutoff
                    block = self.canonical_events
                    events = block.frame.iloc[block.replay_positions] if len(block.future_positions) else block.frame
                    plan = ReplayPlan.from_events(events, cutoff=evidence_cutoff(self.windows, events))
                options['replay_plan'] = plan
            value = build_market_impacts(graph.get(Artifact.PRESTATE), **options)
            self.phase_seconds["market_impacts_build"] = time.perf_counter() - started
            return value
        self.build_impacts = build_impacts

        self.graph = ArtifactGraph(
            {
                Artifact.PRESTATE: self.build_prestate,
                Artifact.LIFECYCLE: self.build_lifecycle,
                Artifact.ORDER_PRESTATE: self.build_order_prestate,
                Artifact.PAIRS: self.build_pairs,
                Artifact.IMPACTS: self.build_impacts,
            }
        )
        self.graph.build(self.selected)
        self.lifecycle = self.graph.get(Artifact.LIFECYCLE)
        self.event_prestate = self.graph.get(Artifact.PRESTATE)
        self.market_impacts = self.graph.peek(Artifact.IMPACTS, pd.DataFrame())
        self.pair_candidates = self.graph.peek(Artifact.PAIRS)

    def _capture_exactness(self):
        self.exactness_evidence: dict[str, object] = {}
        if self.capture_exactness_evidence:
            self.exactness_started = time.perf_counter()
            self.pair_fingerprint = (
                None
                if self.pair_candidates is None
                else getattr(
                    self.pair_candidates,
                    "_logical_fingerprint",
                    None,
                )
                or getattr(
                    self.pair_candidates,
                    "logical_fingerprint",
                    None,
                )
            )
            self.event_positions = self.canonical_events.evidence_positions
            if np.all(self.event_positions[1:] > self.event_positions[:-1]):
                self.event_identities = frame_exactness_identities(self.canonical_events.frame,
                    {name: tuple(self.canonical_events.frame.columns) for name in ("canonical", "evidence")},
                    row_positions={"evidence": self.event_positions})
            else:
                self.event_identities = {"canonical": frame_exactness_identity(self.canonical_events.frame),
                    "evidence": frame_exactness_identity(self.windows.evidence_events)}
            self.input_frame = self.events.frame if isinstance(self.events, CanonicalEventBlock) else self.events
            self.input_identity = (self.event_identities["canonical"] if self.input_frame is self.canonical_events.frame
                else frame_exactness_identity(self.input_frame))
            self.prestate_projections = {"event_prestate": tuple(self.event_prestate.columns)}
            if self.order_prestate_positions is not None:
                self.prestate_projections["order_prestate"] = tuple(self.event_prestate.columns)
            self.prestate_identities = frame_exactness_identities(self.event_prestate, self.prestate_projections,
                _column_hashes=self.prestate_column_hashes,
                row_positions=({"order_prestate": self.order_prestate_positions}
                    if self.order_prestate_positions is not None else None))
            if self.order_prestate_positions is None:
                self.prestate_identities["order_prestate"] = frame_exactness_identity(pd.DataFrame())
            self.artifact_identities = {
                "input_events": self.input_identity,
                "canonical_events": {
                    **self.event_identities["canonical"],
                    "context_rows": int(
                        len(self.canonical_events.context_positions)
                    ),
                    "evidence_rows": int(
                        len(self.canonical_events.evidence_positions)
                    ),
                    "future_rows": int(
                        len(self.canonical_events.future_positions)
                    ),
                },
                "evidence_events": self.event_identities["evidence"],
                "event_prestate": self.prestate_identities["event_prestate"],
                "lifecycle": frame_exactness_identities(self.lifecycle, {"frame": tuple(self.lifecycle.columns)},
                    _column_hashes=self.lifecycle_column_hashes)["frame"],
                "order_prestate": self.prestate_identities["order_prestate"],
                "market_impacts": frame_exactness_identity(self.market_impacts),
                "pair_candidates": {
                    "rows": int(
                        0
                        if self.pair_candidates is None
                        else self.pair_candidates.stats.candidate_row_count
                    ),
                        "logical_fingerprint": str(
                            self.pair_fingerprint or ""
                        ),
                },
            }
            self.exactness_evidence = {
                "schema_version": "formal-shared-artifact-exactness-v1",
                "artifacts": self.artifact_identities,
                "artifacts_sha256": identities_sha256(
                    self.artifact_identities
                ),
            }
            self.phase_seconds["shared_exactness_identity"] = time.perf_counter() - self.exactness_started

    def _assemble_artifacts(self):
        from .formal_response_engine import build_pair_stock_context
        from .visible_candidate_policy import active_policy
        self.build_pair_stock_context = build_pair_stock_context

        self.artifacts = SharedArtifacts(
            code=self.identity["code"],
            date=self.identity["date"],
            input_options=(self.factor_input.options if self.factor_input is not None else DEFAULT_FACTOR_INPUT_OPTIONS),
            lifecycle=self.lifecycle,
            event_prestate=self.event_prestate,
            order_prestate=self.graph.peek(Artifact.ORDER_PRESTATE, pd.DataFrame()),
            pair_candidates=self.pair_candidates,
            quote_tick_metadata=self.resolved_quote_metadata(),
            market_impacts=self.market_impacts,
            historical_baselines=MappingProxyType(
                {
                    str(kind): frame.copy()
                    for kind, frame in (self.historical_baselines or {}).items()
                }
            ),
            phase_seconds=MappingProxyType(dict(self.phase_seconds)),
            factor_window_id=self.window.window_id,
            factor_window_token=self.window.output_token,
            factor_window_spec_hash=self.window.spec_hash,
            factor_window_spec=self.window,
            response_lookback_seconds=(
                self.candidate_gate_config.response_lookback_seconds
            ),
            exactness_evidence=MappingProxyType(self.exactness_evidence),
            canonical_events=self.canonical_events.frame,
        )
        if self.pair_stock_context is None and self.build_pair_stock_context_on_return:
            self.pair_stock_context = self.build_pair_stock_context(self.artifacts)
        self.retained_market_impacts = self.market_impacts
        if not self.retain_market_impacts_dataframe:
            self.retained_market_impacts = self.market_impacts.iloc[0:0].copy()
            self.retained_market_impacts.attrs.update(self.market_impacts.attrs)
        return replace(
            self.artifacts,
            market_impacts=self.retained_market_impacts,
            pair_stock_context=self.pair_stock_context,
        )


@dataclass
class _StockDayExecution:
    """单股单日的计划、共享构建、打分、归约和结果封装。"""
    engine: FormalFactorEngine
    events: pd.DataFrame
    code: str | None
    date: str | None
    historical_baselines: Mapping[str, pd.DataFrame] | None
    pair_candidate_staging_path: str | Path | PairCandidateBuildTarget | None
    pair_candidate_sinks: Sequence[object]
    source_projections_only: bool
    replay_plan: object | None
    factor_input: FactorInput | None
    event_prestate_observer: Callable | None

    def run(self):
        try:
            result = self._prepare_execution()
            if result is not None:
                return result
            result = self._build_artifacts()
            if result is not None:
                return result
            result = self._prepare_scorers()
            if result is not None:
                return result
            result = self._score_specifications()
            if result is not None:
                return result
            result = self._reduce_outputs()
            if result is not None:
                return result
            return self._assemble_result()
        finally:
            # 回调只在本次执行内使用，及时解除状态与闭包的相互引用。
            self.__dict__.clear()

    def _prepare_execution(self):
        self.input_options = (self.factor_input.options if self.factor_input is not None else DEFAULT_FACTOR_INPUT_OPTIONS)
        if self.factor_input is not None:
            if self.replay_plan is not None:
                raise ValueError("prepared factor input cannot carry a raw replay plan")
            self.events = self.factor_input.events
        if self.source_projections_only and (self.engine.count_proxy_registry is None or self.engine.config.capture_order_scores
                                        or self.engine.config.phase != 'score'):
            raise ValueError('source projections require a score-phase count-proxy engine')
        self.phase_seconds = {
            **{name: 0.0 for name in SHARED_ARTIFACT_PHASES},
            "shared_artifact_build_total": 0.0,
            "baseline_validation": 0.0,
            "scorer_total": 0.0,
            "aggregation_total": 0.0,
        }
        self.baseline_views = self.historical_baselines or {}
        self.pre_artifact_skip_reasons = {
            specification.specification_id: _pre_artifact_skip_reason(
                specification,
                self.engine.scorer_registry[specification.base_logic],
                self.baseline_views,
            )
            for specification in self.engine.specifications
        }
        if self.source_projections_only and any(self.pre_artifact_skip_reasons.values()):
            raise ValueError('source projection requires every selected frozen scorer to be available')
        if self.engine.config.capture_order_scores and self.engine.count_proxy_registry is None:
            raise ValueError("order-score capture requires a count-proxy registry")
        self.captured_member_set = (
            set(self.engine.count_proxy_registry.scorers)
            if self.engine.config.capture_order_scores
            else set()
        )
        self.active_specifications = tuple(
            specification
            for specification in self.engine.specifications
            if self.pre_artifact_skip_reasons[specification.specification_id] is None
            and (
                not self.engine.config.capture_order_scores
                or self.engine._count_proxy_alias_by_specification.get(
                    specification.specification_id
                ) in self.captured_member_set
            )
        )
        if self.engine.config.capture_order_scores:
            self.active_ids = {
                specification.specification_id
                for specification in self.active_specifications
            }
            self.pre_artifact_skip_reasons = {
                **self.pre_artifact_skip_reasons,
                **{
                    specification.specification_id: "calibration_capture_not_required"
                    for specification in self.engine.specifications
                    if specification.specification_id not in self.active_ids
                    and self.pre_artifact_skip_reasons[specification.specification_id] is None
                },
            }
        self.pair_execution = self.engine.pair_execution_plan(
            active_specifications=self.active_specifications
        ).require_valid()
        from .visible_candidate_policy import active_policy
        self.active_policy = active_policy
        self.visibility = self.active_policy()
        if self.visibility is not None:
            self.pair_execution = replace(self.pair_execution, create_parquet_sink=False,
                create_reducer_sink=self.visibility.online_pair_reduction, persist_full_pairs=False,
                require_exact_shadow_compare=False)
        self.reduction_sink = None
        self.pair_projected_columns: Sequence[str] | None = None
        if self.pair_execution.create_reducer_sink:
            from .formal_pair_reducers import (
                PAIR_REDUCER_STREAM_COLUMNS,
                PairReducerSink,
            )
            self.PAIR_REDUCER_STREAM_COLUMNS = PAIR_REDUCER_STREAM_COLUMNS
            self.PairReducerSink = PairReducerSink
            if self.engine.count_proxy_registry is not None:
                self.pair_projected_columns = self.PAIR_REDUCER_STREAM_COLUMNS

            self.reduction_parameters, self.reduction_plan = self.engine._stock_pair_reduction(
                self.active_specifications, self.input_options)
            if self.reduction_plan.signatures:
                self.reduction_sink = self.PairReducerSink(
                    self.reduction_plan,
                    response_execution_mode=(
                        self.engine.config.response_execution_mode
                    ),
                    capture_exactness_evidence=(
                        self.engine.config.capture_exactness_evidence
                    ),
                    enable_adaptive_response_prelookup=(
                        self.engine.config.response_execution_mode == "optimized"
                    ),
                )
                if self.visibility is not None and self.visibility.online_pair_reduction:
                    from .visible_stream_execution import VisiblePairReducerSink
                    self.VisiblePairReducerSink = VisiblePairReducerSink
                    self.reduction_sink = self.VisiblePairReducerSink(self.reduction_parameters,policy=self.visibility,
                        response_execution_mode=self.engine.config.response_execution_mode,
                        capture_exactness_evidence=self.engine.config.capture_exactness_evidence)
                if self.engine.config.capture_order_scores:
                    self.reduction_sink.set_telemetry_enabled(False)
        self.required = set(persisted_artifacts(self.engine.config.phase))
        self.observation_kinds = self.engine.historical_baseline_kinds
        if (
            self.engine.config.phase == "train"
            and "response_latency" in self.observation_kinds
        ):
            # Historical observation primitives are a formal calibration
            # artifact.  Response latency is the only observation kind that
            # independently requires market impacts.  Other active response
            # factors may still request impacts through their scorer graph.
            self.required.add(Artifact.IMPACTS)
        if self.active_specifications:
            self.required.add(Artifact.LIFECYCLE)
            for self.specification in self.active_specifications:
                self.required.update(
                    self.engine.scorer_registry[self.specification.base_logic].artifacts
                )
        if not self.required:
            self.resolved_code, self.resolved_date = _stock_day_identity(
                self.events, code=self.code, date=self.date
            )
            return self.engine._static_skipped_stock_day_result(
                self.resolved_code,
                self.resolved_date,
                skip_reasons=self.pre_artifact_skip_reasons,
                phase_seconds=self.phase_seconds,
            )
        self.combined_pair_sinks = (
            *self.pair_candidate_sinks,
            *((self.reduction_sink,) if self.reduction_sink is not None else ()),
        )

    def _build_artifacts(self):
        self.shared_started = time.perf_counter()
        try:
            self.artifacts = build_shared_artifacts(
                self.events,
                prestate_top_n=self.engine.config.prestate_top_n,
                trade_lookback_ms=self.engine.config.trade_lookback_ms,
                event_replay_mode=self.engine.config.event_replay_mode,
                **(dict(event_prestate_observer=self.event_prestate_observer)
                   if self.event_prestate_observer is not None else {}),
                replay_options=self.engine.config.replay_options, replay_plan=self.replay_plan, factor_input=self.factor_input,
                pair_candidate_window_seconds=self.engine.config.pair_candidate_window_seconds,
                pair_candidate_window_events=self.engine.config.pair_candidate_window_events,
                quantity_gate_fraction=self.engine.config.quantity_gate_fraction,
                limit_price_gate_ticks=self.engine.config.limit_price_gate_ticks,
                response_lookback_seconds=self.engine.config.response_lookback_seconds,
                historical_baselines=self.historical_baselines,
                required_artifacts=self.required,
                pair_candidate_staging_path=(
                    (
                        self.pair_candidate_staging_path
                        if self.pair_candidate_staging_path is not None
                        else _unique_pair_staging_path(
                            formal_pair_candidate_staging_root(
                                self.engine.config.output_root,
                                window_token=self.engine.config.window_spec.output_token,
                            )
                            / "components.parquet"
                        )
                    )
                    if self.pair_execution.create_parquet_sink
                    else None
                ),
                pair_candidate_sinks=self.combined_pair_sinks,
                pair_execution_plan=self.pair_execution,
                pair_scoring_mode=self.engine.config.pair_scoring_mode,
                window_spec=self.engine.config.window_spec,
                retain_market_impacts_dataframe=(
                    self.engine.config.phase == "train"
                    or self.engine.count_proxy_registry is not None
                ),
                capture_exactness_evidence=(
                    self.engine.config.capture_exactness_evidence
                ),
                compute_pair_logical_fingerprint=(
                    self.engine.count_proxy_registry is None
                    or self.engine.config.capture_exactness_evidence
                ),
                full_pair_enumeration_audit=(
                    not self.engine.config.capture_order_scores
                ),
                pair_candidate_batch_config=(
                    COUNT_PROXY_PAIR_BATCH_CONFIG
                    if self.engine.count_proxy_registry is not None
                    else PairCandidateBatchConfig()
                ),
                pair_candidate_projected_columns=self.pair_projected_columns,
            )
        except NoEvidenceOrders:
            if self.source_projections_only:
                raise ValueError('source projection requires evidence orders') from None
            self.phase_seconds["shared_artifact_build_total"] = (
                time.perf_counter() - self.shared_started
            )
            self.phase_seconds["shared_artifact_unattributed"] = self.phase_seconds[
                "shared_artifact_build_total"
            ]
            self.resolved_code, self.resolved_date = _stock_day_identity(self.events, code=self.code, date=self.date)
            return self.engine._empty_stock_day_result(
                self.resolved_code,
                self.resolved_date,
                pair_candidate_staging_path=self.pair_candidate_staging_path,
                pair_candidate_sinks=self.combined_pair_sinks,
                pair_execution_plan=self.pair_execution,
                phase_seconds=self.phase_seconds,
            )
        self.phase_seconds["shared_artifact_build_total"] = (
            time.perf_counter() - self.shared_started
        )
        if self.engine.raw_bank:
            if self.engine.structural_parameters["benchmark_only"] and self.artifacts.date not in self.engine.structural_parameters["bundle"]["dates"]:
                raise ValueError("benchmark parameters cannot run outside their benchmark date")
            self.artifacts = replace(self.artifacts, structural_parameters=self.engine.structural_parameters)
        if self.artifacts.pair_candidates is not None:
            from .formal_memory_pairs import MemoryPairCandidateStore
            self.MemoryPairCandidateStore = MemoryPairCandidateStore
            self.artifacts.pair_candidates._pair_scoring_mode = (
                "stream" if self.visibility is not None and self.visibility.online_pair_reduction else
                "store" if isinstance(self.artifacts.pair_candidates, self.MemoryPairCandidateStore)
                else self.engine.config.pair_scoring_mode
            )
        self.phase_seconds.update(
            {
                name: float(value)
                for name, value in self.artifacts.phase_seconds.items()
            }
        )
        self.phase_seconds["shared_artifact_unattributed"] = max(
            0.0,
            self.phase_seconds["shared_artifact_build_total"]
            - sum(
                self.phase_seconds[name]
                for name in SHARED_ARTIFACT_EXCLUSIVE_PHASES
                if name != "shared_artifact_unattributed"
            ),
        )
        self.baseline_validation_started = time.perf_counter()
        validate_hist_baseline_bundle(
            self.artifacts.historical_baselines,
            current_date=self.artifacts.date,
            code=self.artifacts.code,
            window_spec=self.engine.config.window_spec,
            frozen_calibration_replay_through_date=(
                self.engine.config.frozen_calibration_replay_through_date
            ),
        )
        self.phase_seconds["baseline_validation"] = (
            time.perf_counter() - self.baseline_validation_started
        )

    def _prepare_scorers(self):
        self.workspace = ScoringWorkspace(matrix_scoring=self.engine.config.stock_scoring_mode == 'matrix')
        from .formal_pair_workload_routing import current_stock_pair_route
        route = current_stock_pair_route()
        if route is not None:
            self.workspace.record_count('pair_stock_workload_upper_bound',route['workload'])
            self.workspace.record_count('pair_native_heavy_selected_count',int(route['native_selected']))
        self.aggregation_context: AggregationContext | None = None
        self.capture_order_ids: np.ndarray | None = None
        self.capture_quality_mask: np.ndarray | None = None
        if self.active_specifications:
            self.aggregation_context_started = time.perf_counter()
            if self.engine.config.capture_order_scores:
                self.required_capture_columns = {"order_id", "observable_for_lifecycle"}
                self.missing_capture_columns = sorted(
                    self.required_capture_columns.difference(self.artifacts.lifecycle.columns)
                )
                if self.missing_capture_columns:
                    raise KeyError(
                        "lifecycle is missing required capture columns: "
                        f"{self.missing_capture_columns}"
                    )
                if self.artifacts.lifecycle["order_id"].duplicated().any():
                    raise ValueError("lifecycle order_id must be unique")
                self.capture_order_ids = pd.to_numeric(
                    self.artifacts.lifecycle["order_id"], errors="raise"
                ).to_numpy(dtype=np.int64, copy=False)
                self.capture_quality_mask = (
                    self.artifacts.lifecycle["observable_for_lifecycle"]
                    .astype("boolean")
                    .fillna(False)
                    .to_numpy(dtype=bool, copy=False)
                )
                self.capture_order_ids.setflags(write=False)
                self.capture_quality_mask.setflags(write=False)
            else:
                self.aggregation_context = AggregationContext.from_lifecycle(
                    self.artifacts.lifecycle,
                    price_tick_scale=self.engine.config.price_tick_scale,
                )
            self.aggregation_context_seconds = (
                time.perf_counter() - self.aggregation_context_started
            )
            self.phase_seconds["aggregation_total"] += self.aggregation_context_seconds
            self.workspace.add_phase("aggregation", self.aggregation_context_seconds)
            self.workspace.record_count(
                "aggregation_position_map_build_count"
            )
        self.planned_scorers: dict[str, _PlannedScorerRun] = {}
        for self.specification in self.active_specifications:
            self.registration = self.engine.scorer_registry[
                self.specification.base_logic
            ]
            self.params = self.engine._registered_parameters(self.specification, self.input_options)
            self.horizon = HorizonSpec(
                logic=self.specification.specification_id,
                anchor_column=self.registration.horizon_anchor_column,
                theta_wall_seconds=self.params.theta_wall_seconds,
                p=self.params.p,
                kernel_floor=self.engine.config.kernel_floor,
            )
            if self.specification.base_logic in {'aggressive_burst','child_execution_sequence'}:
                from .formal_chains import aggressive_observation_spec
                self.horizon = aggressive_observation_spec(self.specification.specification_id,self.params,
                    kernel_floor=self.engine.config.kernel_floor)
            self.planned_scorers[self.specification.specification_id] = (
                _PlannedScorerRun(
                    params=self.params,
                    horizon=self.horizon,
                    cache_key=scorer_output_cache_key(
                        base_logic=self.specification.base_logic,
                        params=self.params,
                        scorer_variant=(
                            f"{self.registration.scorer.__module__}."
                            f"{self.registration.scorer.__qualname__}",
                            self.registration.horizon_anchor_column,
                            (self.specification.specification_id if self.specification.base_logic
                                in {'aggressive_burst', 'child_execution_sequence'} else None),
                        ),
                    ),
                )
            )
        self.scorer_cache_plan = self.workspace.plan_scorer_output_cache(
            [
                plan.cache_key
                for plan in self.planned_scorers.values()
            ]
        )
        self.row: dict[str, object] = {
            "date": self.artifacts.date,
            "code": self.artifacts.code,
            "engine_schema_version": FORMAL_ENGINE_SCHEMA_VERSION,
            "config_hash": self.engine.config.config_hash,
            "registry_hash": self.engine.catalog.registry_hash,
            "scorer_registry_hash": self.engine.scorer_registry.registry_hash,
        }
        self.telemetry: list[FactorTelemetry] = []
        self.proxy_scores: dict[str, np.ndarray] = {}
        self.fast_cancel_raw_scores: dict[str, np.ndarray] = {}
        self.proxy_observable: dict[str, np.ndarray] = {}
        self.proxy_bank_telemetry: dict[str, object] = {}
        self.aggressive_censoring: dict[str, object] | None = None
        self.scorer_execution_seconds: dict[str, float] = {}
        self.audit_tables: dict[str, object] = {}
        self.execution_specifications = (
            self.active_specifications
            if self.engine.config.capture_order_scores
            else self.engine.specifications
        )

    def _score_specifications(self):
        self.matrix_scoring = self.engine.config.stock_scoring_mode == 'matrix'
        if self.matrix_scoring and (self.engine.count_proxy_registry is None or self.engine.config.capture_order_scores):
            raise ValueError('stock scoring matrix requires count-proxy production scores')
        self.pending_score_columns = []
        for self.specification in self.execution_specifications:
            self.registration = self.engine.scorer_registry[self.specification.base_logic]
            if self.engine.count_proxy_registry is None:
                self.row.update(
                    {
                        column: math.nan
                        for column in self.specification.formal_columns.values()
                    }
                )
                self.row.update(
                    {
                        diagnostic_column(self.specification.specification_id, name): math.nan
                        for name in _diagnostic_names()
                    }
                )
            self.skip_reason = self.pre_artifact_skip_reasons[
                self.specification.specification_id
            ]
            if self.skip_reason is not None:
                self.telemetry.append(
                    FactorTelemetry(
                        specification_id=self.specification.specification_id,
                        base_logic=self.specification.base_logic,
                        status="skipped",
                        reason=self.skip_reason,
                        horizon_anchor_column=self.registration.horizon_anchor_column,
                        horizon_seconds=None,
                        score_na_count=0,
                        right_censored_count=0,
                    )
                )
                if (
                    self.engine.count_proxy_registry is not None
                    and not self.engine.config.capture_order_scores
                    and self.skip_reason.startswith("blocked: missing_hist_baseline")
                ):
                    self.alias = self.engine._count_proxy_alias_by_specification.get(
                        self.specification.specification_id
                    )
                    if self.alias is None or self.aggregation_context is None:
                        raise ValueError(
                            "count proxy registry is missing a baseline-blocked scorer"
                        )
                    self.proxy_scores[self.alias] = np.zeros(
                        len(self.aggregation_context.order_id), dtype=np.float64
                    )
                    self.proxy_observable[self.alias] = np.zeros(
                        len(self.aggregation_context.order_id), dtype=bool
                    )
                continue

            self.planned_scorer = self.planned_scorers[
                self.specification.specification_id
            ]
            self.params = self.planned_scorer.params
            self.horizon = self.planned_scorer.horizon
            self.scorer_key = self.planned_scorer.cache_key
            self.scorer_started = time.perf_counter()
            self.scorer_phase_before = sum(self.workspace.phase_seconds.values())
            _emit_formal_progress(
                # Per-factor synchronous appends serialize all worker
                # processes on one JSONL lock.  The reporter still keeps this
                # state for its bounded heartbeat and the scheduler emits the
                # stock completion event synchronously.
                immediate=False,
                phase="formal_scorer_start",
                specification_id=self.specification.specification_id,
                base_logic=self.specification.base_logic,
                scorer_total_seconds=float(
                    self.phase_seconds["scorer_total"]
                ),
                aggregation_total_seconds=float(
                    self.phase_seconds["aggregation_total"]
                ),
            )
            try:
                def compute_scorer_output() -> pd.Series | ScorerOutput:
                    cluster_options = ({'specification_id': self.specification.specification_id}
                        if self.specification.base_logic in {'aggressive_burst', 'child_execution_sequence'} else {})
                    with self.workspace.activate():
                        if self.visibility is not None:
                            member = self.engine._count_proxy_alias_by_specification.get(
                                self.specification.specification_id, self.specification.specification_id)
                            with self.visibility.scorer(member, self.specification.base_logic):
                                return self.registration.scorer(self.artifacts, self.params, **cluster_options)
                        return self.registration.scorer(self.artifacts, self.params, **cluster_options)
                self.compute_scorer_output = compute_scorer_output

                self.raw_output = self.workspace.scorer_output(
                    self.scorer_cache_plan,
                    self.scorer_key,
                    self.compute_scorer_output,
                )
            except HistoricalBaselineBlocked as exc:
                self.scorer_seconds = time.perf_counter() - self.scorer_started
                self.scorer_execution_seconds[self.specification.specification_id] = self.scorer_seconds
                self.phase_seconds["scorer_total"] += self.scorer_seconds
                _record_scorer_remainder(
                    self.workspace,
                    base_logic=self.specification.base_logic,
                    elapsed_seconds=self.scorer_seconds,
                    phase_before=self.scorer_phase_before,
                )
                self.telemetry.append(
                    FactorTelemetry(
                        specification_id=self.specification.specification_id,
                        base_logic=self.specification.base_logic,
                        status="skipped",
                        reason=f"blocked: {exc}",
                        horizon_anchor_column=self.registration.horizon_anchor_column,
                        horizon_seconds=None,
                        score_na_count=0,
                        right_censored_count=0,
                    )
                )
                if self.engine.count_proxy_registry is not None:
                    self.alias = self.engine._count_proxy_alias_by_specification.get(
                        self.specification.specification_id
                    )
                    self.proxy_order_ids = (
                        self.capture_order_ids
                        if self.engine.config.capture_order_scores
                        else (
                            None
                            if self.aggregation_context is None
                            else self.aggregation_context.order_id
                        )
                    )
                    if self.alias is None or self.proxy_order_ids is None:
                        raise ValueError(
                            "count proxy registry is missing a baseline-blocked scorer"
                        )
                    self.proxy_scores[self.alias] = np.zeros(
                        len(self.proxy_order_ids), dtype=np.float64
                    )
                    self.proxy_observable[self.alias] = np.zeros(
                        len(self.proxy_order_ids), dtype=bool
                    )
                continue
            self.scorer_seconds = time.perf_counter() - self.scorer_started
            self.scorer_execution_seconds[self.specification.specification_id] = self.scorer_seconds
            self.phase_seconds["scorer_total"] += self.scorer_seconds
            _record_scorer_remainder(
                self.workspace,
                base_logic=self.specification.base_logic,
                elapsed_seconds=self.scorer_seconds,
                phase_before=self.scorer_phase_before,
            )
            _emit_formal_progress(
                immediate=False,
                phase="formal_scorer_complete",
                specification_id=self.specification.specification_id,
                base_logic=self.specification.base_logic,
                scorer_seconds=float(self.scorer_seconds),
                scorer_total_seconds=float(
                    self.phase_seconds["scorer_total"]
                ),
            )
            if self.matrix_scoring:
                self.pending_score_columns.append((self.specification, self.registration, self.planned_scorer,
                    self.raw_output, len(self.telemetry)))
                self.telemetry.append(None)
            else:
                self._aggregate_specification()
        if self.matrix_scoring:
            self._aggregate_scoring_matrix()

    def _scoring_horizon_mask(self, specification, registration, anchors, scorer_key, horizon):
        if registration.horizon_anchor_column in self.artifacts.lifecycle.columns:
            horizon_anchors = self.artifacts.lifecycle[registration.horizon_anchor_column]
            source_key = ('lifecycle', registration.horizon_anchor_column)
        else:
            if anchors is None:
                raise ValueError(f'{specification.specification_id}: scorer did not supply '
                    f'dynamic horizon anchors for {registration.horizon_anchor_column!r}')
            horizon_anchors = self.artifacts.lifecycle['order_id'].map(anchors)
            source_key = ('scorer_output', scorer_key)
        key = (source_key, horizon.horizon_seconds, self.engine.config.window_spec.spec_hash)

        def build():
            values = factor_observability(horizon_anchors, horizon,
                window_spec=self.engine.config.window_spec).to_numpy(dtype=bool)
            values.setflags(write=False)
            return values

        return self.workspace.get_or_compute('horizon_mask', key, build, phase='aggregation')

    def _aggregate_scoring_matrix(self):
        started = time.perf_counter()
        context = self.aggregation_context
        if context is None:
            raise RuntimeError('stock scoring matrix has no aggregation context')
        scores, masks = {}, {}
        for alias, values in self.proxy_scores.items():
            scores[alias] = pd.Series(values, index=pd.Index(context.order_id, name='order_id'), copy=False)
            masks[alias] = self.proxy_observable[alias]
        columns = []
        for specification, registration, planned, output, slot in self.pending_score_columns:
            alias = self.engine._count_proxy_alias_by_specification.get(specification.specification_id)
            if alias is None:
                raise ValueError('count proxy registry has no alias for active specification ' + specification.specification_id)
            anchors = _validated_horizon_anchors(output.horizon_anchors) if isinstance(output, ScorerOutput) else None
            scores[alias] = output.scores if isinstance(output, ScorerOutput) else output
            masks[alias] = self._scoring_horizon_mask(specification, registration, anchors, planned.cache_key, planned.horizon)
            columns.append((alias, specification, registration, planned, slot))
        names = (*self.engine.count_proxy_registry.scorers, *self.engine.count_proxy_registry.diagnostics)
        if set(scores) != set(names):
            raise ValueError('stock scoring matrix inventory differs: missing='
                +repr(sorted(set(names)-set(scores)))+', extra='+repr(sorted(set(scores)-set(names))))
        bank = ScorerMatrix.from_outputs(context.order_id, {name:scores[name] for name in names}, masks,
            context.lifecycle_quality_mask)
        self.scoring_matrix = bank
        self.proxy_scores = bank
        self.proxy_observable = {name:bank.available[:, position] for position, name in enumerate(bank.names)}
        for alias, specification, registration, planned, slot in columns:
            position = bank.column_index[alias]
            self.telemetry[slot] = FactorTelemetry(specification_id=specification.specification_id,
                base_logic=specification.base_logic, status='computed', reason='',
                horizon_anchor_column=registration.horizon_anchor_column,
                horizon_seconds=planned.horizon.horizon_seconds,
                score_na_count=int(bank.score_na_counts[position]),
                right_censored_count=int(bank.right_censored_counts[position]))
            if self.engine.raw_bank and alias in ('f04_fastcancel_1s_c', 'f04_fastcancel_3s_c'):
                self.fast_cancel_raw_scores[alias] = bank.raw_scores[:, position]
            if specification.specification_id == 'f26_adjacent_v2':
                from .formal_production_audit import aggressive_censoring_counts
                from .formal_scorers import _aggressive_cluster_artifact
                with self.workspace.activate():
                    cluster = _aggressive_cluster_artifact(self.artifacts, planned.params,
                        specification_id=specification.specification_id)
                self.aggressive_censoring = {
                    **aggressive_censoring_counts(context, cluster.nodes.order_id, bank.raw_scores[:, position], masks[alias]),
                    'specification_id': specification.specification_id, 'observation':'strict_lt_fixed_3.11_seconds',
                    'message_axis':'Q_equity' if self.engine.config.window_spec.market == 'XSHG' else 'S'}
        self.workspace.record_count('aggregation_score_alignment_count')
        self.workspace.record_count('aggregation_aligned_vector_reuse_count', len(columns))
        self.workspace.record_count('scoring_matrix_member_count', len(bank))
        self.phase_seconds['aggregation_total'] += time.perf_counter()-started


    def _reduce_outputs(self):
        if self.source_projections_only:
            from .formal_proxy_bank import reduce_source_projections
            self.reduce_source_projections = reduce_source_projections
            self.started = time.perf_counter()
            if self.aggregation_context is None or len(self.proxy_scores) != len(self.engine.specifications):
                raise ValueError('source projection scorer subset is incomplete')
            self.source_values = self.reduce_source_projections(registry=self.engine.count_proxy_registry,
                aggregation_context=self.aggregation_context, scorer_scores=self.proxy_scores)
            self.row.update(self.source_values)
            self.proxy_bank_telemetry['output_scope'] = 'registered_source_projections'
            self.proxy_bank_telemetry['source_aliases'] = list(self.proxy_scores)
            self.phase_seconds['aggregation_total'] += time.perf_counter() - self.started
        if self.engine.count_proxy_registry is not None and not self.engine.config.capture_order_scores and not self.source_projections_only:
            self.expected_aliases = {
                *self.engine.count_proxy_registry.scorers,
                *self.engine.count_proxy_registry.diagnostics,
            }
            if set(self.proxy_scores) != self.expected_aliases:
                raise ValueError(
                    "count proxy scorer matrix is incomplete: "
                    f"missing={sorted(self.expected_aliases.difference(self.proxy_scores))} "
                    f"unexpected={sorted(set(self.proxy_scores).difference(self.expected_aliases))}"
                )
            if set(self.proxy_observable) != self.expected_aliases:
                raise ValueError("count proxy scorer observability matrix is incomplete")
            if self.aggregation_context is None:
                raise RuntimeError("count proxy bank requires an aggregation context")
            self.proxy_started = time.perf_counter()
            self.tick_size = float(
                self.artifacts.quote_tick_metadata.raw_units_per_tick
                if self.artifacts.quote_tick_metadata is not None
                else 1.0
            )
            if self.engine.raw_bank:
                from .formal_structural_binding import resolve_stock_structural_scales
                self.resolve_stock_structural_scales = resolve_stock_structural_scales
                from .formal_window_states_v2 import build_window_states_v2
                self.build_window_states_v2 = build_window_states_v2
                from .formal_recovery import build_recovery_primitives
                self.build_recovery_primitives = build_recovery_primitives
                self.scales = self.resolve_stock_structural_scales(self.engine.structural_parameters, self.artifacts.code, date=self.artifacts.date)
                self.common_params = ScoreParameters.from_mapping(self.engine.specifications[0].parameters)
                self.context_options = {"depth_scale": self.scales["depth_scale"], "marketability_scale_ticks": self.common_params.theta_marketability_ticks, "book_decay_ticks": self.common_params.theta_bbo_ticks}
                self.recovery = self.workspace.get_or_compute("recovery_primitives", (self.artifacts.date, self.artifacts.code),
                    lambda: self.build_recovery_primitives(self.artifacts.event_prestate, self.artifacts.market_impacts,
                        theta_wall=self.common_params.theta_wall_seconds, theta_events=self.common_params.theta_events), phase="proxy_context")
            else:
                self.context_options, self.scales, self.recovery = {}, {}, None
            self.order_contexts = self.workspace.get_or_compute(
                "order_context_matrix",
                (
                    self.engine.count_proxy_registry.registry_hash,
                    self.artifacts.date,
                    self.artifacts.code,
                ),
                lambda: build_order_context_matrix(
                    self.artifacts.lifecycle,
                    self.artifacts.order_prestate,
                    self.artifacts.event_prestate,
                    market_impacts=self.artifacts.market_impacts,
                    diagnostic_scores=self.proxy_scores,
                    tick_size=self.tick_size,
                    input_options=self.input_options,
                    include_reference_contexts=self.engine.config.capture_version_comparisons,
                    **self.context_options,
                ),
                phase="proxy_context",
            )
            if self.order_contexts.ids != tuple(self.engine.count_proxy_registry.contexts):
                raise ValueError("computed context schema differs from proxy registry")
            self.window_states = self.workspace.get_or_compute(
                "window_state_vector",
                (
                    self.engine.count_proxy_registry.registry_hash,
                    self.artifacts.date,
                    self.artifacts.code,
                    "window_states",
                ),
                lambda: self.build_window_states_v2(self.artifacts.event_prestate, lambda_rv=self.scales["lambda_rv"],
                    state_ids=self.engine.count_proxy_registry.window_states,
                    trade_price_concentration=(not _adapted_sse_events(self.artifacts.canonical_events)
                        or self.input_options.trade_price_concentration),
                    bid_depth_scale=self.scales["bid_depth_scale"], ask_depth_scale=self.scales["ask_depth_scale"], raw_units_per_tick=self.tick_size) if self.engine.raw_bank else build_window_state_vector(
                    self.artifacts.lifecycle,
                    self.artifacts.event_prestate,
                    self.order_contexts,
                    market_impacts=self.artifacts.market_impacts,
                ),
                phase="proxy_context",
            )
            if self.window_states.ids != tuple(self.engine.count_proxy_registry.window_states):
                raise ValueError("computed window-state schema differs from proxy registry")
            self.phase_values: dict[str, float] = {}
            if self.engine.count_proxy_registry.cancel_phase_specs:
                self.phase_event_table = self.workspace.get_or_compute(
                    "cancel_phase_event_table",
                    (
                        self.engine.count_proxy_registry.registry_hash,
                        self.artifacts.date,
                        self.artifacts.code,
                        "events",
                    ),
                    lambda: build_cancel_phase_event_table(
                        self.artifacts.lifecycle,
                        self.artifacts.canonical_events,
                        window_spec=self.engine.config.window_spec,
                    ),
                    phase="proxy_context",
                )
                if self.phase_event_table.all_order_count != int(
                    self.aggregation_context.window_count
                ):
                    raise ValueError(
                        "cancel phase all-order denominator differs from aggregation"
                    )
                self.phase_bank = self.workspace.get_or_compute(
                    "cancel_phase_bank",
                    (
                        self.engine.count_proxy_registry.registry_hash,
                        self.artifacts.date,
                        self.artifacts.code,
                        "bank",
                    ),
                    lambda: compute_cancel_phase_bank(
                        lag_ns=self.phase_event_table.lag_ns,
                        order_index=self.phase_event_table.order_index,
                        all_order_count=self.phase_event_table.all_order_count,
                    ),
                    phase="proxy_reduction",
                )
                if np.asarray(self.phase_bank).shape != (
                    len(self.engine.count_proxy_registry.cancel_phase_specs),
                ):
                    raise ValueError("cancel phase bank returned an invalid inventory")
                self.phase_values = {
                    render_cancel_phase_column(spec): float(value)
                    for spec, value in zip(
                        self.engine.count_proxy_registry.cancel_phase_specs,
                        self.phase_bank,
                        strict=True,
                    )
                }
            self.mechanisms = build_mechanism_evidence(
                self.aggregation_context.order_id,
                self.proxy_scores,
                scorer_observable=self.proxy_observable,
                calibration=self.engine.count_proxy_registry.consensus_calibration,
                raw_member_contract=self.engine.raw_bank,
                union_a=self.input_options.union_a,
            )
            self.retreat_profile = self.engine._count_proxy_retreat_profile(self.artifacts)
            self.purpose_result = self.workspace.get_or_compute(
                "purpose_factor_bank",
                (
                    self.engine.count_proxy_registry.registry_hash,
                    self.artifacts.date,
                    self.artifacts.code,
                    "purposes",
                ),
                lambda: build_algorithm_purpose_factors(
                    aggregation_context=self.aggregation_context,
                    mechanisms=self.mechanisms,
                    scorer_scores=self.proxy_scores,
                    order_contexts=self.order_contexts,
                    window_states=self.window_states,
                    lifecycle=self.artifacts.lifecycle,
                    event_prestate=self.artifacts.event_prestate,
                    market_impacts=self.artifacts.market_impacts,
                    retreat_scores=self.retreat_profile.scores,
                    retreat_action_timestamps=(
                        self.retreat_profile.action_timestamps
                    ),
                    retreat_matched_edge_count=self.retreat_profile.matched_edge_count,
                    tick_size=self.tick_size,
                    raw_bank=self.engine.raw_bank,
                    input_options=self.input_options,
                    compute_illiquidity=any(name.startswith(("p32_", "p33_")) for name in self.engine.count_proxy_registry.purposes),
                    recovery=self.recovery,
                    theta_p03=self.scales.get("theta_p03"),
                    scorer_observable=self.proxy_observable,
                ),
                phase="proxy_purpose",
            )
            self.proxy_result = self.workspace.get_or_compute(
                "formal_proxy_bank",
                (
                    self.engine.count_proxy_registry.registry_hash,
                    self.artifacts.date,
                    self.artifacts.code,
                    "bank",
                ),
                lambda: build_formal_proxy_bank(
                    registry=self.engine.count_proxy_registry,
                    aggregation_context=self.aggregation_context,
                    scorer_scores=self.proxy_scores,
                    order_contexts=self.order_contexts,
                    window_states=self.window_states,
                    purpose_values=self.purpose_result.values,
                    mechanisms=self.mechanisms,
                    scorer_observable=self.proxy_observable,
                    phase_values=self.phase_values,
                ),
                phase="proxy_reduction",
            )
            self.row.update(self.proxy_result.factor_values)
            self.workspace.record_count("proxy_scorer_matrix_build_count")
            self.workspace.record_count(
                "proxy_buy_sell_reduction_pass_count",
                int(self.proxy_result.telemetry["buy_sell_grouped_sum_passes"]),
            )
            self.proxy_bank_telemetry = {
                **dict(self.proxy_result.telemetry),
                **({"feature_scope": self.engine.catalog._document["feature_scope"]} if "feature_scope" in self.engine.catalog._document else {}),
                "scorer_execution_seconds": self.scorer_execution_seconds,
                "response_templates": list(self.workspace.cached_values("response_factor_bank_telemetry_v1")),
                "f40_matching": list(self.workspace.cached_values("f40_matching_telemetry")),
                "bbo_matching": list(self.workspace.cached_values("bbo_matching_telemetry_v2")),
                "order_contexts": dict(self.order_contexts.telemetry),
                "window_states": dict(self.window_states.telemetry),
                "purposes": dict(self.purpose_result.telemetry),
                "structural_parameter_content_sha256": self.engine.structural_parameters["content_sha256"] if self.engine.raw_bank else None,
                "structural_parameters_benchmark_only": self.engine.structural_parameters["benchmark_only"] if self.engine.raw_bank else False,
                "l2_read_count": 1,
                "event_replay_count": 1,
                "lifecycle_build_count": 1,
                "prestate_build_count": 1,
                "pair_build_count": 1,
                "chain_shared_count": 1,
                "impact_build_count": 1,
                "context_schema_hash": _mapping_hash(self.order_contexts.ids),
                "cancel_phase_event_table_build_count": self.workspace.cache_counts[
                    "cancel_phase_event_table_cache_miss"
                ],
                "cancel_phase_bank_build_count": self.workspace.cache_counts[
                    "cancel_phase_bank_cache_miss"
                ],
                "window_state_schema_hash": _mapping_hash(self.window_states.ids),
                "denominator_schema_hash": _mapping_hash(
                    {
                        "aggregation": "count",
                        "denominator": "all_valid_deduplicated_new_orders",
                    }
                ),
            }
            if self.engine.raw_bank:
                self.audit_seconds: dict[str, float] = {}
                def timed_audit(name, function, *args, **kwargs):
                    started = time.perf_counter()
                    try:
                        return function(*args, **kwargs)
                    finally:
                        self.audit_seconds[name] = time.perf_counter() - started
                self.timed_audit = timed_audit
                self.proxy_bank_telemetry["audit_phase_seconds"] = self.audit_seconds
                if self.engine.config.capture_version_comparisons:
                    from .formal_context_version_comparison import build_context_version_evidence
                    from .formal_window_state_comparison import build_state_version_evidence
                    self.proxy_bank_telemetry["context_version_comparison"] = self.timed_audit("context_comparison", build_context_version_evidence,
                        self.order_contexts, self.mechanisms, self.aggregation_context, self.engine.count_proxy_registry.registry_hash)
                    self.proxy_bank_telemetry["window_state_comparison"] = self.timed_audit("window_comparison", build_state_version_evidence,
                        self.artifacts.lifecycle, self.artifacts.event_prestate, self.order_contexts, self.window_states,
                        self.proxy_result.telemetry["window_state_attention"], market_impacts=self.artifacts.market_impacts)
                from .formal_scale_invariants import fast_cancel_scale_invariant
                self.fast_cancel_scale_invariant = fast_cancel_scale_invariant
                self.proxy_bank_telemetry["fast_cancel_scale_invariant"] = self.timed_audit("fast_cancel_scale", self.fast_cancel_scale_invariant,
                    self.fast_cancel_raw_scores, self.proxy_observable, self.aggregation_context)
                self.audit_tables["raw_consensus_orders"] = self.timed_audit("consensus_order_frame", pd.DataFrame, self.proxy_result.order_audit)
                from .formal_f63_scale_audit import build_scale_audit
                self.build_scale_audit = build_scale_audit
                self.f63_specification = next(record for record in self.engine.catalog._document["count_proxy_registry"]["contexts"]
                    if record["id"] == "x06_passive_neartouch")
                self.audit_tables["f63_scale_comparison"], self.proxy_bank_telemetry["f63_scale_comparison"] = self.timed_audit("f63_scale_comparison", self.build_scale_audit,
                    self.order_contexts, self.mechanisms, self.aggregation_context, self.f63_specification,
                    self.common_params.theta_marketability_ticks)
                self.matches = self.workspace.cached_values("f40_matching_edges")
                if len(self.matches) != 1:
                    raise RuntimeError("raw-bank scoring requires one shared F40 matching result")
                self.audit_tables["f40_matching_edges"] = self.matches[0]
                from .formal_response_audit import prepare_response_winner_audit
                self.prepare_response_winner_audit = prepare_response_winner_audit
                self.response_evidence = self.workspace.cached_values("response_template_order_evidence")
                if len(self.response_evidence) != 1:
                    raise RuntimeError("raw-bank scoring requires one shared response winner table")
                self.audit_tables["response_template_winners"], self.response_audit = self.timed_audit("response_winner_audit", self.prepare_response_winner_audit, self.response_evidence[0],
                    self.common_params.theta_wall_seconds, self.common_params.theta_events,
                    date=self.artifacts.date, code=self.artifacts.code)
                if self.response_audit["quantity_gate_unverifiable"]:
                    raise ValueError("response winner is missing the inner quantity-gate evidence")
                self.response_banks = self.workspace.cached_values("response_factor_bank_telemetry_v1")
                if len(self.response_banks) != 1 or any(self.response_audit["nonzero_order_count"].get(factor, 0) != count
                    for factor, count in self.response_banks[0]["nonzero_order_count"].items()):
                    raise ValueError("response winner table does not cover every positive template score")
                self.proxy_bank_telemetry["response_template_winners"] = self.response_audit
            self.phase_seconds["aggregation_total"] += time.perf_counter() - self.proxy_started


    def _assemble_result(self):
        self.formal_columns = tuple(self.source_values) if self.source_projections_only else self.engine.formal_columns
        self.identity = (
            "date",
            "code",
            "engine_schema_version",
            "config_hash",
            "registry_hash",
            "scorer_registry_hash",
        )
        self.diagnostics = tuple(column for column in self.row if column.startswith("diag__"))
        self.output = pd.DataFrame([self.row], columns=[*self.identity, *self.formal_columns, *self.diagnostics])
        self.scorer_phase_seconds = dict(self.workspace.phase_seconds)
        self.cache_counts = dict(self.workspace.cache_counts)
        self.retained_bytes = dict(self.workspace.retained_bytes_by_cache())
        self.pair_reduction_telemetry = (
            dict(self.reduction_sink.result.telemetry_details)
            if self.reduction_sink is not None and self.reduction_sink.result is not None else {}
        )
        self.pair_reduction_counts = (
            {
                **dict(self.reduction_sink.plan.telemetry_counts),
                "pair_reduction_accepted_batch_count": int(
                    self.pair_reduction_telemetry.get("accepted_batch_count", 0)
                ),
                "pair_reduction_accepted_pair_rows": int(
                    self.pair_reduction_telemetry.get("accepted_pair_rows", 0)
                ),
                "pair_reduction_arrow_to_pandas_count": int(
                    self.pair_reduction_telemetry.get("arrow_to_pandas_count", 0)
                ),
                "pair_reduction_pandas_dataframe_build_count": int(
                    self.pair_reduction_telemetry.get(
                        "pandas_dataframe_build_count", 0
                    )
                ),
                "pair_reduction_pandas_dataframe_copy_count": int(
                    self.pair_reduction_telemetry.get(
                        "pandas_dataframe_copy_count", 0
                    )
                ),
                "pair_reduction_pandas_dataframe_copy_estimated_bytes": int(
                    self.pair_reduction_telemetry.get(
                        "pandas_dataframe_copy_estimated_bytes", 0
                    )
                ),
            }
            if self.reduction_sink is not None
            else {
                "pair_reduction_signature_count": 0,
                "pair_reduction_group_count": 0,
                "pair_reduction_burst_count": 0,
                "pair_reduction_transform_count": 0,
                "pair_reduction_accepted_batch_count": 0,
                "pair_reduction_accepted_pair_rows": 0,
                "pair_reduction_arrow_to_pandas_count": 0,
                "pair_reduction_pandas_dataframe_build_count": 0,
                "pair_reduction_pandas_dataframe_copy_count": 0,
                "pair_reduction_pandas_dataframe_copy_estimated_bytes": 0,
            }
        )
        self.historical_observation_primitives = (
            build_hist_observation_primitives(
                self.artifacts.event_prestate,
                self.artifacts.lifecycle,
                self.artifacts.market_impacts,
                window_spec=self.engine.config.window_spec,
                included_kinds=self.observation_kinds,
            )
            if self.engine.config.phase == "train" and self.observation_kinds
            else None
        )
        _emit_formal_progress(
            immediate=False,
            phase="formal_stock_day_complete",
            phase_seconds={
                name: float(value)
                for name, value in self.phase_seconds.items()
            },
            scorer_phase_seconds={
                name: float(value)
                for name, value in self.scorer_phase_seconds.items()
            },
        )
        self.captured_ids = None
        self.captured_scores: Mapping[str, np.ndarray] = MappingProxyType({})
        self.captured_observable: Mapping[str, np.ndarray] = MappingProxyType({})
        self.calibration_primitives: Mapping[str, np.ndarray] = MappingProxyType({})
        if self.engine.config.capture_order_scores:
            if self.capture_order_ids is None:
                raise RuntimeError("order-score capture has no lifecycle order ids")
            self.expected = tuple(self.engine.count_proxy_registry.scorers)
            if set(self.proxy_scores) != set(self.expected) or set(self.proxy_observable) != set(
                self.expected
            ):
                raise ValueError("captured scorer inventory differs from the formal order")
            self.captured_ids = np.asarray(
                self.capture_order_ids, dtype=np.int64
            )
            self.captured_ids.setflags(write=False)
            self.captured_scores = MappingProxyType(
                {
                    name: np.asarray(self.proxy_scores[name], dtype=np.float64)
                    for name in self.expected
                }
            )
            self.captured_observable = MappingProxyType(
                {
                    name: np.asarray(self.proxy_observable[name], dtype=bool)
                    for name in self.expected
                }
            )
            from .formal_real_data_calibration import (
                collect_stock_day_calibration_primitives,
            )
            self.collect_stock_day_calibration_primitives = collect_stock_day_calibration_primitives

            self.primitive_started = time.perf_counter()
            self.found, self.f16_primitives = self.workspace.lookup(
                "calibration_primitive", (self.artifacts.date, self.artifacts.code)
            )
            self.calibration_primitives = self.collect_stock_day_calibration_primitives(
                self.artifacts,
                scorer_scores=self.captured_scores,
                scorer_observable=self.captured_observable,
                include_f16=not self.found,
            )
            if self.found:
                self.calibration_primitives = MappingProxyType(
                    {**dict(self.calibration_primitives), **dict(self.f16_primitives)}
                )
            self.scorer_phase_seconds["calibration_primitives"] = (
                time.perf_counter() - self.primitive_started
            )
        if self.engine.config.replay_options.enabled:
            self.output.attrs["replay_options"] = self.engine.config.replay_options.metadata()
            self.proxy_bank_telemetry["replay_options"] = self.engine.config.replay_options.metadata()
        self.proxy_bank_telemetry["special_positive_gap_edges"] = self.pair_reduction_telemetry.get("special_positive_gap_edges")
        if self.aggressive_censoring is not None:
            self.proxy_bank_telemetry["aggressive_censoring"] = self.aggressive_censoring
        self.workspace.clear()
        return FormalStockDayResult(
            row=self.output,
            replay_metadata=MappingProxyType(self.engine.config.replay_options.metadata()),
            telemetry=tuple(self.telemetry),
            formal_columns=self.formal_columns,
            pair_candidates=self.artifacts.pair_candidates,
            historical_observation_primitives=self.historical_observation_primitives,
            historical_observation_kinds=(
                self.observation_kinds if self.engine.config.phase == "train" else ()
            ),
            phase_seconds=MappingProxyType(dict(self.phase_seconds)),
            scorer_phase_seconds=MappingProxyType(self.scorer_phase_seconds),
            cache_counts=MappingProxyType(self.cache_counts),
            retained_bytes_by_cache=MappingProxyType(self.retained_bytes),
            pair_reduction_counts=MappingProxyType(self.pair_reduction_counts),
            pair_reduction_telemetry=MappingProxyType(self.pair_reduction_telemetry),
            exactness_evidence=self.artifacts.exactness_evidence,
            proxy_bank_telemetry=MappingProxyType(self.proxy_bank_telemetry),
            audit_tables=MappingProxyType(self.audit_tables),
            order_ids=self.captured_ids,
            order_scores=self.captured_scores,
            order_observable=self.captured_observable,
            calibration_primitives=self.calibration_primitives,
            factor_window_id=self.engine.config.window_spec.window_id,
            factor_window_token=self.engine.config.window_spec.output_token,
            factor_window_spec_hash=self.engine.config.window_spec.spec_hash,
        )

    def _aggregate_specification(self):
        self.aggregation_started = time.perf_counter()
        if isinstance(self.raw_output, ScorerOutput):
            self.scores = _validated_scores(self.raw_output.scores)
            self.anchors = _validated_horizon_anchors(self.raw_output.horizon_anchors)
        else:
            self.scores = _validated_scores(self.raw_output)
            self.anchors = None
        if self.engine.config.capture_order_scores:
            if self.capture_order_ids is None:
                raise RuntimeError("order-score capture has no lifecycle order ids")
            self.score_by_order = _aligned_capture_scores(self.scores, self.capture_order_ids)
        else:
            if self.aggregation_context is None:
                raise RuntimeError(
                    "active formal specification missing aggregation context"
                )
            self.score_by_order = self.aggregation_context.aligned_scores(self.scores)
        self.workspace.record_count(
            "aggregation_score_alignment_count"
        )
        self.observable = self._scoring_horizon_mask(self.specification, self.registration,
            self.anchors, self.scorer_key, self.horizon)
        if self.specification.specification_id == "f26_adjacent_v2":
            from .formal_production_audit import aggressive_censoring_counts
            from .formal_scorers import _aggressive_cluster_artifact
            context = self.aggregation_context
            if context is None:
                context = AggregationContext.from_lifecycle(
                    self.artifacts.lifecycle, price_tick_scale=self.engine.config.price_tick_scale)
            with self.workspace.activate():
                cluster = _aggressive_cluster_artifact(
                    self.artifacts, self.params, specification_id=self.specification.specification_id)
            self.aggressive_censoring = {
                **aggressive_censoring_counts(context, cluster.nodes.order_id, self.score_by_order, self.observable),
                "specification_id": self.specification.specification_id,
                "observation": "strict_lt_fixed_3.11_seconds",
                "message_axis": "Q_equity" if self.engine.config.window_spec.market == "XSHG" else "S",
            }
        if self.engine.count_proxy_registry is not None:
            self.alias = self.engine._count_proxy_alias_by_specification.get(
                self.specification.specification_id
            )
            if self.alias is None:
                raise ValueError(
                    "count proxy registry has no alias for active "
                    f"specification {self.specification.specification_id}"
                )
            self.quality_mask = (
                self.capture_quality_mask
                if self.engine.config.capture_order_scores
                else self.aggregation_context.lifecycle_quality_mask
            )
            if self.quality_mask is None:
                raise RuntimeError("count proxy scoring has no lifecycle quality mask")
            self.available = (
                self.quality_mask
                & np.asarray(self.observable, dtype=bool)
                & np.isfinite(self.score_by_order)
            )
            self.proxy_score = np.where(self.available, self.score_by_order, 0.0).astype(
                np.float64,
                copy=False,
            )
            self.proxy_score.setflags(write=False)
            self.proxy_scores[self.alias] = self.proxy_score
            if self.engine.raw_bank and self.alias in ("f04_fastcancel_1s_c", "f04_fastcancel_3s_c"):
                self.fast_cancel_raw_scores[self.alias] = self.score_by_order
            self.proxy_observable_value = np.asarray(self.available, dtype=bool)
            self.proxy_observable_value.setflags(write=False)
            self.proxy_observable[self.alias] = self.proxy_observable_value
            self.telemetry.append(
                FactorTelemetry(
                    specification_id=self.specification.specification_id,
                    base_logic=self.specification.base_logic,
                    status="computed",
                    reason="",
                    horizon_anchor_column=self.registration.horizon_anchor_column,
                    horizon_seconds=self.horizon.horizon_seconds,
                    score_na_count=int(pd.isna(self.score_by_order).sum()),
                    right_censored_count=int(
                        (
                            self.quality_mask
                            & ~np.asarray(self.observable, dtype=bool)
                        ).sum()
                    ),
                )
            )
            self.workspace.record_count("aggregation_aligned_vector_reuse_count")
            self.phase_seconds["aggregation_total"] += (
                time.perf_counter() - self.aggregation_started
            )
            return
        self.aggregation_key = aggregation_cache_key(
            self.score_by_order,
            self.observable,
        )
        self.result = self.workspace.get_or_compute(
            "aggregation",
            self.aggregation_key,
            lambda: self.aggregation_context.reduce_aligned(
                self.score_by_order,
                horizon_observable_mask=self.observable,
                coverage_thresholds=self.engine.config.coverage_thresholds,
            ),
            phase="aggregation",
        )
        self.result_values = self.result.as_dict()
        for self.aggregation, self.column in self.specification.formal_columns.items():
            self.row[self.column] = self.result_values[AGGREGATION_SHARE_FIELDS[self.aggregation]]
        self.row.update(
            {
                diagnostic_column(self.specification.specification_id, name): value
                for name, value in self.result_values.items()
            }
        )
        self.row[diagnostic_column(self.specification.specification_id, "horizon_seconds")] = (
            self.horizon.horizon_seconds
        )

        self.workspace.record_count(
            "aggregation_aligned_vector_reuse_count"
        )
        self.quality = self.aggregation_context.lifecycle_quality_mask
        self.telemetry.append(
            FactorTelemetry(
                specification_id=self.specification.specification_id,
                base_logic=self.specification.base_logic,
                status="computed",
                reason="",
                horizon_anchor_column=self.registration.horizon_anchor_column,
                horizon_seconds=self.horizon.horizon_seconds,
                score_na_count=int(pd.isna(self.score_by_order).sum()),
                right_censored_count=int((self.quality & ~self.observable).sum()),
            )
        )
        self.phase_seconds["aggregation_total"] += (
            time.perf_counter() - self.aggregation_started
        )
        _emit_formal_progress(
            immediate=False,
            phase="formal_aggregation_complete",
            specification_id=self.specification.specification_id,
            base_logic=self.specification.base_logic,
            scorer_total_seconds=float(
                self.phase_seconds["scorer_total"]
            ),
            aggregation_total_seconds=float(
                self.phase_seconds["aggregation_total"]
            ),
        )
