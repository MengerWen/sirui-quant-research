"""Formal panel/stage-2 processors over first-pass derived artifacts only."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
from types import MappingProxyType
from typing import Iterable, Mapping

import numpy as np
import pandas as pd

from .formal_aggregation import (
    CoverageThresholds,
    HorizonSpec,
    aggregate_order_scores,
    factor_observability,
)
from .formal_chains import ChainArtifact, build_order_chains
from .formal_engine import PreregisterCatalog, RegisteredSpecification, ScoreParameters
from .formal_evaluation_specs import FactorWindowSpec
from .formal_pairing import (
    PAIR_CANDIDATE_FINGERPRINT_VERSION_V2,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PAIR_CANDIDATE_SCHEMA_VERSION_V1,
    PairCandidateStore,
    filter_candidate_sequence,
    iter_scored_pair_frames,
    read_pair_candidate_store,
    reduce_local_best,
    score_candidate_components,
    update_pair_candidate_fingerprint,
)
from .formal_placebo import (
    LinkScoringConfig,
    PlaceboConfig,
    PlaceboSufficientArtifact,
    calibrate_nonrandom_repost,
    read_placebo_sufficient,
)
from .formal_primitives import sat
from .paths import (
    formal_pair_candidate_path,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
    formal_placebo_sufficient_root,
    formal_stage2_manifest_path,
    formal_stage2_shard_path,
)


NONRANDOM_STAGE2_SCHEMA_VERSION = "nonrandom_placebo_stage2_v1"
NONRANDOM_RUN_SCHEMA_VERSION = "conditional_nonrandom_run_v1"
NONRANDOM_PROCESSOR_ID = "nonrandom_placebo_v1"
_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Stage2ProcessorRegistration:
    processor_id: str
    base_logics: tuple[str, ...]
    specification_ids: tuple[str, ...]
    required_artifacts: tuple[str, ...]
    source_specification_ids: tuple[str, ...] = ()
    execution_stage: str = "panel_stage2"
    output_aggregations: tuple[str, ...] = ("count", "qty", "amount")

    def __post_init__(self) -> None:
        if not str(self.processor_id).strip():
            raise ValueError("stage-2 processor_id is required")
        if self.execution_stage != "panel_stage2":
            raise ValueError("stage-2 execution_stage must be panel_stage2")
        if self.output_aggregations != ("count", "qty", "amount"):
            raise ValueError("stage-2 outputs must be count/qty/amount in frozen order")
        if not self.required_artifacts:
            raise ValueError("stage-2 processor requires at least one input artifact")

    def supports(self, specification: RegisteredSpecification) -> bool:
        return (
            specification.base_logic in self.base_logics
            and specification.specification_id in self.specification_ids
        )


class Stage2ProcessorRegistry(Mapping[str, Stage2ProcessorRegistration]):
    def __init__(self, registrations: Iterable[Stage2ProcessorRegistration]):
        values: dict[str, Stage2ProcessorRegistration] = {}
        for registration in registrations:
            if registration.processor_id in values:
                raise ValueError(
                    f"duplicate stage-2 processor: {registration.processor_id}"
                )
            values[registration.processor_id] = registration
        self._values = MappingProxyType(values)

    def __getitem__(self, key: str) -> Stage2ProcessorRegistration:
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def producer_for(
        self, specification: RegisteredSpecification
    ) -> Stage2ProcessorRegistration | None:
        return next(
            (
                registration
                for registration in self._values.values()
                if registration.supports(specification)
            ),
            None,
        )


def build_stage2_processor_registry() -> Stage2ProcessorRegistry:
    return Stage2ProcessorRegistry(
        (
            Stage2ProcessorRegistration(
                processor_id=NONRANDOM_PROCESSOR_ID,
                base_logics=("nonrandom_repost", "nonrandom_run"),
                specification_ids=("f48_default_v1", "f49_default_v1"),
                required_artifacts=(
                    "formal_panel_shard",
                    PAIR_CANDIDATE_SCHEMA_VERSION,
                    "placebo_sufficient_v1",
                ),
            ),
            Stage2ProcessorRegistration(
                processor_id="idiosyncratic_active_v1",
                base_logics=("idiosyncratic_active",),
                specification_ids=("f53_raw_v1", "f53_idio_v1"),
                source_specification_ids=("f10_both_v1", "f03_hybrid_v1"),
                required_artifacts=(
                    "formal_panel_shard",
                    PAIR_CANDIDATE_SCHEMA_VERSION,
                    "placebo_sufficient_v1",
                    "liquidity_group_v1",
                ),
            ),
        )
    )


@dataclass(frozen=True)
class NonrandomStage2Config:
    placebo: PlaceboConfig
    coverage_thresholds: CoverageThresholds
    price_tick_scale: float
    kernel_floor: float

    def __post_init__(self) -> None:
        if not isinstance(self.placebo, PlaceboConfig):
            raise TypeError("placebo must be PlaceboConfig")
        if not isinstance(self.coverage_thresholds, CoverageThresholds):
            raise TypeError("coverage_thresholds must be CoverageThresholds")
        if not math.isfinite(float(self.price_tick_scale)) or self.price_tick_scale <= 0:
            raise ValueError("price_tick_scale must be positive")
        if not 0.0 < float(self.kernel_floor) < 1.0:
            raise ValueError("kernel_floor must be inside (0, 1)")

    @property
    def config_hash(self) -> str:
        return _mapping_hash(
            {
                "schema_version": NONRANDOM_STAGE2_SCHEMA_VERSION,
                "placebo": asdict(self.placebo),
                "coverage_thresholds": asdict(self.coverage_thresholds),
                "price_tick_scale": self.price_tick_scale,
                "kernel_floor": self.kernel_floor,
            }
        )


@dataclass(frozen=True)
class NonrandomRunCalibration:
    results: pd.DataFrame
    manifest: Mapping[str, object]


def nonrandom_config_from_document(
    document: Mapping[str, object],
) -> NonrandomStage2Config:
    processors = document.get("stage2_processor_registry")
    if not isinstance(processors, Mapping):
        raise ValueError("stage2_processor_registry must be a mapping")
    registration = processors.get(NONRANDOM_PROCESSOR_ID)
    if not isinstance(registration, Mapping) or not isinstance(
        registration.get("config"), Mapping
    ):
        raise ValueError("nonrandom_placebo_v1 config is required")
    values = registration["config"]
    coverage = values.get("coverage_thresholds")
    if not isinstance(coverage, Mapping):
        raise ValueError("nonrandom coverage_thresholds must be a mapping")
    return NonrandomStage2Config(
        placebo=PlaceboConfig(
            seed=values["seed"],
            permutations=values["permutations"],
            min_stratum_size=values["min_stratum_size"],
            min_effective_permutations=values["min_effective_permutations"],
            permutation_batch_size=values["permutation_batch_size"],
        ),
        coverage_thresholds=CoverageThresholds(
            count=coverage["count"],
            qty=coverage["qty"],
            amount=coverage["amount"],
        ),
        price_tick_scale=float(values["price_tick_scale"]),
        kernel_floor=float(values["kernel_floor"]),
    )


def build_nonrandom_stock_day(
    artifact: PlaceboSufficientArtifact,
    pair_candidates: pd.DataFrame | PairCandidateStore,
    *,
    repost_specification: RegisteredSpecification,
    run_specification: RegisteredSpecification,
    config: NonrandomStage2Config,
    date: str | None = None,
    code: str | None = None,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Build f48/f49 count/qty/amount without a second L2 extraction."""

    if artifact.anchors.empty and artifact.orders.empty:
        if date is None or code is None:
            raise ValueError("empty stage-2 artifact requires explicit date and code")
        row = {
            "date": str(date),
            "code": str(code).zfill(6),
            "stage2_schema_version": NONRANDOM_STAGE2_SCHEMA_VERSION,
            "input_fingerprint": artifact.fingerprint,
            "config_hash": config.config_hash,
            **{
                column: math.nan
                for column in (
                    *repost_specification.formal_columns.values(),
                    *run_specification.formal_columns.values(),
                )
            },
        }
        columns = list(row)
        return pd.DataFrame([row], columns=columns), {
            "schema_version": NONRANDOM_STAGE2_SCHEMA_VERSION,
            "input_fingerprint": artifact.fingerprint,
            "config_hash": config.config_hash,
            "failure_reasons": {"no_first_pass_evidence": 1},
            "return_labels_read": False,
            "l2_replay_count": 0,
        }
    repost_params = _resolved_parameters(repost_specification)
    run_params = _resolved_parameters(run_specification)
    real_edges = _score_edges(pair_candidates, repost_params)
    link = _link_config(repost_params)
    repost = calibrate_nonrandom_repost(
        artifact, real_edges, placebo=config.placebo, link=link
    )
    repost_scores, repost_anchors = _repost_order_scores(artifact, repost.results)
    repost_values = _aggregate(
        artifact,
        repost_scores,
        repost_anchors,
        repost_specification,
        repost_params,
        config,
    )

    run_edges = _score_edges(pair_candidates, run_params)
    chain_artifact = _chain_artifact_from_sufficient(
        artifact, run_edges, matching=run_params.matching
    )
    run = calibrate_nonrandom_run(
        chain_artifact,
        artifact,
        placebo=config.placebo,
        theta_chain_length=run_params.theta_chain_length,
        c_price=run_params.c_price,
    )
    run_scores, run_anchors = _run_order_scores(
        artifact, chain_artifact, run.results
    )
    run_values = _aggregate(
        artifact,
        run_scores,
        run_anchors,
        run_specification,
        run_params,
        config,
    )
    identity = _artifact_identity(artifact)
    row: dict[str, object] = {
        "date": identity[0],
        "code": identity[1],
        "stage2_schema_version": NONRANDOM_STAGE2_SCHEMA_VERSION,
        "input_fingerprint": artifact.fingerprint,
        "config_hash": config.config_hash,
    }
    row.update(repost_values)
    row.update(run_values)
    columns = [
        "date",
        "code",
        "stage2_schema_version",
        "input_fingerprint",
        "config_hash",
        *repost_specification.formal_columns.values(),
        *run_specification.formal_columns.values(),
    ]
    frame = pd.DataFrame([row], columns=columns)
    _validate_formal_scores(frame, columns[5:])
    manifest = {
        "schema_version": NONRANDOM_STAGE2_SCHEMA_VERSION,
        "input_fingerprint": artifact.fingerprint,
        "config_hash": config.config_hash,
        "repost": dict(repost.manifest),
        "run": dict(run.manifest),
        "return_labels_read": False,
        "l2_replay_count": 0,
    }
    return frame, manifest


