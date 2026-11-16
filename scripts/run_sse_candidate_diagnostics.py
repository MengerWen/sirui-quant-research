"""Evaluate the signed Shanghai candidate bank on the frozen CSI 2000 replay."""
from __future__ import annotations

import argparse
from bisect import bisect_left
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import gzip
from hashlib import sha256
import json
import multiprocessing
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, process_time
import warnings

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from algobench.artifact_io import ObjectPublication
from algobench.depth_match_evaluation import ols
from algobench.depth_match_run import json_safe
from algobench.ml.baseline_fill_rules import ExitSlice, Position
from algobench.ml.contracts import ContractError
from baseline_base_sources import schedule_inputs
from baseline_fill_evaluation import signal
from candidate_diagnostic_statistics import market_summary, stats
from evaluate_factor_increment import diagnose
from evaluate_szse_model328_factors import density
from run_baseline_base_position import checkpoint_path, read_artifact, verified_payload
from szse344_d24_inventory import ROOT, metadata, native_audit, read_period, signed_sources


WANG = '/tmp/wangly-factor-strategy-comparison-20261116-01a1e428'
EVIDENCE = ROOT / 'reports/2026-11/2026-11-16-factor-evaluation-and-strategy-comparison-evidence'
PERIODS = {'all':slice(0,566), 'oof':slice(0,308), 'test_seen':slice(308,484), 'test_unseen':slice(484,566)}
STATE = None
KEYS = ['date','horizon','code']


def merged_returns(frame, carries):
    carry = carries.loc[carries.side.eq('long')].copy()

    def planned(row):
        sales = [ExitSlice(int(stamp),float(qty),float(price)) for stamp,qty,price in zip(
            row.exit_stamp,row.exit_fraction,row.exit_price,strict=True)]
        lot = Position('long',row.entry_fraction,row.entry_price,1-row.realized_fraction,
                       sales,row.terminal,row.terminal_stamp,row.terminal_price)
        return lot.planned_return()

    carry['return_'] = [planned(row) for row in carry.itertuples(index=False)]
    data = frame.merge(carry[KEYS+['return_']], on=KEYS, how='left', validate='one_to_one')
    entry, exit_ = data.long_entry_fraction.to_numpy(), data.long_exit_fraction.to_numpy()
    ready = (entry>0) & (exit_>0)
    outcome = np.zeros(len(data))
    outcome[ready] = entry[ready]*exit_[ready]*(data.long_exit_price.to_numpy()[ready]/data.long_entry_price.to_numpy()[ready]-1)
    covered = data.return_.notna().to_numpy()
    outcome[covered] = data.return_.to_numpy()[covered]
    return data[KEYS+['score']].assign(label=outcome)


def load_labels(account, directory, cfg, dates):
    source = Path(cfg['east_source'])
    if account == 'wangly':
        local = Path(WANG) / 'import'
        raw = (local/'manifest-wenjie.json').read_bytes()
        digest = sha256(raw).hexdigest()
        manifest = json.loads(raw)
    else:
        local = directory
        path = checkpoint_path(source,'prepare','manifest')
        publication = ObjectPublication.for_path(path)
        manifest,digest = publication.read_json(path,with_sha256=True)
    if digest != cfg['wenjie_manifest_sha256']:
        raise ContractError('Shanghai replay preparation SHA differs')
    payload = verified_payload(manifest)
    if payload['identity']['dates'] != dates:
        raise ContractError('Shanghai replay date grid differs')
    records = payload['artifacts']

    def read(row):
        target = local/Path(row['path']).name
        if account == 'wenjie':
            path = Path(row['path'])
            ObjectPublication.for_path(path).stage_verified(path,target,expected_sha256=row['sha256'],maximum_bytes=64<<20)
        return read_artifact(row,local)

    with ThreadPoolExecutor(max_workers=4) as pool:
        flags = [row for row in records if Path(row['path']).name.startswith('signals-wenjie-')]
        prepared = pd.concat(pool.map(read,flags),ignore_index=True)
    carry, = [row for row in records if Path(row['path']).name=='carry-wenjie.parquet']
    labels = merged_returns(prepared,read(carry))
    horizons = {name:part[['date','code','score','label']].copy() for name,part in labels.groupby('horizon')}
    if any(sorted(set(part.date))!=dates for part in horizons.values()):
        raise ContractError('Shanghai labels differ from the signed 566-day calendar')
    return horizons,digest,carry['sha256']


