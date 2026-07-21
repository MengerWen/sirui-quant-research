"""Exact bounded reducers fused into the accepted pair-candidate stream."""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass, replace
import hashlib
import math
import sys
from types import MappingProxyType
from typing import Callable, Iterable, Mapping

import pandas as pd
import pyarrow as pa

from .formal_pairing import (
    PAIR_CANDIDATE_BASE_COLUMNS,
    PAIR_CANDIDATE_DERIVED_COLUMNS,
    PAIR_CANDIDATE_FINGERPRINT_VERSION_V2,
    PairCandidateBuildStats,
    derive_pair_candidate_columns,
    filter_candidate_sequence,
    reduce_local_best,
    score_candidate_components,
    update_pair_candidate_v2_fingerprint_digest,
)


GROUP_PAIR_LOGICS = frozenset(
    {"split_reallocation", "merge_reallocation", "fill_then_reallocate"}
)
BURST_PAIR_LOGICS = frozenset({"cancel_repost_burst"})
TRANSFORM_PAIR_LOGICS = frozenset(
    {
        "urgent_repost",
        "same_level_refresh",
        "price_saving_repost",
        "aggressive_repost",
        "queue_improving_repost",
        "cancel_to_marketable",
        "queue_dilution_response",
        "best_quote_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
        "unexpected_response",
    }
)


@dataclass(frozen=True, order=True)
class PairScoreSignature:
    sequence: str
    theta_wall_seconds: float
    theta_events: float
    theta_qty: float
    theta_price: float
    p: float
    w_t: float
    w_q: float
    w_p: float
    quantity_component: str = "cancelled"
    include_price: bool = True

    @classmethod
    def from_parameters(
        cls,
        params: object,
        *,
        quantity_component: str = "cancelled",
        include_price: bool = True,
    ) -> "PairScoreSignature":
        return cls(
            sequence=str(getattr(params, "sequence")),
            theta_wall_seconds=float(getattr(params, "theta_wall_seconds")),
            theta_events=float(getattr(params, "theta_events")),
            theta_qty=float(getattr(params, "theta_qty")),
            theta_price=float(getattr(params, "theta_price")),
            p=float(getattr(params, "p")),
            w_t=float(getattr(params, "w_t")),
            w_q=float(getattr(params, "w_q")),
            w_p=float(getattr(params, "w_p")),
            quantity_component=str(quantity_component),
            include_price=bool(include_price),
        )

    @property
    def cache_key(self) -> tuple[object, ...]:
        return (
            self.sequence,
            self.theta_wall_seconds,
            self.theta_events,
            self.theta_qty,
            self.theta_price,
            self.p,
            self.w_t,
            self.w_q,
            self.w_p,
            self.quantity_component,
            self.include_price,
        )


@dataclass(frozen=True, order=True)
class GroupReductionSpec:
    signature: PairScoreSignature
    group_max_orders: int


@dataclass(frozen=True, order=True)
class BurstReductionSpec:
    signature: PairScoreSignature
    c_group: float


@dataclass(frozen=True, order=True)
class TransformReductionSpec:
    identity: tuple[object, ...]
    base_logic: str
    signature: PairScoreSignature
    params: object = field(compare=False, hash=False, repr=False)


def pair_transform_identity(
    base_logic: str, params: object
) -> tuple[object, ...]:
    if not is_dataclass(params):
        raise TypeError("pair transform parameters must be a dataclass")
    return (
        str(base_logic),
        tuple((item.name, getattr(params, item.name)) for item in fields(params)),
    )


