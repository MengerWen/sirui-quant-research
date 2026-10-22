"""Full-output fingerprints and bounded profiling on hash-admitted SSE inputs."""
from __future__ import annotations

import argparse
import ast
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import fields, is_dataclass
from datetime import date, datetime, time as clock_time
import gzip
import hashlib
import importlib
import inspect
import json
import marshal
import multiprocessing
import os
from pathlib import Path
import runpy
import struct
import subprocess
import time

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import numpy as np
import pandas as pd
from algobench.audits.server_inputs import sha, write
from algobench.event_prestate import build_depth_checkpoints
from snapshot.replay.options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY, NATIVE_SSE_REPLAY

ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-production-efficiency-20261022')
HOT = Path('/tmp/wenjie-sse-production-efficiency-20261022')
DAYS = ('2026-06-30', '2026-05-06', '2024-10-08', '2026-06-01')


def normalized(value):
    """Typed values without pickle's incidental object-sharing identities."""
    if value is None or type(value) in (str, bytes, int, bool):
        return value
    if value is pd.NA:
        return ('pd.NA',)
    if value is pd.NaT:
        return ('NaT',)
    if isinstance(value, pd.DataFrame):
        return ('dataframe', frame_digest(value))
    if type(value).__name__ == '_PostStateFrame' and type(value).__module__ == 'algobench.event_prestate':
        return ('post_state_frame', frame_digest(value.frame))
    if isinstance(value, pd.Timestamp):
        return ('timestamp', value.value, str(value.tz))
    if isinstance(value, (date, datetime, clock_time)):
        return (type(value).__name__, value.isoformat())
    if isinstance(value, np.ndarray):
        return ('array', value.dtype.str, value.shape,
                normalized(value.tolist()) if value.dtype.hasobject else value.tobytes())
    if isinstance(value, np.generic):
        return ('scalar', value.dtype.str, value.tobytes())
    if isinstance(value, float):
        return ('float64', struct.pack('>d', value))
    if is_dataclass(value):
        return (type(value).__name__, tuple((f.name, normalized(getattr(value, f.name))) for f in fields(value)))
    if isinstance(value, dict):
        return ('dict', tuple((normalized(k), normalized(v)) for k, v in value.items()))
    if isinstance(value, (tuple, list)):
        return (type(value).__name__, tuple(map(normalized, value)))
    if value is None or isinstance(value, (str, bytes, int, bool)):
        return value
    raise TypeError(f'unsupported fingerprint value: {type(value)}')


def digest(value):
    return hashlib.sha256(marshal.dumps(normalized(value), 2)).hexdigest()


def frame_digest(frame):
    h = hashlib.sha256()
    h.update(marshal.dumps(normalized((list(frame.columns), [str(d) for d in frame.dtypes],
        type(frame.index).__name__, frame.index.names, frame.index.tolist(), frame.attrs)), 2))
    for name in frame:
        series = frame[name]
        h.update(series.isna().to_numpy(bool).tobytes())
        if isinstance(series.dtype, np.dtype) and series.dtype.kind != 'O':
            h.update(series.to_numpy().tobytes())
        else:
            h.update(marshal.dumps(normalized(series.tolist()), 2))
    return h.hexdigest()


def reconstruction_digest(value):
    return dict(events=frame_digest(value.events), orders=digest(value.orders),
        checkpoints=digest(value.checkpoints), diagnostics=digest(value.diagnostics()),
        metadata=digest((value.window_spec, value.day, value.code, value.channel_no, value.cutoff)))


def exception_record(error):
    tb = error.__traceback__
    location = None
    stack = []
    while tb is not None:
        frame = tb.tb_frame
        stack.append(dict(function=frame.f_code.co_name, file=Path(frame.f_code.co_filename).name,
                          line=tb.tb_lineno))
        for key in ('event', 'row'):
            row = frame.f_locals.get(key)
            if hasattr(row, 'seq'):
                location = dict(seq=int(row.seq), event_pos=int(getattr(row, 'event_pos',
                    frame.f_locals.get('pos', -1))), ts=str(row.ts))
        tb = tb.tb_next
    return dict(type=type(error).__name__, message=str(error), position=location,
                origin={k:v for k,v in stack[-1].items() if k != 'line'}, stack=stack)


