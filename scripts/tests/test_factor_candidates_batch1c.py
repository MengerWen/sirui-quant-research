from pathlib import Path
import sys
import pandas as pd
import pytest
sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'因子/algobench/src'),str(Path(__file__).resolve().parents[2]/'lv2_snapshot_workspace/src')]
from algobench.anchors import l1_io


def test_projection_keeps_default_queries_and_requires_raw_keys():
    base=l1_io.sql_l1_day_page('share_structure',day='2024-01-02',lower='000001',upper='000001',exchange='XSHE')
    assert 'total_a' not in base
    projected=l1_io.sql_l1_day_page('share_structure',day='2024-01-02',lower='000001',upper='000001',exchange='XSHE',columns=['order_book_id','date','circulation_a','total_a'])
    assert 'total_a' in projected and "= '2024-01-02'" in projected
    assert not any(x in projected.upper() for x in [' JOIN ',' BETWEEN ',' GROUP BY','OFFSET'])
    for columns in [('order_book_id','total_a'),('order_book_id','date','total_a;DROP'),('order_book_id','date','date')]:
        with pytest.raises(ValueError):l1_io.sql_l1_day_page('share_structure',day='2024-01-02',lower='000001',upper='000001',columns=columns)


def test_projection_survives_bisection_and_default_reader_signature():
    from snapshot.bounded_page_io import PageBudgetExceeded
    calls=[]
    def reader(table,**kw):
        calls.append(kw)
        if kw['lower']!=kw['upper']:raise PageBudgetExceeded('split')
        return pd.DataFrame([dict(order_book_id=kw['lower']+'.XSHE',date=kw['day'],total_a=10)])
    cols=('order_book_id','date','total_a')
    f=l1_io.fetch_l1_day('share_structure',day='2024-01-02',exchange='XSHE',ranges=(('000001','000002'),),reader=reader,columns=cols)
    assert len(f)==2 and all(x['columns']==cols for x in calls)
    def legacy(table,*,day,lower,upper,exchange,telemetry):
        return pd.DataFrame([dict(order_book_id=lower+'.XSHE',date=day)])
    assert len(l1_io.fetch_l1_day('share_structure',day='2024-01-02',exchange='XSHE',ranges=(('000001','000001'),),reader=legacy))==1