@dataclass(frozen=True)
class PairReductionPlan:
    signatures: tuple[PairScoreSignature, ...]
    group_specs: tuple[GroupReductionSpec, ...] = ()
    burst_specs: tuple[BurstReductionSpec, ...] = ()
    transform_specs: tuple[TransformReductionSpec, ...] = ()

    @classmethod
    def from_parameter_specs(
        cls, values: Iterable[tuple[str, object]]
    ) -> "PairReductionPlan":
        signatures: set[PairScoreSignature] = set()
        groups: set[GroupReductionSpec] = set()
        bursts: set[BurstReductionSpec] = set()
        transforms: set[TransformReductionSpec] = set()
        for base_logic, params in values:
            if str(getattr(params, "matching", "match_na")) == "match_na":
                continue
            transform_logic = base_logic in TRANSFORM_PAIR_LOGICS
            common = PairScoreSignature.from_parameters(
                params,
                include_price=(base_logic == "urgent_repost" or not transform_logic),
            )
            signatures.add(common)
            if transform_logic:
                transforms.add(
                    TransformReductionSpec(
                        identity=pair_transform_identity(base_logic, params),
                        base_logic=base_logic,
                        signature=common,
                        params=params,
                    )
                )
            if base_logic == "residual_size_repost":
                signatures.add(
                    PairScoreSignature.from_parameters(
                        params, quantity_component="residual"
                    )
                )
            if base_logic in GROUP_PAIR_LOGICS:
                groups.add(
                    GroupReductionSpec(
                        signature=common,
                        group_max_orders=int(getattr(params, "group_max_orders")),
                    )
                )
            if base_logic in BURST_PAIR_LOGICS:
                bursts.add(
                    BurstReductionSpec(
                        signature=common,
                        c_group=float(getattr(params, "c_group")),
                    )
                )
        return cls(
            signatures=tuple(sorted(signatures)),
            group_specs=tuple(sorted(groups)),
            burst_specs=tuple(sorted(bursts)),
            transform_specs=tuple(sorted(transforms)),
        )

    @property
    def telemetry_counts(self) -> Mapping[str, int]:
        return MappingProxyType(
            {
                "pair_reduction_signature_count": len(self.signatures),
                "pair_reduction_group_count": len(self.group_specs),
                "pair_reduction_burst_count": len(self.burst_specs),
                "pair_reduction_transform_count": len(self.transform_specs),
            }
        )


@dataclass(frozen=True)
class PairReductionResult:
    local_best: Mapping[PairScoreSignature, pd.DataFrame]
    split_groups: Mapping[GroupReductionSpec, Mapping[tuple[int, ...], pd.DataFrame]]
    merge_groups: Mapping[GroupReductionSpec, Mapping[tuple[int, ...], pd.DataFrame]]
    burst_evidence: Mapping[
        BurstReductionSpec,
        tuple[tuple[tuple[int, ...], float, pd.Timestamp, str], ...],
    ]
    transformed_local_best: Mapping[tuple[object, ...], pd.DataFrame]
    transform_errors: Mapping[tuple[object, ...], Exception]
    telemetry_counts: Mapping[str, int]
    stream_fingerprint: str | None = None
    output_fingerprint: str | None = None

    def retained_bytes(self) -> int:
        frames = list(self.local_best.values())
        frames.extend(self.transformed_local_best.values())
        for groups in (*self.split_groups.values(), *self.merge_groups.values()):
            frames.extend(groups.values())
        return sum(
            int(frame.memory_usage(index=True, deep=True).sum()) for frame in frames
        ) + _deep_container_bytes(self.burst_evidence)


def _deep_container_bytes(value: object) -> int:
    if isinstance(value, Mapping):
        return sys.getsizeof(value) + sum(
            _deep_container_bytes(key) + _deep_container_bytes(item)
            for key, item in value.items()
        )
    if isinstance(value, (tuple, list, set, frozenset)):
        return sys.getsizeof(value) + sum(_deep_container_bytes(item) for item in value)
    return sys.getsizeof(value)


def pair_reduction_output_fingerprint(result: PairReductionResult) -> str:
    """Hash every retained reducer output in deterministic key/row order."""

    digest = hashlib.sha256()

    def update_frame(label: object, frame: pd.DataFrame) -> None:
        digest.update(repr(label).encode("utf-8"))
        digest.update("\0".join(map(str, frame.columns)).encode("utf-8"))
        digest.update(
            pd.util.hash_pandas_object(frame, index=False)
            .to_numpy(dtype="<u8")
            .tobytes()
        )

    for signature, frame in sorted(result.local_best.items(), key=lambda value: value[0]):
        update_frame(("local", signature), frame)
    for kind, values in (
        ("split", result.split_groups),
        ("merge", result.merge_groups),
    ):
        for spec, groups in sorted(values.items(), key=lambda value: value[0]):
            for key, frame in sorted(groups.items()):
                update_frame((kind, spec, key), frame)
    for spec, evidence in sorted(result.burst_evidence.items(), key=lambda value: value[0]):
        digest.update(repr(("burst", spec, evidence)).encode("utf-8"))
    for identity, frame in sorted(
        result.transformed_local_best.items(), key=lambda value: repr(value[0])
    ):
        update_frame(("transform", identity), frame)
    for identity, error in sorted(
        result.transform_errors.items(), key=lambda value: repr(value[0])
    ):
        digest.update(
            repr(("error", identity, type(error).__name__, str(error))).encode("utf-8")
        )
    return f"pair_reduction_output_v1:{digest.hexdigest()}"


