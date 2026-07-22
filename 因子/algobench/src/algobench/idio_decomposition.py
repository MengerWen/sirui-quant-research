"""Same-day cross-sectional raw/idiosyncratic active decomposition (f53)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
from typing import Iterable, Mapping

import numpy as np
import pandas as pd

from .formal_aggregation import CoverageThresholds
from .formal_engine import PreregisterCatalog, RegisteredSpecification, ScoreParameters
from .formal_evaluation_specs import FactorWindowSpec
from .formal_pairing import (
    PairCandidateStore,
    filter_candidate_sequence,
    iter_scored_pair_frames,
    read_pair_candidate_store,
    reduce_local_best,
    score_candidate_components,
)
from .formal_pair_reducers import (
    PairReductionPlan,
    PairReductionResult,
    PairReducerSink,
    PairScoreSignature,
)
from .formal_pair_stream import produce_pair_candidate_stream
from .formal_placebo import (
    PLACEBO_SUFFICIENT_SCHEMA_VERSION,
    PlaceboSufficientArtifact,
    read_placebo_sufficient,
)
from .formal_primitives import sat, time_kernels
from .formal_stage2 import (
    _validate_catalog_window,
    _window_manifest_fields,
    validate_completed_raw_panel,
)
from .paths import (
    formal_panel_shard_path,
    formal_placebo_sufficient_root,
    formal_stage2_manifest_path,
    formal_stage2_shard_path,
)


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
    r"(?:return|label|target|forward|future|holdout|(^|_)ic($|_))", re.IGNORECASE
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
    processors = document.get("stage2_processor_registry")
    if not isinstance(processors, Mapping):
        raise ValueError("stage2_processor_registry must be a mapping")
    registration = processors.get(IDIO_PROCESSOR_ID)
    if not isinstance(registration, Mapping) or not isinstance(
        registration.get("config"), Mapping
    ):
        raise ValueError("idiosyncratic_active_v1 config is required")
    values = registration["config"]
    coverage = values.get("coverage_thresholds")
    if not isinstance(coverage, Mapping):
        raise ValueError("idio coverage_thresholds must be a mapping")
    return IdioDecompositionConfig(
        time_bucket_seconds=values["time_bucket_seconds"],
        min_cross_section=values["min_cross_section"],
        residual_scale=values["residual_scale"],
        scale_epsilon=values["scale_epsilon"],
        coverage_thresholds=CoverageThresholds(
            count=coverage["count"],
            qty=coverage["qty"],
            amount=coverage["amount"],
        ),
        price_tick_scale=values["price_tick_scale"],
    )


def decompose_idiosyncratic_events(
    events: pd.DataFrame, *, config: IdioDecompositionConfig
) -> pd.DataFrame:
    """Estimate leave-one-stock-out B_(g,t) from simultaneous visible peers."""

    _reject_forbidden(events)
    missing = sorted(set(EVENT_COLUMNS) - set(events.columns))
    extra = sorted(set(events.columns) - set(EVENT_COLUMNS))
    if missing or extra:
        raise ValueError(f"idio event schema mismatch; missing={missing} extra={extra}")
    frame = events.loc[:, EVENT_COLUMNS].copy()
    scores = pd.to_numeric(frame["raw_score"], errors="coerce")
    invalid = scores.notna() & ~scores.between(0.0, 1.0, inclusive="both")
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
            frame.loc[group.index, "failure_reason"] = "unobservable_group_or_state"
            continue
        available = group.loc[group["raw_score"].notna()].copy()
        # Estimate the market component from one value per peer stock.  A stock
        # can emit several cancellations in the same observable state, but its
        # message count must not give it extra weight in the common benchmark.
        stock_values = (
            available.assign(code=available["code"].astype(str))
            .groupby("code", sort=True, dropna=False)["raw_score"]
            .mean()
        )
        distinct = int(stock_values.index.nunique())
        for index, row in group.iterrows():
            if pd.isna(row["raw_score"]):
                frame.at[index, "failure_reason"] = "unobservable_raw_active_logic"
                continue
            peers = stock_values.loc[stock_values.index.astype(str) != str(row["code"])]
            peer_codes = int(peers.index.nunique())
            frame.at[index, "cross_section_size"] = distinct
            if distinct < config.min_cross_section or peer_codes < config.min_cross_section - 1:
                frame.at[index, "failure_reason"] = "insufficient_cross_section"
                continue
            benchmark = float(peers.mean())
            scale = float(peers.std(ddof=0))
            if not math.isfinite(benchmark) or not math.isfinite(scale):
                frame.at[index, "failure_reason"] = "unidentifiable_common_benchmark"
                continue
            residual = max(float(row["raw_score"]) - benchmark, 0.0)
            idio = sat(
                residual,
                c=config.residual_scale * max(scale, config.scale_epsilon),
            )
            frame.at[index, "common_benchmark"] = benchmark
            frame.at[index, "peer_scale"] = scale
            frame.at[index, "idio_score"] = idio
    result = frame.loc[:, DECOMPOSED_COLUMNS].sort_values(
        ["date", "market_time_bucket", "liquidity_group", "state_key", "code", "source_logic"],
        kind="mergesort",
    ).reset_index(drop=True)
    idio = pd.to_numeric(result["idio_score"], errors="coerce")
    if (idio.notna() & ~idio.between(0.0, 1.0, inclusive="both")).any():
        raise ValueError("idiosyncratic scores must be inside [0,1]")
    return result


def build_idio_events(
    inputs: Iterable[
        PlaceboSufficientArtifact
        | tuple[PlaceboSufficientArtifact, pd.DataFrame | PairCandidateStore]
    ],
    liquidity_groups: pd.DataFrame,
    *,
    soft_repost_parameters: ScoreParameters,
    cancel_urgency_parameters: ScoreParameters,
    config: IdioDecompositionConfig,
    window_spec: FactorWindowSpec | None = None,
) -> pd.DataFrame:
    """Create the two preregistered active-source observations per cancel."""

    _reject_forbidden(liquidity_groups)
    required_groups = {"date", "code", "liquidity_group"}
    if not required_groups.issubset(liquidity_groups.columns):
        raise KeyError("liquidity group map requires date/code/liquidity_group")
    groups = liquidity_groups.loc[:, sorted(required_groups)].copy()
    groups["date"] = groups["date"].astype(str)
    groups["code"] = groups["code"].astype(str).str.zfill(6)
    if groups.duplicated(["date", "code"]).any():
        raise ValueError("liquidity group map has duplicate stock-days")
    group_map = groups.set_index(["date", "code"])["liquidity_group"].to_dict()
    rows: list[dict[str, object]] = []
    for value in inputs:
        if isinstance(value, PlaceboSufficientArtifact):
            sufficient = value
            if window_spec is None:
                raise ValueError("compact f53 inputs require an explicit window_spec")
            scored = _score_soft_repost_sufficient(
                sufficient,
                soft_repost_parameters,
            )
        else:
            sufficient, pairs = value
            scored = _score_soft_repost(pairs, soft_repost_parameters)
        if sufficient.anchors.empty:
            continue
        date = str(sufficient.anchors.iloc[0]["date"])
        code = str(sufficient.anchors.iloc[0]["code"]).zfill(6)
        liquidity_group = group_map.get((date, code))
        if liquidity_group is None or pd.isna(liquidity_group):
            liquidity_group = "unobservable"
        orders = sufficient.orders.set_index(["channel_no", "order_id"], drop=False)
        best = (
            scored.sort_values(
                ["edge_score", "replacement_order_id"],
                ascending=[False, True],
                kind="mergesort",
            )
            .drop_duplicates(["channel_no", "cancel_order_id", "cancel_seq"])
            .set_index(["channel_no", "cancel_order_id", "cancel_seq"])
            if not scored.empty
            else None
        )
        for anchor in sufficient.anchors.itertuples(index=False):
            order_key = (int(anchor.channel_no), int(anchor.cancel_order_id))
            old = orders.loc[order_key] if order_key in orders.index else None
            if old is None:
                qty = amount = math.nan
            else:
                qty = float(old["submit_qty"])
                price = float(old["amount_reference_price_tick_pre"])
                amount = qty * price / config.price_tick_scale
            common = {
                "date": date,
                "code": code,
                "channel_no": int(anchor.channel_no),
                "cancel_order_id": int(anchor.cancel_order_id),
                "cancel_seq": int(anchor.cancel_seq),
                "event_ts": pd.Timestamp(anchor.cancel_ts),
                "market_time_bucket": _time_bucket(
                    pd.Timestamp(anchor.cancel_ts),
                    config.time_bucket_seconds,
                    window_spec=window_spec,
                ),
                "liquidity_group": str(liquidity_group),
                "state_key": _idio_state_key(str(anchor.state_key)),
                "count_weight": 1.0,
                "qty_weight": qty,
                "amount_weight": amount,
            }
            observable = bool(anchor.observable_state) and str(liquidity_group) != "unobservable"
            link_key = (
                int(anchor.channel_no),
                int(anchor.cancel_order_id),
                int(anchor.cancel_seq),
            )
            link_score = (
                float(best.loc[link_key, "edge_score"])
                if best is not None and link_key in best.index
                else 0.0
            )
            if not observable:
                link_score = math.nan
            rows.append(
                {**common, "source_logic": "soft_repost", "raw_score": link_score}
            )
            cancel_fraction = (
                float(anchor.cancel_event_qty) / qty
                if observable
                and math.isfinite(qty)
                and qty > 0.0
                and 0.0 <= float(anchor.cancel_event_qty) <= qty
                else math.nan
            )
            urgency = time_kernels(
                anchor.old_submit_ts,
                anchor.cancel_ts,
                int(anchor.old_submit_seq),
                int(anchor.cancel_seq),
                theta_wall_seconds=cancel_urgency_parameters.theta_wall_seconds,
                theta_events=cancel_urgency_parameters.theta_events,
                p=cancel_urgency_parameters.p,
                window_spec=window_spec,
            ).hybrid
            rows.append(
                {
                    **common,
                    "source_logic": "cancel_urgency",
                    "raw_score": cancel_fraction * urgency
                    if math.isfinite(cancel_fraction)
                    else math.nan,
                }
            )
    result = pd.DataFrame(rows, columns=EVENT_COLUMNS)
    _reject_forbidden(result)
    return result


def build_idio_panel(
    decomposed: pd.DataFrame,
    *,
    raw_specification: RegisteredSpecification,
    idio_specification: RegisteredSpecification,
    config: IdioDecompositionConfig,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Publish reciprocal f53 raw/idio count/qty/amount columns together."""

    missing = sorted(set(DECOMPOSED_COLUMNS) - set(decomposed.columns))
    if missing:
        raise KeyError(f"decomposed events missing columns: {missing}")
    rows: list[dict[str, object]] = []
    failures: dict[str, int] = {}
    for (date, code), stock in decomposed.groupby(["date", "code"], sort=True):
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
        for _, context in stock.groupby(context_keys, sort=True, dropna=False):
            by_logic = context.set_index("source_logic")
            if not set(UNDERLYING_ACTIVE_LOGICS).issubset(by_logic.index):
                continue
            raw_score = _geometric_mean(
                [float(by_logic.loc[logic, "raw_score"]) for logic in UNDERLYING_ACTIVE_LOGICS]
            )
            idio_score = _geometric_mean(
                [float(by_logic.loc[logic, "idio_score"]) for logic in UNDERLYING_ACTIVE_LOGICS]
            )
            first = context.iloc[0]
            weights = (
                float(first["count_weight"]),
                float(first["qty_weight"]),
                float(first["amount_weight"]),
            )
            raw_context.append((raw_score, *weights))
            idio_context.append((idio_score, *weights))
        raw_values = _weighted_publication(raw_context, config.coverage_thresholds)
        idio_values = _weighted_publication(idio_context, config.coverage_thresholds)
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
        for reason, count in stock["failure_reason"].value_counts().to_dict().items():
            if str(reason):
                failures[str(reason)] = failures.get(str(reason), 0) + int(count)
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
    group_total = int(
        decomposed[
            ["date", "market_time_bucket", "liquidity_group", "state_key", "source_logic"]
        ].drop_duplicates().shape[0]
    )
    valid_groups = int(
        decomposed.loc[decomposed["idio_score"].notna(), [
            "date", "market_time_bucket", "liquidity_group", "state_key", "source_logic"
        ]].drop_duplicates().shape[0]
    )
    manifest = {
        "schema_version": IDIO_SCHEMA_VERSION,
        "config_hash": config.config_hash,
        "event_rows": int(len(decomposed)),
        "stock_rows": int(len(panel)),
        "group_count": group_total,
        "identified_group_count": valid_groups,
        "group_coverage": valid_groups / group_total if group_total else math.nan,
        "failure_reasons": failures,
        "underlying_active_logics": list(UNDERLYING_ACTIVE_LOGICS),
        "return_labels_read": False,
        "l2_replay_count": 0,
    }
    return panel, manifest