def daily_reference(horizons):
    def evaluate(part):
        label,score = part.label.to_numpy(),part.score.to_numpy()
        return [float(label.mean()),signal(score,label,np.ones(len(label),dtype=bool))[1],len(label)]
    return {h: {d:evaluate(p) for d,p in frame.groupby('date',sort=True)}
            for h,frame in horizons.items()}


def periods_with_coverage(periods, values):
    return {name: dict(rows=len(values[sl]),valid=int(pd.notna(values[sl]).sum()),
                       zero=sum(value == 0 for value in values[sl] if pd.notna(value)),
                       **periods(name,sl)) for name,sl in PERIODS.items()}


def market_result(source, dates, reference):
    values = pd.to_numeric(source.reindex(dates),errors='raise').to_numpy(float)
    market = np.array(list(reference.values()),dtype=float)
    strength, returns = market[:,1].reshape(-1,1,1), market[:,0].reshape(-1,1)

    def summarize(name,sl):
        out = market_summary(values[sl],strength[sl],returns[sl])
        return dict(groups=[dict(days=count,rankic=group[0][0]) for count,group in zip(out['counts'],out['groups'],strict=True)],
                    strength=out['correlations'][0][0],return_correlation=out['return_correlation'][0])

    return dict(periods=periods_with_coverage(summarize,values),
                daily=[[value,ret,strength,n] for value,(ret,strength,n) in zip(values,market,strict=True)])


def categorical_result(part, source, dates):
    keys = pd.MultiIndex.from_frame(part[['date','code']])
    values = source.reindex(keys)
    observed = part.assign(level=values.to_numpy()).dropna(subset=['level'])
    levels = sorted({str(v) for v in observed.level})
    by_day = observed.assign(level=observed.level.astype(str)).groupby(['date','level'],sort=True).label.agg(['mean','size'])
    means = by_day['mean'].unstack().reindex(dates)
    sizes = by_day['size'].unstack().reindex(dates).fillna(0)
    total = part.groupby('date').size().reindex(dates)
    periods = {}
    for name,sl in PERIODS.items():
        periods[name] = dict(rows=int(total.iloc[sl].sum()),valid=int(sizes.iloc[sl].to_numpy().sum()),zero=None,
            groups=[dict(level=level,stock_days=int(sizes[level].iloc[sl].sum()),result=stats(means[level].iloc[sl]))
                    for level in levels])
    return dict(periods=periods,levels=levels,daily=[[int(n),*row] for n,row in zip(total, sizes.to_numpy(),strict=True)])


def stock_result(part, source, dates, *, min_names=30):
    values = source.reindex(pd.MultiIndex.from_frame(part[['date','code']])).to_numpy(float)
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore',message='invalid value encountered in divide',category=RuntimeWarning)
        warnings.filterwarnings('ignore',message='An input array is constant')
        diagnostics = diagnose(part.assign(factor=values),dates,factor='factor',labels=['label'],min_names=min_names)['label']
    periods = {}
    for name,summary in diagnostics['periods'].items():
        if name not in PERIODS:
            continue
        periods[name] = {key:value for key,value in summary.items() if key not in {'ic','rank_ic','spread','groups'}}
        periods[name].update({key:compact(summary[key]) for key in ('ic','rank_ic','spread')})
        periods[name]['groups'] = [compact(group) for group in summary['groups']]
    return dict(periods=periods,
                daily=[[r['ic'],r['rank_ic'],r['spread'],r['pairs']] for r in diagnostics['daily']],
                shape=factor_shape(values,part.label.to_numpy()) if min_names==30 else None)


