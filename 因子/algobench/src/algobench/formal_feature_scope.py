"""Retained output dependencies for the frozen 256-column old-factor source."""
from dataclasses import replace
from types import MappingProxyType

from .formal_model328_manifest import content_hash, source_columns, validate_feature_manifest


TRANSFER_REFERENCE = "feature_scope_reference"


def feature_scope_for_transfer(telemetry, *, scope, scope_sha256):
    """股票工作项引用冻结定义，日级父引擎拥有其规范正文。"""
    result = dict(telemetry)
    if TRANSFER_REFERENCE in result:
        raise ValueError("stock telemetry already contains a feature scope reference")
    if "feature_scope" in result:
        if scope is None or result["feature_scope"] is not scope or not scope_sha256:
            raise ValueError("stock telemetry feature scope differs from its frozen engine")
        del result["feature_scope"]
        result[TRANSFER_REFERENCE] = scope_sha256
    return result


def restore_feature_scope_transfer(telemetry, *, scope, scope_sha256):
    result = dict(telemetry)
    if TRANSFER_REFERENCE in result:
        if (scope is None or not scope_sha256 or "feature_scope" in result
                or result.pop(TRANSFER_REFERENCE) != scope_sha256):
            raise ValueError("stock feature scope reference differs from the parent engine")
        result["feature_scope"] = scope
    return result


def dependency_inventory(registry, manifest):
    selected = set(source_columns(manifest, "old"))
    rows = [dict(item) for item in registry.manifest if item["factor_id"] in selected]
    states = {item["context"] for item in rows if item["kind"] == "window_state_interaction"}
    purposes = {item["component_id"] for item in rows if item["kind"] == "algorithm_purpose"}
    # p32/p33 consume z10/z11/z12; both are excluded by this frozen model.
    if purposes.intersection({"p32_high_algo_illiquid", "p33_low_algo_illiquid"}):
        states.update(name for name in registry.window_states if name.startswith(("z10_", "z11_", "z12_")))
    result = dict(feature_manifest_sha256=manifest.get("feature_manifest_sha256", manifest["content_sha256"]), outputs=list(source_columns(manifest, "old")),
        output_dependencies=rows,
        retained_window_states=[name for name in registry.window_states if name in states],
        skipped_window_states=[name for name in registry.window_states if name not in states],
        retained_purposes=[name for name in registry.purposes if name in purposes],
        skipped_purposes=[name for name in registry.purposes if name not in purposes],
        internal_scorers=list(registry.scorers), internal_diagnostics=list(registry.diagnostics),
        shared_dependencies={"F40": "f40, f54-f57 consensus, refresh and p03 consumers",
            "F42/BBO": "all twelve response outputs and mechanism consensus",
            "f12": "both frozen input directions and mechanism consensus",
            "diagnostic_scores": "order contexts and required order audit"},
        structural_parameter_group_count=9)
    if manifest.get("schema_version") in ("open5m-corrected-344-scope-v1", "open5m-corrected-344-scope-v2", "open5m-corrected-344-scope-v3"):
        from .formal_calibration_scope import CORRECTED344_GROUPS, PARAMETER_SUPPORTS
        consumers = []
        for row in rows:
            number = int(row["logical_factor_id"].split("_", 1)[0][1:])
            shared = row["kind"] != "base_scorer_projection"
            groups = []
            for group, direct in (("f16_priority_scales", 16), ("f31_bottleneck_threshold", 31),
                                  ("f40_matching_gates", 40), ("lambda40", 40), ("lambda42", 42)):
                if shared or number == direct:
                    groups.append(group)
            if row.get("context") == "x28_absolute_best_depth":
                groups.append("f85_depth_scale")
            if row.get("context") in {"z03_realized_semivariance_balance", "z09_detected_jump_path_share"}:
                groups.append("lambda_RV")
            if row.get("component_id") in {"p03_maker_depletion_refill", "p35_refill_minus_withdrawal"}:
                groups.append("p03_depletion_scale")
            consumers.append(dict(output=row["factor_id"], scorer=row["source_scorer"],
                                  state=row.get("context"), purpose=row.get("component_id"),
                                  parameter_groups=groups,
                                  supports=[support for group in groups for support in PARAMETER_SUPPORTS[group]]))
        result.update(structural_parameter_group_count=8, active_parameter_groups=list(CORRECTED344_GROUPS),
                      parameter_consumers=consumers, parameter_supports={k: list(PARAMETER_SUPPORTS[k]) for k in CORRECTED344_GROUPS},
                      excluded_parameter_groups={"z12_depth_scales": "excluded/no_active_consumer"})
    return result


def scoped_registry(registry, manifest):
    if (any(row.get('source_specification_id') in {'f26_default_v2', 'f27_default_v2'} for row in registry.manifest)
            or manifest.get('schema_version') == 'open5m-corrected-344-scope-v2'):
        raise ValueError('已否决：2026-10-26 G3；v6 登记与 v2 范围不得用于正式用途')
    manifest = validate_feature_manifest(manifest, registry=registry)
    inventory = dependency_inventory(registry, manifest)
    selected = set(inventory["outputs"])
    states = set(inventory["retained_window_states"])
    purposes = set(inventory["retained_purposes"])
    pairs = [(a, b) for a, b in zip(registry.window_states, registry.window_state_factor_ids, strict=True) if a in states]
    purpose_pairs = [(a, b) for a, b in zip(registry.purposes, registry.purpose_factor_ids, strict=True) if a in purposes]
    return replace(registry,
        formal_factor_ids=tuple(inventory["outputs"]), diagnostic_factor_ids=(),
        window_states=tuple(a for a, _ in pairs), window_state_factor_ids=tuple(b for _, b in pairs),
        purposes=tuple(a for a, _ in purpose_pairs), purpose_factor_ids=tuple(b for _, b in purpose_pairs),
        manifest=tuple(MappingProxyType(dict(item)) for item in registry.manifest if item["factor_id"] in selected),
        registry_hash=content_hash(dict(base_registry_hash=registry.registry_hash, dependency_inventory=inventory)))
