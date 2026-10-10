"""Collect bounded clock fields and pre-open SZSE top3 reference on wenjie."""
from dataclasses import asdict
import argparse
from pathlib import Path
import json
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.formal_reference import load_formal_universe
from algobench.config import load_config
from algobench.anchors.sse_reference import sha256
from algobench.paths import ensure_reuse_paths
from algobench.sse_clock_runtime import TABLES,FIELDS,research_stream
from algobench.sse_clock_gaps import compact_observations


def write_json(path, value):
    path.write_text(json.dumps(value,indent=2,allow_nan=False)+'\n',encoding='utf-8')


def checkpoint(path):
    if not path.exists():return None
    result=json.loads(path.read_text(encoding='utf-8'))
    for item in result['source_files']:
        if sha256(Path(item['path'])) != item['sha256']:
            raise ValueError(f"changed checkpoint source: {item['path']}")
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date',required=True);p.add_argument('--config',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--existing-raw',type=Path)
    p.add_argument('--existing-reference',type=Path)
    a=p.parse_args();start=time.perf_counter()
    if (a.output/'receipt.json').exists():raise ValueError('clock input receipt already exists')
    a.output.mkdir(parents=True,exist_ok=True);ensure_reuse_paths();cfg=load_config(a.config)
    target=load_formal_universe(cfg,[a.date],exchanges=('XSHG',));codes=target.code.astype(str).tolist()
    telemetry_path=a.output/'query-telemetry.jsonl'
    receipts=[json.loads(line) for line in telemetry_path.read_text(encoding='utf-8').splitlines()] if telemetry_path.exists() else []
    def capture(market,stage):
        def record(item):
            row=dict(asdict(item),market=market,stage=stage);receipts.append(row)
            with telemetry_path.open('a',encoding='utf-8') as handle:
                handle.write(json.dumps(row,allow_nan=False)+'\n')
        return record
    files=[];parts=[];raw_rows={};target_checkpoint=checkpoint(a.output/'target-checkpoint.json')
    if target_checkpoint:
        if target_checkpoint['date'] != a.date or target_checkpoint['target_codes'] != codes or target_checkpoint['target_pool_identity'] != target.attrs['xshg_reference_identity']:
            raise ValueError('target checkpoint identity mismatch')
        files.extend(target_checkpoint['source_files']);raw_rows=target_checkpoint['raw_rows']
        observation=pd.read_parquet(a.output/'target-points.parquet')
    elif a.existing_raw:
        for table in TABLES:
            path=a.existing_raw/f'{table}.parquet';f=pd.read_parquet(path,columns=list(FIELDS))
            raw_rows[table]=len(f);f=f.loc[f.code.astype(str).isin(codes)];parts.append(compact_observations(f,a.date))
            files.append(dict(market='XSHG',table=table,path=str(path),sha256=sha256(path),bytes=path.stat().st_size))
    else:
        raw={t:[] for t in TABLES}
        for stock in research_stream(a.date,codes,telemetry_sink=capture('XSHG','target')):
            for table in TABLES:
                f=getattr(stock,table)
                if not f.empty:raw[table].append(f[list(FIELDS)])
        for table in TABLES:
            f=pd.concat(raw.pop(table),ignore_index=True);raw_rows[table]=len(f)
            if pd.to_datetime(f.data_time).ge(f'{a.date} 09:35:00').any():raise ValueError('noncausal source rows')
            path=a.output/f'{table}.parquet';f.to_parquet(path,index=False);parts.append(compact_observations(f,a.date))
            files.append(dict(market='XSHG',table=table,path=str(path),sha256=sha256(path),bytes=path.stat().st_size))
    if not target_checkpoint:
        observation=compact_observations(pd.concat(parts,ignore_index=True),a.date)
        point_path=a.output/'target-points.parquet';observation.to_parquet(point_path,index=False)
        files.append(dict(market='XSHG',table='observations',path=str(point_path),sha256=sha256(point_path),bytes=point_path.stat().st_size))
        write_json(a.output/'target-checkpoint.json',dict(date=a.date,target_codes=codes,
            target_pool_identity=target.attrs['xshg_reference_identity'],raw_rows=raw_rows,source_files=files))
    target_seconds=time.perf_counter()-start;ranking=[]
    reference_checkpoint=checkpoint(a.output/'reference-checkpoint.json')
    if reference_checkpoint:
        if reference_checkpoint['date'] != a.date:raise ValueError('reference checkpoint date mismatch')
        reference=pd.read_parquet(a.output/'reference.parquet');selected=reference_checkpoint['reference_codes']
        ranking=reference_checkpoint['top3_per_channel'];files.extend(reference_checkpoint['source_files'])
    elif a.existing_reference:
        reference=pd.read_parquet(a.existing_reference,columns=list(FIELDS));selected=sorted(reference.code.unique().tolist())
        files.append(dict(market='XSHE',table='reference',path=str(a.existing_reference),sha256=sha256(a.existing_reference),bytes=a.existing_reference.stat().st_size))
    else:
        szse=load_formal_universe(cfg,[a.date]);counts=[]
        for stock in research_stream(a.date,szse.code.astype(str).tolist(),upper='09:30:00',telemetry_sink=capture('XSHE','preopen-ranking')):
            for table in TABLES:
                f=getattr(stock,table)
                if f.empty:continue
                if pd.to_datetime(f.data_time).ge(f'{a.date} 09:30:00').any():raise ValueError('noncausal ranking rows')
                counts.append(f.groupby(['channel_no','code']).size().rename('messages').reset_index())
        ranked=pd.concat(counts,ignore_index=True).groupby(['channel_no','code'],as_index=False).messages.sum()
        ranked=ranked.sort_values(['channel_no','messages','code'],ascending=[True,False,True],kind='stable')
        chosen=ranked.groupby('channel_no',sort=True).head(3);selected=sorted(chosen.code.astype(str).unique())
        ranking=chosen.to_dict('records');ranked.to_csv(a.output/'preopen-rankings.csv',index=False)
        ref=[]
        for stock in research_stream(a.date,selected,telemetry_sink=capture('XSHE','top3-reference')):
            for table in TABLES:
                f=getattr(stock,table)
                if not f.empty:ref.append(compact_observations(f,a.date))
        reference=compact_observations(pd.concat(ref,ignore_index=True),a.date)
    if not reference_checkpoint:
        path=a.output/'reference.parquet';reference.to_parquet(path,index=False)
        files.append(dict(market='XSHE',table='observations',path=str(path),sha256=sha256(path),bytes=path.stat().st_size))
        write_json(a.output/'reference-checkpoint.json',dict(date=a.date,reference_codes=selected,
            top3_per_channel=ranking,source_files=[item for item in files if item['market']=='XSHE']))
    markets={}
    for market in ('XSHG','XSHE'):
        rows=[r for r in receipts if r['market']==market]
        markets[market]={k:sum(r[k] for r in rows) for k in ('query_count','bytes_read','read_rows')}
    result=dict(schema_version='sse-gap-clock-input-v1',date=a.date,
        revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        cutoff_exclusive=f'{a.date} 09:35:00',ranking_cutoff_exclusive=f'{a.date} 09:30:00',
        target_pool_identity=target.attrs['xshg_reference_identity'],target_codes=codes,
        reference_codes=selected,top3_per_channel=ranking,source_files=files,telemetry=receipts,query_totals=markets,
        raw_rows=raw_rows,target_points=len(observation),reference_points=len(reference),
        target_seconds=target_seconds,total_seconds=time.perf_counter()-start)
    write_json(a.output/'receipt.json',result)
    print(json.dumps({k:result[k] for k in ('date','query_totals','raw_rows','target_points','reference_points','target_seconds','total_seconds')}),flush=True)


if __name__=='__main__':main()
