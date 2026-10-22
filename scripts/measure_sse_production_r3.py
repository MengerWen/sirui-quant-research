"""Measure only the two v1 SSE production calls on registered P75/max days."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import cProfile
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import pstats
import runpy
import subprocess
import time

for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'ARROW_NUM_THREADS'):
    os.environ[name] = '1'
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import numpy as np
import pandas as pd
from algobench.audits.server_inputs import sha, write
from algobench.event_prestate import build_event_prestate
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.sse_reconstruction import reconstruct_sse_orders
from snapshot.replay.options import ReplayOptions, NATIVE_SSE_REPLAY, DEFAULT_REPLAY_OPTIONS
from sirui_trading_window import active_monotonic
from audit_sse_native_certification_inputs import CacheIntegrityError,A_PREFIXES
from certify_sse_native_replay_r2 import stage_day, remove_day, SPEC
from scan_sse_matching_timestamps_r3 import ROOT, HOT, REPO, canonical_tables

EVENTS = None
INDICES = None
PHASE = None
EXPECT_SSE = True
R2 = Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r2-20261022')


def scope_sample():
    scope = next(r.split(':', 2)[2].strip() for r in Path('/proc/self/cgroup').read_text().splitlines() if r.startswith('0:'))
    root = Path('/sys/fs/cgroup') / scope.lstrip('/')
    cpu = dict(line.split() for line in (root / 'cpu.stat').read_text().splitlines())
    return dict(wall=active_monotonic(), cpu=int(cpu['usage_usec'])/1e6,
        memory_peak_bytes=int((root/'memory.peak').read_text()))


def source(code):
    events = EVENTS.iloc[INDICES[code]].copy().reset_index(drop=True)
    events['event_pos'] = np.arange(len(events), dtype=np.int64)
    return events


def invoke(code):
    events = source(code)
    windows = split_event_windows(canonicalize_event_block(events, window_spec=SPEC)) if PHASE == 'prestate' else None
    start, cpu = active_monotonic(), time.process_time()
    failure = None
    try:
        if PHASE == 'prestate':
            value = build_event_prestate(windows, top_n=10, trade_lookback_ms=1000, accelerated=True,
                replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True) if EXPECT_SSE else DEFAULT_REPLAY_OPTIONS)
            if EXPECT_SSE and value.attrs.get('szse_replay_accelerated'):
                raise RuntimeError('SSE production branch unexpectedly accelerated')
            output_rows = len(value)
        else:
            value = reconstruct_sse_orders(events, window_spec=SPEC,
                replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True))
            output_rows = len(value.orders)
    except (ValueError, KeyError) as error:
        output_rows = 0
        failure = f'{type(error).__name__}: {error}'
    return dict(code=code, phase=PHASE, events=len(events), output_rows=output_rows,
        wall_seconds=active_monotonic()-start, cpu_seconds=time.process_time()-cpu, failure=failure,
        actual_accelerated=bool(value.attrs.get('szse_replay_accelerated')) if PHASE=='prestate' and failure is None else None)


def measured_phase(day, codes, phase, root):
    global PHASE
    PHASE = phase
    first = scope_sample()
    rows = []
    with ProcessPoolExecutor(max_workers=16, mp_context=multiprocessing.get_context('fork')) as pool:
        futures = [pool.submit(invoke, code) for code in codes]
        for future in as_completed(futures):
            rows.append(future.result())
    last = scope_sample()
    wall, cpu = last['wall']-first['wall'], last['cpu']-first['cpu']
    events = sum(r['events'] for r in rows)
    result = dict(date=day, phase=phase, wall_seconds=wall, cpu_seconds=cpu,
        average_effective_cores=cpu/wall, events=events, events_per_second=events/wall,
        cpu_microseconds_per_event=cpu*1e6/events, memory_peak_bytes=last['memory_peak_bytes'],
        production_call_cpu_seconds=sum(r['cpu_seconds'] for r in rows),
        heaviest_stock=max(rows, key=lambda r:r['wall_seconds']),
        failures=[r for r in rows if r['failure']], stocks=rows,
        wall_boundary='fork, descending stock dispatch, production calls, return and worker shutdown; source selection/window preparation included',
        timed_calls=(('v1 SSE' if EXPECT_SSE else 'default XSHE')+' build_event_prestate accelerated=True') if phase == 'prestate' else 'v1 reconstruct_sse_orders',
        market='XSHG' if EXPECT_SSE else 'XSHE')
    write(root/'speed'/f'{day}-{phase}.json', result)
    print(json.dumps({k:v for k,v in result.items() if k!='stocks'}), flush=True)
    return result


def main(args):
    global EVENTS, INDICES
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        raise RuntimeError('speed measurement requires wenjie')
    audit_path = REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    if sha(audit_path) != '1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a':
        raise CacheIntegrityError('input admission identity differs')
    audit = json.loads(audit_path.read_text())
    days = []
    for path in sorted((R2/'receipts').glob('????-??-??.jsonl.gz')):
        with gzip.open(path, 'rt') as stream:
            rows = [json.loads(line) for line in stream]
        days.append(dict(date=path.name[:10], events=sum(r['canonical_events'] for r in rows),
            costs={r['code']:r['wall_seconds'] for r in rows}))
    if len(days) != 13:
        raise ValueError('speed ranking requires exactly the registered thirteen dates')
    ranking = sorted(days, key=lambda r:(r['events'], r['date']))
    selected = list({r['date']:r for r in (ranking[9], ranking[-1])}.values())
    write(args.root/'speed/selection.json', dict(quantile='nearest-rank P75; ceil(13*0.75)=10',
        ranking=[{k:v for k,v in r.items() if k!='costs'} for r in ranking], selected=[r['date'] for r in selected]))
    HOT.mkdir(exist_ok=True)
    summaries = []
    profile_candidate = None
    for entry in selected:
        day = entry['date']
        staging_before=scope_sample()
        paths = stage_day(day, audit, HOT)
        staging_after=scope_sample()
        staging=dict(wall_seconds=staging_after['wall']-staging_before['wall'],
            cpu_seconds=staging_after['cpu']-staging_before['cpu'],memory_peak_bytes=staging_after['memory_peak_bytes'])
        staging['average_effective_cores']=staging['cpu_seconds']/staging['wall_seconds']
        before = scope_sample()
        frames = [pd.concat([pd.read_parquet(p) for p in paths[t]], ignore_index=True) for t in ('order','trade','cancel')]
        EVENTS = canonical_tables(frames, day)
        EVENTS = EVENTS.loc[EVENTS.code.str.slice(0,3).isin(A_PREFIXES)].reset_index(drop=True)
        del frames
        INDICES = EVENTS.groupby('code', sort=False).indices
        codes = sorted(INDICES, key=lambda c:(-entry['costs'].get(c, 0), c))
        after = scope_sample()
        preparation = dict(wall_seconds=after['wall']-before['wall'], cpu_seconds=after['cpu']-before['cpu'],
            memory_peak_bytes=after['memory_peak_bytes'], events=len(EVENTS))
        preparation['average_effective_cores']=preparation['cpu_seconds']/preparation['wall_seconds']
        pre = measured_phase(day, codes, 'prestate', args.root)
        logical = measured_phase(day, codes, 'reconstruction', args.root)
        by_code = {r['code']:r['wall_seconds'] for r in pre['stocks']}
        for row in logical['stocks']:
            by_code[row['code']] += row['wall_seconds']
        summaries.append(dict(date=day, staging=staging, preparation=preparation,
            production_wall_seconds=pre['wall_seconds']+logical['wall_seconds'],
            production_cpu_seconds=pre['cpu_seconds']+logical['cpu_seconds'],
            cpu_microseconds_per_event=(pre['cpu_seconds']+logical['cpu_seconds'])*1e6/len(EVENTS),
            heaviest_stock=dict(code=max(by_code, key=by_code.get), seconds=max(by_code.values()))))
        code=max(by_code,key=by_code.get)
        if profile_candidate is None or by_code[code]>profile_candidate['seconds']:
            profile_candidate=dict(date=day,code=code,seconds=by_code[code],events=source(code))
        EVENTS, INDICES = None, None
        remove_day(HOT/day, paths, args.root/'speed')
    events=profile_candidate.pop('events')
    windows=split_event_windows(canonicalize_event_block(events,window_spec=SPEC))
    profiler=cProfile.Profile()
    profiler.enable()
    try:
        build_event_prestate(windows,top_n=10,trade_lookback_ms=1000,accelerated=True,
            replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True))
        reconstruct_sse_orders(events,window_spec=SPEC,replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True))
        failure=None
    except (ValueError,KeyError) as error:
        failure=f'{type(error).__name__}: {error}'
    profiler.disable()
    stats=pstats.Stats(profiler)
    functions=[dict(file=k[0],line=k[1],function=k[2],primitive_calls=v[0],calls=v[1],
        own_seconds=v[2],cumulative_seconds=v[3]) for k,v in stats.stats.items()]
    write(args.root/'speed/profile.json',dict(profile_candidate,failure=failure,
        functions=sorted(functions,key=lambda r:-r['cumulative_seconds'])[:20]))
    write(args.root/'speed/summary.json', dict(days=summaries, workers=16, native_threads=1,
        independent_implementation_run=False, comparisons_run=False, version='sse-native-resting-v1',
        revision=subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    main(parser.parse_args())