def calibrate_nonrandom_run(
    artifact: ChainArtifact,
    sufficient: PlaceboSufficientArtifact,
    *,
    placebo: PlaceboConfig,
    theta_chain_length: float,
    c_price: float,
) -> NonrandomRunCalibration:
    """Conditionally randomize chain components, never individual channels."""

    rows: list[dict[str, object]] = []
    if artifact.chains.empty:
        return NonrandomRunCalibration(
            results=pd.DataFrame(
                columns=[
                    "schema_version",
                    "chain_id",
                    "real_score",
                    "nonrandom_score",
                    "null_sample_count",
                    "failure_reason",
                    "state_key",
                ]
            ),
            manifest={
                "schema_version": NONRANDOM_RUN_SCHEMA_VERSION,
                "input_fingerprint": sufficient.fingerprint,
                "config_hash": placebo.config_hash,
                "chain_rows": 0,
                "valid_score_rows": 0,
                "failure_reasons": {"no_chains": 1},
            },
        )
    anchor_index = sufficient.anchors.set_index(
        ["channel_no", "cancel_order_id", "cancel_seq"], drop=False
    )
    metrics: list[dict[str, object]] = []
    for chain in artifact.chains.itertuples(index=False):
        edges = artifact.edges.loc[artifact.edges["chain_id"].eq(chain.chain_id)]
        first = edges.sort_values(["cancel_seq", "cancel_order_id"], kind="mergesort").iloc[0]
        key = (
            int(first["channel_no"]),
            int(first["cancel_order_id"]),
            int(first["cancel_seq"]),
        )
        anchor = anchor_index.loc[key] if key in anchor_index.index else None
        state_key = str(anchor["state_key"]) if anchor is not None else "unobservable"
        path = _geometric_mean(
            [
                math.exp(-float(chain.absolute_price_change_mean) / float(c_price))
                if math.isfinite(float(chain.absolute_price_change_mean))
                else math.nan,
                float(chain.bbo_follow_similarity),
            ]
        )
        components = [
            sat(
                max(int(chain.node_count) - 2, 0),
                c=float(theta_chain_length),
            ),
            float(chain.edge_quality_q20),
            float(chain.quantity_conservation),
            path,
            float(chain.completion_ratio),
        ]
        metrics.append(
            {
                "chain_id": str(chain.chain_id),
                "state_key": state_key,
                "node_count": int(chain.node_count),
                "components": components,
                "real_score": _geometric_mean(components),
            }
        )
    rng = np.random.default_rng(placebo.seed)
    frame = pd.DataFrame(metrics)
    for state_key, group in frame.groupby("state_key", sort=True):
        indices = group.index.to_numpy(dtype=int)
        component_matrix = np.asarray(group["components"].tolist(), dtype=float)
        sufficient_group = (
            state_key != "unobservable"
            and len(group) >= placebo.min_stratum_size
            and np.isfinite(component_matrix).all()
        )
        exceed = np.zeros(len(group), dtype=int)
        valid = np.zeros(len(group), dtype=int)
        if sufficient_group:
            for _ in range(placebo.permutations):
                null_components = np.column_stack(
                    [
                        component_matrix[rng.permutation(len(group)), column]
                        for column in range(component_matrix.shape[1])
                    ]
                )
                null = np.asarray(
                    [_geometric_mean(list(value)) for value in null_components]
                )
                finite = np.isfinite(null)
                valid += finite
                exceed += finite & (null >= group["real_score"].to_numpy(dtype=float))
        for local, index in enumerate(indices):
            item = frame.loc[index]
            if int(item["node_count"]) < 3:
                score, reason = 0.0, "observed_no_multiedge_chain"
            elif not math.isfinite(float(item["real_score"])):
                score, reason = math.nan, "unobservable_chain_component"
            elif not sufficient_group:
                score, reason = math.nan, "insufficient_conditional_stratum"
            elif valid[local] < placebo.min_effective_permutations:
                score, reason = math.nan, "insufficient_effective_permutations"
            else:
                score = (float(valid[local]) - float(exceed[local])) / (
                    float(valid[local]) + 1.0
                )
                reason = ""
            rows.append(
                {
                    "schema_version": NONRANDOM_RUN_SCHEMA_VERSION,
                    "chain_id": str(item["chain_id"]),
                    "real_score": float(item["real_score"]),
                    "nonrandom_score": score,
                    "null_sample_count": int(valid[local]),
                    "failure_reason": reason,
                    "state_key": str(state_key),
                }
            )
    result = pd.DataFrame(rows).sort_values("chain_id", kind="mergesort").reset_index(drop=True)
    failures = result["failure_reason"].value_counts().to_dict()
    return NonrandomRunCalibration(
        results=result,
        manifest={
            "schema_version": NONRANDOM_RUN_SCHEMA_VERSION,
            "input_fingerprint": sufficient.fingerprint,
            "config_hash": placebo.config_hash,
            "seed": placebo.seed,
            "requested_permutations": placebo.permutations,
            "chain_rows": int(len(result)),
            "valid_score_rows": int(result["nonrandom_score"].notna().sum()),
            "failure_reasons": {str(key): int(value) for key, value in failures.items()},
            "return_labels_read": False,
        },
    )