def verify_stock(code, labels=None):
    events = speed.source(code)
    windows = speed.split_event_windows(speed.canonicalize_event_block(events, window_spec=speed.SPEC))
    result = dict(code=code, events=len(events), outputs={})
    calls = [('prestate', lambda: speed.build_event_prestate(windows, top_n=10,
                trade_lookback_ms=1000, accelerated=True,
                replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True)), frame_digest),
             ('v1', lambda: speed.reconstruct_sse_orders(events, window_spec=speed.SPEC,
                replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True)), reconstruction_digest),
             ('v2', lambda: speed.reconstruct_sse_orders(events, window_spec=speed.SPEC,
                replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True)), reconstruction_digest),
             ('depth', lambda: build_depth_checkpoints(windows, top_n=10), frame_digest)]
    for label, call, fingerprint in calls:
        if labels is not None and label not in labels:
            continue
        wall, cpu = speed.active_monotonic(), time.process_time()
        try:
            value = call()
        except (ValueError, KeyError) as error:
            result['outputs'][label] = dict(error=exception_record(error))
        else:
            elapsed = dict(wall_seconds=speed.active_monotonic()-wall, cpu_seconds=time.process_time()-cpu)
            result['outputs'][label] = dict(hash=fingerprint(value), **elapsed)
            del value
    return result


def scientific(row):
    result = {}
    for label, value in row['outputs'].items():
        if 'error' in value:
            result[label] = dict(error={k:v for k,v in value['error'].items() if k != 'stack'})
        else:
            result[label] = value['hash']
    return result


def load_receipts(path):
    with gzip.open(path, 'rt') as stream:
        return [json.loads(line) for line in stream]


def load_production_revision(revision):
    global build_depth_checkpoints
    paths = (
        ('snapshot.orderbook', 'lv2_snapshot_workspace/src/snapshot/orderbook.py'),
        ('snapshot.sse_orderbook', 'lv2_snapshot_workspace/src/snapshot/sse_orderbook.py'),
        ('algobench.sse_reconstruction', '因子/algobench/src/algobench/sse_reconstruction.py'),
        ('algobench.event_prestate', '因子/algobench/src/algobench/event_prestate.py'))
    subprocess.run(['git','merge-base','--is-ancestor',revision,'HEAD'],check=True)
    for module, path in paths:
        target = importlib.import_module(module)
        source = subprocess.check_output(['git','show',f'{revision}:{path}'])
        exec(compile(source, str(speed.REPO/path), 'exec'), target.__dict__)
    prestate = importlib.import_module('algobench.event_prestate')
    speed.build_event_prestate = prestate.build_event_prestate
    build_depth_checkpoints = prestate.build_depth_checkpoints
    speed.reconstruct_sse_orders = importlib.import_module('algobench.sse_reconstruction').reconstruct_sse_orders


def attribution_stock(code):
    """Conservative nonquote CPU: includes logical output work and timer overhead."""
    module = importlib.import_module('snapshot.sse_orderbook')
    original = module.SSEOrderBook
    quote_ns = 0
    quote_calls = 0

    class TimedBook(original):
        def depth(self, side, top_n=None):
            nonlocal quote_ns, quote_calls
            started = time.thread_time_ns()
            try:
                return super().depth(side, top_n)
            finally:
                quote_ns += time.thread_time_ns()-started
                quote_calls += 1

    # The minimum empty bracket removes only measured clock-read cost.
    clock_samples = []
    for _ in range(100):
        started = time.thread_time_ns()
        clock_samples.append(time.thread_time_ns()-started)
    clock_ns = min(clock_samples)
    module.SSEOrderBook = TimedBook
    events = speed.source(code)
    cpu = time.process_time()
    try:
        value = speed.reconstruct_sse_orders(events,window_spec=speed.SPEC,
            replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True))
        del value
    finally:
        module.SSEOrderBook = original
    total = time.process_time()-cpu
    quote = max(0,quote_ns-quote_calls*clock_ns)/1e9
    return dict(code=code,cpu_seconds=total,quote_cpu_seconds=quote,
        nonquote_upper_cpu_seconds=max(0,total-quote),quote_calls=quote_calls,clock_ns=clock_ns)


