"""Budgeted official-history snapshot coverage and required native contexts."""
from __future__ import annotations
from dataclasses import asdict
import argparse
import json
import os
from pathlib import Path
import time
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import bounded_snapshot_sql, sha, write, universe
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,SNAPSHOT_DATES,ResearchBudget,collect_day,save_payload
from snapshot.io import TABLE_COLUMNS
from snapshot.bounded_page_io import PageBudgetExceeded

COLUMNS=('nescsecurityid','mdtime','numtrades','totalvolumetrade',
         'buypricequeue','buyorderqtyqueue','sellpricequeue','sellorderqtyqueue')
WORK=Path('/tmp/wenjie-sse-original-v2-20261013/snapshots')


def snapshot_sql(day,lower,upper):
    pd.Timestamp(day)
    if len(day)!=10 or not day[4]==day[7]=='-':raise ValueError('invalid snapshot day')
    if not 600000<=int(lower)<=int(upper)<=689999:raise ValueError('invalid stock range')
    columns=','.join('`'+c+'`' for c in COLUMNS)
    return (f'SELECT {columns} FROM l2.official_snapshot_history_raw '
            f"WHERE trade_date = '{day}' AND nescsecurityid >= '{int(lower):06}.SH' "
            f"AND nescsecurityid <= '{int(upper):06}.SH' AND mdtime >= 93000000 AND mdtime < 93500000")


def collect_snapshots(dates=SNAPSHOT_DATES,root=ROOT,work=WORK):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('snapshot research requires wenjie')
    root,work=Path(root),Path(work);work.mkdir(parents=True,exist_ok=True)
    budget=ResearchBudget(root);budget.install('sse-original-v2-snapshot-context')
    catalog_path=root/'inputs.json';catalog=json.loads(catalog_path.read_text())
    coverage_path=root/'snapshot-coverage.json'
    coverage=json.loads(coverage_path.read_text()) if coverage_path.exists() else dict(source='l2.official_snapshot_history_raw',days=[])
    for day in dates:
        if any(e['date']==day for e in coverage['days']):continue
        started=active_monotonic();pages=[]
        target=root/'snapshots'/day;target.mkdir(parents=True,exist_ok=True)
        def page(lo,hi):
            receipt=target/f'{lo:06}-{hi:06}.json'
            if receipt.exists():
                item=json.loads(receipt.read_text())
                if sha(item['path'])!=item['sha256']:raise ValueError('snapshot page checksum differs')
                return [item]
            try:frame=bounded_snapshot_sql(snapshot_sql(day,lo,hi),COLUMNS,budget,stage='sse-original-v2-official-snapshots',day=day)
            except PageBudgetExceeded:
                if lo==hi:raise
                mid=(lo+hi)//2;return page(lo,mid)+page(mid+1,hi)
            local=work/f'{day}-{lo:06}-{hi:06}.parquet'
            frame.to_parquet(local,index=False,compression='zstd')
            item=dict(save_payload(local,target/local.name,root),rows=len(frame),code_range=[lo,hi],columns=COLUMNS)
            write(receipt,item);local.unlink()
            return [item]
        for left,right in ((600000,605999),(688000,689999)):
            for lo in range(left,right+1,256):pages.extend(page(lo,min(lo+255,right)))
        frames=[pd.read_parquet(e['path'],columns=['nescsecurityid','mdtime']) for e in pages]
        frame=pd.concat(frames,ignore_index=True)
        record=dict(date=day,rows=len(frame),stocks=int(frame.nescsecurityid.nunique()),
                    duplicate_stock_times=int(frame.duplicated(['nescsecurityid','mdtime']).sum()),
                    time_min=int(frame.mdtime.astype('int64').min()) if len(frame) else None,
                    time_max=int(frame.mdtime.astype('int64').max()) if len(frame) else None,
                    pages=pages,seconds=active_monotonic()-started)
        coverage['days'].append(record);write(coverage_path,coverage)
        print(json.dumps({k:record[k] for k in ('date','rows','stocks','duplicate_stock_times','seconds')}),flush=True)
    # Snapshot coverage is established before any additional native context.
    for day in dates:
        if any(e['market']=='XSHG' and e['date']==day for e in catalog['days']):continue
        fields={t:tuple(c for c in TABLE_COLUMNS[t] if c!='received_time') for t in ('order','trade','cancel')}
        selected=sorted(universe(day,'XSHG').code.astype(str).unique());target=root/'raw'/'XSHG'/day
        started=active_monotonic();collect_day(day,'XSHG',target,fields,selected,root)
        catalog['days'].append(dict(market='XSHG',date=day,root=str(target),new=True,reused_root=None,
                                   fields=fields,seed_codes=len(selected),native_observed_stock_codes=None,
                                   seconds=active_monotonic()-started,manifests={t:sha(target/f'{t}-complete.json') for t in fields}))
        write(catalog_path,catalog)
    return coverage


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dates',nargs='+',choices=SNAPSHOT_DATES,default=list(SNAPSHOT_DATES))
    a=p.parse_args();collect_snapshots(a.dates)
