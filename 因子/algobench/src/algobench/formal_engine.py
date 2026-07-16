"""Shared PLAN formal-factor engine over one causal stock-day replay.

The engine owns the raw-event boundary.  Scorers receive only the shared
``lifecycle_v1`` and ``event_prestate_v1`` artifacts, so adding factors never
adds another event scan.  Formal share names are read from the frozen YAML;
coverage/activity audit fields use a separate ``diag__`` namespace.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, Sequence

import pandas as pd
import yaml

from .event_prestate import build_event_prestate
from .event_windows import split_event_windows
from .formal_aggregation import (
    AggregationResult,
    CoverageThresholds,
    HorizonSpec,
    aggregate_order_scores,
    with_factor_observability,
)
from .formal_lifecycle import build_formal_lifecycle
from .paths import (
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    DEFAULT_OUTPUT_ROOT,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
)


FORMAL_ENGINE_SCHEMA_VERSION = "formal_engine_v1"
ACTIVE_PREREGISTER_STATUSES = frozenset({"preregistered", "running", "retained"})
AGGREGATIONS = ("count", "qty", "amount")
AGGREGATION_SHARE_FIELDS = {
    "count": "share_count",
    "qty": "share_qty",
    "amount": "share_amount",
}


class NoEvidenceOrders(ValueError):
    """Raised when a valid stock-day has no order in the formal evidence window."""


@dataclass(frozen=True)
class ScoreParameters:
    """Named scorer parameters resolved from one preregistered parameter set."""

    theta_wall_seconds: float
    theta_events: float
    p: float = 1.0
    theta_bbo_ticks: float = 1.0
    theta_marketability_ticks: float = 1.0
    c_depth: float = 1.0
    c_levels: float = 1.0

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            value = _positive(getattr(self, name), name)
            object.__setattr__(self, name, value)

    @classmethod
    def from_mapping(
        cls,
        values: Mapping[str, object],
        *,
        registered_scale: str | None = None,
    ) -> "ScoreParameters":
        if _contains_pending_calibration(values):
            raise ValueError("cannot resolve pending_calibration parameter set")
        theta_time = _mapping_number(values, "theta_time", default=1.0)
        theta_other = _mapping_number(values, "theta_other", default=theta_time)
        wall = _mapping_number(values, "theta_wall_seconds", default=theta_time)
        scale = str(registered_scale or values.get("registered_scale") or "")
        if scale.startswith("scale_"):
            scale = scale.removeprefix("scale_")
        if scale.endswith("ms"):
            try:
                wall = float(scale.removesuffix("ms")) / 1000.0
            except ValueError as exc:
                raise ValueError(f"invalid registered millisecond scale: {scale!r}") from exc
        return cls(
            theta_wall_seconds=wall,
            theta_events=_mapping_number(values, "theta_events", default=theta_other),
            p=_mapping_number(values, "p", default=1.0),
            theta_bbo_ticks=_mapping_number(
                values,
                "theta_bbo_ticks",
                default=_mapping_number(values, "theta_price", default=1.0),
            ),
            theta_marketability_ticks=_mapping_number(
                values,
                "theta_marketability_ticks",
                default=_mapping_number(values, "theta_price", default=1.0),
            ),
            c_depth=_mapping_number(
                values,
                "c_depth",
                default=_mapping_number(values, "theta_qty", default=1.0),
            ),
            c_levels=_mapping_number(values, "c_levels", default=theta_other),
        )


@dataclass(frozen=True)
class SharedArtifacts:
    """The only data surface visible to formal scorer functions."""

    code: str
    date: str
    lifecycle: pd.DataFrame
    event_prestate: pd.DataFrame
    order_prestate: pd.DataFrame


ScoreFunction = Callable[[SharedArtifacts, ScoreParameters], pd.Series]


@dataclass(frozen=True)
class ScorerRegistration:
    base_logic: str
    scorer: ScoreFunction
    horizon_anchor_column: str = "submit_ts"
    clocks: tuple[str, ...] = ()
    scales: tuple[str, ...] = ()
    sequences: tuple[str, ...] = ()
    matchings: tuple[str, ...] = ()
    specification_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        logic = str(self.base_logic).strip()
        if not logic or "__" in logic:
            raise ValueError("base_logic must be a non-empty formal logic token")
        if not callable(self.scorer):
            raise TypeError("scorer must be callable")
        if not str(self.horizon_anchor_column).strip():
            raise ValueError("horizon_anchor_column is required")
        object.__setattr__(self, "base_logic", logic)

    def supports(self, specification: "RegisteredSpecification") -> bool:
        if specification.base_logic != self.base_logic:
            return False
        filters = (
            (self.clocks, specification.clock),
            (self.scales, specification.scale),
            (self.sequences, specification.sequence),
            (self.matchings, specification.matching),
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
    formal_columns: Mapping[str, str]
    params_set_id: str
    parameters: Mapping[str, object]
    status: str
    status_reason: str | None
    clock: str
    scale: str
    sequence: str
    matching: str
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
    ) -> None:
        self._document = document
        self.specifications = tuple(specifications)
        self.registry_hash = _mapping_hash(document)

    @classmethod
    def from_path(
        cls, path: str | Path = DEFAULT_FORMAL_FACTOR_PREREGISTER
    ) -> "PreregisterCatalog":
        registry_path = Path(path)
        with registry_path.open("r", encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        if not isinstance(document, Mapping):
            raise ValueError("factor preregister root must be a mapping")
        return cls.from_document(document)

    @classmethod
    def from_document(cls, document: Mapping[str, object]) -> "PreregisterCatalog":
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
            _build_registered_specification(specification_id, members, parameter_sets)
            for specification_id, members in grouped.items()
        ]
        return cls(document=document, specifications=specifications)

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


@dataclass(frozen=True)
class EngineConfig:
    coverage_thresholds: CoverageThresholds = field(
        default_factory=lambda: CoverageThresholds(count=0.0, qty=0.0, amount=0.0)
    )
    price_tick_scale: float = 10000.0
    prestate_top_n: int = 5
    trade_lookback_ms: int = 1000
    kernel_floor: float = 0.01
    output_root: Path = field(default_factory=lambda: DEFAULT_OUTPUT_ROOT)

    def __post_init__(self) -> None:
        if not isinstance(self.coverage_thresholds, CoverageThresholds):
            raise TypeError("coverage_thresholds must be CoverageThresholds")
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
        object.__setattr__(self, "kernel_floor", floor)
        object.__setattr__(self, "output_root", Path(self.output_root).expanduser().resolve())

    @property
    def config_hash(self) -> str:
        payload = {
            "schema_version": FORMAL_ENGINE_SCHEMA_VERSION,
            "coverage_thresholds": asdict(self.coverage_thresholds),
            "price_tick_scale": self.price_tick_scale,
            "prestate_top_n": self.prestate_top_n,
            "trade_lookback_ms": self.trade_lookback_ms,
            "kernel_floor": self.kernel_floor,
        }
        return _mapping_hash(payload)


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


@dataclass(frozen=True)
class FormalDayResult:
    panel: pd.DataFrame
    telemetry: tuple[FactorTelemetry, ...]
    shard_path: Path
    telemetry_path: Path


def build_shared_artifacts(
    events: pd.DataFrame,
    *,
    prestate_top_n: int = 5,
    trade_lookback_ms: int = 1000,
) -> SharedArtifacts:
    """Build each shared formal artifact exactly once for one stock-day."""

    windows = split_event_windows(events)
    event_prestate = build_event_prestate(
        windows,
        top_n=prestate_top_n,
        trade_lookback_ms=trade_lookback_ms,
    )
    lifecycle = build_formal_lifecycle(windows, event_prestate=event_prestate)
    if lifecycle.empty:
        raise NoEvidenceOrders("formal stock-day has no evidence-window order")
    codes = lifecycle["code"].astype(str).unique().tolist()
    dates = lifecycle["date"].astype(str).unique().tolist()
    if len(codes) != 1 or len(dates) != 1:
        raise ValueError("shared artifacts require exactly one code and date")

    order_prestate = event_prestate.loc[event_prestate["event_leg"].eq("order")].copy()
    if order_prestate["action_order_id"].duplicated().any():
        raise ValueError("order prestate must contain one submit row per order_id")
    order_prestate = order_prestate.set_index("action_order_id", drop=False)
    order_prestate.index = pd.Index(order_prestate.index.astype("int64"), name="order_id")
    return SharedArtifacts(
        code=codes[0],
        date=dates[0],
        lifecycle=lifecycle,
        event_prestate=event_prestate,
        order_prestate=order_prestate,
    )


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
        self.catalog = catalog
        self.scorer_registry = scorer_registry
        self.config = config or EngineConfig()
        self.specifications = catalog.supported_specifications(scorer_registry)
        if not self.specifications:
            raise ValueError("no preregistered specifications match the scorer registry")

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
        return tuple(
            column
            for specification in self.specifications
            for column in specification.formal_columns.values()
        )

    def run_stock_day(
        self,
        events: pd.DataFrame,
        *,
        code: str | None = None,
        date: str | None = None,
    ) -> FormalStockDayResult:
        try:
            artifacts = build_shared_artifacts(
                events,
                prestate_top_n=self.config.prestate_top_n,
                trade_lookback_ms=self.config.trade_lookback_ms,
            )
        except NoEvidenceOrders:
            resolved_code, resolved_date = _stock_day_identity(events, code=code, date=date)
            return self._empty_stock_day_result(resolved_code, resolved_date)
        row: dict[str, object] = {
            "date": artifacts.date,
            "code": artifacts.code,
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
            skip_reason = _specification_skip_reason(specification)
            if skip_reason is not None:
                telemetry.append(
                    FactorTelemetry(
                        specification_id=specification.specification_id,
                        base_logic=specification.base_logic,
                        status="skipped",
                        reason=skip_reason,
                        horizon_anchor_column=registration.horizon_anchor_column,
                        horizon_seconds=None,
                        score_na_count=0,
                        right_censored_count=0,
                    )
                )
                continue

            params = ScoreParameters.from_mapping(
                specification.parameters,
                registered_scale=specification.scale,
            )
            horizon = HorizonSpec(
                logic=specification.specification_id,
                anchor_column=registration.horizon_anchor_column,
                theta_wall_seconds=params.theta_wall_seconds,
                p=params.p,
                kernel_floor=self.config.kernel_floor,
            )
            lifecycle = with_factor_observability(artifacts.lifecycle, horizon)
            scores = _validated_scores(registration.scorer(artifacts, params))
            result = aggregate_order_scores(
                lifecycle,
                scores,
                observable_column=horizon.observable_column,
                coverage_thresholds=self.config.coverage_thresholds,
                price_tick_scale=self.config.price_tick_scale,
            )
            result_values = result.as_dict()
            for aggregation, column in specification.formal_columns.items():
                row[column] = result_values[AGGREGATION_SHARE_FIELDS[aggregation]]
            row.update(
                {
                    diagnostic_column(specification.specification_id, name): value
                    for name, value in result_values.items()
                }
            )
            row[diagnostic_column(specification.specification_id, "horizon_seconds")] = (
                horizon.horizon_seconds
            )

            score_by_order = lifecycle["order_id"].map(scores)
            quality = lifecycle["observable_for_lifecycle"].astype("boolean").fillna(False)
            observable = lifecycle[horizon.observable_column].astype("boolean").fillna(False)
            telemetry.append(
                FactorTelemetry(
                    specification_id=specification.specification_id,
                    base_logic=specification.base_logic,
                    status="computed",
                    reason="",
                    horizon_anchor_column=registration.horizon_anchor_column,
                    horizon_seconds=horizon.horizon_seconds,
                    score_na_count=int(score_by_order.isna().sum()),
                    right_censored_count=int((quality & ~observable).sum()),
                )
            )

        formal_columns = self.formal_columns
        identity = (
            "date",
            "code",
            "engine_schema_version",
            "config_hash",
            "registry_hash",
            "scorer_registry_hash",
        )
        diagnostics = tuple(column for column in row if column.startswith("diag__"))
        output = pd.DataFrame([row], columns=[*identity, *formal_columns, *diagnostics])
        return FormalStockDayResult(
            row=output,
            telemetry=tuple(telemetry),
            formal_columns=formal_columns,
        )

    def _empty_stock_day_result(self, code: str, date: str) -> FormalStockDayResult:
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
        return FormalStockDayResult(
            row=output,
            telemetry=tuple(telemetry),
            formal_columns=self.formal_columns,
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
        for expected_code, events in stock_day_events.items():
            result = self.run_stock_day(events, code=str(expected_code), date=day)
            actual = result.row.iloc[0]
            if str(actual["code"]) != str(expected_code):
                raise ValueError(
                    f"stock-day event code mismatch: expected={expected_code} actual={actual['code']}"
                )
            if str(actual["date"]) != day:
                raise ValueError(f"stock-day date mismatch: expected={day} actual={actual['date']}")
            results.append(result)
            telemetry.extend(result.telemetry)
        if not results:
            raise ValueError("run_day requires at least one stock-day event frame")

        panel = pd.concat([item.row for item in results], ignore_index=True)
        panel = panel.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
        shard_path = formal_panel_shard_path(self.config.output_root, day)
        telemetry_path = formal_panel_telemetry_path(self.config.output_root, day)
        _atomic_write_parquet(panel, shard_path)
        manifest = {
            "schema_version": FORMAL_ENGINE_SCHEMA_VERSION,
            "date": day,
            "config_hash": self.config.config_hash,
            "registry_hash": self.catalog.registry_hash,
            "scorer_registry_hash": self.scorer_registry.registry_hash,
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
) -> RegisteredSpecification:
    if not specification_id:
        raise ValueError("factor record has an empty specification_id")
    by_aggregation = {str(record.get("aggregation")): record for record in members}
    if tuple(by_aggregation) != AGGREGATIONS or len(members) != 3:
        raise ValueError(
            f"{specification_id}: aggregation family must be ordered count, qty, amount"
        )
    invariant_fields = (
        "base_logic",
        "params_set_id",
        "status",
        "status_reason",
        "clock",
        "scale",
        "sequence",
        "matching",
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
        formal_columns=MappingProxyType(
            {
                aggregation: str(by_aggregation[aggregation].get("formal_column", ""))
                for aggregation in AGGREGATIONS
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
        record_ids=tuple(str(by_aggregation[value].get("record_id", "")) for value in AGGREGATIONS),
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


def _validated_scores(scores: pd.Series) -> pd.Series:
    if not isinstance(scores, pd.Series):
        raise TypeError("scorer must return a pandas Series indexed by order_id")
    if scores.index.duplicated().any():
        raise ValueError("scorer result index must contain unique order_ids")
    result = pd.to_numeric(scores, errors="coerce").astype("float64")
    result.index = pd.Index([int(value) for value in result.index], name="order_id")
    invalid = result.notna() & ~result.between(0.0, 1.0, inclusive="both")
    if invalid.any():
        raise ValueError("scorer outputs must be inside [0, 1]")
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
        timestamps = pd.to_datetime(events["ts"], errors="coerce")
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


def _mapping_number(values: Mapping[str, object], key: str, *, default: float) -> float:
    value = values.get(key, default)
    if value == "pending_calibration":
        raise ValueError(f"{key} is pending_calibration")
    return _positive(value, key)


def _positive(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive number") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a positive number")
    return number


def _mapping_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    temporary.replace(path)


def _atomic_write_json(value: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    temporary.replace(path)
