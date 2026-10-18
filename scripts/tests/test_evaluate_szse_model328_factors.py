import importlib.util
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT.parent / '因子/algobench/src')]
spec = importlib.util.spec_from_file_location('model328_evaluation', ROOT / 'evaluate_szse_model328_factors.py')
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)
from algobench.formal_raw_bank_evaluation import evaluate_factor


@pytest.mark.parametrize('values', [
    np.repeat([0., .2, .5, 1.], 20), np.full(80, 0.), np.full(80, np.nan),
    np.r_[np.linspace(-1.2, 1.2, 75), np.full(5, np.nan)],
])
def test_daily_consumer_matches_public_evaluator(values):
    panel = pd.DataFrame({'date': ['2024-01-02'] * 80, 'code': [str(i) for i in range(80)], 'factor': values})
    returns = np.sin(np.arange(80)) * .01
    returns[::13] = np.nan
    labels = panel[['date', 'code']].assign(**{evaluation.LABEL: returns})
    arrays, x, y, checks = evaluation.daily_arrays(panel.copy(), labels.copy(), [{'factor_id': 'factor', 'domain': [-1., 1.]}])
    reference = evaluate_factor(pd.DataFrame({'date': panel.date, 'code': panel.code, 'value': values, 'return': returns}), domain=[-1, 1])
    np.testing.assert_allclose(arrays['ic'][0], reference['daily_ic'][['pearson_ic', 'rank_ic']].iloc[0], equal_nan=True)
    groups = reference['group_daily']
    np.testing.assert_allclose(arrays['groups'][0], groups[['stock_count', 'raw_return', 'excess_return']], equal_nan=True, atol=1e-14)
    np.testing.assert_allclose(arrays['bins'][0, :, 0], reference['shape'].observation_count)
    np.testing.assert_allclose(arrays['bins'][0, :, 2], reference['shape'].mean_forward_return_daily_equal, equal_nan=True, atol=1e-14)
    assert np.sum(arrays['groups'][0, :10, 0]) == np.sum(np.isfinite(values) & np.isfinite(returns))


def test_alignment_rejects_label_key_substitution():
    panel = pd.DataFrame({'date': ['2024-01-02'] * 2, 'code': ['1', '2'], 'x': [0., 1.]})
    labels = pd.DataFrame({'date': ['2024-01-02'] * 2, 'code': ['1', '3'], evaluation.LABEL: [0., .1]})
    with pytest.raises(ValueError, match='keys differ'):
        evaluation.daily_arrays(panel, labels, [{'factor_id': 'x', 'domain': [0, 1]}])


def test_density_keeps_all_pairs_and_statistics_matches_contract():
    x, y = np.arange(100), np.sin(np.arange(100))
    full = evaluation.density(x, y, [x.min(), x.max(), y.min(), y.max()])
    assert full['included'] == sum(c[2] for c in full['cells']) == 100
    assert full['outside'] == 0
    assert evaluation.statistics([0., 1., 0.])[0] == pytest.approx(1/3)
    assert evaluation.statistics([np.nan])[4] == 0
