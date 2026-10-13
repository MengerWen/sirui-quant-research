import pandas as pd
from algobench.sse_truth_mask import ORDER_COLUMNS,TRADE_COLUMNS,CANCEL_COLUMNS,szse_to_sse_publication
from algobench.sse_order_research import project_stock_day,decode_types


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
