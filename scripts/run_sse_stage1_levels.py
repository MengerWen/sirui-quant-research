"""Bounded four-level SSE reconstruction and native/adapted final-book checks."""
from __future__ import annotations
import argparse
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor,ProcessPoolExecutor
import contextlib
from dataclasses import asdict
import json
import io
import hashlib
import multiprocessing
from pathlib import Path
import threading
import time
import numpy as np
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import Budget, RUN, OLD, SAMPLE, TABLES, bounded, collect, universe, write, sha
from algobench.cancel_phase_panel import WINDOW
from algobench.sse_channel_sequence import ChannelSequenceIndex,EQUITY_CLOCK
from algobench.sse_channel_effect import SSEEventDistanceOption
from algobench.sse_order_flow import sse_to_szse_tables
from snapshot.io import TABLE_COLUMNS
from snapshot.events import build_event_stream
from snapshot.orderbook import OrderBook
from snapshot.sse_orderbook import SSEOrderBook

FLOW={t:tuple(c for c in TABLE_COLUMNS[t] if c!='received_time') for t in TABLES}
INDEX={}
EVENT_DISTANCE_OPTIONS={}
MANIFEST_CACHE={}
PAGE_CACHE=OrderedDict()
PAGE_CACHE_LIMIT=512<<20
ANCHORS=['600000','600036','600519','600666','601318','601398','603288','605499','688041','688256','688599','688981']


def excluded_batches(codes,excluded):
    """Ranges may span unused codes, but never previously collected stocks."""
    bins={}
    exclusions=np.array(sorted(excluded))
    for code in sorted(codes):
        if code in excluded:continue
        bucket=int(np.searchsorted(exclusions,code))
        bins.setdefault(bucket,[]).append(code)
    return list(bins.values())


def fetch_full_market(concurrency):
    day='2026-06-30';out=RUN/'level4-raw';out.mkdir(parents=True,exist_ok=True)
    sample=json.loads(SAMPLE.read_text())['codes'];codes=universe(day).code.tolist()
    groups=excluded_batches(codes,set(sample));budget=Budget();budget.install('level4-full-flow')
    start=time.perf_counter();real_slot=bounded.query_slot
    semaphore=threading.BoundedSemaphore(concurrency)
    @contextlib.contextmanager
    def scoped_slot():
        with semaphore:yield
    def table_job(table):
        files=json.loads((RUN/f'integrity/contrast-raw-{day}/{table}-complete.json').read_text())['files']
        for i,g in enumerate(groups):
            root=out/f'group-{i:03}'
            collect(day,root,FLOW,selected=g,all_codes=False,selected_page_width=40,tables=(table,))
            files+=json.loads((root/f'{table}-complete.json').read_text())['files']
        write(out/f'{table}-complete.json',dict(date=day,fields=list(FLOW[table]),files=files))
    # The existing account lock excludes other processes for the whole batch.
    # Only these explicitly authorized XSHG lanes share its ownership.
    with real_slot():
        bounded.query_slot=scoped_slot
        try:
            with ThreadPoolExecutor(max_workers=concurrency) as pool:list(pool.map(table_job,TABLES))
        finally:bounded.query_slot=real_slot
    write(out/'receipt.json',dict(date=day,concurrency=concurrency,seconds=time.perf_counter()-start,
        reused_stocks=sample,new_stocks=len(codes)-len(sample),budget=budget.value,fields=FLOW))


def read_batch(root,codes,verified):
    frames={}
    for table in TABLES:
        key=str(root/f'{table}-complete.json')
        if key not in MANIFEST_CACHE:MANIFEST_CACHE[key]=json.loads(Path(key).read_text())
        manifest=MANIFEST_CACHE[key]
        parts=[]
        for item in manifest['files']:
            if not any(item['code_range'][0]<=c<=item['code_range'][1] for c in codes):continue
            path=item['path']
            if path not in PAGE_CACHE:
                data=Path(path).read_bytes()
                if hashlib.sha256(data).hexdigest()!=item['sha256']:raise ValueError('full-flow source hash differs')
                f=pd.read_parquet(io.BytesIO(data))
                PAGE_CACHE[path]=(f,int(f.memory_usage(deep=True).sum()))
                while sum(v[1] for v in PAGE_CACHE.values())>PAGE_CACHE_LIMIT and len(PAGE_CACHE)>1:PAGE_CACHE.popitem(last=False)
                verified.add(path)
            f=PAGE_CACHE[path][0];PAGE_CACHE.move_to_end(path)
            parts.append(f.loc[f.code.astype(str).isin(codes)])
        frames[table]=pd.concat(parts,ignore_index=True) if parts else pd.DataFrame(columns=manifest['fields'])
    return frames


