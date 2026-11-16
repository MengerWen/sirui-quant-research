"""Reduce signed stock-day factor/label data to publishable, daily-equal diagnostics."""
from __future__ import annotations

import _bootstrap
import numpy as np
import pandas as pd

from algobench.formal_raw_bank_evaluation import quantile_groups, mean_uncertainty
from algobench.interday_count_comparison import daily_cross_sectional_ics
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_comparison_metrics import paired_hac


def summarize_daily(frame, days, *, factor, labels, min_names=30):
    """Reduce a joined continuous stock factor; keys remain fixed when x is absent."""
    if (not days or days != sorted(set(days)) or frame.empty
            or tuple(labels) != tuple(dict.fromkeys(labels)) or not labels
            or frame[['date','code']].isna().any().any()
            or frame.duplicated(['date','code']).any()
            or sorted(set(frame.date)) != days):
        raise ContractError('因子诊断股票日或日历身份不同')
    x = frame[factor].to_numpy(dtype=float)
    if np.isinf(x).any():
        raise ContractError('无穷值须在签收前处理')
    meta = pd.DataFrame([dict(formal_column=factor, record_id=factor, short_alias=factor, aggregation='continuous')])
    daily = {label: [] for label in labels}
    for day, part in frame.groupby('date',sort=True,observed=True):
        factors = part[factor].to_numpy(dtype=float)
        finite = np.isfinite(factors)
        health = dict(rows=len(part), valid=int(finite.sum()), zero=int(np.count_nonzero(finite & (factors==0))),
                      constant=bool(finite.any() and np.ptp(factors[finite])==0))
        records = daily_cross_sectional_ics(part, part, meta, min_names=min_names,
                                             label_columns=labels).set_index('label')
        for label in labels:
            y = part[label].to_numpy(dtype=float)
            valid = finite & np.isfinite(y)
            groups = np.full(10, np.nan)
            if int(valid.sum()) >= min_names and not health['constant']:
                ids = quantile_groups(factors[valid],10)
                count = np.bincount(ids,minlength=10)
                totals = np.bincount(ids,weights=y[valid],minlength=10)
                np.divide(totals,count,out=groups,where=count>0)
            ic = records.loc[label]
            daily[label].append(dict(date=day, **health, pairs=int(valid.sum()),
                ic=number(ic.pearson_ic), rank_ic=number(ic.rank_ic),
                groups=[number(v) for v in groups], spread=number(groups[-1]-groups[0])))
    return daily


def number(value):
    return float(value) if np.isfinite(value) else None


def daily_metrics(rows):
    def series(values):
        a = np.array(values,dtype=float)
        finite = a[np.isfinite(a)]
        summary = mean_uncertainty(a, nw_lag=1)
        sd = finite.std(ddof=1) if len(finite)>1 else np.nan
        summary = {k:number(v) for k,v in summary.items()}
        summary.update(icir=number(finite.mean()/sd) if sd>0 else None,
            hac=paired_hac(np.zeros(a.size),a,lags=(5,1,10)))
        return summary
    return dict(observations=len(rows), valid_days=sum(r['valid']>0 for r in rows),
        rows=sum(r['rows'] for r in rows), valid=sum(r['valid'] for r in rows),
        zero=sum(r['zero'] for r in rows), constant_days=sum(r['constant'] for r in rows),
        ic=series([r['ic'] for r in rows]),rank_ic=series([r['rank_ic'] for r in rows]),
        spread=series([r['spread'] for r in rows]),
        groups=[series([r['groups'][i] for r in rows]) for i in range(10)])


def diagnose(frame, days, *, factor, labels, min_names=30):
    """Retain one aggregated row/day and use the same masks for all summaries."""
    daily = summarize_daily(frame, days, factor=factor, labels=labels, min_names=min_names)
    intervals = dict(development=('2024-01-02','2025-09-30'), oof=('2024-07-01','2025-09-30'),
                     test_seen=('2025-10-09','2026-06-30'), test_unseen=('2026-07-01','2026-10-30'),
                     all=(days[0],days[-1]))
    return {label:dict(daily=rows,periods={name:daily_metrics([r for r in rows if start<=r['date']<=end])
                    for name,(start,end) in intervals.items()}) for label,rows in daily.items()}
