"""Explicit scope/runtime binding for production and the registered Z3-C contrast."""

Z3_OLD_RUNTIME_SHA = "7e086abb8abf3f33a1e97228c8cc9e6ba115e9a9c5a0de2fcfa6ab604d59dd25"
Z3_DATE = "2026-03-19"
Z3_CONTRAST = "z3_c_old_runtime"


def validate_scope_binding(manifest, binding, *, runtime_sha256, comparison_old_runtime=False):
    """Check a runtime binding whose source provenance has already been verified."""
    from .formal_runtime_corrected344 import scope_identity
    if binding.get("schema_version") != "frozen-replay-parameter-binding-corrected-344-v1":
        raise ValueError("benchmark requires the accepted corrected-344 global kernels")
    expected = {key: manifest[key] for key in
                ("content_sha256", "feature_manifest_sha256", "dependency_inventory_sha256")}
    if comparison_old_runtime:
        if (manifest["schema_version"] != "open5m-corrected-344-scope-v3"
                or runtime_sha256 != Z3_OLD_RUNTIME_SHA
                or binding.get("feature_scope_identity") != scope_identity()):
            raise ValueError("Z3-C requires the frozen old runtime and current v3 scope")
        return Z3_CONTRAST
    if binding.get("feature_scope_identity") != expected:
        raise ValueError("production scope differs from its frozen runtime")
    return "matched"


def validate_contrast_dates(contrast, dates):
    if contrast is not None and (contrast != Z3_CONTRAST or list(dates) != [Z3_DATE]):
        raise ValueError("Z3-C scope contrast is restricted to 2026-03-19")