def factor_shape(x, y):
    finite = x[np.isfinite(x)]
    if not len(finite):
        return None
    lo,q01,p25,p50,p75,q99,hi = np.quantile(finite,[0,.01,.25,.5,.75,.99,1])
    left,right = (q01,q99) if q99>q01 else (lo,hi)
    if left==right:
        left,right = left-.5,right+.5
    counts,edges = np.histogram(finite,bins=42,range=(left,right))
    paired = np.isfinite(x)&np.isfinite(y)
    xx,yy = x[paired],y[paired]
    scatter = None
    if len(xx):
        xb,yb = np.quantile(xx,[.01,.99]),np.quantile(yy,[.01,.99])
        if xb[0]==xb[1]:
            xb = [xx.min(),xx.max()]
        if yb[0]==yb[1]:
            yb = [yy.min(),yy.max()]
        scatter = density(xx,yy,[*xb,*yb])
        if scatter['included']+scatter['outside']!=len(xx):
            raise ContractError('Density stock-day count drifted')
    return dict(fit=ols(xx,yy),scatter=scatter,raw=dict(
        counts=counts.tolist(),edges=edges.tolist(),excluded=int(len(finite)-counts.sum()),
        available=len(finite),points=[lo,q01,p25,p50,p75,q99,hi],mean=float(finite.mean()),
        sd=float(finite.std(ddof=1)) if len(finite)>1 else None))


def compact(value):
    hac = value['hac']
    return dict(mean=value['mean'],icir=value['icir'],
                hac=dict(n=hac['n'],lags={'5':{k:v for k,v in hac['lags'].get('5',{}).items() if k in {'t','se','p_normal'}}}))


def industry_labels(account, hot, dates, horizons):
    proof = ROOT/'research/factor-candidates/reviews/2026-11-02-batch1a-acceptance.json'
    ref = json.loads(proof.read_bytes())['references']
    root = Path(ref['target' if account=='wangly' else 'source'])
    manifest_path = root/'manifest.json'
    manifest,digest = ObjectPublication.for_path(manifest_path).read_json(manifest_path,with_sha256=True)
    if digest!=ref['manifest_sha256'] or not manifest['complete']:
        raise ContractError('Historical industry reference SHA differs')
    rows = [row for row in manifest['files'] if row['kind']=='industry']
    snapshots = sorted({row['snapshot_date'] for row in rows})
    cutoffs = (pd.DatetimeIndex(dates)-pd.Timedelta(days=1)).strftime('%Y-%m-%d')
    indices = [bisect_left(snapshots, cutoff)-1 for cutoff in cutoffs]
    if any(i<0 for i in indices):
        raise ContractError('No strictly earlier industry map for Shanghai session')
    by_day = {day:snapshots[i] for day,i in zip(dates,indices,strict=True)}
    required = set(by_day.values())

    def read(row):
        source = root/row['path']
        target = hot/(row['sha256']+'.parquet')
        ObjectPublication.for_path(source).stage_verified(source,target,expected_sha256=row['sha256'],maximum_bytes=8<<20)
        frame = pd.read_parquet(target,columns=['code','industry'])
        frame['code'] = frame.code.astype(str).str.split('.').str[0].str.zfill(6)
        return frame.assign(snapshot=row['snapshot_date'])

    with ThreadPoolExecutor(max_workers=4) as pool:
        mapping = pd.concat(pool.map(read,(row for row in rows if row['snapshot_date'] in required)),ignore_index=True)
    result = {}
    for horizon,frame in horizons.items():
        joined = frame.assign(snapshot=frame.date.map(by_day)).merge(
            mapping,on=['snapshot','code'],how='left',validate='many_to_one')
        aggregated = joined.dropna(subset=['industry']).groupby(['date','industry'],as_index=False).label.mean()
        if sorted(set(aggregated.date))!=dates:
            raise ContractError('Historical industry labels do not cover the replay')
        result[horizon] = aggregated.rename(columns={'industry':'code'})
    return result,digest


def evaluate(variant):
    dates, horizons, reference, items, industry = STATE
    kind, source = items[variant]
    started = process_time()
    if kind == 'market':
        results = {h:market_result(source,dates,ref) for h,ref in reference.items()}
    elif kind == 'categorical':
        results = {h:categorical_result(part,source,dates) for h,part in horizons.items()}
    elif kind == 'stock':
        results = {h:stock_result(part,source,dates) for h,part in horizons.items()}
    else:
        raw = pd.to_numeric(source,errors='raise')
        years = sorted({key[0][:4] for key in raw.index})
        results = {h:stock_result(part,raw,dates,min_names=5) for h,part in industry.items()}
        results['coverage'] = dict(rows=len(raw),valid=int(raw.notna().sum()),years=years,
                                   days=len(set(raw.index.get_level_values('date'))))
    return variant,results,process_time()-started


