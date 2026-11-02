"""Daily IC/IM controls using the pair fixed before each factor day opens."""
from __future__ import annotations
import numpy as np
import pandas as pd
from .anchors.rqdata_futures_contracts import active_contracts
from .factor_candidates_batch1a import history_z

EXPIRY='VAR-FUT-EXPIRYCLOCK-001-01'
OI={s:[f'VAR-FUT-OIMIGRATION-001-{n:02d}' for n in ns] for s,ns in [('IC',(9,10,11)),('IM',(13,14,15))]}
CURVE={s:[f'VAR-FUT-CURVESTATE-001-{n:02d}' for n in ns] for s,ns in [('IC',(7,8,9)),('IM',(10,11,12))]}
COLUMNS=[EXPIRY,*OI['IC'],*OI['IM'],*CURVE['IC'],*CURVE['IM']]


def features(daily, information, days, expiry_calendar):
    if daily.duplicated(['rq_code','date']).any():raise ValueError('duplicate contract-day')
    first=daily.date.min();lookup=daily.set_index(['rq_code','date']);dates=list(days)
    result=pd.DataFrame(np.nan,index=pd.Index(dates,name='date'),columns=COLUMNS)
    selection=[];full=np.asarray(expiry_calendar,dtype=str)
    def value(code,day,column):
        if day is None:return np.nan
        return float(lookup.loc[(code,day),column]) if (code,day) in lookup.index else np.nan
    def migration(near,far,earlier,later):
        a,b,c,d=[value(k,t,'open_interest') for k,t in [(near,earlier),(near,later),(far,earlier),(far,later)]]
        if not all(np.isfinite(x) and x>=0 for x in (a,b,c,d)) or a+c<=0:return np.nan
        return min(max(a-b,0.),max(d-c,0.))/(a+c)
    def curve(near,far,day):
        prices=[value(k,day,'close') for k in (near,far)];volumes=[value(k,day,'volume') for k in (near,far)]
        if not all(np.isfinite(x) and x>0 for x in prices+volumes):return np.nan
        return 10000.*np.log(prices[0]/prices[1])
    for i,day in enumerate(dates):
        if day<first:continue
        clocks=[]
        for symbol in ('IC','IM'):
            live=active_contracts(information,day,symbol)
            if len(live)<2:raise ValueError('missing pre-open pair: '+day+'/'+symbol)
            near,far=live[:2];expiry=information[near]['last_trading_date']
            if expiry not in expiry_calendar or day not in expiry_calendar:raise ValueError('expiry calendar coverage incomplete')
            clocks.append(int(np.searchsorted(full,expiry,side='right')-np.searchsorted(full,day,side='right')))
            selection.append(dict(date=day,symbol=symbol,near=near,far=far,near_expiry=expiry,far_expiry=information[far]['last_trading_date']))
            t1=dates[i-1] if i>=1 else None;t2=dates[i-2] if i>=2 else None;t3=dates[i-3] if i>=3 else None
            current=migration(near,far,t2,t1);previous=migration(near,far,t3,t2)
            oi=[value(k,t,'open_interest') for k,t in [(near,t1),(far,t1),(near,t2),(far,t2)]]
            delta=oi[0]+oi[1]-oi[2]-oi[3] if all(np.isfinite(x) and x>=0 for x in oi) else np.nan
            result.loc[day,OI[symbol]]=[current,delta,current-previous]
            a,b=curve(near,far,t1),curve(near,far,t2)
            result.loc[day,CURVE[symbol][:2]]=[a,a-b]
        if clocks[0]!=clocks[1]:raise ValueError('IC/IM expiry clocks conflict: '+day)
        result.loc[day,EXPIRY]=clocks[0]
    for symbol in ('IC','IM'):result[CURVE[symbol][2]]=history_z(result[CURVE[symbol][0]])
    return result.reset_index(),pd.DataFrame(selection)
