from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _bootstrap
from _market_diagnostics import (column_groups, spearman_matrix, rank_ic, spectral_summary,
    freeze_clusters, group_indices, sampling_indices, bitwise_float32, signed_reduction,
    share_summary, choose_sample)
from algobench.ml.contracts import ContractError


def test_pairwise_spearman_and_rank_ic_preserve_missing_and_constants():
    x = np.array([[1, 4, 0], [2, 3, 0], [np.nan, 2, 0], [4, 1, 0]], float)
    observed = spearman_matrix(x)
    expected = pd.DataFrame(x).corr(method='spearman', min_periods=3).to_numpy()
    np.testing.assert_allclose(observed, expected, equal_nan=True)
    ic = rank_ic(x, np.array([1., 2., np.nan, 4.]))
    np.testing.assert_allclose(ic[:2], [1., -1.])
    assert np.isnan(ic[2])


def test_full_feature_prefix_groups_and_f42_variants_share_one_base():
    root = Path(__file__).resolve().parents[2]
    scope = json.loads((root/'因子/algobench/configs/open5m_corrected_344_scope_v3.json').read_text(encoding='utf-8'))
    columns = [r['model_column'] for r in scope['features']]
    groups = column_groups(columns, market='XSHE')
    assert [sum(r['category'] == name for r in groups['rows']) for name in
            ('algorithm', 'cancel_phase', 'depth_match')] == [272, 48, 24]
    f42 = [r for r in groups['rows'] if r['column'].startswith('old__f42_')]
    assert len(f42) == 12 and {r['base'] for r in f42} == {'algorithm:f42'}
    with pytest.raises(ContractError):
        column_groups(['unknown'], market='XSHE')


def test_negative_correlation_clusters_and_known_rank_spectrum():
    columns = ['old__f01_x', 'cancel_buy__cph01_x', 'depth__dm01_buy']
    groups = column_groups(columns, market='XSHG')
    corr = np.array([[1, -.95, 0], [-.95, 1, 0], [0, 0, 1.]])
    frozen, clusters, _ = freeze_clusters(groups, corr)
    assert clusters['rho_0.9']['count'] == 2
    assert clusters['rho_0.9']['cross_category'][0]['size'] == 2
    assert len(group_indices(frozen)['category']) == 3
    spectrum = spectral_summary(np.ones((4, 4)))
    assert spectrum['components_90'] == 1
    assert spectrum['participation_rank'] == pytest.approx(1.)
    assert spectrum['entropy_rank'] == pytest.approx(1.)


def test_sampling_is_equal_per_date_and_independent_of_input_order():
    codes = np.array(['000003', '000001', '000005', '000002', '000004'])
    selected = sampling_indices('2025-09-30', codes, 3, market='XSHE')
    reordered = codes[::-1]
    selected_reordered = sampling_indices('2025-09-30', reordered, 3, market='XSHE')
    assert set(codes[selected]) == set(reordered[selected_reordered])
    assert len(selected) == 3
    assert len(sampling_indices('2025-09-29', codes, 3, market='XSHE')) == 3


def test_oof_bitwise_gate_includes_signed_zero_and_float32_conversion():
    expected = np.array([1., -0.], dtype=np.float32)
    assert bitwise_float32(expected, expected.astype(float))['mismatch_rows'] == 0
    with pytest.raises(ContractError, match='bit mismatch'):
        bitwise_float32(expected, np.array([1., 0.]))


def test_signed_ensemble_and_group_cancellation_precede_absolute_value():
    first = np.array([[5., -4., 1.], [3., -2., -1.]])
    second = np.array([[-3., 2., 1.], [-1., 0., -1.]])
    ensemble = (first+second)/2
    systems = {'base': {'a': [0, 1], 'b': [2]}}
    feature, grouped = signed_reduction(ensemble, systems)
    np.testing.assert_allclose(feature, [1., 1., 1.])
    np.testing.assert_array_equal(grouped['base'], [0., 2.])
    summary = share_summary(grouped['base'], systems['base'])
    assert summary['groups'][0]['id'] == 'b' and summary['groups'][0]['share'] == 1.
    assert summary['participation_groups'] == 1.


def test_speed_gate_continues_with_fixed_sample_after_three_hours():
    assert choose_sample(10800, 1000, full_rows=308000, dates=308, minimum_daily=900) is None
    count = choose_sample(20000, 2000, full_rows=308000, dates=308, minimum_daily=900)
    assert 0 < count <= 500