def gather(account, dates, inventory):
    parts = {}
    bounds = {}
    candidates = {row['variant_id']: row for row in inventory['candidates']}

    def consume(path, signed, columns):
        scope, = {candidates[key]['scope'] for key in columns}
        keys = {'stock':['date','code'],'industry':['date','industry'],'market':['date']}[scope]
        layout = pq.read_schema(path).names
        market_key = ['market'] if 'market' in layout else []
        frame = read_period(path,list(dict.fromkeys([*keys,*market_key,*sorted(set(columns.values()))])),
                            first='2024-01-02',last=dates[-1]).to_pandas()
        if market_key:
            frame = frame.loc[frame.market.eq('sse')].copy()
        frame['date'] = frame.date.astype(str).str[:10]
        if 'code' in frame:
            frame['code'] = frame.code.astype(str).str.zfill(6)
        for vid,col in columns.items():
            bounds.setdefault(vid,set()).update(frame.date.unique())
        frame = frame.loc[frame.date.isin(dates)].set_index(keys,verify_integrity=True)
        for vid,col in columns.items():
            parts.setdefault(vid,[]).append(frame[col])

    audit = native_audit(inventory,account,include_test=True,market='sse',consume=consume)
    items = {}
    for vid, frames in parts.items():
        if vid in audit['failures']:
            continue
        row = candidates[vid]
        kind = 'categorical' if row['type']=='categorical' else row['scope']
        source = pd.concat(frames,verify_integrity=True)
        items[vid] = (kind,source)
    return items,audit,bounds


def run(args):
    global STATE
    started = monotonic()
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if revision != args.revision or Path.home().name != args.account:
        raise ContractError('Execution revision or account differs')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    cfg = json.loads((EVIDENCE/'ledger-config.json').read_bytes())
    dates = schedule_inputs()[0]
    inventory = metadata()
    if args.variant:
        inventory['candidates'] = [row for row in inventory['candidates'] if row['variant_id'] in args.variant]
    inventory['signed_sources'] = signed_sources(inventory,include_test=True,market='sse')
    with TemporaryDirectory(prefix=f'{args.account}-sse-candidate-diag-') as hot:
        horizons, preparation, carry = load_labels(args.account,Path(hot),cfg,dates)
        items,audit,bounds = gather(args.account,dates,inventory)
        industries, industry_sha = ({},None)
        if any(kind=='industry' for kind,_ in items.values()):
            industries,industry_sha = industry_labels(args.account,Path(hot),dates,horizons)
        STATE = dates,horizons,daily_reference(horizons),items,industries
        prepared = monotonic()-started
        if items and args.workers > 1:
            with ProcessPoolExecutor(max_workers=args.workers,mp_context=multiprocessing.get_context('fork')) as pool:
                rows = list(pool.map(evaluate,items))
        else:
            rows = [evaluate(item) for item in items]
    tags = {key:kind for key,(kind,_) in items.items()}
    output = dict(schema='sse-candidate-diagnostics-v1',account=args.account,revision=revision,dates=dates,
        preparation_sha256=preparation,carry_sha256=carry,industry_sha256=industry_sha,
        sources=audit, input_days={k:len(v) for k,v in bounds.items()},
        variants={key:dict(kind=tags[key],results=result) for key,result,_ in rows},
        workers=args.workers,elapsed=monotonic()-started,input_seconds=prepared,
        worker_cpu_seconds=sum(cpu for _,_,cpu in rows))
    packed = gzip.compress(json.dumps(json_safe(output),separators=(',',':'),allow_nan=False).encode(),mtime=0)
    part = args.output.with_name(args.output.name+'.writing')
    with part.open('xb') as stream:
        stream.write(packed)
    part.replace(args.output)
    print(json.dumps(dict(dates=len(dates),evaluated=len(rows),source_faults=len(audit['failures']),
                          bytes=len(packed),sha256=sha256(packed).hexdigest(),elapsed=output['elapsed'])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--account',choices=('wangly','wenjie'),required=True)
    parser.add_argument('--revision',required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--workers',type=int,default=16,choices=(1,4,8,16))
    parser.add_argument('--variant',action='append')
    args = parser.parse_args()
    if not args.output.is_absolute() or args.output.parent.parent != Path('/tmp') or args.output.exists():
        parser.error('Use a new file inside a task-specific /tmp directory')
    run(args)


if __name__ == '__main__':
    main()
