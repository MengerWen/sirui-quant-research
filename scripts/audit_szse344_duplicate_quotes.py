"""有界核对V3重复快照，仅发布重复键与字段冲突摘要。"""
from __future__ import annotations
import argparse
from dataclasses import asdict
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import time

import _bootstrap
import pandas as pd

import measure_szse344_quotes as shared
import produce_szse344_quotes as production
from algobench.ml.contracts import ContractError,logical_hash
from algobench.ml.szse344_quotes import SNAPSHOT_COLUMNS,WINDOWS,snapshot_intervals
from snapshot.external_snapshot import external_gateway
from snapshot.query_plan import QueryPlan,iter_raw_day_by_code


def duplicate_summary(frame,*,day,code):
    if frame.empty:return []
    work=frame[list(SNAPSHOT_COLUMNS)].copy()
    work['source_event_time']=pd.to_datetime(work.source_event_time)
    for name in SNAPSHOT_COLUMNS[2:]:work[name]=pd.to_numeric(work[name],errors='raise').astype(float)
    duplicates=work.loc[work.source_event_time.duplicated(keep=False)]
    if duplicates.empty:return []
    grouped=duplicates.groupby('source_event_time',sort=True)
    counts=grouped.size()
    unique=duplicates.drop_duplicates().groupby('source_event_time').size().reindex(counts.index)
    conflicts=grouped[list(SNAPSHOT_COLUMNS[2:])].nunique(dropna=False).gt(1)
    return summarize_key_statistics(counts,unique,conflicts,day=day,code=code)


def summarize_key_statistics(counts,unique,conflicts,*,day,code):
    result=[]
    for window,(start,end) in WINDOWS.items():
        left=pd.Timestamp(day+' '+start)-pd.Timedelta(seconds=3);right=pd.Timestamp(day+' '+end)
        keep=(counts.index>=left)&(counts.index<right);selected=counts.loc[keep]
        if selected.empty:continue
        different=unique.loc[keep].gt(1)
        examples=sorted(set(selected.index[:2])|set(selected.index[different][:2]))
        result.append(dict(date=day,code=code,window=window,first_duplicate_time=str(selected.index[0]),
            last_duplicate_time=str(selected.index[-1]),duplicate_keys=len(selected),
            duplicate_rows=int(selected.sum()),maximum_rows_per_key=int(selected.max()),
            identical_keys=int((~different).sum()),conflicting_keys=int(different.sum()),
            rows_per_key_distribution={str(k):int(v) for k,v in selected.value_counts().sort_index().items()},
            conflicting_fields=conflicts.columns[conflicts.loc[keep].any()].tolist(),
            examples=[dict(source_event_time=str(stamp),rows=int(counts.loc[stamp]),
                unique_projected_rows=int(unique.loc[stamp]),
                conflicting_fields=conflicts.columns[conflicts.loc[stamp]].tolist()) for stamp in examples]))
    return result


def stock_code_distribution(cases,pool):
    codes=sorted({r['code'] for r in cases});ordered=sorted(pool);positions={c:i for i,c in enumerate(ordered)}
    if not set(codes)<=set(ordered):raise ContractError('重复股票不在签收股票池')
    def runs(values):
        result=[];current=[];last=None
        for code,value in zip(codes,values):
            if current and value!=last+1:
                result.append(dict(first=current[0],last=current[-1],stocks=len(current)));current=[]
            current.append(code);last=value
        if current:result.append(dict(first=current[0],last=current[-1],stocks=len(current)))
        return result
    integer=runs([int(c) for c in codes]);pool_runs=runs([positions[c] for c in codes])
    return dict(codes=codes,prefix_counts={p:sum(c.startswith(p) for c in codes) for p in sorted({c[:3] for c in codes})},
        integer_code_runs=integer,stock_pool_order_runs=pool_runs,
        largest_pool_order_run_stocks=max((r['stocks'] for r in pool_runs),default=0),
        largest_pool_order_run_fraction=max((r['stocks'] for r in pool_runs),default=0)/len(codes) if codes else 0.)


def summarize_saved_cases(cases,*,day):
    if not cases:return []
    if 'duplicate_keys' in cases[0]:return cases
    frame=pd.DataFrame(cases).sort_values(['code','source_event_time'],kind='stable')
    if not frame.date.eq(day).all() or frame.duplicated(['code','source_event_time']).any():
        raise ContractError('保存的重复键摘要日期或唯一性不同')
    frame['source_event_time']=pd.to_datetime(frame.source_event_time)
    result=[]
    for code,group in frame.groupby('code',sort=True):
        index=pd.DatetimeIndex(group.source_event_time)
        counts=pd.Series(group.rows.to_numpy(int),index=index)
        unique=pd.Series(group.unique_projected_rows.to_numpy(int),index=index)
        conflicts=pd.DataFrame({c:group.conflicting_fields.map(lambda fields:c in fields).to_numpy(bool)
                               for c in SNAPSHOT_COLUMNS[2:]},index=index)
        result.extend(summarize_key_statistics(counts,unique,conflicts,day=day,code=code))
    return result


