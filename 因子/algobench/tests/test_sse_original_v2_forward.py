import importlib.util
from pathlib import Path
import pandas as pd


def test_native_failure_retains_all_later_orders_in_forward_denominator(tmp_path):
    from algobench.sse_truth_mask import ORDER_COLUMNS,TRADE_COLUMNS,CANCEL_COLUMNS
    path=Path(__file__).resolve().parents[3]/'scripts/sse_original_v2_forward.py'
    spec=importlib.util.spec_from_file_location('order_only_forward',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    order=pd.DataFrame([
        (1,1,'600001',100,2.5,'2024-01-02 09:20:00','S',1,'L'),
        (2,1,'600001',100,2.49,'2024-01-02 09:30:01','B',2,'L'),
        (3,1,'600001',100,2.51,'2024-01-02 09:30:02','S',3,'L'),
        (5,1,'600001',100,2.48,'2024-01-02 09:30:04','B',4,'L')],
        columns=[c for c in ORDER_COLUMNS if c!='received_time'])
    trade=pd.DataFrame([(4,1,'600001',100,2.5,'2024-01-02 09:30:03','B',9,9999)],
                      columns=[c for c in TRADE_COLUMNS if c!='received_time'])
    cancel=pd.DataFrame(columns=[c for c in CANCEL_COLUMNS if c!='received_time'])
    estimates=[]
    for oid,side,price in [(2,'B',249),(3,'S',251),(4,'B',248)]:
        estimates.append(dict(order_id=oid,side=side,seconds=oid,board='main',active=False,
            executed=0,residual_qty=100,residual_price=price,worst_price=-1,levels=0,exhausted=False,
            own_best=-1,episode_complete=True,estimate_unavailable=False,quantity_estimate_unavailable=oid==3,
            stock_complete=True,sample_quantity=[100]*20,sample_limit_conditional_L=[price]*20,sample_type_feasible=[1]*20))
    result=m.forward_stock(('2024-01-02','600001',(order,trade,cancel),
                            {'sse_only':pd.DataFrame(estimates)},'identity',str(tmp_path)))
    assert result['native_failure'] is not None
    assert result['expected_orders']['sse_only']==3
    assert result['stats']['sse_only|all']['orders']==1
    assert result['unavailable']['sse_only']==2 and result['unencountered_orders']['sse_only']==1
