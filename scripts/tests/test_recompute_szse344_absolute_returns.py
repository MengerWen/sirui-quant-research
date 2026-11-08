from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import recompute_szse344_absolute_returns as task
from algobench.ml.contracts import ContractError


def test_label_only_blocks_preserve_signed_prediction_order_and_reject_universe_changes():
    labels = pd.DataFrame(dict(date=['2025-01-06']*3, horizon=['morning']*3,
        code=['000001', '000002', '000003'], selection_eligible=[True, False, True],
        raw_return=[.1, .9, .3], short_return=[-.1, -.9, -.3], mid_return=[.11, .91, .31],
        no_long=[False, True, False], no_short=[False]*3,
        new_listing=[False, False, True], delisting=[False]*3))
    keys = pd.DataFrame(dict(date=['2025-01-06']*2, code=['000003', '000001']))
    block = task.block_from_labels(labels, keys, '2025-01-06', 'morning')
    np.testing.assert_array_equal(block.stock_codes, keys.code)
    np.testing.assert_array_equal(block.raw_return, [.3, .1])
    assert not hasattr(block, 'features')
    with pytest.raises(ContractError, match='universe'):
        task.block_from_labels(labels, keys.iloc[:1], '2025-01-06', 'morning')


def checkpoint(iteration, values):
    total = task.accumulator(values)
    return dict(iteration=iteration, fold_id='f1', subset='all', strategy='L', q=.05,
        total=total, long=total, short=total, expected_days=len(values), missing_days=0, missing_exit=0)


def test_d18_uses_same_checkpoint_threshold_and_matching_benchmark_dates():
    records = [checkpoint(10, [-.02, .024]), checkpoint(20, [.002, .0021])]
    curve, affected = task.checkpoint_audit(records, {'f1': [.001, -.002]},
                                           {'mean_bp': 10.}, 15.)
    assert curve[0]['absolute_mean_bp'] == pytest.approx(15.)
    assert [r['iteration'] for r in affected] == [10]
    assert affected[0]['kind'] == 'member_round'
    _, affected = task.checkpoint_audit(records, {'f1': [.001, -.002]}, None, 15.)
    assert affected[0]['kind'] == 'nonmember'
    with pytest.raises(ContractError, match='calendar'):
        task.checkpoint_audit(records, {'f1': [.001]}, None, 15.)


def test_imbalance_reports_signed_and_absolute_difference_distribution():
    daily = [dict(strategy='A', subset='all', q=.05, L_trades=l, S_trades=s)
             for l, s in [(2, 3), (3, 3), (6, 3)]]
    row, = task.imbalance(daily)
    assert row['leg_quantile'] == .025 and row['unequal_days'] == 2
    assert row['difference_distribution'] == {'-1': 1, '0': 1, '3': 1}
    assert row['long_more_days'] == row['short_more_days'] == 1


def test_group_recovery_checks_scientific_identity_and_full_daily_hash(monkeypatch):
    old = dict(identity={'schema': 'd20-v1'}, daily=dict(path='/signed/daily', sha256='abc'))
    class Store:
        def absent(self, path):
            return False
        def read(self, name):
            return old
    class Publication:
        def readback_sha256(self, path):
            return 'abc'
    monkeypatch.setattr(task.w5.ObjectPublication, 'for_path', lambda path: Publication())
    monkeypatch.setattr(task, 'emit', lambda *args, **kwargs: None)
    assert task.publish_group(Store(), 'group', old['identity'], None, None, None, None, None) == old
    with pytest.raises(ContractError, match='identity'):
        task.publish_group(Store(), 'group', {'schema': 'other'}, None, None, None, None, None)
    old['daily']['sha256'] = 'bad'
    with pytest.raises(ContractError, match='corrupt'):
        task.publish_group(Store(), 'group', old['identity'], None, None, None, None, None)


def test_phase_measures_cpu_delta_and_wall_instead_of_cumulative_cpu(monkeypatch):
    samples = iter([dict(cpu_seconds=10, memory_peak_bytes=100), dict(cpu_seconds=14, memory_peak_bytes=120)])
    clocks = iter([0., 2.])
    monkeypatch.setattr(task, 'scope_sample', lambda: next(samples))
    monkeypatch.setattr(task, 'active_monotonic', lambda: next(clocks))
    monkeypatch.setattr(task, 'emit', lambda *args, **kwargs: None)
    ledger = []
    with task.phase('test', ledger):
        pass
    assert ledger[0]['cpu_seconds'] == 4 and ledger[0]['effective_cores'] == 2


def test_signed_float32_uses_same_input_excess_reference_and_reports_native_precision(monkeypatch):
    from types import SimpleNamespace
    block = SimpleNamespace(trade_date='2025-01-06', size=4, stock_codes=np.array(list('abcd')),
        raw_return=np.array([.1, .2, .3, .4]), short_return=np.array([-.1, -.2, -.3, -.4]),
        mid_return=np.array([.11, .21, .31, .41]), no_long=np.zeros(4, bool), no_short=np.zeros(4, bool))
    scores = np.arange(4, dtype=np.float32)
    original, _ = task.excess_reference().evaluate_checkpoint({'family': 'regression'}, [scores], [block])
    expected = [dict(**r, fold_id='f1', iteration=10) for r in original]
    expected[0]['short'] = dict(expected[0]['short'], sum=999.)
    monkeypatch.setattr(task.w5.v4, 'read_json', lambda *args: expected)
    result = task.verify_saved_originals(dict(iteration=10, totals=dict(path='signed', sha256='sha')),
        scores, [block], [SimpleNamespace(fold_id='f1', validation_dates=['2025-01-06'])], None)
    assert result['saved_float32_vs_8cc53ec2_rows'] == 12
    assert result['native_matching_rows'] == 11 and result['native_full_market_L5_totals_match']
    assert result['native_differences'][0]['field'] == 'short'
