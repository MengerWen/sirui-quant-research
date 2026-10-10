from pathlib import Path
from types import SimpleNamespace
import json
import numpy as np
import pandas as pd
import pytest
from algobench.anchors import l1_io
from algobench.anchors.sse_reference import build_day,build_reference,load_reference,reference_root

DAY='2024-07-08'


def source(code='600000',**values):
    row=dict(order_book_id=code+'.XSHG',date=DAY,name='浦发银行',exchange='XSHG',status='Active',
        board_type='MainBoard',special_type='',listed_date='1999-11-10',de_listed_date='')
    row.update(values)
    return row


def inputs():
    instruments=pd.DataFrame([source(),source('688001',listed_date=DAY,board_type='KSH'),
                              source('689009',special_type='CDR'),source('600001',de_listed_date='2024-07-05')])
    bars=pd.DataFrame([dict(order_book_id=c+'.XSHG',date=DAY,volume=v) for c,v in [('600000',0),('688001',100)]])
    st=pd.DataFrame([dict(order_book_id='600000.XSHG',date=DAY,is_st=1)])
    shares=pd.DataFrame([dict(order_book_id='600000.XSHG',date=DAY,circulation_a=0),
                         dict(order_book_id='688001.XSHG',date=DAY,circulation_a=1000)])
    return instruments,bars,st,shares


def test_daily_membership_separates_suspension_st_and_cdr():
    f=build_day(DAY,*inputs()).set_index('code')
    assert f.index.tolist()==['600000','688001']
    assert f.loc['600000','is_suspended'] and f.loc['600000','is_st']
    assert not f.loc['600000','is_tradable'] and np.isnan(f.loc['600000','turnover_rate'])
    assert pd.isna(f.loc['688001','is_st']) and f.loc['688001','turnover_rate']==.1
    assert f.loc['688001','listing_age_days']==0


def test_new_sql_is_single_day_raw_fields_and_exchange_bound():
    for exchange in ('XSHE','XSHG'):
        for table in l1_io.DAY_TABLE_COLUMNS:
            sql=l1_io.sql_l1_day_page(table,day=DAY,lower='600000',upper='600079',exchange=exchange)
            assert "`date` = '2024-07-08'" in sql and f'600079.{exchange}' in sql
            assert not any(x in sql.upper() for x in (' ORDER BY',' GROUP BY',' JOIN ','BETWEEN','OFFSET',' IN ('))
    with pytest.raises(ValueError): l1_io.sql_l1_day_page('bad',day=DAY,lower='600000',upper='600079')


def test_l1_overbudget_interval_bisects_without_gaps():
    from snapshot.bounded_page_io import PageBudgetExceeded
    calls=[]
    def reader(table,**kwargs):
        lo,hi=kwargs['lower'],kwargs['upper']
        calls.append((lo,hi))
        if lo!=hi: raise PageBudgetExceeded('test')
        return pd.DataFrame([dict(order_book_id=lo+'.XSHG',date=DAY,is_st='0')])
    f=l1_io.fetch_l1_day('st_status',day=DAY,ranges=(('600000','600002'),),reader=reader)
    assert f.order_book_id.tolist()==['600000.XSHG','600001.XSHG','600002.XSHG']
    assert len(calls)==5


def test_independent_reference_requires_acceptance_hash_and_date(tmp_path):
    sources=dict(zip(l1_io.DAY_TABLE_COLUMNS,()))
    sources=dict(zip(('instrument_daily','daily_bar','st_status','share_structure'),inputs()))
    def reader(table,**kwargs): return sources[table]
    build_reference(tmp_path,[DAY],revision='test',reader=reader)
    with pytest.raises(ValueError,match='acceptance'): load_reference(tmp_path,[DAY])
    f=load_reference(tmp_path,[DAY],require_accepted=False)
    assert f.code.tolist()==['600000','688001']
    path=tmp_path/'manifest.json'
    document=json.loads(path.read_text())
    document['status']='accepted'
    path.write_text(json.dumps(document))
    assert len(load_reference(tmp_path,[DAY]))==2
    with pytest.raises(ValueError,match='coverage'): load_reference(tmp_path,['2024-07-09'])
    shard=tmp_path/'universe/2024-07.parquet'
    shard.write_bytes(shard.read_bytes()+b'x')
    with pytest.raises(ValueError,match='hash'): load_reference(tmp_path,[DAY])
    assert reference_root(SimpleNamespace(output_root=tmp_path,raw={})).is_relative_to(tmp_path)


def test_month_extension_reuses_hash_checked_raw_days(tmp_path):
    calls=[]
    def reader(table,day,**kwargs):
        calls.append((table,day))
        frame=dict(zip(('instrument_daily','daily_bar','st_status','share_structure'),inputs()))[table].copy()
        frame['date']=day
        return frame
    build_reference(tmp_path,[DAY],revision='first',reader=reader)
    result=build_reference(tmp_path,[DAY,'2024-07-09'],revision='second',reader=reader)
    assert len(calls)==8
    assert result['revision']=='second'
    assert result['execution_revisions']==['first','second']
    assert result['months']['2024-07']['normalization_revision']=='second'
    assert len(load_reference(tmp_path,[DAY,'2024-07-09'],require_accepted=False))==4
    with pytest.raises(ValueError,match='scope'):
        build_reference(tmp_path,[DAY,'2024-07-09'],revision='third',reader=reader,ranges=(('600000','600079'),))
