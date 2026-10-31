"""Recoverable, separately budgeted original-order research inputs on wenjie."""
from __future__ import annotations
from dataclasses import asdict,replace
import argparse
import json
import os
from pathlib import Path
import shutil
import pandas as pd

from pathlib import Path as _Path
import runpy as _runpy
_runpy.run_path(str(_Path(__file__).resolve().with_name("_bootstrap.py")))
from algobench.audits.server_inputs import Budget, OLD, RUN, TABLES, universe, sha, write
from sirui_trading_window import active_monotonic
from snapshot.io import TABLE_COLUMNS
from snapshot.io import StreamMetrics,load_table_code_range
from snapshot.query_plan import QueryPlan
import pyarrow.parquet as pq

DATES = ('2024-01-02','2024-04-01','2024-07-01','2024-10-08',
         '2025-01-02','2025-04-01','2025-07-01','2025-10-09',
         '2026-01-05','2026-04-01','2026-06-30')
FIT_DATES, HOLDOUT_DATES = DATES[:8], DATES[8:]
SNAPSHOT_DATES = tuple(sorted((*DATES,'2026-05-06','2026-06-01')))
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013')


class ResearchBudget(Budget):
    def __init__(self, root=ROOT):
        from algobench.formal_large_artifact_retention import require_legacy_scope
        require_legacy_scope(root)
        super().__init__(root)
        self.market = 'XSHG'
        for market, queries, byte_count in [('XSHG',5000,40_000_000_000),('XSHE',1200,45_000_000_000)]:
            value=self.value[market]
            value.update(max_queries=queries,max_bytes=byte_count)
        write(self.path,self.value)

    def reserve(self, market=None):
        return super().reserve(market or self.market)

    def record(self, row, market=None):
        return super().record(row,market or self.market)


def compatible_raw(path, day, fields):
    path=Path(path)
    if not path.exists(): return False
    for table in TABLES:
        file=path/f'{table}-complete.json'
        if not file.exists(): return False
        manifest=json.loads(file.read_text())
        if manifest['date']!=day or not set(fields[table]).issubset(manifest['fields']): return False
        # Retained complete pages were bounded by the same exclusive cutoff.
        for item in manifest['files']:
            if sha(item['path'])!=item['sha256']: raise ValueError('retained input checksum differs')
            metadata=pq.ParquetFile(item['path']).metadata
            index=metadata.schema.names.index('data_time')
            for group in range(metadata.num_row_groups):
                stats=metadata.row_group(group).column(index).statistics
                if stats is None or not stats.has_min_max:
                    times=pd.to_datetime(pd.read_parquet(item['path'],columns=['data_time']).data_time)
                    if not times.empty and (times.dt.strftime('%Y-%m-%d').ne(day).any() or times.ge(day+' 09:35:00').any()):
                        raise ValueError('retained input outside window')
                    break
                if pd.Timestamp(stats.min).normalize()!=pd.Timestamp(day) or pd.Timestamp(stats.max)>=pd.Timestamp(day+' 09:35:00'):
                    raise ValueError('retained input outside window')
    return True


def persistent_bytes(root=ROOT):
    """Use task manifests, avoiding a recursive enumeration of the S3 bucket."""
    root=Path(root)
    total=0
    # Other stages register persistent payloads explicitly before writing them.
    receipt=root/'storage.json'
    if receipt.exists(): total+=sum(item['bytes'] for item in json.loads(receipt.read_text())['files'])
    return total


def save_payload(local, target, root=ROOT):
    registry=Path(root)/'storage.json'
    value=json.loads(registry.read_text()) if registry.exists() else dict(files=[])
    local,target=Path(local),Path(target)
    size=local.stat().st_size
    prior=next((e for e in value['files'] if e['path']==str(target)),None)
    if prior is not None:
        if prior['sha256']!=sha(local):
            raise ValueError('registered persistent payload differs')
        if target.exists():
            if sha(target)!=prior['sha256']:raise ValueError('registered persistent payload checksum differs')
            return prior
    # Keep 20 MiB for the complete catalog, query receipts and guard records.
    additional=size if prior is None else 0
    if sum(e['bytes'] for e in value['files'])+additional+20_000_000>30_000_000_000:
        raise RuntimeError('AUTHORIZED_PERSISTENT_STORAGE_BUDGET_EXHAUSTED')
    target.parent.mkdir(parents=True,exist_ok=True)
    item=prior or dict(path=str(target),bytes=size,sha256=sha(local))
    if prior is None:
        value['files'].append(item)
        write(registry,value)
    temporary=target.with_suffix(target.suffix+'.partial')
    shutil.copyfile(local,temporary)
    if sha(temporary)!=item['sha256']: raise ValueError('persistent payload checksum differs')
    temporary.replace(target)
    return item


