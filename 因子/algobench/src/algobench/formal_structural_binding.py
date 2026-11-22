"""将九组冻结参数绑定到目标因子及股票深度尺度。"""

from copy import deepcopy
from functools import lru_cache
import os
from pathlib import Path
import subprocess
import hashlib
import json
import math

from .formal_structural_calibration import PARAMETER_GROUP_IDS
from .formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT

SELECTED_DATES_SHA256 = "1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39"
RUNTIME_SCHEMA = "formal_open5m_runtime_parameters_v1"
KERNEL_SCHEMA = "formal_kernel_scales_open5m_2024_2026q2_v1"
KERNEL_FIELDS = ("theta_wall_seconds", "theta_events", "theta_qty", "theta_price_ticks", "theta_bbo_ticks", "theta_marketability_ticks")


class SSEStructuralCalibrationRequired(ValueError):
    """SSE scoring requires its own metadata and frozen parameter groups."""


def structural_content_hash(bundle):
    return hashlib.sha256(json.dumps(bundle, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_structural_binding(bundle, *, benchmark_only=False):
    if bundle.get("schema_version") in ("open5m-structural-calibration-corrected-344-bundle-v1", "open5m-structural-calibration-corrected-344-bundle-v2"):
        from .formal_runtime_corrected344 import corrected344_structural_binding
        if benchmark_only:
            raise ValueError("corrected 344 runtime requires full-period structural parameters")
        return corrected344_structural_binding(bundle)
    groups = bundle.get("parameter_groups", {})
    if set(groups) != set(PARAMETER_GROUP_IDS):
        raise ValueError("structural binding must contain exactly nine parameter groups")
    if bundle.get("calibration_status") != "complete" or not bundle.get("f40_staged_content_sha256"):
        raise ValueError("structural binding requires completed staged calibration")
    if bundle.get("input_policy", {}).get("labels_or_returns_read") is not False:
        raise ValueError("structural calibration may not read return labels")
    dates = bundle.get("dates", [])
    if len(dates) != len(set(dates)) or len(dates) != bundle.get("selected_date_count"):
        raise ValueError("structural binding date inventory is invalid")
    if benchmark_only:
        if len(dates) != 1:
            raise ValueError("benchmark structural binding is restricted to one date")
    elif len(dates) != 200 or bundle.get("selected_dates_sha256") != SELECTED_DATES_SHA256:
        raise ValueError("formal structural binding requires the authorized exact 200 dates")
    if not benchmark_only:
        if bundle.get("parameter_contracts") != PARAMETER_CONTRACTS or bundle.get("execution_contract") != PARAMETER_EXECUTION_CONTRACT:
            raise ValueError("structural parameter mathematical compatibility mismatch")
        if bundle.get("factor_bank_parameter_conformance") is not True or not bundle.get("kernel_source"):
            raise ValueError("formal structural parameters have not passed conformance")
    _validate_structural_group_values(groups)
    return {"bundle": deepcopy(bundle), "content_sha256": structural_content_hash(bundle), "benchmark_only": bool(benchmark_only)}


def _validate_structural_group_values(groups):
    required = {"f16_priority_scales": ("c_queue", "c_priceprio"), "f31_bottleneck_threshold": ("tau_hc",),
        "f40_matching_gates": ("episode_wall_seconds", "episode_event_gate", "search_wall_seconds", "search_event_gate", "price_upper_ticks", "theta40_L"),
        "lambda40": ("lambda40",), "lambda42": ("lambda42",), "lambda_RV": ("lambda_RV",), "p03_depletion_scale": ("theta_D_p03",)}
    for group, fields in required.items():
        for field in fields:
            _positive(groups[group]["values"].get(field), f"{group}.{field}")
    if not 0 < groups["f31_bottleneck_threshold"]["values"]["tau_hc"] < 1:
        raise ValueError("tau_hc must lie in (0, 1)")
    if groups["f40_matching_gates"]["values"].get("merge_rounds") not in (1, 2):
        raise ValueError("F40 binding requires completed matching and path calibration")
    depth_scales = [("f85", groups["f85_depth_scale"]["values"]["group_depth_scales"])]
    if "z12_depth_scales" in groups:
        depth_scales.extend(("z12_" + side, groups["z12_depth_scales"]["values"]["group_depth_scales"][side]) for side in ("bid", "ask"))
    for name, scales in depth_scales:
        _positive(scales.get("global", {}).get("global"), name + " global fallback")
        for level in scales.values():
            for value in level.values():
                _positive(value, name + " depth scale")


def overlay_structural_scales(document, binding):
    result = deepcopy(document)
    groups = binding["bundle"]["parameter_groups"]
    for record in result["records"]:
        params = result["parameter_sets"][record["params_set_id"]]
        params["contract_version"] = 2
        if record["base_logic"] == "queue_priority_component":
            params["c_queue_improvement"] = groups["f16_priority_scales"]["values"]["c_queue"]
            params["c_price"] = groups["f16_priority_scales"]["values"]["c_priceprio"]
        if record["base_logic"] == "best_quote_response":
            params["lambda42"] = groups["lambda42"]["values"]["lambda42"]
        if record["base_logic"] == "high_confidence_run":
            params["tau_hc"] = groups["f31_bottleneck_threshold"]["values"]["tau_hc"]
    result["open5m_structural_parameters"] = binding
    return result


def resolve_stock_metadata(binding, code, date=None):
    code = str(code).zfill(6)
    f85 = binding["bundle"]["parameter_groups"]["f85_depth_scale"]["values"]
    metadata = f85.get("stock_metadata", {}).get(code)
    if date is not None and code in f85.get("stock_metadata_history", {}):
        metadata = None
        for entry in f85["stock_metadata_history"][code]:
            if entry["date"] > str(date):
                break
            metadata = {key: entry[key] for key in ("exchange", "board", "liquidity")}
    if date is not None and code in binding.get('additional_stock_metadata', {}):
        if code in f85.get('stock_metadata_history', {}):
            raise ValueError('增量元数据不能覆盖冻结证券历史')
        metadata = None
        for entry in binding['additional_stock_metadata'][code]:
            if entry['date'] > str(date):
                break
            metadata = {key: entry[key] for key in ('exchange','board','liquidity')}
    if code.startswith("6"):
        groups = binding["bundle"]["parameter_groups"]
        missing = [name for name in groups
                   if "XSHG" not in groups[name].get("calibrated_exchanges", ())]
        if metadata is None or metadata.get("exchange") != "XSHG" or missing:
            raise SSEStructuralCalibrationRequired(
                f"resolve_stock_structural_scales: {code} needs XSHG stock_metadata and "
                f"SSE-calibrated parameter groups {missing}; SZSE/global fallback is forbidden")
    if metadata is None:
        metadata = {"exchange": "XSHE", "board": "ChiNext" if code.startswith("3") else "Main", "liquidity": "global"}
    return dict(metadata)


def resolve_stock_structural_scales(binding, code, date=None):
    groups = binding["bundle"]["parameter_groups"]
    code = str(code).zfill(6)
    f85 = groups["f85_depth_scale"]["values"]
    metadata = resolve_stock_metadata(binding, code, date=date)
    full_key = "|".join(str(metadata[x]) for x in ("exchange", "board", "liquidity"))
    depth = f85["theta_D_f85_by_exchange_board_liquidity"].get(full_key)
    if depth is None:
        depth_value = _fallback(f85["group_depth_scales"], groups["f85_depth_scale"]["sample_quality"]["groups"], metadata)
    else:
        depth_value = depth["theta_D_f85"]
    side_scales = dict(bid=None, ask=None)
    if "z12_depth_scales" in groups:
        z12 = groups["z12_depth_scales"]["values"]
        stock = z12["depth_scale_by_stock"].get(code)
        for side in ("bid", "ask"):
            value = (stock[side]["depth_scale"] if stock is not None else
                _fallback(z12["group_depth_scales"][side], groups["z12_depth_scales"]["sample_quality"][side]["groups"], metadata))
            side_scales[side] = _positive(value, side + " depth")
    return {"depth_scale": _positive(depth_value, "f85 depth"),
        "bid_depth_scale": side_scales["bid"], "ask_depth_scale": side_scales["ask"],
        "lambda_rv": groups["lambda_RV"]["values"]["lambda_RV"],
        "theta_p03": groups["p03_depletion_scale"]["values"]["theta_D_p03"]}


def resolve_stock_scales_batch(binding, requests):
    """Resolve one ordered batch using its frozen structural parameters."""
    rows = [(str(code).zfill(6), str(day) if day is not None else None) for code, day in requests]
    if not rows:
        return []
    binary = _scale_binary()
    if binary is None:
        return [resolve_stock_structural_scales(binding, code, date=day) for code, day in rows]
    result, = _run_scale_batches(binary, binding, [rows])
    if not isinstance(result, list) or len(result) != len(rows):
        raise ValueError("native stock scale result count differs")
    return result


def validate_stock_scale_days(binding, members):
    """Check each stock at its effective date, then return the number checked."""
    binary = _scale_binary()
    if binary is None:
        checked = 0
        for day, codes in members.items():
            for code in codes:
                resolve_stock_structural_scales(binding, code, date=day)
                checked += 1
        return checked
    batches = [{"date": str(day), "codes": [str(code).zfill(6) for code in codes]}
               for day, codes in members.items()]
    counts = _run_scale_batches(binary, binding, batches)
    if counts != [len(batch["codes"]) for batch in batches]:
        raise ValueError("native stock scale coverage differs")
    return sum(counts)


def _run_scale_batches(binary, binding, batches):
    groups = binding["bundle"]["parameter_groups"]
    # Other groups contribute only their exchange coverage to this lookup.
    lookup = {name: {"calibrated_exchanges": group.get("calibrated_exchanges", [])}
              for name, group in groups.items()}
    for name in ("f85_depth_scale", "z12_depth_scales", "lambda_RV", "p03_depletion_scale"):
        if name in groups:
            lookup[name]["values"] = groups[name]["values"]
            if name in ("f85_depth_scale", "z12_depth_scales"):
                lookup[name]["sample_quality"] = groups[name]["sample_quality"]
    document = {"parameter_groups": lookup, "additional_stock_metadata": binding.get("additional_stock_metadata", {})}
    encode = lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload = "\n".join([encode(document), *(encode(batch) for batch in batches)]) + "\n"
    completed = subprocess.run([str(binary)], input=payload.encode(), capture_output=True)
    if completed.returncode:
        error = SSEStructuralCalibrationRequired if completed.returncode == 3 else ValueError
        raise error(completed.stderr.decode("utf-8", "replace").strip() or "stock scale lookup failed")
    return [json.loads(line) for line in completed.stdout.splitlines()]


@lru_cache(maxsize=1)
def _scale_binary():
    mode = os.environ.get("SIRUI_STOCK_SCALE_ENGINE", "auto")
    if mode not in ("auto", "native", "python"):
        raise ValueError("stock scale engine must be auto, native or python")
    if mode == "python":
        return None
    root = Path(__file__).resolve().parents[4]
    explicit = os.environ.get("SIRUI_STOCK_SCALE_BINARY")
    name = "stock_structural_scales.exe" if os.name == "nt" else "stock_structural_scales"
    binary = Path(explicit) if explicit else root / ".local-output/native/bin" / name
    if not explicit and mode == "auto" and not binary.is_file():
        return None
    from .formal_kernel_fit_native import _digest
    expected = {"abi": 1, "source_sha256": _digest(root / "因子/algobench/native/stock_structural_scales.cpp"),
                "json_header_sha256": _digest(root / "third_party/nlohmann-json/json.hpp")}
    if json.loads(subprocess.check_output([str(binary), "--identity"], timeout=15)) != expected:
        raise ValueError("stock scale executable differs from checked-out source")
    return binary


def _fallback(scales, quality, metadata):
    keys = {"exchange_board_liquidity": "|".join(str(metadata[x]) for x in ("exchange", "board", "liquidity")),
        "exchange_board": "|".join(str(metadata[x]) for x in ("exchange", "board")), "exchange": metadata["exchange"], "global": "global"}
    for level, key in keys.items():
        if level == "exchange_board_liquidity" and metadata["liquidity"] in {"", "global", "unknown"}:
            continue
        if quality.get(level, {}).get(key, {}).get("eligible_stock_days", 0) >= (1 if level == "global" else 50):
            return _positive(scales[level][key], "depth fallback")
    raise ValueError("no frozen depth fallback for stock")


def _positive(value, name):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return float(value)


def validate_kernel_bundle(bundle):
    if bundle.get("schema_version") != KERNEL_SCHEMA:
        raise ValueError("runtime requires the full-period Open5m kernel calibration")
    if bundle.get("bundle_sha256") != structural_content_hash({k: v for k, v in bundle.items() if k != "bundle_sha256"}):
        raise ValueError("kernel calibration content hash mismatch")
    dates = bundle.get("dates", [])
    if len(dates) != 601 or dates != sorted(set(dates)) or dates[0] != "2024-01-02" or dates[-1] != "2026-06-30":
        raise ValueError("kernel calibration requires the complete 601-date inventory")
    return kernel_scale_values(bundle)


def kernel_scale_values(bundle):
    if set(bundle.get("scales", {})) != set(KERNEL_FIELDS) or bundle.get("estimator", {}).get("p") != 1:
        raise ValueError("kernel scale inventory or exponent differs from the contract")
    if bundle.get("candidate_policy", {}).get("pair_candidate_window_nanoseconds") != 3_110_000_000:
        raise ValueError("kernel candidate horizon must be 3.11 seconds")
    return {key: _positive(bundle["scales"][key]["theta"], key) for key in KERNEL_FIELDS}


def build_runtime_parameters(kernel, structural, *, window_spec, source_files, benchmark_only=False):
    if structural.get("schema_version") in ("open5m-structural-calibration-corrected-344-bundle-v1", "open5m-structural-calibration-corrected-344-bundle-v2"):
        raise ValueError("corrected 344 parameters require their independent runtime schema")
    from .formal_candidate_gates import CandidateGateConfig
    parameters = validate_kernel_bundle(kernel)
    binding = validate_structural_binding(structural, benchmark_only=benchmark_only)
    kernel_source = structural.get("kernel_source")
    if kernel_source is not None and kernel_source["sha256"] != source_files["kernel"]["sha256"]:
        raise ValueError("structural calibration used a different kernel bundle")
    gate = CandidateGateConfig(pair_horizon_seconds=3.11, quantity_gate_fraction=.1, response_lookback_seconds=3.11)
    result = {"schema_version": RUNTIME_SCHEMA, "parameters": parameters,
        "kernel_calibration": deepcopy(kernel), "structural_calibration": deepcopy(structural),
        "structural_calibration_content_sha256": binding["content_sha256"], "structural_benchmark_only": benchmark_only,
        "candidate_gate_config_hash": gate.config_hash, "source_files": deepcopy(source_files),
        "execution_policy": "score_only_frozen_parameters_no_calibration",
        "calibration": {"factor_window_id": window_spec.window_id, "factor_window_token": window_spec.output_token,
            "factor_window_spec_hash": window_spec.spec_hash, "return_labels_read": False,
            "kernel_date_count": 601, "structural_date_count": len(structural["dates"]),
            "evaluation_kind": "full_period_observational"}}
    result["bundle_content_sha256"] = structural_content_hash(result)
    return result


def validate_runtime_parameters(document, *, window_spec=None):
    from .formal_candidate_gates import CandidateGateConfig
    if document.get("schema_version") != RUNTIME_SCHEMA:
        raise ValueError("unsupported Open5m runtime parameter schema")
    if document.get("structural_calibration", {}).get("schema_version") == "open5m-structural-calibration-corrected-344-bundle-v1":
        raise ValueError("corrected 344 parameters require their independent runtime schema")
    if document.get("bundle_content_sha256") != structural_content_hash({k: v for k, v in document.items() if k != "bundle_content_sha256"}):
        raise ValueError("runtime parameter content hash mismatch")
    parameters = validate_kernel_bundle(document["kernel_calibration"])
    if parameters != document.get("parameters"):
        raise ValueError("runtime scales differ from the frozen kernel calibration")
    binding = validate_structural_binding(document["structural_calibration"], benchmark_only=document.get("structural_benchmark_only", False))
    if binding["content_sha256"] != document.get("structural_calibration_content_sha256"):
        raise ValueError("runtime structural content hash mismatch")
    calibration = document["calibration"]
    if calibration.get("return_labels_read") is not False or calibration.get("kernel_date_count") != 601 or calibration.get("structural_date_count") != len(binding["bundle"]["dates"]):
        raise ValueError("runtime calibration scope mismatch")
    if window_spec is not None:
        expected = {"factor_window_id": window_spec.window_id, "factor_window_token": window_spec.output_token, "factor_window_spec_hash": window_spec.spec_hash}
        if window_spec.window_id != "open5m_v1" or any(calibration.get(k) != v for k, v in expected.items()):
            raise ValueError("runtime window identity mismatch")
    gate = CandidateGateConfig(pair_horizon_seconds=3.11, quantity_gate_fraction=.1, response_lookback_seconds=3.11)
    if document.get("candidate_gate_config_hash") != gate.config_hash:
        raise ValueError("runtime candidate gate hash mismatch")
    return gate
