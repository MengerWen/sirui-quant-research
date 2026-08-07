"""Frozen machine-readable parameter semantics for the formal Q2 study."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
from types import MappingProxyType
from typing import Mapping, Sequence

import yaml

from .formal_preregister_loader import StudyRegistrySelection


PARAMETER_SEMANTICS_SCHEMA_VERSION = "formal-parameter-semantics-v1"
LEGACY_INTRADAY_FEASIBILITY_STUDY_ID = (
    "formal_logic_intraday_feasibility_2026q2_v2"
)
INTRADAY_FEASIBILITY_STUDY_ID = (
    "formal_logic_intraday_feasibility_2026q2_v3"
)
FIXED_POLICY_INTRADAY_FEASIBILITY_STUDY_ID = (
    "formal_logic_intraday_feasibility_2026q2_v4"
)
OPEN5M_HISTORY_STUDY_ID = "formal_logic_intraday_open5m_2025_2026h1_v1"
OPEN5M_COUNT_PROXY_STUDY_ID = "formal_logic_intraday_open5m_count_proxy_v2"
INTRADAY_FEASIBILITY_EVALUATION_ID = (
    "intraday_open3m_vwap0944_0945_v1"
)
OPEN5M_HISTORY_EVALUATION_ID = "intraday_open5m_vwap0944_0945_v1"
FIXED_POLICY_INTRADAY_STUDY_EVALUATIONS: Mapping[str, str] = MappingProxyType(
    {
        FIXED_POLICY_INTRADAY_FEASIBILITY_STUDY_ID: (
            INTRADAY_FEASIBILITY_EVALUATION_ID
        ),
        OPEN5M_HISTORY_STUDY_ID: OPEN5M_HISTORY_EVALUATION_ID,
        OPEN5M_COUNT_PROXY_STUDY_ID: OPEN5M_HISTORY_EVALUATION_ID,
    }
)
PENDING_CALIBRATION = "pending_calibration"
LEGACY_INTRADAY_CANDIDATE_GATE_BINDING_SCHEMA = (
    "intraday_candidate_gate_binding_v1"
)
INTRADAY_CANDIDATE_GATE_BINDING_SCHEMA = (
    "intraday_candidate_gate_binding_v2"
)
INTRADAY_FIXED_CANDIDATE_POLICY_BINDING_SCHEMA = (
    "intraday_fixed_candidate_policy_binding_v1"
)
INTRADAY_QUANTITY_GATE_GRID = frozenset((0.05, 0.1, 0.2, 0.3, 0.5, 1.0))
INTRADAY_PRICE_GATE_GRID = frozenset((0, 1, 2, 3, 5, 10))
_GIT_REVISION_PATTERN = re.compile(r"^[0-9a-f]{40}$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_PARAMETER_FIELDS = frozenset(
    {
        "consumers",
        "formula_sources",
        "raw_columns",
        "unit",
        "calibrator",
        "window_scope",
        "fallback",
    }
)


@dataclass(frozen=True)
class FormalParameterSemantics:
    document: Mapping[str, object]
    source_path: Path
    config_hash: str
    calibration_dates: tuple[str, ...]
    return_labels_read: bool
    window_ids: tuple[str, ...]
    activity_thresholds: Mapping[str, object]
    event_thresholds: Mapping[str, object]
    response_thresholds: Mapping[str, object]
    general_fallback_ladder: tuple[Mapping[str, object], ...]
    response_fallback_ladder: tuple[Mapping[str, object], ...]
    stable_plateau_quantiles: tuple[float, ...]
    stable_plateau_fraction: float

    @property
    def general_fallback_levels(self) -> tuple[int, ...]:
        return tuple(int(value["level"]) for value in self.general_fallback_ladder)

    @property
    def response_fallback_levels(self) -> tuple[int, ...]:
        return tuple(int(value["level"]) for value in self.response_fallback_ladder)


def load_parameter_semantics(path: str | Path) -> FormalParameterSemantics:
    source = Path(path).expanduser().resolve()
    raw = _load_parameter_semantics_document(source, seen=frozenset())
    document = validate_parameter_semantics(raw)
    calibration = document["calibration"]
    thresholds = document["thresholds"]
    ladders = document["fallback_ladders"]
    plateau = document["stable_plateau"]
    encoded = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return FormalParameterSemantics(
        document=MappingProxyType(document),
        source_path=source,
        config_hash=hashlib.sha256(encoded).hexdigest(),
        calibration_dates=tuple(str(value) for value in calibration["dates"]),
        return_labels_read=bool(calibration["return_labels_read"]),
        window_ids=tuple(sorted(str(value) for value in calibration["windows"])),
        activity_thresholds=MappingProxyType(dict(thresholds["activity"])),
        event_thresholds=MappingProxyType(dict(thresholds["event"])),
        response_thresholds=MappingProxyType(dict(thresholds["response"])),
        general_fallback_ladder=tuple(
            MappingProxyType(dict(value)) for value in ladders["general"]
        ),
        response_fallback_ladder=tuple(
            MappingProxyType(dict(value)) for value in ladders["response"]
        ),
        stable_plateau_quantiles=tuple(float(value) for value in plateau["quantiles"]),
        stable_plateau_fraction=float(plateau["minimum_fraction_of_maximum"]),
    )


def validate_parameter_semantics(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError("parameter semantics must be a mapping")
    document = deepcopy(dict(value))
    if document.get("schema_version") != PARAMETER_SEMANTICS_SCHEMA_VERSION:
        raise ValueError("unsupported parameter semantics schema_version")
    calibration = _mapping(document, "calibration")
    dates = calibration.get("dates")
    if not isinstance(dates, list) or tuple(str(item) for item in dates) != (
        "2026-03-23",
        "2026-03-24",
        "2026-03-25",
        "2026-03-26",
        "2026-03-27",
    ):
        raise ValueError("parameter calibration dates are not the frozen five days")
    if calibration.get("return_labels_read") is not False:
        raise ValueError("parameter calibration must not read return labels")
    windows = calibration.get("windows")
    approved_window_sets = (
        {"open1h_v1", "open3m_v1"},
        {"open3m_v1"},
        {"open5m_v1"},
    )
    if not isinstance(windows, Mapping) or set(windows) not in approved_window_sets:
        raise ValueError(
            "parameter semantics require the approved dual-window or intraday-only scope"
        )

    plateau = _mapping(document, "stable_plateau")
    quantiles = plateau.get("quantiles")
    expected_quantiles = tuple(round(value / 100, 2) for value in range(10, 91, 5))
    if not isinstance(quantiles, list) or tuple(float(v) for v in quantiles) != expected_quantiles:
        raise ValueError("stable plateau quantile grid is not frozen")
    if float(plateau.get("minimum_fraction_of_maximum", -1.0)) != 0.95:
        raise ValueError("stable plateau fraction must be 0.95")

    thresholds = _mapping(document, "thresholds")
    for key in ("activity", "event", "response", "market_scale"):
        _mapping(thresholds, key)
    ladders = _mapping(document, "fallback_ladders")
    general = _ladder(ladders, "general", tuple(range(1, 7)))
    response = _ladder(ladders, "response", tuple(range(1, 9)))
    for item in response[:-1]:
        keys = item.get("keys")
        if not isinstance(keys, list) or not {
            "response_kind",
            "response_direction",
        }.issubset(str(key) for key in keys):
            raise ValueError(
                "response fallback must retain response_kind and response_direction"
            )

    aliases = _mapping(document, "legacy_aliases")
    parameters = _mapping(document, "parameters")
    if not parameters:
        raise ValueError("parameter inventory must not be empty")
    for name, declaration in parameters.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("parameter inventory name must be non-empty")
        if not isinstance(declaration, Mapping):
            raise ValueError(f"parameter {name} declaration must be a mapping")
        missing = REQUIRED_PARAMETER_FIELDS.difference(declaration)
        if missing:
            raise ValueError(f"parameter {name} is missing fields: {sorted(missing)}")
        unit = declaration.get("unit")
        if not isinstance(unit, str) or not unit.strip():
            raise ValueError(f"parameter {name} must declare exactly one unit")
        for list_key in ("consumers", "formula_sources", "raw_columns"):
            items = declaration.get(list_key)
            if not isinstance(items, list) or not items or any(
                not isinstance(item, str) or not item.strip() for item in items
            ):
                raise ValueError(f"parameter {name}.{list_key} must be a string list")
        inline_aliases = declaration.get("legacy_aliases", ())
        if inline_aliases:
            if not isinstance(inline_aliases, list):
                raise ValueError(f"parameter {name} legacy alias declaration is invalid")
            undeclared = [alias for alias in inline_aliases if alias not in aliases]
            if undeclared:
                raise ValueError(
                    f"parameter {name} has undeclared legacy alias: {undeclared}"
                )
            incompatible = [
                alias
                for alias in inline_aliases
                if aliases[alias].get("mode") != "explicit_reader_only"
                or aliases[alias].get("canonical") != name
            ]
            if incompatible:
                raise ValueError(
                    f"parameter {name} has incompatible legacy alias: {incompatible}"
                )
    for alias, declaration in aliases.items():
        if not isinstance(declaration, Mapping) or declaration.get("mode") not in {
            "explicit_reader_only",
            "forbidden_ambiguous",
        }:
            raise ValueError(f"legacy alias {alias} requires an explicit mode")
    if document.get("study_id") in FIXED_POLICY_INTRADAY_STUDY_EVALUATIONS:
        if any(
            name in parameters
            for name in (
                "limit_price_gate_ticks",
                "price_gate_ticks",
                "ordinary_price_gate_ticks",
            )
        ):
            raise ValueError(
                "v4 parameter semantics cannot declare a price hard gate"
            )
        quantity = parameters.get("quantity_gate_fraction")
        ordinary_price = parameters.get("ordinary_price_hard_gate")
        if (
            not isinstance(quantity, Mapping)
            or quantity.get("frozen_value") != 0.10
            or quantity.get("calibrator") != "user_approved_fixed_policy"
            or not isinstance(ordinary_price, Mapping)
            or ordinary_price.get("frozen_value") is not False
            or ordinary_price.get("calibrator") != "fixed_disabled"
        ):
            raise ValueError("v4 fixed candidate policy semantics mismatch")
        if calibration.get("candidate_policy_search") is not False:
            raise ValueError("v4 parameter semantics cannot search policy gates")
        if calibration.get("kernel_scale_calibration") is not True:
            raise ValueError("v4 parameter semantics must calibrate kernels")
        ratio = calibration.get("theta_stability_ratio")
        if not isinstance(ratio, Mapping) or dict(ratio) != {
            "minimum": 0.5,
            "maximum": 2.0,
        }:
            raise ValueError("v4 theta stability ratio is not preregistered")
    return document


def validate_resolved_active_parameters(
    selection: StudyRegistrySelection,
    *,
    resolved_parameter_sets: Mapping[str, object],
) -> None:
    """Fail closed if any study-active parameter set remains unresolved."""

    for parameter_set_id in selection.active_parameter_set_ids:
        values = resolved_parameter_sets.get(parameter_set_id)
        if not isinstance(values, Mapping):
            raise ValueError(f"missing active parameter set: {parameter_set_id}")
        if _contains_pending_calibration(values):
            raise ValueError(
                f"active parameter set {parameter_set_id} contains pending_calibration"
            )


def load_intraday_feasibility_study_document(
    path: str | Path,
    *,
    phase: str,
) -> dict[str, object]:
    """Load and validate a frozen intraday feasibility contract."""

    source = Path(path).expanduser().resolve()
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    return validate_intraday_feasibility_study_document(raw, phase=phase)


def validate_intraday_feasibility_study_document(
    value: object,
    *,
    phase: str,
) -> dict[str, object]:
    if phase not in {"calibration", "evaluation"}:
        raise ValueError("intraday feasibility phase must be calibration or evaluation")
    if not isinstance(value, Mapping):
        raise ValueError("intraday feasibility study must be a mapping")
    document = deepcopy(dict(value))
    study_id = document.get("study_id")
    if study_id not in {
        LEGACY_INTRADAY_FEASIBILITY_STUDY_ID,
        INTRADAY_FEASIBILITY_STUDY_ID,
        *FIXED_POLICY_INTRADAY_STUDY_EVALUATIONS,
    }:
        raise ValueError("intraday feasibility study_id mismatch")
    expected_evaluation_id = FIXED_POLICY_INTRADAY_STUDY_EVALUATIONS.get(
        str(study_id),
        INTRADAY_FEASIBILITY_EVALUATION_ID,
    )
    if document.get("evaluation_ids") != [expected_evaluation_id]:
        raise ValueError("intraday feasibility evaluation_ids mismatch")

    candidate_pairing = _mapping(document, "candidate_pairing")
    if candidate_pairing.get("pair_candidate_window_seconds") != 3.0:
        raise ValueError("pair_candidate_window_seconds must be frozen at 3.0")
    if candidate_pairing.get("pair_candidate_window_events") is not None:
        raise ValueError("pair_candidate_window_events must be null")
    if candidate_pairing.get("quantity_reference") != (
        "best_of_cancelled_or_residual"
    ):
        raise ValueError("quantity_reference contract mismatch")
    is_fixed_policy = study_id in FIXED_POLICY_INTRADAY_STUDY_EVALUATIONS
    expected_price_lane = (
        "continuous_price_no_hard_gate_v1"
        if is_fixed_policy
        else "limit_tick_or_special_marketable_v1"
    )
    if candidate_pairing.get("price_lane_semantics") != expected_price_lane:
        raise ValueError("price_lane_semantics contract mismatch")
    if candidate_pairing.get("sequence") != "seq_both":
        raise ValueError("candidate pairing sequence must be seq_both")

    if is_fixed_policy:
        forbidden_price_gates = {
            "limit_price_gate_ticks",
            "price_gate_ticks",
            "ordinary_price_gate_ticks",
            "price_hard_gate_ticks",
            "xp",
        }
        present = forbidden_price_gates.intersection(candidate_pairing)
        if present:
            raise ValueError(
                "v4 candidate pairing contains a forbidden price hard gate: "
                + ", ".join(sorted(present))
            )
        if "quantity_gate_fraction" in candidate_pairing:
            raise ValueError(
                "v4 quantity policy must be declared only in candidate_policy"
            )
        policy = _mapping(document, "candidate_policy")
        quantity_policy = _mapping(policy, "quantity")
        ordinary_policy = _mapping(policy, "ordinary_price")
        special_policy = _mapping(policy, "special_marketability")
        if (
            policy.get("schema_version") != "fixed_candidate_policy_v1"
            or quantity_policy.get("mode")
            != "symmetric_fraction_hard_gate"
            or quantity_policy.get("max_fraction") != 0.10
            or quantity_policy.get("reference")
            != "best_of_cancelled_or_residual"
            or quantity_policy.get("provenance")
            != "user_approved_fixed_policy"
            or ordinary_policy.get("eligibility_mode") != "continuous_only"
            or ordinary_policy.get("hard_distance_gate") is not False
            or ordinary_policy.get("require_observable_tick_gap") is not True
            or special_policy.get("require_observable_tick_gap") is not True
            or special_policy.get("kernel") != "exp_negative_tick_gap"
        ):
            raise ValueError("v4 fixed candidate policy contract mismatch")
        quantity_gate = 0.10
        price_gate = None
    else:
        quantity_gate = candidate_pairing.get("quantity_gate_fraction")
        price_gate = candidate_pairing.get("limit_price_gate_ticks")
        _validate_gate_value(
            quantity_gate,
            name="quantity_gate_fraction",
            integer=False,
        )
        _validate_gate_value(
            price_gate,
            name="limit_price_gate_ticks",
            integer=True,
        )
    validate_intraday_candidate_gate_binding(document)
    if study_id == INTRADAY_FEASIBILITY_STUDY_ID:
        if document.get("pair_schema") != "pair_candidates_v4":
            raise ValueError("v3 intraday feasibility requires pair_candidates_v4")
        if document.get("candidate_gate_schema") != "candidate_gate_calibration_v2":
            raise ValueError(
                "v3 intraday feasibility requires candidate_gate_calibration_v2"
            )
        if document.get("frozen_parameter_schema") != (
            "formal_kernel_params_intraday_gate_v3"
        ):
            raise ValueError(
                "v3 intraday feasibility requires formal_kernel_params_intraday_gate_v3"
            )
        if document.get("price_unit_semantics") != "normalized_quote_tick_v1":
            raise ValueError(
                "v3 intraday feasibility requires normalized_quote_tick_v1"
            )
    if is_fixed_policy:
        if document.get("pair_schema") != "pair_candidates_v5":
            raise ValueError(
                "v4 intraday feasibility requires pair_candidates_v5"
            )
        if document.get("candidate_gate_schema") != (
            "fixed_candidate_policy_v1"
        ):
            raise ValueError(
                "v4 intraday feasibility requires fixed_candidate_policy_v1"
            )
        if document.get("frozen_parameter_schema") != (
            "formal_kernel_params_intraday_fixed_policy_v1"
        ):
            raise ValueError(
                "v4 intraday feasibility requires the fixed_policy "
                "frozen parameter schema"
            )
        if document.get("price_unit_semantics") != "normalized_quote_tick_v1":
            raise ValueError(
                "v4 intraday feasibility requires normalized_quote_tick_v1"
            )
        if document.get("price_semantics_version") != (
            "continuous_price_no_hard_gate_v1"
        ):
            raise ValueError("v4 continuous price semantics mismatch")
    if phase == "evaluation":
        if is_fixed_policy:
            binding = _mapping(document, "frozen_parameter_binding")
            if binding.get("status") != "frozen":
                raise ValueError(
                    "evaluation requires frozen fixed candidate policy binding"
                )
        elif quantity_gate == PENDING_CALIBRATION:
            raise ValueError(
                "evaluation requires frozen quantity_gate_fraction; "
                "found pending_calibration"
            )
        if not is_fixed_policy and price_gate == PENDING_CALIBRATION:
            raise ValueError(
                "evaluation requires frozen limit_price_gate_ticks; "
                "found pending_calibration"
            )

    response = _mapping(document, "response")
    if response.get("response_lookback_seconds") != 1.0:
        raise ValueError("response_lookback_seconds must be frozen at 1.0")
    if response.get("action_anchor") != (
        "first_of_cancel_or_replacement_submit"
    ):
        raise ValueError("response action_anchor contract mismatch")

    calibration = _mapping(document, "calibration")
    if calibration.get("return_labels_read") is not False:
        raise ValueError("candidate calibration must not read return labels")
    if calibration.get("placebo_enabled") is not False:
        raise ValueError("candidate calibration must not enable placebo")
    if calibration.get("selection_dates") != [
        "2026-03-23",
        "2026-03-24",
        "2026-03-25",
    ]:
        raise ValueError("candidate calibration selection dates mismatch")
    if calibration.get("stability_dates") != [
        "2026-03-26",
        "2026-03-27",
    ]:
        raise ValueError("candidate calibration stability dates mismatch")
    if is_fixed_policy:
        if calibration.get("candidate_policy_search") is not False:
            raise ValueError("v4 calibration cannot search candidate policy")
        if calibration.get("kernel_scale_calibration") is not True:
            raise ValueError("v4 calibration must calibrate kernel scales")
        if calibration.get("gate_sweep_mode") is not False:
            raise ValueError("v4 calibration cannot use a gate grid")

    evaluation = _mapping(document, "evaluation")
    if evaluation.get("evaluation_ids") != [expected_evaluation_id]:
        raise ValueError("intraday feasibility evaluation binding mismatch")
    return document


def validate_intraday_candidate_gate_binding(
    document: Mapping[str, object],
) -> Mapping[str, object]:
    """Validate either the pre-freeze pending state or a hashed approval binding."""

    candidate_pairing = _mapping(document, "candidate_pairing")
    study_id = document.get("study_id")
    if study_id in FIXED_POLICY_INTRADAY_STUDY_EVALUATIONS:
        binding = document.get("frozen_parameter_binding")
        if not isinstance(binding, Mapping):
            raise ValueError("v4 requires frozen_parameter_binding")
        if binding.get("schema_version") != (
            INTRADAY_FIXED_CANDIDATE_POLICY_BINDING_SCHEMA
        ):
            raise ValueError("v4 frozen_parameter_binding schema mismatch")
        status = binding.get("status")
        if status == PENDING_CALIBRATION:
            if dict(binding) != {
                "schema_version": (
                    INTRADAY_FIXED_CANDIDATE_POLICY_BINDING_SCHEMA
                ),
                "status": PENDING_CALIBRATION,
            }:
                raise ValueError(
                    "v4 pending binding must contain only schema and status"
                )
            return MappingProxyType(dict(binding))
        if status != "frozen":
            raise ValueError("v4 frozen_parameter_binding status is invalid")
        if binding.get("quantity_gate_fraction") != 0.10:
            raise ValueError("v4 binding quantity policy mismatch")
        if binding.get("ordinary_price_hard_gate") is not False:
            raise ValueError("v4 binding ordinary price policy mismatch")
        if binding.get("price_semantics_version") != (
            "continuous_price_no_hard_gate_v1"
        ):
            raise ValueError("v4 binding price semantics mismatch")
        revision = binding.get("calibration_revision")
        if not isinstance(revision, str) or not _GIT_REVISION_PATTERN.fullmatch(
            revision
        ):
            raise ValueError("v4 binding calibration_revision is invalid")
        for key in (
            "candidate_policy_hash",
            "fixed_policy_report_sha256",
            "kernel_scale_report_sha256",
            "candidate_hash",
            "frozen_parameters_sha256",
            "bundle_sha256",
        ):
            value = binding.get(key)
            if not isinstance(value, str) or not _SHA256_PATTERN.fullmatch(
                value
            ):
                raise ValueError(f"v4 frozen_parameter_binding {key} is invalid")
        return MappingProxyType(dict(binding))
    quantity_gate = candidate_pairing.get("quantity_gate_fraction")
    price_gate = candidate_pairing.get("limit_price_gate_ticks")
    quantity_pending = quantity_gate == PENDING_CALIBRATION
    price_pending = price_gate == PENDING_CALIBRATION
    binding = document.get("frozen_parameter_binding")
    if quantity_pending or price_pending:
        if not (quantity_pending and price_pending):
            raise ValueError("candidate gates cannot mix pending and frozen values")
        if study_id == INTRADAY_FEASIBILITY_STUDY_ID:
            expected_pending = {
                "schema_version": INTRADAY_CANDIDATE_GATE_BINDING_SCHEMA,
                "status": PENDING_CALIBRATION,
            }
            if not isinstance(binding, Mapping) or dict(binding) != expected_pending:
                raise ValueError(
                    "v3 pending candidate gates require the exact pending "
                    "frozen_parameter_binding"
                )
            return MappingProxyType(dict(binding))
        if binding is not None:
            raise ValueError(
                "legacy pending candidate gates cannot declare "
                "frozen_parameter_binding"
            )
        return MappingProxyType({})

    if isinstance(quantity_gate, bool) or not isinstance(
        quantity_gate, (int, float)
    ):
        raise ValueError("frozen quantity gate must be numeric")
    if float(quantity_gate) not in INTRADAY_QUANTITY_GATE_GRID:
        raise ValueError("frozen quantity gate is outside the approved grid")
    if isinstance(price_gate, bool) or not isinstance(price_gate, int):
        raise ValueError("frozen price gate must be an integer")
    if int(price_gate) not in INTRADAY_PRICE_GATE_GRID:
        raise ValueError("frozen price gate is outside the approved grid")
    if not isinstance(binding, Mapping):
        raise ValueError(
            "frozen candidate gates require frozen_parameter_binding"
        )
    expected_binding_schema = (
        INTRADAY_CANDIDATE_GATE_BINDING_SCHEMA
        if study_id == INTRADAY_FEASIBILITY_STUDY_ID
        else LEGACY_INTRADAY_CANDIDATE_GATE_BINDING_SCHEMA
    )
    if binding.get("schema_version") != expected_binding_schema:
        raise ValueError("frozen_parameter_binding schema mismatch")
    if study_id == INTRADAY_FEASIBILITY_STUDY_ID and binding.get("status") != "frozen":
        raise ValueError("v3 frozen_parameter_binding status must be frozen")
    approval_record = binding.get("approval_record")
    if not isinstance(approval_record, str) or not approval_record.strip():
        raise ValueError("frozen_parameter_binding approval_record is required")
    revision = binding.get("calibration_revision")
    if not isinstance(revision, str) or not _GIT_REVISION_PATTERN.fullmatch(
        revision
    ):
        raise ValueError(
            "frozen_parameter_binding calibration_revision is invalid"
        )
    if binding.get("approved_quantity_gate_fraction") != float(quantity_gate):
        raise ValueError(
            "frozen_parameter_binding approved quantity gate mismatch"
        )
    if binding.get("approved_limit_price_gate_ticks") != int(price_gate):
        raise ValueError(
            "frozen_parameter_binding approved price gate mismatch"
        )
    for key in (
        "gate_report_sha256",
        "candidate_gate_matrix_sha256",
        "candidate_hash",
        "frozen_parameters_sha256",
    ):
        value = binding.get(key)
        if not isinstance(value, str) or not _SHA256_PATTERN.fullmatch(value):
            raise ValueError(f"frozen_parameter_binding {key} is invalid")
    return MappingProxyType(dict(binding))


def reject_forbidden_calibration_columns(
    columns: Sequence[object],
    *,
    forbidden_patterns: Sequence[str] = ("return", "label", "target", "future", "ic"),
) -> None:
    forbidden: list[str] = []
    for column in columns:
        text = str(column)
        normalised = text.casefold()
        if any(pattern.casefold() in normalised for pattern in forbidden_patterns):
            forbidden.append(text)
    if forbidden:
        raise ValueError(
            "calibration schema contains forbidden return/label/target/future/IC fields: "
            + ", ".join(sorted(forbidden))
        )


def _load_parameter_semantics_document(
    source: Path,
    *,
    seen: frozenset[Path],
) -> dict[str, object]:
    if source in seen:
        raise ValueError(f"parameter semantics inheritance cycle: {source}")
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("parameter semantics must be a mapping")
    document = deepcopy(dict(raw))
    base_value = document.pop("extends", None)
    if base_value is None:
        return document
    if not isinstance(base_value, str) or not base_value.strip():
        raise ValueError("parameter semantics extends must be a relative path")
    base_path = Path(base_value)
    if base_path.is_absolute():
        raise ValueError("parameter semantics extends must be a relative path")
    allowed_overlay_keys = {
        "schema_version",
        "study_id",
        "window_rebind",
    }
    unexpected = set(document).difference(allowed_overlay_keys)
    if unexpected:
        raise ValueError(
            "derived parameter semantics contains unsupported overrides: "
            + ", ".join(sorted(unexpected))
        )
    inherited = _load_parameter_semantics_document(
        (source.parent / base_path).resolve(),
        seen=seen | {source},
    )
    if document.get("schema_version") != inherited.get("schema_version"):
        raise ValueError("derived parameter semantics schema_version mismatch")
    rebind = document.get("window_rebind")
    if not isinstance(rebind, Mapping) or set(rebind) != {
        "source_window_id",
        "target_window_id",
        "start_inclusive",
        "end_exclusive",
    }:
        raise ValueError("derived parameter semantics window_rebind is invalid")
    source_window_id = str(rebind["source_window_id"])
    target_window_id = str(rebind["target_window_id"])
    calibration = _mapping(inherited, "calibration")
    windows = _mapping(calibration, "windows")
    if set(windows) != {source_window_id}:
        raise ValueError("derived semantics source window is not uniquely bound")
    calibration["windows"] = {
        target_window_id: {
            "start_inclusive": str(rebind["start_inclusive"]),
            "end_exclusive": str(rebind["end_exclusive"]),
        }
    }
    parameters = _mapping(inherited, "parameters")
    for name, declaration in parameters.items():
        if not isinstance(declaration, Mapping):
            raise ValueError(f"parameter {name} declaration must be a mapping")
        if declaration.get("window_scope") != source_window_id:
            raise ValueError(
                f"parameter {name} is not bound to derived source window"
            )
        parameters[name] = {**dict(declaration), "window_scope": target_window_id}
    inherited["study_id"] = str(document.get("study_id", ""))
    inherited["calibration"] = calibration
    inherited["parameters"] = parameters
    return inherited


def _mapping(mapping: Mapping[str, object], key: str) -> dict[str, object]:
    value = mapping.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"{key} must be a mapping")
    return dict(value)


def _ladder(
    mapping: Mapping[str, object], key: str, expected_levels: tuple[int, ...]
) -> list[dict[str, object]]:
    value = mapping.get(key)
    if not isinstance(value, list):
        raise ValueError(f"{key} fallback ladder must be a list")
    result: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise ValueError(f"{key} fallback level must be a mapping")
        result.append(dict(item))
    if tuple(int(item.get("level", -1)) for item in result) != expected_levels:
        raise ValueError(f"{key} fallback ladder levels are not frozen")
    return result


def _contains_pending_calibration(value: object) -> bool:
    if value == "pending_calibration":
        return True
    if isinstance(value, Mapping):
        return any(_contains_pending_calibration(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_pending_calibration(item) for item in value)
    return False


def _validate_gate_value(
    value: object,
    *,
    name: str,
    integer: bool,
) -> None:
    if value == PENDING_CALIBRATION:
        return
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a non-negative finite value")
    if integer:
        if not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
        return
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a non-negative finite value") from exc
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{name} must be a non-negative finite value")
