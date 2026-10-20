import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import DAY, frames, b_case
from test_szse_replay_book import normalized
from algobench.szse_replay import ReplayPlan
from algobench.replay_options import ReplayOptions, validate_replay_plan
from algobench.formal_calibration_lineage import observed_replay_lineage


def rc_case():
    return frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 2, 'S', 100, 10.01, 'L', '09:29:00'),
        (3, 10, 'B', 200, 0., 'M', '09:30:00')],
        [(4, 10, 1, 100, 10., 'N', '09:30:00')], [(5, 10, 'B', 100, '09:30:00')])


@pytest.mark.parametrize('scenario', ['automatic', 'manual'])
def test_scenarios_preserve_undetermined_label_and_default_strict_rejection(scenario):
    source = rc_case()
    plan = ReplayPlan.from_tables(*source, day=DAY, source_scenario=scenario)
    row = plan.classifications[10]
    assert row.label == 'R_c' and row.uncertain and not row.ambiguous
    assert row.automatic == (scenario == 'automatic')
    assert row.has_visible_add == (scenario == 'manual')
    with pytest.raises(ValueError, match='uncertain or ambiguous'):
        validate_replay_plan(ReplayOptions.corrected(), plan)
    options = ReplayOptions('szse-matching-episodes-v3', True, scenario)
    validate_replay_plan(options, plan, events=normalized(source))
    frame = normalized(source)
    frame.attrs.update(replay_options=options.metadata(), trade_price_source='execution-v1')
    lineage = observed_replay_lineage(frame, source_scenario=scenario)
    assert lineage['source_scenario'] == scenario
    with pytest.raises(ValueError, match='current replay contract'):
        observed_replay_lineage(frame)


def test_new_ambiguity_category_or_mismatched_scenario_still_fails():
    with pytest.raises(ValueError, match='known R_c'):
        ReplayPlan.from_tables(*b_case(), day=DAY, source_scenario='manual')
    plan = ReplayPlan.from_tables(*rc_case(), day=DAY, source_scenario='automatic')
    with pytest.raises(ValueError, match='uncertain or ambiguous'):
        validate_replay_plan(ReplayOptions('szse-matching-episodes-v3', True, 'manual'), plan)


def test_default_metadata_remains_the_strict_contract():
    assert 'source_scenario' not in ReplayOptions.corrected().metadata()


def test_source_admission_requires_quantity_and_reference_proofs():
    from check_open5m_source_scenarios import validate_source_proof, exact_differences
    from diagnose_open5m_replay_rejections import diagnose_source
    from algobench.szse_replay import ChannelClosureEvidence
    source = rc_case()
    evidence = ChannelClosureEvidence.from_tables(*source, cutoff=DAY+' 09:35:00', start=DAY+' 09:30:00')
    proof = diagnose_source(DAY, '000001', source, evidence)
    validate_source_proof(proof)
    proof['raw_ledger']['unknown_references'] = 1
    with pytest.raises(ValueError, match='quantity ledger'):
        validate_source_proof(proof)
    assert exact_differences({'a': float('nan'), 'b': 1}, {'a': float('nan'), 'b': 2}) == ['b']