class LocalBestPairReducer:
    def __init__(self, signature: PairScoreSignature) -> None:
        self.signature = signature
        self._current: pd.DataFrame | None = None
        self.result: pd.DataFrame | None = None

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        del schema, metadata

    def consume(self, batch: pa.RecordBatch) -> None:
        self.consume_scored(_score_record_batch(batch, self.signature))

    def consume_scored(self, frame: pd.DataFrame) -> None:
        self._current = reduce_local_best(self._current, frame)

    def finish(self, *, stats: PairCandidateBuildStats, summary=None) -> object:
        del stats, summary
        self.result = (
            self._current.reset_index(drop=True)
            if self._current is not None
            else pd.DataFrame()
        )
        return self.result

    def abort(self, exc: BaseException) -> None:
        del exc
        self._current = None
        self.result = None

    def retained_bytes(self) -> int:
        return (
            0
            if self._current is None
            else int(self._current.memory_usage(index=True, deep=True).sum())
        )


class _BoundedGroupReducer:
    def __init__(self, maximum: int) -> None:
        self.maximum = int(maximum)
        self.split: dict[tuple[int, ...], pd.DataFrame] = {}
        self.merge: dict[tuple[int, ...], pd.DataFrame] = {}

    def consume(self, frame: pd.DataFrame) -> None:
        self._update(
            self.split,
            frame,
            group_columns=("cancel_order_id", "cancel_seq"),
            sort_columns=(
                "abs_delta_t_seconds",
                "abs_delta_event_count",
                "replacement_submit_seq",
            ),
            deduplicate_columns=("replacement_order_id",),
        )
        self._update(
            self.merge,
            frame,
            group_columns=("replacement_order_id",),
            sort_columns=(
                "abs_delta_t_seconds",
                "abs_delta_event_count",
                "cancel_seq",
            ),
            deduplicate_columns=("cancel_order_id", "cancel_seq"),
        )

    def _update(
        self,
        target: dict[tuple[int, ...], pd.DataFrame],
        frame: pd.DataFrame,
        *,
        group_columns: tuple[str, ...],
        sort_columns: tuple[str, ...],
        deduplicate_columns: tuple[str, ...],
    ) -> None:
        if frame.empty:
            return
        for raw_key, members in frame.groupby(list(group_columns), sort=False):
            values = raw_key if isinstance(raw_key, tuple) else (raw_key,)
            key = tuple(int(value) for value in values)
            current = target.get(key)
            combined = (
                members.copy()
                if current is None
                else pd.concat([current, members], ignore_index=True)
            )
            target[key] = (
                combined.sort_values(list(sort_columns), kind="mergesort")
                .drop_duplicates(list(deduplicate_columns), keep="first")
                .head(self.maximum)
                .reset_index(drop=True)
            )


def _new_component_state(first_seen: int) -> dict[str, object]:
    return {
        "first_seen": first_seen,
        "time_count": 0,
        "time_log_sum": 0.0,
        "time_zero": False,
        "time_invalid": False,
        "price_count": 0,
        "price_log_sum": 0.0,
        "price_zero": False,
        "price_invalid": False,
        "cancels": {},
        "replacements": {},
    }


