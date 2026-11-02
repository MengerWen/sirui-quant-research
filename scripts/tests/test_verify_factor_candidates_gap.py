from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
import pytest
from verify_factor_candidates_gap import opening_audit,scalar_checks,scalar_z,missing_and_correlations,causal_inputs,auction_sample
from algobench.factor_candidates_gap import calculate_gaps


def test_opening_audit_lists_every_price_difference_and_separates_missing_daily_inputs():
    f=pd.DataFrame(dict(date=['2026-10-30']*3,code=['000001','000002','000003'],market=['szse']*3,
        open_valid=[True,True,False],snapshot_open=[10.,11.,0.],l1_open=[9.,np.nan,8.],l1_volume=[100.,100.,100.],last_event_time=[pd.Timestamp('2026-10-30 09:34:59')]*3))
    audit=opening_audit(f)
    assert len(audit['opening_mismatches'])==2 and audit['unexplained_mismatches']==1
    assert len(audit['positive_invalid'])==1 and audit['cross_counts'][0]['positive_invalid']==1
    assert audit['opening_mismatches'][1]['l1_open'] is None


def test_literal_gap_oracles_cover_invalid_openings_industry_and_sixty_day_history():
    days=pd.bdate_range('2026-01-01',periods=90).strftime('%Y-%m-%d').tolist();rows=[]
    for i,day in enumerate(days):
        for code,mult in [('000001',1),('600001',2)]:
            valid=not(code=='000001' and i in (3,5))
            rows.append(dict(date=day,code=code,industry='same',l1_open=10*(1+mult*(i+1)/10000),prev_close=10.,open_valid=valid,l1_volume=0. if i==3 else 100.,market='szse' if code=='000001' else 'sse'))
    frame=pd.DataFrame(rows);result,market,_=calculate_gaps(frame,days)
    audit=scalar_checks(result,market,days)
    assert audit['stock_days']==10 and audit['market_days']==10
    assert audit['selection']['suspended'] and audit['selection']['late_open']
    old_market=market.copy();old_market['VAR-MARKET-GAP-001-04']=0.
    missing,correlations=missing_and_correlations(result,market,result,old_market)
    assert len(missing)==8 and len(correlations)==6
    assert scalar_z(1.,[1.]*60)!=scalar_z(1.,[1.]*60)
    with pytest.raises(ValueError,match='between 1 and 16'):calculate_gaps(frame,days,workers=17)


def test_future_perturbation_panel_contains_actual_signed_daily_values(monkeypatch,tmp_path):
    import verify_factor_candidates_gap as verify
    raw=pd.DataFrame(dict(date=['2026-10-30'],code=['000001'],close=[10.],high=[11.],low=[9.],volume=[100.],total_turnover=[1000.],num_trades=[5.]))
    monkeypatch.setattr(verify.base,'load_inputs',lambda args:(raw,['2026-10-30']))
    pool=pd.DataFrame(dict(date=['2026-10-30']*2,code=['000001','000002'],open_valid=[True,False]))
    panel=causal_inputs(pool,tmp_path)
    assert panel.loc[0,['close','high','low','l1_volume','total_turnover','num_trades']].tolist()==[10.,11.,9.,100.,1000.,5.]
    assert pd.isna(panel.loc[1,'l1_volume']) and not panel.loc[1,'open_valid']


def test_auction_only_sample_uses_unchanged_cumulative_volume_before_continuous_trading(monkeypatch,tmp_path):
    import argparse
    import verify_factor_candidates_gap as verify
    monkeypatch.setattr(verify.acquire,'initialize_clocks',lambda root:None)
    def fetch(day,codes,start,end,**kw):
        assert (start,end)==('09:25:00','09:30:00') and codes==['000001']
        return pd.DataFrame(dict(code=codes,snapshot_volume=[100.],snapshot_num_trades=[3.],snapshot_open=[10.])),dict(query_count=1)
    monkeypatch.setattr(verify.acquire,'fetch_window',fetch)
    frame=pd.DataFrame(dict(date=['2026-10-30'],code=['000001'],open_valid=[True],snapshot_volume=[100.],snapshot_num_trades=[8.],snapshot_open=[10.],l1_volume=[100.]))
    key,proof=auction_sample(frame,argparse.Namespace(root=tmp_path,control=tmp_path))
    assert key==('2026-10-30','000001') and proof['whole_day_auction']
