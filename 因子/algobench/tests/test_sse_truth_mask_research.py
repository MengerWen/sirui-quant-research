import pandas as pd
from algobench.sse_truth_mask import ORDER_COLUMNS,TRADE_COLUMNS,CANCEL_COLUMNS,szse_to_sse_publication
from algobench.sse_order_research import project_stock_day,decode_types


def test_same_timestamp_nonadjacent_investor_cancel_preserves_public_residual():
    from test_sse_order_flow import tables
    raw = tables([(1,'09:29:58',1,'S',100,10.),
                  (2,'09:30:00',2,'B',200,0.),
                  (4,'09:30:00',4,'B',100,9.9)],
                 [(3,'09:30:00',2,1,'B',100,10.)],
                 [(5,'09:30:00',2,'B',100)], code='000001')
    raw[0].loc[raw[0].order_id.eq(2),'ord_type'] = 'M'
    order, _, cancel, stats = szse_to_sse_publication(*raw)
    residual = order.loc[order.order_id.eq(2)].iloc[0]
    assert (residual.seq, residual.qty, residual.price) == (7,100,10.)
    assert cancel.seq.tolist() == [10]
    assert stats['hidden_remainders'] == 0


def test_stock_transform_preserves_global_channel_slots_and_native_residual_shape():
    from test_sse_order_flow import tables
    import numpy as np
    raw = tables([(1,'09:29:58',1,'S',100,10.), (10,'09:30:00',10,'B',200,10.)],
        [(11,'09:30:00',10,1,'B',100,10.)], code='000001')
    order, trade, cancel, _ = szse_to_sse_publication(*raw)
    assert not order.seq.eq(20).any()
    assert order.loc[order.order_id.eq(10),'seq'].iloc[0] == 23
    assert trade.seq.tolist() == [22]
    other = tables([(9,'09:30:00',90,'B',100,9.9)], code='000002')
    second = szse_to_sse_publication(*other)
    all_sequences = np.concatenate([f.seq.to_numpy() for f in (order,trade,cancel,*second[:3])])
    assert len(np.unique(all_sequences)) == len(all_sequences)


def test_hidden_entry_receipt_time_does_not_enter_publication_or_factor_input():
    from test_sse_order_flow import tables
    from test_sse_public_adapter import adapt_tables
    from algobench.formal_exactness import frame_exactness_identity
    raw = tables([(1,'09:29:58',1,'B',100,9.9), (2,'09:29:58',2,'S',100,10.),
                  (10,'09:30:00',10,'B',200,10.)], [(11,'09:30:00',10,2,'B',100,10.)], code='000001')
    changed = [f.copy() for f in raw]
    changed[0].loc[changed[0].order_id.eq(10),'received_time'] += pd.Timedelta(seconds=5)
    left, right = szse_to_sse_publication(*raw), szse_to_sse_publication(*changed)
    for a,b in zip(left[:3],right[:3]):
        pd.testing.assert_frame_equal(a,b,check_exact=True)
    a,_ = adapt_tables([f.assign(code='600000') for f in left[:3]])
    b,_ = adapt_tables([f.assign(code='600000') for f in right[:3]])
    receipt_variant = [f.assign(code='600000') for f in left[:3]]
    receipt_variant[0].loc[receipt_variant[0].order_id.eq(10),'received_time'] += pd.Timedelta(seconds=3)
    c,_ = adapt_tables(receipt_variant)
    for name in ('events','lifecycle','event_prestate'):
        assert frame_exactness_identity(getattr(a,name)) == frame_exactness_identity(getattr(b,name))
        assert frame_exactness_identity(getattr(a,name)) == frame_exactness_identity(getattr(c,name))
        assert getattr(a,name).attrs == getattr(c,name).attrs


def test_own_best_price_includes_preceding_converted_market_residual():
    day='2024-10-08'
    o=pd.DataFrame([(1,1,'000020',100,16.80,day+' 09:20:00','B',1,'L'),
                    (2,1,'000020',100,16.95,day+' 09:20:01','S',2,'L'),
                    (3,1,'000020',300,0.,day+' 09:30:00','S',3,'M'),
                    (5,1,'000020',300,0.,day+' 09:30:01','S',4,'U')],
        columns=[c for c in ORDER_COLUMNS if c!='received_time'])
    t=pd.DataFrame([(4,1,'000020',100,16.80,day+' 09:30:00','S',1,3)],
        columns=[c for c in TRADE_COLUMNS if c!='received_time'])
    c=pd.DataFrame([(6,1,'000020',200,day+' 09:30:02','S',3),
                    (7,1,'000020',300,day+' 09:30:03','S',4)],
        columns=[c for c in CANCEL_COLUMNS if c!='received_time'])
    for f in (o,t,c):f['received_time']=f.data_time
    masked,_,_,_=szse_to_sse_publication(o,t,c)
    assert masked.loc[masked.order_id.eq(4),'price'].iloc[0]==16.80
    f,d=project_stock_day(o,t,c,market='XSHE',date=day,code='000020')
    assert d['status']=='complete' and d['counterexamples']==0 and d['rule_errors']==0
    u=f.loc[f.true_type.eq('U')].iloc[0]
    assert 'own_best' in decode_types(u.types) and u.proof_type==''
