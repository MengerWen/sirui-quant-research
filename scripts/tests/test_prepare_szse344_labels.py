"""正式标签来源、因果参考与逐值核对的合成边界。"""
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import prepare_szse344_labels as labels


def test_reference_keeps_first_five_trading_days_and_delisting():
    calendar=pd.bdate_range('2024-01-01','2024-01-10').strftime('%Y-%m-%d').tolist()
    codes=['000001','000002','000003']
    l1=pd.DataFrame(dict(date=['2024-01-08']*3,code=codes,listed_date=['2024-01-02','2024-01-01','2000-01-01'],
        de_listed_date=[None,None,'2024-01-08'],limit_up=[11.]*3,limit_down=[9.]*3))
    names=pd.DataFrame(dict(code=codes,name=['甲','乙退',None]))
    halts=pd.DataFrame(dict(code=codes,halted_l1=[False,False,True],different=[False]*3))
    result=labels.reference_frame('2024-01-08',l1,codes,calendar,names,halts)
    assert result.code.tolist()==codes
    assert result.new_listing.tolist()==[True,False,False]
    assert result.delisting.tolist()==[False,True,True]
    assert result.name_available.tolist()==[True,True,False]
    halts.loc[0,'different']=True
    with pytest.raises(labels.ContractError,match='停牌'):labels.reference_frame('2024-01-08',l1,codes,calendar,names,halts)


def test_missing_reference_never_uses_sealed_halt_or_unknown_listing_dates():
    codes=['000001','000002'];day='2024-01-08'
    l1=pd.DataFrame(dict(date=[day],code=codes[:1],listed_date=['2000-01-01'],
        de_listed_date=[None],limit_up=[11.],limit_down=[9.]))
    names=pd.DataFrame(dict(code=codes[:1],name=[None]))
    halts=pd.DataFrame(dict(code=codes,halted_l1=[False,None],halted_sealed=[False,False],different=[False,True]))
    actual=labels.reference_frame(day,l1,codes,[day],names,halts,missing=['000002'])
    assert actual.code.tolist()==['000001'] and not actual.halted.any()
    with pytest.raises(labels.ContractError,match='完整覆盖'):
        labels.reference_frame(day,l1,codes,[day],names,halts)
    halts.loc[0,'different']=True
    with pytest.raises(labels.ContractError,match='停牌'):
        labels.reference_frame(day,l1,codes,[day],names,halts,missing=['000002'])


def test_missing_reference_stays_in_scaled_cross_section_but_out_of_training_and_selection():
    from algobench.ml.szse344_data import build_labels,preprocess_features,day_block
    day='2024-07-01';known=[f'{i:06}' for i in range(1,1001)];codes=known+['001001']
    panel=pd.DataFrame(dict(date=day,code=codes,f=np.arange(1001,dtype=float)))
    scaled=preprocess_features(panel,{'f':'stock'})
    bars=pd.DataFrame([dict(code=c,timestamp=day+' '+clock,volume=100,total_turnover=price*100,
        low=price-.01,high=price+.01,close=price) for c in known
        for clock,price in [('09:36',10.),('09:46',11.),('11:30',12.),('15:00',13.)]])
    ref=pd.DataFrame(dict(code=known,limit_up=20.,limit_down=5.,halted=False,new_listing=False))
    formal=build_labels(bars,ref,known,day=day)
    for frame in formal.values():frame['delisting']=False
    completed=labels.complete_label_universe(formal,codes,day=day)
    assert len(scaled)==1001
    for horizon,frame in completed.items():
        excluded=frame.set_index('code').loc['001001']
        assert excluded.exclusion_reason=='missing_reference' and excluded.missing_reference
        assert not excluded.label_valid and not excluded.selection_eligible
        assert pd.isna(excluded.raw_return) and pd.isna(excluded.halted) and pd.isna(excluded.new_listing)
        block=day_block(scaled,frame,['f'])
        assert list(block.stock_codes)==known and len(block.features)==1000
        np.testing.assert_array_equal(block.features[:,0],scaled.f.iloc[:1000].to_numpy())
        np.testing.assert_array_equal(frame.raw_return.iloc[:1000],formal[horizon].raw_return)
    with pytest.raises(labels.ContractError,match='整日门槛'):
        labels.complete_label_universe({h:f.iloc[:999] for h,f in formal.items()},codes,day=day)


def test_coverage_chooses_one_source_per_code_and_checks_rows(monkeypatch):
    coverage=pd.DataFrame(dict(rq_code=['000001.XSHE','000002.XSHE'],run_id=['new','old'],
        path=['new.parquet','old.parquet'],rows=[1,1]))
    frames={'new.parquet':pd.DataFrame(dict(rq_code=['000001.XSHE','000002.XSHE'],close=[10.,99.])),
        'old.parquet':pd.DataFrame(dict(rq_code=['000001.XSHE','000002.XSHE'],close=[88.,20.]))}
    def source(name):
        return SimpleNamespace(root=Path('new' if name=='full' else 'old'),
            frame=lambda relative:coverage.copy() if relative.startswith('coverage/') else frames[relative],
            record=lambda relative:dict(path=relative))
    monkeypatch.setattr(labels.sources,'source',source)
    actual,origins=labels.minute_day('2024-01-02',['000001','000002'])
    assert dict(zip(actual.rq_code,actual.close))=={'000001.XSHE':10.,'000002.XSHE':20.}
    assert len(origins)==2
    coverage.loc[0,'rows']=2
    with pytest.raises(labels.ContractError,match='行数'):labels.minute_day('2024-01-02',['000001','000002'])


def test_s9_compares_only_both_valid_and_retains_exact_cause():
    formal={h:pd.DataFrame(dict(date=['2024-01-02']*3,code=['000001','000002','000003'],
        raw_return=[.1,np.nan,0.],entry_vwap=[10.,10.,10.],exit_price=[11.,11.,10.])) for h in ('m10','morning','close')}
    atlas=pd.DataFrame(dict(date=['2024-01-02']*3,code=['000001','000002','000003'],price_entry=[10.]*3,
        **{'ret_'+h:[.1,.2,0.] for h in ('10m','lunch','close')},
        **{'price_'+h:[11.,12.,10.] for h in ('10m','lunch','close')}))
    rows,differences=labels.compare_atlas(formal,atlas)
    assert [r['both_valid'] for r in rows]==[2]*3 and not differences
    atlas.loc[0,'ret_10m']=.2;atlas.loc[0,'price_10m']=12.
    rows,differences=labels.compare_atlas(formal,atlas)
    assert rows[0]['different']==1 and differences[0]['cause']=='exit_price'
    assert differences[0]['code']=='000001'


def test_prior_coverage_unknown_count_requires_signed_prior_and_complete_actual_day(monkeypatch):
    coverage=pd.DataFrame(dict(rq_code=['000001.XSHE'],run_id=['prior'],
        path=['old.parquet'],rows=[np.nan],status=['prior']))
    bars=pd.DataFrame(dict(rq_code=['000001.XSHE']*240,close=[10.]*240))
    def source(name):
        return SimpleNamespace(root=Path(name),frame=lambda relative:coverage if relative.startswith('coverage/') else bars,
            record=lambda relative:dict(path=relative,sha256='sealed-prior'))
    monkeypatch.setattr(labels.sources,'source',source)
    actual,origins=labels.minute_day('2024-01-02',['000001'])
    assert len(actual)==240 and origins[0]['actual_selected_rows']==240
    bars.drop(bars.index[-1],inplace=True)
    with pytest.raises(labels.ContractError,match='完整日'):labels.minute_day('2024-01-02',['000001'])
