from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import szse_production_common as common
from run_szse_replay_production import cost_estimate


def test_factor_certification_checks_missing_positions_and_tolerance():
    assert common.numeric_comparison([1., np.nan], [1.+1e-12, np.nan], ['a', 'b'])['passed']
    result = common.numeric_comparison([1., 2.], [1., np.nan], ['a', 'b'])
    assert not result['passed'] and result['missing_changes'] == 1
    assert result['different_columns'] == ['b']


def test_sample_has_both_boards_and_activity_ranges():
    raw = {}
    for prefix in ('000', '300'):
        for i in range(60):
            raw[prefix+f'{i:03d}'] = (pd.DataFrame({'seq': np.arange(i+1)}), pd.DataFrame(), pd.DataFrame())
    selected = common.stratified_sample(raw)
    assert len(selected) == len(set(selected)) == 30
    assert sum(code.startswith('3') for code in selected) == 15
    assert {'000000', '000059', '300000', '300059'} <= set(selected)


def test_rule_summary_keeps_empty_stocks_and_unknown_references_explicit():
    records = [dict(code='000001', snapshot=None, continuity=None),
        dict(code='302132', unknown_trade_references=4,
            closure=dict(terminal_candidates=2, terminal_closed=1, terminal_unclosed=1))]
    result = common.aggregate_rules(records)
    assert result['closure_rate'] == .5 and result['unknown_stocks'] == ['302132']


def test_cost_estimate_is_bounded_arithmetic_without_history_execution():
    phases = {name: dict(cpu_seconds=2., wall_seconds=1.) for name in common.VARIANTS}
    record = dict(source_events=10, production_cpu_seconds=10., phases=phases)
    raw = {'000001': (pd.DataFrame(index=range(100)),)}
    estimate = cost_estimate([record], raw)
    assert estimate['event_ratio'] == 10
    assert estimate['variants']['ACB']['estimated_daily_cpu_seconds'] == 20
    assert estimate['variants']['ACB']['estimated_601_day_cpu_seconds'] == 20*601


def test_quiet_cutoff_uses_the_requested_day():
    from szse_quiet_snapshots import quiet_frames
    snapshots = pd.DataFrame(dict(source_event_time=pd.to_datetime([
        '2024-07-08 09:34:58', '2024-07-08 09:34:59.900'], format='mixed')))
    for side in ('bid', 'ask'):
        for index in range(1, 11):
            snapshots[f'{side}_price_{index}'] = 10.
            snapshots[f'{side}_qty_{index}'] = 100
    events = pd.to_datetime(['2024-07-08 09:30:00']).asi8
    assert len(quiet_frames(snapshots, events, day='2024-07-08')) == 1


def test_reuse_requires_matching_producer_scientific_tree():
    import pytest
    old = dict(date='2026-06-30', source='verified')
    current = dict(old, scientific_code_sha256='current-source')
    common.verify_prior_identity(old, current, producer_code_identity='current-source')
    with pytest.raises(ValueError, match='scientific identity'):
        common.verify_prior_identity(old, current, producer_code_identity='different-source')


def _accepted_review_fixture(tmp_path, monkeypatch, *, invalid_baseline=False):
    day = '2024-07-08'
    root = tmp_path/'results'
    parameters = tmp_path/'parameters.json'
    parameters.write_text('{}', encoding='utf-8')
    monkeypatch.setattr(common, 'RUN', root)
    monkeypatch.setattr(common, 'PARAMETERS', parameters)
    monkeypatch.setattr(common, 'scientific_code_identity', lambda: 'science')
    inventory = dict(manifest='columns')
    monkeypatch.setattr(common, 'column_inventory', lambda: (('f1',), ('f1',), inventory))
    contract = common.execution_contract(inventory)
    def save(name, value):
        path = root/name
        common.save_receipt(path, value)
        return dict(path=str(path), sha256=common.sha(path))
    part = save('values.json.gz', dict(records=[dict(code='000001')]))
    factor = dict(status='passed', date=day, stocks=1, source_stocks=1, identity=contract,
        columns=['f1'], frozen_columns=['f1'], parts=[part],
        frozen_mismatch_stocks=['000001'] if invalid_baseline else [])
    factor_ref = save('factors.json.gz', factor)
    comparison_ref = save('comparison.json.gz', dict(valid=not invalid_baseline, records=[]))
    diagnostic_ref = save('diagnostics.json.gz', dict(records=[dict(code='000001')]))
    save(day+'-review.json.gz', dict(status='complete', date=day, factor_receipt=factor_ref,
        comparison_receipt=comparison_ref, diagnostics_parts=[diagnostic_ref],
        frozen_mismatch_stocks=factor['frozen_mismatch_stocks'], factor_comparison_valid=not invalid_baseline))
    save('certification.json.gz', dict(status='passed', identity=contract))
    return day, contract


def test_completed_day_resumes_without_input_or_kernel_access(tmp_path, monkeypatch, capsys):
    import sys
    from types import SimpleNamespace
    import run_szse_replay_production as runner
    day, _ = _accepted_review_fixture(tmp_path, monkeypatch)
    def unexpected(*args, **kwargs):
        raise AssertionError('completed day accessed computation inputs')
    monkeypatch.setattr(runner, 'os', SimpleNamespace(name='posix', environ={'USER': 'wenjie'}))
    monkeypatch.setattr(runner, 'load_inputs', unexpected)
    monkeypatch.setattr(runner, 'prepare_event_prestate_kernel', unexpected)
    monkeypatch.setattr(runner, 'COLUMNS', ())
    monkeypatch.setattr(runner, 'FROZEN', ())
    monkeypatch.setattr(sys, 'argv', ['runner', '--stage', 'day', '--day', day])
    before = {p: p.read_bytes() for p in common.RUN.iterdir()}
    assert runner.main() == 0
    assert 'reused_complete_review' in capsys.readouterr().out
    assert before == {p: p.read_bytes() for p in common.RUN.iterdir()}


def test_completed_day_rejects_changed_contract_and_corrupt_source(tmp_path, monkeypatch):
    import pytest
    day, contract = _accepted_review_fixture(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match='scientific contract'):
        common.accepted_review(day, dict(contract, scientific_code_sha256='other'), ['f1'], ['f1'])
    (common.RUN/'comparison.json.gz').write_bytes(b'changed')
    with pytest.raises(ValueError, match='checksum'):
        common.accepted_review(day, contract, ['f1'], ['f1'])


def test_completed_day_keeps_invalid_baseline_status_explicit(tmp_path, monkeypatch):
    day, contract = _accepted_review_fixture(tmp_path, monkeypatch, invalid_baseline=True)
    result = common.accepted_review(day, contract, ['f1'], ['f1'])
    assert result['stocks'] == 1 and result['factor_comparison_valid'] is False