def run_idio_decomposition_date(
    output_root: str | Path,
    date: str,
    *,
    liquidity_group_path: str | Path,
    catalog: PreregisterCatalog,
    config: IdioDecompositionConfig,
    resume: bool,
    window_spec: FactorWindowSpec,
    liquidity_membership_hash: str,
) -> tuple[Path, Path, bool]:
    root = Path(output_root)
    day = str(date)
    if not isinstance(window_spec, FactorWindowSpec):
        raise TypeError("f53 Stage 2 requires an explicit FactorWindowSpec")
    _validate_catalog_window(catalog, window_spec)
    window_token = window_spec.output_token
    raw_path = formal_panel_shard_path(
        root,
        day,
        window_token=window_token,
    )
    if not raw_path.exists():
        raise FileNotFoundError(f"raw formal panel shard is required: {raw_path}")
    raw = pd.read_parquet(raw_path)
    if not {"date", "code"}.issubset(raw.columns) or raw.duplicated(["date", "code"]).any():
        raise ValueError("raw formal panel shard has invalid stock-day identity")
    telemetry_path = validate_completed_raw_panel(
        root,
        day,
        raw.loc[raw["date"].astype(str).eq(day)].copy(),
        window_spec=window_spec,
    )
    telemetry = json.loads(telemetry_path.read_text(encoding="utf-8"))
    raw_panel_sha256 = _file_hash(raw_path)
    if telemetry.get("panel_parquet_sha256") != raw_panel_sha256:
        raise ValueError("raw formal panel parquet hash mismatch")
    groups_path = Path(liquidity_group_path)
    groups, liquidity_contract = _load_liquidity_mapping(
        groups_path,
        expected_membership_hash=liquidity_membership_hash,
    )
    _reject_forbidden(groups)
    codes = sorted(
        raw.loc[raw["date"].astype(str).eq(day), "code"].astype(str).str.zfill(6).unique()
    )
    sufficient_inputs = tuple(
        _iter_idio_inputs(root, codes, day, window_spec=window_spec)
    )
    input_fingerprint = _input_fingerprint(
        raw_path,
        telemetry_path,
        groups_path,
        sufficient_inputs,
        config.config_hash,
        window_spec=window_spec,
        liquidity_membership_hash=liquidity_contract[
            "liquidity_membership_hash"
        ],
    )
    shard = formal_stage2_shard_path(
        root, IDIO_PROCESSOR_ID, day, window_token=window_token
    )
    manifest_path = formal_stage2_manifest_path(
        root, IDIO_PROCESSOR_ID, day, window_token=window_token
    )
    if resume and shard.exists() and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            manifest.get("schema_version") == IDIO_SCHEMA_VERSION
            and manifest.get("input_fingerprint") == input_fingerprint
            and manifest.get("config_hash") == config.config_hash
            and manifest.get("idio_input_schema_version")
            == PLACEBO_SUFFICIENT_SCHEMA_VERSION
            and manifest.get("liquidity_membership_hash")
            == liquidity_contract["liquidity_membership_hash"]
            and manifest.get("raw_panel_sha256") == raw_panel_sha256
            and all(
                manifest.get(key) == value
                for key, value in _window_manifest_fields(window_spec).items()
            )
        ):
            return shard, manifest_path, True
    # f10 is split into cancel-first/replace-first/both specifications in the
    # current inventory.  f53 consumes the preregistered seq_both variant.
    soft = _parameters(catalog, "f10_both_v1")
    urgency = _parameters(catalog, "f03_hybrid_v1")
    raw_spec = _specification(catalog, "f53_raw_v1")
    idio_spec = _specification(catalog, "f53_idio_v1")
    events = build_idio_events(
        sufficient_inputs,
        groups,
        soft_repost_parameters=soft,
        cancel_urgency_parameters=urgency,
        config=config,
        window_spec=window_spec,
    )
    decomposed = decompose_idiosyncratic_events(events, config=config)
    panel, manifest = build_idio_panel(
        decomposed,
        raw_specification=raw_spec,
        idio_specification=idio_spec,
        config=config,
    )
    identities = raw.loc[raw["date"].astype(str).eq(day), ["date", "code"]].copy()
    identities["date"] = identities["date"].astype(str)
    identities["code"] = identities["code"].astype(str).str.zfill(6)
    panel = identities.merge(panel, on=["date", "code"], how="left", validate="one_to_one")
    panel["stage2_schema_version"] = panel["stage2_schema_version"].fillna(
        IDIO_SCHEMA_VERSION
    )
    panel["config_hash"] = panel["config_hash"].fillna(config.config_hash)
    missing_event_stocks = int(
        panel[[*raw_spec.formal_columns.values(), *idio_spec.formal_columns.values()]]
        .isna()
        .all(axis=1)
        .sum()
    )
    manifest["missing_event_stock_rows"] = missing_event_stocks
    manifest["stock_rows"] = int(len(panel))
    _atomic_write_parquet(panel, shard)
    _atomic_write_json(
        {
            **manifest,
            "date": day,
            "input_fingerprint": input_fingerprint,
            "idio_input_schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
            "full_pair_candidate_store_read": False,
            "raw_panel_sha256": raw_panel_sha256,
            "raw_panel_shard": str(raw_path),
            "liquidity_group_path": str(groups_path),
            **liquidity_contract,
            **_window_manifest_fields(window_spec),
        },
        manifest_path,
    )
    return shard, manifest_path, False


