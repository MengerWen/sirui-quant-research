import copy
import json

import numpy as np
import pandas as pd
import pytest

import _bootstrap
from algobench.ml.contracts import ContractError
from baseline_base_evaluation import Configuration
from run_baseline_g2_comparison import D24, ROOT, baseline_gate, member_records, replace_scores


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
