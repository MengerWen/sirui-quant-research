from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest
from algobench.sse_stage1_metadata import board_history,build_metadata,causal_features,market_feature,strict_xshg_fields


def test_metadata_requires_explicit_XSHG_identity_and_retains_board_history():
    source=pd.DataFrame([dict(date=d,code='688001',exchange='XSHG',board_type='KSH',listed_date='2019-07-22',de_listed_date='')
                         for d in ['2024-01-02','2026-06-30']])
    h=board_history(source)
    m=build_metadata(source,h,{'2024-01':'a'*64,'2026-06':'b'*64},'c'*64)
    assert m.board_type.tolist()==['STAR','STAR'] and m.eligible.all()
    assert h.effective_from.tolist()==['2024-01-02']
    row=m.iloc[0].to_dict()
    assert strict_xshg_fields(row)==('XSHG','STAR','global')
    for field in ['date','exchange','board_type','liquidity_bucket','source_sha256']:
        with pytest.raises(ValueError,match='missing explicit'):
            strict_xshg_fields({k:v for k,v in row.items() if k!=field})


def test_features_exclude_current_day_and_require_ten_valid_prior_days():
    calendar=pd.bdate_range('2026-06-01',periods=22).strftime('%Y-%m-%d').tolist()
    bars=pd.DataFrame(dict(date=calendar,code='600000',num_trades=np.exp(np.arange(22,dtype=float)),volume=np.exp(np.arange(22,dtype=float))*200,prev_close=10.))
    targets=pd.DataFrame(dict(date=[calendar[20]],code=['600000']))
    f=causal_features(bars,targets,calendar).iloc[0]
    assert f.log_trades_20d==pytest.approx(9.5) and f.log_lots_per_trade_20d==pytest.approx(np.log(2))
    bars.loc[20,'num_trades']=1e100
    assert causal_features(bars,targets,calendar).iloc[0].log_trades_20d==pytest.approx(9.5)
    bars.loc[:10,'num_trades']=np.nan
    f=causal_features(bars,targets,calendar).iloc[0]
    assert pd.isna(f.log_trades_20d) and f.log_trades_20d__valid_days==9


def test_market_missing_observation_is_preserved():
    f=market_feature(pd.DataFrame(dict(code=['600000'],num_trades=[100])),pd.DataFrame(dict(code=['600000','688001'])),'2026-06-29')
    assert f['num_trades_available']==1 and pd.isna(f['log_trades_t1'])


def test_XSHE_metadata_defaults_remain_available():
    sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
    from run_open5m_real_data_calibration import _metadata
    result=_metadata(pd.DataFrame([dict(code='300001'),dict(code='000001')]))
    assert (result['300001'].exchange,result['300001'].board,result['300001'].liquidity)==('XSHE','ChiNext','global')
    assert result['000001'].board=='Main'
    with pytest.raises(ValueError,match='missing explicit'):_metadata(pd.DataFrame([dict(code='600000')]))


def test_slim_rq_rejects_wrong_date_and_preserves_missing_values():
    sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
    from fetch_sse_stage1_rq import slim_response
    index=pd.MultiIndex.from_tuples([('2026-06-29','600000.XSHG')],names=['date','order_book_id'])
    raw=pd.DataFrame({'size':[np.nan],'unused':[9.]},index=index)
    f=slim_response(raw,'get_factor_exposure','2026-06-29',['600000'])
    assert list(f)==['rq_date','code','size'] and f['size'].isna().all()
    with pytest.raises(ValueError,match='different from requested'):
        slim_response(raw,'get_factor_exposure','2026-06-30',['600000'])
