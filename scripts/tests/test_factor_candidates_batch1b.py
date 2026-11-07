from pathlib import Path
import sys
import statistics

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import factor_candidates_batch1b as m


def stock(n=80):
    days=pd.bdate_range('2024-01-02',periods=n).strftime('%Y-%m-%d').tolist()
    f=pd.DataFrame(dict(date=days,code='000001',pool=True,is_suspended=False,
                        **{name:np.arange(n)/100 if i%2==0 else np.zeros(n)
                           for i,name in enumerate(m.FACTORS)}))
    return f,days


def test_crossday_five_day_mean_uses_only_prior_dates_and_frozen_warmup():
    f,days=stock();r=m.stock_history(f,days)
    mean=m.vid('EXEC-CROSSDAY-001',1);z=m.vid('EXEC-CROSSDAY-001',5)
    assert r.loc[:4,mean].isna().all()
    assert r.loc[5,mean]==pytest.approx(statistics.mean([0.,.01,.02,.03,.04]))
    assert r.loc[:44,z].isna().all() and np.isfinite(r.loc[45,z])
    changed=f.copy();changed.loc[changed.index>=31,list(m.FACTORS)]=.99
    r2=m.stock_history(changed,days)
    pd.testing.assert_series_equal(r.loc[30,[mean,z]],r2.loc[30,[mean,z]])


def test_missing_suspension_and_zero_interrupt_direction_run():
    f,days=stock(12)
    f[m.FACTORS[0]]=.1
    f.loc[5,'is_suspended']=True
    f.loc[8,m.FACTORS[0]]=0.
    result=m.stock_history(f,days);name=m.vid('EXEC-CROSSDAY-001',2)
    assert result.loc[5,name]==5
    assert pd.isna(result.loc[6,name])
    assert result.loc[7,name]==1
    assert result.loc[9,name]==0
    assert result.loc[10,name]==1


def test_known_missing_previous_day_is_distinct_from_left_censored_streak():
    f,days=stock(8);f[m.FACTORS[0]]=.1;f.loc[2,m.FACTORS[0]]=np.nan
    result=m.stock_history(f,days)
    assert result.loc[0,'streak_structural'] and result.loc[1,'streak_structural']
    assert not result.loc[3,'streak_structural']


def test_withdrawal_history_counts_valid_observations_and_linear_quantiles():
    f,days=stock(35)
    f.loc[range(0,20,2),list(m.FACTORS[2:4])]=np.nan
    r=m.stock_history(f,days)
    assert r.loc[:19,'withdrawal_exceeds'].isna().all()
    assert r.loc[20,'withdrawal_exceeds']==1.
    f2,days2=stock(60);f2[list(m.FACTORS[2:4])]=.2
    r2=m.stock_history(f2,days2)
    assert r2.withdrawal_z.isna().all()


def test_market_zeros_remain_in_breadth_and_concentration_denominators():
    f=pd.DataFrame(dict(date=['2024-01-02']*3,current54=[.2,-.1,0.],current133=[.6,.2,-.2],
                        withdrawal_exceeds=[1.,0.,np.nan],withdrawal_z=[1.,-1.,np.nan]))
    r=m.market_day(f)
    assert r[m.vid('CROWD-COMMONFLOW-001',3)]==0.
    assert r[m.vid('CROWD-SYNC-001',2)]==pytest.approx(3*(.2**2+.1**2)/.3**2)
    assert r[m.vid('CROWD-WITHDRAWAL-001',1)]==.5
    f.current54=0.
    assert pd.isna(m.market_day(f)[m.vid('CROWD-SYNC-001',2)])


def test_industry_mean_excludes_self_and_requires_five_peers_and_outside():
    f=pd.DataFrame(dict(date=['2024-01-02']*12,code=[str(x) for x in range(12)],
                        industry=['A']*6+['B']*6,current54=np.arange(1,13)/100))
    result=m.industry_main(f)
    assert result.iloc[0]==pytest.approx(statistics.mean([.02,.03,.04,.05,.06])-statistics.mean([.07,.08,.09,.10,.11,.12]))
    f.loc[0,'current54']=np.nan
    assert m.industry_main(f).iloc[0]==pytest.approx(result.iloc[0])
    assert pd.isna(m.industry_main(f).iloc[1])
    coverage=m.industry_coverage(f).set_index('industry').loc['A']
    assert coverage.industry_members==6 and coverage.industry_valid_f54==5 and coverage.outside_valid_f54==6
    f.loc[1,'current54']=np.nan
    assert pd.isna(m.industry_main(f).iloc[0])


def test_crossday_industry_uses_an_available_peer_without_new_coverage_gate():
    name=m.vid('EXEC-CROSSDAY-001',1)
    f=pd.DataFrame(dict(date=['2024-01-02']*3,industry=['A','A','B'],**{name:[.2,.5,.9]}))
    result=m.crossday_industry(f)
    assert result.iloc[0]==pytest.approx(-.3)
    assert result.iloc[1]==pytest.approx(.3)
    assert pd.isna(result.iloc[2])