def _iter_idio_inputs(
    root: Path,
    codes: Iterable[str],
    day: str,
    *,
    window_spec: FactorWindowSpec | None = None,
) -> Iterable[PlaceboSufficientArtifact]:
    if window_spec is None:
        raise ValueError("f53 compact inputs require an explicit window_spec")
    window_token = window_spec.output_token
    for code in codes:
        yield read_placebo_sufficient(
            formal_placebo_sufficient_root(
                root,
                code,
                day,
                window_token=window_token,
            ),
            window_spec=window_spec,
        )


def _score_soft_repost(
    candidates: pd.DataFrame | PairCandidateStore,
    params: ScoreParameters,
) -> pd.DataFrame:
    if isinstance(candidates, PairCandidateStore):
        if params.matching != "match_local_best":
            raise ValueError(
                "streamed idio pair scoring requires match_local_best"
            )
        current: pd.DataFrame | None = None
        for batch in iter_scored_pair_frames(
            candidates,
            sequence=params.sequence,
            theta_wall_seconds=params.theta_wall_seconds,
            theta_events=params.theta_events,
            theta_qty=params.theta_qty,
            theta_price=params.theta_price,
            p=params.p,
            w_t=params.w_t,
            w_q=params.w_q,
            w_p=params.w_p,
            quantity_component="cancelled",
            include_price=True,
        ):
            current = reduce_local_best(current, batch)
        return current if current is not None else pd.DataFrame(
            columns=[
                "channel_no",
                "cancel_order_id",
                "cancel_seq",
                "replacement_order_id",
                "replacement_submit_seq",
                "abs_delta_t_seconds",
                "edge_score",
            ]
        )
    filtered = filter_candidate_sequence(candidates, params.sequence)
    return score_candidate_components(
        filtered,
        theta_wall_seconds=params.theta_wall_seconds,
        theta_events=params.theta_events,
        theta_qty=params.theta_qty,
        theta_price=params.theta_price,
        p=params.p,
        w_t=params.w_t,
        w_q=params.w_q,
        w_p=params.w_p,
        quantity_component="cancelled",
        include_price=True,
    )


