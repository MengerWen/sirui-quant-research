import numpy as np
import pandas as pd
import pytest
from algobench.formal_sse_inputs import context_plan, stock_row_identity, normalized_stock_rows, FIELDS


@pytest.mark.parametrize('bytes_values',[False,True])
@pytest.mark.parametrize('strict_sequence',[False,True])
def test_stock_event_stream_preserves_stable_ties_duplicate_choice_and_cutoff(bytes_values,strict_sequence):
    from algobench.formal_sse_inputs import stock_event_stream
    from snapshot.events import build_event_stream
    day='2026-06-30'
    order=pd.DataFrame(dict(seq=np.array([2**53+3,2**53+1,2**53+1,2**53+4],np.int64),
        channel_no=[1]*4,code=['600000']*4,data_time=pd.to_datetime([day+' 09:30:00']*3+[day+' 09:35:00']),
        qty=[3,1,1,4],price=[10.]*4,side=['B']*4,order_id=[3,1,1,4],ord_type=['L']*4,
        received_time=pd.to_datetime([day+' 09:30:01',day+' 09:30:02',day+' 09:30:03',day+' 09:35:01'])))
    trade=order.iloc[:1].copy().drop(columns=['order_id','ord_type'])
    trade['bid_id']=3;trade['ask_id']=1
    cancel=order.iloc[1:2].copy().drop(columns=['price','ord_type'])
    if strict_sequence:
        order = order.drop(index=2)
        trade['seq'] = 2**53+2
        cancel['seq'] = 2**53+4
    if bytes_values:
        for frame in (order,trade,cancel):
            for name in ('code','side','ord_type'):
                if name in frame:frame[name]=frame[name].str.encode('ascii')
    expected=build_event_stream(order,trade,cancel)
    expected=expected.loc[expected.ts.lt(day+' 09:35:00')].copy()
    expected=expected.drop_duplicates([name for name in expected if name!='received_ts'])
    expected=expected.sort_values(['channel_no','seq'],kind='stable').reset_index(drop=True)
    expected['event_pos']=np.arange(len(expected),dtype=np.int64)
    actual=stock_event_stream(order,trade,cancel,day=day)
    pd.testing.assert_frame_equal(actual,expected,check_exact=True)
    assert len(actual)==4 and actual.seq.max()==2**53+(4 if strict_sequence else 3)
    cancel.loc[:,'channel_no']=2
    with pytest.raises(ValueError,match='one certified channel'):
        stock_event_stream(order,trade,cancel,day=day)


@pytest.mark.parametrize('mixed_schema',[False,True])
def test_batch_input_identity_matches_each_stock_with_duplicates_and_large_ids(mixed_schema):
    from algobench.formal_sse_inputs import batch_stock_row_identities
    a=source().loc[:,['seq','code','quantity','price']]
    b=a.iloc[::-1].reset_index(drop=True).copy();b['code']=b'600001.SH'
    if mixed_schema:b['quantity']=b.quantity.astype('int64')
    frames={'600000':a,'600001':b}
    fields=tuple(a.columns)
    expected={code:stock_row_identity(frame,fields,frame.dtypes.to_dict()) for code,frame in frames.items()}
    assert batch_stock_row_identities(frames,fields)==expected


def test_batch_input_identity_preserves_boundary_groups_and_stock_order():
    from algobench.formal_sse_inputs import batch_stock_row_identities
    frames={}
    for number in range(35):
        frame=source().loc[:,['seq','code','quantity','price']]
        code=str(600000+number);frame['code']=code+'.SH'
        frames[code]=frame
    fields=tuple(frame.columns)
    expected={code:stock_row_identity(frame,fields,frame.dtypes.to_dict()) for code,frame in frames.items()}
    assert batch_stock_row_identities(dict(reversed(list(frames.items()))),fields)==expected


def test_ordered_stock_blocks_keep_each_stocks_identity_without_global_sort(monkeypatch):
    from algobench import formal_sse_inputs as inputs
    from algobench.formal_sse_clock_native import clock_build

    if clock_build() is None:
        pytest.skip('native SSE clock is not installed')
    a = pd.DataFrame({'seq': [2, 5, 9], 'channel_no': [1, 1, 1],
                      'code': ['600000.SH'] * 3, 'price': [11., 12., 10.]})
    b = a.assign(channel_no=2, code='600001.SH')
    frames = {'600001': b, '600000': a}
    fields = tuple(a.columns)
    expected = {code: inputs.stock_row_identity(frame, fields, frame.dtypes.to_dict())
                for code, frame in frames.items()}
    monkeypatch.setattr(inputs, '_order_stock_rows',
                        lambda *_: pytest.fail('ordered stock blocks used global sorting'))
    assert inputs.batch_stock_row_identities(frames, fields) == expected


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


