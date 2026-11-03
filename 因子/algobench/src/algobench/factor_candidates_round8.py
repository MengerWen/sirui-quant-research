"""Apply approved round8 controls to signed inputs."""
import pandas as pd
RULESET='VAR-REGIME-RULESET-001-06'
AGE='VAR-REGIME-LISTINGAGE-001-01'
REOPEN=[f'VAR-REGIME-REOPEN-001-{i:02d}' for i in range(1,5)]
def corrected_limit_band(original, age):
    if not original.index.equals(age.index):raise ValueError('price-band and listing-age keys differ')
    result=original.copy()
    if isinstance(result.dtype,pd.CategoricalDtype) and '无涨跌幅限制' not in result.cat.categories:
        raise ValueError('frozen category contract lacks no-limit state')
    result.loc[age.between(1,5)]='无涨跌幅限制'
    return result


def reopen_features(frame, *, origin_complete, lookback=None):
    """Historical episodes; today's whole-day flag only gates eligible output."""
    import numpy as np
    if frame.is_suspended.isna().any():raise ValueError('daily suspension coverage has a gap')
    flags=frame.is_suspended.to_numpy(dtype=bool);n=len(flags);i=np.arange(n)
    previous_true=np.r_[False,flags[:-1]]
    resumed=(~flags)&previous_true
    previous_false=np.maximum.accumulate(np.where(~flags,i,-1))
    before_run=np.r_[-1,previous_false[:-1]]
    length=i-before_run-1
    known_length=(before_run>=0)|bool(origin_complete)
    resume_index=np.maximum.accumulate(np.where(resumed,i,-1))
    exists=resume_index>=0
    duration=np.full(n,np.nan);age=np.full(n,np.nan)
    duration[exists]=np.where(known_length[resume_index[exists]],length[resume_index[exists]],np.nan)
    age[exists]=i[exists]-resume_index[exists]+1
    history=np.cumsum(flags)-flags.astype(int)
    category=np.where(history>0,'有历史停牌','无历史停牌' if origin_complete else '未知')
    stage=np.full(n,'无复牌事件' if origin_complete else '未知',dtype=object)
    stage[exists]='其他复牌阶段';stage[exists&(age<=5)]='复牌第2–5个交易日';stage[exists&(age==1)]='首个复牌交易日'
    if lookback is not None:
        if not isinstance(lookback,int) or lookback<=0:raise ValueError('positive trading-day lookback required')
        known=bool(origin_complete)|(i>=lookback)
        cumulative=np.r_[0,np.cumsum(flags)]
        in_window=cumulative[i]-cumulative[np.maximum(0,i-lookback)]
        recent=exists&(age<=lookback+1)&known
        duration[~recent]=np.nan;age[~recent]=np.nan
        category=np.where(known,np.where(in_window>0,'有','无'),'未知')
        stage[known&~recent]='窗口内无复牌';stage[~known]='未知'
    duration[flags]=np.nan;age[flags]=np.nan;category[flags]='缺失';stage[flags]='缺失'
    return pd.DataFrame(dict(zip(REOPEN,[duration,age,category,stage])),index=frame.index)
