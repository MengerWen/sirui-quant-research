"""Frozen 2026Q2 formal-study configuration and completion audit."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

import pandas as pd
import yaml

from .formal_evaluation_specs import load_formal_evaluation_specs
from .formal_engine import (
    PreregisterCatalog,
    required_historical_baseline_kinds,
)
from .formal_parameter_semantics import (
    load_parameter_semantics,
    validate_intraday_candidate_gate_binding,
)
from .formal_preregister_loader import (
    StudyScopeInventory,
    load_count_proxy_registry,
    load_preregister_document,
    select_study_registry,
    study_scope_inventory,
)
from .formal_scorers import build_formal_scorer_registry


STUDY_SCHEMA_VERSION = "formal-logic-eval-study-v1"
COMPLETE_SCHEMA_VERSION = "formal-logic-study-complete-v1"
EXPECTED_EVALUATIONS = (
    "interday_open1h_formal9_v1",
    "intraday_open3m_vwap0944_0945_v1",
)
INTRADAY_ONLY_EVALUATIONS = ("intraday_open3m_vwap0944_0945_v1",)
OPEN5M_HISTORY_EVALUATIONS = ("intraday_open5m_vwap0944_0945_v1",)
ALLOWED_EVALUATION_SCOPES = frozenset(
    {
        EXPECTED_EVALUATIONS,
        INTRADAY_ONLY_EVALUATIONS,
        OPEN5M_HISTORY_EVALUATIONS,
    }
)
OPEN5M_HISTORY_STUDY_ID = "formal_logic_intraday_open5m_2025_2026h1_v1"
OPEN5M_COUNT_PROXY_STUDY_ID = "formal_logic_intraday_open5m_count_proxy_v2"
OPEN5M_HISTORY_START = "2025-01-02"
OPEN5M_HISTORY_END = "2026-06-30"
OPEN5M_HISTORY_EXCLUDED_DATES = (
    "2026-03-23",
    "2026-03-24",
    "2026-03-25",
    "2026-03-26",
    "2026-03-27",
)


def validate_count_proxy_study_contract(
    *,
    registry_path: str | Path,
    evaluation_config_path: str | Path,
) -> dict[str, object]:
    """Fail closed when the versioned proxy registry drifts from Open5m labels."""

    registry = load_count_proxy_registry(registry_path)
    evaluation_path = Path(evaluation_config_path).expanduser().resolve()
    document = yaml.safe_load(evaluation_path.read_text(encoding="utf-8"))
    if not isinstance(document, Mapping):
        raise ValueError("formal evaluation config must be a mapping")
    windows = document.get("factor_windows")
    labels = document.get("label_families")
    evaluations = document.get("evaluations")
    if not isinstance(windows, Mapping) or not isinstance(labels, Mapping):
        raise ValueError("formal evaluation config is missing windows/labels")
    if not isinstance(evaluations, list):
        raise ValueError("formal evaluation config evaluations must be a list")
    window = windows.get(registry.factor_window_id)
    label = labels.get(registry.label_family_id)
    evaluation = next(
        (
            item
            for item in evaluations
            if isinstance(item, Mapping)
            and str(item.get("id", "")) == registry.evaluation_id
        ),
        None,
    )
    if not isinstance(window, Mapping) or not isinstance(label, Mapping):
        raise ValueError("count proxy window or label family is missing")
    if not isinstance(evaluation, Mapping):
        raise ValueError("count proxy evaluation binding is missing")
    if str(window.get("output_token", "")) != registry.factor_window_token:
        raise ValueError("count proxy window token differs from evaluation config")
    if str(evaluation.get("factor_window_id", "")) != registry.factor_window_id:
        raise ValueError("count proxy evaluation window binding mismatch")
    if str(evaluation.get("label_family_id", "")) != registry.label_family_id:
        raise ValueError("count proxy evaluation label binding mismatch")
    returns = label.get("return_columns")
    if not isinstance(returns, list) or returns != [registry.return_column]:
        raise ValueError("count proxy return column must be the only label")
    anchor = label.get("anchor")
    target = label.get("target")
    if not isinstance(anchor, Mapping) or not isinstance(target, Mapping):
        raise ValueError("count proxy label anchor/target is missing")
    return {
        "registry_hash": registry.registry_hash,
        "factor_window_id": registry.factor_window_id,
        "factor_window_token": registry.factor_window_token,
        "label_family_id": registry.label_family_id,
        "evaluation_id": registry.evaluation_id,
        "return_column": registry.return_column,
        "aggregation_scope": list(registry.aggregation_scope),
        "denominator": registry.denominator,
        "formal_candidates": len(registry.formal_factor_ids),
        "diagnostics": len(registry.diagnostic_factor_ids),
        "total_columns": len(registry.factor_ids),
        "evidence_start": str(window.get("evidence_start", "")),
        "evidence_end_exclusive": str(
            window.get("evidence_end_exclusive", "")
        ),
        "anchor_time": str(anchor.get("time", "")),
        "target_start_inclusive": str(target.get("start_inclusive", "")),
        "target_end_exclusive": str(target.get("end_exclusive", "")),
    }
EXPECTED_RESOURCE_VALUES: Mapping[str, object] = MappingProxyType(
    {
        "workers": 2,
        "compute_workers": 16,
        "compute_queue_depth": 32,
        "parser_threads": 4,
        "materialized_day_limit": 2,
        "worker_internal_threads": 1,
        "memory_max": "100G",
        "watchdog_timeout_seconds": 7200,
        "watchdog_cpu_progress": True,
    }
)
OPEN5M_RESOURCE_VALUES: Mapping[str, object] = MappingProxyType(
    {
        **EXPECTED_RESOURCE_VALUES,
        "parser_threads": 5,
    }
)
@dataclass(frozen=True)
class StudyPhase:
    start: str
    end: str
    phase: str
    train_artifact_mode: str
    pair_scoring_mode: str
    event_replay_mode: str
    gate_sweep_mode: bool = False
    gate_sweep_quantity_gate_fraction: float | None = None
    gate_sweep_limit_price_gate_ticks: int | None = None
    candidate_policy_search: bool = False
    kernel_scale_calibration: bool = False


@dataclass(frozen=True)
class FormalStudyConfig:
    study_id: str
    calibration: StudyPhase
    evaluation: StudyPhase
    price_margin_end: str
    history_start: str
    history_end: str
    history_excluded_dates: tuple[str, ...]
    evaluation_config: Path
    formal_label_config: Path | None
    registry: Path
    parameter_semantics: Path
    evaluation_ids: tuple[str, ...]
    resources: Mapping[str, object]
    scope_change: Mapping[str, object]
    scope_inventory: StudyScopeInventory
    pair_schema: str | None
    candidate_gate_schema: str | None
    frozen_parameter_schema: str | None
    candidate_policy: Mapping[str, object]
    candidate_pairing: Mapping[str, object]
    frozen_parameter_binding: Mapping[str, object]
    response_lookback_seconds: float | None
    config_hash: str
    source_path: Path


def load_formal_study(path: str | Path) -> FormalStudyConfig:
    source = Path(path).expanduser().resolve()
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("formal study config must be a mapping")
    if raw.get("schema_version") != STUDY_SCHEMA_VERSION:
        raise ValueError("unsupported formal study schema_version")
    study_id = _text(raw, "study_id")
    is_open5m_count_proxy = study_id == OPEN5M_COUNT_PROXY_STUDY_ID
    is_open5m_history = study_id in {
        OPEN5M_HISTORY_STUDY_ID,
        OPEN5M_COUNT_PROXY_STUDY_ID,
    }
    calibration = _phase(raw.get("calibration"), expected_phase="calibration")
    evaluation = _phase(raw.get("evaluation"), expected_phase="evaluation")
    if (calibration.start, calibration.end) != ("2026-03-23", "2026-03-27"):
        raise ValueError("formal study calibration dates are not frozen")
    if (evaluation.start, evaluation.end) != ("2026-04-01", "2026-06-30"):
        raise ValueError("formal study evaluation dates are not frozen")
    if calibration.end >= evaluation.start:
        raise ValueError("calibration must end before formal evaluation starts")
    history_value = raw.get("historical_interval")
    if is_open5m_history:
        if not isinstance(history_value, Mapping):
            raise ValueError("open5m study requires historical_interval")
        history_start = _text(history_value, "start")
        history_end = _text(history_value, "end")
        excluded_value = history_value.get("excluded_dates")
        history_excluded_dates = (
            tuple(str(value) for value in excluded_value)
            if isinstance(excluded_value, list)
            else ()
        )
        if (
            history_start,
            history_end,
            history_excluded_dates,
        ) != (
            OPEN5M_HISTORY_START,
            OPEN5M_HISTORY_END,
            OPEN5M_HISTORY_EXCLUDED_DATES,
        ):
            raise ValueError("open5m historical interval is not frozen")
        if any(not history_start <= day <= history_end for day in history_excluded_dates):
            raise ValueError("open5m excluded date is outside the historical interval")
    else:
        if history_value is not None:
            raise ValueError("legacy formal studies cannot redefine historical_interval")
        history_start = evaluation.start
        history_end = evaluation.end
        history_excluded_dates = ()
    if (
        calibration.train_artifact_mode,
        calibration.pair_scoring_mode,
        calibration.event_replay_mode,
    ) != ("sufficient", "stream", "fused"):
        raise ValueError("formal calibration execution modes are not frozen")
    if (
        evaluation.train_artifact_mode,
        evaluation.pair_scoring_mode,
        evaluation.event_replay_mode,
    ) != ("sufficient", "stream", "fused"):
        raise ValueError("formal evaluation execution modes are not frozen")
    if raw.get("automatic_retain_reject") is not False:
        raise ValueError("automatic_retain_reject must be false")
    if raw.get("return_labels_read_during_calibration") is not False:
        raise ValueError("return_labels_read_during_calibration must be false")
    ids_raw = raw.get("evaluation_ids")
    evaluation_ids = tuple(ids_raw) if isinstance(ids_raw, list) else ()
    if evaluation_ids not in ALLOWED_EVALUATION_SCOPES:
        raise ValueError("formal study evaluation_ids differ from approved Q2 scopes")
    expected_margin_end = (
        "2026-06-30"
        if evaluation_ids in {
            INTRADAY_ONLY_EVALUATIONS,
            OPEN5M_HISTORY_EVALUATIONS,
        }
        else "2026-07-10"
    )
    if raw.get("price_margin_end") != expected_margin_end:
        raise ValueError("formal study price_margin_end is not frozen for its scope")
    repo_root = source.parents[3]
    evaluation_path = _repo_path(raw.get("evaluation_config"), repo_root)
    label_value = raw.get("formal_label_config")
    label_path = (
        _repo_path(label_value, repo_root) if label_value is not None else None
    )
    if evaluation_ids == EXPECTED_EVALUATIONS and label_path is None:
        raise ValueError("dual-window study requires formal_label_config")
    registry_path = _repo_path(raw.get("registry"), repo_root)
    parameter_semantics_path = _repo_path(raw.get("parameter_semantics"), repo_root)
    specs = load_formal_evaluation_specs(evaluation_path)
    if tuple(item.evaluation_id for item in specs.evaluations) != evaluation_ids:
        raise ValueError("formal evaluation config binding order mismatch")
    semantics = load_parameter_semantics(parameter_semantics_path)
    if set(semantics.window_ids) != set(specs.factor_windows):
        raise ValueError("parameter semantics window identities differ from evaluation config")
    selection = select_study_registry(load_preregister_document(registry_path))
    active_window_tokens = tuple(
        dict.fromkeys(
            specs.factor_windows[specs.evaluation(value).factor_window_id].output_token
            for value in evaluation_ids
        )
    )
    reference_evaluation_ids = (
        (EXPECTED_EVALUATIONS[0], *OPEN5M_HISTORY_EVALUATIONS)
        if is_open5m_history
        else EXPECTED_EVALUATIONS
    )
    scope_inventory = study_scope_inventory(
        load_preregister_document(registry_path),
        active_evaluation_ids=evaluation_ids,
        active_window_tokens=active_window_tokens,
        reference_evaluation_ids=reference_evaluation_ids,
    )
    is_intraday_feasibility_v2 = (
        study_id == "formal_logic_intraday_feasibility_2026q2_v2"
    )
    is_intraday_feasibility_v3 = (
        study_id == "formal_logic_intraday_feasibility_2026q2_v3"
    )
    is_intraday_feasibility_v4 = (
        study_id == "formal_logic_intraday_feasibility_2026q2_v4"
    )
    is_intraday_fixed_policy = is_intraday_feasibility_v4 or is_open5m_history
    is_intraday_feasibility = (
        is_intraday_feasibility_v2
        or is_intraday_feasibility_v3
        or is_intraday_fixed_policy
    )
    expected_inventory = (
        (
            177,
            12,
            ("ctrl05", "f08", "f09", "f39", "f48", "f49", "f50", "f53"),
        )
        if is_intraday_feasibility
        else (177, 12, ("f08", "f09", "f48", "f49", "f50", "f53"))
    )
    if len(selection.base_active_records) != expected_inventory[0]:
        raise ValueError("formal Q2 base-active registry count is not frozen")
    if len(selection.excluded_records) != expected_inventory[1]:
        raise ValueError("formal Q2 factor-exclusion count is not frozen")
    if selection.excluded_base_factor_ids != expected_inventory[2]:
        raise ValueError("formal Q2 factor-exclusion identities are not frozen")
    if (
        scope_inventory.base_active_records
        - scope_inventory.factor_exclusion_records
        - len(scope_inventory.scope_filtered_records)
        != scope_inventory.final_study_active_records
    ):
        raise ValueError("formal study scope inventory does not reconcile")
    historical_baseline_kinds = required_historical_baseline_kinds(
        PreregisterCatalog.from_path(
            registry_path,
            frozen_parameters_path=None,
        ),
        build_formal_scorer_registry(),
    )
    if set(historical_baseline_kinds).difference({'activity'}):
        raise ValueError(
            "formal Q2 historical calibration dependencies are not activity-only"
        )
    resources = raw.get("resources")
    if not isinstance(resources, Mapping):
        raise ValueError("formal study resources must be a mapping")
    expected_resources = (
        EXPECTED_RESOURCE_VALUES
        if is_open5m_count_proxy
        else OPEN5M_RESOURCE_VALUES
        if is_open5m_history
        else EXPECTED_RESOURCE_VALUES
    )
    if dict(resources) != dict(expected_resources):
        raise ValueError("formal study resource limits are not frozen")
    scope_change = raw.get("scope_change", {})
    if not isinstance(scope_change, Mapping):
        raise ValueError("scope_change must be a mapping")
    if evaluation_ids in {
        INTRADAY_ONLY_EVALUATIONS,
        OPEN5M_HISTORY_EVALUATIONS,
    }:
        expected_scope = {
            "reason": (
                "count_proxy_v2_panel_and_fixed_candidate_policy"
                if is_open5m_count_proxy
                else "versioned_open5m_history_2025_2026h1"
                if is_open5m_history
                else "scope_narrowed_to_intraday_only_without_interrupting_calibration"
            ),
            "calibration_execution_scope": (
                "inherited_open5m_frozen_parameters"
                if is_open5m_count_proxy
                else "open5m_recalibration_required"
                if is_open5m_history
                else "dual_window_already_in_progress"
            ),
            "formal_result_scope": (
                "intraday_count_proxy_only"
                if is_open5m_count_proxy
                else "intraday_only"
            ),
            "source_window_id": "open5m_v1" if is_open5m_history else "open3m_v1",
            "source_window_token": (
                "win_0930_0935" if is_open5m_history else "win_0930_0933"
            ),
            "interday_calibration_artifacts": {
                "status": "excluded",
                "reason": "not_selected_by_final_study_scope",
            },
        }
        if dict(scope_change) != expected_scope:
            raise ValueError("intraday scope_change contract mismatch")
    candidate_pairing: Mapping[str, object] = MappingProxyType({})
    pair_schema = None
    candidate_gate_schema = None
    frozen_parameter_schema = None
    response_lookback_seconds = None
    candidate_policy: Mapping[str, object] = MappingProxyType({})
    frozen_parameter_binding: Mapping[str, object] = MappingProxyType({})
    if is_intraday_feasibility:
        pair_schema = _text(raw, "pair_schema")
        candidate_gate_schema = _text(raw, "candidate_gate_schema")
        frozen_parameter_schema = _text(raw, "frozen_parameter_schema")
        expected_schemas = (
            (
                "pair_candidates_v5",
                "fixed_candidate_policy_v1",
                "formal_kernel_params_intraday_fixed_policy_v1",
            )
            if is_intraday_fixed_policy
            else
            (
                "pair_candidates_v4",
                "candidate_gate_calibration_v2",
                "formal_kernel_params_intraday_gate_v3",
            )
            if is_intraday_feasibility_v3
            else (
                "pair_candidates_v3",
                "candidate_gate_calibration_v1",
                "formal_kernel_params_intraday_gate_v2",
            )
        )
        if (
            pair_schema,
            candidate_gate_schema,
            frozen_parameter_schema,
        ) != expected_schemas:
            raise ValueError("intraday feasibility schema contract mismatch")
        if (
            is_intraday_feasibility_v3 or is_intraday_fixed_policy
        ) and raw.get("price_unit_semantics") != (
            "normalized_quote_tick_v1"
        ):
            raise ValueError("intraday feasibility price-unit semantics mismatch")
        pairing_raw = raw.get("candidate_pairing")
        response_raw = raw.get("response")
        if not isinstance(pairing_raw, Mapping) or not isinstance(
            response_raw, Mapping
        ):
            raise ValueError("intraday feasibility gate/response contract is missing")
        if pairing_raw.get("pair_candidate_window_seconds") != 3.0:
            raise ValueError("intraday feasibility pair horizon must be 3 seconds")
        if pairing_raw.get("pair_candidate_window_events") is not None:
            raise ValueError("intraday feasibility event horizon must be null")
        if is_intraday_fixed_policy:
            forbidden_price_gates = {
                "limit_price_gate_ticks",
                "price_gate_ticks",
                "ordinary_price_gate_ticks",
                "price_hard_gate_ticks",
                "xp",
            }
            present = forbidden_price_gates.intersection(pairing_raw)
            if present:
                raise ValueError(
                    "v4 candidate pairing contains a forbidden price hard gate: "
                    + ", ".join(sorted(present))
                )
            policy_raw = raw.get("candidate_policy")
            if not isinstance(policy_raw, Mapping):
                raise ValueError("v4 candidate_policy is missing")
            quantity_policy = policy_raw.get("quantity")
            ordinary_policy = policy_raw.get("ordinary_price")
            special_policy = policy_raw.get("special_marketability")
            if (
                policy_raw.get("schema_version")
                != "fixed_candidate_policy_v1"
                or not isinstance(quantity_policy, Mapping)
                or quantity_policy.get("mode")
                != "symmetric_fraction_hard_gate"
                or quantity_policy.get("max_fraction") != 0.10
                or quantity_policy.get("reference")
                != "best_of_cancelled_or_residual"
                or quantity_policy.get("provenance")
                != "user_approved_fixed_policy"
                or not isinstance(ordinary_policy, Mapping)
                or ordinary_policy.get("eligibility_mode")
                != "continuous_only"
                or ordinary_policy.get("hard_distance_gate") is not False
                or ordinary_policy.get("require_observable_tick_gap") is not True
                or not isinstance(special_policy, Mapping)
                or special_policy.get("require_observable_tick_gap") is not True
                or special_policy.get("kernel") != "exp_negative_tick_gap"
            ):
                raise ValueError("v4 fixed candidate policy contract mismatch")
            if raw.get("price_semantics_version") != (
                "continuous_price_no_hard_gate_v1"
            ):
                raise ValueError("v4 continuous price semantics mismatch")
            candidate_policy = MappingProxyType(dict(policy_raw))
        frozen_parameter_binding = validate_intraday_candidate_gate_binding(raw)
        if pairing_raw.get("sequence") != "seq_both":
            raise ValueError("intraday feasibility sequence must be seq_both")
        response_lookback_seconds = float(
            response_raw.get("response_lookback_seconds", float("nan"))
        )
        if response_lookback_seconds != 1.0:
            raise ValueError("intraday feasibility response lookback must be 1 second")
        if response_raw.get("action_anchor") != (
            "first_of_cancel_or_replacement_submit"
        ):
            raise ValueError("intraday feasibility response action anchor mismatch")
        if is_intraday_fixed_policy:
            if calibration.gate_sweep_mode:
                raise ValueError("v4 calibration cannot use gate-sweep mode")
            if calibration.candidate_policy_search:
                raise ValueError("v4 calibration cannot search candidate policy")
            if not calibration.kernel_scale_calibration:
                raise ValueError("v4 calibration must calibrate kernel scales")
        else:
            if not calibration.gate_sweep_mode:
                raise ValueError("pending gates require calibration gate-sweep mode")
            if (
                calibration.gate_sweep_quantity_gate_fraction,
                calibration.gate_sweep_limit_price_gate_ticks,
            ) != (1.0, 10):
                raise ValueError(
                    "calibration gate-sweep upper bounds are not frozen"
                )
        if evaluation.gate_sweep_mode:
            raise ValueError("evaluation cannot run in gate-sweep mode")
        expected_window_id = "open5m_v1" if is_open5m_history else "open3m_v1"
        expected_window_token = (
            "win_0930_0935" if is_open5m_history else "win_0930_0933"
        )
        expected_evidence_end = "09:35:00" if is_open5m_history else "09:33:00"
        if raw.get("factor_window_id") != expected_window_id:
            raise ValueError("intraday feasibility factor window mismatch")
        window = specs.factor_windows[expected_window_id]
        if raw.get("factor_window_token") != expected_window_token:
            raise ValueError("intraday feasibility factor window token mismatch")
        if window.output_token != expected_window_token:
            raise ValueError("intraday evaluation window token binding mismatch")
        if window.evidence_end_exclusive.isoformat() != expected_evidence_end:
            raise ValueError("intraday factor evidence end mismatch")
        candidate_pairing = MappingProxyType(dict(pairing_raw))
    encoded = json.dumps(
        raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return FormalStudyConfig(
        study_id=study_id,
        calibration=calibration,
        evaluation=evaluation,
        price_margin_end=expected_margin_end,
        history_start=history_start,
        history_end=history_end,
        history_excluded_dates=history_excluded_dates,
        evaluation_config=evaluation_path,
        formal_label_config=label_path,
        registry=registry_path,
        parameter_semantics=parameter_semantics_path,
        evaluation_ids=evaluation_ids,
        resources=MappingProxyType(dict(resources)),
        scope_change=MappingProxyType(dict(scope_change)),
        scope_inventory=scope_inventory,
        pair_schema=pair_schema,
        candidate_gate_schema=candidate_gate_schema,
        frozen_parameter_schema=frozen_parameter_schema,
        candidate_policy=candidate_policy,
        candidate_pairing=candidate_pairing,
        frozen_parameter_binding=frozen_parameter_binding,
        response_lookback_seconds=response_lookback_seconds,
        config_hash=hashlib.sha256(encoded).hexdigest(),
        source_path=source,
    )


def expected_evaluation_dates(calendar: pd.DataFrame, config: FormalStudyConfig) -> tuple[str, ...]:
    if "date" not in calendar.columns:
        raise KeyError("trading calendar requires date")
    dates = pd.to_datetime(calendar["date"], errors="coerce")
    if dates.isna().any():
        raise ValueError("trading calendar contains invalid dates")
    text = dates.dt.strftime("%Y-%m-%d")
    return tuple(
        sorted(
            text.loc[
                text.between(config.evaluation.start, config.evaluation.end)
            ].unique()
        )
    )


def completion_payload(
    config: FormalStudyConfig,
    *,
    revision: str,
    evaluation_manifests: Mapping[str, str],
) -> dict[str, object]:
    if set(evaluation_manifests) != set(config.evaluation_ids):
        raise ValueError("study completion requires every frozen evaluation manifest")
    for path in evaluation_manifests.values():
        if not Path(path).is_file():
            raise FileNotFoundError(path)
    return {
        "schema_version": COMPLETE_SCHEMA_VERSION,
        "status": "complete",
        "study_id": config.study_id,
        "revision": str(revision),
        "study_config_hash": config.config_hash,
        "evaluation_ids": list(config.evaluation_ids),
        "evaluation_manifests": dict(evaluation_manifests),
        "automatic_retain_reject": False,
        "return_labels_read_during_calibration": False,
    }


def _phase(value: object, *, expected_phase: str) -> StudyPhase:
    if not isinstance(value, Mapping):
        raise ValueError(f"{expected_phase} phase must be a mapping")
    phase = StudyPhase(
        start=_text(value, "start"),
        end=_text(value, "end"),
        phase=_text(value, "phase"),
        train_artifact_mode=_text(value, "train_artifact_mode"),
        pair_scoring_mode=_text(value, "pair_scoring_mode"),
        event_replay_mode=_text(value, "event_replay_mode"),
        gate_sweep_mode=bool(value.get("gate_sweep_mode", False)),
        gate_sweep_quantity_gate_fraction=_optional_float(
            value.get("gate_sweep_quantity_gate_fraction")
        ),
        gate_sweep_limit_price_gate_ticks=_optional_int(
            value.get("gate_sweep_limit_price_gate_ticks")
        ),
        candidate_policy_search=bool(
            value.get("candidate_policy_search", False)
        ),
        kernel_scale_calibration=bool(
            value.get("kernel_scale_calibration", False)
        ),
    )
    if phase.phase != expected_phase:
        raise ValueError(f"study phase identity mismatch: {phase.phase!r}")
    if not phase.start <= phase.end:
        raise ValueError(f"invalid {expected_phase} date range")
    return phase


def _repo_path(value: object, repo_root: Path) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("formal study path must be non-empty")
    path = Path(value)
    resolved = path.resolve() if path.is_absolute() else (repo_root / path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    return resolved


def _text(mapping: Mapping[str, object], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value.strip()


def _optional_float(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("gate-sweep quantity upper bound must be numeric")
    return float(value)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("gate-sweep price upper bound must be an integer")
    return int(value)
