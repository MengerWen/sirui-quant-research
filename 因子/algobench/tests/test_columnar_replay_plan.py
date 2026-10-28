from __future__ import annotations

from dataclasses import replace
import pickle

import numpy as np
import pandas as pd
import pytest

from algobench.event_prestate_accel import _prepare_episodes
from algobench.formal_impacts import queue_evidence
from algobench.replay_options import ReplayOptions
from algobench.szse_replay import ReplayPlan
from snapshot.replay.options import validate_replay_plan
from snapshot.replay.visible import observable_projection
from test_formal_shared_depth_replay import source_events


def plans(case, *, offset=0):
    events = source_events(case)
    for name in ('order_id', 'bid_id', 'ask_id'):
        events[name] = events[name].where(events[name].eq(0), events[name] + offset)
    options = ReplayOptions.corrected()
    kwargs = dict(cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure,
        cutoff=pd.Timestamp(events.ts.iloc[0]).normalize() + pd.Timedelta(hours=9, minutes=35))
    columnar = ReplayPlan.from_events(events, **kwargs)
    original = ReplayPlan.from_events(events, **kwargs)
    records = replace(original, orders=dict(original.orders), classifications=dict(original.classifications))
    return events, options, columnar, records


@pytest.mark.parametrize('case', ['filled', 'residual', 'cutoff', 'many_levels'])
@pytest.mark.parametrize('offset', [0, 2**54])
def test_columnar_plan_preserves_validation_projection_episodes_and_queue_values(case, offset):
    events, options, columnar, records = plans(case, offset=offset)
    for plan in (columnar, records):
        validate_replay_plan(options, plan, events=events)
    assert columnar.source_identity == records.source_identity
    assert columnar.diagnostics == records.diagnostics
    assert columnar.closure_diagnostics == records.closure_diagnostics
    for include in (False, True):
        assert observable_projection(columnar, include_cutoff=include) == observable_projection(records, include_cutoff=include)
    order_ids = np.sort(events.loc[events.etype.eq('order'), 'order_id'].to_numpy(np.int64))
    prices = np.sort(events.loc[events.price_tick.gt(0), 'price_tick'].unique()).astype(np.int64)
    actual = _prepare_episodes(events, order_ids, prices, options, columnar)
    expected = _prepare_episodes(events, order_ids, prices, options, records)
    for left, right in zip(actual, expected, strict=True):
        np.testing.assert_array_equal(left, right)
    frame = pd.DataFrame(dict(action_order_id=[*order_ids, 999999, 0]))
    frame.attrs['contract'] = {'version': 'v1'}
    pd.testing.assert_frame_equal(queue_evidence(frame, columnar), queue_evidence(frame, records), check_exact=True)


@pytest.mark.parametrize('case', ['filled', 'residual', 'cutoff', 'many_levels'])
def test_order_record_access_and_copy_keep_the_original_record_values(case):
    _, _, columnar, records = plans(case)
    restored = pickle.loads(pickle.dumps(columnar))
    for candidate in (columnar, restored):
        for name in ('orders', 'classifications'):
            left, right = getattr(candidate, name), getattr(records, name)
            assert len(left) == len(right)
            assert list(left) == list(right)
            columns = next(iter(right.values()))._fields
            pd.testing.assert_frame_equal(pd.DataFrame(list(left.values()), columns=columns),
                pd.DataFrame(list(right.values()), columns=columns), check_exact=True)
            for oid in right:
                assert left.get(oid) is left[oid]
            with pytest.raises(KeyError):
                left[999999]


@pytest.mark.parametrize('field', ['unknown_trade_references', 'limit_price_violations', 'resting_market_price_inference_mismatches'])
def test_columnar_and_record_plans_reject_the_same_invalid_evidence(field):
    events, options, columnar, records = plans('filled')
    messages = []
    for plan in (columnar, records):
        bad = replace(plan, diagnostics={**plan.diagnostics, field: 1})
        with pytest.raises(ValueError) as error:
            validate_replay_plan(options, bad, events=events)
        messages.append(str(error.value))
    assert messages[0] == messages[1]


@pytest.mark.parametrize('name', ['uncertain', 'ambiguous'])
@pytest.mark.parametrize('value', [True, pd.NA])
def test_unknown_classification_flags_keep_the_record_validation_failure(name, value):
    from snapshot.replay.szse import _PlanRows
    events, options, columnar, _ = plans('filled')
    frame = columnar.classifications._columnar_frame.copy()
    frame[name] = frame[name].astype(object)
    frame.loc[frame.index[0], name] = value
    rows = _PlanRows(frame)
    messages = []
    for classifications in (rows, dict(rows)):
        with pytest.raises((TypeError, ValueError)) as error:
            validate_replay_plan(options, replace(columnar, classifications=classifications), events=events)
        messages.append((type(error.value), str(error.value)))
    assert messages[0] == messages[1]