class _BurstReducer:
    def __init__(self, spec: BurstReductionSpec) -> None:
        self.spec = spec
        self.parent: dict[tuple[object, ...], tuple[object, ...]] = {}
        self.states: dict[tuple[object, ...], dict[str, object]] = {}
        self.edge_number = 0

    def _find(self, node: tuple[object, ...]) -> tuple[object, ...]:
        if node not in self.parent:
            self.parent[node] = node
            self.states[node] = _new_component_state(self.edge_number)
        while self.parent[node] != node:
            self.parent[node] = self.parent[self.parent[node]]
            node = self.parent[node]
        return node

    def _union(
        self, left: tuple[object, ...], right: tuple[object, ...]
    ) -> tuple[object, ...]:
        roots = self._find(left), self._find(right)
        if roots[0] == roots[1]:
            return roots[0]
        keep, drop = min(roots), max(roots)
        self.parent[drop] = keep
        target, source = self.states[keep], self.states.pop(drop)
        target["first_seen"] = min(
            int(target["first_seen"]), int(source["first_seen"])
        )
        for prefix in ("time", "price"):
            target[f"{prefix}_count"] = int(target[f"{prefix}_count"]) + int(
                source[f"{prefix}_count"]
            )
            target[f"{prefix}_log_sum"] = float(
                target[f"{prefix}_log_sum"]
            ) + float(source[f"{prefix}_log_sum"])
            target[f"{prefix}_zero"] = bool(target[f"{prefix}_zero"]) or bool(
                source[f"{prefix}_zero"]
            )
            target[f"{prefix}_invalid"] = bool(
                target[f"{prefix}_invalid"]
            ) or bool(source[f"{prefix}_invalid"])
        for name in ("cancels", "replacements"):
            left_values = target[name]
            right_values = source[name]
            assert isinstance(left_values, dict) and isinstance(right_values, dict)
            for key, value in right_values.items():
                left_values.setdefault(key, value)
        return keep

    def consume(self, frame: pd.DataFrame) -> None:
        close = frame.loc[
            pd.to_numeric(frame["abs_delta_t_seconds"], errors="coerce").le(
                self.spec.signature.theta_wall_seconds * self.spec.c_group
            )
            & pd.to_numeric(
                frame["abs_delta_event_count"], errors="coerce"
            ).le(self.spec.signature.theta_events * self.spec.c_group)
        ]
        for row in close.itertuples(index=False):
            cancel_key = ("c", int(row.cancel_order_id), int(row.cancel_seq))
            replacement_key = ("r", int(row.replacement_order_id))
            root = self._union(cancel_key, replacement_key)
            state = self.states[root]
            _update_geometric(state, "time", row.time_similarity)
            _update_geometric(state, "price", row.price_similarity)
            cancels, replacements = state["cancels"], state["replacements"]
            assert isinstance(cancels, dict) and isinstance(replacements, dict)
            cancels.setdefault(
                (int(row.cancel_order_id), int(row.cancel_seq)),
                (
                    self.edge_number,
                    int(row.cancel_order_id),
                    float(row.cancel_event_qty),
                    pd.Timestamp(row.cancel_ts),
                ),
            )
            replacements.setdefault(
                int(row.replacement_order_id),
                (
                    self.edge_number,
                    float(row.replacement_submit_qty),
                ),
            )
            self.edge_number += 1

    def finish(
        self,
    ) -> tuple[tuple[tuple[int, ...], float, pd.Timestamp, str], ...]:
        evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
        states = sorted(self.states.values(), key=lambda value: int(value["first_seen"]))
        for number, state in enumerate(states, start=1):
            cancels, replacements = state["cancels"], state["replacements"]
            assert isinstance(cancels, dict) and isinstance(replacements, dict)
            if len(cancels) < 2 or len(replacements) < 2:
                continue
            cancel_values = sorted(cancels.values(), key=lambda value: value[0])
            replacement_values = sorted(
                replacements.items(), key=lambda value: value[1][0]
            )
            total_cancel = sum(float(value[2]) for value in cancel_values)
            total_new = sum(float(value[1][1]) for value in replacement_values)
            quantity = math.exp(
                -abs(math.log((total_new + 1e-12) / (total_cancel + 1e-12)))
                / self.spec.signature.theta_qty
            )
            score = _geometric_mean(
                (
                    _finish_geometric(state, "time"),
                    quantity,
                    _finish_geometric(state, "price"),
                )
            )
            order_ids = (
                *(int(value[1]) for value in cancel_values),
                *(int(value[0]) for value in replacement_values),
            )
            evidence.append(
                (
                    tuple(dict.fromkeys(order_ids)),
                    score,
                    max(pd.Timestamp(value[3]) for value in cancel_values),
                    f"burst_component:{number}",
                )
            )
        return tuple(evidence)