def _score_soft_repost_sufficient(
    artifact: PlaceboSufficientArtifact,
    params: ScoreParameters,
) -> pd.DataFrame:
    """Rebuild only bounded f10 local-best state from compact inputs."""

    if artifact.anchors.empty or artifact.orders.empty:
        return pd.DataFrame(
            columns=[
                "channel_no",
                "cancel_order_id",
                "cancel_seq",
                "replacement_order_id",
                "replacement_submit_seq",
                "abs_delta_t_seconds",
                "edge_score",
            ]
        )
    lifecycle, event_prestate = _pair_inputs_from_sufficient(artifact)
    plan = PairReductionPlan.from_parameter_specs((("soft_repost", params),))
    if len(plan.signatures) != 1:
        raise ValueError("f53 compact pair plan requires exactly one f10 signature")
    sink = PairReducerSink(plan)
    outcome = produce_pair_candidate_stream(
        lifecycle,
        event_prestate,
        sinks=(sink,),
        date=str(artifact.anchors.iloc[0]["date"]),
        code=str(artifact.anchors.iloc[0]["code"]),
        telemetry_enabled=False,
    )
    result = outcome.sink_results[0]
    if not isinstance(result, PairReductionResult):
        raise TypeError("f53 compact pair reducer returned an invalid result")
    signature = PairScoreSignature.from_parameters(params)
    best = result.local_best.get(signature)
    return best.copy() if best is not None else pd.DataFrame()