def run_nonrandom_stage2_date(
    output_root: str | Path,
    date: str,
    *,
    catalog: PreregisterCatalog,
    config: NonrandomStage2Config,
    resume: bool,
    window_spec: FactorWindowSpec | None = None,
) -> tuple[Path, Path, bool]:
    """Atomically build one daily f48/f49 shard; return ``skipped`` last."""

    root = Path(output_root)
    day = str(date)
    _validate_catalog_window(catalog, window_spec)
    window_token = window_spec.output_token if window_spec is not None else None
    raw_path = formal_panel_shard_path(
        root,
        day,
        **({"window_token": window_token} if window_token else {}),
    )
    if not raw_path.exists():
        raise FileNotFoundError(f"raw formal panel shard is required: {raw_path}")
    raw = pd.read_parquet(raw_path)
    _reject_forbidden_columns(raw, label="raw formal panel")
    required = {"date", "code"}
    if not required.issubset(raw.columns) or raw.duplicated(["date", "code"]).any():
        raise ValueError("raw formal panel shard has invalid stock-day identity")
    raw = raw.loc[raw["date"].astype(str).eq(day)].copy()
    telemetry_path = validate_completed_raw_panel(
        root, day, raw, window_spec=window_spec
    )
    repost_spec = _specification(catalog, "f48_default_v1")
    run_spec = _specification(catalog, "f49_default_v1")
    codes = sorted(raw["code"].astype(str).str.zfill(6).unique())
    pair_candidate_contract = _pair_candidate_input_contract(
        root, codes, day, window_spec=window_spec
    )
    input_fingerprint = _input_fingerprint(
        raw_path,
        telemetry_path,
        _iter_nonrandom_inputs(root, codes, day, window_spec=window_spec),
        config.config_hash,
    )
    shard = formal_stage2_shard_path(
        root, NONRANDOM_PROCESSOR_ID, day, window_token=window_token
    )
    manifest_path = formal_stage2_manifest_path(
        root, NONRANDOM_PROCESSOR_ID, day, window_token=window_token
    )
    if resume and shard.exists() and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            manifest.get("schema_version") == NONRANDOM_STAGE2_SCHEMA_VERSION
            and manifest.get("input_fingerprint") == input_fingerprint
            and manifest.get("config_hash") == config.config_hash
            and manifest.get("pair_candidate_schema_version")
            == pair_candidate_contract["pair_candidate_schema_version"]
            and manifest.get("pair_candidate_fingerprint_version")
            == pair_candidate_contract["pair_candidate_fingerprint_version"]
            and all(
                manifest.get(key) == value
                for key, value in _window_manifest_fields(window_spec).items()
            )
        ):
            return shard, manifest_path, True
    rows: list[pd.DataFrame] = []
    stock_manifests: list[dict[str, object]] = []
    for code, sufficient, pairs in _iter_nonrandom_inputs(
        root, codes, day, window_spec=window_spec
    ):
        row, stock_manifest = build_nonrandom_stock_day(
            sufficient,
            pairs,
            repost_specification=repost_spec,
            run_specification=run_spec,
            config=config,
            date=day,
            code=code,
        )
        rows.append(row)
        stock_manifests.append(stock_manifest)
    panel = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
    panel = panel.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
    _atomic_write_parquet(panel, shard)
    _atomic_write_json(
        {
            "schema_version": NONRANDOM_STAGE2_SCHEMA_VERSION,
            "date": day,
            "input_fingerprint": input_fingerprint,
            "config_hash": config.config_hash,
            **pair_candidate_contract,
            "raw_panel_shard": str(raw_path),
            "stock_rows": int(len(panel)),
            "stock_manifests": stock_manifests,
            "l2_replay_count": 0,
            "return_labels_read": False,
            **_window_manifest_fields(window_spec),
        },
        manifest_path,
    )
    return shard, manifest_path, False


