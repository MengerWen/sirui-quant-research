"""仅在固定沪市P75日做工程验收及两遍定参试算。"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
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
F40_CANDIDATE_MEMORY_BYTES=16*1024**2
STOCK_GC = 'automatic'
GC_TASKS = 0
REUSE_INPUT = False
RESIDENT_INPUT = False
RESIDENT_BARRIER = None
INPUT_PROJECTION = 'full'
INPUT_CACHE = {}
PAIR_REPLAY_BUDGET = None
INPUT_ARENA = None
CONTROL_STAGING_ROOT = Path('/home/wenjie/.local/state/sirui/sse-calibration-speed/control-staging')
CONTROL_TIMINGS = []
MARKETABILITY_METHOD = 'public-entry-v1'
VALIDATE_PUBLIC_ENTRY = False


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
    raw = json.dumps(cleaned(payload), ensure_ascii=False, sort_keys=True, separators=(',',':')).encode()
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
        full = GC_TASKS % 32 == 0 or pressure >= 70*1024**3
        generation = 2 if full else 0
        collected = gc.collect(generation)
        gc_seconds = time.perf_counter()-mark
        if enabled:
            gc.enable()
    row.update(worker_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu,
        gc_finalize_seconds=gc_seconds, gc_collected_objects=collected, gc_generation=generation)
    return row


def collect_stock(code):
    started, cpu = time.perf_counter(), time.process_time()
    try:
        if PHASES[code].excluded:
            return dict(code=code, status='excluded', reason='certified_phase')
        cached = INPUT_CACHE.pop(code,None) if PHASE != 'kernel' else None
        candidate_replay = cached.get('candidate_replay') if cached is not None else None
        restore_seconds = pack_seconds = 0.
        if cached is not None:
            mark = time.perf_counter()
            if 'value' in cached:
                value=cached.pop('value')
            elif 'arena_offset' in cached:
                with INPUT_ARENA.view(cached['arena_offset'],cached['arena_bytes']) as payload:
                    value=unpack_public_input({**cached,'payload':payload})
            else:
                value = unpack_public_input(cached)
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
                kernel_projection=PHASE == 'kernel' and not REUSE_INPUT and INPUT_PROJECTION=='full',
                calibration_projection=INPUT_PROJECTION=='structural')
            build_seconds = time.perf_counter()-mark
            event_count = len(events)
        quote = resolve_quote_tick_metadata(date=DAY, code=code, exchange='XSHG')
        mark = time.perf_counter()
        row = dict(code=code, status='passed', events=event_count, orders=len(value.lifecycle),
            public_input_seconds=build_seconds, normalize_seconds=normalize_seconds,
            adapter_phases=diagnostic['phases'], input_cache_hit=cached is not None,
            input_restore_seconds=restore_seconds, worker_pid=os.getpid())
        if PHASE == 'kernel':
            if PAIR_REPLAY_BUDGET is not None:
                from algobench.formal_memory_pairs import CurrentRunPairReplay
                from algobench.formal_pair_reducers import PAIR_REDUCER_STREAM_COLUMNS
                candidate_replay=CurrentRunPairReplay(value,window=SPEC,quote=quote,
                    columns=PAIR_REDUCER_STREAM_COLUMNS,budget=PAIR_REPLAY_BUDGET)
            if RESIDENT_INPUT:
                INPUT_CACHE[code]=dict(value=value,native_events=event_count,candidate_replay=candidate_replay)
                row['input_cache_mode']='resident_worker'
            elif REUSE_INPUT:
                packed_at = time.perf_counter()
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
                else:
                    row['input_payload'] = item
                pack_seconds = time.perf_counter()-packed_at
            entry = {}
            row['kernel'] = collect_kernels(value, window_spec=SPEC, quote=quote, config=CONFIG,
                candidate_replay=candidate_replay, marketability_out=entry)
            if entry:
                row['marketability_support'] = entry['sample'].support
                if VALIDATE_PUBLIC_ENTRY:
                    from algobench.formal_public_marketability_calibration import collect_public_marketability
                    from sse_method_research_reference import verify_public_entry_scalar
                    sample=collect_public_marketability(value,window_spec=SPEC,quote=quote,retain_observations=True)
                    row['public_entry_scalar_reference']=verify_public_entry_scalar(value,quote=quote,
                        window_spec=SPEC,sample=sample)
            if candidate_replay is not None:
                row['candidate_capture']=dict(retained_bytes=candidate_replay.byte_count,
                    ready=candidate_replay.ready,overflowed=candidate_replay.overflowed)
        else:
            execution = {}
            result, source, lineage, variants = collect_structural(value, window_spec=SPEC, quote=quote,
                scales=SCALES, f40_source_path=HOT/'f40_sources'/f'{code}.parquet',telemetry_out=execution,
                candidate_replay=candidate_replay)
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
            if candidate_replay is not None:
                candidate_replay.close()
        row.update(consume_seconds=time.perf_counter()-mark,
            worker_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu,
            input_pack_seconds=pack_seconds)
        return row
    except SSEDayExcluded as error:
        return dict(code=code, status='excluded', reason=error.reason)
    except Exception as error:
        return dict(code=code, status='error', error=str(error), traceback=traceback.format_exc(limit=8))


def f40_worker(task):
    from algobench.formal_f40_execution import current_f40_execution,f40_execution
    started,cpu=time.perf_counter(),time.process_time()
    code,stage,parameters = task
    stage = 'match' if stage == 'match_1' else stage
    with f40_execution(replace(current_f40_execution(),candidate_memory_bytes=F40_CANDIDATE_MEMORY_BYTES)):
        result = collect_f40_stage((str(HOT/'f40_sources'/f'{code}.parquet'), F40_SOURCES[code],
            stage, parameters, 1/math.log(2)))
    return dict(code=code, status='passed', supports=result[2], telemetry=result[3],
        worker_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)


def certified_f40_length_stage(tasks, *, executor, workers, sources):
    from algobench.formal_calibration_quantiles import minimum_quantile_certificate
    if len(tasks)!=len(sources) or {task[0] for task in tasks}!=set(sources):
        raise ValueError('F40 quantile proof requires unique complete source coverage')
    before=a.scope_sample()
    rows=[]
    proof=None
    maximum_observations=sum(source['orders'] for source in sources.values())
    for offset in range(0,len(tasks),256):
        batch,_=checked_pool(f40_worker,tasks[offset:offset+256],workers=workers,executor=executor)
        rows.extend(batch)
        counts=[]
        for row in rows:
            total=row['telemetry']['path_count']
            at_minimum=row['telemetry']['single_edge_paths']
            run=row['supports']['theta40_L']
            if total!=run.eligible_observations or np.any(run.values<1) or np.any(run.values!=np.floor(run.values)):
                raise ValueError('F40 length support violates its integer path bound')
            counts.append((at_minimum,total))
        proof=minimum_quantile_certificate(counts,population_size=len(tasks),
            maximum_observations=maximum_observations,probability=.5,lower_bound=1.)
        if proof is not None:
            proof.update(schema_version='f40-minimum-length-quantile-certificate-v1',
                source_inventory_sha256=a.digest(sources),
                parameters_sha256=a.digest(tasks[0][2]),
                stock_counts=[dict(code=row['code'],at_minimum=pair[0],total=pair[1])
                    for row,pair in zip(rows,counts)])
            break
    after=a.scope_sample()
    wall,cpu=after['wall']-before['wall'],after['cpu_seconds']-before['cpu_seconds']
    return sorted(rows,key=lambda row:row['code']),dict(wall_seconds=wall,cpu_seconds=cpu,
        average_effective_cores=cpu/wall,memory_peak_bytes=after['memory_peak_bytes'],
        tasks=len(tasks),completed_tasks=len(rows),budget_incomplete=0,
        certified_remaining_tasks=len(tasks)-len(rows),throughput=len(rows)/wall),proof


def resident_structural_worker(task):
    global PHASE,SCALES
    PHASE,SCALES=task
    RESIDENT_BARRIER.wait(timeout=1200)
    codes=sorted(INPUT_CACHE,key=lambda c:(-INPUT_CACHE[c]['native_events'],c))
    rows=[worker(code) for code in codes]
    INPUT_CACHE.clear()
    a.reclaim_worker_memory()
    return dict(code=str(os.getpid()),status='passed',rows=rows)


def resident_kernel_worker(codes):
    RESIDENT_BARRIER.wait(timeout=1200)
    rows=[worker(code) for code in codes]
    errors=[row for row in rows if row['status']=='error']
    return dict(code=str(os.getpid()),status='error' if errors else 'passed',rows=rows,
        error=str(errors[:1]) if errors else None)


def balanced_resident_shards(codes,weights,workers):
    if set(codes)!=set(weights) or len(codes)!=len(set(codes)) or not 1<=workers<=len(codes):
        raise ValueError('resident scheduling coverage differs')
    costs=np.asarray([weights[code] for code in codes],dtype=float)
    if costs.shape!=(len(codes),2) or not np.isfinite(costs).all() or np.any(costs<=0):
        raise ValueError('resident scheduling requires positive finite phase costs')
    unit=costs.sum(axis=0)/workers
    normalized={code:costs[i]/unit for i,code in enumerate(codes)}
    order=sorted(codes,key=lambda code:(-float(np.max(normalized[code])),
        -float(np.sum(normalized[code])),code))
    loads=np.zeros((workers,2));shards=[[] for _ in range(workers)]
    for code in order:
        slot=min(range(workers),key=lambda i:(float(np.max(loads[i]+normalized[code])),
            float(np.sum(loads[i]+normalized[code])),i))
        shards[slot].append(code);loads[slot]+=normalized[code]
    return shards,dict(normalized_phase_loads=loads.tolist(),shards=shards,
        reference_cpu_seconds_per_phase=costs.sum(axis=0).tolist(),workers=workers)


def resident_schedule(reference,*,codes,source,workers):
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    summary,sha=publication.read_json(reference,with_sha256=True)
    if summary['date']!=DAY or summary['source']!=source or summary['scope']!=scope_manifest():
        raise ValueError('resident scheduling reference identity differs')
    phases=[]
    for name in ('kernel_records','structural_records'):
        records=summary[name]
        if any(row['status'] not in ('passed','excluded') for row in records):
            raise ValueError('resident scheduling reference has failed stocks')
        costs={row['code']:float(row['cpu_seconds']) if row['status']=='passed' else 1e-6 for row in records}
        if len(costs)!=len(records) or set(costs)!=set(codes):
            raise ValueError('resident scheduling reference stocks differ')
        phases.append(costs)
    shards,evidence=balanced_resident_shards(codes,{code:(phases[0][code],phases[1][code]) for code in codes},workers)
    return shards,{**evidence,'reference_summary_sha256':sha,'reference_path':str(reference),
        'reference_fields_used':['kernel_records.cpu_seconds','structural_records.cpu_seconds']}


def checked_pool(function, codes, budget=1200, workers=16, executor=None):
    rows, timing = a.pool_run(function, codes, budget=budget, max_workers=workers,executor=executor)
    errors = [r for r in rows if r['status'] == 'error']
    if errors:
        save(ROOT/f'failure-{PHASE}.json', dict(errors=errors, timing=timing))
        raise RuntimeError(str(errors[:2]))
    return sorted(rows, key=lambda r:r['code']), timing


def summary_rows(rows):
    return [{k:v for k,v in row.items() if k not in ('supports','variant_supports','input_payload','marketability_support')}
            for row in rows]


def require_empty_result_prefix(root,publication):
    target=publication.target(root).rstrip('/')+'/'
    probe=subprocess.run([publication.executable,'ls','--json','--recursive',target],
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    if probe.returncode:
        raise RuntimeError('pilot result prefix could not be checked')
    if probe.stdout.strip():
        raise ValueError('pilot result prefix must be empty')


def publish_bundle(rows, source_bytes, connection):
    """F40 定标读取事实时，并行编码、核验和发布只读派生材料。"""
    writer=None
    finished=False
    try:
        started = time.perf_counter()
        sources = list(F40_SOURCES.values())
        archive_path = HOT/'f40-facts.tar.zst'
        publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
        writer = StreamingF40Archive(HOT/'f40_sources', archive_path,
            publication=publication,target=ROOT/archive_path.name)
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
        timings={}
        support_sha=publish_file(support_path,ROOT/support_path.name,object_publication=publication,
            prepare_parent=False,timings=timings)
        archive = writer.finish(sources)
        finished=True
        peak_bytes = support_path.stat().st_size+sum(s['bytes'] for s in sources)+2*archive['bytes']
        if peak_bytes+source_bytes > 4*1024**3 or support_path.stat().st_size+archive['bytes'] > 2*1024**3:
            raise ValueError('pilot hot or persistent byte budget exceeded')
        mark=time.perf_counter()
        target=ROOT/archive_path.name
        if publication.object_size(target)!=archive['bytes'] or publication.readback_sha256(target)!=archive['sha256']:
            raise ValueError('streamed F40 archive persistent bytes differ')
        archive_readback_seconds=time.perf_counter()-mark
        timings['readback_hash_seconds']=timings.get('readback_hash_seconds',0.)+archive_readback_seconds
        connection.send(dict(support_bytes=support_path.stat().st_size, archive=archive,
            support_sha256=support_sha,archive_publication_mode='encode_and_upload_once',
            archive_persistent_readback_seconds=archive_readback_seconds,
            publication_timings=timings, support_seconds=support_seconds,
            wall_seconds=time.perf_counter()-started, archive_telemetry=writer.telemetry))
    except BaseException:
        error=traceback.format_exc()
        if writer is not None and not finished:
            try:
                writer.finish(sources)
            except BaseException:
                pass
        connection.send(dict(error=error))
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


def verify_closeout(root,hot, *, write_receipt=True):
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    retirement=publication.read_json(root/'retirement.json',optional=True)
    if retirement is not None:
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
    if write_receipt:
        save(root/'persistent-restore.json',result)
    return result


def main():
    global TABLES, GROUPS, CLOCKS, PHASES, CONFIG, SCALES, HOT, ROOT, PHASE
    global F40_PARAMETERS, F40_SOURCES, F40_CANDIDATE_MEMORY_BYTES
    global STOCK_GC
    global REUSE_INPUT, INPUT_CACHE, INPUT_PROJECTION
    global INPUT_ARENA, CONTROL_STAGING_ROOT
    global RESIDENT_INPUT, RESIDENT_BARRIER
    global PAIR_REPLAY_BUDGET
    global MARKETABILITY_METHOD
    global VALIDATE_PUBLIC_ENTRY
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
    parser.add_argument('--input-projection',choices=('full','structural'),default='structural')
    parser.add_argument('--control-staging',type=Path,default=CONTROL_STAGING_ROOT)
    parser.add_argument('--reuse-public-input', action='store_true')
    parser.add_argument('--anonymous-public-input', action='store_true')
    parser.add_argument('--resident-public-input', action='store_true')
    parser.add_argument('--resident-scheduling-reference',type=Path)
    parser.add_argument('--candidate-replay-memory-gib',type=int,default=0)
    parser.add_argument('--f40-candidate-memory-mib',type=int,default=1024)
    parser.add_argument('--certify-f40-length',action='store_true')
    parser.add_argument('--marketability-method', choices=('public-entry-v1','bbo-reference-v1'),
                        default='public-entry-v1')
    parser.add_argument('--source-hot',type=Path)
    args = parser.parse_args()
    if os.getuid() != 1005 or a.revision() != args.expected_revision:
        raise ValueError('pilot requires wenjie and the published target revision')
    ROOT, HOT = args.root, args.hot
    MARKETABILITY_METHOD=args.marketability_method
    VALIDATE_PUBLIC_ENTRY=args.mode=='small'
    if args.source_hot is not None and not args.retain_input:
        raise ValueError('a shared certified source requires explicit retention')
    CONTROL_STAGING_ROOT=args.control_staging
    STOCK_GC = args.worker_gc
    INPUT_PROJECTION = args.input_projection
    RESIDENT_INPUT=args.resident_public_input
    if args.resident_scheduling_reference is not None and not RESIDENT_INPUT:
        raise ValueError('resident scheduling requires resident input ownership')
    if RESIDENT_INPUT and args.anonymous_public_input:
        raise ValueError('resident and anonymous input modes are mutually exclusive')
    if not 0<=args.candidate_replay_memory_gib<=32 or (args.candidate_replay_memory_gib and not RESIDENT_INPUT):
        raise ValueError('candidate replay requires resident input and a budget within 32 GiB')
    REUSE_INPUT = args.reuse_public_input or args.anonymous_public_input or RESIDENT_INPUT
    if not 0<=args.f40_candidate_memory_mib<=1024:
        raise ValueError('F40 per-worker candidate memory must be within zero to 1024 MiB')
    F40_CANDIDATE_MEMORY_BYTES=args.f40_candidate_memory_mib*1024**2
    if args.mode=='closeout':
        print(json.dumps(verify_closeout(ROOT,HOT),ensure_ascii=False),flush=True)
        return
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    require_empty_result_prefix(ROOT,publication)
    if HOT.exists() and not args.resume_hot:
        raise ValueError('pilot result root must be new; hot reuse must be explicit')
    if HOT.is_symlink() or not str(HOT).startswith(('/tmp/wenjie-sse-calibration-',
            '/tmp/wenjie-sse-marketability-f26-research-')):
        raise ValueError('pilot hot root must be an owned task directory')
    HOT.mkdir(parents=True,exist_ok=args.resume_hot)
    if HOT.stat().st_uid != os.getuid():
        raise ValueError('pilot hot directory owner differs')
    before, start = a.scope_sample(), time.perf_counter()
    CONFIG = kernel_config(marketability_method=MARKETABILITY_METHOD)
    # 仅固定代表日；没有全期启动入口。
    a.DAY, a.HOT = DAY, args.source_hot or HOT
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
    scheduling=None
    with ExitStack() as stock_resources:
        stock_pool=None
        stock_workers=min(16,len(codes))
        if RESIDENT_INPUT:
            context=multiprocessing.get_context('fork')
            if args.candidate_replay_memory_gib:
                from algobench.formal_worker_memory import SharedByteBudget
                PAIR_REPLAY_BUDGET=SharedByteBudget(args.candidate_replay_memory_gib*1024**3,context)
            RESIDENT_BARRIER=context.Barrier(stock_workers)
            stock_pool=stock_resources.enter_context(a.ProcessPoolExecutor(
                max_workers=stock_workers,mp_context=context))
        if RESIDENT_INPUT and args.resident_scheduling_reference is not None:
            shards,scheduling=resident_schedule(args.resident_scheduling_reference,
                codes=codes,source=source,workers=stock_workers)
            batches,kt=checked_pool(resident_kernel_worker,shards,workers=stock_workers,executor=stock_pool)
            kernels=sorted([row for batch in batches for row in batch['rows']],key=lambda row:row['code'])
            if [row['code'] for row in kernels]!=sorted(codes):
                raise ValueError('resident kernel coverage differs')
            kt.update(stocks=len(codes),stocks_per_second=len(codes)/kt['wall_seconds'])
        else:
            kernels, kt = checked_pool(worker, codes,executor=stock_pool)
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
        cache_stocks = len(accepted) if RESIDENT_INPUT else len(INPUT_CACHE)
        fit = calibrate_hierarchical_kernel_scales([r['kernel'] for r in accepted], config=CONFIG, expected_dates=[DAY])
        scales = {name:estimate.theta for name,estimate in fit.scales.items()}
        kernel_sha = a.digest(cleaned([r['kernel'] for r in accepted]))
        SCALES, binding = bind_marketability(scales, source_sha256=kernel_sha,
                                             marketability_method=MARKETABILITY_METHOD)
        PHASE = 'reference' if args.mode == 'small' else 'structure'
        if RESIDENT_INPUT:
            shards,st=checked_pool(resident_structural_worker,[(PHASE,SCALES)]*stock_workers,
                workers=stock_workers,executor=stock_pool)
            structural=sorted([row for shard in shards for row in shard['rows']]+
                [row for row in kernels if row['status']=='excluded'],key=lambda r:r['code'])
            if [r['code'] for r in structural]!=sorted(codes) or any(r['status']=='error' for r in structural):
                raise ValueError('resident structural coverage or stock status differs')
        else:
            structural, st = checked_pool(worker,codes)
    good = [r for r in structural if r['status']=='passed']
    INPUT_CACHE = {}
    if PAIR_REPLAY_BUDGET is not None and PAIR_REPLAY_BUDGET.used.value:
        raise ValueError('candidate replay retained bytes after structural completion')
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
    if MARKETABILITY_METHOD=='public-entry-v1':
        order_supports={row['code']:row['marketability_support'] for row in accepted}
        if set(order_supports)!={row['code'] for row in good}:
            raise ValueError('independent order support coverage differs from structural stocks')
        for row in good:
            run=order_supports[row['code']]
            row['supports']['theta_marketability_ticks']=run
            row['support_identity']['theta_marketability_ticks']=support_identity(run)
    from verify_sse_research_supports import response_quantiles
    response_started=time.perf_counter()
    response_arrays={row['code']+'__lambda42_'+variant+'__'+column:getattr(run,column)
        for row in good for variant,run in row['variant_supports'].items()
        for column in ('values','weights')}
    response_parameters=response_quantiles(dict(structural_records=good),response_arrays)
    response_seconds=time.perf_counter()-response_started
    del response_arrays
    F40_SOURCES = {r['code']:r['f40_source'] for r in good}
    F40_PARAMETERS = StructuralCalibrationParameters(**SCALES)
    context = multiprocessing.get_context('fork')
    bundle_receive, bundle_send = context.Pipe(duplex=False)
    bundle_process = context.Process(target=publish_bundle, args=(good,source['bytes'],bundle_send))
    bundle_process.start()
    bundle_send.close()
    stages = []
    f40_weights={code:source['bytes'] for code,source in F40_SOURCES.items()}
    with a.ProcessPoolExecutor(max_workers=16,mp_context=context) as f40_pool:
        for stage, probability in (('episode',.99),('anchor',.999),('cost',.05),('match_1',.5)):
            parameters = asdict(F40_PARAMETERS)
            tasks = [(code,stage,parameters) for code in sorted(F40_SOURCES,
                key=lambda code:(-f40_weights[code],code))]
            length_proof=None
            workers=14 if bundle_process.is_alive() else 16
            if stage=='match_1' and args.certify_f40_length:
                tasks.sort(key=lambda task:(f40_weights[task[0]],task[0]))
                rows,timing,length_proof=certified_f40_length_stage(tasks,executor=f40_pool,
                    workers=workers,sources=F40_SOURCES)
            else:
                rows,timing=checked_pool(f40_worker,tasks,workers=workers,executor=f40_pool)
            timing['includes_parallel_publication'] = True
            names = rows[0]['supports'] if rows else ()
            quantiles = {}
            for name in names:
                if name=='theta40_L' and length_proof is not None:
                    quantiles[name]=length_proof['value']
                    continue
                run = merge_equal_stock_days([r['supports'][name] for r in rows])
                if run.eligible_observations == 0:
                    raise ValueError(f'pilot F40 {stage}/{name} has no positive support')
                quantiles[name] = right_continuous_quantiles([run],[probability])[probability]
            stages.append(dict(stage=stage,quantiles=quantiles,timing=timing,
                quantile_certificate=length_proof,
                scheduling='previous_stage_candidate_count_or_episode_order_product_descending',
                largest_workers=[{**{k:row[k] for k in ('code','worker_seconds','cpu_seconds')},
                    'telemetry':{k:v for k,v in row['telemetry'].items()
                        if isinstance(v,(str,int,float,np.integer,np.floating))}}
                    for row in sorted(rows,key=lambda row:(-row['worker_seconds'],row['code']))[:16]]))
            f40_weights={row['code']:row['telemetry'].get('candidates',
                row['telemetry']['episodes']*F40_SOURCES[row['code']]['orders']) for row in rows}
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
        response_quantiles=response_parameters,response_quantile_seconds=response_seconds,
        source_load_components=dict(a.SOURCE_TIMINGS),
        intended_use='engineering_method_research_only',formal_601_days_started=False,
        formal_factor_production_started=False,engineering_calibration_runs=1,research_factor_evaluations=0,
        formal_factor_computations=0,doris_queries=0,source_load_seconds=load_seconds,
        retained_input_consumer='authorized_performance_trials' if args.retain_input else None,
        channel_clock_build_seconds=clock_seconds,kernel_phase=kt,structural_phase=st,f40_stages=stages,
        channel_clock=clock_timing,kernel_preparation_seconds=preparation_seconds,
        f40_candidate_memory_limit_bytes=F40_CANDIDATE_MEMORY_BYTES,
        candidate_replay_memory=(dict(maximum_bytes=PAIR_REPLAY_BUDGET.maximum_bytes,
            peak_bytes=PAIR_REPLAY_BUDGET.peak.value,remaining_bytes=PAIR_REPLAY_BUDGET.used.value)
            if PAIR_REPLAY_BUDGET is not None else None),
        shared_runtime=freeze_profile,
        worker_gc=args.worker_gc,input_projection=args.input_projection,
        worker_gc_contract=('young_each_stock_full_every_32_or_70GiB'
            if STOCK_GC=='stock_boundary' else 'python_automatic'),
        input_cache=dict(mode=('resident_worker' if RESIDENT_INPUT else
            'sealed_anonymous_memory_lz4' if args.anonymous_public_input else
            'memory_only_lz4_pickle5' if REUSE_INPUT else 'rebuild_from_certified_source'),
            stocks=cache_stocks, compressed_bytes=cache_bytes,
            anonymous_memory=arena_telemetry,
            limit_bytes=None if RESIDENT_INPUT else 16*1024**3,
            memory_admission='whole_guard_scope' if RESIDENT_INPUT else 'bounded_input_arena',
            scheduling=scheduling,restored_stocks=sum(r.get('input_cache_hit',False) for r in structural)),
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
    closeout=dict(remaining_hot_files=remaining,
        retained_hot_consumer=('authorized_performance_trials' if args.retain_input else
            'the_authorized_P75_pilot' if args.mode=='small' else None),
        summary_sha256=summary_sha,wall_seconds=time.perf_counter()-start,scope=a.scope_sample())
    if args.verify_persistent:
        mark = time.perf_counter()
        restored=verify_closeout(ROOT,HOT,write_receipt=False)
        save(ROOT/'complete-timing.json',dict(persistent_restore_seconds=time.perf_counter()-mark,
            persistent_restore=restored,closeout=closeout,
            wall_seconds=time.perf_counter()-start,scope=a.scope_sample(),
            target_seconds=None if MARKETABILITY_METHOD=='public-entry-v1' else 60.,
            control_publication_timings=list(CONTROL_TIMINGS)))
    else:
        save(ROOT/'closeout.json',dict(**closeout,control_publication_timings=list(CONTROL_TIMINGS)))
    print(json.dumps(dict(mode=args.mode,wall_seconds=result['wall_seconds'],statuses=result['status_counts'],
        support_bytes=result['support_bytes'],f40_bytes=archive['bytes']),ensure_ascii=False),flush=True)


if __name__=='__main__':
    try:
        main()
    finally:
        if INPUT_ARENA is not None:
            INPUT_ARENA.close()
