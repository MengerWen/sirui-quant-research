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
    return dict(feature_manifest_sha256=manifest["content_sha256"], outputs=list(source_columns(manifest, "old")),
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


def scoped_registry(registry, manifest):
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