def measure_micro(day, revisions):
    variants = []
    for revision in revisions:
        load_production_revision(revision)
        wall,cpu = speed.active_monotonic(),time.process_time()
        row = verify_stock('600584', labels=('prestate','v1'))
        variants.append(dict(revision=revision,wall_seconds=speed.active_monotonic()-wall,
            cpu_seconds=time.process_time()-cpu,**row))
    summary = dict(date=day,variants=variants,
        all_equal=all(scientific(r)==scientific(variants[0]) for r in variants))
    return summary


def measure_attribution(day, codes, root):
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
        rows = list(pool.map(attribution_stock,codes,chunksize=1))
    measured = json.loads((root/'speed'/f'{day}-summary.json').read_text())
    numerator = sum(r['nonquote_upper_cpu_seconds'] for r in rows)
    summary = dict(date=day,nonquote_upper_cpu_seconds=numerator,
        production_cpu_seconds=measured['production_cpu_seconds'],
        nonquote_upper_fraction=numerator/measured['production_cpu_seconds'],
        quote_cpu_seconds=sum(r['quote_cpu_seconds'] for r in rows),
        instrumented_cpu_seconds=sum(r['cpu_seconds'] for r in rows),
        definition='all reconstruction CPU except clock-corrected depth quote calls; includes logical materialization and instrumentation overhead',
        stocks=len(rows),quote_calls=sum(r['quote_calls'] for r in rows),
        clock_bracket_ns_range=[min(r['clock_ns'] for r in rows),max(r['clock_ns'] for r in rows)])
    return summary


def timed_quote_function(source, namespace):
    """Instrument the complete local quote body while preserving its return."""
    tree = ast.parse(source)
    quotes = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'quote']
    if len(quotes) != 1:
        raise RuntimeError('expected exactly one local SSE quote function')
    quote = quotes[0]
    started = ast.parse('_quote_started = _quote_clock()').body[0]
    finish = ast.parse('_quote_acc[0] += _quote_clock() - _quote_started\n_quote_acc[1] += 1').body
    quote.body = [started, ast.Try(body=quote.body, handlers=[], orelse=[], finalbody=finish)]
    ast.fix_missing_locations(tree)
    exec(compile(tree,'<SSE complete-quote CPU instrumentation>','exec'),namespace)


def full_quote_stock(code):
    reconstruction = importlib.import_module('algobench.sse_reconstruction')
    accumulator = [0,0]
    namespace = dict(vars(reconstruction),_quote_clock=time.thread_time_ns,_quote_acc=accumulator)
    # Calibrate the exact timer/try/finally bracket in short independent blocks.
    timed_quote_function('def quote(side):\n    return None\n',namespace)
    samples = []
    for _ in range(20):
        accumulator[:] = [0,0]
        for _ in range(2000):
            namespace['quote']('B')
        samples.append(accumulator[0]/accumulator[1])
    bias = max(samples)+50.0  # Extra 50 ns per call keeps the quote lower bound conservative.
    accumulator[:] = [0,0]
    timed_quote_function(inspect.getsource(reconstruction.reconstruct_sse_orders),namespace)
    events = speed.source(code)
    value = namespace['reconstruct_sse_orders'](events,window_spec=speed.SPEC)
    del value
    lower = max(0,accumulator[0]-accumulator[1]*bias)/1e9
    return dict(code=code,quote_raw_cpu_seconds=accumulator[0]/1e9,
        quote_calls=accumulator[1],quote_lower_cpu_seconds=lower,
        calibrated_bracket_upper_ns=bias)


def measure_quote_share(day,codes,root):
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
        rows = list(pool.map(full_quote_stock,codes,chunksize=1))
    measured = json.loads((root/'speed'/f'{day}-summary.json').read_text())
    original = json.loads((root/'speed'/f'{day}-reconstruction.json').read_text())
    quote_lower = sum(row['quote_lower_cpu_seconds'] for row in rows)
    numerator = max(0,original['production_call_cpu_seconds']-quote_lower)
    return dict(date=day,stocks=len(rows),production_cpu_seconds=measured['production_cpu_seconds'],
        uninstrumented_reconstruction_cpu_seconds=original['production_call_cpu_seconds'],
        quote_raw_cpu_seconds=sum(row['quote_raw_cpu_seconds'] for row in rows),
        quote_lower_cpu_seconds=quote_lower,nonquote_upper_cpu_seconds=numerator,
        nonquote_upper_fraction=numerator/measured['production_cpu_seconds'],
        quote_calls=sum(row['quote_calls'] for row in rows),
        bracket_upper_ns_range=[min(row['calibrated_bracket_upper_ns'] for row in rows),
                                max(row['calibrated_bracket_upper_ns'] for row in rows)],
        definition='uninstrumented reconstruction CPU minus complete-quote CPU lower bound; includes all validation and logical materialization outside quote',
        reconstruction_source_sha256=sha(reconstruction_path()))


