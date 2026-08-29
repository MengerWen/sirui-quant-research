from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "audit_open5m_l3_real_results.py"
SPEC = importlib.util.spec_from_file_location("audit_open5m_l3_real_results", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def test_projection_identity_errors_reproduce_directional_contract() -> None:
    buy = np.array([0.1, 0.4, 0.0])
    sell = np.array([0.2, 0.1, 0.0])
    values = np.column_stack(
        [buy + sell, buy, sell, buy - sell, np.abs(buy - sell)]
    )
    errors = audit.projection_identity_errors(
        values, {projection: i for i, projection in enumerate(audit.PROJECTIONS)}
    )
    assert max(errors) < 1.0e-15


def test_aggregate_context_coverage_uses_order_denominator() -> None:
    rows = [
        {
            "all_order_denominator": 100,
            "unknown_side_order_count": 2,
            "order_contexts": {
                "missing_by_context": {"x01": 10, "x02": 0},
                "post_cutoff_input_count": 0,
            },
        },
        {
            "all_order_denominator": 20,
            "unknown_side_order_count": 0,
            "order_contexts": {
                "missing_by_context": {"x01": 20, "x02": 1},
                "post_cutoff_input_count": 0,
            },
        },
    ]
    result = audit.aggregate_context_coverage(rows, ("x01", "x02"))
    np.testing.assert_array_equal(result["order_total"], [120, 120])
    np.testing.assert_array_equal(result["observed_total"], [90, 119])
    np.testing.assert_array_equal(result["complete"], [0, 1])
    np.testing.assert_array_equal(result["zero"], [1, 0])
    assert result["unknown_side_orders"] == 2
    assert result["post_cutoff_inputs"] == 0
