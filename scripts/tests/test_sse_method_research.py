import sys
from pathlib import Path
import json

import pytest

pytest.importorskip('resource')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import research_sse_marketability_f26 as research


def test_sse_cohort_is_stratified_bounded_and_preserves_heavy_members_under_reordering():
    pd=research.pd
    counts=pd.Series({**{f'600{i:03}':i+1 for i in range(100)},
                      **{f'688{i:03}':i+1 for i in range(100)}})
    selected=research.stratified_codes(counts,market='XSHG')
    assert len(selected)==len(set(selected))==24
    assert {'600099','600098','688099','688098'}<=set(selected)
    assert sum(c.startswith('688') for c in selected)==12
    assert selected==research.stratified_codes(counts.iloc[::-1],market='XSHG')


def test_szse_cohort_contains_both_boards_heavy_and_known_tail_without_exceeding_eight():
    counts=research.pd.Series({**{f'000{i:03}':i+1 for i in range(100)},
                              **{f'300{i:03}':i+1 for i in range(100)},'300187':20})
    selected=research.stratified_codes(counts,market='XSHE')
    assert len(selected)==len(set(selected))==8
    assert {'000099','300099','300187'}<=set(selected)


@pytest.mark.parametrize('key,value',[('sse_max_stock_days',73),('szse_max_stock_days',17),
    ('doris_queries',1),('formal_601_days_started',True),('sse_dates',['2026-06-30'])])
def test_config_rejects_expansion_of_the_authorized_scope(tmp_path,key,value):
    path=research.REPO/'因子/algobench/configs/sse_marketability_f26_research_v1.json'
    config,_=research.load_config(path)
    config[key]=value
    changed=tmp_path/'config.json';changed.write_text(json.dumps(config))
    with pytest.raises(ValueError,match='authorized scope'):
        research.load_config(changed)


def test_real_public_builder_ignores_appended_or_changed_post_cutoff_messages(monkeypatch):
    sys.path.insert(0,str(research.REPO/'因子/algobench/tests'))
    from test_sse_order_flow import tables,book
    from algobench.sse_channel_sequence import build_channel_index,EQUITY_CLOCK
    from algobench.sse_phase import PhaseStatus
    pd=research.pd
    monkeypatch.setattr(research,'DAY','2026-06-30')
    monkeypatch.setattr(research,'PHASES',{'600000':PhaseStatus(True)})
    values=[]
    for quantity in (1,100000):
        raw=tables(book()+[(4,'09:30:00',10,'B',100,9.98),
                          (999,'09:35:01',999,'B',quantity,1000.)],[],[])
        source=dict(zip(('order','trade','cancel'),raw))
        monkeypatch.setattr(research,'TABLES',source)
        monkeypatch.setattr(research,'GROUPS',{n:f.groupby('code').indices for n,f in source.items()})
        index=build_channel_index(raw[1],raw[0],raw[2],day='2026-06-30',channel_no=5,clock=EQUITY_CLOCK)
        monkeypatch.setattr(research,'CLOCKS',{5:index})
        value,_=research.public_input('600000')
        values.append(value)
    for name in ('events','lifecycle','event_prestate'):
        pd.testing.assert_frame_equal(getattr(values[0],name),getattr(values[1],name),check_exact=True)


def test_observation_proof_binds_the_full_channel_watermark_and_exact_cutoff(monkeypatch):
    from types import SimpleNamespace
    pd,np=research.pd,research.np
    day='2026-06-30'
    clock=SimpleNamespace(observed=np.asarray([100]),identity={'scope':'full-certified-channel'},
        completeness={'cutoff_exclusive':day+' 09:35:00'},map_sequence=lambda seq:np.asarray([999]))
    monkeypatch.setattr(research,'DAY',day)
    monkeypatch.setattr(research,'MARKET','XSHG')
    monkeypatch.setattr(research,'CLOCKS',{5:clock})
    watermark=pd.Timestamp(day+' 09:34:59.999')
    monkeypatch.setattr(research,'CHANNEL_ENDS',{5:{'last_ts':watermark}})
    monkeypatch.setattr(research,'SOURCE_IDENTITY',{'certified':'source'})
    pre=pd.DataFrame();pre.attrs['source_event_order_proven']=True
    value=SimpleNamespace(events=pd.DataFrame({'seq':[1],'ts':[pd.Timestamp(day+' 09:30:01')]}),event_prestate=pre)
    source=research.observation_source(value,axis='Q',channel=5,diagnostic={'input_handoff':{'input_qualified':True}})
    assert source.last_channel_seq==999 and source.last_observed_ts==watermark
    clock.completeness['cutoff_exclusive']=day+' 09:35:01'
    with pytest.raises(ValueError,match='another cutoff'):
        research.observation_source(value,axis='Q',channel=5,diagnostic={'input_handoff':{'input_qualified':True}})


def test_response_audit_uses_equal_stock_mass_and_checks_signed_supports():
    import hashlib
    import numpy as np
    from verify_sse_research_supports import response_quantiles
    arrays={};records=[]
    for code,values,weights in [('600000',[.01,.9],[1.,99.]),('600001',[.4],[1.])]:
        values=np.asarray(values);weights=np.asarray(weights)
        identity=dict(observations=int(weights.sum()),
            sha256=hashlib.sha256(values.tobytes()+weights.tobytes()).hexdigest())
        records.append(dict(code=code,status='passed',variant_identity={v:dict(identity) for v in ('px','act')}))
        for variant in ('px','act'):
            arrays[code+'__lambda42_'+variant+'__values']=values
            arrays[code+'__lambda42_'+variant+'__weights']=weights
    summary=dict(structural_records=records)
    result=response_quantiles(summary,arrays)
    assert result['px']['lambda42']==result['act']['lambda42']==.4
    assert result['px']['observations']==101
    arrays['600000__lambda42_act__weights']=np.asarray([2.,98.])
    with pytest.raises(ValueError,match='signed inventory'):
        response_quantiles(summary,arrays)
