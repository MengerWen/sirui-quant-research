"""Build XSHG point-in-time metadata and only the required pre-open L1 inputs."""
from __future__ import annotations
import argparse
import ast
import json
from pathlib import Path
import time
import numpy as np
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import Budget, RUN, SAMPLE, cfg, sha, universe, write
from algobench.anchors import l1_io
from algobench.anchors.sse_reference import load_reference,reference_root,ORDINARY_CODE
from algobench.sse_stage1_metadata import board_history,build_metadata,causal_features,market_feature


def source_shard(root,manifest,month,dataset):
    item=next(x for x in manifest['months'][month]['files'] if x['dataset']==dataset)
    path=root/item['path']
    if sha(path)!=item['sha256']:raise ValueError('L1 source shard hash differs')
    return path


def calendar(manifest):
    item=manifest['source_calendar']
    path=Path(item['path'])
    if sha(path)!=item['sha256']:raise ValueError('L1 calendar identity differs')
    return sorted(pd.to_datetime(pd.read_parquet(path).date).dt.strftime('%Y-%m-%d').unique())


def inspect_sources(root,manifest):
    path=source_shard(root,manifest,'2026-06','universe')
    f=pd.read_parquet(path)
    print(json.dumps(dict(columns=list(f.columns),board_source_values=sorted(f.board_type.dropna().unique()),
        num_trades_nonnull=int(f.num_trades.notna().sum()) if 'num_trades' in f else None,
        source_identity=dict(path=str(path),sha256=sha(path)))),flush=True)
    package=Path('/home/wenjie/hdd-store/.venvs/sirui/lib')
    for p in package.glob('python*/site-packages/rqdatac/services/*.py'):
        text=p.read_text(errors='replace')
        if not any('def '+n+'(' in text for n in ['get_factor_exposure','get_descriptor_exposure','get_specific_risk']):continue
        tree=ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in ['get_factor_exposure','get_descriptor_exposure','get_specific_risk']:
                print(json.dumps(dict(api=node.name,parameters=[a.arg for a in node.args.args],keyword_parameters=[a.arg for a in node.args.kwonlyargs],
                    source_path=str(p),source_sha256=sha(p))),flush=True)


