from types import SimpleNamespace

import numpy as np
import pyarrow as pa
import pytest

from algobench.formal_contexts import build_order_context_matrix
from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
from algobench.formal_f63_scale_audit import build_scale_audit, verify_scale_audit
from test_formal_contexts import _order_inputs


def example(order_type="L", missing_quotes=False, scale=2.8853900817779268):
    lifecycle, prestate, events, _ = _order_inputs()
    lifecycle["ord_type"] = order_type
    if order_type in ("U", "M"):
        lifecycle["submit_price_tick"] = np.nan
    if missing_quotes:
        prestate["best_bid_tick_pre"] = np.nan
        prestate["best_ask_tick_pre"] = np.nan
    contexts = build_order_context_matrix(lifecycle, prestate, events, depth_scale=900.,
        marketability_scale_ticks=scale, book_decay_ticks=4.328085122666891)
    aggregation = SimpleNamespace(order_id=contexts.order_ids, count_base_mask=np.ones(2, bool),
        buy_side_mask=np.array([True, False]), sell_side_mask=np.array([False, True]), window_count=2.)
    mechanisms = SimpleNamespace(order_ids=contexts.order_ids, union=np.array([.4, .8]),
        observable=np.array([True, False]))
    spec = dict(specification_id="f63_v2", scale_comparison=dict(reference_specification_id="f63_1tick"))
    frame, audit = build_scale_audit(contexts, mechanisms, aggregation, spec, scale)
    return frame, audit


@pytest.mark.parametrize("order_type", ["L", "U", "M"])
@pytest.mark.parametrize("missing_quotes", [True, False])
@pytest.mark.parametrize("scale", [1., 2.8853900817779268])
def test_scale_comparison_uses_same_orders_mechanism_and_coverage(order_type, missing_quotes, scale):
    frame, audit = example(order_type, missing_quotes, scale)
    assert verify_scale_audit(frame, audit) == 2
    np.testing.assert_array_equal(frame.old_coverage, frame.new_coverage)
    assert frame.new_contribution.iloc[1] == 0
    if order_type == "M":
        assert frame.new_coverage.all()
        assert (frame.new_context == 0).all()
    elif missing_quotes:
        assert not frame.new_coverage.any()
    if scale == 1.:
        np.testing.assert_array_equal(frame.old_context, frame.new_context)
    schema = RAW_BANK_AUDIT_SCHEMAS["f63_scale_comparison"]
    persisted = pa.Table.from_pandas(frame.assign(date="2026-04-22", code="000001")[schema.names],
        schema=schema, preserve_index=False).to_pandas()
    assert verify_scale_audit(persisted, audit) == 2


@pytest.mark.parametrize("column,value", [("new_coverage", False), ("mechanism", .1),
    ("new_contribution", 1.), ("order_id", 0), ("side_code", 4)])
def test_scale_audit_rejects_corrupt_order_evidence(column, value):
    frame, audit = example("U")
    frame[column] = value
    with pytest.raises(ValueError, match="F63"):
        verify_scale_audit(frame, audit)


def test_scale_audit_binds_distinct_specifications():
    frame, audit = example()
    assert audit["reference_spec_hash"] != audit["current_spec_hash"]
    audit["current"]["scale_ticks"] = 3.
    with pytest.raises(ValueError, match="specification identity"):
        verify_scale_audit(frame, audit)
