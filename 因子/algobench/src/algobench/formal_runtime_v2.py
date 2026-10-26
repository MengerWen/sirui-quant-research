"""Frozen stock-day kernels with explicit provenance for nine structural groups."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .formal_calibration_scope import validate_date_inventory
from .formal_grouped_kernel_parameters import table_from_reference
from .formal_structural_binding import (
    KERNEL_FIELDS, structural_content_hash, validate_runtime_parameters,
    _validate_structural_group_values,
)
from .formal_structural_calibration import PARAMETER_GROUP_IDS
from .formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT
from .grouped_kernel_calibration import file_sha256

RUNTIME_SCHEMA_V2 = "formal_open5m_runtime_parameters_v2"
REESTIMATED_GROUPS = frozenset({"f16_priority_scales", "f31_bottleneck_threshold", "f40_matching_gates",
                               "lambda40", "lambda42", "p03_depletion_scale", "f85_depth_scale"})
F85_SOURCE = "601d_kernel_independent_estimate"


def structural_group_source(group, *, regression=False):
    if regression or group not in REESTIMATED_GROUPS:
        return "r19"
    return F85_SOURCE if group == "f85_depth_scale" else "grouped_v1_estimate"


def date_inventory_hash(dates):
    return hashlib.sha256(("\n".join(dates) + "\n").encode()).hexdigest()


def current_replay_parameter_binding(document):
    """将正式参数准入绑定到实际定参来源的回放合同。"""
    from .replay_options import DEFAULT_REPLAY_OPTIONS
    from .formal_runtime_corrected344 import RUNTIME_SCHEMAS, validate_runtime_parameters_corrected344
    if document.get("schema_version") in RUNTIME_SCHEMAS:
        validate_runtime_parameters_corrected344(document)
        from .formal_calibration_scope import CORRECTED344_GROUPS
        return dict(schema_version="frozen-replay-parameter-binding-corrected-344-v1",
                    replay_options=deepcopy(document['structural_calibration']['replay_options']),
                    runtime_content_sha256=document["bundle_content_sha256"],
                    structural_content_sha256=document["structural_calibration_content_sha256"],
                    feature_scope_identity=document["feature_scope_identity"],
                    global_kernel_parameters=deepcopy(document["parameters"]),
                    structural_group_date_counts={group: 601 for group in CORRECTED344_GROUPS})
    expected = DEFAULT_REPLAY_OPTIONS.metadata()
    for component in ("kernel_calibration", "structural_calibration"):
        if document.get(component, {}).get("replay_options") != expected:
            raise ValueError(f"frozen parameters require current replay calibration provenance: {component}")
    if document.get("binding_regression_only") is True:
        raise ValueError("formal replay parameters require a complete calibration, not a binding regression")
    sources = document.get("group_sources", {})
    if set(sources) != set(PARAMETER_GROUP_IDS):
        raise ValueError("formal replay parameters require all nine structural group sources")
    if any(row.get("source") == "r19" for row in sources.values()):
        source = document["source_files"]["r19"]
        if file_sha256(source["path"]) != source["sha256"]:
            raise ValueError("reused structural calibration source hash mismatch")
        reused = json.loads(Path(source["path"]).read_text(encoding="utf-8"))
        if reused.get("structural_calibration", {}).get("replay_options") != expected:
            raise ValueError("reused structural parameters require current replay calibration provenance")
    reference = document["kernel_parameter_table"]
    table = table_from_reference(reference)
    if table.manifest.get("replay_options") != expected:
        raise ValueError("kernel parameter table requires current replay calibration provenance")
    return {"schema_version": "frozen-replay-parameter-binding-v1", "replay_options": expected,
            "runtime_content_sha256": document["bundle_content_sha256"],
            "structural_content_sha256": document["structural_calibration_content_sha256"],
            "kernel_parameter_table": deepcopy(reference),
            "structural_group_date_counts": {name: len(sources[name]["dates"]) for name in PARAMETER_GROUP_IDS}}


def validate_replay_parameter_preflight(preflight):
    from .replay_options import DEFAULT_REPLAY_OPTIONS
    binding = preflight.get("replay_parameter_binding", {})
    if (binding.get("schema_version") != "frozen-replay-parameter-binding-v1"
            or binding.get("replay_options") != DEFAULT_REPLAY_OPTIONS.metadata()
            or binding.get("runtime_content_sha256") != preflight.get("runtime_content_sha256")
            or binding.get("kernel_parameter_table") != preflight.get("kernel_parameter_table")
            or set(binding.get("structural_group_date_counts", {})) != set(PARAMETER_GROUP_IDS)
            or any(binding["structural_group_date_counts"][name] != (601 if name in REESTIMATED_GROUPS else 200)
                   for name in PARAMETER_GROUP_IDS)):
        raise ValueError("full recomputation requires verified current replay parameter provenance")
    return binding


def structural_binding_v2(document):
    bundle = document["structural_calibration"]
    groups = bundle.get("parameter_groups", {})
    if set(groups) != set(PARAMETER_GROUP_IDS) or set(document.get("group_sources", {})) != set(PARAMETER_GROUP_IDS):
        raise ValueError("v2 requires exactly nine structural groups and their sources")
    if (bundle.get("calibration_status") != "complete" or not bundle.get("f40_staged_content_sha256")
            or bundle.get("input_policy", {}).get("labels_or_returns_read") is not False):
        raise ValueError("v2 structural calibration is incomplete")
    if bundle.get("parameter_contracts") != PARAMETER_CONTRACTS or bundle.get("execution_contract") != PARAMETER_EXECUTION_CONTRACT:
        raise ValueError("v2 structural mathematical compatibility mismatch")
    r19_source = document["source_files"]["r19"]
    if file_sha256(r19_source["path"]) != r19_source["sha256"]:
        raise ValueError("R19 source file hash mismatch")
    r19 = json.loads(Path(r19_source["path"]).read_text(encoding="utf-8"))
    validate_runtime_parameters(r19)
    if r19["bundle_content_sha256"] != r19_source["content_sha256"]:
        raise ValueError("R19 source content identity mismatch")
    regression = document.get("binding_regression_only") is True
    for group in PARAMETER_GROUP_IDS:
        origin = document["group_sources"][group]
        expected_source = structural_group_source(group, regression=regression)
        dates = origin.get("dates", [])
        if origin.get("source") != expected_source or dates != sorted(set(dates)):
            raise ValueError(f"invalid structural group source: {group}")
        if expected_source == F85_SOURCE and origin.get("description") != "601 日重估、与核尺度无关":
            raise ValueError("invalid f85 source description")
        count = 200 if expected_source == "r19" else 601
        validate_date_inventory(count, origin.get("dates_sha256"))
        if len(dates) != count or date_inventory_hash(dates) != origin["dates_sha256"]:
            raise ValueError(f"structural group date inventory mismatch: {group}")
        if expected_source == "r19":
            if groups[group] != r19["structural_calibration"]["parameter_groups"][group]:
                raise ValueError(f"reused structural group differs from R19: {group}")
            if dates != r19["structural_calibration"]["dates"]:
                raise ValueError(f"R19 group date inventory differs: {group}")
        elif dates != bundle.get("dates"):
            raise ValueError(f"estimated structural group date inventory differs: {group}")
    _validate_structural_group_values(groups)
    digest = structural_content_hash(bundle)
    if digest != document.get("structural_calibration_content_sha256"):
        raise ValueError("v2 structural content hash mismatch")
    return {"bundle": deepcopy(bundle), "content_sha256": digest, "benchmark_only": False}


def validate_runtime_parameters_v2(document, *, window_spec=None):
    from .formal_candidate_gates import CandidateGateConfig
    if document.get("schema_version") != RUNTIME_SCHEMA_V2:
        raise ValueError("unsupported v2 runtime schema")
    if document.get("bundle_content_sha256") != structural_content_hash({k: v for k, v in document.items() if k != "bundle_content_sha256"}):
        raise ValueError("v2 runtime content hash mismatch")
    if "parameters" in document:
        raise ValueError("v2 kernels must reference a stock-day table")
    table = table_from_reference(document["kernel_parameter_table"])
    regression = document.get("binding_regression_only") is True
    if regression:
        if table.manifest.get("source") != "r19_constant_binding_regression" or table.manifest["date_count"] != 1:
            raise ValueError("binding regression requires one constant-R19 date")
    else:
        if (table.manifest.get("canary") is not False or table.manifest["date_count"] != 601
                or table.manifest.get("source") != "grouped_kernel_scales_szse_v1"
                or table.manifest.get("theta_cell_equality") is not True
                or table.manifest.get("fallback_usage_matches_pack") is not True):
            raise ValueError("formal v2 requires the complete 601-date kernel table")
        validate_date_inventory(601, table.manifest["dates_sha256"])
        if date_inventory_hash(table.manifest["dates"]) != table.manifest["dates_sha256"]:
            raise ValueError("v2 kernel table date inventory hash mismatch")
    binding = structural_binding_v2(document)
    if regression:
        r19 = json.loads(Path(document["source_files"]["r19"]["path"]).read_text(encoding="utf-8"))
        if (table.manifest.get("r19_runtime_sha256") != document["source_files"]["r19"]["sha256"]
                or table.manifest.get("r19_runtime_content_sha256") != r19["bundle_content_sha256"]):
            raise ValueError("constant parameter table R19 identity differs")
        table.validate_constant(r19["parameters"])
    calibration = document.get("calibration", {})
    if (calibration.get("return_labels_read") is not False or document.get("execution_policy") != "score_only_frozen_parameters_no_calibration"
            or document.get("kernel_calibration", {}).get("dates") != table.manifest["dates"]
            or calibration.get("kernel_date_count") != table.manifest["date_count"]
            or calibration.get("structural_date_count") != len(binding["bundle"]["dates"])):
        raise ValueError("v2 runtime scope mismatch")
    if window_spec is not None:
        expected = {"factor_window_id": window_spec.window_id, "factor_window_token": window_spec.output_token,
                    "factor_window_spec_hash": window_spec.spec_hash}
        if window_spec.window_id != "open5m_v1" or any(calibration.get(k) != v for k, v in expected.items()):
            raise ValueError("v2 runtime window identity mismatch")
    gate = CandidateGateConfig(pair_horizon_seconds=3.11, quantity_gate_fraction=.1, response_lookback_seconds=3.11)
    if document.get("candidate_gate_config_hash") != gate.config_hash:
        raise ValueError("v2 candidate gate hash mismatch")
    return gate


def build_runtime_parameters_v2(table_reference, structural, r19_path, *, window_spec, binding_regression_only=False):
    from .formal_candidate_gates import CandidateGateConfig
    table = table_from_reference(table_reference)
    r19_path = Path(r19_path).resolve()
    r19 = json.loads(r19_path.read_text(encoding="utf-8"))
    validate_runtime_parameters(r19)
    sources = {}
    for group in PARAMETER_GROUP_IDS:
        reused = binding_regression_only or group not in REESTIMATED_GROUPS
        dates = r19["structural_calibration"]["dates"] if reused else structural["dates"]
        sources[group] = {"source": structural_group_source(group, regression=binding_regression_only), "dates": list(dates),
                          "dates_sha256": date_inventory_hash(dates)}
        if sources[group]["source"] == F85_SOURCE:
            sources[group]["description"] = "601 日重估、与核尺度无关"
    gate = CandidateGateConfig(pair_horizon_seconds=3.11, quantity_gate_fraction=.1, response_lookback_seconds=3.11)
    result = {"schema_version": RUNTIME_SCHEMA_V2, "kernel_parameter_table": deepcopy(table_reference),
              "kernel_calibration": {"dates": table.manifest["dates"], "input_manifest_hash": table_reference["manifest_sha256"]},
              "structural_calibration": deepcopy(structural), "structural_calibration_content_sha256": structural_content_hash(structural),
              "structural_benchmark_only": False, "binding_regression_only": bool(binding_regression_only),
              "group_sources": sources, "source_files": {"r19": {"path": str(r19_path), "sha256": file_sha256(r19_path),
                                                                "content_sha256": r19["bundle_content_sha256"]}},
              "candidate_gate_config_hash": gate.config_hash, "execution_policy": "score_only_frozen_parameters_no_calibration",
              "calibration": {"factor_window_id": window_spec.window_id, "factor_window_token": window_spec.output_token,
                              "factor_window_spec_hash": window_spec.spec_hash, "return_labels_read": False,
                              "kernel_date_count": table.manifest["date_count"], "structural_date_count": len(structural["dates"])}}
    result["bundle_content_sha256"] = structural_content_hash(result)
    validate_runtime_parameters_v2(result, window_spec=window_spec)
    return result


def validate_runtime_document(document, *, window_spec=None):
    from .formal_runtime_corrected344 import RUNTIME_SCHEMAS, validate_runtime_parameters_corrected344
    if document.get("schema_version") in RUNTIME_SCHEMAS:
        return validate_runtime_parameters_corrected344(document, window_spec=window_spec)
    validator = validate_runtime_parameters_v2 if document.get("schema_version") == RUNTIME_SCHEMA_V2 else validate_runtime_parameters
    return validator(document, window_spec=window_spec)
