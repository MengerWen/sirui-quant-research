"""固定 cohort 上的沪市独立采样及 f26/f27 方法研究；禁止新增 SQL。"""
from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import tempfile
import time
import traceback

import verify_sse_calibration_pilot as pilot

a, np, pd = pilot.a, pilot.np, pilot.pd
REPO = Path(__file__).resolve().parents[1]
SSE_DATES = ('2024-10-08','2025-07-01','2026-06-30')
SZSE_DATES = ('2024-07-01','2024-10-08')
CONFIG = None
CONFIG_SHA = None
ROOT = HOT = None
DAY = None
TABLES = GROUPS = CLOCKS = PHASES = None


def load_config(path):
    raw=Path(path).read_bytes()
    config=json.loads(raw)
    if (config['schema_version']!='sse-marketability-f26-bounded-research-v1'
            or tuple(config['sse_dates'])!=SSE_DATES or tuple(config['szse_dates'])!=SZSE_DATES
            or config['sse_max_stock_days']!=72 or config['szse_max_stock_days']!=16
            or config['sse_per_board']!=12 or config['szse_per_day']!=8
            or config['doris_queries']!=0 or config['formal_601_days_started']
            or config['formal_factor_production_started']
            or config['intended_use']!='engineering_method_research_only'):
        raise ValueError('bounded research configuration differs from the authorized scope')
    return config,hashlib.sha256(raw).hexdigest()