def _iter_nonrandom_inputs(
    root: Path,
    codes: Iterable[str],
    day: str,
    *,
    window_spec: FactorWindowSpec | None = None,
) -> Iterable[tuple[str, PlaceboSufficientArtifact, PairCandidateStore]]:
    window_token = window_spec.output_token if window_spec is not None else None
    for code in codes:
        sufficient = read_placebo_sufficient(
            formal_placebo_sufficient_root(
                root,
                code,
                day,
                **({"window_token": window_token} if window_token else {}),
            ),
            **({"window_spec": window_spec} if window_spec is not None else {}),
        )
        pairs = _read_pair_store(
            formal_pair_candidate_path(
                root,
                code,
                day,
                **({"window_token": window_token} if window_token else {}),
            )
        )
        try:
            yield code, sufficient, pairs
        finally:
            pairs.close(remove_owned_staging=False)


def _pair_candidate_input_contract(
    root: Path,
    codes: Iterable[str],
    day: str,
    *,
    window_spec: FactorWindowSpec | None = None,
) -> dict[str, str]:
    versions: set[str] = set()
    window_token = window_spec.output_token if window_spec is not None else None
    for code in codes:
        pair_path = formal_pair_candidate_path(
            root,
            code,
            day,
            **({"window_token": window_token} if window_token else {}),
        )
        if window_spec is not None:
            _validate_artifact_window(pair_path.parent, window_spec)
        store = _read_pair_store(pair_path)
        try:
            versions.add(store.schema_version)
        finally:
            store.close(remove_owned_staging=False)
    if versions == {PAIR_CANDIDATE_SCHEMA_VERSION}:
        return {
            "pair_candidate_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "pair_candidate_fingerprint_version": (
                PAIR_CANDIDATE_FINGERPRINT_VERSION_V2
            ),
        }
    if versions in (set(), {PAIR_CANDIDATE_SCHEMA_VERSION_V1}):
        return {
            "pair_candidate_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION_V1,
            "pair_candidate_fingerprint_version": "legacy_full_frame_v1",
        }
    raise ValueError(f"Stage 2 candidate inputs mix schema versions: {versions}")


