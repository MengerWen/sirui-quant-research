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