def reconstruction_path():
    return Path(importlib.import_module('algobench.sse_reconstruction').__file__)


def measure_speed(day, codes, root):
    pre = speed.measured_phase(day, codes, 'prestate', root)
    logical = speed.measured_phase(day, codes, 'reconstruction', root)
    totals = {r['code']:r['wall_seconds'] for r in pre['stocks']}
    for row in logical['stocks']:
        totals[row['code']] += row['wall_seconds']
    for phase, value in (('prestate',pre),('reconstruction',logical)):
        write(root/'speed'/f'{day}-{phase}.json',{k:v for k,v in value.items() if k!='stocks'})
    summary = dict(date=day, production_wall_seconds=pre['wall_seconds']+logical['wall_seconds'],
        production_cpu_seconds=pre['cpu_seconds']+logical['cpu_seconds'],
        cpu_microseconds_per_event=(pre['cpu_seconds']+logical['cpu_seconds'])*1e6/len(speed.EVENTS),
        heaviest_stock=dict(code=max(totals,key=totals.get),seconds=max(totals.values())))
    if day == '2026-06-30':
        import cProfile
        import pstats
        events = speed.source('600584')
        windows = speed.split_event_windows(speed.canonicalize_event_block(events,window_spec=speed.SPEC))
        profile = cProfile.Profile()
        profile.enable()
        speed.build_event_prestate(windows,top_n=10,trade_lookback_ms=1000,accelerated=True,
            replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True))
        speed.reconstruct_sse_orders(events,window_spec=speed.SPEC,
            replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True))
        profile.disable()
        functions=[dict(file=k[0],line=k[1],function=k[2],calls=v[1],own_seconds=v[2],cumulative_seconds=v[3])
                   for k,v in pstats.Stats(profile).stats.items()]
        write(root/'speed/profile.json',dict(date=day,code='600584',functions=sorted(functions,key=lambda r:-r['cumulative_seconds'])))
    return summary


