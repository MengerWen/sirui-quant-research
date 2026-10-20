"""Authorized Open5m structural calibration date inventories."""

SELECTED_DATES_SHA256 = "1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39"
FULL_DATES_SHA256 = "1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1"

CORRECTED344_GROUPS = ("f16_priority_scales", "f31_bottleneck_threshold", "f40_matching_gates",
                       "lambda40", "lambda42", "f85_depth_scale", "lambda_RV", "p03_depletion_scale")
PARAMETER_SUPPORTS = {
    "f16_priority_scales": ("f16.queue_improvement_ratio", "f16.price_priority_ticks"),
    "f31_bottleneck_threshold": ("f31.bottleneck_quality",),
    "f40_matching_gates": ("f40.episode_gap_seconds", "f40.episode_gap_events", "f40.search_gap_seconds",
                            "f40.search_gap_events", "f40.price_distance_ticks", "f40.path_transitions"),
    "lambda40": ("lambda40.best_W",), "lambda42": ("lambda42.best_R",),
    "f85_depth_scale": ("f85.two_sided_best_depth",), "lambda_RV": ("lambda_RV.v32",),
    "z12_depth_scales": ("z12.bid_top5_depth", "z12.ask_top5_depth"),
    "p03_depletion_scale": ("p03.depletion",),
}

CORRECTED344_RUN_SCHEMA = "open5m-structural-calibration-corrected-344-run-v1"


def validated_parameter_groups(groups=None):
    historical = tuple(PARAMETER_SUPPORTS)
    result = historical if groups is None else tuple(groups)
    if result not in (historical, CORRECTED344_GROUPS):
        raise ValueError("active groups require the exact historical nine or corrected 344 eight groups")
    return result


def configured_parameter_groups(config):
    section = config["structural_calibration"]
    groups = validated_parameter_groups(section.get("parameter_groups", ()))
    expected = CORRECTED344_GROUPS if section.get("schema_version") == CORRECTED344_RUN_SCHEMA else tuple(PARAMETER_SUPPORTS)
    if groups != expected:
        raise ValueError("active groups differ from the structural run schema")
    return groups


def corrected344_scope_identity(config):
    section = config["structural_calibration"]
    if section.get("schema_version") != CORRECTED344_RUN_SCHEMA:
        return None
    from .formal_corrected344_manifest import load_corrected344_manifest
    scope = load_corrected344_manifest()
    keys = ("content_sha256", "feature_manifest_sha256", "dependency_inventory_sha256")
    identity = {key: scope[key] for key in keys}
    if section.get("feature_scope_identity") != identity:
        raise ValueError("corrected 344 feature scope identity differs")
    if section.get("skip_r19_only_supports") or section.get("reuse_depth_supports"):
        raise ValueError("corrected 344 requires fresh active groups")
    return identity


def validate_date_inventory(count, sha256):
    if {200: SELECTED_DATES_SHA256, 601: FULL_DATES_SHA256}.get(count) != sha256:
        raise ValueError("requires the complete authorized 200- or 601-date SHA-256")


def calibration_scope(count):
    return "full_period_601_dates" if count == 601 else "L1_market_regime_selected_200_dates"