def observed_stock_codes(raw):
    codes=set()
    for table in TABLES:
        manifest=json.loads((Path(raw)/f'{table}-complete.json').read_text())
        for item in manifest['files']:
            if sha(item['path'])!=item['sha256']:raise ValueError('membership page checksum differs')
            values=pd.read_parquet(item['path'],columns=['code']).code.unique()
            for value in values:
                code=(value.decode() if isinstance(value,bytes) else str(value)).split('.')[0]
                if code[:3] in ('600','601','603','605','688','689'):codes.add(code)
    return codes


def collect_day(day, market, target, fields, selected, root,components=None):
    """Adaptive one-day pages, with storage admission before each payload."""
    from algobench.formal_large_artifact_retention import require_legacy_scope
    require_legacy_scope(root)
    target=Path(target)
    target.mkdir(parents=True,exist_ok=True)
    if components is None:
        components=((600000,605999),(688000,689999)) if market=='XSHG' else ((1,9999),(300000,399999))
    seed=tuple(sorted(selected))
    plan=QueryPlan.for_research(day,seed,tables=TABLES,columns_by_table=fields,
                               data_time_upper_bound=day+' 09:35:00')
    scratch=Path('/tmp/wenjie-sse-original-v2-20261013/raw-pages')
    scratch.mkdir(exist_ok=True)
    for table in TABLES:
        manifest_path=target/f'{table}-complete.json'
        if manifest_path.exists():
            m=json.loads(manifest_path.read_text())
            if m['date']!=day or m['market']!=market or m['fields']!=list(fields[table]):
                raise ValueError('full input cache identity differs')
            for item in m['files']:
                if sha(item['path'])!=item['sha256']: raise ValueError('full input cache checksum differs')
            continue
        items=[]
        page=0
        for lower,upper in components:
            members=[c for c in seed if lower<=int(c)<=upper]
            position,width,left=0,80,lower
            while position<len(members):
                chosen=members[position:position+width]
                position+=len(chosen)
                right=upper if position==len(members) else (int(chosen[-1])+int(members[position]))//2
                kept=tuple(f'{n:06}' for n in range(left,right+1))
                spec=replace(plan.code_range_spec(table,chosen),codes=kept,code_range=(f'{left:06}',f'{right:06}'),data_time_intervals=())
                path=target/f'{table}-page-{page:04}.parquet'
                receipt=path.with_suffix('.json')
                if receipt.exists():
                    item=json.loads(receipt.read_text())
                    if item['code_range']!=list(spec.code_range) or sha(path)!=item['sha256']:
                        raise ValueError('partial page cache differs')
                else:
                    metrics=StreamMetrics()
                    frames=load_table_code_range(spec,arrow_threads=4,metrics=metrics)
                    frame=pd.concat(list(frames.values()),ignore_index=True) if frames else pd.DataFrame(columns=fields[table])
                    local=scratch/f'{market}-{day}-{table}-{page:04}.parquet'
                    frame.to_parquet(local,index=False,compression='zstd')
                    item=save_payload(local,path,root)
                    item=dict(item,rows=len(frame),code_range=list(spec.code_range),metrics=asdict(metrics))
                    write(receipt,item)
                    local.unlink()
                items.append(item)
                m=item['metrics']
                limits=[512]
                if m['bytes_read']: limits.append(int((48<<20)*len(chosen)/m['bytes_read']))
                if m['read_rows']: limits.append(int(800000*len(chosen)/m['read_rows']))
                width=max(1,min(limits))
                left,page=right+1,page+1
                print(json.dumps(dict(market=market,date=day,table=table,page=page,rows=item['rows'],bytes=item['bytes'])),flush=True)
        write(manifest_path,dict(date=day,market=market,fields=fields[table],files=items,
                                 cutoff_exclusive=day+' 09:35:00',components=components))


