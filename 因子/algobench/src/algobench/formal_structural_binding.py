"""将九组冻结参数绑定到目标因子及股票深度尺度。"""

from copy import deepcopy
import hashlib
import json
import math

from .formal_structural_calibration import PARAMETER_GROUP_IDS

SELECTED_DATES_SHA256 = "1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39"


def structural_content_hash(bundle):
    return hashlib.sha256(json.dumps(bundle, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_structural_binding(bundle, *, benchmark_only=False):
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
    required = {"f16_priority_scales": ("c_queue", "c_priceprio"), "f31_bottleneck_threshold": ("tau_hc",),
        "f40_matching_gates": ("episode_wall_seconds", "episode_event_gate", "search_wall_seconds", "search_event_gate", "price_upper_ticks", "theta40_L"),
        "lambda40": ("lambda40",), "lambda42": ("lambda42",), "lambda_RV": ("lambda_RV",), "p03_depletion_scale": ("theta_D_p03",)}
    for group, fields in required.items():
        for field in fields:
            _positive(groups[group]["values"].get(field), f"{group}.{field}")
    if not 0 < groups["f31_bottleneck_threshold"]["values"]["tau_hc"] < 1:
        raise ValueError("tau_hc must lie in (0, 1)")
    if groups["f40_matching_gates"]["values"].get("merge_rounds") != 2:
        raise ValueError("F40 binding requires two completed rounds")
    return {"bundle": deepcopy(bundle), "content_sha256": structural_content_hash(bundle), "benchmark_only": bool(benchmark_only)}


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


def resolve_stock_structural_scales(binding, code):
    groups = binding["bundle"]["parameter_groups"]
    code = str(code).zfill(6)
    f85 = groups["f85_depth_scale"]["values"]
    metadata = f85.get("stock_metadata", {}).get(code)
    if metadata is None:
        metadata = {"exchange": "XSHE", "board": "ChiNext" if code.startswith("3") else "Main", "liquidity": "global"}
    full_key = "|".join(str(metadata[x]) for x in ("exchange", "board", "liquidity"))
    depth = f85["theta_D_f85_by_exchange_board_liquidity"].get(full_key)
    if depth is None:
        depth_value = _fallback(f85["group_depth_scales"], groups["f85_depth_scale"]["sample_quality"]["groups"], metadata)
    else:
        depth_value = depth["theta_D_f85"]
    z12 = groups["z12_depth_scales"]["values"]
    stock = z12["depth_scale_by_stock"].get(code)
    side_scales = {}
    for side in ("bid", "ask"):
        side_scales[side] = (stock[side]["depth_scale"] if stock is not None else
            _fallback(z12["group_depth_scales"][side], groups["z12_depth_scales"]["sample_quality"][side]["groups"], metadata))
    return {"depth_scale": _positive(depth_value, "f85 depth"),
        "bid_depth_scale": _positive(side_scales["bid"], "bid depth"), "ask_depth_scale": _positive(side_scales["ask"], "ask depth"),
        "lambda_rv": groups["lambda_RV"]["values"]["lambda_RV"],
        "theta_p03": groups["p03_depletion_scale"]["values"]["theta_D_p03"]}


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
