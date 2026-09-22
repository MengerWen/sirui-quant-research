import numpy as np
import pandas as pd
import pytest

from algobench.depth_match_run import validate_panel, validate_dates, commit_day, validate_day
from algobench.depth_match_registry import depth_match_columns, depth_match_registry_hash


def fixture():
    p=pd.DataFrame([{'date':'2026-04-01','code':'000001',**dict.fromkeys(depth_match_columns(),0.)}])
    d=pd.DataFrame([{'date':'2026-04-01','code':'000001','N':2,'buy_orders':1,'sell_orders':1}])
    for c in depth_match_columns():
        d[c+'__numerator']=0.
        d[c+'__observable']=1
        d[c+'__unknown']=0
    identity=dict(date='2026-04-01',codes=['000001'],revision='a'*40,
                  registry_hash=depth_match_registry_hash(),config_hash='b'*64)
    return p,d,identity


def test_atomic_day_and_hash_tampering(tmp_path):
    p,d,i=fixture(); root=tmp_path/'day'
    commit_day(root,i,p,d,{'expected_stocks':1,'completed_stocks':1,'failed_stocks':0})
    assert validate_day(root,i)['rows']==1
    with pytest.raises(FileExistsError):
        commit_day(root,i,p,d,{})
    (root/'factors.parquet').write_bytes(b'bad')
    with pytest.raises(ValueError,match='hash'):
        validate_day(root,i)


@pytest.mark.parametrize('fault',['missing','extra','duplicate','infinite','range','keys','counts'])
def test_reject_incomplete_or_invalid_panel(fault):
    p,d,i=fixture()
    if fault=='missing': p=p.drop(columns=depth_match_columns()[0])
    if fault=='extra': p['extra']=0.
    if fault=='duplicate': p=pd.concat([p,p])
    if fault=='infinite': p[depth_match_columns()[0]]=np.inf
    if fault=='range': p[depth_match_columns()[0]]=1.1
    if fault=='keys': p['code']='000002'
    if fault=='counts': d['N']=3
    with pytest.raises(ValueError): validate_panel(p,d,i)


def test_exact_dates():
    assert validate_dates(['2026-04-01'],benchmark=True)==('2026-04-01',)
    with pytest.raises(ValueError): validate_dates(['2026-04-02'],benchmark=True)
    with pytest.raises(ValueError): validate_dates(['2026-04-01'],benchmark=False)


@pytest.mark.parametrize('identified',[None,False,True])
def test_sse_panel_publication_requires_identified_inputs(identified):
    p,d,i=fixture()
    p['code']=d['code']='600000'; i['codes']=['600000']
    if identified is not None: d['all_columns_identified']=identified
    if identified:
        validate_panel(p,d,i)
    else:
        with pytest.raises(ValueError,match='SSE factor input contract unresolved'):
            validate_panel(p,d,i)