def _pair_inputs_from_sufficient(
    artifact: PlaceboSufficientArtifact,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Recover pair enumeration primitives without retaining raw L2 rows."""

    anchors = artifact.anchors.copy()
    orders = artifact.orders.copy()
    cancel_by_order: dict[tuple[int, int], list[dict[str, object]]] = {}
    for row in anchors.itertuples(index=False):
        quantity = _finite_number(row.cancel_event_qty, default=0.0)
        before = _finite_number(
            row.cancel_remaining_before, default=quantity
        )
        cancel_by_order.setdefault(
            (int(row.channel_no), int(row.cancel_order_id)), []
        ).append(
            {
                "seq": int(row.cancel_seq),
                "ts": pd.Timestamp(row.cancel_ts),
                "remaining_before": before,
                "remaining_after": max(0.0, before - quantity),
            }
        )

    trade_events: list[list[dict[str, object]]] = []
    cancel_events: list[list[dict[str, object]]] = []
    for row in orders.itertuples(index=False):
        events: list[dict[str, object]] = []
        submit_qty = _finite_number(row.submit_qty, default=math.nan)
        traded_qty = _finite_number(row.traded_qty, default=0.0)
        first_trade_seq = _integer_number(row.first_trade_seq, default=-1)
        terminal_seq = _integer_number(row.terminal_seq, default=-1)
        if (
            first_trade_seq >= 0
            and math.isfinite(traded_qty)
            and traded_qty > 0.0
            and math.isfinite(submit_qty)
            and submit_qty > 0.0
        ):
            if traded_qty >= submit_qty and terminal_seq > first_trade_seq:
                marker = min(traded_qty, max(np.finfo(float).eps, submit_qty * 1e-12))
                events.append({"seq": first_trade_seq, "qty": marker})
                events.append(
                    {"seq": terminal_seq, "qty": max(0.0, submit_qty - marker)}
                )
            else:
                events.append(
                    {"seq": first_trade_seq, "qty": min(traded_qty, submit_qty)}
                )
        trade_events.append(events)
        cancel_events.append(
            sorted(
                cancel_by_order.get((int(row.channel_no), int(row.order_id)), []),
                key=lambda value: int(value["seq"]),
            )
        )

    lifecycle = orders.loc[
        :,
        [
            "date",
            "code",
            "channel_no",
            "order_id",
            "submit_seq",
            "submit_ts",
            "side",
            "submit_price_tick",
            "submit_qty",
        ],
    ].copy()
    lifecycle["trade_events"] = trade_events
    lifecycle["cancel_events"] = cancel_events
    event_prestate = anchors.rename(
        columns={
            "cancel_seq": "seq",
            "cancel_order_id": "action_order_id",
            "spread_ticks_pre": "spread_ticks_pre",
        }
    ).loc[:, ["seq", "action_order_id", "spread_ticks_pre"]]
    event_prestate["event_leg"] = "cancel"
    return lifecycle, event_prestate


def _finite_number(value: object, *, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    return number if math.isfinite(number) else float(default)


def _integer_number(value: object, *, default: int) -> int:
    number = _finite_number(value, default=float(default))
    return int(number) if number == math.floor(number) else int(default)


def _parameters(catalog: PreregisterCatalog, specification_id: str) -> ScoreParameters:
    specification = _specification(catalog, specification_id)
    if specification.pending_calibration:
        raise ValueError(
            f"{specification_id} has pending calibration; freeze parameters first"
        )
    return ScoreParameters.from_mapping(
        specification.parameters,
        registered_scale=specification.scale,
        registered_sequence=specification.sequence,
        registered_matching=specification.matching,
        registered_calibration=specification.calibration,
        registered_logic=specification.logic,
    )


def _specification(
    catalog: PreregisterCatalog, specification_id: str
) -> RegisteredSpecification:
    matches = [item for item in catalog.specifications if item.specification_id == specification_id]
    if len(matches) != 1:
        raise ValueError(f"expected one {specification_id} specification")
    return matches[0]


def _time_bucket(
    timestamp: pd.Timestamp,
    seconds: int,
    *,
    window_spec: FactorWindowSpec | None = None,
) -> int:
    start_time = (
        window_spec.evidence_start if window_spec is not None else pd.Timestamp("09:30").time()
    )
    end_time = (
        window_spec.evidence_end_exclusive
        if window_spec is not None
        else pd.Timestamp("10:30").time()
    )
    start = pd.Timestamp.combine(timestamp.date(), start_time)
    end = pd.Timestamp.combine(timestamp.date(), end_time)
    value = int((timestamp - start).total_seconds() // seconds)
    if value < 0 or timestamp >= end:
        raise ValueError("idio event timestamp is outside the configured factor window")
    return value


def _idio_state_key(placebo_state_key: str) -> str:
    if placebo_state_key == "unobservable":
        return placebo_state_key
    parts = placebo_state_key.split("|")
    # Placebo strata intentionally include channel_no; the simultaneous
    # cross-stock market benchmark conditions on the observable market state
    # but does not require stocks to share an exchange feed channel number.
    return "|".join(parts[1:]) if len(parts) > 1 else placebo_state_key


def _geometric_mean(values: Iterable[float]) -> float:
    numbers = [float(value) for value in values]
    if not numbers or any(not math.isfinite(value) or value < 0.0 for value in numbers):
        return math.nan
    if any(value == 0.0 for value in numbers):
        return 0.0
    return math.exp(sum(math.log(value) for value in numbers) / len(numbers))


def _weighted_publication(
    values: list[tuple[float, float, float, float]],
    thresholds: CoverageThresholds,
) -> dict[str, float]:
    result: dict[str, float] = {}
    for position, aggregation in enumerate(("count", "qty", "amount"), start=1):
        eligible = [item for item in values if math.isfinite(float(item[position])) and item[position] > 0.0]
        total = sum(float(item[position]) for item in eligible)
        determinable = [item for item in eligible if math.isfinite(float(item[0]))]
        determined = sum(float(item[position]) for item in determinable)
        coverage = determined / total if total > 0.0 else math.nan
        threshold = float(getattr(thresholds, aggregation))
        result[aggregation] = (
            sum(float(item[0]) * float(item[position]) for item in determinable) / determined
            if determined > 0.0 and math.isfinite(coverage) and coverage >= threshold
            else math.nan
        )
    return result


def _reject_forbidden(frame: pd.DataFrame) -> None:
    forbidden = sorted(column for column in frame.columns if _FORBIDDEN.search(str(column)))
    if forbidden:
        raise ValueError(f"idio inputs contain forbidden outcome/future columns: {forbidden}")


def _validate_scores(frame: pd.DataFrame, columns: Iterable[str]) -> None:
    for column in columns:
        values = pd.to_numeric(frame[column], errors="coerce")
        if (values.notna() & ~values.between(0.0, 1.0, inclusive="both")).any():
            raise ValueError(f"idio formal score outside [0,1]: {column}")


def _input_fingerprint(
    raw_path: Path,
    telemetry_path: Path,
    groups_path: Path,
    inputs: Iterable[PlaceboSufficientArtifact],
    config_hash: str,
    *,
    window_spec: FactorWindowSpec,
    liquidity_membership_hash: str,
) -> str:
    payload = hashlib.sha256()
    payload.update(raw_path.read_bytes())
    payload.update(telemetry_path.read_bytes())
    payload.update(groups_path.read_bytes())
    payload.update(config_hash.encode("utf-8"))
    payload.update(window_spec.spec_hash.encode("utf-8"))
    payload.update(liquidity_membership_hash.encode("utf-8"))
    for artifact in inputs:
        payload.update(artifact.fingerprint.encode("utf-8"))
    return payload.hexdigest()


def _load_liquidity_mapping(
    mapping_path: Path,
    *,
    expected_membership_hash: str,
) -> tuple[pd.DataFrame, dict[str, str]]:
    expected = str(expected_membership_hash).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("liquidity membership hash must be sha256")
    manifest_path = mapping_path.parent / "MANIFEST.json"
    if not mapping_path.is_file() or not manifest_path.is_file():
        raise FileNotFoundError(
            "f53 requires the frozen liquidity mapping and sibling MANIFEST.json"
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("membership_hash") != expected:
        raise ValueError("liquidity membership hash mismatch")
    if manifest.get("evaluation_mapping_file") != mapping_path.name:
        raise ValueError("liquidity evaluation mapping path mismatch")
    mapping_sha256 = _file_hash(mapping_path)
    if manifest.get("evaluation_mapping_file_sha256") != mapping_sha256:
        raise ValueError("liquidity evaluation mapping file hash mismatch")
    groups = pd.read_parquet(mapping_path)
    if groups.duplicated(["date", "code"]).any():
        raise ValueError("liquidity evaluation mapping has duplicate stock-days")
    return groups, {
        "liquidity_membership_hash": expected,
        "liquidity_mapping_sha256": mapping_sha256,
        "liquidity_manifest_sha256": _file_hash(manifest_path),
    }


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _mapping_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, path)


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    os.replace(temporary, path)
