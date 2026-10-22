from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import DAY, frames
from test_szse_replay_book import normalized
from test_native_replay_migration import numeric_kernel
from algobench.event_prestate import build_event_prestate
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.replay_options import (
    ReplayOptions, DEFAULT_REPLAY_OPTIONS, CUTOFF_REPLAY, CUTOFF_TRUNCATION_CONTRACT,
    validate_replay_plan,
)
from algobench.szse_replay import ReplayPlan
from algobench.formal_calibration_lineage import (
    observed_replay_lineage, reduce_worker_replay_lineages, validate_date_replay_lineage,
)
from snapshot.replay.visible import szse_visible_tables

V7 = ReplayOptions(CUTOFF_REPLAY, True)


def terminal_source(kind):
    return frames([
        (1, 1, 'B', 100, 10., 'L', '09:24:00'),
        (2, 2, 'S', 200, 10., 'L', '09:24:00'),
        (3, 10, 'B', 200, 10. if kind == 'L' else 0., kind, '09:34:59.990')],
        [(4, 10, 2, 100, 10., 'N', '09:34:59.990')])


@pytest.mark.parametrize('kind', ['M', 'L', 'U'])
@pytest.mark.parametrize('accelerated', [False, True])
def test_observed_executions_are_visible_and_terminal_remainder_is_unpublished(numeric_kernel, kind, accelerated):
    source = terminal_source(kind)
    plan = ReplayPlan.from_tables(*source, day=DAY,
        cancel_classification=V7.cancel_classification, terminal_closure=V7.terminal_closure)
    assert plan.classifications[10].terminal_incomplete
    validate_replay_plan(V7, plan)
    with pytest.raises(ValueError, match='closure'):
        validate_replay_plan(ReplayOptions('szse-matching-episodes-v6', True), plan)
    visible = szse_visible_tables(*source, day=DAY, cancel_classification=V7.cancel_classification,
        terminal_closure=V7.terminal_closure)
    row = visible.order.set_index('order_id').loc[10]
    assert row.qty == 100 and not row.visible_has_add and not row.visible_initial_complete
    assert visible.diagnostics['terminal_incomplete'] == 1
    assert visible.diagnostics['cutoff_unpublished_quantity'] == 100
    assert visible.diagnostics['original_quantity'] == (
        2*visible.diagnostics['trade_quantity'] + visible.diagnostics['original_cancel_quantity']
        + visible.diagnostics['source_live_quantity'])
    windows = split_event_windows(canonicalize_event_block(normalized(source)))
    result = build_event_prestate(windows, accelerated=accelerated, _capture_post=True,
                                 replay_options=V7, replay_plan=plan)
    addition = result.loc[result.event_leg.eq('order') & result.action_order_id.eq(10)]
    assert addition.qty.tolist() == [100]
    assert result.attrs['cutoff_truncation_diagnostics'] == dict(
        contract=CUTOFF_TRUNCATION_CONTRACT, blocks=1, quantity=100, source_identity=plan.source_identity)
    post = result.attrs['szse_post_state_frame'].frame.iloc[-1]
    assert post.best_bid_qty_pre == 100
    lineage = observed_replay_lineage(result, replay_options=V7)
    aggregate = reduce_worker_replay_lineages([dict(code='000001', status='observed',
        feature_scope_identity='scope', **lineage)], feature_scope_identity='scope', replay_options=V7)
    assert aggregate['cutoff_truncated_blocks'] == 1 and aggregate['cutoff_unpublished_quantity'] == 100
    validate_date_replay_lineage(aggregate, feature_scope_identity='scope', replay_options=V7)


@pytest.mark.parametrize('diagnostic,message', [
    ('unknown_trade_references', 'unknown order references'),
    ('limit_price_violations', 'limit_price'),
    ('resting_market_price_inference_mismatches', 'conflicting'),
])
def test_cutoff_contract_preserves_strict_rejections(diagnostic, message):
    plan = ReplayPlan.from_tables(*terminal_source('M'), day=DAY,
        cancel_classification=V7.cancel_classification, terminal_closure=V7.terminal_closure)
    plan.diagnostics[diagnostic] = 1
    with pytest.raises(ValueError, match=message):
        validate_replay_plan(V7, plan)


def test_noncontiguous_and_uncertain_terminal_blocks_are_rejected():
    source = terminal_source('M')
    source[1].loc[:, 'seq'] = 5
    plan = ReplayPlan.from_tables(*source, day=DAY,
        cancel_classification=V7.cancel_classification, terminal_closure=V7.terminal_closure)
    with pytest.raises(ValueError, match='noncontiguous'):
        validate_replay_plan(V7, plan)
    plan = ReplayPlan.from_tables(*terminal_source('M'), day=DAY,
        cancel_classification=V7.cancel_classification, terminal_closure=V7.terminal_closure)
    plan.classifications[10] = plan.classifications[10]._replace(uncertain=True)
    with pytest.raises(ValueError, match='uncertain'):
        validate_replay_plan(V7, plan)


def test_cutoff_contract_preserves_quantity_conservation_check():
    source = terminal_source('M')
    source[1].loc[:, 'qty'] = 300
    with pytest.raises((ValueError, RuntimeError), match='quantity|remaining|qty|negative'):
        ReplayPlan.from_tables(*source, day=DAY,
            cancel_classification=V7.cancel_classification, terminal_closure=V7.terminal_closure)


def test_default_and_native_szse_remain_v6():
    assert DEFAULT_REPLAY_OPTIONS.version == 'native-corrected-v1'
    assert DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).version == 'szse-matching-episodes-v6'
    assert ReplayOptions.corrected().version == 'szse-matching-episodes-v6'
    assert DEFAULT_REPLAY_OPTIONS.cutoff_truncation is None
