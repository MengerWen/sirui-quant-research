"""Resolve an immutable formal preregister or a study-specific overlay."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass, replace
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
from types import MappingProxyType
from typing import Mapping, Sequence

import yaml

from ..cancel_phase_registry import load_cancel_phase_only_registry, CancelPhaseFactorSpec, render_cancel_phase_column, validate_cancel_phase_declaration
from ..formal_consensus import FORMAL_SCORER_MEMBER_ORDER, FrozenConsensusCalibration

from ..formal_naming import render_formal_column_for_window


STUDY_ACTIVE_STATUSES = frozenset({"preregistered", "running", "retained"})
COUNT_PROXY_SCHEMA_VERSION = "open5m-count-proxy-registry-v2"
COUNT_PROXY_REAL_DATA_SCHEMA_VERSION = "open5m-count-proxy-registry-v4"
COUNT_PROXY_RAW_BANK_SCHEMA_VERSION = "open5m-count-proxy-registry-v5"
COUNT_PROXY_PROJECTIONS = ("total", "buy", "sell", "net", "absnet")


@lru_cache(maxsize=16)
def _parsed_yaml(content: str):
    """按内容复用解析；调用方复制后再合并，文件更新不会命中旧配置。"""
    return yaml.load(content, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))


def load_yaml_document(path: str | Path):
    """Read a fresh document through the shared content-bound safe parser."""
    return deepcopy(_parsed_yaml(Path(path).read_text(encoding="utf-8")))


@dataclass(frozen=True)
class FrozenConsensusCalibrationBinding:
    bundle_path: str
    bundle_root_env: str
    bundle_sha256: str

    @classmethod
    def from_mapping(
        cls, raw: Mapping[str, object]
    ) -> "FrozenConsensusCalibrationBinding":
        if str(raw.get("schema_version", "")) != (
            "open5m-real-data-consensus-calibration-binding-v1"
        ):
            raise ValueError("consensus calibration binding schema mismatch")
        path = _required_string(raw, "bundle_path")
        if Path(path).is_absolute() or ".." in Path(path).parts:
            raise ValueError("consensus calibration bundle_path must be a safe relative path")
        root_env = _required_string(raw, "bundle_root_env")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", root_env):
            raise ValueError("consensus calibration bundle_root_env is invalid")
        bundle_sha256 = _required_string(raw, "bundle_sha256")
        if bundle_sha256 != "pending_full_run" and not re.fullmatch(
            r"[0-9a-f]{64}", bundle_sha256
        ):
            raise ValueError(
                "consensus calibration bundle_sha256 must be pending_full_run or SHA-256"
            )
        return cls(
            bundle_path=path,
            bundle_root_env=root_env,
            bundle_sha256=bundle_sha256,
        )

    def resolve(self) -> FrozenConsensusCalibration:
        import os

        if self.bundle_sha256 == "pending_full_run":
            raise ValueError("approved consensus calibration bundle hash is not frozen")
        root = os.environ.get(self.bundle_root_env)
        if not root:
            raise ValueError(
                f"consensus calibration requires environment {self.bundle_root_env}"
            )
        path = (Path(root).expanduser().resolve() / self.bundle_path).resolve()
        expected_root = Path(root).expanduser().resolve()
        if path != expected_root and expected_root not in path.parents:
            raise ValueError("consensus calibration bundle escapes its configured root")
        if not path.is_file():
            raise ValueError(f"approved consensus calibration bundle is missing: {path}")
        actual_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual_sha256 != self.bundle_sha256:
            raise ValueError("approved consensus calibration bundle hash mismatch")
        raw = deepcopy(_parsed_yaml(path.read_text(encoding="utf-8")))
        if not isinstance(raw, Mapping):
            raise ValueError("approved consensus calibration bundle must be a mapping")
        return FrozenConsensusCalibration.from_mapping(
            raw, available_scorers=FORMAL_SCORER_MEMBER_ORDER
        )


@dataclass(frozen=True)
class StudyRegistrySelection:
    """Deterministic base/study inventory split for one preregister overlay."""

    base_active_records: tuple[dict[str, object], ...]
    active_records: tuple[dict[str, object], ...]
    excluded_records: tuple[dict[str, object], ...]
    excluded_base_factor_ids: tuple[str, ...]
    excluded_record_ids: tuple[str, ...]
    exclusion_reason: str
    expected_base_active_records: int
    expected_study_active_records: int

    @property
    def expected_excluded_records(self) -> int:
        return self.expected_base_active_records - self.expected_study_active_records

    @property
    def active_parameter_set_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted({str(row["params_set_id"]) for row in self.active_records})
        )

    @property
    def active_specification_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted({str(row["specification_id"]) for row in self.active_records})
        )


@dataclass(frozen=True)
class StudyScopeInventory:
    """Record and evaluation-bundle inventory after applying the study scope."""

    base_active_records: int
    factor_exclusion_records: int
    factor_excluded_record_ids: tuple[str, ...]
    scope_filtered_records: tuple[dict[str, object], ...]
    study_active_records: tuple[dict[str, object], ...]
    active_evaluation_ids: tuple[str, ...]
    active_window_tokens: tuple[str, ...]
    scope_filtered_evaluation_ids: tuple[str, ...]
    scope_filtered_evaluation_bundles: int

    @property
    def final_study_active_records(self) -> int:
        return len(self.study_active_records)

    @property
    def final_evaluation_bundle_count(self) -> int:
        return self.final_study_active_records * len(self.active_evaluation_ids)

    @property
    def final_notebook_count(self) -> int:
        return self.final_study_active_records


@dataclass(frozen=True)
class CountProxyRegistry:
    """Expanded immutable contract for the Open5m count-only proxy bank."""

    path: Path
    factor_window_id: str
    factor_window_token: str
    label_family_id: str
    evaluation_id: str
    return_column: str
    aggregation_scope: tuple[str, ...]
    denominator: str
    projections: tuple[str, ...]
    source_projections: Mapping[str, tuple[str, ...]]
    scorers: tuple[str, ...]
    diagnostics: tuple[str, ...]
    consensus: tuple[str, ...]
    contexts: tuple[str, ...]
    window_states: tuple[str, ...]
    purposes: tuple[str, ...]
    consensus_factor_ids: tuple[str, ...]
    consensus_calibration: FrozenConsensusCalibration | None
    consensus_calibration_binding: FrozenConsensusCalibrationBinding | None
    context_factor_ids: tuple[str, ...]
    window_state_factor_ids: tuple[str, ...]
    purpose_factor_ids: tuple[str, ...]
    cancel_phase_specs: tuple[CancelPhaseFactorSpec, ...]
    source_records: Mapping[str, str]
    diagnostic_source_records: Mapping[str, str]
    formal_factor_ids: tuple[str, ...]
    diagnostic_factor_ids: tuple[str, ...]
    manifest: tuple[Mapping[str, object], ...]
    registry_hash: str
    schema_version: str = COUNT_PROXY_SCHEMA_VERSION

    @property
    def factor_ids(self) -> tuple[str, ...]:
        return (*self.formal_factor_ids, *self.diagnostic_factor_ids)


def require_approved_formal_registry(
    registry: CountProxyRegistry,
    *,
    allow_unapproved_research_canary: bool = False,
) -> None:
    """Keep an explicitly unapproved calibration out of formal publication."""

    calibration = registry.consensus_calibration
    binding = registry.consensus_calibration_binding
    if binding is not None:
        calibration = binding.resolve()
    if calibration is None or not calibration.unapproved_default:
        if calibration is not None:
            return
        if binding is None:
            return
    if (
        allow_unapproved_research_canary
        and calibration.calibration_status == "research_canary"
    ):
        return
    raise ValueError(
        "count proxy registry contains an unapproved research canary; "
        "formal evaluation and publication require an approved registry"
    )


@lru_cache(maxsize=16)
def _count_proxy_json_hash(content):
    return hashlib.sha256(yaml.safe_dump(json.loads(content),
        allow_unicode=True, sort_keys=True).encode("utf-8")).hexdigest()


def _count_proxy_registry_hash(payload):
    """复用同一规范内容的 YAML 身份；保留别名及非 JSON 类型的原合同。"""
    seen = set()
    def native(value):
        if type(value) in (dict, list):
            if id(value) in seen:
                return False
            seen.add(id(value))
            return (all(type(key) is str and native(item) for key, item in value.items())
                if type(value) is dict else all(native(item) for item in value))
        return type(value) in (str, int, float, bool, type(None))
    if native(payload):
        return _count_proxy_json_hash(json.dumps(payload, ensure_ascii=False,
            sort_keys=True, separators=(",", ":")))
    return hashlib.sha256(yaml.safe_dump(payload, allow_unicode=True,
        sort_keys=True).encode("utf-8")).hexdigest()


def preregister_file_identity(path: str | Path, *, _seen=frozenset()):
    """Bind validation to every overlay dependency, including same-size edits."""
    source = Path(path).expanduser().resolve()
    if source in _seen:
        raise ValueError(f"formal preregister overlay cycle: {source}")
    content = source.read_bytes()
    raw = _parsed_yaml(content.decode('utf-8'))
    identity = ((str(source), hashlib.sha256(content).hexdigest()),)
    if not isinstance(raw, Mapping) or raw.get('base_registry') is None:
        return identity
    base = raw['base_registry']
    if not isinstance(base, str) or not base.strip():
        raise ValueError('base_registry must be a non-empty relative path')
    if Path(base).is_absolute():
        raise ValueError('base_registry must be relative to the overlay')
    return identity + preregister_file_identity(source.parent / base, _seen=_seen | {source})


def _copy_registration(value):
    if isinstance(value, Mapping):
        copied = {key: _copy_registration(item) for key, item in value.items()}
        return MappingProxyType(copied) if isinstance(value, MappingProxyType) else copied
    if is_dataclass(value) and not isinstance(value, type):
        return replace(value, **{item.name: _copy_registration(getattr(value, item.name))
                                 for item in fields(value)})
    if isinstance(value, tuple):
        return tuple(_copy_registration(item) for item in value)
    if isinstance(value, list):
        return [_copy_registration(item) for item in value]
    return deepcopy(value)


def load_count_proxy_registry(path: str | Path, *, historical_registration=False) -> CountProxyRegistry:
    source = Path(path).expanduser().resolve()
    identity = preregister_file_identity(source)
    return _copy_registration(_validated_count_proxy_registry(source, identity, historical_registration))


@lru_cache(maxsize=16)
def _validated_count_proxy_registry(source, identity, historical_registration):
    result = _expand_count_proxy_registry(source, historical_registration=historical_registration)
    if preregister_file_identity(source) != identity:
        raise ValueError('formal preregister changed during validation')
    return result


def _expand_count_proxy_registry(path: str | Path, *, historical_registration=False) -> CountProxyRegistry:
    """Load and expand one versioned Open5m count-proxy declaration."""

    source = Path(path).expanduser().resolve()
    document = load_preregister_document(source)
    if not historical_registration and any(row.get('specification_id') in ('f26_default_v2', 'f27_default_v2')
            for row in document['records']):
        raise ValueError('已否决：2026-10-26 G3；v6 登记仅供显式历史复现')
    raw = document.get("count_proxy_registry")
    if not isinstance(raw, Mapping):
        raise ValueError("count_proxy_registry must be a mapping")
    schema_version = str(raw.get("schema_version", ""))
    if schema_version not in {
        COUNT_PROXY_SCHEMA_VERSION,
        "open5m-count-proxy-registry-v3",
        COUNT_PROXY_REAL_DATA_SCHEMA_VERSION,
        COUNT_PROXY_RAW_BANK_SCHEMA_VERSION,
    }:
        raise ValueError(
            "count_proxy_registry.schema_version must be a supported v2/v3 contract"
        )
    identity = _required_mapping(raw, "identity")
    raw_bank = schema_version == COUNT_PROXY_RAW_BANK_SCHEMA_VERSION
    aggregation_scope = _string_tuple(
        document.get("aggregation_scope"), "aggregation_scope"
    )
    if aggregation_scope != ("count",):
        raise ValueError("count proxy aggregation_scope must be exactly [count]")
    denominator = str(document.get("denominator", "")).strip()
    if denominator != "all_valid_deduplicated_new_orders":
        raise ValueError("count proxy denominator contract mismatch")
    projections = _string_tuple(raw.get("projections"), "projections")
    if projections != (("buy", "sell") if raw_bank else COUNT_PROXY_PROJECTIONS):
        raise ValueError("count proxy projections must be total/buy/sell/net/absnet")

    source_records = _string_mapping(raw.get("source_records"), "source_records")
    diagnostic_sources = _string_mapping(
        raw.get("diagnostic_source_records"), "diagnostic_source_records"
    )
    scorers = tuple(source_records)
    diagnostics = tuple(diagnostic_sources)
    source_projection_raw = raw.get("source_projections", {})
    if not isinstance(source_projection_raw, Mapping):
        raise ValueError("source_projections must be a mapping")
    unknown_projection_sources = sorted(set(source_projection_raw).difference(scorers))
    if unknown_projection_sources:
        raise ValueError(
            "source_projections contains unknown scorers: "
            + ", ".join(unknown_projection_sources)
        )
    source_projections = {
        scorer: _string_tuple(
            source_projection_raw.get(scorer, projections),
            f"source_projections.{scorer}",
        )
        for scorer in scorers
    }
    for scorer, selected in source_projections.items():
        if any(value not in projections for value in selected):
            raise ValueError(
                f"source projections for {scorer} must be drawn from {projections}"
            )
    consensus, consensus_factor_ids = _numbered_definitions(
        raw.get("consensus"),
        "consensus",
        start=54,
        layer="L2",
        contiguous=(schema_version == COUNT_PROXY_SCHEMA_VERSION),
    )
    contexts, context_factor_ids = _numbered_definitions(
        raw.get("contexts"), "contexts", start=58, layer="L3"
    )
    states, state_factor_ids = _numbered_definitions(
        raw.get("window_states"), "window_states", start=86, layer="L4", contiguous=not raw_bank
    )
    purposes, purpose_factor_ids = _numbered_definitions(
        raw.get("purposes"), "purposes", start=98, layer="L5", contiguous=not raw_bank
    )
    expected_scorers = (
        (*FORMAL_SCORER_MEMBER_ORDER, "f02_cfrac_c", "f04_fastcancel_3s_c") if raw_bank else FORMAL_SCORER_MEMBER_ORDER
        if schema_version in (COUNT_PROXY_REAL_DATA_SCHEMA_VERSION, COUNT_PROXY_RAW_BANK_SCHEMA_VERSION)
        else None
    )
    if (
        (expected_scorers is not None and scorers != expected_scorers)
        or (expected_scorers is None and len(scorers) != 50)
        or len(diagnostics) != (4 if raw_bank else 5)
    ):
        required = "the final 63-member order" if expected_scorers is not None else "50 formal"
        raise ValueError(
            f"count proxy source inventory must be {required} + 5 diagnostic"
        )
    if schema_version == COUNT_PROXY_REAL_DATA_SCHEMA_VERSION:
        response_members = {
            scorer
            for scorer in FORMAL_SCORER_MEMBER_ORDER
            if scorer.endswith(("_eventmatch_c", "_targetrepair_c"))
        }
        if len(response_members) != 21:
            raise RuntimeError("formal response member inventory must contain 21 templates")
        invalid_response_projections = {
            scorer: selected
            for scorer, selected in source_projections.items()
            if (
                selected != (("buy", "sell") if scorer in response_members else projections)
            )
        }
        if invalid_response_projections:
            raise ValueError(
                "v4 source projections must be buy/sell for the 21 response templates "
                "and all five directions for every other scorer"
            )
    if len(contexts) != 28 or len(states) != 12 or len(purposes) != (33 if raw_bank else 36):
        raise ValueError("count proxy context/state/purpose inventory mismatch")
    expected_consensus_count = 4 if schema_version == COUNT_PROXY_SCHEMA_VERSION or raw_bank else 5
    if len(consensus) != expected_consensus_count:
        raise ValueError(
            f"count proxy consensus inventory must contain {expected_consensus_count} factors"
        )
    calibration_raw = raw.get("consensus_calibration")
    if schema_version == COUNT_PROXY_SCHEMA_VERSION or raw_bank:
        if calibration_raw is not None:
            raise ValueError("the v2 proxy registry cannot bind a Scheme-B calibration")
        consensus_calibration = None
        consensus_calibration_binding = None
    elif schema_version == COUNT_PROXY_REAL_DATA_SCHEMA_VERSION:
        if not isinstance(calibration_raw, Mapping):
            raise ValueError("the v4 proxy registry requires consensus_calibration binding")
        consensus_calibration_binding = FrozenConsensusCalibrationBinding.from_mapping(
            calibration_raw
        )
        consensus_calibration = None
    else:
        if not isinstance(calibration_raw, Mapping):
            raise ValueError("the v3 proxy registry requires consensus_calibration")
        consensus_calibration = FrozenConsensusCalibration.from_mapping(
            calibration_raw,
            available_scorers=scorers,
        )
        consensus_calibration_binding = None

    records = document.get("records")
    if not isinstance(records, list):
        raise ValueError("count proxy base preregister records must be a list")
    record_by_id = {
        str(row.get("record_id", "")): row
        for row in records
        if isinstance(row, Mapping)
    }
    selected_record_ids = (*source_records.values(), *diagnostic_sources.values())
    if len(set(selected_record_ids)) != len(scorers) + len(diagnostics):
        raise ValueError("count proxy source record ids must be unique")
    for record_id in selected_record_ids:
        row = record_by_id.get(record_id)
        if row is None:
            raise ValueError(f"count proxy source record does not exist: {record_id}")
        if _record_aggregation(row) != "count":
            raise ValueError(f"count proxy source record is not count-only: {record_id}")

    window = str(identity.get("factor_window_token", "")).strip()
    suffix = f"__den_all_orders__{window}"
    manifest: list[dict[str, object]] = []
    for scorer in scorers:
        source_record_id = source_records[scorer]
        source_record = record_by_id[source_record_id]
        source_factor_id = _annotated_source_factor_id(
            scorer, str(source_record["base_factor_id"])
        )
        if source_record['base_factor_id'] in ('f26','f27') and source_record.get('score_version') == 'score_v2':
            source_factor_id += '__score_v2'
        for projection in source_projections[scorer]:
            manifest.append(
                {
                    "factor_id": f"{source_factor_id}__side_{projection}{suffix}",
                    "kind": "base_scorer_projection",
                    "layer": "L1",
                    "logical_factor_id": str(source_record["base_factor_id"]),
                    "source_scorer": scorer,
                    "source_record_id": source_record_id,
                    "source_specification_id": str(source_record["specification_id"]),
                    "projection": projection,
                    "denominator": denominator,
                }
            )
    for component_id, numbered_id in zip(
        consensus, consensus_factor_ids, strict=True
    ):
        definition = next(
            item
            for item in raw["consensus"]
            if isinstance(item, Mapping) and item.get("id") == component_id
        )
        manifest.append(
            {
                "factor_id": f"{numbered_id}{suffix}",
                "kind": "continuous_consensus",
                "layer": "L2",
                "logical_factor_id": numbered_id,
                "component_id": component_id,
                "source_scorer": "L/P/C/R",
                "projection": "total",
                "denominator": denominator,
                "definition": str(definition.get("definition", "legacy_v2")),
                "value_range": list(definition.get("value_range", [0.0, 1.0])),
                "consensus_calibration_sha256": (
                    consensus_calibration.bundle_hash
                    if consensus_calibration is not None
                    else (
                        consensus_calibration_binding.bundle_sha256
                        if consensus_calibration_binding is not None
                        else ""
                    )
                ),
            }
        )
    for context_id, numbered_id in zip(contexts, context_factor_ids, strict=True):
        for projection in projections:
            manifest.append(
                {
                    "factor_id": f"{numbered_id}__side_{projection}{suffix}",
                    "kind": "order_context_interaction",
                    "layer": "L3",
                    "logical_factor_id": numbered_id,
                    "source_scorer": "algo_union",
                    "context": context_id,
                    "projection": projection,
                    "denominator": denominator,
                }
            )
    for state_id, numbered_id in zip(states, state_factor_ids, strict=True):
        for projection in projections:
            manifest.append(
                {
                    "factor_id": f"{numbered_id}__side_{projection}{suffix}",
                    "kind": "window_state_interaction",
                    "layer": "L4",
                    "logical_factor_id": numbered_id,
                    "source_scorer": "algo_union",
                    "context": state_id,
                    "projection": projection,
                    "denominator": denominator,
                }
            )
    for purpose_id, numbered_id in zip(purposes, purpose_factor_ids, strict=True):
        manifest.append(
            {
                "factor_id": f"{numbered_id}{suffix}",
                "kind": "algorithm_purpose",
                "layer": "L5",
                "logical_factor_id": numbered_id,
                "component_id": purpose_id,
                "source_scorer": "algo_union_and_mechanism_families",
                "projection": "purpose_specific",
                "denominator": denominator,
            }
        )
    if raw_bank:
        directional_manifest = []
        for item in manifest:
            if item["kind"] in ("continuous_consensus", "algorithm_purpose"):
                directional_manifest.extend({**item, "factor_id": item["factor_id"].replace(suffix, f"__side_{side}{suffix}"), "projection": side} for side in projections)
            else:
                directional_manifest.append(item)
        manifest = directional_manifest
    base_formal_count = len(manifest)
    cancel_phase_raw = document.get("cancel_phase_registry")
    if cancel_phase_raw is None:
        cancel_phase_specs: tuple[CancelPhaseFactorSpec, ...] = ()
    else:
        if schema_version != "open5m-count-proxy-registry-v3":
            raise ValueError("cancel phase overlay requires the v3 count proxy registry")
        if not isinstance(cancel_phase_raw, Mapping):
            raise ValueError("cancel_phase_registry must be a mapping")
        cancel_phase_specs = validate_cancel_phase_declaration(cancel_phase_raw)
        base_logical_ids = {str(item["logical_factor_id"]) for item in manifest}
        phase_family_ids = {spec.family_id for spec in cancel_phase_specs}
        if base_logical_ids.intersection(phase_family_ids):
            raise ValueError("cancel phase family id conflicts with the base registry")
        manifest.extend(
            {
                "factor_id": render_cancel_phase_column(spec),
                "kind": "cancel_phase_factor",
                "layer": "cancel_phase_v1",
                "logical_factor_id": spec.family_id,
                "age": spec.age_token,
                "period_ms": spec.period_ms,
                "kernel": spec.kernel,
                "projection": "total",
                "denominator": spec.denominator,
                "window": spec.window_token,
            }
            for spec in cancel_phase_specs
        )
    formal_count = len(manifest)
    for diagnostic in diagnostics:
        source_record_id = diagnostic_sources[diagnostic]
        source_record = record_by_id[source_record_id]
        source_factor_id = _annotated_source_factor_id(
            diagnostic, str(source_record["base_factor_id"])
        )
        manifest.append(
            {
                "factor_id": f"{source_factor_id}__status_diagnostic{suffix}",
                "kind": "market_behavior_diagnostic",
                "layer": "L1_diagnostic",
                "logical_factor_id": str(source_record["base_factor_id"]),
                "source_scorer": diagnostic,
                "source_record_id": source_record_id,
                "source_specification_id": str(source_record["specification_id"]),
                "projection": "total",
                "denominator": denominator,
            }
        )
    factor_ids = tuple(str(item["factor_id"]) for item in manifest)
    output_contract = _required_mapping(raw, "output_contract")
    expected_base_formal = _expected_count(
        output_contract, "formal_candidates", base_formal_count
    )
    expected_diagnostics = _expected_count(
        output_contract, "diagnostics", len(diagnostics)
    )
    expected_base_total = _expected_count(
        output_contract, "total_columns", base_formal_count + len(diagnostics)
    )
    if (
        base_formal_count != expected_base_formal
        or len(diagnostics) != expected_diagnostics
        or base_formal_count + len(diagnostics) != expected_base_total
        or len(set(factor_ids)) != len(factor_ids)
    ):
        raise ValueError("expanded count proxy manifest differs from its output contract")
    if cancel_phase_raw is not None:
        phase_contract = _required_mapping(cancel_phase_raw, "output_contract")
        expected_values = {
            "legacy_formal_candidates": base_formal_count,
            "cancel_phase_formal_candidates": len(cancel_phase_specs),
            "formal_candidates": formal_count,
            "diagnostics": len(diagnostics),
            "total_columns": len(factor_ids),
            "block_columns": 64,
        }
        for key, actual in expected_values.items():
            if _expected_count(phase_contract, key, actual) != actual:
                raise ValueError(f"cancel phase output contract mismatch: {key}")
    if any("__qty" in value or "__amount" in value for value in factor_ids):
        raise ValueError("count proxy factor ids cannot contain qty/amount aggregations")
    if not historical_registration:
        from ..formal_definition_versions import version_manifest
        version_manifest(manifest)
    digest = _count_proxy_registry_hash(
        {
            "contract": dict(raw),
            "cancel_phase_contract": (
                dict(cancel_phase_raw) if cancel_phase_raw is not None else None
            ),
            "base_registry_sha256": str(document.get("base_registry_sha256", "")),
            "manifest": manifest,
        })
    return CountProxyRegistry(
        path=source,
        factor_window_id=_required_string(identity, "factor_window_id"),
        factor_window_token=window,
        label_family_id=_required_string(identity, "label_family_id"),
        evaluation_id=_required_string(identity, "evaluation_id"),
        return_column=_required_string(identity, "return_column"),
        aggregation_scope=aggregation_scope,
        denominator=denominator,
        projections=projections,
        source_projections=MappingProxyType(dict(source_projections)),
        scorers=scorers,
        diagnostics=diagnostics,
        consensus=consensus,
        contexts=contexts,
        window_states=states,
        purposes=purposes,
        consensus_factor_ids=consensus_factor_ids,
        consensus_calibration=consensus_calibration,
        consensus_calibration_binding=consensus_calibration_binding,
        context_factor_ids=context_factor_ids,
        window_state_factor_ids=state_factor_ids,
        purpose_factor_ids=purpose_factor_ids,
        cancel_phase_specs=cancel_phase_specs,
        source_records=MappingProxyType(dict(source_records)),
        diagnostic_source_records=MappingProxyType(dict(diagnostic_sources)),
        formal_factor_ids=factor_ids[:formal_count],
        diagnostic_factor_ids=factor_ids[formal_count:],
        manifest=tuple(MappingProxyType(dict(item)) for item in manifest),
        registry_hash=digest,
        schema_version=schema_version,
    )


def study_scope_inventory(
    document: Mapping[str, object],
    *,
    active_evaluation_ids: tuple[str, ...],
    active_window_tokens: tuple[str, ...],
    reference_evaluation_ids: tuple[str, ...] = (),
) -> StudyScopeInventory:
    """Derive final records from base registry, exclusions, and renderable windows."""

    if not active_evaluation_ids or len(set(active_evaluation_ids)) != len(
        active_evaluation_ids
    ):
        raise ValueError("active_evaluation_ids must be non-empty and unique")
    if not active_window_tokens or len(set(active_window_tokens)) != len(
        active_window_tokens
    ):
        raise ValueError("active_window_tokens must be non-empty and unique")
    selection = select_study_registry(document)
    retained: list[dict[str, object]] = []
    scope_filtered: list[dict[str, object]] = []
    for row in selection.active_records:
        formal_column = str(row.get("formal_column", ""))
        try:
            for token in active_window_tokens:
                render_formal_column_for_window(formal_column, token)
        except (TypeError, ValueError):
            scope_filtered.append(row)
        else:
            retained.append(row)
    filtered_evaluations = tuple(
        value
        for value in reference_evaluation_ids
        if value not in set(active_evaluation_ids)
    )
    return StudyScopeInventory(
        base_active_records=len(selection.base_active_records),
        factor_exclusion_records=len(selection.excluded_records),
        factor_excluded_record_ids=selection.excluded_record_ids,
        scope_filtered_records=tuple(scope_filtered),
        study_active_records=tuple(retained),
        active_evaluation_ids=active_evaluation_ids,
        active_window_tokens=active_window_tokens,
        scope_filtered_evaluation_ids=filtered_evaluations,
        scope_filtered_evaluation_bundles=(
            len(retained) * len(filtered_evaluations)
        ),
    )


def load_preregister_document(path: str | Path) -> dict[str, object]:
    return _load(Path(path).expanduser().resolve(), seen=frozenset())


def select_study_registry(document: Mapping[str, object]) -> StudyRegistrySelection:
    """Apply a study exclusion overlay without mutating the base registry."""

    rows = document.get("records")
    if not isinstance(rows, list) or not rows:
        raise ValueError("formal preregister records must be a non-empty list")
    records: list[dict[str, object]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("formal preregister record must be a mapping")
        copied = deepcopy(dict(row))
        for key in ("record_id", "base_factor_id", "specification_id", "params_set_id", "status"):
            if not str(copied.get(key, "")).strip():
                raise ValueError(f"formal preregister record is missing {key}")
        records.append(copied)
    record_ids = [str(row["record_id"]) for row in records]
    if len(record_ids) != len(set(record_ids)):
        raise ValueError("formal preregister record_id values must be unique")

    exclusion = document.get("study_exclusions", {})
    if exclusion is None:
        exclusion = {}
    if not isinstance(exclusion, Mapping):
        raise ValueError("study_exclusions must be a mapping")
    base_ids_value = exclusion.get("base_factor_ids", ())
    if not isinstance(base_ids_value, list) or any(
        not isinstance(value, str) or not value.strip() for value in base_ids_value
    ):
        raise ValueError("study_exclusions.base_factor_ids must be a string list")
    excluded_base_ids = tuple(sorted({value.strip() for value in base_ids_value}))
    unsupported_value = document.get("unsupported_base_factor_ids", ())
    if not isinstance(unsupported_value, list) or any(
        not isinstance(value, str) or not value.strip()
        for value in unsupported_value
    ):
        raise ValueError("unsupported_base_factor_ids must be a string list")
    unsupported_base_ids = frozenset(value.strip() for value in unsupported_value)
    base_active = tuple(
        row
        for row in records
        if str(row["status"]) in STUDY_ACTIVE_STATUSES
        and str(row["base_factor_id"]) not in unsupported_base_ids
    )
    excluded = tuple(
        row
        for row in base_active
        if str(row["base_factor_id"]) in excluded_base_ids
    )
    active = tuple(
        row
        for row in base_active
        if str(row["base_factor_id"]) not in excluded_base_ids
    )
    expected_base = _expected_count(
        exclusion, "expected_base_active_records", len(base_active)
    )
    expected_excluded = _expected_count(
        exclusion, "expected_excluded_records", len(excluded)
    )
    expected_active = _expected_count(
        exclusion, "expected_study_active_records", len(active)
    )
    if len(base_active) != expected_base:
        raise ValueError(
            f"base active registry count mismatch: {len(base_active)} != {expected_base}"
        )
    if len(excluded) != expected_excluded:
        raise ValueError(
            f"study excluded registry count mismatch: {len(excluded)} != {expected_excluded}"
        )
    if len(active) != expected_active:
        raise ValueError(
            f"study active registry count mismatch: {len(active)} != {expected_active}"
        )
    if expected_base - expected_excluded != expected_active:
        raise ValueError("study registry expected counts are internally inconsistent")
    reason = str(exclusion.get("reason", "")).strip()
    if excluded_base_ids and not reason:
        raise ValueError("study exclusion reason must be non-empty")
    return StudyRegistrySelection(
        base_active_records=base_active,
        active_records=active,
        excluded_records=excluded,
        excluded_base_factor_ids=excluded_base_ids,
        excluded_record_ids=tuple(sorted(str(row["record_id"]) for row in excluded)),
        exclusion_reason=reason,
        expected_base_active_records=expected_base,
        expected_study_active_records=expected_active,
    )


def apply_study_exclusions(document: Mapping[str, object]) -> dict[str, object]:
    """Return the Q2-consumer document with excluded records/processors removed."""

    selection = select_study_registry(document)
    filtered = deepcopy(dict(document))
    selected_records = list(selection.active_records)
    aggregation_scope_value = filtered.get("aggregation_scope")
    if aggregation_scope_value is not None:
        aggregation_scope = _string_tuple(
            aggregation_scope_value, "aggregation_scope"
        )
        if not aggregation_scope:
            raise ValueError("aggregation_scope cannot be empty")
        allowed = set(aggregation_scope)
        selected_records = [
            row for row in selected_records if _record_aggregation(row) in allowed
        ]
    filtered["records"] = deepcopy(selected_records)
    referenced_parameter_sets = {
        str(row["params_set_id"]) for row in filtered["records"]
    }
    parameter_sets = filtered.get("parameter_sets")
    if isinstance(parameter_sets, Mapping):
        filtered["parameter_sets"] = {
            key: value
            for key, value in parameter_sets.items()
            if str(key) in referenced_parameter_sets
        }
    filtered.pop("stage2_processor_registry", None)
    filtered["study_selection"] = {
        "expected_base_active_records": selection.expected_base_active_records,
        "expected_study_active_records": selection.expected_study_active_records,
        "expected_excluded_records": selection.expected_excluded_records,
        "excluded_base_factor_ids": list(selection.excluded_base_factor_ids),
        "excluded_record_ids": list(selection.excluded_record_ids),
        "reason": selection.exclusion_reason,
        "selected_source_record_count": len(selected_records),
    }
    return filtered


def _record_aggregation(record: Mapping[str, object]) -> str:
    declared = str(record.get("aggregation", "")).strip()
    if declared:
        return declared
    formal_column = str(record.get("formal_column", "")).strip()
    aggregation = formal_column.rsplit("__", 1)[-1]
    if aggregation not in {"count", "qty", "amount"}:
        raise ValueError(
            f"cannot infer aggregation for record {record.get('record_id', '')!r}"
        )
    return aggregation


def _required_mapping(mapping: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = mapping.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"{key} must be a mapping")
    return value


def _required_string(mapping: Mapping[str, object], key: str) -> str:
    value = str(mapping.get(key, "")).strip()
    if not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _string_tuple(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValueError(f"{label} must be a string list")
    result = tuple(str(item).strip() for item in value)
    if not result or any(not item for item in result) or len(set(result)) != len(result):
        raise ValueError(f"{label} must contain unique non-empty strings")
    return result


def _string_mapping(value: object, label: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a mapping")
    result = {str(key).strip(): str(item).strip() for key, item in value.items()}
    if not result or any(not key or not item for key, item in result.items()):
        raise ValueError(f"{label} must contain non-empty string pairs")
    return result


def _definition_ids(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValueError(f"{label} must be a list")
    result: list[str] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise ValueError(f"{label} entries must be mappings")
        result.append(_required_string(item, "id"))
    ids = tuple(result)
    if not ids or len(ids) != len(set(ids)):
        raise ValueError(f"{label} ids must be unique")
    return ids


def _numbered_definitions(
    value: object,
    label: str,
    *,
    start: int,
    layer: str,
    contiguous: bool = True,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValueError(f"{label} must be a list")
    component_ids: list[str] = []
    factor_ids: list[str] = []
    for offset, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise ValueError(f"{label} entries must be mappings")
        component_ids.append(_required_string(item, "id"))
        factor_id = _required_string(item, "factor_id")
        match = re.fullmatch(r"f(\d+)_([a-z0-9_]+)", factor_id)
        if match is None or (contiguous and int(match.group(1)) != start + offset):
            raise ValueError(
                f"{label} factor ids must be contiguous from f{start}"
            )
        if _required_string(item, "layer") != layer:
            raise ValueError(f"{label} entries must belong to {layer}")
        factor_ids.append(factor_id)
    ids = tuple(component_ids)
    numbered = tuple(factor_ids)
    if (
        not ids
        or len(ids) != len(set(ids))
        or len(numbered) != len(set(numbered))
    ):
        raise ValueError(f"{label} ids must be unique")
    return ids, numbered


def _annotated_source_factor_id(alias: str, base_factor_id: str) -> str:
    alias_text = str(alias).strip()
    base = str(base_factor_id).strip()
    match = re.fullmatch(r"(?:f|c)(\d{2})_(.+)", alias_text)
    if not alias_text or not base or match is None:
        raise ValueError(f"invalid count proxy source alias: {alias_text!r}")
    expected_number = int(match.group(1))
    base_match = re.fullmatch(r"(?:f|ctrl)(\d{2})", base)
    if base_match is None or int(base_match.group(1)) != expected_number:
        raise ValueError(
            f"source alias {alias_text!r} differs from original factor {base!r}"
        )
    return f"{base}_{match.group(2)}"


def _load(path: Path, *, seen: frozenset[Path]) -> dict[str, object]:
    if path in seen:
        raise ValueError(f"formal preregister overlay cycle: {path}")
    raw = load_yaml_document(path)
    if not isinstance(raw, Mapping):
        raise ValueError("formal preregister root must be a mapping")
    overlay = dict(raw)
    base_value = overlay.pop("base_registry", None)
    if base_value is None:
        return overlay
    if not isinstance(base_value, str) or not base_value.strip():
        raise ValueError("base_registry must be a non-empty relative path")
    base_path = Path(base_value)
    if base_path.is_absolute():
        raise ValueError("base_registry must be relative to the overlay")
    resolved_base = (path.parent / base_path).resolve()
    base = _load(resolved_base, seen=seen | {path})
    protected = {"records", "parameter_sets"}
    overlap = protected.intersection(overlay)
    if overlap:
        raise ValueError(
            "study preregister overlay cannot replace frozen inventory: "
            + ", ".join(sorted(overlap))
        )
    if "count_proxy_registry" in overlay and isinstance(
        base.get("count_proxy_registry"), Mapping
    ):
        override = overlay["count_proxy_registry"]
        if not isinstance(override, Mapping):
            raise ValueError("count_proxy_registry overlay must be a mapping")
        replace_source_records = override.get("replace_source_records") is True
        normalized_override = {
            key: value
            for key, value in override.items()
            if key != "replace_source_records"
        }
        merged_registry = _deep_merge_mapping(
            base["count_proxy_registry"], normalized_override
        )
        if replace_source_records:
            replacement = normalized_override.get("source_records")
            if not isinstance(replacement, Mapping):
                raise ValueError(
                    "replace_source_records=true requires a source_records mapping"
                )
            merged_registry["source_records"] = deepcopy(dict(replacement))
        overlay["count_proxy_registry"] = merged_registry
    additional_records = overlay.pop("additional_records", None)
    if additional_records is not None:
        if not isinstance(additional_records, list) or not all(
            isinstance(row, Mapping) for row in additional_records
        ):
            raise ValueError("additional_records must be a list of mappings")
        base_records = base.get("records")
        if not isinstance(base_records, list):
            raise ValueError("additional_records require a frozen base record inventory")
        existing_ids = {
            str(row.get("record_id", ""))
            for row in base_records
            if isinstance(row, Mapping)
        }
        added_ids = [str(row.get("record_id", "")) for row in additional_records]
        if (
            any(not value for value in added_ids)
            or len(added_ids) != len(set(added_ids))
            or existing_ids.intersection(added_ids)
        ):
            raise ValueError("additional_records must have new unique record_id values")
        base = {
            **base,
            "records": [
                *deepcopy(base_records),
                *(deepcopy(dict(row)) for row in additional_records),
            ],
        }
    return {
        **base,
        **overlay,
        "base_registry_source": base_value,
        "base_registry_sha256": hashlib.sha256(resolved_base.read_bytes()).hexdigest(),
    }


def _deep_merge_mapping(
    base: Mapping[str, object], override: Mapping[str, object]
) -> dict[str, object]:
    result = deepcopy(dict(base))
    for key, value in override.items():
        existing = result.get(key)
        if isinstance(existing, Mapping) and isinstance(value, Mapping):
            result[key] = _deep_merge_mapping(existing, value)
        else:
            result[key] = deepcopy(value)
    return result


def _expected_count(mapping: Mapping[str, object], key: str, default: int) -> int:
    value = mapping.get(key, default)
    if isinstance(value, bool):
        raise ValueError(f"{key} must be a non-negative integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} must be a non-negative integer") from exc
    if parsed < 0 or parsed != value:
        raise ValueError(f"{key} must be a non-negative integer")
    return parsed
