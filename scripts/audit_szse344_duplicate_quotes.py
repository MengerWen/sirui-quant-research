"""有界核对V3重复快照，仅发布重复键与字段冲突摘要。"""
from __future__ import annotations
import argparse
from dataclasses import asdict
from datetime import datetime,timezone
import json
import os
import time

import _bootstrap
import pandas as pd

import measure_szse344_quotes as shared
import produce_szse344_quotes as production
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_quotes import SNAPSHOT_COLUMNS,snapshot_intervals
from snapshot.external_snapshot import external_gateway
from snapshot.query_plan import QueryPlan,iter_raw_day_by_code


def duplicate_summary(frame,*,day,code):
    if frame.empty:return []
    work=frame[list(SNAPSHOT_COLUMNS)].copy()
    work['source_event_time']=pd.to_datetime(work.source_event_time)
    for name in SNAPSHOT_COLUMNS[2:]:work[name]=pd.to_numeric(work[name],errors='raise').astype(float)
    duplicates=work.loc[work.source_event_time.duplicated(keep=False)]
    result=[]
    for stamp,group in duplicates.groupby('source_event_time',sort=True):
        conflicts=[c for c in SNAPSHOT_COLUMNS[2:] if group[c].nunique(dropna=False)>1]
        result.append(dict(date=day,code=code,source_event_time=str(stamp),rows=len(group),
            unique_projected_rows=len(group.drop_duplicates()),conflicting_fields=conflicts))
    return result


def run(day):
    production.configure()
    if os.getuid()!=1007:raise ContractError('仅在wangly核对已授权的失败日期')
    started=time.monotonic();context=shared.load_quote_sources()
    codes,reference,receipt_sha=shared.prepare_quote_day(day,context)
    benchmark,_=production.ObjectPublication.for_path(production.OUTPUT).read_json(
        production.OUTPUT/'benchmark.json',with_sha256=True)
    verified,recovery=production.discover(benchmark['science_hash'],context['features']['dates'])
    events=[];cases=[]
    plan=QueryPlan.for_research(day,codes,tables=('snapshot',),columns_by_table={'snapshot':SNAPSHOT_COLUMNS},
        data_time_intervals_by_table={'snapshot':snapshot_intervals(day)})
    with external_gateway(day,SNAPSHOT_COLUMNS,history=False,date_column='date',physical={}):
        for stock in iter_raw_day_by_code(plan,arrow_threads=1,telemetry_sink=lambda t:events.append(asdict(t))):
            cases.extend(duplicate_summary(stock.snapshot,day=day,code=stock.code))
    row=dict(schema='szse344-duplicate-quote-audit-v1',date=day,utc=datetime.now(timezone.utc).isoformat(),
        b4_receipt_sha256=receipt_sha,source_identity=context['identity'],telemetry=events,
        duplicate_keys=len(cases),stocks=len({r['code'] for r in cases}),
        conflicting_keys=sum(bool(r['conflicting_fields']) for r in cases),
        identical_keys=sum(not r['conflicting_fields'] for r in cases),cases=cases,
        partial_v3=dict(complete=False,verified_dates=sorted(verified),recovery=recovery,
            development_completed=sum(d<='2025-09-30' for d in verified),
            remaining_completed=sum(d>'2025-09-30' for d in verified)),
        raw_snapshot_persisted=False,policy_applied=False,wall_seconds=time.monotonic()-started)
    artifact=production.write_document('duplicate-audit-'+day+'.json',row)
    print(json.dumps(dict(artifact=artifact,**row),ensure_ascii=False),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--day',required=True)
    run(parser.parse_args().day)


if __name__=='__main__':main()