def check_book(raw,adapted):
    native=SSEOrderBook()
    for row in build_event_stream(*(raw[t] for t in TABLES)).rename(columns={'evtype':'etype','price_i':'price_tick'}).itertuples(index=False):native.apply_source_event(row)
    szse=OrderBook(strict=True)
    for row in build_event_stream(adapted.order,adapted.trade,adapted.cancel).itertuples(index=False):
        if row.evtype=='order':szse.apply_order(row.order_id,row.side,row.price_i,row.qty,row.ord_type)
        elif row.evtype=='trade':szse.apply_trade(row.bid_id,row.ask_id,row.qty)
        else:szse.apply_cancel(row.order_id,row.qty)
    return szse.bid_book==native.bid_book and szse.ask_book==native.ask_book


def stock_job(job):
    day,code,raw,observe,market=job;started=time.perf_counter()
    row=dict(date=day,code=code,exchange=market,status='ok',source_rows=sum(len(f) for f in raw.values()),
        input_dataframe_bytes=sum(int(f.memory_usage(deep=True).sum()) for f in raw.values()))
    nonempty=[f for f in raw.values() if len(f)]
    if not nonempty:
        return dict(row,status='no_messages',reconstruction_seconds=0,adapt_seconds=0,book_seconds=0,observation_seconds=0,total_seconds=time.perf_counter()-started)
    channels=pd.concat([f.channel_no for f in nonempty]).unique()
    if len(channels)!=1:return dict(row,status='unknown',reason='multiple_channels')
    channel=int(channels[0]);row['channel_no']=channel
    try:
        if market=='XSHG':
            before=time.perf_counter();adapted=sse_to_szse_tables(*(raw[t] for t in TABLES),window_spec=WINDOW,clock=EQUITY_CLOCK,channel_index=INDEX[day][channel])
            row.update(adapted.diagnostics);row['adapt_seconds']=time.perf_counter()-before
            row['reconstruction_seconds']=adapted.diagnostics['phase_seconds']['reconstruction']
            row['table_adaptation_seconds']=adapted.diagnostics['phase_seconds']['table_adaptation']
            row['sequence_mapping_seconds']=adapted.diagnostics['phase_seconds']['sequence_mapping'];before=time.perf_counter()
            row['book_equal']=check_book(raw,adapted);row['book_seconds']=time.perf_counter()-before
            if not row['book_equal']:row.update(status='unknown',reason='native_adapted_book_mismatch')
            for table in ('order','trade'):
                prices=pd.to_numeric(raw[table].price,errors='coerce').to_numpy()
                finite=prices[np.isfinite(prices)&(prices>0)]
                row[table+'_off_cent_grid']=int(np.count_nonzero(abs(finite*100-np.rint(finite*100))>1e-6))
            for t,f in raw.items():
                if not np.isin(f.seq.to_numpy(np.int64),INDEX[day][channel].observed).all():raise ValueError('full-flow channel projection differs')
            row['channel_projection_equal']=True
            frames={t:getattr(adapted,t) for t in TABLES}
        else:
            frames=raw;row.update(adapt_seconds=0,reconstruction_seconds=0,book_seconds=0)
        times=pd.to_datetime(raw['trade'].data_time)
        row['window_trades']=int((times.ge(day+' 09:30:00')&times.lt(day+' 09:35:00')).sum())
        if observe and row['status']=='ok':
            before=time.perf_counter()
            from sse_stage1_observations import observe_stock
            row.update(observe_stock(day,code,frames,raw if market=='XSHG' else None,INDEX.get(day,{}).get(channel)))
            option=EVENT_DISTANCE_OPTIONS.get(day,{}).get(channel)
            if option is not None:
                row['theta_events_raw__median']=row['theta_events__median']
                row['theta_events__median']*=option.kappa
                row['event_distance_option']=option.identity
            row['observation_seconds']=time.perf_counter()-before
        else:row['observation_seconds']=0
    except Exception as exc:
        row.update(status='unknown',reason=type(exc).__name__,exception_category=str(exc).split(':',1)[0][:120])
    row['total_seconds']=time.perf_counter()-started
    return row


