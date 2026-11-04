"""V3：按日恢复的683日对手价标签、容量和来源覆盖报告。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import asdict
from datetime import datetime, timezone
import gc
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import traceback

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa

import measure_szse344_quotes as shared
import prepare_szse344_labels as b4
import prepare_szse344_model_inputs as sources
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.factor_candidates_batch1c import lagged_float_a_market_cap
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_contract import load_contract, immutable_json
from algobench.ml.szse344_quotes import WINDOWS, iter_snapshot_summaries, minute_capacity, build_quote_labels
from algobench.ml.szse344_runtime import sha256
from cleanup_s3_retired_trials import client

REPO = sources.REPO
TASK = 'szse344-quotes-v3-20261104-01a1a0ce'
CONTROL = Path('/home/wangly/.local/state/sirui')/TASK
HOT = Path('/tmp/wangly-'+TASK)
OUTPUT = Path('/home/wangly/hdd-store/outputs/sirui')/TASK
PERSISTENT_LIMIT, CONTROL_LIMIT, HOT_LIMIT = 2<<30, 128<<20, 8<<30
DISPATCH_MEMORY = 80<<30
DAY_PAYLOAD_LIMIT, DAY_RECEIPT_LIMIT = 9<<18, 256<<10
_CONTEXT = None
_SCIENCE = None
_REVISION = None


def configure():
    shared.TASK, shared.CONTROL, shared.HOT, shared.OUTPUT = TASK, CONTROL, HOT, OUTPUT
    shared.PERSISTENT_LIMIT, shared.CONTROL_LIMIT, shared.HOT_LIMIT = PERSISTENT_LIMIT+(64<<20), CONTROL_LIMIT, HOT_LIMIT
    sources.HOT = HOT
    pa.set_cpu_count(1); pa.set_io_thread_count(1)


def split_dates(dates):
    config = load_contract().config
    dev = [d for d in dates if config['development'][0] <= d <= config['development'][1]]
    remaining = [d for d in dates if d not in set(dev)]
    if dates != sorted(set(dates)) or len(dates) != 683 or len(dev) != 425 or len(remaining) != 258:
        raise ContractError('V3必须完整覆盖425+258日')
    load_contract().folds(dates)
    return dev, remaining


def size_bands(values):
    """P20/P40/P60/P80为右闭边界；等值不拆分，未知单列。"""
    values = pd.to_numeric(values, errors='raise')
    valid = np.isfinite(values) & values.gt(0)
    bands = pd.Series('missing', index=values.index)
    edges = np.quantile(values.loc[valid], [.2,.4,.6,.8]) if valid.any() else np.array([])
    if valid.any():
        bands.loc[valid] = ['Q'+str(i+1) for i in np.searchsorted(edges, values.loc[valid], side='left')]
    return bands


def capitalization(context):
    started = time.monotonic()
    parts = [sources.read_frame(r, columns=['date','code','close','circulation_a'])
             for r in context['l1_manifest']['files']]
    raw = pd.concat(parts, ignore_index=True); del parts
    if raw.duplicated(['code','date']).any():
        raise ContractError('已签收市值来源有重复股票日')
    dates = context['l1_manifest']['days']
    result = []
    for code, frame in raw.groupby('code', sort=True):
        grid = frame.set_index('date').reindex(dates)
        values = lagged_float_a_market_cap(grid).reindex(context['features']['dates'])
        result.append(pd.Series(values.to_numpy(), index=values.index, name=code))
    wide = pd.concat(result, axis=1)
    del raw, result; gc.collect()
    return wide, dict(source_manifest_sha256=sources.L1_MANIFEST_SHA,
        implementation='algobench.factor_candidates_batch1c.lagged_float_a_market_cap',
        trading_grid_sha256=logical_hash(dates),wall_seconds=time.monotonic()-started,
        cells=int(wide.size), resident_bytes=int(wide.memory_usage(index=True,deep=True).sum()))


def publish(path, relative):
    target = OUTPUT/relative
    objects = client('wangly'); pub = ObjectPublication.for_path(target)
    if objects.absent(target.relative_to('/home/wangly/hdd-store').as_posix()):
        pub.upload(path,target)
    digest = sha256(path)
    if pub.readback_sha256(target) != digest:
        raise ContractError('不可变V3对象字节不同：'+relative)
    return dict(path=str(target),sha256=digest,bytes=path.stat().st_size)


def verify_receipt(row, science, dates, readback):
    if row['science_hash'] != science or row['date'] not in dates or not row['complete']:
        raise ContractError('日收据科学身份或覆盖不同')
    if set(row['artifacts']) != {'windows','m10','morning','close'}:
        raise ContractError('日收据工件不完整')
    for artifact in row['artifacts'].values():
        if not Path(artifact['path']).is_relative_to(OUTPUT):
            raise ContractError('日收据工件越出V3规范根')
        if readback(artifact) != artifact['sha256']:
            raise ContractError('已签收日工件损坏')
    return row


def discover(science, dates):
    started = time.monotonic(); objects = client('wangly')
    inventory = sources.listing(objects, OUTPUT.relative_to('/home/wangly/hdd-store').as_posix()+'/',page_size=100)
    if sum(r['bytes'] for r in inventory) > PERSISTENT_LIMIT:
        raise ContractError('V3在途及已签收对象总量超预算')
    records = [r for r in inventory if '/receipts/' in r['key'] and r['key'].endswith('.json')]
    def check(record):
        path = Path('/home/wangly/hdd-store')/record['key']
        row, digest = ObjectPublication.for_path(path).read_json(path,with_sha256=True)
        verify_receipt(row,science,dates,lambda a:ObjectPublication.for_path(a['path']).readback_sha256(Path(a['path'])))
        return row,dict(path=str(path),sha256=digest,bytes=record['bytes'])
    with ThreadPoolExecutor(max_workers=8) as pool:
        checked = list(pool.map(check,records))
    chosen = {}
    for row, receipt in sorted(checked,key=lambda pair:(pair[0]['date'],pair[1]['path'])):
        old = chosen.get(row['date'])
        if old and scientific_payload(old['row']) != scientific_payload(row):
            raise ContractError('同一科学身份的重复日输出不同')
        chosen.setdefault(row['date'],dict(row=row,receipt=receipt))
    return chosen,dict(wall_seconds=time.monotonic()-started,objects=len(inventory),
        bytes=sum(r['bytes'] for r in inventory),signed_receipts=len(records),verified_days=len(chosen),
        receipt_prefix_dates={prefix:sorted(row['date'] for row,receipt in checked
            if Path(receipt['path']).name.startswith(prefix+'-'))
            for prefix in ('b01','b04','b08','b14','prod')},
        missing=[d for d in dates if d not in chosen],covered_credit_bytes=0)


def scientific_payload(row):
    return {k:v['sha256'] for k,v in row['artifacts'].items()}


def recover_receipt(source, science, context):
    """完整回读已完成的日记录及载荷，补齐规范收据，不重算科学结果。"""
    source=Path(source)
    if source.is_relative_to(OUTPUT):
        row,digest=ObjectPublication.for_path(source).read_json(source,with_sha256=True)
    elif any(source.resolve().is_relative_to(root.resolve()) for root in (HOT,CONTROL)) and not source.is_symlink():
        if source.stat().st_size>DAY_RECEIPT_LIMIT:raise ContractError('待恢复日记录超预算')
        row=json.loads(source.read_text());digest=sha256(source)
    else:raise ContractError('待恢复日记录越出任务根')
    verify_receipt(row,science,context['features']['dates'],
        lambda a:ObjectPublication.for_path(a['path']).readback_sha256(Path(a['path'])))
    feature=next(r for r in context['features']['days'] if r['date']==row['date'])
    previous,receipt_sha=shared.read_b4_json('receipts/labels-'+row['date']+'.json')
    if row['code_sha256']!=feature['code_sha256'] or row['b4_receipt_sha256']!=receipt_sha:
        raise ContractError('待恢复日记录直接依赖不同')
    parts=Path(row['artifacts']['windows']['path']).relative_to(OUTPUT).parts
    if len(parts)!=4 or parts[0]!='days' or parts[2]!=row['date']:
        raise ContractError('待恢复日载荷布局不同')
    prefix=parts[1]
    if prefix not in {'b01','b04','b08','b14','prod'}:raise ContractError('待恢复日执行分片未知')
    target=CONTROL/'receipts'/(prefix+'-'+row['date']+'.json')
    immutable_json(target,row);record=publish(target,'receipts/'+target.name)
    return dict(source=str(source),source_sha256=digest,receipt=record,date=row['date'])


def worker_init(science, revision):
    global _CONTEXT, _SCIENCE, _REVISION
    configure(); _CONTEXT = shared.load_quote_sources(); _SCIENCE = science; _REVISION = revision


def comparisons(labels, old, windows):
    result=[]; prices=windows.loc[windows.window.eq('entry')].set_index('code').mid_mean
    for horizon, frame in labels.items():
        previous=old[horizon].set_index('code').reindex(frame.code)
        valid=frame.label_valid.to_numpy() & previous.label_valid.fillna(False).to_numpy(bool)
        vwap=previous.raw_return.to_numpy(float); mid=frame.mid_return.to_numpy(float)
        valid &= np.isfinite(mid) & np.isfinite(vwap)
        n=int(valid.sum()); correlation=None
        if n>1 and np.std(mid[valid])>0 and np.std(vwap[valid])>0:
            correlation=float(np.corrcoef(mid[valid],vwap[valid])[0,1])
        price=prices.reindex(frame.code).to_numpy(float); bands=[]
        for low,high in zip((0,5,10,20,50,100),(5,10,20,50,100,np.inf)):
            keep=frame.label_valid.to_numpy() & (price>=low) & (price<high)
            bands.append(dict(price_band=f'[{low:g},{high:g})',
                counterparty_minus_mid_bp=shared.distribution((frame.raw_return-frame.mid_return).to_numpy()[keep]*1e4)))
        result.append(dict(horizon=horizon,both_valid=n,mid_vwap_correlation=correlation,
            mid_minus_vwap_bp=shared.distribution((mid-vwap)[valid]*1e4),by_price=bands))
    return result


def audit_day(day, codes, reference, windows, labels, cap):
    cap=cap.reindex(codes); bands=size_bands(cap)
    band_frame=pd.DataFrame(dict(code=codes,market_cap=cap.to_numpy(),size_band=bands.to_numpy()))
    capacity=[]
    for (window,band), group in windows.merge(band_frame,on='code',validate='many_to_one').groupby(['window','size_band']):
        capacity.append(dict(window=window,size_band=band,stocks=len(group),
            market_cap=shared.distribution(group.market_cap),
            **{column:shared.distribution(group[column]) for column in
               ('window_turnover','bid_qty_mean','ask_qty_mean','bid_notional_mean','ask_notional_mean')}))
    reasons=[]
    for horizon, frame in labels.items():
        if ((~frame.label_valid)&frame.exclusion_reason.fillna('').eq('')).any():
            raise ContractError('无效标签缺排除原因')
        reasons.append(dict(date=day,horizon=horizon,stocks=len(codes),valid=int(frame.label_valid.sum()),
            exclusions=frame.loc[~frame.label_valid,'exclusion_reason'].value_counts().to_dict(),
            no_long=int(frame.no_long.sum()),no_short=int(frame.no_short.sum()),
            new_listing=int(frame.new_listing.fillna(False).sum()),delisting=int(frame.delisting.fillna(False).sum())))
    active=set(reference.loc[~reference.halted,'code']); gaps=[]; impacts=[]
    for window, group in windows.groupby('window'):
        selected=group.loc[group.code.isin(active)]
        for r in selected.loc[~selected.start_quote_present].itertuples():
            required=(pd.Timestamp(day+' '+WINDOWS[window][0])-pd.Timestamp(day+' 09:25:00')).total_seconds()
            if not r.start_search_complete or r.lookback_queried_seconds<required:
                raise ContractError('非停牌缺起点但未搜至09:25')
            gaps.append(dict(code=r.code,window=window,queried_seconds=r.lookback_queried_seconds))
        impacts.append(dict(window=window,active_stocks=len(selected),
            affected_stocks=int((selected.no_bid_seconds.gt(0)|selected.no_ask_seconds.gt(0)).sum()),
            mean_no_bid_fraction=float((selected.no_bid_seconds/selected.window_seconds).mean()),
            mean_no_ask_fraction=float((selected.no_ask_seconds/selected.window_seconds).mean()),
            both_missing_stocks=int(selected.both_missing_seconds.gt(0).sum()),
            both_missing_seconds=float(selected.both_missing_seconds.sum())))
    gaps_with_trades=windows.loc[windows.snapshot_count.eq(0)&windows.minute_traded_rows.gt(0),
        ['code','window','window_volume','window_turnover']].to_dict('records')
    return dict(label_audit=reasons,capacity=capacity,missing_start_cases=gaps,
                traded_without_snapshot=gaps_with_trades,quote_impacts=impacts)


def produce_day(task):
    day,prefix,cap=task; started=time.monotonic(); cpu=time.process_time()
    receipt_path=CONTROL/'receipts'/(prefix+'-'+day+'.json')
    if receipt_path.exists():
        row=json.loads(receipt_path.read_text())
        verify_receipt(row,_SCIENCE,_CONTEXT['features']['dates'],
            lambda a:ObjectPublication.for_path(a['path']).readback_sha256(Path(a['path'])))
        return dict(row=row,receipt=publish(receipt_path,'receipts/'+receipt_path.name))
    codes,reference,receipt_sha=shared.prepare_quote_day(day,_CONTEXT)
    all_ref=reference.set_index('code').reindex(codes).rename_axis('code').reset_index()
    telemetry=[]; backfill=[]; fetch=time.monotonic()
    pieces=list(iter_snapshot_summaries(day,codes,all_ref,parser_threads=1,
        telemetry_sink=lambda x:telemetry.append(asdict(x)),backfill_sink=backfill.append))
    fetch=time.monotonic()-fetch
    windows=pd.concat(pieces,ignore_index=True); del pieces
    known=reference.code.tolist()
    bars,minute_origins=b4.minute_day(day,known)
    windows=windows.merge(minute_capacity(bars,codes,day=day),
                          on=['date','code','window'],validate='one_to_one').sort_values(['code','window']).reset_index(drop=True)
    del bars
    labels=build_quote_labels(windows.loc[windows.code.isin(known)],reference,known,day=day)
    for frame in labels.values():
        frame['delisting']=reference.set_index('code').delisting.reindex(frame.code).to_numpy(bool)
    labels=b4.complete_label_universe(labels,codes,day=day)
    receipt,current_sha=shared.read_b4_json('receipts/labels-'+day+'.json')
    if current_sha!=receipt_sha:raise ContractError('日内B4收据发生变化')
    old={h:sources.read_frame({**r,'path':r.get('persistent_path',r['path'])},columns=['code','label_valid','raw_return'])
         for h,r in receipt['artifacts'].items()}
    audit=audit_day(day,codes,reference,windows,labels,cap)
    audit['comparison']=comparisons(labels,old,windows)
    artifacts={}
    with TemporaryDirectory(prefix=prefix+'-'+day+'-',dir=HOT) as temporary:
        payloads=[]
        for name,frame in dict(windows=windows,**labels).items():
            path=Path(temporary)/(name+'.parquet');frame.to_parquet(path,index=False,compression='zstd')
            pd.testing.assert_frame_equal(pd.read_parquet(path),frame,check_exact=True)
            payloads.append((name,path))
        if sum(path.stat().st_size for name,path in payloads)>DAY_PAYLOAD_LIMIT:
            raise ContractError('单日标签和汇总超过预留包络')
        for name,path in payloads:
            artifacts[name]=publish(path,f'days/{prefix}/{day}/{name}.parquet')
    row=dict(schema='szse344-quote-day-v1',date=day,complete=True,science_hash=_SCIENCE,
        revision=_REVISION,code_sha256=logical_hash(codes),b4_receipt_sha256=receipt_sha,
        artifacts=artifacts,telemetry=telemetry,backfill=backfill,**audit,
        minute_sources=minute_origins,minute_imports={k:v.identity for k,v in sources._sources.items()},
        snapshot_wall_seconds=fetch,wall_seconds=time.monotonic()-started,cpu_seconds=time.process_time()-cpu,
        worker_pid=os.getpid(),parser_threads=1,raw_snapshot_persisted=False)
    immutable_json(receipt_path,row)
    if receipt_path.stat().st_size>DAY_RECEIPT_LIMIT:raise ContractError('单日审计超过256KiB包络')
    published=publish(receipt_path,'receipts/'+receipt_path.name)
    return dict(row=row,receipt=published)


def health(monitor):
    row=monitor.sample()
    if row['memory_current_bytes']>=DISPATCH_MEMORY or any(row['memory_events'].get(k,0) for k in ('max','oom','oom_kill')):
        raise ContractError('V3内存准入线或事件停止')
    if sum(p.stat().st_size for p in CONTROL.rglob('*') if p.is_file())>CONTROL_LIMIT:
        raise ContractError('V3控制根超预算')
    return row


def batch(days,workers,prefix,caps,science,revision,monitor,on_result):
    before=health(monitor); started=time.monotonic(); iterator=iter(days); completed=0
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('spawn'),
                             initializer=worker_init,initargs=(science,revision)) as pool:
        pending={}
        def submit():
            day=next(iterator,None)
            if day is not None:pending[pool.submit(produce_day,(day,prefix,caps.loc[day]))]=day
        for _ in range(min(workers,len(days))):submit()
        try:
            while pending:
                done,_=wait(pending,timeout=10,return_when=FIRST_COMPLETED)
                health(monitor)
                for future in done:
                    day=pending.pop(future); result=future.result();on_result(result);completed+=1
                    sources.emit('v3_day',date=day,prefix=prefix,completed=completed,total=len(days),workers=workers,
                        seconds=result['row']['wall_seconds'])
                    submit()
        except BaseException:
            durable_json(CONTROL/('failure-'+datetime.now(timezone.utc).strftime('%H%M%S')+'.json'),
                dict(prefix=prefix,failed_day=locals().get('day'),pending=list(pending.values()),traceback=traceback.format_exc()))
            for future in pending:future.cancel()
            raise
    last=health(monitor); wall=time.monotonic()-started
    return dict(workers=workers,dates=days,days=len(days),wall_seconds=wall,
        throughput_days_per_second=len(days)/wall if wall else 0.,cpu_seconds=last['cpu_seconds']-before['cpu_seconds'],
        effective_cores=(last['cpu_seconds']-before['cpu_seconds'])/wall if wall else 0.,
        memory_peak_bytes=last['memory_peak_bytes'])


def write_document(name,value):
    path=CONTROL/name;immutable_json(path,value)
    return publish(path,name)


def run(revision, receipt_sources=()):
    configure()
    if os.getuid()!=1007 or subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=revision:
        raise ContractError('V3账户或执行版本不同')
    (HOT/'reads').mkdir(parents=True,exist_ok=True);(CONTROL/'receipts').mkdir(parents=True,exist_ok=True)
    run_id=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
    admitted=shared.admission(); durable_json(CONTROL/('admission-'+run_id+'.json'),admitted)
    context=shared.load_quote_sources();dates=context['features']['dates'];dev,remaining=split_dates(dates)
    science=dict(schema='szse344-quote-science-v1',sources=context['identity'],
        minute_sources=sources.SOURCE_SPECS,windows=WINDOWS,quantile_policy='right_closed_p20_p40_p60_p80_equal_values_together',
        raw_snapshot_persisted=False,files={str(p.relative_to(REPO)):sha256(p) for p in
        (REPO/'因子/algobench/src/algobench/ml/szse344_quotes.py',
         REPO/'因子/algobench/src/algobench/factor_candidates_batch1c.py')})
    science_hash=logical_hash(science)
    recovered=[recover_receipt(path,science_hash,context) for path in receipt_sources]
    if recovered:durable_json(CONTROL/('recovered-receipts-'+run_id+'.json'),recovered)
    selected,recovery=discover(science_hash,dates)
    durable_json(CONTROL/('recovery-'+run_id+'.json'),recovery)
    if len(selected)==683 and not client('wangly').absent((OUTPUT/'summary.json').relative_to('/home/wangly/hdd-store').as_posix()):
        summary,digest=ObjectPublication.for_path(OUTPUT).read_json(OUTPUT/'summary.json',with_sha256=True)
        if not summary['complete'] or summary['science_hash']!=science_hash:raise ContractError('全期汇总身份不同')
        sources.emit('v3_already_complete',summary_sha256=digest,recovery=recovery)
        return
    monitor=shared.Monitor();monitor.sample();monitor.thread.start(); stages=[]
    try:
        caps,cap_info=capitalization(context)
        durable_json(CONTROL/'capitalization.json',cap_info)
        benchmark_path=CONTROL/'benchmark.json'
        benchmark_state=CONTROL/'benchmark-state.json'
        def accept(result):
            day=result['row']['date'];old=selected.get(day)
            if old and scientific_payload(old['row'])!=scientific_payload(result['row']):
                raise ContractError('并行度改变了科学输出：'+day)
            selected.setdefault(day,result)
            durable_json(CONTROL/'progress.json',dict(science_hash=science_hash,complete_dates=sorted(selected),
                development_completed=sum(d in selected for d in dev),remaining_completed=sum(d in selected for d in remaining)))
        if not benchmark_path.exists():
            state=json.loads(benchmark_state.read_text()) if benchmark_state.exists() else dict(science_hash=science_hash,benchmarks=[])
            if state['science_hash']!=science_hash:raise ContractError('并行测速恢复身份不同')
            benchmark=state['benchmarks']
            for workers in (1,4,8,14):
                if any(row['workers']==workers for row in benchmark):continue
                if any(s['external_tasks'] for s in monitor.samples):
                    raise ContractError('并行度扩大前观察到其他活动任务，保留断点待核对资源')
                prefix=f'b{workers:02}'; expected=dev[:1] if workers==1 else dev[:14]
                previous=set(recovery['receipt_prefix_dates'].get(prefix,[]))
                todo=[day for day in expected if day not in previous]
                measured_batch=batch(todo,workers,prefix,caps,science_hash,revision,monitor,accept)
                measured_batch.update(comparable_complete_batch=not previous,resumed_dates=sorted(previous))
                benchmark.append(measured_batch);durable_json(benchmark_state,state)
            candidates=[r for r in benchmark if r['workers']>1 and r['comparable_complete_batch']]
            if not candidates:raise ContractError('中断的测速批次不能作为完整吞吐，需核对有界补测')
            fastest=max(candidates,key=lambda row:row['throughput_days_per_second'])
            measured=dict(science_hash=science_hash,benchmarks=benchmark,selected_workers=fastest['workers'],
                compared_payloads_exact=True,projected_683_seconds=683/fastest['throughput_days_per_second'],
                projected_425_seconds=425/fastest['throughput_days_per_second'])
            write_document('benchmark.json',measured)
        else:
            measured=json.loads(benchmark_path.read_text())
            if measured['science_hash']!=science_hash:raise ContractError('并行测速科学身份不同')
        workers=measured['selected_workers']
        for phase,expected in (('development',dev),('remaining',remaining)):
            todo=[d for d in expected if d not in selected]
            if phase=='remaining' and not all(d in selected for d in dev):raise ContractError('Development尚未完整签收')
            admitted=shared.admission(); durable_json(CONTROL/('admission-'+phase+'-'+run_id+'.json'),admitted)
            stage=batch(todo,workers,'prod',caps,science_hash,revision,monitor,accept)
            stage.update(phase=phase,expected_days=len(expected),resumed_days=len(expected)-len(todo));stages.append(stage)
            if not all(d in selected for d in expected):raise ContractError('阶段日期有缺口')
            write_document(phase+'.json',dict(complete=True,science_hash=science_hash,dates=expected,
                days=[selected[d]['receipt'] for d in expected]))
        final,recheck=discover(science_hash,dates)
        if sorted(final)!=dates:raise ContractError('全期恢复回读有日期缺口')
        collection=dict(schema='szse344-quotes-labels-v2-collection-v1',complete=True,
            science=science,science_hash=science_hash,dates=dates,development=dev,remaining=remaining,
            days=[dict(date=d,receipt=selected[d]['receipt'],artifacts=selected[d]['row']['artifacts']) for d in dates],
            feature_source=dict(path=str(sources.OUTPUT/'features.json'),sha256=context['identity']['features_sha256']),
            contract_publication=False,training_started=False)
        collection_record=write_document('collection.json',collection)
        summary=dict(complete=True,revision=revision,collection=collection_record,science_hash=science_hash,
            recovery=recovery,final_verification=recheck,capitalization=cap_info,benchmark=measured,stages=stages,
            daily_labels=[r for d in dates for r in selected[d]['row']['label_audit']],
            traded_without_snapshot=[dict(date=d,**r) for d in dates for r in selected[d]['row']['traded_without_snapshot']],
            missing_start_cases=[dict(date=d,**r) for d in dates for r in selected[d]['row']['missing_start_cases']],
            quote_impacts=[dict(date=d,**r) for d in dates for r in selected[d]['row']['quote_impacts']],
            daily_comparisons=[dict(date=d,**r) for d in dates for r in selected[d]['row']['comparison']],
            daily_capacity=[dict(date=d,**r) for d in dates for r in selected[d]['row']['capacity']],
            retained_payload_bytes=recheck['bytes'])
        record=write_document('summary.json',summary)
        sources.emit('v3_complete',collection=collection_record,summary=record)
    finally:
        monitor.stop.set();monitor.thread.join();monitor.sample()
        resources=dict(first=monitor.samples[0],last=monitor.samples[-1],samples=len(monitor.samples),stages=stages)
        durable_json(CONTROL/('run-'+run_id+'.json'),resources)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--revision',required=True)
    parser.add_argument('--recover-receipt',action='append',default=[])
    args=parser.parse_args();run(args.revision,args.recover_receipt)


if __name__=='__main__':main()