def test_page_workload_uses_per_stock_proxy_and_the_tighter_row_or_byte_budget():
    from algobench.formal_sse_inputs import workload_page_hints
    model=dict(schema_version='sse-code-page-workload-v1',tables={name:dict(global_ratio=2.,
        by_code={'600000':4.},floor_rows=50.,bytes_per_row=128.) for name in FIELDS})
    frame=pd.DataFrame(dict(code=['600000','600001'],num_trades=[100.,0.]))
    weights=workload_page_hints(frame,model)
    assert weights=={'600000':450./393216,'600001':50./393216}
    plan=context_plan('2024-10-08',workload_by_code=weights)
    assert dict(plan.workload_by_code)==weights and plan.workload_target==.8
    frame.loc[0,'num_trades']=np.nan
    with pytest.raises(ValueError,match='finite'):
        workload_page_hints(frame,model)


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


def test_unique_first_key_normalization_matches_full_lexicographic_contract():
    frame=pd.DataFrame(dict(seq=np.array([2**54+3,2**54+1,2**54+2],dtype='int64'),
        code=pd.Series(['600001.SH']*3,dtype='string'),price=[np.nan,-0.,1.]))
    fields=tuple(frame.columns)
    expected=frame.copy()
    expected['code']=expected.code.map(lambda value:str(value).split('.')[0]).astype(frame.code.dtype)
    expected=expected.sort_values(list(fields),kind='stable',na_position='last').reset_index(drop=True)
    actual=normalized_stock_rows(frame,fields,frame.dtypes.to_dict())
    pd.testing.assert_frame_equal(actual,expected,check_exact=True)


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
    assert sorted(calls)==sorted((table,('600000','600001'),4) for table in inputs.TABLES)
    assert all(set(raw.table_frames[table])=={'600001'} for table in inputs.TABLES)
    assert len(receipt['tables'])==3 and all(row['query_count']==1 for row in receipt['tables'])
    assert receipt['raw_retained_bytes']==raw.parent_retained_bytes()
    with pytest.raises(ValueError,match='raw-input budget'):
        inputs.load_memory_day('2024-10-08',maximum_bytes=1)


def test_prefetched_memory_days_share_a_split_input_budget(monkeypatch):
    import algobench.formal_sse_inputs as inputs
    calls=[]
    def load(day,*,maximum_bytes):calls.append((day,maximum_bytes));return day
    monkeypatch.setattr(inputs,'load_memory_day',load)
    assert list(inputs.iter_memory_days(['2024-01-02','2024-01-03'],raw_memory_budget_bytes=16))==[
        ('2024-01-02','2024-01-02'),('2024-01-03','2024-01-03')]
    assert calls==[('2024-01-02',8),('2024-01-03',8)]


def test_equity_index_reuse_checks_source_cutoff_channels_and_payload(tmp_path):
    import numpy as np
    from algobench.sse_channel_sequence import ChannelSequenceIndex,EQUITY_CLOCK
    from algobench.formal_sse_inputs import load_verified_equity_indices
    day='2024-10-08';expected={}
    for channel in range(1,7):
        index=ChannelSequenceIndex(day,channel,np.array([1]),np.array([],dtype='int64'),np.array([1,2]),
            {'cutoff_exclusive':day+' 09:35:00'},'a'*64,'scientific-code',clock=EQUITY_CLOCK)
        index.save(tmp_path/f'equity-{day}-channel-{channel}.npz');expected[channel]=index.identity
    loaded=load_verified_equity_indices(tmp_path,day,source_sha256='a'*64,expected_identities=expected)
    assert {key:value.identity for key,value in loaded.items()}==expected
    with pytest.raises(ValueError,match='source, date, channel or cutoff'):
        load_verified_equity_indices(tmp_path,day,source_sha256='b'*64,expected_identities=expected)
    path=tmp_path/f'equity-{day}-channel-1.npz';path.write_bytes(path.read_bytes()+b'changed')
    with pytest.raises(ValueError,match='payload hash'):
        load_verified_equity_indices(tmp_path,day,source_sha256='a'*64,expected_identities=expected)
