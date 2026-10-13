import pandas as pd
from algobench.sse_order_research import project_stock_day, decode_types, FEATURES
from algobench.sse_truth_mask import ORDER_COLUMNS,TRADE_COLUMNS,CANCEL_COLUMNS


def tables(kind='L',qty=200,price=2.60,hidden=False):
    rows=[(1,1,'000001',100,2.5,'2024-01-02 09:20:00','S',1,'L'),
          (2,1,'000001',100,2.49,'2024-01-02 09:20:01','B',2,'L'),
          (3,1,'000001',qty,price,'2024-01-02 09:30:01','B',3,kind)]
    o=pd.DataFrame(rows,columns=[c for c in ORDER_COLUMNS if c!='received_time'])
    t=pd.DataFrame([(4,1,'000001',100,2.5,'2024-01-02 09:30:01','B',3,1)],
                    columns=[c for c in TRADE_COLUMNS if c!='received_time'])
    c=pd.DataFrame([(5,1,'000001',qty-100,'2024-01-02 09:30:01','B',3)] if hidden else [],
                    columns=[c for c in CANCEL_COLUMNS if c!='received_time'])
    return o,t,c


def test_masked_limit_preserves_native_proof_and_true_feasible_set():
    f,d=project_stock_day(*tables(),market='XSHE',date='2024-01-02',code='000001')
    assert d['status']=='complete' and d['counterexamples']==d['rule_errors']==0
    r=f.iloc[0]
    assert r.true_qty==r.proof_qty==r.v1_qty==200
    assert r.proof_price==r.v1_price==r.true_price==260
    assert decode_types(r.types)==('L',)
    assert all(name in f for name in FEATURES)


def test_hidden_market_remainder_is_not_labelled_as_quantity_proof():
    f,d=project_stock_day(*tables('M',200,0,True),market='XSHE',date='2024-01-02',code='000001')
    assert d['counterexamples']==d['rule_errors']==0 and d['mask']['hidden_remainders']==1
    r=f.iloc[0]
    assert r.true_qty==200 and r.v1_qty==100 and r.proof_qty==-1
    assert 'all_ioc' in decode_types(r.types)


def test_nonlimit_quote_placeholder_is_not_a_submitted_limit_truth():
    import pytest
    from algobench.sse_order_research import truth_price
    assert truth_price(.123,'M') is None
    with pytest.raises(ValueError,match='tick grid'):truth_price(.123,'L')
    f,d=project_stock_day(*tables('M',200,.123,True),market='XSHE',date='2024-01-02',code='000001')
    assert d['status']=='complete' and d['counterexamples']==0 and f.true_price.iloc[0]==-1


def test_vendor_floating_price_uses_the_same_native_integer_grid_as_book_events():
    import numpy as np
    from algobench.sse_order_research import tick
    assert tick(np.float32(63.72))==6372
    assert tick(63.720001)==6372


def test_missing_passive_order_returns_failure_position():
    o,t,c=tables()
    o=o.loc[o.order_id.ne(1)].copy();o.code='600001';t.code='600001';c.code='600001'
    o=o.loc[o.order_id.ne(3)]
    f,d=project_stock_day(o,t,c,market='XSHG',date='2024-01-02',code='600001')
    assert d['status']=='native_replay_failure'
    assert 'missing passive' in d['failure']['error'] and d['failure']['seq']==4
    assert set(f.order_id)=={1,3} and not f.v1_computable.any()
    assert f.source_status.str.contains('unavailable').all()
    assert all(len(v)==7 for v in f.quantity_lower_by_type)


def test_unavailable_book_preserves_gateway_upper_without_daily_price_band():
    o,t,c=tables()
    o=o.loc[o.order_id.ne(1)&o.order_id.ne(3)].copy()
    o.code='688615';t.code='688615';c.code='688615'
    f,d=project_stock_day(o,t,c,market='XSHG',date='2024-01-02',code='688615')
    assert d['status']=='native_replay_failure'
    assert f.protection_upper.eq(999999).all()
    active=f.loc[f.order_id.eq(3)].iloc[0]
    assert active.limit_lower==250 and active.limit_upper==999999
