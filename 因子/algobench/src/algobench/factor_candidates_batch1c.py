"""Offline 1c-1 structural controls on a complete exchange calendar."""
from __future__ import annotations
import numpy as np
import pandas as pd
from .factor_candidates_batch1a import industry_relative, positive
from .sse_original_order_rules import half_up_ratio


def vid(family, number):
    return 'VAR-'+family+'-001-'+number


def listing_age(dates, listed, full_calendar):
    days=np.asarray(full_calendar,dtype=str)
    if not len(days) or not isinstance(listed,str) or not listed or listed<days[0] or listed>days[-1]:
        return pd.Series(np.nan,index=dates)
    origin=np.searchsorted(days,listed,side='left')
    positions=np.searchsorted(days,np.asarray(dates,dtype=str),side='right')
    values=(positions-origin).astype(float)
    values[np.asarray(dates,dtype=str)<listed]=np.nan
    return pd.Series(values,index=dates)


def effective_history(frame):
    """Count observed trading days only when the complete listing prefix is known."""
    listed=str(frame.listed_date.dropna().iloc[0])
    active=pd.Index(frame.index)>=listed
    if listed<str(frame.index[0]):return pd.Series(np.nan,index=frame.index)
    volume=frame.volume
    known=volume.notna() & (volume.eq(0) | positive(frame.close).notna())
    missing=(~known & active).cumsum().shift(1,fill_value=0)
    count=(volume.gt(0)&positive(frame.close).notna()&active).cumsum().shift(1,fill_value=0).astype(float)
    return count.where(missing.eq(0)&active)


def limit_category(reference, upper, lower, *, source_present=True, no_limit=None):
    """Classify actual rounded prices; a missing band alone does not prove no limit."""
    if not source_present:return '缺失'
    if no_limit is True:return '无涨跌幅限制'
    if not all(np.isfinite(x) and x>0 for x in (reference,upper,lower)) or upper<=lower:
        return '未知'
    price,hi,lo=(int(round(x*100)) for x in (reference,upper,lower))
    candidates=[p for p in (5,10,20) if half_up_ratio(price,100+p)==hi and half_up_ratio(price,100-p)==lo]
    if len(candidates)==1:return str(candidates[0])+'%'
    return '其他有限制' if not candidates else '未知'


def native_state(values, mapping, present):
    result=values.map(mapping).fillna('未知').where(values.notna(),'缺失')
    return result.where(present,'缺失')


def lagged_float_a_market_cap(frame):
    """T−1 close times T−1 known circulating A shares on the trading-day grid."""
    shares = positive(frame.circulation_a.ffill()).shift(1)
    previous = positive(frame.close).shift(1)
    return positive(previous * shares)


def stock_features(frame, full_calendar):
    """One code; current close/volume and other post-decision outcomes stay unused."""
    f=frame
    present=f.get('instrument_present',f.code.notna()).fillna(False).astype(bool)
    previous=positive(f.close).shift(1)
    reference=positive(f.prev_close).combine_first(previous).where(present)
    scale=np.log(lagged_float_a_market_cap(f))
    total=f.get('total_a',pd.Series(np.nan,index=f.index))
    numerator=f.get('ratio_circulation_a',pd.Series(np.nan,index=f.index))
    # Both fields come from the same signed share_structure row/version.
    ratio=positive(numerator)/positive(total)
    if 'share_present' in f:
        positions=pd.Series(np.arange(len(f)),index=f.index).where(f.share_present).ffill()
        ratio=pd.Series(ratio.to_numpy()[positions.fillna(0).astype(int)],index=f.index).where(positions.notna()).shift(1)
    else:ratio=ratio.shift(1)
    listed=f.listed_date.dropna().iloc[0]
    age=listing_age(f.index,listed,full_calendar)
    stage=pd.Series('未知',index=f.index)
    stage.loc[age.between(1,5)]='第1–5交易日'
    stage.loc[age.between(6,20)]='第6–20交易日'
    stage.loc[age.ge(21)]='第21交易日及以后'
    board=f.get('board_type',pd.Series(pd.NA,index=f.index))
    st=pd.to_numeric(f.is_st,errors='coerce')
    values={vid('FLOAT-SUPPLY','01'):scale,vid('FLOAT-SUPPLY','04'):ratio,
            vid('TICK-DISCRETENESS','01'):100/reference,
            vid('REGIME-LISTINGAGE','01'):age,vid('REGIME-LISTINGAGE','02'):effective_history(f),
            vid('REGIME-LISTINGAGE','04'):stage,
            vid('REGIME-RULESET','02'):native_state(board,{'MainBoard':'主板','GEM':'创业板','KSH':'科创板'},present),
            vid('REGIME-RULESET','03'):native_state(st,{0.:'普通',1.:'ST或风险警示'},present),
            vid('REGIME-RULESET','06'):pd.Series([limit_category(p,u,l,source_present=bool(ok))
                for p,u,l,ok in zip(reference,f.limit_up,f.limit_down,present)],index=f.index)}
    if 'is_delisting' in f:
        values[vid('REGIME-RULESET','04')]=native_state(f.is_delisting,{False:'不在退市整理',True:'退市整理'},present)
    return pd.DataFrame(values,index=f.index)


def cross_features(frame):
    result=frame.copy()
    for family,source,target,logged in [('FLOAT-SUPPLY','01','08',False),('TICK-DISCRETENESS','01','03',True)]:
        values=result[vid(family,source)]
        if logged:values=np.log(positive(values))
        valid=values.notna()&result.industry.notna()
        counts=valid.groupby([result.date,result.industry],observed=True).transform('sum')
        result[vid(family,target)]=industry_relative(result,values).where(counts.ge(6))
    return result
