"""Summarize observed distances, compare channels, and extrapolate measured cost."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import time
import numpy as np
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import RUN, TABLES, universe, cfg, sha, write, Budget
from algobench.formal_reference import _read_l1_dataset,_latest_dataset_records,_record_overlaps
from algobench.sse_channel_effect import channel_regression,adopt_kappa
from sse_stage1_observations import OBSERVATION


def describe(frame,columns):
    result={}
    for name in columns:
        values=pd.to_numeric(frame.get(name+'__median',pd.Series(np.nan,index=frame.index)),errors='coerce')
        finite=values[np.isfinite(values)]
        counts={k:int(frame.get(name+'__'+k+'_count',pd.Series(0,index=frame.index)).fillna(0).sum()) for k in ['positive','zero','missing']}
        total=sum(counts.values())
        result[name]=dict(stock_days=len(frame),median_present=len(finite),median_missing=len(frame)-len(finite),
            quantiles={str(q):float(finite.quantile(q)) for q in [0,.1,.25,.5,.75,.9,1]} if len(finite) else {},
            candidate_counts=counts,candidate_proportions={k:v/total if total else None for k,v in counts.items()})
    return result


def szse_activity(panel):
    feature=json.loads((RUN/'features/feature-manifest.json').read_text())
    calendar=pd.to_datetime(pd.read_parquet(feature['source_calendar']['path']).date).dt.strftime('%Y-%m-%d').tolist()
    position=calendar.index('2026-06-30');prior=calendar[position-20:position]
    try:
        bars=_read_l1_dataset(cfg(),'daily_price',required_columns=['code','date','num_trades'],start_date=prior[0],end_date=prior[-1])
        bars['date']=pd.to_datetime(bars.date).dt.strftime('%Y-%m-%d');bars=bars.loc[bars.date.isin(prior)].copy()
        if bars.duplicated(['date','code']).any():raise ValueError('duplicate cached XSHE L1')
        bars['log_num_trades']=np.log(pd.to_numeric(bars.num_trades,errors='coerce').where(bars.num_trades>0))
        g=bars.groupby('code').log_num_trades.agg(['mean','count']);g['mean']=g['mean'].where(g['count']>=10)
        result=panel.merge(g['mean'].rename('log_trades_20d'),left_on='code',right_index=True,how='left',validate='one_to_one')
        sources=[r for r in _latest_dataset_records(cfg(),'daily_price') if _record_overlaps(r,start_date=prior[0],end_date=prior[-1])]
        return result,dict(status='cached',dates=prior,sources=sources,new_queries=0)
    except (FileNotFoundError,ValueError,KeyError) as exc:
        return panel.assign(log_trades_20d=np.nan),dict(status='same-window fallback',cause=type(exc).__name__,new_queries=0)


def guard(tag):
    path=Path((RUN/(tag+'.guard.path')).read_text().strip())
    g=json.loads(path.read_text())
    return dict(path=str(path),sha256=sha(path),exit_code=g.get('exit_code'),resource_usage=g.get('resource_usage'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--observations-only',action='store_true')
    args=parser.parse_args()
    start=time.perf_counter();out=RUN/'analysis';out.mkdir(parents=True,exist_ok=True)
    panels={n:pd.read_parquet(RUN/(n+'-observations/panel.parquet')) for n in ['level3','level4','XSHE-R10']}
    for n,f in panels.items():
        for name in OBSERVATION.scale_names:
            for kind in ['positive_count','zero_count','missing_count']:f[name+'__'+kind]=f.get(name+'__'+kind,pd.Series(0,index=f.index)).fillna(0)
    sse=panels['level4'].merge(pd.read_parquet(RUN/'features/stock_metadata.parquet')[['date','code','board_type']],on=['date','code'],how='left',validate='one_to_one')
    sse=sse.merge(pd.read_parquet(RUN/'features/l1_features.parquet')[['date','code','log_trades_20d']],on=['date','code'],how='left',validate='one_to_one')
    combined=pd.concat([panels['level3'].loc[panels['level3'].date.eq('2024-01-02')],panels['level4']],ignore_index=True)
    meta=pd.read_parquet(RUN/'features/stock_metadata.parquet').drop(columns=['exchange'])
    combined=combined.merge(meta,on=['date','code'],how='left',validate='one_to_one')
    combined=combined.merge(pd.read_parquet(RUN/'features/preopen-panel.parquet'),on=['date','code'],how='left',validate='one_to_one')
    combined.to_parquet(out/'precheck-panel.parquet',index=False)
    no_messages=combined.loc[combined.status.eq('no_messages'),['date','code','is_suspended','missing_reason']]
    write(out/'stock-day-qualification.json',dict(no_messages=no_messages.to_dict('records'),
        no_messages_suspended=int(no_messages.is_suspended.eq(True).sum()),
        status_counts={n:f.status.value_counts().to_dict() for n,f in panels.items()}))
    szse=panels['XSHE-R10'].merge(universe('2026-06-30','XSHE')[['date','code','board_type']],on=['date','code'],how='left',validate='one_to_one')
    szse['board_type']=szse.board_type.replace({'MainBoard':'Main','GEM':'ChiNext'})
    szse,l1_evidence=szse_activity(szse)
    kappa={r['channel_no']:r['same_day_kappa'] for r in json.loads((RUN/'integrity/2026-06-30-equity.json').read_text())}
    sse['theta_events_kappa__median']=sse.theta_events__median*sse.channel_no.map(kappa)
    regressions={}
    for name,f,column in [('XSHG',sse,'theta_events__median'),('XSHE',szse,'theta_events__median'),('XSHG_same_day_kappa',sse,'theta_events_kappa__median')]:
        try:regressions[name]=dict(status='identified',**channel_regression(f,column))
        except ValueError as exc:regressions[name]=dict(status='unavailable',reason=str(exc))
    spread=lambda n:regressions[n].get('spread',np.nan)
    adopted=adopt_kappa(spread('XSHG'),spread('XSHE'),spread('XSHG_same_day_kappa'))
    write(out/'channel-effect.json',dict(regressions=regressions,kappa_adopted=adopted,same_day_kappa=kappa,
        rule='SSE spread >0.10 and >2*XSHE spread; descriptive same-day kappa spread <= XSHE spread',
        production_history='available observations among the exact preceding 20 trading days; excludes current date',
        applied_distance='kappa * max(abs(delta_seq)-1,0)',szse_l1=l1_evidence))
    descriptions={n:describe(f,[*OBSERVATION.scale_names,*(['theta_events_native','theta_events_v2'] if n!='XSHE-R10' else [])]) for n,f in panels.items()}
    descriptions['level3_by_date']={day:describe(f,[*OBSERVATION.scale_names,'theta_events_native','theta_events_v2'])
        for day,f in panels['level3'].groupby('date',sort=True)}
    write(out/'six-distance-comparison.json',descriptions)
    write(out/'precheck-panel.identity.json',dict(path=str(out/'precheck-panel.parquet'),sha256=sha(out/'precheck-panel.parquet'),
        stock_days=len(combined),dates=sorted(combined.date.unique()),kernel_parameters_estimated=False,
        grouping_performed=False,clock='sse-reconstructed-seq-equity-v1',convention='sse-visible-v1',
        missing=combined.isna().sum().to_dict()))
    if args.observations_only:
        print(json.dumps(dict(kappa_adopted=adopted,spreads={n:spread(n) for n in regressions},
            seconds=time.perf_counter()-start,budget=Budget().value)),flush=True)
        return
    levels={}
    for level in range(1,5):
        tag=f'level{level}-reconstruction';m=json.loads((RUN/tag/'manifest.json').read_text());f=pd.read_parquet(RUN/tag/'panel.parquet')
        logical=float(f.logical_orders.fillna(0).sum());sums=m['sums']
        levels[str(level)]=dict(m,guard=guard(tag),logical_orders=int(logical),
            execution_born=int(f.execution_born.fillna(0).sum()),execution_born_proportion=float(f.execution_born.fillna(0).sum()/logical) if logical else None,
            quantity_lower_bound=int(f.quantity_lower_bound.fillna(0).sum()),quantity_lower_bound_proportion=float(f.quantity_lower_bound.fillna(0).sum()/logical) if logical else None,
            book_checks_passed=int(f.get('book_equal',pd.Series(False,index=f.index)).eq(True).sum()),
            unknown_reasons=f.get('reason',pd.Series('unrecorded',index=f.index)).loc[f.status.eq('unknown')].fillna('unrecorded').value_counts().to_dict(),
            source_rows_per_stock_day=sums['source_rows']/len(f),input_dataframe_bytes_per_stock_day=sums['input_dataframe_bytes']/len(f))
    fetch=json.loads((RUN/'level4-raw/receipt.json').read_text())
    queries=[json.loads(line) for line in (RUN/'queries.jsonl').read_text().splitlines()]
    q4=[r for r in queries if r.get('stage')=='level4-full-flow']
    metrics={k:sum(r.get(k,0) for r in q4) for k in ['query_count','bytes_read','read_rows','retained_rows','call_seconds','sql_lock_wait_seconds',
        'sql_first_byte_seconds','transfer_after_first_byte_seconds','parse_seconds','grouping_seconds','drain_seconds']}
    metrics['wall_seconds']=fetch['seconds'];metrics['concurrency']=fetch['concurrency']
    # Full-market cold-read estimate uses the newly collected stocks' observed
    # wire bytes per retained row, scaled to all market rows. It does not assign
    # the integrity scan's sparse-range overfetch to ordinary full-market days.
    full_rows=levels['4']['sums']['source_rows'];wire_per_row=metrics['bytes_read']/metrics['retained_rows']
    ratio=full_rows/metrics['retained_rows'];cold_bytes=full_rows*wire_per_row;cold_fetch=fetch['seconds']*ratio
    files={item['path']:item for t in TABLES for item in json.loads((RUN/f'level4-raw/{t}-complete.json').read_text())['files']}
    parquet_bytes=sum(item['bytes'] for item in files.values())
    observation=json.loads((RUN/'level4-observations/manifest.json').read_text())
    index_benchmark=json.loads((RUN/'index-benchmark/manifest.json').read_text())
    index_seconds=index_benchmark['build_seconds']+index_benchmark['save_seconds']
    extrapolations=[dict(days=n,stock_days=n*levels['4']['stock_days'],rows=n*full_rows,wire_bytes=n*cold_bytes,
        parquet_bytes=n*parquet_bytes,fetch_seconds=n*cold_fetch,reconstruction_seconds=n*levels['4']['seconds'],
        observation_pass_seconds=n*observation['seconds'],channel_index_build_and_save_seconds=n*index_seconds,
        sql_count_estimate=n*metrics['query_count']*ratio,
        serial_stage_seconds=n*(cold_fetch+index_seconds+observation['seconds'])) for n in [200,601]]
    write(out/'timing-extrapolation.json',dict(levels=levels,level4_query_metrics=metrics,level4_fetch=fetch,
        observation_manifests={n:json.loads((RUN/(n+'-observations/manifest.json')).read_text()) for n in panels},
        observation_guards={n:guard(n+'-observations') for n in panels},
        index_benchmark=index_benchmark,index_benchmark_guard=guard('index-benchmark'),
        measured_parquet_bytes=parquet_bytes,full_day_cold_wire_bytes_estimate=cold_bytes,
        full_day_cold_fetch_seconds_estimate=cold_fetch,extrapolations=extrapolations,
        method='linear replication of observed 2026-06-30 load, members, page/checkpoint cost and compression; no historical load stationarity claim',
        recommendation='quarter-balanced 42 stocks x 10 first trading dates (420 stock-days) for next kernel calibration pilot, then independent 200-day development sample after throughput and data qualification review',
        budget=Budget().value,rq_logical_api_calls=json.loads((RUN/'features/rq-manifest.json').read_text())['logical_api_calls']))
    print(json.dumps(dict(kappa_adopted=adopted,spreads={n:spread(n) for n in regressions},seconds=time.perf_counter()-start,budget=Budget().value)),flush=True)


if __name__=='__main__':main()