def collect_inputs(markets, dates, root=ROOT):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('company research inputs require the authorized wenjie account')
    root=Path(root)
    root.mkdir(parents=True,exist_ok=True)
    budget=ResearchBudget(root)
    budget.install('sse-original-v2-full-inputs')
    catalog_path=root/'inputs.json'
    catalog=json.loads(catalog_path.read_text()) if catalog_path.exists() else dict(schema='original-order-inputs-v2',days=[])
    for market in markets:
        budget.market=market
        fields={table:tuple(c for c in TABLE_COLUMNS[table] if c!='received_time') for table in TABLES}
        for day in dates:
            key=(market,day)
            if any((e['market'],e['date'])==key for e in catalog['days']): continue
            selected=sorted(universe(day,market).code.astype(str).unique())
            native_codes=set()
            if market=='XSHG':
                narrow=OLD/f'sse-input-{day}' if day in ('2024-01-02','2026-06-30') else RUN/'integrity'/f'raw-{day}'
                native_codes=observed_stock_codes(narrow)
                selected=sorted(set(selected)|native_codes)
            candidates=([RUN/'level4-raw'] if day=='2026-06-30' else []) if market=='XSHG' else (
                [OLD/'szse-input'] if day=='2026-06-30' else [])
            reused=next((p for p in candidates if compatible_raw(p,day,fields)),None)
            started=active_monotonic()
            if reused is None:
                # Each page is at most 64 MiB; stop before a new persistent
                # payload could exceed the user budget, including metadata.
                if persistent_bytes(root)+(64<<20)+10_000_000>30_000_000_000:
                    raise RuntimeError('AUTHORIZED_PERSISTENT_STORAGE_BUDGET_EXHAUSTED')
                target=root/'raw'/market/day
                collect_day(day,market,target,fields,selected,root)
            else:
                target=reused
                if market=='XSHG':
                    missing=sorted(native_codes-observed_stock_codes(reused))
                    if missing:
                        supplemental=root/'raw'/market/(day+'-supplemental')
                        collect_day(day,market,supplemental,fields,missing,root,
                                    components=tuple((int(c),int(c)) for c in missing))
                        combined=root/'raw'/market/day
                        combined.mkdir(parents=True,exist_ok=True)
                        for table in TABLES:
                            old=json.loads((reused/f'{table}-complete.json').read_text())
                            extra=json.loads((supplemental/f'{table}-complete.json').read_text())
                            write(combined/f'{table}-complete.json',dict(date=day,market=market,fields=fields[table],
                                  files=old['files']+extra['files'],cutoff_exclusive=day+' 09:35:00',
                                  reused_from=str(reused),supplemental_codes=missing))
                        target=combined
            entry=dict(market=market,date=day,root=str(target),new=reused is None or target!=reused,
                       reused_root=str(reused) if reused is not None else None,
                       fields=fields,seed_codes=len(selected),native_observed_stock_codes=len(native_codes),seconds=active_monotonic()-started,
                       manifests={t:sha(target/f'{t}-complete.json') for t in TABLES})
            catalog['days'].append(entry)
            write(catalog_path,catalog)
            size=persistent_bytes(root)
            if size>30_000_000_000: raise RuntimeError('AUTHORIZED_PERSISTENT_STORAGE_BUDGET_EXHAUSTED')
            print(json.dumps(dict(market=market,date=day,reused=reused is not None,
                                 seconds=entry['seconds'],persistent_bytes=size,budget=budget.value[market])),flush=True)
    return catalog


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--markets',nargs='+',choices=('XSHG','XSHE'),default=['XSHG','XSHE'])
    p.add_argument('--dates',nargs='+',choices=DATES,default=list(DATES))
    p.add_argument('--root',type=Path,default=ROOT)
    a=p.parse_args()
    collect_inputs(a.markets,a.dates,a.root)
