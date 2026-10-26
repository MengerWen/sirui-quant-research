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
MARKET = None
SOURCE_IDENTITY = None
CHANNEL_ENDS = {}
SZSE_COMPLETE = None
PREFIX_CACHED = {}


def load_config(path):
    raw=Path(path).read_bytes()
    config=json.loads(raw)
    if config.get('schema_version')=='pre-factor-method-checks-v3' and (
            config.get('stages')!=['cluster-adjacent','special-lane']
            or config.get('special_lane_full_market_dates')!=list(SZSE_DATES)
            or config.get('full_scoring_max_stock_days')!=16):
        raise ValueError('method checks v3 exceed the authorized stage or scoring inventory')
    if (config['schema_version'] not in ('sse-marketability-f26-bounded-research-v1','pre-factor-method-checks-v2','pre-factor-method-checks-v3')
            or tuple(config['sse_dates'])!=SSE_DATES or tuple(config['szse_dates'])!=SZSE_DATES
            or config['sse_max_stock_days']!=72 or config['szse_max_stock_days']!=16
            or config['sse_per_board']!=12 or config['szse_per_day']!=8
            or config['doris_queries']!=0 or config['formal_601_days_started']
            or config['formal_factor_production_started']
            or config['intended_use']!='engineering_method_research_only'):
        raise ValueError('bounded research configuration differs from the authorized scope')
    if config['schema_version'] in ('pre-factor-method-checks-v2','pre-factor-method-checks-v3'):
        if (config.get('cohort_sha256')!='1f8e798bf0cbb1ed0e3274787925642ca832f5b5ade2f61615fc1ad5cd4492a5'
                or config.get('cohort_config_sha256')!='b93fca07449219a7f92c252baf2e19a476b69a861ccf731673a3d145820cf25f'
                or config.get('cluster_observation')!='strict_lt_fixed_3.11_seconds'
                or config.get('null_permutations')!=(0 if config['schema_version'].endswith('v3') else 20)
                or config['persistent_max_bytes']>1024**3 or config['diagnostics_max_bytes']>128*1024**2
                or config['hot_max_bytes']>4*1024**3):
            raise ValueError('method checks differ from the frozen method or storage bounds')
        baseline=json.loads((REPO/'因子/algobench/configs/sse_marketability_f26_research_v1.json').read_text(encoding='utf-8'))
        for key in ('sse_reference','szse_reference','definition_constants','source_audit_sha256',
                    'sse_hot_reference','sse_clock_reference','szse_raw_root'):
            if config[key]!=baseline[key]:
                raise ValueError('method checks alter a frozen input or parameter: '+key)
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
    global DAY,TABLES,GROUPS,CLOCKS,PHASES,CHANNEL_ENDS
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
                if (index.day!=day or index.input_sha256!=a.digest(source['shards'])
                        or index.completeness['cutoff_exclusive']!=day+' 09:35:00'):
                    raise ValueError('cached channel axis has another source')
        else:
            CLOCKS,_=a.channel_indices(TABLES,input_sha256=a.digest(source['shards']))
        timestamps=[]
        for frame in TABLES.values():
            stamps=pd.to_datetime(frame.data_time,format='mixed')
            selected=stamps.lt(day+' 09:35:00')
            timestamps.append(stamps.loc[selected].groupby(frame.loc[selected,'channel_no']).max())
        last_ts=pd.concat(timestamps).groupby(level=0).max()
        CHANNEL_ENDS={int(channel):dict(last_ts=pd.Timestamp(stamp)) for channel,stamp in last_ts.items()}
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
        if (document['date']!=day or document['market']!='XSHE'
                or document.get('cutoff_exclusive')!=day+' 09:35:00'
                or document.get('components')!=[[1,9999],[300000,399999]]):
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
    current=CONFIG['schema_version'] in ('pre-factor-method-checks-v2','pre-factor-method-checks-v3')
    path=Path(CONFIG['cohort_reference']) if current else ROOT/'cohort.json'
    cohort,sha=publication.read_json(path,with_sha256=True)
    expected_config=CONFIG['cohort_config_sha256'] if current else CONFIG_SHA
    if (cohort['config_sha256']!=expected_config or cohort['sse_stock_days']>72 or cohort['szse_stock_days']>16
            or current and sha!=CONFIG['cohort_sha256']):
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
        formal_factor_production_started=False,engineering_calibration_runs=1,research_factor_evaluations=0,doris_queries=0)
    pilot.save(ROOT/'marketability-summary.json',result)
    local.unlink()
    return dict(stock_days=len(all_rows),scales=result['scales'])


