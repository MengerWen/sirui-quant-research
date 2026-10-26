import pandas as pd
import pytest
from algobench.formal_sse_inputs import context_plan, stock_row_identity, normalized_stock_rows, FIELDS


def test_context_plan_keeps_full_certified_ranges_and_exclusive_cutoff():
    plan=context_plan('2024-10-08')
    assert len(plan.codes)==8000
    assert [(block[0],block[-1]) for block in plan.code_range_blocks()]==[
        ('600000','605999'),('688000','689999')]
    assert plan.tables==('order','trade','cancel') and plan.table_parallelism==1
    assert plan.adaptive_page_size and plan.code_range_page_size==80
    for table in plan.tables:
        spec=plan.code_range_spec(table,plan.codes[:80])
        assert spec.data_time_upper_bound=='2024-10-08 09:35:00'
        assert len(spec.data_time_intervals)==1 and spec.columns==FIELDS[table]
        assert spec.data_time_intervals[0].start_inclusive is None
        assert spec.data_time_intervals[0].end_exclusive=='2024-10-08 09:35:00'
        assert 'received_time' not in spec.columns


def source():
    return pd.DataFrame(dict(code=[b'600000.SH']*3,seq=[2**53+3,2**53+1,2**53+1],
        quantity=[2.,1.,1.],price=[1.01,float('nan'),float('nan')]))


def test_raw_identity_normalizes_order_without_losing_duplicate_rows_or_large_ids():
    left=source();fields=tuple(left.columns)
    types=dict(code='object',seq='int64',quantity='float64',price='float64')
    right=left.iloc[::-1].reset_index(drop=True)
    right['code']='600000'
    assert stock_row_identity(left,fields,types)==stock_row_identity(right,fields,types)
    assert normalized_stock_rows(left,fields,types).seq.max()==2**53+3
    assert stock_row_identity(left,fields,types)!=stock_row_identity(right.drop_duplicates(),fields,types)
    changed=right.copy();changed.loc[0,'seq']+=1
    assert stock_row_identity(left,fields,types)!=stock_row_identity(changed,fields,types)
    changed=right.copy();changed.loc[0,'price']=0.
    assert stock_row_identity(left,fields,types)!=stock_row_identity(changed,fields,types)


def test_normalization_rejects_truncated_quantities_and_required_field_gaps():
    left=source();left.loc[0,'quantity']=1.5
    types=dict(code='object',seq='int64',quantity='int64',price='float64')
    with pytest.raises(ValueError,match='numeric value'):
        normalized_stock_rows(left,tuple(left.columns),types)
    with pytest.raises(ValueError,match='missing'):
        normalized_stock_rows(left.drop(columns='seq'),tuple(left.columns),types)


def test_memory_loader_uses_bounded_gateway_and_keeps_context_codes(monkeypatch):
    from dataclasses import replace
    import algobench.formal_sse_inputs as inputs
    import snapshot.query_plan as gateway
    full=context_plan('2024-10-08')
    monkeypatch.setattr(inputs,'context_plan',lambda day:replace(full,codes=('600000','600001')))
    calls=[]
    def load(spec, *, metrics, **kwargs):
        calls.append((spec.table,spec.code_range,kwargs['arrow_threads']))
        metrics.query_count=1;metrics.read_rows=1;metrics.retained_rows=1
        return {'600001':pd.DataFrame(dict(code=['600001'],seq=[7]))}
    def forbid(*args,**kwargs):
        raise AssertionError('raw input was persisted')
    monkeypatch.setattr(gateway,'load_table_code_range',load)
    monkeypatch.setattr(pd.DataFrame,'to_parquet',forbid)
    raw,receipt=inputs.load_memory_day('2024-10-08')
    assert calls==[(table,('600000','600001'),4) for table in inputs.TABLES]
    assert all(set(raw.table_frames[table])=={'600001'} for table in inputs.TABLES)
    assert len(receipt['tables'])==3 and all(row['query_count']==1 for row in receipt['tables'])
