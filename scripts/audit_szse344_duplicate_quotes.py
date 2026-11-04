"""有界核对V3重复快照，仅发布重复键与字段冲突摘要。"""
from __future__ import annotations
import argparse
from dataclasses import asdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import time

import _bootstrap
import pandas as pd

import measure_szse344_quotes as shared
import produce_szse344_quotes as production
from algobench.ml.contracts import ContractError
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
            conflicting_fields=conflicts.columns[conflicts.loc[keep].any()].tolist(),
            examples=[dict(source_event_time=str(stamp),rows=int(counts.loc[stamp]),
                unique_projected_rows=int(unique.loc[stamp]),
                conflicting_fields=conflicts.columns[conflicts.loc[stamp]].tolist()) for stamp in examples]))
    return result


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


def verify_expected_receipts(dates,science):
    """固定输出键全集逐项核验；不依赖桶前缀列举。"""
    started=time.monotonic();dev=[d for d in dates if d<='2025-09-30']
    expected=[(prefix,day) for prefix,days in
        [('b01',dev[:1]),('b04',dev[:14]),('b08',dev[:14]),('b14',dev[:14]),('prod',dates)] for day in days]
    def check(key):
        prefix,day=key;path=production.OUTPUT/'receipts'/(prefix+'-'+day+'.json')
        row,digest=production.ObjectPublication.for_path(path).read_json(path,optional=True,with_sha256=True) or (None,None)
        if row is None:return None
        production.verify_receipt(row,science,dates,lambda a:production.ObjectPublication.for_path(a['path']).readback_sha256(a['path']))
        return row,dict(path=str(path),sha256=digest)
    with ThreadPoolExecutor(max_workers=8) as pool:rows=[r for r in pool.map(check,expected) if r is not None]
    selected={}
    for row,receipt in rows:
        old=selected.get(row['date'])
        if old and production.scientific_payload(old['row'])!=production.scientific_payload(row):
            raise ContractError('固定键集合中同日科学输出不同')
        selected.setdefault(row['date'],dict(row=row,receipt=receipt))
    signed_payloads={a['path']:a['bytes'] for row,receipt in rows for a in row['artifacts'].values()}
    return selected,dict(mode='complete_expected_receipt_keys',expected_receipt_keys=len(expected),
        signed_receipts=len(rows),verified_days=len(selected),missing=[d for d in dates if d not in selected],
        signed_payload_bytes=sum(signed_payloads.values()),unsigned_prefix_inventory_verified=False,
        wall_seconds=time.monotonic()-started)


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
    verified,recovery=verify_expected_receipts(context['features']['dates'],benchmark['science_hash'])
    row=dict(schema='szse344-duplicate-quote-audit-v1',date=day,utc=datetime.now(timezone.utc).isoformat(),
        b4_receipt_sha256=receipt_sha,source_identity=context['identity'],telemetry=events,scan=scan,
        duplicate_keys=sum(r['duplicate_keys'] for r in cases),stocks=len({r['code'] for r in cases}),
        conflicting_keys=sum(r['conflicting_keys'] for r in cases),
        identical_keys=sum(r['identical_keys'] for r in cases),cases=cases,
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