def test_supplement_replaces_only_the_confirmed_definition_and_keeps_seven_templates():
    import hashlib
    import yaml
    repo=Path(__file__).resolve().parents[2]
    raw=(repo/'PLAN/factor_preregister_candidates_batch1_v1.yaml').read_bytes().replace(b'\r\n',b'\n')
    base=yaml.safe_load(raw)
    supplement=yaml.safe_load((repo/'PLAN/factor_preregister_candidates_batch1b_round18_v1.yaml').read_text(encoding='utf-8'))
    assert supplement['replaces_registry_sha256']==hashlib.sha256(raw).hexdigest()
    assert supplement['replaces_registry']=='PLAN/factor_preregister_candidates_batch1_v1.yaml'
    assert len(supplement['records'])==1
    actual=supplement['records'][0];original=next(r for r in base['records'] if r['variant_id']==actual['variant_id'])
    assert {k:v for k,v in actual.items() if k!='definition'}=={k:v for k,v in original.items() if k!='definition'}
    suffix='行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。'
    assert sum(suffix in r['definition'] for r in base['records'])==8
    assert suffix not in actual['definition'] and '（第 18 轮，用户 2026-11-05 确认）' in actual['definition']
    assert original['definition'].endswith(suffix)


def panel():
    pieces=[]
    for k in range(12):
        f,days=stock(80)
        f['code']=f'{600000+k:06}' if k<6 else f'{k-5:06}'
        f['market']='sse' if k<6 else 'szse';f['industry']='A' if k<6 else 'B'
        t=np.arange(len(f),dtype=float)
        for j,name in enumerate(m.FACTORS):f[name]=.3+.1*np.sin(t/(4+j)+k/(2+j))
        pieces.append(f)
    f=pd.concat(pieces,ignore_index=True)
    f.loc[f.code.eq('000001') & f.date.eq(days[12]),'is_suspended']=True
    f.loc[f.code.eq('600001') & f.date.eq(days[20]),m.FACTORS[0]]=np.nan
    return f,days


def test_full_synthetic_pipeline_matches_160_independent_prefixes_and_warmup():
    import run_factor_candidates_batch1b as runner
    import verify_factor_candidates_batch1b as audit
    f,days=panel();records,_=runner.registrations()
    stock_values,market,timing=runner.compute(f,days,workers=1)
    proof=audit.prefix_checks(f,days,records,stock_values,market,m.FACTORS)
    assert len(proof['checks'])==160 and not proof['failed']
    missing=audit.missing_report(stock_values,market,records,days)
    selected=[r for r in missing if r['variant']==m.vid('EXEC-CROSSDAY-001',5)]
    assert len(selected)==2 and all(r['structural_missing']==6*45 for r in selected)
    assert timing['worker_cpu_seconds']>0


def test_real_pipeline_excludes_post_cutoff_and_future_source_values():
    import run_factor_candidates_batch1b as runner
    import verify_factor_candidates_batch1b as audit
    f,days=panel();records,_=runner.registrations();s,mk,_=runner.compute(f,days,workers=1)
    proof=audit.future_checks(f,days,records,s,mk,runner.compute,m.FACTORS,workers=1)
    assert len(proof['checks'])==160 and not proof['failed']


def test_completed_output_recovery_checks_scientific_identity_and_actual_bytes(tmp_path,monkeypatch):
    import run_factor_candidates_batch1b as runner
    from types import SimpleNamespace
    registry={'original_sha256':'base','supplement_sha256':'overlay'}
    identity=dict(registry=registry,transfer_sha256='transfer')
    identity['sha256']=runner.content_hash(identity)
    payload=tmp_path/'output.parquet';payload.write_bytes(b'immutable result')
    marker=dict(complete=True,values={'path':'manifest','sha256':'manifest-sha'},
        acceptance={'path':'acceptance','sha256':'acceptance-sha'},
        scientific_identity_sha256=identity['sha256'],accepted=['VAR-X'])
    documents={'manifest':dict(scientific_identity=identity,files=[dict(path=str(payload),sha256=runner.digest(payload))]),
               'acceptance':dict(scientific_identity=identity,accepted=['VAR-X'],status='verified'),
               'transfer':{}}
    monkeypatch.setattr(runner,'native_json',lambda path,expected=None:(documents[str(path)],'transfer' if str(path)=='transfer' else expected))
    monkeypatch.setattr(runner.ObjectPublication,'for_path',lambda path:SimpleNamespace(
        read_json=lambda *args,**kwargs:marker,readback_sha256=lambda p:runner.digest(p)))
    args=SimpleNamespace(root=tmp_path,transfer='transfer')
    assert runner.reuse_complete(args,registry)['reused_complete']
    with pytest.raises(ValueError,match='scientific identity'):
        runner.reuse_complete(args,dict(original_sha256='changed'))
    payload.write_bytes(b'changed')
    with pytest.raises(ValueError,match='committed output bytes'):
        runner.reuse_complete(args,registry)


