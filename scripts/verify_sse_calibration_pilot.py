"""仅在固定沪市P75日做工程验收及两遍定参试算。"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import gc
import json
import math
import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import time
import traceback

import run_sse_adapter_acceptance as a
from certify_sse_native_replay_r2 import SPEC, remove_day
from certify_sse_native_replay_r3 import read_projection
from algobench.formal_sse_calibration import (
    collect_kernels, collect_structural, kernel_config, scope_manifest, bind_marketability,
    pack_public_input, unpack_public_input,
)
from algobench.formal_price_units import resolve_quote_tick_metadata
from algobench.formal_calibration_quantiles import merge_equal_stock_days, right_continuous_quantiles
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_f40_stages import collect_f40_stage, StreamingF40Archive, read_f40_source, local_f40_sources
from algobench.artifact_io import ObjectPublication, publish_file
from algobench.sse_channel_sequence import ChannelSequenceIndex, EQUITY_CLOCK
from algobench.sse_phase import SSEDayExcluded
from calibrate_kernel_scales import calibrate_hierarchical_kernel_scales

pd, np = a.pd, a.np
DAY = '2026-06-30'
TABLES, GROUPS, CLOCKS, PHASES = {}, {}, {}, {}
CONFIG = SCALES = HOT = None
PHASE = 'kernel'
F40_PARAMETERS = None
ROOT = None
F40_SOURCES = {}
STOCK_GC = 'automatic'
GC_TASKS = 0
REUSE_INPUT = False
INPUT_CACHE = {}
INPUT_ARENA = None
RESIDENT_MODE = False
RESIDENT_POOL = BARRIER = None
OWNED_CODES = ()
RESIDENT_INPUTS = {}
RESIDENT_COMPRESSED_BYTES = 0
WORKLOAD_WEIGHTS = {}
CONTROL_STAGING_ROOT = Path('/home/wenjie/.local/state/sirui/sse-calibration-speed/control-staging')
CONTROL_TIMINGS = []


def resident_buckets(codes):
    buckets = [[] for _ in range(16)]
    costs = {code:np.asarray(WORKLOAD_WEIGHTS[code],dtype=float) if WORKLOAD_WEIGHTS else
        np.asarray([sum(len(GROUPS[name].get(code, [])) for name in GROUPS)],dtype=float)
        for code in codes}
    total = sum(costs.values())
    loads = np.zeros((16,len(total)),dtype=float)
    ordered = sorted(codes,key=lambda c:(-max(costs[c]/total),-sum(costs[c]/total),c))
    for code in ordered:
        cost = costs[code]/total
        bucket = min(range(16),key=lambda i:(max(loads[i]+cost),sum(loads[i]+cost),len(buckets[i]),i))
        buckets[bucket].append(code)
        loads[bucket] += cost
    if WORKLOAD_WEIGHTS:
        matrix = np.asarray([costs[code] for code in ordered])
        owners = {code:i for i,bucket in enumerate(buckets) for code in bucket}
        assignment = np.asarray([owners[code] for code in ordered])
        loads = np.asarray([matrix[assignment==i].sum(axis=0) for i in range(16)])
        swaps = 0
        for _ in range(512):
            ranked = np.sort(loads,axis=0)
            peaks = ranked[-1]
            critical = np.flatnonzero(np.any(loads[assignment]>=peaks-1e-12,axis=1))
            source = assignment[critical]
            remaining = np.maximum(np.where(loads[source]>=peaks-1e-12,ranked[-2],peaks),
                loads[source]-matrix[critical])
            objectives = np.maximum(remaining[:,None,:],loads[None,:,:]+matrix[critical,None,:]).sum(axis=2)
            objectives[np.arange(len(critical)),source] = np.inf
            position,target = np.unravel_index(np.argmin(objectives),objectives.shape)
            if objectives[position,target]>=peaks.sum()-1e-9:
                if swaps>=16:
                    break
                best = peaks.sum()
                chosen = None
                for bucket in np.unique(source):
                    left = np.flatnonzero(assignment==bucket)
                    right = np.flatnonzero(assignment!=bucket)
                    unaffected = np.asarray([loads[(np.arange(16)!=bucket)&(np.arange(16)!=other)].max(axis=0)
                        for other in range(16)])
                    delta = matrix[right][None,:,:]-matrix[left][:,None,:]
                    scores = np.maximum(np.maximum(unaffected[assignment[right]][None,:,:],loads[bucket]+delta),
                        loads[assignment[right]][None,:,:]-delta).sum(axis=2)
                    i,j = np.unravel_index(np.argmin(scores),scores.shape)
                    if scores[i,j]<best-1e-9:
                        best,chosen = scores[i,j],(left[i],right[j])
                if chosen is None:
                    break
                i,j = chosen
                a,b = assignment[i],assignment[j]
                delta = matrix[j]-matrix[i]
                loads[a] += delta
                loads[b] -= delta
                assignment[i],assignment[j] = b,a
                swaps += 1
                continue
            item = critical[position]
            loads[assignment[item]] -= matrix[item]
            loads[target] += matrix[item]
            assignment[item] = target
        buckets = [[code for i,code in enumerate(ordered) if assignment[i]==bucket] for bucket in range(16)]
    return buckets


def cleaned(value):
    if isinstance(value, dict):
        return {str(k): cleaned(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [cleaned(v) for v in value]
    if isinstance(value, (np.integer, np.floating)):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def support_identity(run):
    return dict(observations=run.eligible_observations, unique_values=len(run.values),
        sha256=hashlib.sha256(run.values.tobytes()+run.weights.tobytes()).hexdigest())


def save(path, payload):
    raw = json.dumps(cleaned(payload), ensure_ascii=False, sort_keys=True, indent=2).encode()
    if len(raw) > 32*1024**2:
        raise ValueError('pilot receipt exceeds bounded diagnostic budget')
    digest = hashlib.sha256(raw).hexdigest()
    if path.is_relative_to('/home/wenjie/hdd-store'):
        started = time.perf_counter()
        CONTROL_STAGING_ROOT.mkdir(parents=True,exist_ok=True)
        if CONTROL_STAGING_ROOT.is_symlink() or CONTROL_STAGING_ROOT.stat().st_uid!=os.getuid():
            raise ValueError('control staging owner differs')
        retained=sum(p.stat().st_size for p in CONTROL_STAGING_ROOT.rglob('*') if p.is_file())
        if retained+len(raw)>32*1024**2:
            raise ValueError('control recovery copies exceed their byte budget')
        owned=Path(tempfile.mkdtemp(prefix='publication-',dir=CONTROL_STAGING_ROOT))
        local=owned/path.name
        local.write_bytes(raw)
        timings={}
        # 持久回读失败时保留此受限控制副本，供恢复使用。
        publish_file(local,path,expected_sha256=digest,prepare_parent=False,
            object_publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie'),timings=timings)
        local.unlink()
        owned.rmdir()
        CONTROL_TIMINGS.append(dict(path=str(path),bytes=len(raw),wall_seconds=time.perf_counter()-started,**timings))
        return digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    if path.read_bytes() != raw:
        raise IOError('pilot receipt readback differs')
    return digest


def worker(code):
    global GC_TASKS
    if STOCK_GC == 'automatic':
        return collect_stock(code)
    enabled = gc.isenabled()
    started, cpu = time.perf_counter(), time.process_time()
    gc.disable()
    try:
        row = collect_stock(code)
    finally:
        mark = time.perf_counter()
        GC_TASKS += 1
        pressure = a.scope_sample()['memory_bytes']
        full = pressure >= 80*1024**3 if RESIDENT_MODE else GC_TASKS % 32 == 0 or pressure >= 70*1024**3
        generation = 2 if full else 0
        collected = gc.collect(generation)
        gc_seconds = time.perf_counter()-mark
        if enabled:
            gc.enable()
    row.update(worker_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu,
        gc_finalize_seconds=gc_seconds, gc_collected_objects=collected, gc_generation=generation)
    return row


def collect_stock(code):
    global RESIDENT_COMPRESSED_BYTES
    started, cpu = time.perf_counter(), time.process_time()
    try:
        if PHASES[code].excluded:
            return dict(code=code, status='excluded', reason='certified_phase')
        cached = ((RESIDENT_INPUTS.pop(code, None) if RESIDENT_MODE else INPUT_CACHE.get(code))
            if PHASE != 'kernel' else None)
        restore_seconds = pack_seconds = 0.
        if cached is not None:
            mark = time.perf_counter()
            if 'arena_offset' in cached:
                with INPUT_ARENA.view(cached['arena_offset'],cached['arena_bytes']) as payload:
                    value=unpack_public_input({**cached,'payload':payload})
            else:
                value = cached['value'] if 'value' in cached else unpack_public_input(cached)
            restore_seconds = time.perf_counter()-mark
            normalize_seconds = build_seconds = 0.
            event_count = cached['native_events']
            diagnostic = dict(phases={})
        else:
            raw = [TABLES[n].iloc[GROUPS[n].get(code, [])].copy() for n in ('order', 'trade', 'cancel')]
            for frame in raw:
                for name in ('data_time', 'received_time'):
                    if name in frame:
                        frame[name] = pd.to_datetime(frame[name], format='mixed')
            mark = time.perf_counter()
            events = a.build_event_stream(*raw)
            events = events.loc[events.ts.lt(DAY+' 09:35:00')].copy()
            events = events.drop_duplicates([n for n in events if n != 'received_ts'])
            events = events.sort_values(['channel_no', 'seq'], kind='stable').reset_index(drop=True)
            events['event_pos'] = np.arange(len(events), dtype=np.int64)
            normalize_seconds = time.perf_counter()-mark
            if events.channel_no.nunique() != 1:
                raise ValueError('stock requires a single certified channel')
            mark = time.perf_counter()
            value, diagnostic = a.build_public_input(events, window_spec=SPEC,
                channel_index=CLOCKS[int(events.channel_no.iloc[0])], phase=PHASES[code],
                kernel_projection=PHASE == 'kernel' and not REUSE_INPUT)
            build_seconds = time.perf_counter()-mark
            event_count = len(events)
        quote = resolve_quote_tick_metadata(date=DAY, code=code, exchange='XSHG')
        mark = time.perf_counter()
        row = dict(code=code, status='passed', events=event_count, orders=len(value.lifecycle),
            public_input_seconds=build_seconds, normalize_seconds=normalize_seconds,
            adapter_phases=diagnostic['phases'], input_cache_hit=cached is not None,
            input_restore_seconds=restore_seconds, worker_pid=os.getpid())
        if PHASE == 'kernel':
            if REUSE_INPUT:
                packed_at = time.perf_counter()
                if RESIDENT_MODE and a.scope_sample()['memory_bytes'] < 60*1024**3:
                    RESIDENT_INPUTS[code] = dict(value=value, native_events=event_count)
                    row['input_cache_mode'] = 'resident'
                else:
                    item = pack_public_input(value)
                    item['native_events'] = event_count
                    size = len(item['payload'])
                    row['input_payload_bytes'] = size
                    row['input_payload_sha256'] = item['sha256']
                    if INPUT_ARENA is not None:
                        location=INPUT_ARENA.put(item['payload'])
                        if location is not None:
                            row['input_payload']={k:v for k,v in item.items() if k!='payload'}
                            row['input_payload'].update(arena_offset=location[0],arena_bytes=location[1])
                            row['input_cache_mode']='anonymous_memory'
                        else:
                            row['input_cache_mode']='replay'
                    elif RESIDENT_MODE:
                        if RESIDENT_COMPRESSED_BYTES+size <= 1024**3:
                            RESIDENT_INPUTS[code] = item
                            RESIDENT_COMPRESSED_BYTES += size
                            row['input_cache_mode'] = 'compressed'
                        else:
                            row['input_cache_mode'] = 'replay'
                    else:
                        row['input_payload'] = item
                pack_seconds = time.perf_counter()-packed_at
            row['kernel'] = collect_kernels(value, window_spec=SPEC, quote=quote, config=CONFIG)
        else:
            execution = {}
            result, source, lineage, variants = collect_structural(value, window_spec=SPEC, quote=quote,
                scales=SCALES, f40_source_path=HOT/'f40_sources'/f'{code}.parquet',telemetry_out=execution)
            row.update(supports=dict(result.supports), f40_source=source, lineage=lineage,
                variant_supports=variants, collector_seconds=dict(result.telemetry.collector_seconds),**execution)
            if PHASE == 'reference':
                act = replace(value, options=replace(value.options, response_variant='act'))
                _, _, _, oracle = collect_structural(act, window_spec=SPEC, quote=quote,
                    scales=SCALES, both_variants=False)
                if support_identity(oracle['act']) != support_identity(variants['act']):
                    raise ValueError('shared act support differs from standalone public act collector')
                row['act_standalone_reference'] = 'passed'
            row['support_identity'] = {name: support_identity(run) for name, run in result.supports.items()}
            row['variant_identity'] = {name: support_identity(run) for name, run in variants.items()}
        row.update(consume_seconds=time.perf_counter()-mark,
            worker_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu,
            input_pack_seconds=pack_seconds)
        return row
    except SSEDayExcluded as error:
        return dict(code=code, status='excluded', reason=error.reason)
    except Exception as error:
        return dict(code=code, status='error', error=str(error), traceback=traceback.format_exc(limit=8))


def worker_bucket(task):
    global PHASE, SCALES, OWNED_CODES, GC_TASKS
    phase, codes, scales = task
    PHASE = phase
    if phase == 'kernel':
        OWNED_CODES = tuple(codes)
    else:
        SCALES = scales
    BARRIER.wait(timeout=60)
    enabled = gc.isenabled()
    if STOCK_GC == 'stock_boundary':
        gc.disable()
    GC_TASKS = 0
    try:
        rows = [worker(code) for code in OWNED_CODES]
    finally:
        gc.collect(0 if RESIDENT_MODE else 2)
        if enabled:
            gc.enable()
    errors = [row for row in rows if row['status'] == 'error']
    return dict(code=str(os.getpid()), status='error' if errors else 'passed', records=rows,
        error=str(errors[:1]) if errors else None)


def checked_bucket_pool(phase, codes, scales=None):
    if a.scope_sample()['memory_bytes'] >= 70*1024**3:
        raise MemoryError('resident worker barrier requires admission headroom')
    buckets = resident_buckets(codes) if phase=='kernel' else [[] for _ in range(16)]
    envelopes, timing = a.pool_run(worker_bucket,
        [(phase,bucket,scales) for bucket in buckets], budget=1200, executor=RESIDENT_POOL)
    rows = sorted([row for envelope in envelopes for row in envelope['records']], key=lambda row:row['code'])
    if (len(rows) != len(codes) or {r['code'] for r in rows} != set(codes)
            or any(row['status']=='error' for row in rows)):
        save(ROOT/f'failure-{phase}.json',dict(records=summary_rows(rows),timing=timing))
        raise ValueError('persistent stock worker coverage or collection differs')
    timing.update(bucket_tasks=16,tasks=len(rows),completed_tasks=len(rows),
        throughput=len(rows)/timing['wall_seconds'])
    return rows,timing


def f40_worker(task):
    code,stage,parameters = task
    stage = 'match' if stage == 'match_1' else stage
    result = collect_f40_stage((str(HOT/'f40_sources'/f'{code}.parquet'), F40_SOURCES[code],
        stage, parameters, 1/math.log(2)))
    return dict(code=code, status='passed', supports=result[2], telemetry=result[3])


def checked_pool(function, codes, budget=1200, workers=16, executor=None):
    rows, timing = a.pool_run(function, codes, budget=budget, max_workers=workers,executor=executor)
    errors = [r for r in rows if r['status'] == 'error']
    if errors:
        save(ROOT/f'failure-{PHASE}.json', dict(errors=errors, timing=timing))
        raise RuntimeError(str(errors[:2]))
    return sorted(rows, key=lambda r:r['code']), timing


def summary_rows(rows):
    return [{k:v for k,v in row.items() if k not in ('supports','variant_supports','input_payload')}
            for row in rows]


def publish_bundle(rows, source_bytes, connection):
    """F40 定标读取事实时，并行编码、核验和发布只读派生材料。"""
    try:
        started = time.perf_counter()
        arrays = {}
        for row in rows:
            for name, run in {**row['supports'], **{'lambda42_'+k:v for k,v in row['variant_supports'].items()}}.items():
                arrays[row['code']+'__'+name+'__values'] = run.values
                arrays[row['code']+'__'+name+'__weights'] = run.weights
        support_path = HOT/'supports.npz'
        np.savez_compressed(support_path, **arrays)
        with np.load(support_path, allow_pickle=False) as stored:
            if set(stored.files) != set(arrays) or any(not np.array_equal(stored[k],v) for k,v in arrays.items()):
                raise ValueError('compressed support restore differs')
        support_seconds = time.perf_counter()-started
        sources = list(F40_SOURCES.values())
        archive_path = HOT/'f40-facts.tar.zst'
        writer = StreamingF40Archive(HOT/'f40_sources', archive_path)
        archive = writer.finish(sources)
        peak_bytes = support_path.stat().st_size+sum(s['bytes'] for s in sources)+2*archive['bytes']
        if peak_bytes+source_bytes > 4*1024**3 or support_path.stat().st_size+archive['bytes'] > 2*1024**3:
            raise ValueError('pilot hot or persistent byte budget exceeded')
        timings = {}
        published = {}
        publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
        for path in (support_path, archive_path):
            published[path.name] = publish_file(path, ROOT/path.name, object_publication=publication,
                prepare_parent=False,timings=timings)
        connection.send(dict(support_bytes=support_path.stat().st_size, archive=archive,
            support_sha256=published[support_path.name],
            publication_timings=timings, support_seconds=support_seconds,
            wall_seconds=time.perf_counter()-started, archive_telemetry=writer.telemetry))
    except BaseException:
        connection.send(dict(error=traceback.format_exc()))
        raise
    finally:
        connection.close()


def verify_support_bucket(task):
    bucket,path,rows = task
    count = 0
    with np.load(path,allow_pickle=False) as stored:
        for code,identities in rows:
            for name,identity in identities.items():
                prefix=code+'__'+name
                actual=hashlib.sha256(stored[prefix+'__values'].tobytes()+stored[prefix+'__weights'].tobytes()).hexdigest()
                if actual!=identity['sha256']:
                    raise ValueError('published support restore differs')
                count += 2
    return dict(code=str(bucket),status='passed',arrays=count,stocks=len(rows))


def verify_f40_bucket(task):
    bucket,root,sources = task
    a.pa.set_cpu_count(1)
    a.pa.set_io_thread_count(1)
    for source in sources:
        read_f40_source(Path(root)/source['file'],source)
    return dict(code=str(bucket),status='passed',sources=len(sources))


def verify_closeout(root,hot):
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    if (root/'retirement.json').is_file():
        retirement=publication.read_json(root/'retirement.json')
        if retirement.get('schema_version')!='sse-p75-performance-retirement-v1' or retirement.get('state')!='retired':
            raise ValueError('invalid pilot retirement receipt')
        raise RuntimeError('STOP_MATERIALS_RETIRED: trial payloads retired; audit receipt: '+str(root/'retirement.json'))
    summary,summary_sha=publication.read_json(root/'summary.json',with_sha256=True)
    expected=set()
    stock_supports=[]
    for row in summary['structural_records']:
        if row['status']!='passed':
            continue
        identities={**row['support_identity'],**{'lambda42_'+k:v for k,v in row['variant_identity'].items()}}
        stock_supports.append((row['code'],identities))
        expected.update(row['code']+'__'+name+'__'+column for name in identities for column in ('values','weights'))
    sources=[r['f40_source'] for r in summary['structural_records'] if r['status']=='passed']
    archive=summary['f40_archive']
    with tempfile.TemporaryDirectory(prefix='persistent-restore-',dir=hot) as directory:
        local=Path(directory)
        support_sha=summary.get('bundle_publication',{}).get('support_sha256')
        support_sha=support_sha or publication.readback_sha256(root/'supports.npz')
        publication.stage_verified(root/'supports.npz',local/'supports.npz',
            expected_sha256=support_sha,maximum_bytes=summary['support_bytes'])
        with np.load(local/'supports.npz',allow_pickle=False) as stored:
            if set(stored.files)!=expected:
                raise ValueError('published support inventory differs')
        context=multiprocessing.get_context('fork')
        with a.ProcessPoolExecutor(max_workers=16,mp_context=context) as restore_pool:
            rows,support_timing=checked_pool(verify_support_bucket,
                [(i,str(local/'supports.npz'),stock_supports[i::16]) for i in range(16)],
                executor=restore_pool)
            if sum(row['arrays'] for row in rows)!=len(expected) or sum(row['stocks'] for row in rows)!=len(stock_supports):
                raise ValueError('parallel support restore coverage differs')
            publication.stage_verified(root/archive['file'],local/archive['file'],
                expected_sha256=archive['sha256'],maximum_bytes=archive['bytes'])
            with local_f40_sources(local/'f40_source_manifest.json',dict(archive=archive,sources=sources)) as restored:
                rows,f40_timing=checked_pool(verify_f40_bucket,
                    [(i,str(restored),sources[i::16]) for i in range(16)],executor=restore_pool)
                if sum(row['sources'] for row in rows)!=len(sources):
                    raise ValueError('parallel F40 restore coverage differs')
    result=dict(calculation_status='passed',persistent_restore_status='passed',
        support_array_count=len(expected),f40_sources=len(sources),summary_sha256=summary_sha,
        support_restore_timing=support_timing,f40_restore_timing=f40_timing,
        remaining_hot_files=[str(p) for p in hot.rglob('*') if p.is_file()],
        retained_hot_consumer=summary.get('retained_input_consumer') or
            ('the_authorized_P75_pilot' if summary['mode']=='small' else None))
    save(root/'persistent-restore.json',result)
    return result


def main():
    global TABLES, GROUPS, CLOCKS, PHASES, CONFIG, SCALES, HOT, ROOT, PHASE
    global F40_PARAMETERS, F40_SOURCES
    global STOCK_GC
    global REUSE_INPUT, INPUT_CACHE
    global INPUT_ARENA
    global RESIDENT_MODE, RESIDENT_POOL, BARRIER
    global WORKLOAD_WEIGHTS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('small','p75','closeout'), required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--hot', type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--resume-hot', action='store_true')
    parser.add_argument('--clock-cache', type=Path)
    parser.add_argument('--verify-persistent', action='store_true')
    parser.add_argument('--retain-input', action='store_true')
    parser.add_argument('--worker-gc', choices=('automatic','stock_boundary'), default='automatic')
    parser.add_argument('--reuse-public-input', action='store_true')
    parser.add_argument('--resident-public-input', action='store_true')
    parser.add_argument('--anonymous-public-input', action='store_true')
    parser.add_argument('--workload-profile', type=Path)
    args = parser.parse_args()
    if os.getuid() != 1005 or a.revision() != args.expected_revision:
        raise ValueError('pilot requires wenjie and the published target revision')
    ROOT, HOT = args.root, args.hot
    STOCK_GC = args.worker_gc
    RESIDENT_MODE = args.resident_public_input
    if RESIDENT_MODE and args.anonymous_public_input:
        raise ValueError('public input memory modes must be selected independently')
    REUSE_INPUT = args.reuse_public_input or RESIDENT_MODE or args.anonymous_public_input
    if RESIDENT_MODE and args.mode != 'p75':
        raise ValueError('resident public input requires the complete fixed P75 day')
    if args.mode=='closeout':
        print(json.dumps(verify_closeout(ROOT,HOT),ensure_ascii=False),flush=True)
        return
    if ROOT.exists() or (HOT.exists() and not args.resume_hot):
        raise ValueError('pilot result root must be new; hot reuse must be explicit')
    if HOT.is_symlink() or not str(HOT).startswith('/tmp/wenjie-sse-calibration-'):
        raise ValueError('pilot hot root must be an owned task directory')
    ROOT.mkdir(parents=True)
    HOT.mkdir(parents=True,exist_ok=args.resume_hot)
    if HOT.stat().st_uid != os.getuid():
        raise ValueError('pilot hot directory owner differs')
    before, start = a.scope_sample(), time.perf_counter()
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    CONFIG = kernel_config()
    # 仅固定代表日；没有全期启动入口。
    a.DAY, a.HOT = DAY, HOT
    mark = time.perf_counter()
    TABLES, paths, source = a.read_sse_tables()
    GROUPS = {name:frame.groupby('code', sort=False).indices for name,frame in TABLES.items()}
    load_seconds = time.perf_counter()-mark
    phases, errors = read_projection(Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r3-20261022'), 'q1', DAY)
    if errors:
        raise ValueError('certified phase source differs')
    counts = pd.concat([f.groupby('code', sort=False).size() for f in TABLES.values()],axis=1).fillna(0).sum(axis=1)
    counts = counts.loc[counts.index.str.startswith(('600','601','603','605','688'))]
    codes = counts.sort_values(ascending=False, kind='stable').index.tolist()
    if args.mode == 'small':
        codes = list(dict.fromkeys([codes[0], '600584','600667','600000','688615','688981']))
        codes = [code for code in codes if code in counts.index]
    PHASES = a.phase_statuses(phases,codes)
    if any(not p.present for p in PHASES.values()):
        raise ValueError('selected stock lacks certified phase status')
    workload_identity = None
    if args.workload_profile:
        if not RESIDENT_MODE or args.workload_profile.stat().st_size > 1024**2:
            raise ValueError('workload profile requires resident mode and a bounded timing map')
        raw = args.workload_profile.read_bytes()
        profile = json.loads(raw)
        WORKLOAD_WEIGHTS = profile['stock_phase_seconds']
        if (profile['source_sha256'] != a.digest(source['shards']) or profile['date'] != DAY
                or set(WORKLOAD_WEIGHTS) != set(codes) or any(len(w)!=2 or any(
                    not math.isfinite(v) or v<=0 for v in w) for w in WORKLOAD_WEIGHTS.values())):
            raise ValueError('workload profile does not match the complete certified day')
        workload_identity = dict(path=str(args.workload_profile),sha256=hashlib.sha256(raw).hexdigest(),
            source_revision=profile['source_revision'],use='scheduling_only_no_scientific_values')
    mark = time.perf_counter()
    if args.clock_cache is None:
        CLOCKS, clock_timing = a.channel_indices(TABLES,input_sha256=a.digest(source['shards']))
    else:
        CLOCKS = {channel:ChannelSequenceIndex.load(
            args.clock_cache/f'equity-{DAY}-channel-{channel}.npz', expected_clock=EQUITY_CLOCK)
            for channel in range(1,7)}
        for index in CLOCKS.values():
            if (index.day != DAY or index.input_sha256 != a.digest(source['shards'])
                    or index.completeness['cutoff_exclusive'] != DAY+' 09:35:00'):
                raise ValueError('cached clock differs from certified input identity')
        clock_timing = dict(mode='verified_cache', identities=[i.identity for i in CLOCKS.values()])
    clock_seconds = time.perf_counter()-mark
    from algobench.event_prestate_accel import prepare_event_prestate_kernel
    from algobench.formal_lifecycle_accel import prepare_lifecycle_kernel
    from algobench.formal_real_data_calibration import _prepare_structural_numeric_kernels
    mark = time.perf_counter()
    prepare_event_prestate_kernel()
    prepare_lifecycle_kernel()
    _prepare_structural_numeric_kernels()
    from algobench.formal_worker_memory import freeze_shared_runtime
    freeze_profile = freeze_shared_runtime()
    preparation_seconds = time.perf_counter()-mark
    if args.anonymous_public_input:
        from algobench.formal_worker_memory import AnonymousByteArena
        INPUT_ARENA=AnonymousByteArena(16*1024**3,multiprocessing.get_context('fork'))
    PHASE = 'kernel'
    if RESIDENT_MODE:
        context = multiprocessing.get_context('fork')
        BARRIER = context.Barrier(16)
        RESIDENT_POOL = a.ProcessPoolExecutor(max_workers=16,mp_context=context)
        kernels, kt = checked_bucket_pool('kernel',codes)
    else:
        kernels, kt = checked_pool(worker, codes)
    save(ROOT/'kernel-stage.json',dict(timing=kt,records_sha256=a.digest(summary_rows(kernels)),
        records_source='summary.json/kernel_records'))
    accepted = [r for r in kernels if r['status']=='passed']
    cache_bytes = 0
    INPUT_CACHE = {}
    for row in sorted(accepted, key=lambda r:(-r['public_input_seconds'],r['code'])):
        item = row.pop('input_payload', None)
        size=item.get('arena_bytes',len(item.get('payload',b''))) if item is not None else 0
        if item is not None and cache_bytes+size <= 16*1024**3:
            INPUT_CACHE[row['code']] = item
            cache_bytes += size
    arena_telemetry=None
    if INPUT_ARENA is not None:
        INPUT_ARENA.seal()
        arena_telemetry=dict(maximum_bytes=INPUT_ARENA.maximum_bytes,
            allocated_bytes=INPUT_ARENA.position.value,sealed=True,persistent_files=0,backing='anonymous_memfd')
    cache_stocks = (sum(row.get('input_cache_mode') in ('resident','compressed') for row in accepted)
        if RESIDENT_MODE else len(INPUT_CACHE))
    if RESIDENT_MODE:
        cache_bytes = sum(row.get('input_payload_bytes',0) for row in accepted
            if row.get('input_cache_mode')=='compressed')
    fit = calibrate_hierarchical_kernel_scales([r['kernel'] for r in accepted], config=CONFIG, expected_dates=[DAY])
    scales = {name:estimate.theta for name,estimate in fit.scales.items()}
    kernel_sha = a.digest(cleaned([r['kernel'] for r in accepted]))
    SCALES, binding = bind_marketability(scales, source_sha256=kernel_sha)
    PHASE = 'reference' if args.mode == 'small' else 'structure'
    if RESIDENT_MODE:
        structural, st = checked_bucket_pool('structure',codes,SCALES)
        RESIDENT_POOL.shutdown(wait=True)
        RESIDENT_POOL = None
        owners = {row['code']:row['worker_pid'] for row in accepted}
        if any(row['worker_pid'] != owners[row['code']] for row in structural if row['status']=='passed'):
            raise ValueError('resident input changed its owning worker')
    else:
        structural, st = checked_pool(worker,codes)
    save(ROOT/'structural-stage.json',dict(timing=st,records_sha256=a.digest(summary_rows(structural)),
        records_source='summary.json/structural_records'))
    good = [r for r in structural if r['status']=='passed']
    INPUT_CACHE = {}
    if INPUT_ARENA is not None:
        INPUT_ARENA.close()
        INPUT_ARENA=None
        arena_telemetry['closed_before_f40']=True
    consistency = None
    if args.mode == 'small':
        PHASE = 'structure'
        serial = [worker(code) for code in reversed(codes)]
        serial = sorted(serial,key=lambda r:r['code'])
        fields = ('code','status','support_identity','variant_identity')
        if [{k:r.get(k) for k in fields} for r in serial] != [{k:r.get(k) for k in fields} for r in structural]:
            raise ValueError('serial/reversed completion order changed support identity')
        consistency = dict(status='passed',stocks=len(codes),serial_workers=1,
            parallel_workers=min(16,len(codes)),parallel_worker_limit=16)
    F40_SOURCES = {r['code']:r['f40_source'] for r in good}
    F40_PARAMETERS = StructuralCalibrationParameters(**SCALES)
    context = multiprocessing.get_context('fork')
    bundle_receive, bundle_send = context.Pipe(duplex=False)
    bundle_process = context.Process(target=publish_bundle, args=(good,source['bytes'],bundle_send))
    bundle_process.start()
    bundle_send.close()
    stages = []
    with a.ProcessPoolExecutor(max_workers=16,mp_context=context) as f40_pool:
        for stage, probability in (('episode',.99),('anchor',.999),('cost',.05),('match_1',.5)):
            parameters = asdict(F40_PARAMETERS)
            tasks = [(code,stage,parameters) for code in F40_SOURCES]
            rows, timing = checked_pool(f40_worker,tasks,workers=15 if bundle_process.is_alive() else 16,
                executor=f40_pool)
            timing['includes_parallel_publication'] = True
            names = rows[0]['supports'] if rows else ()
            quantiles = {}
            for name in names:
                run = merge_equal_stock_days([r['supports'][name] for r in rows])
                if run.eligible_observations == 0:
                    raise ValueError(f'pilot F40 {stage}/{name} has no positive support')
                quantiles[name] = right_continuous_quantiles([run],[probability])[probability]
            stages.append(dict(stage=stage,quantiles=quantiles,timing=timing))
            if stage=='episode':
                F40_PARAMETERS=replace(F40_PARAMETERS,f40_episode_wall_seconds=math.ceil(quantiles['episode_wall_seconds']*1e9)/1e9,
                    f40_episode_event_gap=math.ceil(quantiles['episode_event_gate']))
            elif stage=='anchor':
                F40_PARAMETERS=replace(F40_PARAMETERS,f40_search_wall_seconds=math.ceil(quantiles['search_wall_seconds']*1e9)/1e9,
                    f40_search_event_gap=math.ceil(quantiles['search_event_gate']),f40_price_upper_ticks=math.ceil(quantiles['price_upper_ticks']))
            elif stage=='cost':
                F40_PARAMETERS=replace(F40_PARAMETERS,lambda40=quantiles['lambda40'])
    bundle = bundle_receive.recv()
    bundle_receive.close()
    bundle_process.join()
    if bundle_process.exitcode != 0 or 'error' in bundle:
        raise RuntimeError(bundle.get('error', 'bundle publisher failed'))
    support_path=HOT/'supports.npz'
    sources=list(F40_SOURCES.values())
    archive_path=HOT/'f40-facts.tar.zst'
    archive=bundle['archive']
    resident_bytes=sum(p.stat().st_size for p in HOT.rglob('*') if p.is_file())
    peak_bytes=source['bytes']+support_path.stat().st_size+sum(s['bytes'] for s in sources)+2*archive['bytes']
    if peak_bytes>4*1024**3 or support_path.stat().st_size+archive_path.stat().st_size>2*1024**3:
        raise ValueError('pilot hot or persistent byte budget exceeded')
    publication_timings=bundle['publication_timings']
    after=a.scope_sample()
    result=dict(schema_version='sse-calibration-pilot-v1',mode=args.mode,date=DAY,
        revision=args.expected_revision,scope=scope_manifest(),source=source,stocks=len(codes),
        status_counts={s:sum(r['status']==s for r in structural) for s in ('passed','excluded','error')},
        kernel_config_sha256=CONFIG.config_hash,pilot_scales=SCALES,binding=binding,
        intended_use='engineering_only_not_formal_parameters',formal_601_days_started=False,
        formal_factor_computations=0,doris_queries=0,source_load_seconds=load_seconds,
        retained_input_consumer='authorized_performance_trials' if args.retain_input else None,
        channel_clock_build_seconds=clock_seconds,kernel_phase=kt,structural_phase=st,f40_stages=stages,
        channel_clock=clock_timing,kernel_preparation_seconds=preparation_seconds,
        shared_runtime=freeze_profile,
        worker_gc=args.worker_gc,
        workload_profile=workload_identity,
        worker_gc_contract=(('resident_young_each_stock_full_at_80GiB' if RESIDENT_MODE else
            'young_each_stock_full_every_32_or_70GiB') if STOCK_GC=='stock_boundary' else 'python_automatic'),
        input_cache=dict(mode=('sealed_anonymous_memory_lz4' if args.anonymous_public_input else
            'resident_with_bounded_compressed_fallback' if RESIDENT_MODE else 'memory_only_lz4_pickle5'),
            stocks=cache_stocks, compressed_bytes=cache_bytes,
            anonymous_memory=arena_telemetry,
            resident_stocks=sum(r.get('input_cache_mode')=='resident' for r in kernels),
            resident_pressure_limit_bytes=60*1024**3,
            limit_bytes=16*1024**3, restored_stocks=sum(r.get('input_cache_hit',False) for r in structural)),
        kernel_records=summary_rows(kernels),structural_records=summary_rows(structural),
        parallel_consistency=consistency,publication_timings=publication_timings,
        bundle_publication=bundle,
        support_bytes=support_path.stat().st_size,f40_archive=archive,
        post_archive_hot_bytes=resident_bytes,calculated_hot_peak_bytes=peak_bytes,
        hot_peak_boundary='certified_pages + supports + stock_F40_sources + archive_staging + archive_pending',
        wall_seconds=time.perf_counter()-start,cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
        memory_peak_bytes=after['memory_peak_bytes'],input_reuse=(
            'bounded_in_memory_public_input_after_global_kernel_binding' if REUSE_INPUT else
            'certified_source_and_Q_equity_shared_in_memory; public_input_rebuilt_for_frozen_kernel_stage'),
        full_factor_input_snapshot='bounded_memory_only' if REUSE_INPUT else 'not_created',
        full_factor_input_persistent_snapshot='not_admitted_reversible_event_content')
    summary_sha=save(ROOT/'summary.json',result)
    TABLES,GROUPS,CLOCKS={}, {}, {}
    a.reclaim_worker_memory()
    if args.mode == 'p75' and not args.retain_input:
        remove_day(HOT/DAY,paths,ROOT/'cleanup',write_receipt=save)
    for path in [*sorted((HOT/'f40_sources').glob('*.parquet')),support_path,archive_path]:
        if path.is_symlink() or not path.resolve().is_relative_to(HOT.resolve()):
            raise ValueError('cleanup target differs from pilot ownership')
        path.unlink()
    if (HOT/'f40_sources').exists():
        (HOT/'f40_sources').rmdir()
    remaining=[str(p) for p in HOT.rglob('*') if p.is_file()]
    save(ROOT/'closeout.json',dict(remaining_hot_files=remaining,
        retained_hot_consumer=('authorized_performance_trials' if args.retain_input else
            'the_authorized_P75_pilot' if args.mode=='small' else None),
        summary_sha256=summary_sha,control_publication_timings=list(CONTROL_TIMINGS),
        wall_seconds=time.perf_counter()-start,scope=a.scope_sample()))
    if args.verify_persistent:
        mark = time.perf_counter()
        verify_closeout(ROOT,HOT)
        save(ROOT/'complete-timing.json',dict(persistent_restore_seconds=time.perf_counter()-mark,
            wall_seconds=time.perf_counter()-start,scope=a.scope_sample(),target_seconds=180.,
            control_publication_timings=list(CONTROL_TIMINGS)))
    print(json.dumps(dict(mode=args.mode,wall_seconds=result['wall_seconds'],statuses=result['status_counts'],
        support_bytes=result['support_bytes'],f40_bytes=archive['bytes']),ensure_ascii=False),flush=True)


if __name__=='__main__':
    try:
        main()
    finally:
        if RESIDENT_POOL is not None:
            RESIDENT_POOL.shutdown(wait=True,cancel_futures=True)
        if INPUT_ARENA is not None:
            INPUT_ARENA.close()
