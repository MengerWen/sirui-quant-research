from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))
from review_cancel_phase_prescreen_history import reference_statistics,verify_summary,RAW_KEYS,RAW_METRICS
from evaluate_cancel_phase_prescreen import summarize_history


def test_independent_hac_preserves_missing_positions():
    values=np.array([1.,np.nan,3.,-1.,2.])
    result=reference_statistics(values[None,:,None])
    n=4;center=values[np.isfinite(values)].mean();z=np.nan_to_num(values-center)
    for lag in (1,5,10):
        variance=sum(v*v for v in z)
        for k in range(1,min(lag,len(z)-1)+1):variance+=2*(1-k/(lag+1))*sum(z[j]*z[j-k] for j in range(k,len(z)))
        assert result[f'hac_se_lag_{lag}'][0,0]==pytest.approx(np.sqrt(max(variance,0))/n)


def data():
    rng=np.random.default_rng(91);rows=[]
    for descriptor in ('a','b'):
        for i,date in enumerate(['2024-01-02','2024-01-03','2024-04-01','2024-04-03','2025-01-02','2025-01-03']):
            if descriptor=='b' and i==1:continue
            rows.append(dict(direction='total',descriptor=descriptor,analysis='correlation',target='return',
                stratum='all',stratum_group=-1,peak_group=-1,date=date,
                **{m:float(rng.normal()) if i!=2 else np.nan for m in RAW_METRICS}))
    return pd.DataFrame(rows)


@pytest.mark.parametrize('fault',[None,'mean','hac','duplicate','missing'])
def test_summary_reference_checks_all_metrics_and_calendar_gaps(fault):
    daily=data();summary=summarize_history(daily)
    if fault=='mean':summary.loc[0,'date_equal_mean']+=.01
    elif fault=='hac':summary.loc[0,'hac_se_lag_5']+=.01
    elif fault=='duplicate':summary=pd.concat([summary,summary.iloc[[0]]],ignore_index=True)
    elif fault=='missing':summary=summary.iloc[1:]
    if fault:
        with pytest.raises((ValueError,AssertionError)):verify_summary(daily,summary,RAW_KEYS,RAW_METRICS)
    else:assert verify_summary(daily,summary,RAW_KEYS,RAW_METRICS)['rows']==len(summary)