def run_level(level,workers,observe=False,market='XSHG',kappa_history=None):
    global INDEX,EVENT_DISTANCE_OPTIONS
    start=time.perf_counter();sample=json.loads(SAMPLE.read_text())['codes'];days=['2026-06-30']
    if level==1:codes=['600000']
    elif level==2:codes=ANCHORS
    elif level==3:codes=sample;days=['2024-01-02','2026-06-30']
    else:codes=universe('2026-06-30',market).code.tolist()
    tag=(f'level{level}' if market=='XSHG' else 'XSHE-R10')+('-observations' if observe else '-reconstruction')
    if kappa_history is not None:tag+='-causal-kappa'
    out=RUN/tag;out.mkdir(parents=True,exist_ok=True);index_start=time.perf_counter()
    if market=='XSHG':
        INDEX={d:{ch:ChannelSequenceIndex.load(RUN/f'integrity/equity-{d}-channel-{ch}.npz',expected_clock=EQUITY_CLOCK) for ch in range(1,7)} for d in days}
    EVENT_DISTANCE_OPTIONS={}
    if kappa_history is not None:
        if market!='XSHG' or not observe:raise ValueError('causal SSE kappa is a distance-observation option')
        from build_sse_stage1_features import calendar
        feature=json.loads((RUN/'features/feature-manifest.json').read_text())
        history_sha=sha(kappa_history);counts=pd.read_parquet(kappa_history)
        if sha(kappa_history)!=history_sha:raise ValueError('causal SSE kappa source changed while loading')
        trading_calendar=calendar(feature)
        EVENT_DISTANCE_OPTIONS={d:{ch:SSEEventDistanceOption.from_history(counts,d,ch,trading_calendar,history_sha)
            for ch in range(1,7)} for d in days}
    if observe:
        from sse_stage1_observations import observe_stock,v2_profiles
        if market=='XSHG':
            for day in days:v2_profiles(day)
    index_seconds=time.perf_counter()-index_start
    rows=[];verified=set();read_seconds=0;source_identity=[]
    with ProcessPoolExecutor(max_workers=workers,mp_context=multiprocessing.get_context('fork')) as pool:
        for day in days:
            root=OLD/'szse-input' if market=='XSHE' else RUN/'level4-raw' if level==4 else RUN/f'integrity/contrast-raw-{day}'
            source_identity.extend(dict(date=day,table=t,path=str(root/f'{t}-complete.json'),sha256=sha(root/f'{t}-complete.json')) for t in TABLES)
            for pos in range(0,len(codes),24):
                chosen=codes[pos:pos+24];before=time.perf_counter();frames=read_batch(root,chosen,verified);read_seconds+=time.perf_counter()-before
                jobs=[(day,c,{t:frames[t].loc[frames[t].code.astype(str).eq(c)].copy() for t in TABLES},observe,market) for c in chosen]
                batch=list(pool.map(stock_job,jobs,chunksize=1))
                rows.extend(batch)
                if observe:
                    pd.DataFrame(batch).to_parquet(out/(day+f'-batch-{pos//24:04}.parquet'),index=False)
                else:
                    for row in batch:write(out/(day+'-'+row['code']+'.json'),row)
                print(json.dumps(dict(stage=tag,date=day,completed=len(rows),total=len(codes)*len(days),ok=sum(r['status']=='ok' for r in rows))),flush=True)
    frame=pd.DataFrame(rows);frame.to_parquet(out/'panel.parquet',index=False)
    write(out/'manifest.json',dict(stage=tag,stock_days=len(rows),workers=workers,seconds=time.perf_counter()-start,
        cached_read_seconds=read_seconds,channel_index_seconds=index_seconds,status_counts=frame.status.value_counts().to_dict(),
        sums={c:float(frame[c].sum()) for c in ['source_rows','input_dataframe_bytes','adapt_seconds','reconstruction_seconds',
            'sequence_mapping_seconds','table_adaptation_seconds','book_seconds','observation_seconds','total_seconds'] if c in frame},
        source_files_verified=len(verified),panel_sha256=sha(out/'panel.parquet'),scientific_sha256=sha(Path(__file__)),budget=Budget().value,
        event_distance_options={d:{ch:option.identity for ch,option in channels.items()} for d,channels in EVENT_DISTANCE_OPTIONS.items()},
        source_identity=source_identity))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--level',type=int,choices=[1,2,3,4],required=True)
    p.add_argument('--workers',type=int,default=1);p.add_argument('--sql-concurrency',type=int,default=1)
    p.add_argument('--fetch',action='store_true');p.add_argument('--observe',action='store_true');p.add_argument('--szse-cache',action='store_true')
    p.add_argument('--sse-kappa-history',type=Path,help='causal six-channel history parquet; excludes current-day values')
    a=p.parse_args()
    if not 1<=a.sql_concurrency<=3:raise ValueError('SSE SQL concurrency must be in 1..3')
    if a.sse_kappa_history is not None and (a.szse_cache or not a.observe):
        raise ValueError('causal SSE kappa requires XSHG distance observations')
    if a.fetch:
        if a.level!=4 or a.szse_cache:raise ValueError('new queries only for authorized XSHG level4')
        fetch_full_market(a.sql_concurrency)
    run_level(a.level,a.workers,a.observe,'XSHE' if a.szse_cache else 'XSHG',a.sse_kappa_history)