def validate_completed_raw_panel(
    output_root: str | Path,
    date: str,
    raw_panel: pd.DataFrame,
    *,
    window_spec: FactorWindowSpec | None = None,
) -> Path:
    _reject_forbidden_columns(raw_panel, label="raw formal panel")
    telemetry_path = formal_panel_telemetry_path(
        output_root,
        str(date),
        **(
            {"window_token": window_spec.output_token}
            if window_spec is not None
            else {}
        ),
    )
    if not telemetry_path.exists():
        raise FileNotFoundError(
            f"completed raw formal panel telemetry is required: {telemetry_path}"
        )
    telemetry = json.loads(telemetry_path.read_text(encoding="utf-8"))
    codes = sorted(raw_panel["code"].astype(str).str.zfill(6).unique())
    if (
        telemetry.get("date") != str(date)
        or telemetry.get("expected_codes") != codes
        or int(telemetry.get("output_rows", -1)) != len(codes)
    ):
        raise ValueError("raw formal panel telemetry does not certify a complete daily shard")
    if window_spec is not None and any(
        telemetry.get(key) != value
        for key, value in _window_manifest_fields(window_spec).items()
    ):
        raise ValueError("raw formal panel telemetry window identity mismatch")
    return telemetry_path


def _window_manifest_fields(
    window_spec: FactorWindowSpec | None,
) -> dict[str, str]:
    if window_spec is None:
        return {}
    if not isinstance(window_spec, FactorWindowSpec):
        raise TypeError("window_spec must be a FactorWindowSpec")
    return {
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
    }


