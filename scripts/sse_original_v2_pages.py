"""Local Parquet predicate reads and paired timing for bounded research groups."""
from __future__ import annotations
import argparse
from functools import lru_cache
import json
import os
from pathlib import Path
import time
import numpy as np
import pandas as pd
from sse_stage1_common import sha,write
from sse_original_v2_replay import stock_group as full_page_group

BASE=Path('/tmp/wenjie-sse-original-v2-20261013')


def normalized(value):
    return (value.decode() if isinstance(value,bytes) else str(value)).split('.')[0]


@lru_cache(maxsize=256)
def code_values(path):
    mapping={}
    for value in pd.read_parquet(path,columns=['code']).code.unique():
        if isinstance(value,np.generic):value=value.item()
        mapping.setdefault(normalized(value),[]).append(value)
    return mapping


def stock_group(manifests,codes):
    """Apply predicates only to local copied pages; Doris SQL is unchanged."""
    tables=[]
    for table in ('order','trade','cancel'):
        pieces=[];manifest=manifests[table]
        for item in manifest['files']:
            if not any(item['code_range'][0]<=c<=item['code_range'][1] for c in codes):continue
            mapping=code_values(str(item['path']))
            values=[v for c in codes for v in mapping.get(c,())]
            if not values:continue
            part=pd.read_parquet(item['path'],filters=[('code','in',values)])
            part['code']=part.code.map(normalized);pieces.append(part)
        tables.append(pd.concat(pieces,ignore_index=True) if pieces else pd.DataFrame(columns=manifest['fields']))
    source_bytes=sum(int(f.memory_usage(index=True,deep=True).sum()) for f in tables)
    if source_bytes>2*(1<<30) and len(codes)>1:
        middle=len(codes)//2
        yield from stock_group(manifests,codes[:middle]);yield from stock_group(manifests,codes[middle:])
    else:yield tables,source_bytes


def run_benchmark(base=BASE):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('business read timing requires wenjie')
    base=Path(base);selected=[]
    replay=json.loads((base/'replay/summary.json').read_text())['days']
    for market,day in [('XSHE','2024-01-02'),('XSHG','2026-06-30')]:
        r=next(r for r in replay if r['market']==market and r['date']==day)
        local=base/'replay'/market/day/'input';manifests={};codes=set()
        for table in ('order','trade','cancel'):
            manifest=json.loads((Path(r['input']['root'])/(table+'-complete.json')).read_text());items=[]
            for index,item in enumerate(manifest['files']):
                p=local/f'{table}-{index:04}.parquet'
                if sha(p)!=item['sha256']:raise ValueError('benchmark source checksum differs')
                codes.update(code_values(str(p)));items.append(dict(item,path=str(p)))
            manifests[table]=dict(manifest,files=items)
        codes=sorted(codes)
        for label,subset in [('first',codes[:64]),('last',codes[-64:])]:
            rounds=[]
            methods=[('full_local_page',full_page_group),('filtered_local_page',stock_group)]
            for order in (methods,methods[::-1]):
                timings={};outputs={}
                for mode,loader in order:
                    started=time.perf_counter();groups=list(loader(manifests,subset));timings[mode]=time.perf_counter()-started
                    outputs[mode]=[pd.concat([g[0][i] for g in groups],ignore_index=True) for i in range(3)]
                for before,after in zip(outputs['full_local_page'],outputs['filtered_local_page']):
                    pd.testing.assert_frame_equal(before,after,check_exact=True)
                rounds.append(dict(order=[m for m,_ in order],seconds=timings))
            selected.append(dict(market=market,date=day,group=label,stocks=len(subset),rows=[len(f) for f in outputs['full_local_page']],
                                 rounds=rounds,exact_equal=True,source_sha256=r['input_sha256']))
            print(json.dumps(selected[-1]),flush=True)
    result=dict(schema='original-order-v2-local-page-read-benchmark-v1',comparisons=selected,
                interpretation='paired local reads in both method orders with identical group rows; excludes Doris and S3 staging')
    write(base/'local-page-benchmark.json',result);return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',type=Path,default=BASE)
    run_benchmark(p.parse_args().base)
