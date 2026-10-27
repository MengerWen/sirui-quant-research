"""覆盖结构改写的数值、离散、缺失和边界审阅合同。"""
from dataclasses import replace
import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from algobench.formal_tolerance import (
    DecisionBoundary, frame_tolerance_comparison, table_tolerance_comparison,
)


def test_relative_tolerance_uses_symmetric_column_median_near_cancellation():
    left = pd.DataFrame(dict(score=[100., 100., 0.]))
    right = pd.DataFrame(dict(score=[100., 100., 5e-11]))
    result = frame_tolerance_comparison(left, right)
    assert result['passed']
    assert result['columns']['score']['median_nonzero'] == 100.
    assert result['columns']['score']['max_relative_error'] == 5e-13
    assert result['columns'] == frame_tolerance_comparison(right, left)['columns']
    right.iloc[2, 0] = 2e-10
    result = frame_tolerance_comparison(left, right)
    assert result['status'] == 'defect'
    assert result['columns']['score']['over_tolerance_count'] == 1
    assert result['float_differences'][0]['row'] == 2


def test_null_infinity_nan_and_signed_zero_contract():
    left = pd.DataFrame(dict(score=[0., -0., np.nan, np.inf, -np.inf]))
    right = pd.DataFrame(dict(score=[-0., 0., np.nan, np.inf, -np.inf]))
    assert frame_tolerance_comparison(left, right)['passed']
    right.iloc[3, 0] = -np.inf
    result = frame_tolerance_comparison(left, right)
    assert result['columns']['score']['nonfinite_mismatch'] == 1
    right.iloc[2, 0] = 0.
    assert frame_tolerance_comparison(left, right)['columns']['score']['missing_mismatch'] == 1
    json.dumps(result, allow_nan=False)


def test_extreme_finite_values_and_subnormal_median_do_not_overflow():
    high = np.finfo(float).max
    tiny = np.nextafter(0., 1.)
    for values in ([high, high], [tiny, tiny], [0., 0.]):
        frame = pd.DataFrame(dict(score=values))
        result = frame_tolerance_comparison(frame, frame.copy())
        assert result['passed']
        assert np.isfinite(result['columns']['score']['median_nonzero'])
    result = frame_tolerance_comparison(pd.DataFrame(dict(score=[high])), pd.DataFrame(dict(score=[-high])))
    assert result['columns']['score']['max_relative_error'] == 2.


def test_all_discrete_differences_preserve_large_ids_and_lists():
    size = 31
    left = pd.DataFrame(dict(order_id=np.arange(size, dtype=np.uint64) + 2**63,
                             ids=[[2**54 + i] for i in range(size)], flag=[False]*size))
    right = left.copy(deep=True)
    right['order_id'] += np.uint64(1)
    right['ids'] = [[2**54 + i + 1] for i in range(size)]
    right['flag'] = True
    result = frame_tolerance_comparison(left, right)
    assert len(result['discrete_differences']) == size * 3
    assert result['discrete_differences'][0]['left']['value'] == 2**63
    assert result['discrete_identities']['left'] != result['discrete_identities']['right']
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_float_storage_of_discrete_decisions_uses_exact_comparison():
    a = pd.DataFrame(dict(choice=[1.]))
    b = pd.DataFrame(dict(choice=[1. + 5e-13]))
    assert frame_tolerance_comparison(a, b)['passed']
    assert not frame_tolerance_comparison(a, b, discrete_columns=['choice'])['passed']