def main(args):
    global speed, build_depth_checkpoints
    import measure_sse_production_r3 as speed
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        raise RuntimeError('verification requires wenjie')
    production_sources = (
        ('snapshot.orderbook', 'lv2_snapshot_workspace/src/snapshot/orderbook.py'),
        ('snapshot.sse_orderbook', 'lv2_snapshot_workspace/src/snapshot/sse_orderbook.py'),
        ('algobench.sse_reconstruction', '因子/algobench/src/algobench/sse_reconstruction.py'),
        ('algobench.event_prestate', '因子/algobench/src/algobench/event_prestate.py'))
    if args.production_revision:
        # Only committed main-ancestor source is loaded, without changing the checkout.
        load_production_revision(args.production_revision)
    source_identity = {path:subprocess.check_output(['git','rev-parse',
        f'{args.production_revision or "HEAD"}:{path}'],text=True).strip() for module,path in production_sources}
    if sha(speed.REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json') != '1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a':
        raise speed.CacheIntegrityError('input admission identity differs')
    audit = json.loads((speed.REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json').read_text())
    # Snapshots are not consumed by any of these production functions.
    audit = dict(audit, pages=[p for p in audit['pages'] if p['table'] in ('order','trade','cancel')])
    HOT.mkdir(exist_ok=True)
    speed.HOT = HOT
    summaries = []
    for day in args.days:
        start = speed.scope_sample()
        paths = speed.stage_day(day, audit, HOT)
        frames = [pd.concat([pd.read_parquet(p) for p in paths[t]], ignore_index=True)
                  for t in ('order','trade','cancel')]
        if args.mode == 'micro':
            frames = [f.loc[f.code.astype(str).str.slice(0,6).eq('600584')] for f in frames]
        speed.EVENTS = speed.canonical_tables(frames, day)
        speed.EVENTS = speed.EVENTS.loc[speed.EVENTS.code.str.slice(0,3).isin(speed.A_PREFIXES)].reset_index(drop=True)
        del frames
        speed.INDICES = speed.EVENTS.groupby('code', sort=False).indices
        costs = {r['code']:r['wall_seconds'] for r in load_receipts(speed.R2/'receipts'/f'{day}.jsonl.gz')}
        codes = sorted(speed.INDICES, key=lambda c:(-costs.get(c, 0), c))
        ready = speed.scope_sample()
        if args.mode in ('baseline', 'compare'):
            rows = []
            with ProcessPoolExecutor(max_workers=16, mp_context=multiprocessing.get_context('fork')) as pool:
                for future in as_completed([pool.submit(verify_stock, code) for code in codes]):
                    rows.append(future.result())
            differences = []
            if args.mode == 'compare':
                reference = {r['code']:r for r in load_receipts(args.root/'baseline'/f'{day}.jsonl.gz')}
                if set(reference) != set(codes):
                    raise RuntimeError('stock universe differs')
                differences = [dict(code=r['code'],before=scientific(reference[r['code']]),after=scientific(r))
                    for r in rows if scientific(reference[r['code']]) != scientific(r)]
            path = args.root/args.mode/f'{day}.jsonl.gz'
            path.parent.mkdir(parents=True, exist_ok=True)
            retained = rows if args.mode == 'baseline' else [dict(code=r['code'],events=r['events'],
                scientific_sha256=digest(scientific(r)),reference_scientific_sha256=digest(scientific(reference[r['code']]))) for r in rows]
            payload = gzip.compress(('\n'.join(json.dumps(r, separators=(',',':')) for r in sorted(retained,key=lambda r:r['code']))+'\n').encode(),mtime=0)
            path.write_bytes(payload)
            if path.read_bytes() != payload:
                raise RuntimeError('fingerprint readback differs')
            last = speed.scope_sample()
            summary = dict(date=day, stocks=len(rows), events=len(speed.EVENTS),
                compute_wall_seconds=last['wall']-ready['wall'], compute_cpu_seconds=last['cpu']-ready['cpu'],
                preparation_wall_seconds=ready['wall']-start['wall'],
                differences=differences, error_stocks=[r for r in rows if any('error' in v for v in r['outputs'].values())],
                receipt_sha256=sha(path))
        elif args.mode == 'micro':
            summary = measure_micro(day, args.revisions)
        elif args.mode == 'attribution':
            summary = measure_attribution(day, codes, args.root)
        elif args.mode == 'quote-share':
            summary = measure_quote_share(day,codes,args.root)
        else:
            summary = measure_speed(day, codes, args.root)
        summaries.append(summary)
        write(args.root/args.mode/f'{day}-summary.json', summary)
        print(json.dumps(summary), flush=True)
        if args.bundle and args.mode == 'compare' and day in ('2026-06-30','2026-05-06'):
            measured = measure_speed(day, codes, args.root)
            write(args.root/'speed'/f'{day}-summary.json', measured)
            print(json.dumps(measured), flush=True)
            if day == '2026-06-30':
                attributed = measure_attribution(day, codes, args.root)
                write(args.root/'attribution'/f'{day}-summary.json', attributed)
                print(json.dumps(attributed), flush=True)
                revision = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
                try:
                    micro = measure_micro(day, args.revisions)
                    write(args.root/'micro'/f'{day}-summary.json', micro)
                    print(json.dumps(dict(date=day,micro_equal=micro['all_equal'])),flush=True)
                finally:
                    load_production_revision(revision)
        speed.EVENTS, speed.INDICES = None, None
        speed.remove_day(HOT/day, paths, args.root/args.mode)
    write(args.root/args.mode/'summary.json', dict(days=summaries,
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        production_revision=args.production_revision or subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        production_source_blobs=source_identity,
        workers=16, native_threads=1, interpreter=os.sys.executable))
    HOT.rmdir()


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--mode',choices=('baseline','compare','speed','micro','attribution','quote-share'),required=True)
    parser.add_argument('--days',nargs='+',default=list(DAYS))
    parser.add_argument('--production-revision',help='Load committed main-ancestor production sources for an exact baseline')
    parser.add_argument('--bundle',action='store_true',help='Reuse admitted in-memory days for V2, V3, attribution and heavy-stock comparison')
    parser.add_argument('--revisions',nargs='+',default=['d5e487a0','76789a65','1c738664','38391f13'])
    main(parser.parse_args())