def test_plan_snapshot_is_independent_of_later_source_table_edits():
    events, _, columnar, records = plans('filled')
    events.loc[:, 'qty'] = 999999
    for name in ('orders', 'classifications'):
        actual, expected = getattr(columnar, name), getattr(records, name)
        columns = next(iter(expected.values()))._fields
        pd.testing.assert_frame_equal(pd.DataFrame(list(actual.values()), columns=columns),
            pd.DataFrame(list(expected.values()), columns=columns), check_exact=True)


def test_mutating_plan_records_preserves_validation_and_mapping_behavior():
    events, options, columnar, records = plans('filled')
    oid = next(iter(records.classifications))
    for plan in (columnar, records):
        row = plan.classifications[oid]
        plan.classifications[oid] = row._replace(uncertain=True)
        with pytest.raises(ValueError, match='uncertain or ambiguous'):
            validate_replay_plan(options, plan, events=events)
        copied = plan.classifications.copy()
        assert list(copied) == list(plan.classifications)
        assert plan.classifications.popitem() == copied.popitem()
        plan.classifications.update(copied)
        assert len(plan.classifications) == len(copied)


@pytest.mark.parametrize('case', ['filled', 'residual', 'cutoff', 'many_levels'])
@pytest.mark.parametrize('include', [False, True])
@pytest.mark.parametrize('offset', [0, 2**54])
def test_observable_projection_keeps_the_same_order_queue_evidence(case, include, offset):
    from snapshot.replay.visible import project_observable_frame
    events, _, plan, _ = plans(case, offset=offset)
    projected = project_observable_frame(events, observable_projection(plan, include_cutoff=include))
    reference = ReplayPlan.from_events(projected)
    orders = projected.loc[projected.etype.eq('order')]
    frame = pd.DataFrame({'action_order_id': orders.order_id.to_numpy()})
    pd.testing.assert_frame_equal(queue_evidence(frame, plan), queue_evidence(frame, reference), check_exact=True)


def market_impact_events(case):
    if case not in ('terminal_partial', 'removed_tail_witness'):
        return source_events(case)
    from test_depth_match_event_contract import book, event
    rows = book() + [
        event(4, '09:30:00', order_id=4, side='B', ord_type='L', price_tick=101, qty=300),
        event(5, '09:30:00.001', 'trade', bid_id=4, ask_id=2, price_tick=101, qty=200)]
    if case == 'removed_tail_witness':
        rows.extend([
            event(6, '09:30:00.002', order_id=6, side='B', ord_type='M', qty=100),
            event(7, '09:30:00.002', 'cancel', order_id=6, side='B', qty=100)])
    return pd.DataFrame(rows)


@pytest.mark.parametrize('case', ['terminal_partial', 'removed_tail_witness'])
def test_projected_queue_plan_requires_retained_terminal_closure_evidence(case):
    from algobench.formal_impacts import reusable_queue_plan
    from algobench.replay_options import evidence_cutoff
    from algobench.event_windows import canonicalize_event_block, split_event_windows
    from algobench.depth_match_panel import WINDOW
    from snapshot.replay.visible import project_observable_frame
    events = market_impact_events(case)
    options = ReplayOptions.corrected()
    windows = split_event_windows(canonicalize_event_block(events, window_spec=WINDOW))
    plan = ReplayPlan.from_events(events, cutoff=evidence_cutoff(windows, events),
        cancel_classification=options.cancel_classification, terminal_closure=options.terminal_closure)
    projected = project_observable_frame(events, observable_projection(plan))
    assert reusable_queue_plan(plan, projected) is None


@pytest.mark.parametrize('case', ['filled', 'residual', 'cutoff', 'many_levels',
    'terminal_partial', 'removed_tail_witness'])
@pytest.mark.parametrize('mode', ['legacy', 'fused'])
def test_market_impacts_reuse_the_validated_plan_and_match_the_projected_reference(monkeypatch, case, mode):
    from algobench.event_windows import canonicalize_event_block
    from algobench.formal_artifact_graph import Artifact
    from algobench.formal_engine import build_shared_artifacts
    from algobench.formal_impacts import build_market_impacts
    from algobench.replay_options import CUTOFF_REPLAY
    from algobench.depth_match_panel import WINDOW
    events = market_impact_events(case)
    options = ReplayOptions(CUTOFF_REPLAY, True) if case == 'cutoff' else ReplayOptions.corrected()
    original = ReplayPlan.from_events
    builds = []

    def tracked(cls, frame, **kwargs):
        plan = original(frame, **kwargs)
        builds.append(plan)
        return plan

    with monkeypatch.context() as patch:
        patch.setattr(ReplayPlan, 'from_events', classmethod(tracked))
        result = build_shared_artifacts(canonicalize_event_block(events, window_spec=WINDOW),
            window_spec=WINDOW, event_replay_mode=mode, replay_options=options,
            required_artifacts=(Artifact.PRESTATE, Artifact.LIFECYCLE, Artifact.IMPACTS))
    assert len(builds) == (2 if case in ('terminal_partial', 'removed_tail_witness') else 1)
    reference = build_market_impacts(result.event_prestate,
        replay_plan=ReplayPlan.from_events(result.canonical_events))
    pd.testing.assert_frame_equal(result.market_impacts, reference, check_exact=True)
