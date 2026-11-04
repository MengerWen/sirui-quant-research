import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import factor_candidates_batch3b as production
from factor_candidates_batch3b_events import event_panel
from verify_factor_candidates_batch3b import Oracle
from check_factor_candidates_batch3b import ETF_CODES
from verify_factor_candidates_batch1c import equal


def synthetic_case():
    days=pd.bdate_range('2024-01-01',periods=75).strftime('%Y-%m-%d').tolist()
    codes=[str(600000+i) for i in range(12)]
    pool=pd.DataFrame([(d,c,'sse','I') for d in days for c in codes],columns=['date','code','market','industry'])
    raw=pool.assign(total_turnover=100.,volume=1.)
    weights=pd.DataFrame([dict(etf=e,date='2023-06-30',code='600000',weight=1.) for e in ETF_CODES])
    flow=pd.DataFrame([dict(date=d,etf=e,net_flow=float(i)) for i,d in enumerate(days) for e in ETF_CODES if e!='159915'])
    stock=pd.DataFrame([dict(date=d,code=c,ret=.005) for d in days for c in codes])
    minutes=pd.DataFrame([dict(date=d,code=e,ret=.01+i*.00001,early_amount=100.) for i,d in enumerate(days) for e in ETF_CODES])
    events=pd.DataFrame([dict(code=c,period='2023:FY',event_type='annual',info_date=days[1],
                              create_tm=pd.Timestamp(days[1]+' 08:00')) for c in codes])
    metadata=dict(days=days,public_calendar=days,company_counts={d:len(codes) for d in days})
    return raw,days,pool,flow,stock,weights,minutes,events,metadata


def test_independent_oracles_match_causal_panels_across_all_nine_forms():
    raw,days,pool,flow,stock,weights,minutes,events,metadata=synthetic_case()
    pressure=production.pressure_panel(flow,weights,raw,days,pool,[e for e in ETF_CODES if e!='159915'])
    lead,_,_=production.lead_panel(stock,minutes,weights,days,pool,list(ETF_CODES))
    age,market,_=event_panel(events,days,pool,days,metadata['company_counts'])
    actual=pressure.merge(lead.drop(columns='market'),on=['date','code']).merge(age.drop(columns='market'),on=['date','code'])
    oracle=Oracle(raw,days,pool,flow,stock,weights,minutes,events,metadata)
    assert np.isnan(oracle.pressure('600000','2023-12-29'))
    for d in (days[0],days[40],days[60],days[-1]):
        for c in ('600000','600001'):
            row=actual.loc[actual.date.eq(d)&actual.code.eq(c)].iloc[0]
            for name in [x for x in actual if x.startswith('VAR-')]:
                assert equal(row[name],oracle.value(name,d,c)),(name,d,c,row[name],oracle.value(name,d,c))
        row=market.loc[market.date.eq(d)].iloc[0]
        for name in [x for x in market if x.startswith('VAR-')]:
            assert equal(row[name],oracle.value(name,d)),(name,d,row[name],oracle.value(name,d))


def test_independent_event_oracle_matches_classification_and_partial_identity_uncertainty():
    from factor_candidates_batch3b_events import financial_events,event_day
    raw,days,pool,flow,stock,weights,minutes,_,metadata=synthetic_case()
    f=pd.DataFrame(dict(order_book_id=['600000.XSHG','600000.XSHG','600001.XSHG','600001.XSHG','600002.XSHG'],
        title=['2023年度报告']*4+['年度报告'],category=[5]*5,
        info_type=['定期报告',None,None,'定期报告','定期报告'],
        info_date=[days[1],days[2],days[1],days[2],days[1]],
        create_tm=pd.to_datetime([days[1]+' 08:00',days[2]+' 08:00',days[1]+' 08:00',days[2]+' 08:00',days[1]+' 08:00'])))
    e,_=financial_events(f);oracle=Oracle(raw,days,pool,flow,stock,weights,minutes,e,metadata)
    codes=['600000','600001','600002']
    for i in [2,3,10]:
        age,congestion,_=event_day(e,days[i],codes,days[i-1],12,days)
        assert all(equal(age[c],oracle.age(c,days[i])) for c in codes)
        assert equal(congestion,oracle.congestion(days[i]))