def stock_inputs_without_baselines(code):
    """旧回环只复用取数/回放接线，不初始化历史引擎或读取因子基线。"""
    common=a.common
    raw=[common.TABLES[name].iloc[common.INDICES[name].get(code,[])] for name in ('order','trade','cancel')]
    raw=[frame.loc[pd.to_datetime(frame.data_time,format='mixed').lt(DAY+' 09:35:00')]
         for frame in raw]
    from algobench.szse_replay import ReplayPlan
    from algobench.sse_visible_v3 import public_order_facts
    events=common.events_from_tables(*raw,common.CONFIG,continuous_only=False,passthrough_vendor_side=True)
    plan=ReplayPlan.from_tables(*raw,day=DAY,cancel_classification=a.source.REPLAY.cancel_classification,
        terminal_closure=a.source.REPLAY.terminal_closure).with_channel_closures(common.CLOSURES)
    facts=public_order_facts(plan,raw[1])
    return raw,events,plan,facts,{}


def prepare_szse_native_day(day,tables):
    global DAY
    DAY=day;a.DAY=day;a.HOT=HOT
    common=a.common
    from algobench.config import load_config as bench_config
    from algobench.replay_options import ReplayOptions,CUTOFF_REPLAY
    common.DAY=day;common.WINDOW=replace(pilot.SPEC,market='XSHE')
    common.CONFIG=bench_config(REPO/'因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml')
    common.TABLES=tables
    common.INDICES={name:frame.groupby('code',sort=False).indices for name,frame in tables.items()}
    common.CLOSURES=common.closure_evidence([tables[n] for n in ('order','trade','cancel')])
    a.source.REPLAY=ReplayOptions(CUTOFF_REPLAY,True)
    a.source.stock_inputs=stock_inputs_without_baselines
    codes=sorted(code for code in common.INDICES['order'] if code.startswith(('00','30')))
    return codes