def test_key_alignment_is_explicit_and_preserves_large_integer_dtype():
    left = pd.DataFrame(dict(order_id=np.array([2**63+1, 2**63+2], dtype=np.uint64), score=[.1, .2]))
    right = left.iloc[::-1].reset_index(drop=True)
    assert not frame_tolerance_comparison(left, right, key_columns=['order_id'])['passed']
    assert frame_tolerance_comparison(left, right, key_columns=['order_id'], ordered=False)['passed']
    right.iloc[0, 0] = np.uint64(2**63+3)
    assert frame_tolerance_comparison(left, right, key_columns=['order_id'])['schema_differences'][0]['reason'] == 'row_set'
    with pytest.raises(ValueError, match='row keys'):
        frame_tolerance_comparison(left, left, ordered=False)
    duplicate = pd.concat([left.iloc[:1], left.iloc[:1]], ignore_index=True)
    with pytest.raises(ValueError, match='uniquely'):
        frame_tolerance_comparison(duplicate, duplicate, key_columns=['order_id'])


def test_schema_and_category_dictionary_are_exact():
    left = pd.DataFrame(dict(x=pd.Categorical(['B'], categories=['B', 'S'])))
    right = pd.DataFrame(dict(x=pd.Categorical(['B'], categories=['S', 'B'])))
    assert not frame_tolerance_comparison(left, right)['passed']
    a = pd.DataFrame(dict(x=pd.Series([1, None], dtype='Int64')))
    assert frame_tolerance_comparison(a, a)['passed']
    assert not frame_tolerance_comparison(a, a.astype('float64'))['passed']
    assert not frame_tolerance_comparison(a, a.iloc[:1])['passed']
    assert frame_tolerance_comparison(a.iloc[:0], a.iloc[:0])['passed']


def test_boundary_flips_require_both_sides_near_boundary_and_always_need_review():
    left = pd.DataFrame(dict(winner=[7], score=[1.]))
    right = pd.DataFrame(dict(winner=[8], score=[1. + 1e-13]))
    evidence = DecisionBoundary('winner', 0, 'ranking', 1., 1. - 1e-13,
                                1. + 1e-13, 1., 1., [7, 8], [8, 7])
    result = frame_tolerance_comparison(left, right, boundaries=[evidence])
    assert result['status'] == 'review_required' and not result['passed']
    flip = result['boundary_flips'][0]
    assert len(flip['downstream']) == 2
    assert flip['evidence']['left_key']['value'][0]['value'] == 7
    assert frame_tolerance_comparison(left, right)['status'] == 'defect'
    assert frame_tolerance_comparison(left, right, boundaries=[replace(evidence, right_value=1.01)])['status'] == 'defect'
    assert frame_tolerance_comparison(left, right, boundaries=[replace(evidence, left_value=1.01)])['status'] == 'defect'
    with pytest.raises(ValueError, match='duplicate'):
        frame_tolerance_comparison(left, right, boundaries=[evidence, evidence])
    with pytest.raises(ValueError, match='correspond'):
        frame_tolerance_comparison(left, left, boundaries=[evidence])
    with pytest.raises(ValueError, match='finite'):
        replace(evidence, left_value=np.nan)


def test_boundary_evidence_cannot_excuse_missing_state():
    left = pd.DataFrame(dict(flag=pd.Series([True], dtype='boolean')))
    right = pd.DataFrame(dict(flag=pd.Series([None], dtype='boolean')))
    evidence = DecisionBoundary('flag', 0, 'threshold', 0., 0., 0., 0., 0.)
    result = frame_tolerance_comparison(left, right, boundaries=[evidence])
    assert result['status'] == 'defect' and not result['boundary_flips']


def test_arrow_chunks_null_nan_nested_ids_and_key_alignment():
    def table(scores):
        return pa.table(dict(order_id=pa.array([2**63+1, 2**63+2], type=pa.uint64()),
                             score=scores, ids=[[2**54+1], [2**54+2]]))
    left = table(pa.array([None, np.nan], type=pa.float64()))
    assert table_tolerance_comparison(left, pa.concat_tables([left.slice(0, 1), left.slice(1)]))['passed']
    right = table(pa.array([np.nan, None], type=pa.float64()))
    assert not table_tolerance_comparison(left, right)['passed']
    right = left.take(pa.array([1, 0]))
    assert table_tolerance_comparison(left, right, key_columns=['order_id'], ordered=False)['passed']
    batch = left.to_batches()[0]
    assert table_tolerance_comparison(batch, batch)['passed']