def test_values_and_coverage_are_verified_and_equal_recovery_preserves_payloads(tmp_path,monkeypatch):
    import run_factor_candidates_batch1b as runner
    import hashlib
    f,days=panel();records,_=runner.registrations();s,mk,_=runner.compute(f,days,workers=1)
    objects={};uploads=[]
    class Missing(Exception):status=404
    class Publication:
        def object_size(self,path):
            if str(path) not in objects:raise Missing()
            return len(objects[str(path)])
        def readback_sha256(self,path):return hashlib.sha256(objects[str(path)]).hexdigest()
        def upload(self,source,target):
            uploads.append(str(target));objects[str(target)]=Path(source).read_bytes()
    monkeypatch.setattr(runner.ObjectPublication,'for_path',lambda path:Publication())
    result,_=runner.write_values(s,mk,records,tmp_path/'durable',tmp_path/'hot',{'test':'identity'})
    assert len(result['files'])==3 and len(result['coverage_files'])==2
    first=list(uploads)
    runner.write_values(s,mk,records,tmp_path/'durable',tmp_path/'hot',{'test':'identity'})
    assert uploads[len(first):]==[str(tmp_path/'durable/manifest.json')]
    objects[result['coverage_files'][0]['path']]=b'changed'
    with pytest.raises(ValueError,match='existing output differs'):
        runner.write_values(s,mk,records,tmp_path/'durable',tmp_path/'hot',{'test':'identity'})


def test_offline_market_labels_match_the_signed_code_ranges():
    import run_factor_candidates_batch1b as runner
    f=pd.DataFrame(dict(code=['600000','000001','688001','300001'],market=[None]*4))
    assert runner.attach_market(f).market.tolist()==['sse','szse','sse','szse']
    f.loc[1,'market']='sse'
    with pytest.raises(ValueError,match='declared market'):
        runner.attach_market(f)


def test_correlation_kernel_preserves_daily_and_stock_day_denominators(monkeypatch):
    import verify_factor_candidates_batch1b as audit
    stock=pd.DataFrame(dict(date=['a','a','b','b'],code=['1','2','1','2'],
        **{'VAR-new-s':[1.,2.,3.,4.],'VAR-old-s':[4.,3.,2.,np.nan],
           'VAR-new-m':[2.,2.,4.,4.],'VAR-old-m':[10.,10.,20.,20.]}))
    market=pd.DataFrame(dict(date=['a','b'],**{'VAR-new-m':[2.,4.],'VAR-old-m':[10.,20.]}))
    prepared=dict(stock=stock,market=market,new={'VAR-new-s','VAR-new-m'},
        names=sorted(c for c in stock if c.startswith('VAR-')),market_names={'VAR-new-m','VAR-old-m'},
        sources=[],categorical_skipped={'VAR-category':'native nonnumeric column; no numerical encoding'})
    monkeypatch.setattr(audit,'correlation_inputs',lambda *args:prepared)
    result=audit.correlations(None,None,None,None,workers=1)
    pairs={frozenset([r['left'],r['right']]):r for r in result['pairs']}
    r=pairs[frozenset(['VAR-new-s','VAR-old-s'])]
    assert r['n']==3 and r['r']==pytest.approx(-1.) and r['denominator']=='stock_days'
    r=pairs[frozenset(['VAR-new-m','VAR-old-m'])]
    assert r['n']==2 and r['r']==pytest.approx(1.) and r['denominator']=='dates'
    assert len(pairs)==5 and result['market_shared'] and 'VAR-category' in result['categorical_skipped']


def test_signed_4a_comparisons_bind_native_identity_and_all_nine_columns(monkeypatch):
    import copy,json
    import run_factor_candidates_batch1b as runner
    import verify_factor_candidates_batch1b as audit
    report=json.loads((runner.REPO/'research/factor-candidates/reviews/2026-11-06-batch4a-acceptance.json').read_text(encoding='utf-8'))
    monkeypatch.setattr(runner,'native_json',lambda path,expected:(copy.deepcopy(report['acceptance']),expected))
    request=dict(source_bindings=[],copy_files=[]);files={}
    binding=runner.add_accepted_4a_comparisons(request,files)
    assert len(binding['accepted'])==9 and len(files)==1
    mapping,sources=audit.comparison_registry(request,runner.REPO)
    assert {r['variant_id'] for records in mapping.values() for r in records}==set(binding['accepted'])
    assert len(sources)==1 and next(iter(files.values()))['bytes']==63683
    def changed(path,expected):
        value=copy.deepcopy(report['acceptance']);value['accepted']=value['accepted'][:-1];return value,expected
    monkeypatch.setattr(runner,'native_json',changed)
    with pytest.raises(ValueError,match='native accepted 4a identity'):
        runner.add_accepted_4a_comparisons(dict(source_bindings=[],copy_files=[]),{})