def _validate_catalog_window(
    catalog: PreregisterCatalog,
    window_spec: FactorWindowSpec | None,
) -> None:
    if window_spec is not None and catalog.window_spec != window_spec:
        raise ValueError("stage-2 catalog window_spec mismatch")


def _validate_artifact_window(
    artifact_root: Path,
    window_spec: FactorWindowSpec,
) -> None:
    manifest_path = artifact_root / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(
            f"windowed stage-2 input is missing artifact manifest: {artifact_root}"
        )
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    metadata = payload.get("metadata")
    if not isinstance(metadata, Mapping):
        raise ValueError("windowed stage-2 artifact metadata is missing")
    expected = _window_manifest_fields(window_spec)
    if any(metadata.get(key) != value for key, value in expected.items()):
        raise ValueError("stage-2 pair artifact window identity mismatch")
    if metadata.get("return_labels_read") is not False:
        raise ValueError("stage-2 pair artifact must declare return_labels_read=false")


def _read_pair_store(path: Path) -> PairCandidateStore:
    artifact_root = path.parent
    source = artifact_root if (artifact_root / "manifest.json").is_file() else path
    return read_pair_candidate_store(source)


def _reject_forbidden_columns(frame: pd.DataFrame, *, label: str) -> None:
    forbidden = sorted(
        column for column in frame.columns if _FORBIDDEN_COLUMN.search(str(column))
    )
    if forbidden:
        raise ValueError(
            f"{label} contains forbidden outcome/future columns: {forbidden}"
        )


