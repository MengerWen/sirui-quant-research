from copy import deepcopy

import pandas as pd
import pytest

from test_sse_public_adapter import adapt_tables
from test_sse_order_flow import tables, book


def input_case():
    raw = tables(book() + [(6, '09:30:00', 10, 'B', 400, 10.)],
                 [(5, '09:30:00', 10, 2, 'B', 600, 10.)])
    return adapt_tables(raw)


def test_adapter_supplies_input_qualification_without_parameter_admission():
    value, diagnostics = input_case()
    summary = diagnostics['input_handoff']
    assert summary['schema_version'] == 'sse-public-input-handoff-v1'
    assert summary['input_qualified'] is True
    assert summary['parameter_validation'] == 'not_performed'
    assert summary['roles']['order_type'] == 'synthetic_limit_not_original_type'
    assert summary['roles']['quantity'] == 'initial_execution_plus_published_residual'
    assert summary['counts']['window_orders'] == len(value.lifecycle) == 1
    assert summary['counts']['execution_with_residual_orders'] == 1
    assert summary['counts']['unclosed_window_orders'] == 0
    from algobench.sse_channel_sequence import EQUITY_CLOCK
    assert summary['clock']['clock'] == EQUITY_CLOCK


@pytest.mark.parametrize('column,value', [('submit_qty', 999), ('traded_qty', 601),
                                         ('submit_ts', pd.Timestamp('2026-06-30 09:30:00.010'))])
def test_handoff_rejects_quantity_or_time_inconsistent_with_public_facts(column, value):
    from algobench.sse_visible_input import summarize_public_input
    result, _ = input_case()
    facts = pd.DataFrame([dict(order_id=10, has_add=True, initial_quantity=600,
        quantity=1000, first_time=pd.Timestamp('2026-06-30 09:30:00'), complete=True)]).set_index('order_id', drop=False)
    result.lifecycle.loc[result.lifecycle.order_id.eq(10), column] = value
    with pytest.raises(ValueError):
        summarize_public_input(result, facts)


def test_handoff_rejects_unclosed_episode_and_preserves_inputs():
    from algobench.sse_visible_input import summarize_public_input
    result, _ = input_case()
    facts = pd.DataFrame([dict(order_id=10, has_add=True, initial_quantity=600,
        quantity=1000, first_time=pd.Timestamp('2026-06-30 09:30:00'), complete=False)]).set_index('order_id', drop=False)
    before = deepcopy(result.lifecycle)
    with pytest.raises(ValueError, match='unclosed'):
        summarize_public_input(result, facts)
    pd.testing.assert_frame_equal(before, result.lifecycle)


def test_empty_window_has_an_explicit_input_status():
    result, diagnostics = adapt_tables(tables(book()))
    assert result.lifecycle.empty
    assert diagnostics['input_handoff']['input_status'] == 'empty_window'
    assert diagnostics['input_handoff']['counts']['window_orders'] == 0
