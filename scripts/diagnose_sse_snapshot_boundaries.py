"""Zero-query attribution of cumulative snapshot differences at time boundaries."""
from __future__ import annotations
import json
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import RUN, load_raw, write


def boundary_diagnostic(row, trade):
    result={k:row.get(k) for k in ['date','code','exact_match','snapshot_time']}
    totals=row.get('snapshot_totals',{})
    if not {'trades','volume'}.issubset(totals) or not row.get('snapshot_time'):
        return dict(result,classification='snapshot_totals_unavailable')
    cut=pd.Timestamp(row['snapshot_time'])
    ordered=trade.sort_values('seq',kind='stable').reset_index(drop=True)
    times=pd.to_datetime(ordered.data_time,format='ISO8601')
    at=ordered.loc[times.eq(cut)]
    inclusive=ordered.loc[times.le(cut)]
    n=int(totals['trades'])
    prefix=ordered.iloc[:n]
    available=0 <= n <= len(ordered)
    prefix_match=available and int(prefix.qty.sum())==totals['volume']
    inclusive_match=len(inclusive)==n and int(inclusive.qty.sum())==totals['volume']
    prefix_max=times.iloc[:n].max() if n and available else None
    next_time=times.iloc[n] if 0 <= n < len(times) else None
    classification='strict_time_match' if row['exact_match'] is True else 'equal_timestamp' if inclusive_match else (
        'subsecond_snapshot_boundary' if prefix_match and prefix_max is not None and cut <= prefix_max < cut+pd.Timedelta(seconds=1)
        else 'unresolved_cumulative_difference')
    return dict(result,classification=classification,snapshot_whole_second=cut.microsecond==0,
                equal_time_trades=len(at),equal_time_volume=int(at.qty.sum()),
                inclusive_exact_match=bool(inclusive_match),sequence_prefix_exact_match=bool(prefix_match),
                sequence_prefix_count_available=available,
                prefix_max_trade_time=str(prefix_max) if prefix_max is not None else None,
                next_trade_time=str(next_time) if next_time is not None else None)


def main():
    out=RUN/'integrity'
    source=json.loads((out/'stock-comparison.json').read_text())
    results=[]
    for day in source['dates']:
        t=load_raw(out/f'contrast-raw-{day}','trade',columns=['code','seq','qty','data_time'])
        groups={str(code):f for code,f in t.groupby('code',sort=False)}
        for row in source['stock_days']:
            if row['date']==day:
                results.append(boundary_diagnostic(row,groups.get(row['code'],t.iloc[:0])))
    counts={k:sum(r['classification']==k for r in results) for k in sorted({r['classification'] for r in results})}
    value=dict(stock_days=results,classification_counts=counts,new_queries=0,
               gate_basis='exact_match remains the strict timestamp comparison; boundary attribution does not change the gate')
    write(out/'snapshot-boundaries.json',value)
    print(json.dumps(dict(classification_counts=counts,new_queries=0)),flush=True)


if __name__=='__main__':main()
