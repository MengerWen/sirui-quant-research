"""Ephemeral stock-day scoring caches and phase telemetry.

The workspace is deliberately process-local and activated only while one
``FormalFactorEngine.run_stock_day`` scorer loop is running.  It never owns or
persists lifecycle artifacts.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields, is_dataclass
import hashlib
import sys
import time
from types import MappingProxyType
from typing import Callable, Iterable, Iterator, Mapping, TypeVar

import numpy as np
import pandas as pd

try:
    import pyarrow as pa
except ImportError:  # pragma: no cover - pyarrow is required by the formal runner
    pa = None  # type: ignore[assignment]


T = TypeVar("T")
_ACTIVE_WORKSPACE: ContextVar["ScoringWorkspace | None"] = ContextVar(
    "formal_scoring_workspace",
    default=None,
)


def score_parameters_signature(params: object) -> tuple[tuple[str, object], ...]:
    """Return every frozen ScoreParameters field in declaration order."""

    if not is_dataclass(params):
        raise TypeError("score parameters must be a dataclass instance")
    return tuple((item.name, getattr(params, item.name)) for item in fields(params))


def pair_score_key(
    params: object,
    *,
    quantity_component: str,
    include_price: bool,
) -> tuple[object, ...]:
    from .formal_pairing import resolve_pair_quantity_contract, SPECIAL_LANE_SIMILARITY_CONTRACT
    quantity_component, gate = resolve_pair_quantity_contract(params, quantity_component)
    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    scope = () if visibility is None else (visibility.cache_group,)
    return (*scope,
        str(getattr(params, "sequence")),
        float(getattr(params, "theta_wall_seconds")),
        float(getattr(params, "theta_events")),
        float(getattr(params, "theta_qty")),
        float(
            getattr(
                params,
                "theta_price_ticks",
                getattr(params, "theta_price"),
            )
        ),
        float(getattr(params, "p")),
        float(getattr(params, "w_t")),
        float(getattr(params, "w_q")),
        float(getattr(params, "w_p")),
        str(quantity_component),
        bool(include_price),
        gate,
        getattr(params, "theta_marketability_ticks", None),
        SPECIAL_LANE_SIMILARITY_CONTRACT,
        *(("display_only",) if getattr(params, 'display_only', False) else ()),
    )


def matching_cache_key(
    pair_key: tuple[object, ...],
    *,
    matching: str,
    transform_identity: object,
) -> tuple[object, ...]:
    return (pair_key, str(matching), transform_identity)


def chain_cache_key(
    matching_key: tuple[object, ...],
    *,
    chain_variant: str,
    chain_parameter_signature: object,
) -> tuple[object, ...]:
    if chain_variant not in {"standard", "evidence_window"}:
        raise ValueError(f"unsupported chain variant: {chain_variant!r}")
    return (
        matching_key,
        chain_variant,
        chain_parameter_signature,
    )


def cluster_cache_key(params: object, *, specification_id: str) -> tuple[object, ...]:
    from .formal_chains import aggressive_cluster_schema
    return (
        aggressive_cluster_schema(specification_id),
        float(getattr(params, "theta_wall_seconds")),
        float(getattr(params, "theta_events")),
        float(getattr(params, "theta_qty")),
        float(getattr(params, "p")),
        float(getattr(params, "c_depth_consumption")),
        float(getattr(params, "c_state_response_ratio")),
    )


def scorer_output_cache_key(
    *,
    base_logic: str,
    params: object,
    scorer_variant: object,
) -> tuple[object, ...]:
    return (
        str(base_logic),
        score_parameters_signature(params),
        scorer_variant,
    )


def aggregation_cache_key(
    scores: pd.Series | np.ndarray,
    horizon_observable: np.ndarray,
) -> tuple[str, str]:
    if isinstance(scores, pd.Series):
        numeric = pd.to_numeric(scores, errors="coerce").astype("float64")
        index = np.asarray(
            [int(value) for value in numeric.index],
            dtype="<i8",
        )
        values = numeric.to_numpy(dtype="<f8", copy=True)
    else:
        index = np.empty(0, dtype="<i8")
        values = np.asarray(scores, dtype="<f8").copy()
    # Canonicalize every missing score to one stable IEEE NaN payload.
    values[np.isnan(values)] = np.nan
    observable = np.asarray(horizon_observable, dtype=np.uint8)
    return (
        hashlib.sha256(index.tobytes() + values.tobytes()).hexdigest(),
        hashlib.sha256(observable.tobytes()).hexdigest(),
    )


def transform_cache_identity(
    transform: Callable[[pd.DataFrame], pd.DataFrame] | None,
    params: object,
) -> tuple[object, ...]:
    if transform is None:
        return ("identity",)
    return (
        f"{transform.__module__}.{transform.__qualname__}",
        score_parameters_signature(params),
    )


@dataclass(frozen=True)
class ScorerOutputCachePlan:
    """Cache only scorer keys that can actually be reused this stock-day."""

    key_counts: Mapping[object, int]

    @classmethod
    def from_keys(
        cls,
        keys: Iterable[object],
    ) -> "ScorerOutputCachePlan":
        counts = Counter(keys)
        return cls(key_counts=MappingProxyType(dict(counts)))

    def should_cache(self, key: object) -> bool:
        return self.key_counts.get(key, 0) > 1

    @property
    def eligible_key_count(self) -> int:
        return sum(count > 1 for count in self.key_counts.values())

    @property
    def eligible_request_count(self) -> int:
        return sum(
            count for count in self.key_counts.values() if count > 1
        )

    @property
    def bypass_request_count(self) -> int:
        return sum(
            count for count in self.key_counts.values() if count == 1
        )


class ScoringWorkspace:
    """Per-stock cache container with observable hit/miss and phase totals."""

    def __init__(self) -> None:
        self._caches: dict[str, dict[object, object]] = defaultdict(dict)
        self._counts: Counter[str] = Counter()
        self._phase_seconds: Counter[str] = Counter()

    @contextmanager
    def activate(self) -> Iterator["ScoringWorkspace"]:
        token = _ACTIVE_WORKSPACE.set(self)
        try:
            yield self
        finally:
            _ACTIVE_WORKSPACE.reset(token)

    def lookup(self, namespace: str, key: object) -> tuple[bool, object | None]:
        cache = self._caches[namespace]
        if key in cache:
            self._counts[f"{namespace}_cache_hit"] += 1
            return True, cache[key]
        self._counts[f"{namespace}_cache_miss"] += 1
        return False, None

    def store(self, namespace: str, key: object, value: T) -> T:
        self._caches[namespace][key] = value
        return value

    def cached_values(self, namespace: str) -> tuple[object, ...]:
        """Expose completed shared results without computing or copying them."""
        return tuple(self._caches.get(namespace, {}).values())

    def plan_scorer_output_cache(
        self,
        keys: Iterable[object],
    ) -> ScorerOutputCachePlan:
        plan = ScorerOutputCachePlan.from_keys(keys)
        self._counts["scorer_output_cache_eligible_key_count"] = (
            plan.eligible_key_count
        )
        self._counts["scorer_output_cache_eligible_request_count"] = (
            plan.eligible_request_count
        )
        self._counts["scorer_output_cache_bypass_request_count"] = (
            plan.bypass_request_count
        )
        return plan

    def scorer_output(
        self,
        plan: ScorerOutputCachePlan,
        key: object,
        compute: Callable[[], T],
    ) -> T:
        """Compute unique outputs directly; clone only reusable outputs."""

        if not plan.should_cache(key):
            return compute()
        found, cached = self.lookup("scorer_output", key)
        if found:
            self._counts["scorer_output_cache_reused_count"] += 1
            self._counts["scorer_output_clone_count"] += 1
            return clone_scorer_output(cached)  # type: ignore[return-value]
        value = compute()
        self.store(
            "scorer_output",
            key,
            clone_scorer_output(value),
        )
        self._counts["scorer_output_clone_count"] += 1
        return value

    def record_count(self, name: str, value: int = 1) -> None:
        amount = int(value)
        if amount < 0:
            raise ValueError("count increments must be non-negative")
        self._counts[str(name)] += amount

    def get_or_compute(
        self,
        namespace: str,
        key: object,
        compute: Callable[[], T],
        *,
        phase: str | None = None,
    ) -> T:
        found, cached = self.lookup(namespace, key)
        if found:
            return cached  # type: ignore[return-value]
        started = time.perf_counter()
        value = compute()
        if phase is not None:
            self.add_phase(phase, time.perf_counter() - started)
        return self.store(namespace, key, value)

    def add_phase(self, phase: str, seconds: float) -> None:
        value = float(seconds)
        if value < 0.0 or not np.isfinite(value):
            raise ValueError("phase seconds must be finite and non-negative")
        self._phase_seconds[str(phase)] += value

    @contextmanager
    def measure(self, phase: str) -> Iterator[None]:
        started = time.perf_counter()
        try:
            yield
        finally:
            self.add_phase(phase, time.perf_counter() - started)

    @property
    def cache_counts(self) -> Mapping[str, int]:
        expected = (
            "pair_score",
            "matching",
            "chain",
            "cluster",
            "order_projection",
            "response_edge_batch",
            "response_primitive",
            "scorer_output",
            "horizon_mask",
            "aggregation",
            "order_context_matrix",
            "window_state_vector",
            "purpose_factor_bank",
            "formal_proxy_bank",
            "cancel_phase_event_table",
            "cancel_phase_bank",
        )
        result = {
            f"{namespace}_cache_{outcome}": int(
                self._counts[f"{namespace}_cache_{outcome}"]
            )
            for namespace in expected
            for outcome in ("hit", "miss")
        }
        metrics = (
            "aggregation_position_map_build_count",
            "aggregation_score_alignment_count",
            "aggregation_aligned_vector_reuse_count",
            "proxy_scorer_matrix_build_count",
            "proxy_buy_sell_reduction_pass_count",
            "scorer_output_cache_eligible_key_count",
            "scorer_output_cache_eligible_request_count",
            "scorer_output_cache_bypass_request_count",
            "scorer_output_cache_reused_count",
            "scorer_output_clone_count",
        )
        result.update(
            {
                name: int(self._counts[name])
                for name in metrics
            }
        )
        return result

    @property
    def phase_seconds(self) -> Mapping[str, float]:
        expected = [
            "pair_batch_read",
            "pair_column_derive",
            "pair_score",
            "local_best",
            "chain",
            "cluster",
            "response",
            "response_query",
            "response_template_event_table",
            "response_template_action_table",
            "response_template_bank",
            "other_scorer",
            "aggregation",
        ]
        expected.extend(
            phase
            for phase in (
                "proxy_context",
                "proxy_purpose",
                "proxy_reduction",
            )
            if phase in self._phase_seconds
        )
        return {
            phase: float(self._phase_seconds[phase])
            for phase in expected
        }

    def retained_bytes_by_cache(self) -> Mapping[str, int]:
        """Estimate retained payload bytes without copying cached values.

        The estimate deliberately uses pandas/Arrow metadata rather than a
        process RSS sample.  It is intended for bounded-memory assertions and
        operational diagnostics, not as an allocator-precise measurement.
        """

        expected = (
            "pair_score",
            "matching",
            "chain",
            "cluster",
            "order_projection",
            "response_edge_batch",
            "response_primitive",
            "scorer_output",
            "horizon_mask",
            "aggregation",
            "order_context_matrix",
            "window_state_vector",
            "purpose_factor_bank",
            "formal_proxy_bank",
        )
        return {
            namespace: sum(
                _retained_payload_bytes(value)
                for value in self._caches.get(namespace, {}).values()
            )
            for namespace in expected
        }

    def clear(self) -> None:
        self._caches.clear()


def current_scoring_workspace() -> ScoringWorkspace | None:
    return _ACTIVE_WORKSPACE.get()


def _retained_payload_bytes(value: object, seen: set[int] | None = None) -> int:
    """Return a bounded-cost, non-copying estimate for cache payloads.

    Large Python containers are measured shallowly. Walking every scalar in
    order-index dictionaries made end-of-stock telemetry proportional to the
    full evidence graph even though scalar leaves contribute no payload bytes
    under this estimator.
    """

    if seen is None:
        seen = set()
    identity = id(value)
    if identity in seen:
        return 0
    seen.add(identity)
    if isinstance(value, pd.DataFrame):
        return int(value.memory_usage(index=True, deep=True).sum())
    if isinstance(value, pd.Series):
        return int(value.memory_usage(index=True, deep=True))
    if pa is not None and isinstance(value, (pa.Table, pa.RecordBatch)):
        return int(value.nbytes)
    if isinstance(value, np.ndarray):
        return int(value.nbytes)
    if isinstance(value, Mapping):
        shallow = int(sys.getsizeof(value))
        if len(value) > 64:
            return shallow
        return shallow + sum(
            _retained_payload_bytes(item, seen) for item in value.values()
        )
    if isinstance(value, (tuple, list, set, frozenset)):
        shallow = int(sys.getsizeof(value))
        if len(value) > 64:
            return shallow
        return shallow + sum(
            _retained_payload_bytes(item, seen) for item in value
        )
    # Cached dataclass-like artifacts commonly contain pandas members.  Avoid
    # walking arbitrary objects with descriptors; only inspect a plain dict.
    attributes = getattr(value, "__dict__", None)
    if isinstance(attributes, dict):
        return sum(
            _retained_payload_bytes(item, seen) for item in attributes.values()
        )
    return 0


def clone_scorer_output(value: object) -> object:
    """Copy only the narrow scorer vectors exposed to engine callers."""

    if isinstance(value, pd.Series):
        return value.copy(deep=True)
    scores = getattr(value, "scores", None)
    if not isinstance(scores, pd.Series):
        return value
    anchors = getattr(value, "horizon_anchors", None)
    return type(value)(
        scores=scores.copy(deep=True),
        horizon_anchors=(
            anchors.copy(deep=True)
            if isinstance(anchors, pd.Series)
            else None
        ),
    )
