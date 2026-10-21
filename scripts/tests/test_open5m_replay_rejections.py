from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import frames, b_case
from diagnose_open5m_replay_rejections import diagnose_source, source_price_hypothesis
from algobench.szse_replay import ChannelClosureEvidence
from algobench.replay_options import ReplayOptions, CORRECTED_REPLAY


def terminal_source():
    return frames([(1, 1, 'S', 100, 10., 'L', '09:24:00'),
        (2, 10, 'B', 200, 10., 'L', '09:34:59.900')],
        [(3, 10, 1, 100, 10., 'N', '09:34:59.900')])


def test_diagnosis_separates_missing_channel_evidence_from_unclosed_source():
    source = terminal_source()
    options = ReplayOptions(CORRECTED_REPLAY, True)
    absent = diagnose_source('2026-06-30', '000001', source,
        ChannelClosureEvidence.from_tables(*source), replay_options=options)
    assert absent['terminal_after'] == 1
    assert not absent['with_channel_evidence']['accepted']
    witness = frames([(4, 40, 'B', 100, 9.9, 'L', '09:34:59.950')])[0]
    witness['code'] = '000002'
    evidence = ChannelClosureEvidence.from_tables(pd.concat([source[0], witness]), source[1], source[2])
    closed = diagnose_source('2026-06-30', '000001', source, evidence, replay_options=options)
    assert not closed['before']['accepted']
    assert closed['with_channel_evidence']['accepted']
    assert closed['source_identity'] == absent['source_identity']
    assert closed['raw_ledger'] == absent['raw_ledger']
    assert closed['terminal_after'] == 0


def test_diagnosis_preserves_ambiguous_market_cancel_rejection():
    source = b_case()
    result = diagnose_source('2026-06-30', '000001', source, ChannelClosureEvidence.from_tables(*source),
        replay_options=ReplayOptions('szse-matching-episodes-v5', True))
    assert result['classification_labels'] == {'R_b': 1}
    assert not result['with_channel_evidence']['accepted']
    assert result['raw_ledger']['negative_remaining_orders'] == 0


def test_diagnosis_never_accepts_future_closure_evidence():
    source = terminal_source()
    witness = frames([(4, 40, 'B', 100, 9.9, 'L', '09:35:00')])[0]
    witness['code'] = '000002'
    with pytest.raises(ValueError, match='exclusive cutoff'):
        ChannelClosureEvidence.from_tables(pd.concat([source[0], witness]), source[1], source[2])


def test_rule_contradiction_has_independent_prefix_depth_evidence():
    source = frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 2, 'S', 100, 10.01, 'L', '09:29:00'),
        (3, 10, 'B', 200, 0., 'M', '09:30:00')],
        [(4, 10, 1, 100, 10., 'N', '09:30:00')],
        [(5, 10, 'B', 100, '09:30:00')])
    result = diagnose_source('2026-06-30', '000001', source,
        ChannelClosureEvidence.from_tables(*source), replay_options=ReplayOptions(CORRECTED_REPLAY, True))
    assert result['classification_labels'] == {'R_c': 1}
    evidence, = result['classification_evidence']
    assert evidence['opposite_live_nonlimit_orders'] == 0
    assert evidence['native_limit_opposite_depth_equal']
    assert all(evidence[name] for name in ('independent_full_depth_equal', 'native_reference_prefix_invariants_passed',
        'independent_prefix_ledger_known_nonnegative', 'single_execution_level', 'opposite_multiple_levels',
        'first_level_fully_executed', 'cancel_native_adjacent', 'cancel_same_timestamp', 'cancel_full_remainder'))
    assert not result['with_channel_evidence']['accepted']


def test_source_price_constraint_hypothesis_keeps_classification_evidence_separate():
    for side, best, following, incompatible, permissive in (
            ('B', 100000, 100100, 9.99, 10.02),
            ('S', 100000, 99900, 10.01, 9.98)):
        at_best = source_price_hypothesis(10., side, [best, following], [10.])
        assert at_best['would_allow_all_observed_fills']
        assert at_best['would_block_next_opposite_level']
        assert not at_best['used_for_classification']
        assert not source_price_hypothesis(incompatible, side, [best, following], [10.])['would_allow_all_observed_fills']
        assert not source_price_hypothesis(permissive, side, [best, following], [10.])['would_block_next_opposite_level']


def test_current_diagnosis_uses_observable_cancel_contract():
    source = frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 2, 'S', 100, 10.01, 'L', '09:29:00'),
        (3, 10, 'B', 200, 0., 'M', '09:30:00')],
        [(4, 10, 1, 100, 10., 'N', '09:30:00')],
        [(5, 10, 'B', 100, '09:30:00')])
    result = diagnose_source('2026-06-30', '000001', source, ChannelClosureEvidence.from_tables(*source))
    assert result['classification_labels'] == {}
    assert result['before']['accepted']
    assert result['replay_options'] == ReplayOptions.corrected().metadata()
    previous = diagnose_source('2026-06-30', '000001', source,
        ChannelClosureEvidence.from_tables(*source), replay_options=ReplayOptions(CORRECTED_REPLAY, True))
    assert previous['classification_labels'] == {'R_c': 1}
    assert not previous['before']['accepted']


def test_b_class_has_independent_single_level_reference_proof():
    source = b_case()
    result = diagnose_source('2026-06-30', '000001', source, ChannelClosureEvidence.from_tables(*source),
        replay_options=ReplayOptions('szse-matching-episodes-v5', True))
    proof, = result['classification_evidence']
    assert proof['label'] == 'R_b'
    assert proof['opposite_single_level']
    assert not proof['opposite_multiple_levels']
    assert proof['opposite_live_nonlimit_orders'] == 0
    assert all(proof[name] for name in ('independent_full_depth_equal',
        'native_reference_prefix_invariants_passed', 'independent_prefix_ledger_known_nonnegative',
        'native_limit_opposite_depth_equal', 'first_level_fully_executed',
        'cancel_native_adjacent', 'cancel_same_timestamp', 'cancel_full_remainder',
        'initial_block_contiguous'))
    assert not result['with_channel_evidence']['accepted']


def test_current_diagnosis_applies_limit_terminal_price_proof():
    source = terminal_source()
    result = diagnose_source('2026-06-30', '000001', source, ChannelClosureEvidence.from_tables(*source))
    assert result['before']['accepted']
    assert result['terminal_before'] == result['terminal_after'] == 0