def stratified_codes(counts, *, market):
    """按事件量固定分层与重股，身份并列按代码；不消费任何评分。"""
    counts=counts.sort_index()
    ranked=counts.sort_values(kind='stable')
    if ranked.index.has_duplicates or not np.isfinite(ranked.to_numpy()).all() or (ranked<0).any():
        raise ValueError('invalid cohort event inventory')
    if market=='XSHG':
        result=[]
        for star in (False,True):
            group=ranked.loc[ranked.index.str.startswith('688')==star]
            codes=list(group.index)
            chosen=list(reversed(codes[-2:]))
            if not codes:
                continue
            positions=np.linspace(0,len(codes)-1,min(10,len(codes)),dtype=int)
            boundaries=[0,*[(int(x)+int(y))//2+1 for x,y in zip(positions,positions[1:])],len(codes)]
            for i,position in enumerate(positions):
                candidates=codes[position:boundaries[i+1]]+codes[boundaries[i]:position]
                candidate=next((c for c in candidates if c not in chosen),None)
                if candidate is not None:
                    chosen.append(candidate)
            result.extend(chosen)
        if len(result)>24:
            raise AssertionError('SSE cohort exceeds the stock-day cap')
    elif market=='XSHE':
        result=[]
        for growth in (False,True):
            board=ranked.loc[ranked.index.str.startswith('30')==growth]
            if len(board): result.append(str(board.index[-1]))
        if '300187' in ranked.index and '300187' not in result:
            result.append('300187')
        remaining=min(8,len(ranked))-len(result)
        for positions in np.array_split(np.arange(len(ranked)),max(remaining,1)):
            if not len(positions) or len(result)>=8: continue
            middle=len(positions)//2
            candidates=list(positions[middle:])+list(positions[:middle])
            candidate=next((str(ranked.index[i]) for i in candidates if ranked.index[i] not in result),None)
            if candidate is not None: result.append(candidate)
    else:
        raise ValueError('unknown cohort market')
    return sorted(result,key=lambda c:(-int(counts[c]),c))


def prohibit_queries():
    import snapshot.bounded_page_io as bounded
    def forbidden(*args,**kwargs):
        raise RuntimeError('bounded method research prohibits all new Doris queries')
    bounded._read_one=forbidden


def read_sse_day(day, *, clocks=False):
    global DAY,TABLES,GROUPS,CLOCKS,PHASES
    DAY=day
    a.DAY=day
    shared=day=='2026-06-30'
    a.HOT=Path(CONFIG['sse_hot_reference']) if shared else HOT
    TABLES,paths,source=a.read_sse_tables()
    if source['audit_sha256']!=CONFIG['source_audit_sha256']:
        raise ValueError('SSE source audit differs from the fixed configuration')
    GROUPS={name:frame.groupby('code',sort=False).indices for name,frame in TABLES.items()}
    counts=pd.concat([f.groupby('code',sort=False).size() for f in TABLES.values()],axis=1).fillna(0).sum(axis=1)
    counts=counts.loc[counts.index.str.startswith(('600','601','603','605','688'))]
    phases,errors=pilot.read_projection(Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r3-20261022'),'q1',day)
    if errors: raise ValueError('certified phase source differs: '+str(errors))
    PHASES=a.phase_statuses(phases,counts.index)
    if any(not v.present for v in PHASES.values()):
        raise ValueError('SSE cohort population lacks certified phase status')
    if clocks:
        if shared:
            from algobench.sse_channel_sequence import ChannelSequenceIndex,EQUITY_CLOCK
            CLOCKS={c:ChannelSequenceIndex.load(Path(CONFIG['sse_clock_reference'])/f'equity-{day}-channel-{c}.npz',
                expected_clock=EQUITY_CLOCK) for c in range(1,7)}
            for index in CLOCKS.values():
                if index.day!=day or index.input_sha256!=a.digest(source['shards']):
                    raise ValueError('cached channel axis has another source')
        else:
            CLOCKS,_=a.channel_indices(TABLES,input_sha256=a.digest(source['shards']))
    return counts,source,paths,shared


def release_sse_day(paths,shared):
    global TABLES,GROUPS,CLOCKS,PHASES
    TABLES,GROUPS,CLOCKS,PHASES={}, {}, {}, {}
    a.CLOCK_TABLES={}
    a.reclaim_worker_memory()
    if not shared:
        from certify_sse_native_replay_r2 import remove_day
        remove_day(HOT/DAY,paths,ROOT/'cleanup'/f'{STAGE}-{DAY}',write_receipt=pilot.save)


def read_szse_day(day):
    """只读已认证原缓存；不初始化旧 R19 引擎或读取历史因子基线。"""
    from algobench.audits.server_inputs import load_raw,sha
    sources={}
    tables={}
    base=Path(CONFIG['szse_raw_root'])/day
    for name in ('order','trade','cancel'):
        path=base/(name+'-complete.json')
        document=json.loads(path.read_text())
        if document['date']!=day or document['market']!='XSHE':
            raise ValueError('SZSE cache date or market differs')
        tables[name]=load_raw(base,name)
        if not pd.to_datetime(tables[name].data_time).dt.strftime('%Y-%m-%d').eq(day).all():
            raise ValueError('SZSE source contains another date')
        tables[name]['code']=a.normalized_native_codes(tables[name].code)
        sources[name]=dict(manifest_path=str(path),manifest_sha256=sha(path),
            files=[{k:r[k] for k in ('path','sha256','bytes')} for r in document['files']])
    counts=pd.concat([f.groupby('code',sort=False).size() for f in tables.values()],axis=1).fillna(0).sum(axis=1)
    counts=counts.loc[counts.index.str.startswith(('00','30'))]
    return tables,counts,sources


def inventory():
    rows=[]
    for day in SSE_DATES:
        counts,source,paths,shared=read_sse_day(day)
        excluded={code:'certified_phase' for code,status in PHASES.items() if status.excluded}
        eligible=counts.loc[~counts.index.isin(excluded)]
        chosen=stratified_codes(eligible,market='XSHG')
        row=dict(market='XSHG',date=day,codes=chosen,phase_exclusions=excluded,source=source,
            population=[dict(code=str(c),events=int(n)) for c,n in counts.items()])
        rows.append(row)
        pilot.save(ROOT/f'inventory-XSHG-{day}.json',row)
        release_sse_day(paths,shared)
    for day in SZSE_DATES:
        tables,counts,source=read_szse_day(day)
        row=dict(market='XSHE',date=day,codes=stratified_codes(counts,market='XSHE'),source=source,
                 population=[dict(code=str(c),events=int(n)) for c,n in counts.items()])
        rows.append(row)
        pilot.save(ROOT/f'inventory-XSHE-{day}.json',row)
        del tables
        a.reclaim_worker_memory()
    payload=dict(schema_version='sse-marketability-f26-frozen-cohort-v1',config_sha256=CONFIG_SHA,
        revision=a.revision(),selection='event_count_strata_plus_heavy_before_scores',cohorts=rows,
        sse_stock_days=sum(len(r['codes']) for r in rows if r['market']=='XSHG'),
        szse_stock_days=sum(len(r['codes']) for r in rows if r['market']=='XSHE'),
        research_factor_evaluations=0,doris_queries=0)
    if payload['sse_stock_days']>72 or payload['szse_stock_days']>16:
        raise ValueError('frozen cohort exceeds the authorized cap')
    pilot.save(ROOT/'cohort.json',payload)
    return {k:payload[k] for k in ('sse_stock_days','szse_stock_days')}


def frozen_cohort():
    publication=pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    cohort,sha=publication.read_json(ROOT/'cohort.json',with_sha256=True)
    if (cohort['config_sha256']!=CONFIG_SHA or cohort['sse_stock_days']>72 or cohort['szse_stock_days']>16):
        raise ValueError('frozen cohort identity or authorized bounds differ')
    return cohort,sha


def public_input(code, *, projection=False):
    raw=[TABLES[n].iloc[GROUPS[n].get(code,[])].copy() for n in ('order','trade','cancel')]
    for frame in raw:
        for name in ('data_time','received_time'):
            if name in frame: frame[name]=pd.to_datetime(frame[name],format='mixed')
    events=a.build_event_stream(*raw)
    events=events.loc[events.ts.lt(DAY+' 09:35:00')].drop_duplicates([n for n in events if n!='received_ts'])
    events=events.sort_values(['channel_no','seq'],kind='stable').reset_index(drop=True)
    events['event_pos']=np.arange(len(events),dtype=np.int64)
    if events.channel_no.nunique()!=1: raise ValueError('stock lacks a unique certified channel')
    return a.build_public_input(events,window_spec=pilot.SPEC,
        channel_index=CLOCKS[int(events.channel_no.iloc[0])],phase=PHASES[code],calibration_projection=projection)


def marketability_worker(code):
    started,cpu=time.perf_counter(),time.process_time()
    try:
        from algobench.formal_public_marketability_calibration import collect_public_marketability
        value,diagnostic=public_input(code,projection=True)
        quote=pilot.resolve_quote_tick_metadata(date=DAY,code=code,exchange='XSHG')
        sample=collect_public_marketability(value,window_spec=pilot.SPEC,quote=quote)
        from sse_marketability_diagnostics import CandidateMarketabilityDiagnostics
        candidate=CandidateMarketabilityDiagnostics(value,quote)
        reference=pilot.collect_kernels(value,window_spec=pilot.SPEC,quote=quote,
            config=pilot.kernel_config(marketability_method='bbo-reference-v1'),diagnostic_sinks=(candidate,))
        result=dict(code=code,status='passed',sample=sample.summary,support=sample.support,
                    input_handoff=diagnostic['input_handoff'],candidate_diagnostics=candidate.result,
                    candidate_reference=reference)
    except Exception as error:
        result=dict(code=code,status='error',error=str(error),traceback=traceback.format_exc(limit=8))
    result.update(worker_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)
    return result


def marketability():
    cohort,cohort_sha=frozen_cohort()
    all_rows=[]; timings=[]; arrays={}
    for row in cohort['cohorts']:
        if row['market']!='XSHG': continue
        counts,source,paths,shared=read_sse_day(row['date'],clocks=True)
        if source!=row['source']: raise ValueError('SSE sampling source differs from frozen cohort')
        records,timing=pilot.checked_pool(marketability_worker,row['codes'],workers=16)
        timings.append(dict(date=DAY,**timing))
        for result in records:
            run=result.pop('support')
            key=DAY+'__'+result['code']
            arrays[key+'__values']=run.values; arrays[key+'__weights']=run.weights
        all_rows.extend(records)
        pilot.save(ROOT/f'marketability-{DAY}.json',dict(records=records,timing=timing))
        release_sse_day(paths,shared)
    from calibrate_kernel_scales import calibrate_hierarchical_kernel_scales
    config=pilot.kernel_config()
    order_config=replace(config,scale_contract={k:v for k,v in config.scale_contract.items() if config.source_kind(k)=='public_order'})
    fit=calibrate_hierarchical_kernel_scales([r['sample'] for r in all_rows],config=order_config,expected_dates=SSE_DATES)
    local=HOT/'bounded-marketability-supports.npz'
    np.savez_compressed(local,**arrays)
    with np.load(local,allow_pickle=False) as archive:
        if set(archive.files)!=set(arrays) or any(not np.array_equal(archive[k],v) for k,v in arrays.items()):
            raise ValueError('bounded order supports do not restore exactly')
    target=ROOT/local.name
    publication=pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    support_sha=pilot.publish_file(local,target,object_publication=publication,prepare_parent=False)
    if publication.readback_sha256(target)!=support_sha:
        raise ValueError('bounded order support persistent SHA differs')
    with tempfile.TemporaryDirectory(prefix='bounded-support-restore-',dir=HOT) as temporary:
        restored=Path(temporary)/local.name
        publication.stage_verified(target,restored,expected_sha256=support_sha,maximum_bytes=local.stat().st_size)
        with np.load(restored,allow_pickle=False) as archive:
            if set(archive.files)!=set(arrays) or any(not np.array_equal(archive[k],v) for k,v in arrays.items()):
                raise ValueError('persisted bounded order support inventory or values differ')
    result=dict(schema_version='sse-public-entry-bounded-research-v1',cohort_sha256=cohort_sha,
        config_sha256=CONFIG_SHA,revision=a.revision(),records=all_rows,timings=timings,
        scales={k:v.as_serializable() for k,v in fit.scales.items()},date_medians=fit.date_medians,
        support=dict(path=str(target),sha256=support_sha,bytes=local.stat().st_size,arrays=len(arrays)),
        intended_use=CONFIG['intended_use'],formal_601_days_started=False,
        formal_factor_production_started=False,engineering_calibration_runs=0,research_factor_evaluations=0,doris_queries=0)
    pilot.save(ROOT/'marketability-summary.json',result)
    local.unlink()
    return dict(stock_days=len(all_rows),scales=result['scales'])


def main():
    global CONFIG,CONFIG_SHA,ROOT,HOT,STAGE
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage',required=True,choices=('inventory','marketability'))
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--hot',type=Path,required=True)
    parser.add_argument('--expected-revision',required=True)
    args=parser.parse_args()
    if os.name!='posix' or os.getuid()!=1005 or a.revision()!=args.expected_revision:
        raise ValueError('research requires wenjie and the exact published revision')
    CONFIG,CONFIG_SHA=load_config(args.config)
    ROOT,HOT,STAGE=args.root,args.hot,args.stage
    if (not str(ROOT).startswith('/home/wenjie/hdd-store/outputs/sirui/sse-marketability-f26-research-20261025/')
            or not str(HOT).startswith('/tmp/wenjie-sse-marketability-f26-research-20261025-') or HOT.is_symlink()):
        raise ValueError('research paths differ from the task namespace')
    HOT.mkdir(parents=True,exist_ok=True)
    if HOT.stat().st_uid!=os.getuid(): raise ValueError('research hot directory owner differs')
    pilot.ROOT=ROOT
    pilot.CONTROL_STAGING_ROOT=Path('/home/wenjie/.local/state/sirui/sse-marketability-f26-research-20261025/control-staging')
    prohibit_queries()
    publication=pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    marker=ROOT/('cohort.json' if STAGE=='inventory' else 'marketability-summary.json')
    if publication.read_json(marker,optional=True) is not None:
        raise ValueError('research stage is already committed; use its immutable result')
    before=a.scope_sample()
    result=inventory() if STAGE=='inventory' else marketability()
    after=a.scope_sample()
    pilot.save(ROOT/(STAGE+'-execution.json'),dict(stage=STAGE,result=result,revision=a.revision(),
        config_sha256=CONFIG_SHA,scope_before=before,scope_after=after,
        intended_use=CONFIG['intended_use'],formal_601_days_started=False,
        formal_factor_production_started=False,engineering_calibration_runs=0,research_factor_evaluations=0,doris_queries=0))
    print(json.dumps(pilot.cleaned(result),ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
