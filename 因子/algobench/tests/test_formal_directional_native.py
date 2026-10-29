import os

import numpy as np
import pandas as pd
import pytest

from algobench.formal_aggregation import AggregationContext,_reduce_count_directional_matrix_reference
from algobench.formal_directional_native import load_directional_library


@pytest.fixture
def native():
    path=os.environ.get('SIRUI_DIRECTIONAL_NATIVE_MANIFEST')
    if not path:
        pytest.skip('explicit frozen directional build required')
    return load_directional_library(path)


def context(rows):
    rng=np.random.default_rng(101)
    return AggregationContext.from_lifecycle(pd.DataFrame(dict(order_id=np.arange(rows),
        submit_qty=np.ones(rows),amount_reference_price_tick_pre=np.ones(rows),
        count_eligible_pre=rng.random(rows)>.2,qty_eligible_pre=np.ones(rows,dtype=bool),
        amount_eligible_pre=np.ones(rows,dtype=bool),observable_for_lifecycle=np.ones(rows,dtype=bool),
        side=rng.choice(np.array(['B','S','U'],dtype=object),rows))))


@pytest.mark.parametrize('rows',[0,1,129,1009])
@pytest.mark.parametrize('columns',[1,2,7,94])
@pytest.mark.parametrize('layout',['C','F','strided','reversed'])
def test_directional_projection_preserves_every_sum_bit(native,rows,columns,layout):
    ctx=context(rows)
    rng=np.random.default_rng(87)
    matrix=rng.uniform(-1.,1.,(rows,columns))
    if rows:
        matrix[::3]=rng.choice(np.array([-0.,0.,1.,-1.]),(len(matrix[::3]),columns))
    matrix[ctx.count_base_mask & ctx.unknown_side_mask]=0.
    if layout=='F':matrix=np.asfortranarray(matrix)
    elif layout=='strided':
        storage=np.zeros((rows,columns*2));storage[:,::2]=matrix;matrix=storage[:,::2]
    elif layout=='reversed':matrix=matrix[:,::-1]
    before=_reduce_count_directional_matrix_reference(ctx,matrix,minimum=-1.,maximum=1.)
    after=native.reduce(ctx,matrix,minimum=-1.,maximum=1.)
    assert before.denominator==after.denominator
    for name in ('buy','sell','total','net','absnet'):
        expected,actual=getattr(before,name),getattr(after,name)
        assert expected.dtype==actual.dtype
        assert expected.tobytes()==actual.tobytes(),name


@pytest.mark.parametrize('case',['finite','bounds','unknown','invalid_bounds'])
def test_directional_validation_contract_matches_reference(native,case):
    ctx=context(31);matrix=np.zeros((31,3));options={}
    if case=='finite':matrix[0,0]=np.nan;options=dict(minimum=np.inf)
    if case=='bounds':matrix[0,0]=2.
    if case=='unknown':matrix[np.flatnonzero(ctx.count_base_mask & ctx.unknown_side_mask)[0],0]=1.
    if case=='invalid_bounds':options=dict(minimum=2.,maximum=1.)
    errors=[]
    for function in (_reduce_count_directional_matrix_reference,native.reduce):
        with pytest.raises(ValueError) as caught:function(ctx,matrix,**options)
        errors.append(str(caught.value))
    assert errors[0]==errors[1]


def test_explicit_column_sum_order_keeps_numpy_reference(native):
    ctx=context(1009);rng=np.random.default_rng(14);matrix=rng.random((1009,17))
    matrix[ctx.count_base_mask & ctx.unknown_side_mask]=0.
    before=_reduce_count_directional_matrix_reference(ctx,matrix,preserve_column_sum_order=True)
    after=native.reduce(ctx,matrix,preserve_column_sum_order=True)
    assert before.buy.tobytes()==after.buy.tobytes()
    assert before.sell.tobytes()==after.sell.tobytes()


def test_directional_shape_policy_selects_only_measured_layout_classes(native,monkeypatch):
    from algobench import formal_aggregation as aggregation
    from algobench.formal_array_native import ArrayNativeExecution
    settings=ArrayNativeExecution(True,'unused',directional_reduction_manifest=native.identity['manifest'],
        directional_minimum_c_cells=100,directional_minimum_f_rows=17,directional_f_columns=7)
    count=dict(python=0,native=0)
    reference=aggregation._reduce_count_directional_matrix_reference
    primitive=native.library.factor_directional_sums
    def old(*args,**kwargs):
        count['python']+=1
        return reference(*args,**kwargs)
    def compiled(*args):
        count['native']+=1
        return primitive(*args)
    monkeypatch.setattr(aggregation,'_reduce_count_directional_matrix_reference',old)
    monkeypatch.setattr(native.library,'factor_directional_sums',compiled)
    for rows,columns,layout in ((19,7,'C'),(10,7,'C'),(19,7,'F'),(19,8,'F')):
        ctx=context(rows);matrix=np.zeros((rows,columns),order=layout)
        expected=reference(ctx,matrix)
        actual=native.reduce(ctx,matrix,execution=settings)
        assert expected.buy.tobytes()==actual.buy.tobytes()
    assert count==dict(python=2,native=2)