def prepare_szse_cluster_day(day,tables,source):
    global CHANNEL_ENDS
    codes=prepare_szse_native_day(day,tables)
    bases=(600000,601000,603000,605000)
    if len(codes)>4000: raise ValueError('public channel mapping exceeds its certified code space')
    a.FAKE={code:str(bases[i//1000]+i%1000) for i,code in enumerate(codes)}
    parts={name:[] for name in ('order','trade','cancel')}
    def consume(row):
        if row['status']!='completed': raise ValueError('SZSE public channel publication failed')
        for name,frame in zip(parts,row['frames']): parts[name].append(frame)
    _,publication_timing=a.pool_run(a.publication,codes,budget=1200,consume=consume,max_workers=16)
    frames={name:pd.concat(values,ignore_index=True) for name,values in parts.items()}
    a.Q,clock_timing=a.channel_indices(frames,input_sha256=a.digest(source))
    CHANNEL_ENDS={}
    for channel in sorted(set().union(*(set(frame.channel_no) for frame in tables.values()))):
        rows=pd.concat([frame.loc[frame.channel_no.eq(channel),['seq','data_time']] for frame in tables.values()],ignore_index=True)
        rows=rows.loc[pd.to_datetime(rows.data_time,format='mixed').lt(day+' 09:35:00')]
        if not len(rows): continue
        CHANNEL_ENDS[int(channel)]=dict(S=int(rows.seq.max()),last_ts=pd.Timestamp(pd.to_datetime(rows.data_time,format='mixed').max()))
    del parts,frames
    a.reclaim_worker_memory()
    return dict(publication=publication_timing,clock=clock_timing,
        full_axis_publication_stocks=len(codes),sample_axis_compression=False)


def observation_source(value,*,axis,channel,diagnostic=None):
    from algobench.formal_cluster_observation import ClusterObservationSource
    ordered=value.events.sort_values('seq',kind='stable')
    time_proven=pd.to_datetime(ordered.ts).is_monotonic_increasing if len(ordered) else False
    if MARKET=='XSHG':
        index=CLOCKS[channel]
        last=int(index.map_sequence(np.asarray([index.observed[-1]],dtype=np.int64))[0])
        clock_identity=a.digest(index.identity)
        last_ts=CHANNEL_ENDS[channel]['last_ts']
        initial_proven=bool(diagnostic['input_handoff']['input_qualified'])
    else:
        index=a.Q[channel]
        last=(CHANNEL_ENDS[channel]['S'] if axis=='S' else
              int(index.map_sequence(np.asarray([index.observed[-1]],dtype=np.int64))[0]))
        clock_identity=(a.digest(dict(kind='szse_original_channel_sequence',source=SOURCE_IDENTITY,channel=channel))
                        if axis=='S' else a.digest(index.identity))
        last_ts=CHANNEL_ENDS[channel]['last_ts']
        initial_proven=a.source.REPLAY.version=='szse-matching-episodes-v7'
    if index.completeness['cutoff_exclusive']!=DAY+' 09:35:00':
        raise ValueError('observation clock completeness ends at another cutoff')
    return ClusterObservationSource(a.digest(SOURCE_IDENTITY),clock_identity,True,
        bool(value.event_prestate.attrs.get('source_event_order_proven',False)),bool(time_proven),
        bool(initial_proven),last,last_ts,'materialized')


def cluster_worker(code):
    started,cpu=time.perf_counter(),time.process_time()
    counter=dict(evaluations=0)
    try:
        from sse_cluster_diagnostics import analyze_input
        if MARKET=='XSHG':
            value,diagnostic=public_input(code,projection=False)
            complete=pd.Series(True,index=pd.Index(value.lifecycle.order_id,name='order_id'))
            inputs={'Q':value};window=pilot.SPEC
            channel=int(value.lifecycle.channel_no.iloc[0])
        else:
            s,h,q,_,plan,facts,_,reconstruction,_,diagnostic=a.loop_inputs(code)
            inputs={'S':s,'Q':q};window=a.common.WINDOW
            complete=facts.complete
            channel=int(s.lifecycle.channel_no.iloc[0])
        reports={};vectors={};certs=[];edges=[];groups=[]
        for axis,value in inputs.items():
            source=observation_source(value,axis=axis,channel=channel,diagnostic=diagnostic)
            reference=CONFIG['sse_reference' if MARKET=='XSHG' else 'szse_reference']
            item=analyze_input(value,kernels=reference['parameters'],constants=CONFIG['definition_constants'],
                window_spec=window,initial_complete=complete,source=source,evaluation_counter=counter)
            item['report']['source_evidence']={**source.__dict__,'last_observed_ts':str(source.last_observed_ts)}
            reports[axis]=item['report']
            vectors.update({axis+'__'+key:array for key,array in item['vectors'].items()})
            for name,target in (('certificates',certs),('edges',edges),('groups',groups)):
                frame=item[name].copy();frame.attrs={}
                frame['date']=DAY;frame['code']=code;frame['axis']=axis
                target.append(frame)
        if MARKET=='XSHE' and reports['S']['node_semantic_sha256']!=reports['Q']['node_semantic_sha256']:
            raise ValueError('S/Q node facts differ beyond their declared message axes')
        result=dict(code=code,status='passed',market=MARKET,date=DAY,reports=reports,vectors=vectors,
            certificates=pd.concat(certs,ignore_index=True),edges=pd.concat(edges,ignore_index=True),
            groups=pd.concat(groups,ignore_index=True),research_factor_evaluations=counter['evaluations'])
    except Exception as error:
        result=dict(code=code,status='error',market=MARKET,date=DAY,error=str(error),
            traceback=traceback.format_exc(limit=10),research_factor_evaluations=counter['evaluations'])
    result.update(worker_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)
    return result


def publish_cluster_day(records,market,day,timing):
    publication=pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    arrays={record['code']+'__'+key:value for record in records for key,value in record['vectors'].items()}
    inventory=[]
    name=f'cluster-{market}-{day}'
    with tempfile.TemporaryDirectory(prefix=name+'-',dir=HOT) as temporary:
        local=Path(temporary)
        path=local/(name+'.npz');np.savez_compressed(path,**arrays)
        for kind in ('certificates','edges','groups'):
            frame=pd.concat([record[kind] for record in records],ignore_index=True)
            frame.attrs={}
            frame.to_parquet(local/(name+'-'+kind+'.parquet'),index=False,compression='zstd')
        total=sum(p.stat().st_size for p in local.iterdir())
        if total>CONFIG['diagnostics_max_bytes']//5:
            raise ValueError('cluster day exceeds its share of the bounded diagnostic budget')
        for path in sorted(local.iterdir()):
            target=ROOT/path.name
            sha=pilot.publish_file(path,target,object_publication=publication,prepare_parent=False)
            restore=local/('restored-'+path.name)
            publication.stage_verified(target,restore,expected_sha256=sha,maximum_bytes=path.stat().st_size)
            if path.suffix=='.npz':
                with np.load(restore,allow_pickle=False) as stored:
                    if set(stored.files)!=set(arrays) or any(not np.array_equal(stored[k],v,equal_nan=True) for k,v in arrays.items()):
                        raise ValueError('persisted cluster vectors or inventory differ')
            else:
                pd.testing.assert_frame_equal(pd.read_parquet(path),pd.read_parquet(restore),check_exact=True)
            restore.unlink()
            inventory.append(dict(path=str(target),sha256=sha,bytes=path.stat().st_size,
                full_readback=True,semantic_restore=True))
    result=dict(market=market,date=day,config_sha256=CONFIG_SHA,source_sha256=a.digest(SOURCE_IDENTITY),
        records=[{k:v for k,v in row.items() if k not in
        ('vectors','certificates','edges','groups')} for row in records],timing=timing,artifacts=inventory,
        research_factor_evaluations=sum(r['research_factor_evaluations'] for r in records))
    pilot.save(ROOT/(name+'.json'),result)
    return result


def cluster():
    global MARKET,SOURCE_IDENTITY
    cohort,cohort_sha=frozen_cohort()
    publication=pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    days=[];evaluations=0
    for row in cohort['cohorts']:
        MARKET=row['market']
        existing=publication.read_json(ROOT/f'cluster-{MARKET}-{row["date"]}.json',optional=True)
        if existing is not None:
            if (existing.get('config_sha256')!=CONFIG_SHA or existing.get('source_sha256')!=a.digest(row['source'])
                    or {r['code'] for r in existing['records']}!=set(row['codes'])
                    or any(r['status']!='passed' for r in existing['records'])):
                raise ValueError('retained cluster day has another source, configuration or cohort')
            days.append(existing);evaluations+=existing['research_factor_evaluations']
            continue
        pilot.PHASE='cluster-'+MARKET+'-'+row['date']
        if MARKET=='XSHG':
            counts,source,paths,shared=read_sse_day(row['date'],clocks=True)
            if {c:'certified_phase' for c,p in PHASES.items() if p.excluded}!=row['phase_exclusions']:
                raise ValueError('certified phase inventory changed after cohort freeze')
            prep=None
        else:
            tables,counts,source=read_szse_day(row['date'])
            prep=prepare_szse_cluster_day(row['date'],tables,source)
        if source!=row['source']: raise ValueError('cluster source differs from the frozen cohort')
        SOURCE_IDENTITY=source
        records,timing=a.pool_run(cluster_worker,row['codes'],budget=1200,max_workers=16)
        records=sorted(records,key=lambda r:r['code'])
        if {r['code'] for r in records}!=set(row['codes']) or timing['budget_incomplete']:
            raise ValueError('cluster stage did not complete the frozen stock inventory')
        if any(r['status']=='error' for r in records):
            pilot.save(ROOT/f'cluster-failure-{MARKET}-{row["date"]}-{a.revision()[:8]}.json',dict(
                records=[{k:v for k,v in r.items() if k not in ('vectors','certificates','edges','groups')} for r in records],
                timing=timing,research_factor_evaluations=sum(r['research_factor_evaluations'] for r in records),
                config_sha256=CONFIG_SHA,revision=a.revision()))
            raise ValueError('cluster source or scoring errors: '+str([r.get('error') for r in records if r['status']=='error']))
        result=publish_cluster_day(records,MARKET,row['date'],timing)
        result['preparation']=prep
        days.append(result);evaluations+=result['research_factor_evaluations']
        del records
        if MARKET=='XSHG': release_sse_day(paths,shared)
        else:
            a.common.TABLES={};a.common.INDICES={};a.common.CLOSURES=None;a.Q={}
            del tables
            a.reclaim_worker_memory()
    result=dict(schema_version='sse-f26-f27-bounded-diagnostics-v1',cohort_sha256=cohort_sha,
        config_sha256=CONFIG_SHA,revision=a.revision(),days=days,research_factor_evaluations=evaluations,
        intended_use=CONFIG['intended_use'],formal_601_days_started=False,formal_factor_production_started=False,
        engineering_calibration_runs=0,doris_queries=0)
    pilot.save(ROOT/'cluster-summary.json',result)
    return dict(stock_days=cohort['sse_stock_days']+cohort['szse_stock_days'],research_factor_evaluations=evaluations)


def diagnose():
    from sse_cluster_diagnostics import compare_vectors,VARIANTS
    publication=pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    summary=publication.read_json(ROOT/'cluster-summary.json')
    collections={}
    for day in summary['days']:
        inventory=next(item for item in day['artifacts'] if item['path'].endswith('.npz'))
        with tempfile.TemporaryDirectory(prefix='diagnostic-read-',dir=HOT) as temporary:
            path=Path(temporary)/'vectors.npz'
            publication.stage_verified(inventory['path'],path,expected_sha256=inventory['sha256'],maximum_bytes=inventory['bytes'])
            with np.load(path,allow_pickle=False) as archive:
                for row in sorted(day['records'],key=lambda r:r['code']):
                    code=row['code']
                    for axis in sorted(row['reports']):
                        prefix=code+'__'+axis+'__'
                        ids=archive[prefix+'order_id'];order=np.argsort(ids,kind='stable')
                        vectors={key[len(prefix):]:archive[key][order] for key in archive.files if key.startswith(prefix)}
                        collections.setdefault((day['market'],axis),[]).append(vectors)
    comparisons={}
    for (market,axis),cases in collections.items():
        output={};ids=np.arange(sum(len(c['order_id']) for c in cases),dtype=np.int64)
        for factor in ('f26','f27'):
            output[factor]={}
            left=np.concatenate([c['baseline__'+factor+'__score'] for c in cases])
            native=np.concatenate([c['baseline__'+factor+'__native'] for c in cases])
            extended=np.concatenate([c['baseline__'+factor+'__extended'] for c in cases])
            output[factor]['observation_extension']=compare_vectors(left,left,native,extended,ids)
            for name in VARIANTS:
                if name=='baseline': continue
                right=np.concatenate([c[name+'__'+factor+'__score'] for c in cases])
                output[factor][name]={mode:compare_vectors(left,right,
                    np.concatenate([c['baseline__'+factor+'__'+mode] for c in cases]),
                    np.concatenate([c[name+'__'+factor+'__'+mode] for c in cases]),ids)
                    for mode in ('native','extended')}
        comparisons[market+'_'+axis]=output
    result=dict(schema_version='sse-f26-f27-cohort-comparisons-v1',config_sha256=CONFIG_SHA,
        revision=a.revision(),comparisons=comparisons,source_cluster_revision=summary['revision'],
        order_alignment='market,date,code,integer_order_id; rank ties average; decile ties identity',
        research_factor_evaluations=0,engineering_calibration_runs=0,doris_queries=0)
    pilot.save(ROOT/'diagnose-summary.json',result)
    return dict(cohorts=list(comparisons),research_factor_evaluations=0)


def prefix_worker(code):
    started,cpu=time.perf_counter(),time.process_time()
    try:
        from sse_cluster_diagnostics import aggregate_observed_prefix
        if MARKET=='XSHG':
            value,diagnostic=public_input(code,projection=False)
            complete=pd.Series(True,index=pd.Index(value.lifecycle.order_id,name='order_id'))
        else:
            from algobench.event_windows import canonicalize_event_block,split_event_windows
            from algobench.formal_event_replay import build_formal_event_replay
            from algobench.sse_visible_input import substitute_public_input
            _,events,plan,facts,_=stock_inputs_without_baselines(code)
            replay=build_formal_event_replay(split_event_windows(canonicalize_event_block(events,
                window_spec=a.common.WINDOW)),mode='fused',replay_options=a.source.REPLAY,replay_plan=plan)
            value=substitute_public_input(events,replay,facts,variant='px')
            complete=facts.complete
        reports={};masks={};aggregations=0
        for axis,cached in PREFIX_CACHED[code].items():
            evidence=cached['report']['source_evidence']
            proven=all(evidence[k] for k in ('stream_complete','sequence_order_proven','initial_mechanism_proven'))
            item=aggregate_observed_prefix(value,cached_vectors=cached['vectors'],cached_report=cached['report'],
                initial_complete=complete,constants=CONFIG['definition_constants'],source_proven=proven)
            masks.update({axis+'__'+k:v for k,v in item.pop('masks').items()})
            reports[axis]=item;aggregations+=item['research_definition_aggregations']
        result=dict(code=code,status='passed',date=DAY,market=MARKET,reports=reports,masks=masks,
            research_definition_aggregations=aggregations,research_factor_evaluations=0)
    except Exception as error:
        result=dict(code=code,status='error',error=str(error),traceback=traceback.format_exc(limit=10),
                    research_factor_evaluations=0)
    result.update(worker_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)
    return result


def observed_prefix():
    global MARKET,SOURCE_IDENTITY,PREFIX_CACHED
    from sse_cluster_diagnostics import compare_vectors,VARIANTS
    cohort,cohort_sha=frozen_cohort()
    publication=pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    original=publication.read_json(ROOT/'cluster-summary.json')
    if not any(r['reports']['Q']['variants']['baseline']['factors']['f26']['lost_positive_orders']>
               r['reports']['Q']['variants']['baseline']['factors']['f26']['restored_positive_orders']
               for day in original['days'] for r in day['records']):
        raise ValueError('prefix research requires unresolved positive evidence loss')
    days=[];collections={};total=0
    for row,old in zip(cohort['cohorts'],original['days']):
        MARKET=row['market'];SOURCE_IDENTITY=row['source']
        if old['market']!=MARKET or old['date']!=row['date'] or old['config_sha256']!=CONFIG_SHA:
            raise ValueError('prefix cached cohort or parameter identity differs')
        inventory=next(item for item in old['artifacts'] if item['path'].endswith('.npz'))
        with tempfile.TemporaryDirectory(prefix='prefix-source-',dir=HOT) as temporary:
            path=Path(temporary)/'vectors.npz'
            publication.stage_verified(inventory['path'],path,expected_sha256=inventory['sha256'],maximum_bytes=inventory['bytes'])
            PREFIX_CACHED={}
            with np.load(path,allow_pickle=False) as archive:
                for record in old['records']:
                    code=record['code'];PREFIX_CACHED[code]={}
                    for axis,report in record['reports'].items():
                        prefix=code+'__'+axis+'__'
                        PREFIX_CACHED[code][axis]=dict(report=report,vectors={k[len(prefix):]:archive[k]
                            for k in archive.files if k.startswith(prefix)})
        if MARKET=='XSHG':
            counts,source,paths,shared=read_sse_day(row['date'],clocks=True)
        else:
            tables,counts,source=read_szse_day(row['date'])
            prepare_szse_native_day(row['date'],tables)
        if source!=row['source']: raise ValueError('prefix input source differs from frozen cohort')
        records,timing=a.pool_run(prefix_worker,row['codes'],budget=1200,max_workers=16)
        if len(records)!=len(row['codes']) or any(r['status']=='error' for r in records):
            pilot.save(ROOT/f'prefix-failure-{MARKET}-{row["date"]}-{a.revision()[:8]}.json',dict(
                records=[{k:v for k,v in r.items() if k!='masks'} for r in records],timing=timing))
            raise ValueError('observed-prefix proof or context errors: '+str([r.get('error') for r in records if r['status']=='error']))
        masks={r['code']+'__'+k:v for r in records for k,v in r['masks'].items()}
        local=HOT/f'prefix-{MARKET}-{row["date"]}-masks.npz'
        np.savez_compressed(local,**masks)
        target=ROOT/local.name
        sha=pilot.publish_file(local,target,object_publication=publication,prepare_parent=False)
        with tempfile.TemporaryDirectory(prefix='prefix-mask-restore-',dir=HOT) as temporary:
            restored=Path(temporary)/local.name
            publication.stage_verified(target,restored,expected_sha256=sha,maximum_bytes=local.stat().st_size)
            with np.load(restored,allow_pickle=False) as archive:
                if set(archive.files)!=set(masks) or any(not np.array_equal(archive[k],v) for k,v in masks.items()):
                    raise ValueError('prefix observation inventory or values do not restore')
        result=dict(market=MARKET,date=row['date'],config_sha256=CONFIG_SHA,revision=a.revision(),
            original_vector_source=inventory,original_cluster_revision=original['revision'],
            records=[{k:v for k,v in r.items() if k!='masks'} for r in records],timing=timing,
            observation_masks=dict(path=str(target),sha256=sha,bytes=local.stat().st_size,full_readback=True),
            research_factor_evaluations=0,research_definition_aggregations=sum(r['research_definition_aggregations'] for r in records))
        pilot.save(ROOT/f'prefix-{MARKET}-{row["date"]}.json',result)
        local.unlink();days.append(result);total+=result['research_definition_aggregations']
        for record in sorted(records,key=lambda r:r['code']):
            for axis,cached in sorted(PREFIX_CACHED[record['code']].items()):
                vectors=dict(cached['vectors'])
                vectors.update({k[len(axis)+2:]:v for k,v in record['masks'].items() if k.startswith(axis+'__')})
                order=np.argsort(vectors['order_id'],kind='stable')
                collections.setdefault((MARKET,axis),[]).append({k:v[order] for k,v in vectors.items()})
        PREFIX_CACHED={};del records
        if MARKET=='XSHG': release_sse_day(paths,shared)
        else:
            a.common.TABLES={};a.common.INDICES={};a.common.CLOSURES=None
            del tables
            a.reclaim_worker_memory()
    comparisons={}
    for (market,axis),cases in collections.items():
        output={};ids=np.arange(sum(len(c['order_id']) for c in cases),dtype=np.int64)
        for factor in ('f26','f27'):
            output[factor]={}
            base=np.concatenate([c['baseline__'+factor+'__score'] for c in cases])
            mask=np.concatenate([c['baseline__'+factor+'__prefix'] for c in cases])
            for name in VARIANTS:
                if name=='baseline': continue
                score=np.concatenate([c[name+'__'+factor+'__score'] for c in cases])
                observed=np.concatenate([c[name+'__'+factor+'__prefix'] for c in cases])
                output[factor][name]=compare_vectors(base,score,mask,observed,ids)
        comparisons[market+'_'+axis]=output
    result=dict(schema_version='f26-f27-observed-prefix-0935-research-v1',methods=[
        'f26_observed_prefix_0935_v1','f27_observed_prefix_0935_v1'],config_sha256=CONFIG_SHA,
        cohort_sha256=cohort_sha,revision=a.revision(),days=days,comparisons=comparisons,
        original_raw_score_evaluations=original['research_factor_evaluations'],research_factor_evaluations=0,
        research_definition_aggregations=total,formal_601_days_started=False,
        formal_factor_production_started=False,engineering_calibration_runs=0,doris_queries=0)
    pilot.save(ROOT/'prefix-summary.json',result)
    return dict(research_factor_evaluations=0,research_definition_aggregations=total,
                original_raw_score_evaluations=original['research_factor_evaluations'])


def main():
    global CONFIG,CONFIG_SHA,ROOT,HOT,STAGE
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage',required=True,choices=('inventory','marketability','cluster','diagnose','prefix','cluster-v2','cluster-adjacent','special-lane'))
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--hot',type=Path,required=True)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--resume-special-root',type=Path,action='append',default=[])
    args=parser.parse_args()
    if os.name!='posix' or os.getuid()!=1005 or a.revision()!=args.expected_revision:
        raise ValueError('research requires wenjie and the exact published revision')
    CONFIG,CONFIG_SHA=load_config(args.config)
    ROOT,HOT,STAGE=args.root,args.hot,args.stage
    global SPECIAL_RESUME_ROOTS
    SPECIAL_RESUME_ROOTS=tuple(args.resume_special_root)
    if SPECIAL_RESUME_ROOTS and (STAGE!='special-lane' or any(not str(p).startswith(
            '/home/wenjie/hdd-store/outputs/sirui/pre-factor-method-checks-20261026/') for p in SPECIAL_RESUME_ROOTS)):
        raise ValueError('special-lane resume root is outside this task')
    method=CONFIG['schema_version'] in ('pre-factor-method-checks-v2','pre-factor-method-checks-v3')
    root_prefix=('/home/wenjie/hdd-store/outputs/sirui/pre-factor-method-checks-20261026/' if method else
        '/home/wenjie/hdd-store/outputs/sirui/sse-marketability-f26-research-20261025/')
    hot_prefix=('/tmp/wenjie-pre-factor-method-checks-20261026-' if method else '/tmp/wenjie-sse-marketability-f26-research-20261025-')
    if (not str(ROOT).startswith(root_prefix) or not str(HOT).startswith(hot_prefix) or HOT.is_symlink()
            or method and STAGE not in (('cluster-adjacent','special-lane') if CONFIG['schema_version'].endswith('v3') else ('cluster-v2',))):
        raise ValueError('research paths differ from the task namespace')
    HOT.mkdir(parents=True,exist_ok=True)
    if HOT.stat().st_uid!=os.getuid(): raise ValueError('research hot directory owner differs')
    pilot.ROOT=ROOT
    pilot.CONTROL_STAGING_ROOT=Path('/home/wenjie/.local/state/sirui/pre-factor-method-20261026/control-staging' if method else
        '/home/wenjie/.local/state/sirui/sse-marketability-f26-research-20261025/control-staging')
    prohibit_queries()
    publication=pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    marker=ROOT/({'inventory':'cohort.json','marketability':'marketability-summary.json',
                  'cluster':'cluster-summary.json','diagnose':'diagnose-summary.json','prefix':'prefix-summary.json',
                  'cluster-v2':'cluster-v2-summary.json','cluster-adjacent':'cluster-adjacent-summary.json','special-lane':'special-lane-summary.json'}[STAGE])
    if publication.read_json(marker,optional=True) is not None:
        raise ValueError('research stage is already committed; use its immutable result')
    before=a.scope_sample()
    if STAGE=='cluster-adjacent':
        import sys
        from pre_factor_adjacent_checks import run
        result=run(sys.modules[__name__])
    elif STAGE=='special-lane':
        import sys
        from pre_factor_special_lane_checks import run
        result=run(sys.modules[__name__])
    elif STAGE=='cluster-v2':
        import sys
        from pre_factor_cluster_checks import run_cluster_v2
        result=run_cluster_v2(sys.modules[__name__])
    else:
        result={'inventory':inventory,'marketability':marketability,'cluster':cluster,'diagnose':diagnose,
                'prefix':observed_prefix}[STAGE]()
    after=a.scope_sample()
    pilot.save(ROOT/(STAGE+'-execution.json'),dict(stage=STAGE,result=result,revision=a.revision(),
        config_sha256=CONFIG_SHA,scope_before=before,scope_after=after,control_publications=list(pilot.CONTROL_TIMINGS),
        intended_use=CONFIG['intended_use'],formal_601_days_started=False,
        formal_factor_production_started=False,engineering_calibration_runs=1 if STAGE=='marketability' else 0,
        research_factor_evaluations=result.get('research_factor_evaluations',0),doris_queries=0))
    print(json.dumps(pilot.cleaned(result),ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
