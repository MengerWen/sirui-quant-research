import pandas as pd
import pytest

from snapshot.replay import szse, visible_numeric
from algobench.formal_impacts import queue_evidence
from test_szse_replay_production import market_source
from test_szse_replay_book import normalized, sweeping_limit
from test_szse_visible_tables import frames, b_case, rc_case


@pytest.fixture
def numeric(monkeypatch):
    if visible_numeric._scan is None:
        monkeypatch.setattr(visible_numeric, "_scan", visible_numeric._scan_impl)


def terminal_source():
    return frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 10, 'B', 200, 10., 'L', '09:34:59.999')],
        [(3, 10, 1, 100, 10., 'N', '09:34:59.999')])


@pytest.mark.parametrize("source", [sweeping_limit, market_source, b_case, rc_case, terminal_source])
def test_projected_queue_fields_equal_the_full_default_plan(numeric, source, monkeypatch):
    events = normalized(source())
    plan = szse.ReplayPlan.from_events(events)
    view = pd.DataFrame(dict(action_order_id=[*plan.orders, 999999]))
    expected = queue_evidence(view, plan)

    def reject(*args, **kwargs):
        raise AssertionError('队列投影不应生成完整可见三表')

    monkeypatch.setattr(szse, "szse_visible_tables", reject)
    actual = szse.initial_queue_evidence(events)
    assert actual is not None
    pd.testing.assert_frame_equal(queue_evidence(view, actual), expected, check_exact=True)
    assert list(actual.columns) == ['initial_quantity', 'has_visible_add']


def test_projection_keeps_original_event_input_and_exact_wide_order_keys(numeric):
    raw = list(sweeping_limit())
    offset = 2**53
    for table in raw:
        for key in ('order_id', 'bid_id', 'ask_id'):
            if key in table:
                table[key] += offset
    events = normalized(raw)
    original = events.copy(deep=True)
    expected = szse.ReplayPlan.from_events(events)
    projected = szse.initial_queue_evidence(events)
    assert projected is not None and projected.index.min() > 2**53
    view = pd.DataFrame(dict(action_order_id=list(expected.orders)))
    pd.testing.assert_frame_equal(queue_evidence(view, projected), queue_evidence(view, expected), check_exact=True)
    pd.testing.assert_frame_equal(events, original, check_exact=True)


def test_unsupported_projection_uses_the_complete_plan_contract(monkeypatch):
    monkeypatch.setattr(visible_numeric, "numeric_visible_evidence", lambda *a, **k: None)
    assert szse.initial_queue_evidence(normalized(market_source())) is None


@pytest.mark.parametrize("fault", ['schema', 'duplicate', 'columns'])
def test_queue_projection_rejects_invalid_certificates(numeric, fault):
    projected = szse.initial_queue_evidence(normalized(market_source()))
    if fault == 'schema':
        projected.attrs.clear()
    elif fault == 'duplicate':
        projected = pd.concat([projected, projected.iloc[:1]])
    else:
        projected = projected.iloc[:, :1]
    with pytest.raises(ValueError, match='certified schema'):
        queue_evidence(pd.DataFrame(dict(action_order_id=[10])), projected)
