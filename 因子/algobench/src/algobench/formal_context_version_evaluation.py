"""Evaluate seven context formula versions using shared return and shape statistics."""

from .formal_purpose_version_evaluation import evaluate_projection_versions
from .ml.artifacts import atomic_write_json


def evaluate_context_versions(panel, registry, accepted, root, local_temp_root, *, nw_lag, publish_outputs):
    def domain_for(item):
        signed = item["version"] == "current" and item["factor_id"] in ("x04", "x26", "x27")
        return (-1., 1.) if signed else (0., 1.)
    result, _, _ = evaluate_projection_versions(panel, registry, accepted, root, local_temp_root,
        nw_lag=nw_lag, publish_outputs=publish_outputs, table_name="context_version_comparison",
        destination_name="context_versions", feature_count=28, domain_for=domain_for,
        input_contract="same frozen scoring inputs and algorithm union; only the seven stated L3 formulas differ")
    result["coverage"] = "mechanism_diagnostics/context_version_coverage.parquet"
    atomic_write_json(root/"context_versions/comparison.json", result)
    return result
