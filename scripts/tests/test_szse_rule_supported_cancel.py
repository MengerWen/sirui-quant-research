import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import DAY, frames, b_case, rc_case
from test_native_replay_migration import numeric_kernel
from test_szse_replay_book import normalized
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench.replay_options import ReplayOptions, validate_replay_plan
from algobench.szse_replay import ReplayPlan

RULES = 'szse-investor-cancel-rules-v1'


@pytest.mark.parametrize('accelerated', [False, True])
def test_explicit_v5_replays_rule_supported_investor_cancel(numeric_kernel, accelerated):
    windows = split_event_windows(canonicalize_event_block(normalized(rc_case())))
    result = build_event_prestate(windows, accelerated=accelerated,
        replay_options=ReplayOptions('szse-matching-episodes-v5', True))
    assert result.attrs['replay_options']['version'] == 'szse-matching-episodes-v5'
    assert result.attrs['szse_cancel_classification_diagnostics']['rule_supported_investor_cancels'] == 1
    cancel = result.loc[result.seq.eq(5) & result.event_leg.eq('cancel')]
    assert len(cancel) == 1


@pytest.mark.parametrize('side', ['B', 'S'])
def test_rule_supported_cancel_retains_published_remainder_and_cancel(side):
    source = rc_case()
    if side == 'S':
        source[0].loc[:, 'side'] = ['B', 'B', 'S']
        source[0].loc[:, 'price'] = [10., 9.99, 0.]
        source[1].loc[:, ['bid_id', 'ask_id']] = [[1, 10]]
        source[2].loc[:, 'side'] = 'S'
    plan = ReplayPlan.from_tables(*source, day=DAY, cancel_classification=RULES)
    row = plan.classifications[10]
    assert row.label == 'active_cancel' and not row.automatic and not row.uncertain
    assert row.has_visible_add and row.published_remainder == 100 and row.visible_quantity == 200
    assert plan.diagnostics['rule_supported_investor_cancels'] == 1
    validate_replay_plan(ReplayOptions('szse-matching-episodes-v5', True), plan)
    with pytest.raises(ValueError, match='classification'):
        validate_replay_plan(ReplayOptions('szse-matching-episodes-v3', True), plan)


def test_b_case_remains_undetermined_and_legacy_c_contract_stays_strict():
    plan = ReplayPlan.from_tables(*b_case(), day=DAY, cancel_classification=RULES)
    assert plan.classifications[10].ambiguous and plan.classifications[10].label == 'R_b'
    with pytest.raises(ValueError, match='uncertain or ambiguous'):
        validate_replay_plan(ReplayOptions.corrected(), plan)
    legacy = ReplayPlan.from_tables(*rc_case(), day=DAY)
    assert legacy.classifications[10].label == 'R_c' and legacy.classifications[10].uncertain


@pytest.mark.parametrize('counterexample', ['outside_cage', 'first_not_exhausted', 'partial_cancel', 'different_execution_price'])
def test_rule_does_not_accept_unsupported_cancellations(counterexample):
    source = rc_case()
    if counterexample == 'outside_cage':
        source[0].loc[source[0].order_id.eq(2), 'price'] = 10.21
    elif counterexample == 'first_not_exhausted':
        source[0].loc[source[0].order_id.eq(1), 'qty'] = 200
    elif counterexample == 'partial_cancel':
        source[2].loc[:, 'qty'] = 50
        with pytest.raises(ValueError):
            ReplayPlan.from_tables(*source, day=DAY, cancel_classification=RULES)
        return
    else:
        source[0].loc[source[0].order_id.eq(1), 'price'] = 9.99
    plan = ReplayPlan.from_tables(*source, day=DAY, cancel_classification=RULES)
    assert plan.classifications[10].uncertain
    with pytest.raises(ValueError):
        validate_replay_plan(ReplayOptions.corrected(), plan)