def verify_expected_receipts(dates,science,*,accepted_science_hashes=()):
    """固定输出键全集逐项核验；不依赖桶前缀列举。"""
    return production.discover(science,dates,accepted_science_hashes=accepted_science_hashes)


def run(day,scan_source=None,scan_sha=None):
    production.configure()
    if os.getuid()!=1007:raise ContractError('仅在wangly核对已授权的失败日期')
    started=time.monotonic();context=shared.load_quote_sources()
    codes,reference,receipt_sha=shared.prepare_quote_day(day,context)
    benchmark,_=production.ObjectPublication.for_path(production.OUTPUT).read_json(
        production.OUTPUT/'benchmark.json',with_sha256=True)
    events=[];cases=[];scan_input=None
    if scan_source is not None:
        scan_source=Path(scan_source)
        if not scan_source.is_relative_to(production.OUTPUT) or not scan_sha:
            raise ContractError('重复键来源必须是任务规范根内有SHA的签收记录')
        saved,digest=production.ObjectPublication.for_path(scan_source).read_json(scan_source,with_sha256=True)
        if (digest!=scan_sha or saved['date']!=day or saved['source_identity']!=context['identity']
                or saved['b4_receipt_sha256']!=receipt_sha or saved['policy_applied']):
            raise ContractError('重复键来源身份不同')
        cases=summarize_saved_cases(saved['cases'],day=day);events=saved['telemetry']
        scan_input=dict(path=str(scan_source),sha256=digest)
        del saved
    else:
        with external_gateway(day,SNAPSHOT_COLUMNS,history=False,date_column='date',physical={}):
            plan=QueryPlan.for_research(day,codes,tables=('snapshot',),columns_by_table={'snapshot':SNAPSHOT_COLUMNS},
                data_time_intervals_by_table={'snapshot':snapshot_intervals(day)})
            for stock in iter_raw_day_by_code(plan,arrow_threads=1,telemetry_sink=lambda t:events.append(asdict(t))):
                cases.extend(duplicate_summary(stock.snapshot,day=day,code=stock.code))
    scan=production.write_document('duplicate-window-scan-'+day+'.json',dict(date=day,cases=cases,
        telemetry=events,source_identity=context['identity'],b4_receipt_sha256=receipt_sha,
        raw_snapshot_persisted=False,policy_applied=False,scan_input=scan_input))
    verified,recovery=verify_expected_receipts(context['features']['dates'],benchmark['science_hash'],
        accepted_science_hashes=(logical_hash(production.quote_science(context)),))
    row=dict(schema='szse344-duplicate-quote-audit-v1',date=day,utc=datetime.now(timezone.utc).isoformat(),
        b4_receipt_sha256=receipt_sha,source_identity=context['identity'],telemetry=events,scan=scan,
        duplicate_keys=sum(r['duplicate_keys'] for r in cases),stocks=len({r['code'] for r in cases}),
        conflicting_keys=sum(r['conflicting_keys'] for r in cases),
        identical_keys=sum(r['identical_keys'] for r in cases),cases=cases,
        rows_per_key_distribution={key:sum(r['rows_per_key_distribution'].get(key,0) for r in cases)
            for key in sorted({key for r in cases for key in r['rows_per_key_distribution']},key=int)},
        stock_code_distribution=stock_code_distribution(cases,codes),
        partial_v3=dict(complete=False,verified_dates=sorted(verified),recovery=recovery,
            development_completed=sum(d<='2025-09-30' for d in verified),
            remaining_completed=sum(d>'2025-09-30' for d in verified)),
        raw_snapshot_persisted=False,policy_applied=False,wall_seconds=time.monotonic()-started)
    artifact=production.write_document('duplicate-window-audit-'+day+'.json',row)
    print(json.dumps(dict(artifact=artifact,duplicate_keys=row['duplicate_keys'],stocks=row['stocks'],
        conflicting_keys=row['conflicting_keys'],partial_v3_days=len(verified)),ensure_ascii=False),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--day',required=True)
    parser.add_argument('--scan-source',type=Path);parser.add_argument('--scan-sha')
    args=parser.parse_args();run(args.day,args.scan_source,args.scan_sha)


if __name__=='__main__':main()