class PairReducerSink:
    """Score each unique signature once and feed all exact bounded reducers."""

    def __init__(self, plan: PairReductionPlan, *, audit_stream: bool = False) -> None:
        self.plan = plan
        self.locals = {
            signature: LocalBestPairReducer(signature)
            for signature in plan.signatures
        }
        self.groups = {
            spec: _BoundedGroupReducer(spec.group_max_orders)
            for spec in plan.group_specs
        }
        self.bursts = {
            spec: _BurstReducer(spec) for spec in plan.burst_specs
        }
        self.transform_reducers = {
            spec: LocalBestPairReducer(spec.signature)
            for spec in plan.transform_specs
        }
        self._transforms: dict[
            TransformReductionSpec, Callable[[pd.DataFrame], pd.DataFrame]
        ] = {}
        self._transform_errors: dict[TransformReductionSpec, Exception] = {}
        self.result: PairReductionResult | None = None
        self._audit_stream = bool(audit_stream)
        self._stream_digest: object | None = None
        self._stream_metadata: dict[str, str] = {}

    def bind_context(self, artifacts: object) -> None:
        from .formal_scorers import build_pair_stream_transform

        self._transforms = {
            spec: build_pair_stream_transform(
                artifacts,
                spec.params,
                base_logic=spec.base_logic,
            )
            for spec in self.plan.transform_specs
        }

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        if self._audit_stream:
            self._stream_metadata = {
                "schema_version": str(metadata["schema_version"]),
                "date": str(metadata["date"]),
                "code": str(metadata["code"]),
            }
            self._stream_digest = hashlib.sha256()
            self._stream_digest.update(
                f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}\0".encode("utf-8")
            )
        for reducer in self.locals.values():
            reducer.begin(schema=schema, metadata=metadata)

    def consume(self, batch: pa.RecordBatch) -> None:
        if self.plan.transform_specs and len(self._transforms) != len(
            self.plan.transform_specs
        ):
            raise RuntimeError("pair transform reducers have no bound artifact context")
        if self._stream_digest is not None:
            update_pair_candidate_v2_fingerprint_digest(
                self._stream_digest,
                batch,
                metadata=self._stream_metadata,
            )
        scored_by_signature = {
            signature: _score_record_batch(batch, signature)
            for signature in self.plan.signatures
        }
        for signature, frame in scored_by_signature.items():
            self.locals[signature].consume_scored(frame)
        for spec, reducer in self.groups.items():
            reducer.consume(scored_by_signature[spec.signature])
        for spec, reducer in self.bursts.items():
            reducer.consume(scored_by_signature[spec.signature])
        for spec, reducer in self.transform_reducers.items():
            if spec in self._transform_errors:
                continue
            transform = self._transforms[spec]
            try:
                transformed = transform(scored_by_signature[spec.signature].copy())
                reducer.consume_scored(transformed)
            except Exception as exc:
                # A factor-specific blocked condition must not abort production
                # for unrelated signatures.  The scorer re-raises it later.
                self._transform_errors[spec] = exc

    def finish(self, *, stats: PairCandidateBuildStats, summary=None) -> object:
        stream_fingerprint = None
        if self._stream_digest is not None:
            stream_fingerprint = (
                f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}:"
                f"{self._stream_digest.hexdigest()}"
            )
            expected = getattr(summary, "logical_fingerprint", None)
            if expected is not None and stream_fingerprint != expected:
                raise ValueError("pair reducer stream fingerprint mismatch")
        local = {
            signature: reducer.finish(stats=stats)
            for signature, reducer in self.locals.items()
        }
        self.result = PairReductionResult(
            local_best=MappingProxyType(local),
            split_groups=MappingProxyType(
                {
                    spec: MappingProxyType(reducer.split)
                    for spec, reducer in self.groups.items()
                }
            ),
            merge_groups=MappingProxyType(
                {
                    spec: MappingProxyType(reducer.merge)
                    for spec, reducer in self.groups.items()
                }
            ),
            burst_evidence=MappingProxyType(
                {spec: reducer.finish() for spec, reducer in self.bursts.items()}
            ),
            transformed_local_best=MappingProxyType(
                {
                    spec.identity: reducer.finish(stats=stats)
                    for spec, reducer in self.transform_reducers.items()
                }
            ),
            transform_errors=MappingProxyType(
                {spec.identity: exc for spec, exc in self._transform_errors.items()}
            ),
            telemetry_counts=self.plan.telemetry_counts,
            stream_fingerprint=stream_fingerprint,
        )
        self.result = replace(
            self.result,
            output_fingerprint=pair_reduction_output_fingerprint(self.result),
        )
        return self.result

    def abort(self, exc: BaseException) -> None:
        for reducer in self.locals.values():
            reducer.abort(exc)
        for reducer in self.transform_reducers.values():
            reducer.abort(exc)
        self._transform_errors.clear()
        self.result = None
        self._stream_digest = None
        self._stream_metadata.clear()

    def retained_bytes(self) -> int:
        result = sum(
            reducer.retained_bytes()
            for reducer in (
                *self.locals.values(),
                *self.transform_reducers.values(),
            )
        ) + sum(
            int(frame.memory_usage(index=True, deep=True).sum())
            for reducer in self.groups.values()
            for groups in (reducer.split, reducer.merge)
            for frame in groups.values()
        )
        result += sum(
            _deep_container_bytes(reducer.parent)
            + _deep_container_bytes(reducer.states)
            for reducer in self.bursts.values()
        )
        return int(result)