def _specification(
    catalog: PreregisterCatalog, specification_id: str
) -> RegisteredSpecification:
    matches = [
        value
        for value in catalog.specifications
        if value.specification_id == specification_id
    ]
    if len(matches) != 1:
        raise ValueError(f"expected one {specification_id} specification")
    return matches[0]


def _resolved_parameters(specification: RegisteredSpecification) -> ScoreParameters:
    if specification.pending_calibration:
        raise ValueError(
            f"{specification.specification_id} has pending calibration; freeze parameters first"
        )
    return ScoreParameters.from_mapping(
        specification.parameters,
        registered_scale=specification.scale,
        registered_sequence=specification.sequence,
        registered_matching=specification.matching,
        registered_calibration=specification.calibration,
        registered_logic=specification.logic,
    )


def _score_edges(
    candidates: pd.DataFrame | PairCandidateStore,
    params: ScoreParameters,
) -> pd.DataFrame:
    if isinstance(candidates, PairCandidateStore):
        if params.matching != "match_local_best":
            raise ValueError(
                "streamed Stage 2 pair scoring requires match_local_best"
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


def _link_config(params: ScoreParameters) -> LinkScoringConfig:
    return LinkScoringConfig(
        theta_wall_seconds=params.theta_wall_seconds,
        theta_events=params.theta_events,
        theta_qty=params.theta_qty,
        theta_price=params.theta_price,
        p=params.p,
        w_t=params.w_t,
        w_q=params.w_q,
        w_p=params.w_p,
        sequence=params.sequence,
        include_price=True,
    )


def _chain_artifact_from_sufficient(
    artifact: PlaceboSufficientArtifact,
    edges: pd.DataFrame,
    *,
    matching: str,
) -> ChainArtifact:
    lifecycle = artifact.orders.loc[
        :,
        [
            "date",
            "code",
            "order_id",
            "submit_seq",
            "submit_ts",
            "side",
            "submit_price_tick",
            "submit_qty",
            "traded_qty",
            "terminal_ts",
        ],
    ].copy()
    event_prestate = artifact.orders.loc[
        :,
        [
            "order_id",
            "submit_seq",
            "submit_ts",
            "best_bid_tick_pre",
            "best_ask_tick_pre",
        ],
    ].rename(
        columns={
            "order_id": "action_order_id",
            "submit_seq": "seq",
            "submit_ts": "ts",
        }
    )
    event_prestate["event_leg"] = "order"
    return build_order_chains(lifecycle, event_prestate, edges, matching=matching)


def _repost_order_scores(
    artifact: PlaceboSufficientArtifact, results: pd.DataFrame
) -> tuple[pd.Series, pd.Series]:
    scores = pd.Series(
        0.0, index=artifact.orders["order_id"].astype(int), dtype="float64"
    )
    scores.index.name = "order_id"
    anchors = pd.Series(pd.NaT, index=scores.index, dtype="datetime64[ns]")
    anchor_index = artifact.anchors.set_index(
        ["channel_no", "cancel_order_id", "cancel_seq"]
    )
    for row in results.itertuples(index=False):
        key = (int(row.channel_no), int(row.cancel_order_id), int(row.cancel_seq))
        anchor = pd.Timestamp(anchor_index.loc[key, "cancel_ts"])
        ids = [int(row.cancel_order_id)]
        if int(row.replacement_order_id) >= 0:
            ids.append(int(row.replacement_order_id))
        for order_id in ids:
            if order_id not in scores.index:
                continue
            if pd.isna(row.nonrandom_score):
                scores.loc[order_id] = math.nan
            elif not pd.isna(scores.loc[order_id]):
                scores.loc[order_id] = max(
                    float(scores.loc[order_id]), float(row.nonrandom_score)
                )
            anchors.loc[order_id] = anchor
    return scores, anchors


def _run_order_scores(
    sufficient: PlaceboSufficientArtifact,
    artifact: ChainArtifact,
    results: pd.DataFrame,
) -> tuple[pd.Series, pd.Series]:
    scores = pd.Series(
        0.0, index=sufficient.orders["order_id"].astype(int), dtype="float64"
    )
    scores.index.name = "order_id"
    anchors = pd.Series(pd.NaT, index=scores.index, dtype="datetime64[ns]")
    result_by_chain = results.set_index("chain_id") if not results.empty else None
    for chain in artifact.chains.itertuples(index=False):
        if result_by_chain is None or str(chain.chain_id) not in result_by_chain.index:
            continue
        value = result_by_chain.loc[str(chain.chain_id), "nonrandom_score"]
        for order_id in chain.order_ids:
            scores.loc[int(order_id)] = float(value) if not pd.isna(value) else math.nan
            anchors.loc[int(order_id)] = pd.Timestamp(chain.chain_end_ts)
    return scores, anchors


def _aggregate(
    artifact: PlaceboSufficientArtifact,
    scores: pd.Series,
    anchors: pd.Series,
    specification: RegisteredSpecification,
    params: ScoreParameters,
    config: NonrandomStage2Config,
) -> dict[str, float]:
    lifecycle = artifact.orders.loc[
        :,
        [
            "order_id",
            "submit_qty",
            "amount_reference_price_tick_pre",
            "count_eligible_pre",
            "qty_eligible_pre",
            "amount_eligible_pre",
            "observable_for_lifecycle",
        ],
    ].copy()
    horizon = HorizonSpec(
        logic=specification.specification_id,
        anchor_column="stage2_anchor_ts",
        theta_wall_seconds=params.theta_wall_seconds,
        p=params.p,
        kernel_floor=config.kernel_floor,
    )
    lifecycle[horizon.observable_column] = lifecycle["order_id"].map(
        factor_observability(anchors, horizon)
    )
    result = aggregate_order_scores(
        lifecycle,
        scores,
        observable_column=horizon.observable_column,
        coverage_thresholds=config.coverage_thresholds,
        price_tick_scale=config.price_tick_scale,
    ).as_dict()
    share = {"count": "share_count", "qty": "share_qty", "amount": "share_amount"}
    return {
        column: float(result[share[aggregation]])
        for aggregation, column in specification.formal_columns.items()
    }


def _artifact_identity(artifact: PlaceboSufficientArtifact) -> tuple[str, str]:
    frames = [value for value in (artifact.anchors, artifact.orders) if not value.empty]
    if not frames:
        raise ValueError("stage-2 sufficient artifact has no stock-day identity")
    identity = pd.concat(
        [value.loc[:, ["date", "code"]] for value in frames], ignore_index=True
    ).drop_duplicates()
    if len(identity) != 1:
        raise ValueError("stage-2 sufficient artifact contains multiple stock-days")
    return str(identity.iloc[0]["date"]), str(identity.iloc[0]["code"]).zfill(6)


def _geometric_mean(values: list[float]) -> float:
    numbers = [float(value) for value in values]
    if not numbers or any(not math.isfinite(value) or value < 0.0 for value in numbers):
        return math.nan
    if any(value == 0.0 for value in numbers):
        return 0.0
    return math.exp(sum(math.log(value) for value in numbers) / len(numbers))


def _input_fingerprint(
    raw_path: Path,
    telemetry_path: Path,
    inputs: Iterable[
        tuple[str, PlaceboSufficientArtifact, pd.DataFrame | PairCandidateStore]
    ],
    config_hash: str,
) -> str:
    payload = hashlib.sha256()
    payload.update(raw_path.read_bytes())
    payload.update(telemetry_path.read_bytes())
    payload.update(config_hash.encode("utf-8"))
    for code, artifact, pairs in inputs:
        payload.update(code.encode("utf-8"))
        payload.update(artifact.fingerprint.encode("utf-8"))
        update_pair_candidate_fingerprint(payload, pairs)
    return payload.hexdigest()


def _mapping_hash(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_formal_scores(frame: pd.DataFrame, columns: Iterable[str]) -> None:
    for column in columns:
        values = pd.to_numeric(frame[column], errors="coerce")
        invalid = values.notna() & ~values.between(0.0, 1.0, inclusive="both")
        if invalid.any():
            raise ValueError(f"stage-2 formal score outside [0,1]: {column}")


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
