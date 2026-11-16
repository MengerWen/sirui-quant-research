import copy
import json

import numpy as np
import pandas as pd
import pytest

import _bootstrap
from algobench.ml.contracts import ContractError
from baseline_base_evaluation import Configuration
from run_baseline_g2_comparison import D24, ROOT, baseline_gate, member_records, paired_signal, period_metrics, replace_scores


def test_frozen_g2_grid_matches_registered_models_and_rejects_missing_or_changed_members():
    document = json.loads(D24.read_bytes())
    registry = json.loads((ROOT / 'reports/2026-11/2026-11-08-model-szse344-baseline-registration.json').read_bytes())
    for horizon in ('morning', 'close'):
        rows = member_records(document, registry, horizon)
        assert len(rows) == 25
        assert len({r['seed'] for r in rows}) == len({r['tree_id'] for r in rows}) == 5
    bad = copy.deepcopy(document)
    item = next(r for r in bad['signed_oof_inventory']['receipts'] if r['comparison']['scheme'] == 'G2')
    item['iteration'] += 1
    with pytest.raises(ContractError, match='iteration'):
        member_records(bad, registry, item['horizon'])
    bad['signed_oof_inventory']['receipts'].remove(item)
    with pytest.raises(ContractError, match='grid'):
        member_records(bad, registry, item['horizon'])


def test_score_join_preserves_shanghai_execution_fields_and_input_order():
    signals = pd.DataFrame(dict(date=['2024-07-01']*3, horizon=['close']*3,
                                code=['000002', '600001', '000001'], score=[1., 2., 3.],
                                long_entry_price=[10., 20., 30.]))
    new = signals.iloc[[2, 0]][['date', 'horizon', 'code']].assign(score=[9., 8.])
    result = replace_scores(signals, new, {'000001', '000002'})
    assert result.score.tolist() == [8., 2., 9.]
    pd.testing.assert_frame_equal(signals.drop(columns='score'), result.drop(columns='score'))
    assert signals.score.tolist() == [1., 2., 3.]
    with pytest.raises(ContractError, match='misses'):
        replace_scores(signals, new.iloc[:1], {'000001', '000002'})
    with pytest.raises(ContractError, match='Duplicate'):
        replace_scores(signals, pd.concat([new, new]), {'000001', '000002'})
    with pytest.raises(ContractError, match='misses'):
        replace_scores(signals, new.assign(date='2024-07-02'), {'000001', '000002'})


def test_baseline_gate_checks_amounts_and_discrete_results_separately():
    config = Configuration('equal', 'separate', 'close', 'A', 5)
    rows = [dict(date='2024-07-01', markets=([.3, .7], [.001, -.002], [2, 3]),
                 selected_sh=4, selected_sz=5)]
    old = dict(dates=['2024-07-01'], base={'equal': [[.3, .7]]},
               series={config.key: [[.001, -.002, 4, 5, 2, 3]]})
    baseline_gate(rows, config, old, 1)
    bad = copy.deepcopy(rows)
    bad[0]['markets'][1][0] = .002
    with pytest.raises(AssertionError):
        baseline_gate(bad, config, old, 1)
    bad = copy.deepcopy(rows)
    bad[0]['selected_sz'] = 4
    with pytest.raises(ContractError, match='selection'):
        baseline_gate(bad, config, old, 1)


def test_period_metrics_start_from_previous_marks_and_sum_market_amounts():
    rows = [dict(date='2025-09-30', stage='oof', markets=([30, 80], [3, -1], [1,1])),
            dict(date='2025-10-09', stage='test_seen', markets=([32, 75], [-2, 5], [1,1])),
            dict(date='2026-07-01', stage='test_unseen', markets=([34, 85], [4, 2], [1,1]))]
    result = period_metrics(rows, [20,80])
    seen = result['test_seen']['markets']
    assert seen['all']['absolute'] == pytest.approx(110/112 - 1)
    assert seen['all']['excess'] == pytest.approx(1/110)
    assert seen['sh']['excess'] == pytest.approx(-5/30)
    assert result['all']['markets']['all']['absolute'] == pytest.approx(.25)


def test_shanghai_signal_pairs_original_and_replacement_on_same_stock_days():
    dates = ['2024-07-01']
    keys = ['date', 'horizon', 'code']
    rows = pd.DataFrame(dict(date=dates*6, horizon=['morning']*3+['close']*3,
        code=['600001', '600002', '600003']*2, score=[1., 2., 3.]*2,
        long_entry_fraction=1., long_exit_fraction=1., long_entry_price=10.,
        long_exit_price=[10.05, 10.2, 10.3]*2))
    carry = pd.DataFrame(columns=[*keys, 'side', 'entry_fraction', 'entry_price', 'realized_fraction',
        'exit_stamp', 'exit_fraction', 'exit_price', 'terminal', 'terminal_stamp', 'terminal_price'])
    predictions = rows[keys].assign(score=[3., 2., 1.]*2)
    result = paired_signal(rows, carry, predictions, dates)
    for horizon in ('morning', 'close'):
        assert result['B0'][horizon][0][1:] == pytest.approx([1., 3, 3])
        assert result['SSE+'][horizon][0][1:] == pytest.approx([-1., 3, 3])
    with pytest.raises(ContractError, match='absent'):
        paired_signal(rows, carry, predictions.iloc[1:], dates)