def _score_record_batch(
    batch: pa.RecordBatch, signature: PairScoreSignature
) -> pd.DataFrame:
    frame = pa.Table.from_batches([batch]).to_pandas()
    quantity_column = (
        "abs_log_qty_ratio_cancelled"
        if signature.quantity_component == "cancelled"
        else "abs_log_qty_ratio_residual"
    )
    requested_derived = [
        "abs_delta_t_seconds",
        "abs_delta_event_count",
        quantity_column,
    ]
    if signature.include_price:
        requested_derived.append("price_distance_spread_units")
    derived = derive_pair_candidate_columns(
        batch, columns=requested_derived
    )
    for name, values in derived.items():
        frame[name] = values
    filtered = filter_candidate_sequence(frame, signature.sequence)
    return score_candidate_components(
        filtered,
        theta_wall_seconds=signature.theta_wall_seconds,
        theta_events=signature.theta_events,
        theta_qty=signature.theta_qty,
        theta_price=signature.theta_price,
        p=signature.p,
        w_t=signature.w_t,
        w_q=signature.w_q,
        w_p=signature.w_p,
        quantity_component=signature.quantity_component,
        include_price=signature.include_price,
    )


def _update_geometric(state: dict[str, object], prefix: str, value: object) -> None:
    number = float(value)
    state[f"{prefix}_count"] = int(state[f"{prefix}_count"]) + 1
    if not math.isfinite(number) or number < 0:
        state[f"{prefix}_invalid"] = True
    elif number == 0:
        state[f"{prefix}_zero"] = True
    else:
        state[f"{prefix}_log_sum"] = float(state[f"{prefix}_log_sum"]) + math.log(
            number
        )


def _finish_geometric(state: dict[str, object], prefix: str) -> float:
    count = int(state[f"{prefix}_count"])
    if count == 0 or bool(state[f"{prefix}_invalid"]):
        return math.nan
    if bool(state[f"{prefix}_zero"]):
        return 0.0
    return math.exp(float(state[f"{prefix}_log_sum"]) / count)


def _geometric_mean(values: Iterable[float]) -> float:
    numbers = [float(value) for value in values]
    if not numbers or any(not math.isfinite(value) or value < 0 for value in numbers):
        return math.nan
    if any(value == 0 for value in numbers):
        return 0.0
    return math.exp(sum(math.log(value) for value in numbers) / len(numbers))