def fetch_l1(table,day,budget,out):
    path=out/'l1-extra'/table/f'{day}.parquet'
    receipt=path.with_suffix('.json')
    if receipt.exists():
        r=json.loads(receipt.read_text())
        if sha(path)!=r['sha256']:raise ValueError('extra L1 checkpoint hash differs')
        return pd.read_parquet(path)
    def reader(table,**kwargs):
        budget.reserve()
        records=[]
        try:return l1_io.read_l1_day_page(table,**{**kwargs,'telemetry':records.append})
        finally:
            if records:
                r=records[-1]
                budget.record(dict(r,stage='preopen-features',call_seconds=r.get('seconds',0)))
            else:budget.record(dict(query_count=0,stage='preopen-features',date=day,table=table,status='not_submitted'))
    f=l1_io.fetch_l1_day(table,day=day,exchange='XSHG',reader=reader)
    path.parent.mkdir(parents=True,exist_ok=True)
    f.to_parquet(path,index=False)
    write(receipt,dict(path=str(path),sha256=sha(path),date=day,table=table,exchange='XSHG'))
    return f


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--inspect',action='store_true')
    a=p.parse_args()
    root=reference_root(cfg());manifest=json.loads((root/'manifest.json').read_text())
    if manifest['status']!='accepted' or manifest['exchange']!='XSHG':raise ValueError('accepted independent XSHG reference required')
    if a.inspect:inspect_sources(root,manifest);return
    start=time.perf_counter();out=RUN/'features';out.mkdir(parents=True,exist_ok=True)
    cal=calendar(manifest)
    days=json.loads((RUN/'integrity/comparison-dates.json').read_text())
    sample=json.loads(SAMPLE.read_text())['codes']
    targets=pd.concat([universe(d).loc[lambda f:f.code.isin(sample) if d!='2026-06-30' else np.ones(len(f),bool)] for d in days],ignore_index=True)
    targets['date']=pd.to_datetime(targets.date).dt.strftime('%Y-%m-%d')
    target_codes=set(targets.code)
    history_parts=[];source_hashes={};source_receipts=[]
    for month in manifest['months']:
        path=source_shard(root,manifest,month,'instrument_daily')
        f=pd.read_parquet(path,columns=['date','order_book_id','board_type'])
        f['date']=pd.to_datetime(f.date).dt.strftime('%Y-%m-%d');f['code']=f.order_book_id.astype(str).str[:6]
        history_parts.append(f.loc[f.code.isin(target_codes),['date','code','board_type']])
        source_receipts.append(dict(dataset='instrument_daily',path=str(path),sha256=sha(path)))
    history=board_history(pd.concat(history_parts,ignore_index=True))
    for month in sorted({d[:7] for d in days}):
        path=source_shard(root,manifest,month,'universe');source_hashes[month]=sha(path)
        source_receipts.append(dict(dataset='universe',path=str(path),sha256=sha(path)))
    meta=build_metadata(targets,history,source_hashes,sha(root/'manifest.json'))
    needed=set(days);previous={}
    for d in days:
        pos=cal.index(d);prior=cal[max(0,pos-20):pos]
        needed.update(prior);previous[d]=cal[pos-1]
    cached={};budget=Budget();pieces=[]
    for month in sorted({d[:7] for d in needed}):
        if month not in manifest['months']:continue
        path=source_shard(root,manifest,month,'daily_bar')
        f=pd.read_parquet(path);f['date']=pd.to_datetime(f.date).dt.strftime('%Y-%m-%d')
        for d,g in f.loc[f.date.isin(needed)].groupby('date'):cached[d]=g.copy()
        source_receipts.append(dict(dataset='daily_bar',path=str(path),sha256=sha(path)))
    for day in sorted(needed):
        f=cached.get(day)
        if f is None or 'num_trades' not in f:
            f=fetch_l1('daily_bar',day,budget,out)
        f=f.copy();f['code']=f.order_book_id.astype(str).str[:6];f['date']=day
        f=f.loc[f.code.str.fullmatch(ORDINARY_CODE,na=False)]
        pieces.append(f[['date','code','num_trades','volume','prev_close']])
    bars=pd.concat(pieces,ignore_index=True)
    features=causal_features(bars,targets[['date','code']],cal)
    markets=[]
    for day in days:
        t1=previous[day]
        if t1 in manifest['dates']:
            members=load_reference(root,[t1])
        else:
            inst=fetch_l1('instrument_daily',t1,budget,out)
            inst['code']=inst.order_book_id.astype(str).str[:6]
            listed=pd.to_datetime(inst.listed_date,errors='coerce')
            delisted=pd.to_datetime(inst.de_listed_date.replace('0000-00-00',None),errors='coerce')
            members=inst.loc[inst.code.str.fullmatch(ORDINARY_CODE,na=False) & listed.le(pd.Timestamp(t1)) &
                (delisted.isna() | delisted.ge(pd.Timestamp(t1)))]
        markets.append(dict(date=day,**market_feature(bars.loc[bars.date.eq(t1)],members,t1)))
    features=features.merge(pd.DataFrame(markets),on=['date','t1'],validate='many_to_one')
    meta.to_parquet(out/'stock_metadata.parquet',index=False)
    history.to_parquet(out/'board_history.parquet',index=False)
    features.to_parquet(out/'l1_features.parquet',index=False)
    write(out/'feature-manifest.json',dict(dates=days,stock_days=len(meta),eligible_stock_days=int(meta.eligible.sum()),
        boards=meta.board_type.fillna('missing').value_counts().to_dict(),board_history_rows=len(history),
        markets=markets,missing_features=features.isna().sum().to_dict(),
        source_receipts=source_receipts,source_calendar=manifest['source_calendar'],
        source_manifest=dict(path=str(root/'manifest.json'),sha256=sha(root/'manifest.json')),
        artifacts={n:dict(path=str(out/n),sha256=sha(out/n)) for n in ['stock_metadata.parquet','board_history.parquet','l1_features.parquet']},
        seconds=time.perf_counter()-start,budget=budget.value,scientific_sha256=sha(Path(__file__))))
    print(json.dumps(dict(stock_days=len(meta),eligible=int(meta.eligible.sum()),seconds=time.perf_counter()-start,budget=budget.value)),flush=True)


if __name__=='__main__':main()
