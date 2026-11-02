from copy import deepcopy
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compare_factor_computation_panels import (
    frozen_contract, comparison_contract, compare_abcd, compare_overlap,
    aggregate_column_statistics, t1_values_equal,
)


@pytest.fixture(scope='module')
def contract():
    return frozen_contract()


def bundle(tau=.4, penalty=.1):
    return dict(parameter_groups=dict(f31_bottleneck_threshold=dict(values=dict(tau_hc=tau)),
        lambda42=dict(values=dict(lambda42=penalty))))


def inputs(contract):
    old = pd.DataFrame(np.ones((2,344)), columns=list(contract['rename']))
    old.insert(0, 'code', ['000001', '000002'])
    old.insert(0, 'date', ['2026-03-19']*2)
    current = old.rename(columns=contract['rename'])
    return {name: (old if name in 'AB' else current).copy() for name in 'ABCD'}, pd.DataFrame(
        dict(date=['2026-03-19']*2, code=['000001', '000002'], special_positive_gap_edges=[0, 4]))


def ordinary(contract):
    return next(c for c in contract['columns'] if c not in set(contract['cluster_columns']+contract['t1_columns']))


def test_frozen_alignment_uses_order_and_logical_identity(contract):
    assert len(contract['columns']) == 344
    assert len(contract['cluster_columns']) == 146
    assert len(contract['t1_columns']) == 156
    changed = [left for left, right in contract['rename'].items() if left != right]
    assert len(changed) == 4 and all('f26_' in x or 'f27_' in x for x in changed)
    from algobench.formal_corrected344_manifest import load_corrected344_manifest, REPO
    root = REPO/'因子/algobench/configs'
    old = load_corrected344_manifest(root/'open5m_corrected_344_scope_v1.json', historical=True)
    new = load_corrected344_manifest(root/'open5m_corrected_344_scope_v3.json')
    new['features'][0]['index'] = 1
    with pytest.raises(ValueError, match='order'):
        comparison_contract(old, new)


def test_each_decomposition_change_is_limited_to_its_frozen_dependency(contract):
    panels, gaps = inputs(contract)
    stable = ordinary(contract)
    cluster = contract['cluster_columns'][0]
    t1_only = next(c for c in contract['t1_columns'] if c not in contract['cluster_columns'])
    panels['B'].loc[1, stable] = 2.
    panels['C'].loc[1, stable] = panels['D'].loc[1, stable] = 2.
    panels['C'].loc[0, cluster] = panels['D'].loc[0, cluster] = .2
    panels['D'].loc[0, t1_only] = .3
    result = compare_abcd(panels, gaps, bundle(), bundle(tau=.45), contract=contract)
    assert result['passed'] and result['AB']['gate_stock_days'] == 1
    assert all(result[name]['passed'] for name in ('AB','BC','CD'))
    panels['B'].loc[0, stable] = np.nan
    result = compare_abcd(panels, gaps, bundle(), bundle(tau=.45), contract=contract)
    assert not result['AB']['passed'] and not result['BC']['passed']
    assert result['AB']['gate_violations'][0]['nan_mismatches'] == 1


@pytest.mark.parametrize('stage', ['AB','BC','CD'])
def test_one_bit_outside_allowed_scope_fails_each_gate(contract, stage):
    panels, gaps = inputs(contract)
    panels[stage[1]].loc[0, ordinary(contract)] = np.nextafter(1.,2.)
    result = compare_abcd(panels, gaps, bundle(), bundle(tau=.45), contract=contract)
    assert not result[stage]['passed'] and not result['passed']


def test_equal_parameters_require_all_cd_columns_and_widen_z5_gate(contract):
    panels, gaps = inputs(contract)
    t1_only = next(c for c in contract['t1_columns'] if c not in contract['cluster_columns'])
    panels['D'].loc[0, t1_only] = .3
    assert not compare_abcd(panels, gaps, bundle(), bundle(), contract=contract)['CD']['passed']
    result = compare_overlap(panels['A'], panels['D'], gaps, bundle(), bundle(), contract=contract)
    assert not result['passed']
    assert compare_overlap(panels['A'], panels['D'], gaps, bundle(), bundle(tau=.45), contract=contract)['passed']
    assert not t1_values_equal(bundle(penalty=0.), bundle(penalty=-0.))


def test_gate_requires_the_same_column_dtype(contract):
    panels, gaps = inputs(contract)
    column = ordinary(contract)
    panels['B'][column] = panels['B'][column].astype('float32')
    with pytest.raises(ValueError, match='dtype differs'):
        compare_abcd(panels, gaps, bundle(), bundle(tau=.45), contract=contract)


@pytest.mark.parametrize('fault', ['missing', 'unknown', 'float', 'duplicate', 'population'])
def test_gap_evidence_cannot_silently_remove_stocks_from_gate(contract, fault):
    panels, gaps = inputs(contract)
    if fault == 'missing': gaps = gaps.drop(columns='special_positive_gap_edges')
    if fault == 'unknown': gaps['special_positive_gap_edges'] = [None, 4]
    if fault == 'float': gaps['special_positive_gap_edges'] = [0., 4.]
    if fault == 'duplicate': gaps.loc[1,'code'] = '000001'
    if fault == 'population': gaps.loc[1,'code'] = '000003'
    with pytest.raises(ValueError, match='special-gap'):
        compare_abcd(panels, gaps, bundle(), bundle(), contract=contract)


def test_z5_keeps_audited_unavailable_edges_unknown(contract):
    panels, gaps = inputs(contract)
    gaps = gaps.astype(object)
    gaps['availability_reason'] = ['available', 'no_evidence']
    gaps.loc[1, 'special_positive_gap_edges'] = None
    result = compare_overlap(panels['A'], panels['D'], gaps, bundle(), bundle(), contract=contract)
    assert result['stock_days'] == 2 and result['gate_stock_days'] == 1 and result['passed']
    gaps.loc[0, 'special_positive_gap_edges'] = None
    with pytest.raises(ValueError, match='observed counts'):
        compare_overlap(panels['A'], panels['D'], gaps, bundle(), bundle(), contract=contract)


def test_full_overlap_keeps_bounded_column_counts_maxima_and_missing_changes(contract):
    panels, gaps = inputs(contract)
    stable = ordinary(contract)
    panels['D'].loc[1,stable] = 3.
    first = compare_overlap(panels['A'], panels['D'], gaps, bundle(), bundle(), contract=contract)
    second = deepcopy(first)
    second['dates'] = ['2026-03-20']
    second['column_statistics'][0]['nan_mismatches'] = 1
    rows = aggregate_column_statistics([first, second])
    selected = next(row for row in rows if row['column'] == stable)
    assert len(rows) == 344 and selected['stock_days'] == 4
    assert selected['changed_stock_days'] == 2 and selected['max_absolute_change'] == 2.
    assert rows[0]['nan_mismatches'] == 1
    with pytest.raises(ValueError, match='repeated'):
        aggregate_column_statistics([first, first])