@pytest.mark.parametrize('kind', ['threshold', 'ranking', 'tie'])
def test_boundary_evidence_records_tie_break_keys(kind):
    evidence = DecisionBoundary('id', 0, kind, 0., 0., 0., 0., 0., ['time', 7], ['time', 8])
    result = frame_tolerance_comparison(pd.DataFrame(dict(id=[7])), pd.DataFrame(dict(id=[8])), boundaries=[evidence])
    assert result['status'] == 'review_required'


def test_arrow_stored_index_columns_remain_in_row_contract_and_use_positional_alignment():
    frame = pd.DataFrame(dict(score=[1., np.nan]),
        index=pd.Index(np.array([2**63+1, 2**63+2], dtype=np.uint64), name='order_id'))
    left = pa.Table.from_pandas(frame, preserve_index=True)
    right = left.take(pa.array([1, 0]))
    result = table_tolerance_comparison(left, right, key_columns=['order_id'], ordered=False)
    assert result['passed'] and 'order_id' in result['columns']
    changed = right.set_column(1, right.schema.field('order_id'), pa.array([2**63+3, 2**63+1], type=pa.uint64()))
    assert not table_tolerance_comparison(left, changed, key_columns=['order_id'], ordered=False)['passed']


def test_arrow_nullable_integer_index_does_not_round_large_identity_values():
    frame = pd.DataFrame(dict(score=[1., 2.]),
        index=pd.Index(pd.array([2**54+1, None], dtype='Int64'), name='order_id'))
    left = pa.Table.from_pandas(frame, preserve_index=True)
    right = left.set_column(1, left.schema.field('order_id'), pa.array([2**54+2, None], type=pa.int64()))
    result = table_tolerance_comparison(left, right)
    assert not result['passed']
    assert result['discrete_differences'][0]['left']['value'] == 2**54+1
    assert result['discrete_identities']['left'] != result['discrete_identities']['right']


def test_boundary_evidence_lists_declared_downstream_rows_within_float_tolerance():
    left = pd.DataFrame(dict(winner=[7, 9], score=[1., 1.]))
    right = pd.DataFrame(dict(winner=[8, 9], score=[1. + 1e-13, 1. + 2e-13]))
    evidence = DecisionBoundary('winner', 0, 'tie', 1., 1., 1., 1., 1., downstream_rows=(1,))
    result = frame_tolerance_comparison(left, right, boundaries=[evidence])
    assert result['status'] == 'review_required'
    assert {(row['row'], row['column']) for row in result['boundary_flips'][0]['downstream']} == {
        (0, 'winner'), (0, 'score'), (1, 'score')}
    with pytest.raises(ValueError, match='must exist'):
        frame_tolerance_comparison(left, right, boundaries=[replace(evidence, downstream_rows=(2,))])


def test_stock_support_comparison_preserves_observations_when_float_runs_split():
    from algobench.formal_calibration_quantiles import reduce_stock_day,WeightedSupportRun
    from algobench.formal_tolerance import stock_support_tolerance_comparison
    a = reduce_stock_day(np.array([.5,.5,1.]))
    b = reduce_stock_day(np.array([.5,np.nextafter(.5,1.),1.]))
    result = stock_support_tolerance_comparison(a,b)
    assert result['passed'] and result['left_runs'] == 2 and result['right_runs'] == 3
    assert result['median_nonzero'] == .5
    assert not stock_support_tolerance_comparison(a,reduce_stock_day(np.array([.5,.6,1.])))['passed']
    assert not stock_support_tolerance_comparison(a,reduce_stock_day(np.array([.5,1.])))['passed']
    with pytest.raises(ValueError,match='multiplicities'):
        stock_support_tolerance_comparison(a,WeightedSupportRun(np.array([.5,1.]),np.array([.4,.6]),3))
