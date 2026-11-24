"""Coordinate two XSHG memory-only passes, exact reductions and runtime acceptance."""
from __future__ import annotations

import argparse
import ast
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from copy import copy
from dataclasses import asdict
import gc
import gzip
import hashlib
from functools import lru_cache
import json
import math
import multiprocessing
import os
from pathlib import Path
import runpy
import subprocess
import threading
import tempfile
import time
import traceback
from types import SimpleNamespace

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import numpy as np
import pandas as pd
import pyarrow as pa

from algobench.artifact_io import ObjectPublication, publish_file
from algobench.durable_control import durable_json,durable_bytes
from algobench.formal_model328_manifest import content_hash
from algobench.formal_sse_calibration import (
    collect_kernels, collect_structural, finish_kernel_summary, kernel_config, kernel_summary_sink,
    bind_marketability, scope_manifest,
)
from algobench.formal_sse_inputs import load_memory_day, stock_row_identity, FIELDS
from algobench.formal_calibration_quantiles import merge_equal_stock_days, WeightedSupportRun
from algobench.formal_calibration_scope import CORRECTED344_GROUPS
from algobench.formal_production_audit import sum_censoring_counts
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_price_units import resolve_quote_tick_metadata
from algobench.sse_phase import SSEDayExcluded
from sirui_trading_window import active_monotonic
import run_sse_adapter_acceptance as adapter
from algobench.formal_sse_calibration_records import cleaned, support_identity
import run_open5m_real_data_calibration as day_runner
import build_open5m_selected_date_calibration_result as reducer
from calibrate_kernel_scales import calibrate_hierarchical_kernel_scales
from factor_computation_sse_phases import OUTPUT as PHASE_ROOT, read_day
from certify_sse_native_replay_r2 import SPEC

REPO = Path(__file__).resolve().parents[1]
MOUNT = Path('/home/wenjie/hdd-store')
SCOPE = '4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666'
FIXED_STOCK_REPLAY_BYTES = 512 * 1024**2
STATE = {}
DAY_CONTEXT = {}
ORIGINAL_CHANNEL_WORKER = adapter.channel_worker
WORKER_PROFILES = {}


def capacity_roots(args):
    paths = (args.output, args.control, args.hot)
    if not args.timing_only:
        return paths
    campaigns = ('sse-h2-h3-speed-20261027', 'sse-cpp-calibration-20261122',
                 'sse-cpp-calibration-20261124')
    for name in campaigns:
        roots = (MOUNT/'outputs/sirui'/name, Path('/home/wenjie/.local/state/sirui')/name,
                 Path('/tmp')/('wenjie-'+name))
        if all('..' not in path.parts and path.is_relative_to(root) for path,root in zip(paths,roots)):
            return roots
    raise ValueError('bounded calibration paths must remain in one registered namespace')


def profile_worker_call(kind, function, *args):
    root=STATE.get('function_profile_root')
    if root is None:
        return function(*args)
    import cProfile
    path=Path(root)/f'{kind}-{os.getpid()}.pstats'
    profiler=WORKER_PROFILES.setdefault(str(path),cProfile.Profile(timer=time.thread_time))
    try:
        return profiler.runcall(function,*args)
    finally:
        path.parent.mkdir(parents=True,exist_ok=True)
        profiler.dump_stats(str(path))
from algobench.audits.server_inputs import bounded as BOUNDED_INPUTS
ORIGINAL_BOUNDED_READER = BOUNDED_INPUTS._read_one


class PhaseSampler:
    def __init__(self):
        self.stop=threading.Event()
        self.samples=[]
        self.thread=threading.Thread(target=self.sample,daemon=True)

    def sample(self):
        while True:
            value=adapter.scope_sample()
            self.samples.append(dict(active_seconds=value['wall'],cpu_seconds=value['cpu_seconds'],
                memory_bytes=value['memory_bytes']))
            if self.stop.wait(.25):
                return

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self,*error):
        self.stop.set()
        self.thread.join()


@contextmanager
def resource_lease(ledger, slots, memory_bytes=0):
    if ledger is None:
        yield
        return
    while True:
        stop=DAY_CONTEXT.get('stop')
        if stop is not None and stop.is_set():
            raise RuntimeError('D7 stopped resource admission')
        with ledger.child_admission() as token:
            if token is not None:
                lease = None
                while lease is None:
                    if stop is not None and stop.is_set():
                        raise RuntimeError('D7 stopped resource admission')
                    lease = ledger.acquire(slots,memory_bytes,label='sse_external',admission_token=token)
                    if lease is None:
                        time.sleep(.01)
                break
        time.sleep(.01)
    try:
        yield
    finally:
        lease.release()


def raw_day_limit(overlap_days):
    return 16*1024**3//min(overlap_days,4)


@contextmanager
def raw_day_lease(budget,stop,maximum):
    if budget is None:
        yield None
        return
    while not budget.reserve(maximum):
        if stop.is_set():raise RuntimeError('D7 stopped raw-memory admission')
        time.sleep(.01)
    reserved=maximum
    def shrink(size):
        nonlocal reserved
        if type(size) is not int or not 0<=size<=reserved:
            raise ValueError('retained raw bytes exceed their admitted maximum')
        budget.release(reserved-size)
        reserved=size
    try:
        if stop.is_set():raise RuntimeError('D7 stopped raw-memory admission')
        yield shrink
    finally:
        budget.release(reserved)


def ledger_channel_worker(channel):
    enabled=gc.isenabled()
    gc.disable()
    try:
        with resource_lease(STATE.get('resource_ledger'),1,2*1024**3):
            return profile_worker_call('clock',ORIGINAL_CHANNEL_WORKER,channel)
    finally:
        if enabled:gc.enable()


def batch_identity_worker(table):
    from algobench.formal_sse_inputs import batch_stock_row_identities
    with resource_lease(STATE.get('resource_ledger'),1,4*1024**3):
        identities=batch_stock_row_identities(STATE['identity_frames'][table],FIELDS[table])
    return dict(code=table,status='completed',identities=identities,worker_pid=os.getpid())


class StockExecutor:
    def __init__(self,pool,ledger):
        self.original_pool=pool
        self.ledger=ledger
        self.pool_options=dict(max_workers=getattr(pool,'_max_workers',16),
            mp_context=getattr(pool,'_mp_context',None) or multiprocessing.get_context(),
            initializer=getattr(pool,'_initializer',None),initargs=getattr(pool,'_initargs',()))
        self.memory_pool_recycles=0
        self.recycled_without_progress=False
        self.bind_pool(pool)

    def bind_pool(self,pool):
        from snapshot.day_pipeline import SharedCompute
        self.shared=SharedCompute(pool,workers=16,memory_bytes=64*1024**3,resource_ledger=self.ledger)
        self.pool=pool

    @contextmanager
    def borrow_pool(self):
        try:
            yield self
        finally:
            if self.pool is not self.original_pool:
                self.pool.shutdown(wait=True)

    def recycle_idle_workers(self):
        if self.recycled_without_progress or self.shared.active:
            return False
        # 空闲子进程仍可保留分配器页；父进程已保存完成结果。
        self.pool.shutdown(wait=True)
        self.bind_pool(ProcessPoolExecutor(**self.pool_options))
        self.recycled_without_progress=True
        self.memory_pool_recycles+=1
        return True

    def submit(self,function,*args,**kwargs):
        while True:
            future=self.shared.try_submit(4*1024**3,function,*args,**kwargs)
            if future is not None:
                self.recycled_without_progress=False
                return future
            self.shared.wait_change()

    def terminate_workers(self):
        self.pool.terminate_workers()


def initialize_day_process(args,identity,catalog,scales,ledger_path,stop,raw_budget=None):
    global DAY_CONTEXT
    DAY_CONTEXT=dict(args=args,identity=identity,catalog=catalog,scales=scales,
        ledger_path=ledger_path,stop=stop,raw_budget=raw_budget)


def ready_day_process():
    return os.getpid()


def record_day_read(path,day):
    import fcntl
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.with_suffix('.lock').open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        try:
            dates=json.loads(path.read_text()) if path.exists() else []
            cold=day not in dates
            if cold:
                durable_json(path,[*dates,day])
            return cold
        finally:
            fcntl.flock(handle,fcntl.LOCK_UN)


def collect_day_process(task, paired_scales=None):
    from snapshot.resource_ledger import ResourceLedger
    ctx=DAY_CONTEXT
    if ctx['stop'].is_set():
        raise RuntimeError('calibration stopped before dispatch')
    args=copy(ctx['args'])
    args.resource_ledger=ResourceLedger(ctx['ledger_path'],16,64*1024**3)
    args.defer_acceptance=True
    args.stop_event=ctx['stop']
    campaign=Calibration(args)
    campaign.identity=ctx['identity']
    phase,day,codes=task
    try:
        from algobench.audits.server_inputs import Budget
        BOUNDED_INPUTS._read_one=ORIGINAL_BOUNDED_READER
        budget=Budget(args.control/'query-budget'/phase/day)
        budget.value['XSHG'].update(max_queries=300,max_bytes=8_000_000_000)
        budget.install('sse-public340-'+phase+'-day')
        with raw_day_lease(ctx.get('raw_budget'),ctx['stop'],raw_day_limit(args.overlap_days)) as resize:
            args.raw_day_resize=resize
            if paired_scales is not None:
                return campaign.collect_fixed_stock_day(day,codes,ctx['catalog'],paired_scales)
            return campaign.collect_day(phase,day,codes,ctx['catalog'],ctx['scales'])
    except BaseException as error:
        print(json.dumps(dict(event='day_failed', phase=phase, date=day,
            error=str(error), traceback=traceback.format_exc()), ensure_ascii=False), flush=True)
        ctx['stop'].set()
        raise


def canonical(value):
    return json.dumps(cleaned(value), ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()


def sha(path):
    from algobench.artifact_io import sha256
    publication = ObjectPublication.for_path(Path(path))
    if publication is not None:
        return publication.readback_sha256(Path(path))
    return sha256(Path(path))


def signed(value):
    return {**value, 'content_sha256': hashlib.sha256(canonical(value)).hexdigest()}


def check_signed(value):
    if value.get('content_sha256') != hashlib.sha256(canonical(
            {k: v for k, v in value.items() if k != 'content_sha256'})).hexdigest():
        raise ValueError('calibration receipt content changed')
    return value


def calibration_scorer_ast(source,ignored_functions=('score_response_template',)):
    """Kernel and structural collectors do not call the response-template scorer."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in ignored_functions:
            node.body=[ast.Pass()]
            node.args=ast.arguments(posonlyargs=[],args=[],kwonlyargs=[],kw_defaults=[],defaults=[])
        if isinstance(node, ast.ImportFrom) and node.module=='formal_response_templates':
            node.names=[item for item in node.names if item.name not in ('THETA_PRICE_TICKS','THETA_MARKETABILITY_TICKS')]
    return ast.dump(tree,include_attributes=False)


def coordinator_scientific_ast(source):
    selected={'stock_worker','collect_stock_support','monitor_censoring','make_pack','freeze_kernels','freeze_structural',
        'SpecialGapSink','prepare_day','select_full_period_p75','check_day_determinism'}
    tree=ast.parse(source)
    nodes=[node for node in ast.walk(tree) if isinstance(node,(ast.FunctionDef,ast.ClassDef)) and node.name in selected]
    class RemoveTiming(ast.NodeTransformer):
        def visit_Assign(self,node):
            if any(isinstance(target,ast.Name) and target.id in ('mark','cpu_mark') or isinstance(target,ast.Subscript)
                    and isinstance(target.slice,ast.Constant) and isinstance(target.slice.value,str)
                    and target.slice.value.endswith('_seconds') for target in node.targets):
                return None
            return self.generic_visit(node)
        def visit_Call(self,node):
            node.keywords=[item for item in node.keywords if item.arg is None or not item.arg.endswith('_seconds')]
            return self.generic_visit(node)
        def visit_Expr(self,node):
            call=node.value
            if (isinstance(call,ast.Call) and isinstance(call.func,ast.Attribute) and call.func.attr=='publish'
                    and call.args and isinstance(call.args[0],ast.Constant)
                    and str(call.args[0].value).endswith('_timing.json')):
                return None
            return self.generic_visit(node)
    return ast.dump(RemoveTiming().visit(ast.Module(body=nodes,type_ignores=[])),include_attributes=False)


@lru_cache(maxsize=None)
def coordinator_scientific_sha(revision=None):
    source=(Path(__file__).read_text(encoding='utf8') if revision is None else
        subprocess.check_output(['git','show',revision+':scripts/run_sse_public340_calibration.py'],cwd=REPO,text=True,encoding='utf8'))
    return hashlib.sha256(coordinator_scientific_ast(source).encode()).hexdigest()


def compatible_kernel_checkpoint(prior,current):
    left,right=prior.get('scientific_code',{}),current.get('scientific_code',{})
    if {k:v for k,v in prior.items() if k not in ('scientific_code','content_sha256')} != {
            k:v for k,v in current.items() if k not in ('scientific_code','content_sha256')}:
        return False
    old,new=left.get('files',{}),right.get('files',{})
    allowed={
        '因子/algobench/src/algobench/formal_scorers.py':('score_response_template',),
        '因子/algobench/src/algobench/artifact_io.py':('for_path','publication_staging'),
        '因子/algobench/src/algobench/formal_f40_stages.py':('_archive_reader','file_sha256','_extract_f40_archive','acquire'),
        'scripts/build_open5m_selected_date_calibration_result.py':('_selected_runs',),
        'scripts/calibrate_open5m_f40_stages.py':None}
    changed={name for name in old if old[name]!=new[name]}
    if set(old)!=set(new) or not changed or not changed<=set(allowed):
        return False
    for path in changed:
        source=subprocess.check_output(['git','show','9411eed33aa39525f53c74f2cbb3d571540bf802:'+path],cwd=REPO)
        target=(REPO/path).read_bytes()
        if (hashlib.sha256(source).hexdigest()!=old[path] or hashlib.sha256(target).hexdigest()!=new[path]
                or allowed[path] is not None and calibration_scorer_ast(source.decode(),allowed[path])!=calibration_scorer_ast(target.decode(),allowed[path])):
            return False
    return True


def monitor_censoring(value, scales):
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_scorers import score_aggressive_burst, _aggressive_cluster_artifact
    from algobench.formal_scoring_workspace import ScoringWorkspace
    from algobench.formal_chains import aggressive_observation_spec
    from algobench.formal_aggregation import _bool_array, factor_observability
    from algobench.formal_production_audit import aggressive_censoring_counts
    params = ScoreParameters(theta_wall_seconds=scales['theta_wall_seconds'],
        theta_events=scales['theta_events'], theta_qty=scales['theta_qty'])
    required=('event_leg','action_order_id','opponent_depth_topn_pre','recent_trade_qty_pre')
    prestate=value.event_prestate.loc[:,[name for name in required if name in value.event_prestate]]
    artifacts = SimpleNamespace(lifecycle=value.lifecycle, event_prestate=prestate,
        pair_stock_context=None)
    with ScoringWorkspace().activate():
        scored = score_aggressive_burst(artifacts, params, specification_id='f26_adjacent_v2')
        cluster = _aggressive_cluster_artifact(artifacts, params, specification_id='f26_adjacent_v2')
    lifecycle = value.lifecycle
    if lifecycle.order_id.duplicated().any():
        raise ValueError('lifecycle order_id must be unique')
    context = SimpleNamespace(
        order_id=pd.to_numeric(lifecycle.order_id, errors='raise').to_numpy(dtype=np.int64),
        lifecycle_quality_mask=_bool_array(lifecycle.observable_for_lifecycle),
        count_base_mask=_bool_array(lifecycle.count_eligible_pre),
    )
    scores = scored.scores.reindex(context.order_id).to_numpy(float)
    anchors = scored.horizon_anchors.reindex(context.order_id)
    observable = factor_observability(anchors, aggressive_observation_spec('f26_adjacent_v2', params),
        window_spec=SPEC).to_numpy(bool)
    return aggressive_censoring_counts(context, cluster.nodes.order_id, scores, observable)


class SpecialGapSink:
    required_columns = ('price_gate_lane', 'special_marketability_tick_gap')

    def __init__(self):
        self.count = 0

    def begin(self, **kwargs):
        pass

    def consume_view(self, view):
        lane = np.asarray(view.array('price_gate_lane'))
        gap = np.asarray(view.array('special_marketability_tick_gap'), dtype=np.float64)
        self.count += int(np.count_nonzero((lane == 'special_or_marketable') & (gap > 0)))

    def finish(self, **kwargs):
        return self.count

    def abort(self, error):
        pass

    def retained_bytes(self):
        return 0


def uses_structural_pruning(row):
    threshold = STATE.get('structural_pruned_min_rows')
    return threshold is not None and sum(row['rows'].values()) >= threshold


def uses_structural_sharding(row):
    threshold = STATE.get('structural_shard_min_rows')
    return threshold is not None and sum(row['rows'].values()) >= threshold


@contextmanager
def structural_shard_workers(row):
    ledger = STATE.get('resource_ledger')
    if ledger is None or not uses_structural_sharding(row):
        yield 1
        return
    from snapshot.resource_ledger import scope_memory_headroom
    lease = None
    with ledger.child_admission() as admission:
        if admission is not None:
            deadline = time.monotonic()+2.0
            while True:
                lease = ledger.acquire(3, 5*1024**3, allow_fewer=True,
                    label=f"sse-structural:{STATE['day']}/{row['code']}", admission_token=admission,
                    headroom_bytes=scope_memory_headroom(reserve_bytes=12*1024**3))
                if (lease is not None and lease.slots == 3) or time.monotonic() >= deadline:
                    break
                if lease is not None:
                    lease.release()
                time.sleep(.05)
    if lease is None:
        yield 1
    else:
        with lease:
            yield 1+lease.slots


def collect_stock_support(row, value, quote, phase, *, hot, scales, replay=None, diagnostic_sinks=()):
    if phase == 'kernel':
        entry = {}
        gap = SpecialGapSink()
        mark = active_monotonic()
        row['kernel'] = collect_kernels(value, window_spec=SPEC, quote=quote,
            config=STATE['config'], marketability_out=entry, diagnostic_sinks=(gap,), candidate_replay=replay)
        row['kernel_collect_seconds'] = active_monotonic()-mark
        row['special_positive_gap_edges'] = gap.count
        row['supports'] = {'theta_marketability_ticks': entry['sample'].support}
    else:
        telemetry = {}
        threshold = STATE.get('structural_pruned_min_rows')
        use_pruned_windows = uses_structural_pruning(row)
        mark = active_monotonic()
        from algobench.formal_bbo_response_features import native_price_window_execution
        price_window_build = STATE.get('pruned_price_window_build') if use_pruned_windows else None
        with (stock_pair_math(None, frozen=False) if use_pruned_windows else nullcontext()), \
                native_price_window_execution(price_window_build), \
                structural_shard_workers(row) as pair_workers:
            result, facts, lineage, variants = collect_structural(value, window_spec=SPEC, quote=quote,
                scales=scales, f40_source_path=hot/'f40_sources'/f'{quote.code}.parquet',
                telemetry_out=telemetry, method_version=3, candidate_replay=replay,
                diagnostic_sinks=diagnostic_sinks, pair_workers=pair_workers)
        if threshold is not None:
            telemetry['structural_pair_backend'] = 'pruned_windows' if use_pruned_windows else 'frozen_native'
        row['structural_collect_seconds'] = active_monotonic()-mark
        row.update(supports=dict(result.supports), variants=variants, f40_source=facts,
            lineage=lineage, collector_seconds=dict(result.telemetry.collector_seconds), execution=telemetry)
        row['special_positive_gap_edges'] = telemetry['special_positive_gap_edges']
        mark = active_monotonic()
        row['censoring'] = monitor_censoring(value, scales)
        row['d9_seconds'] = active_monotonic()-mark
    finish_stock_support(row)


def finish_stock_support(row):
    if row['special_positive_gap_edges']:
        raise ValueError('SSE special lane has positive-gap edges')
    row['support_identity'] = {name: support_identity(run) for name, run in row['supports'].items()}
    row['variant_identity'] = {name: support_identity(run) for name, run in row.get('variants', {}).items()}
    row['status'] = 'passed'


def stock_worker(code):
    start, cpu = active_monotonic(), time.process_time()
    enabled = gc.isenabled()
    gc.disable()
    try:
        day, phase = STATE['day'], STATE['phase']
        status = STATE['phases'][code]
        frames = [STATE['raw'].table_frames[name].get(code) for name in FIELDS]
        rows = {name: 0 if frame is None else len(frame) for name, frame in zip(FIELDS, frames)}
        identity = {}
        for name, frame in zip(FIELDS, frames):
            if STATE.get('input_identities') is not None:
                identity[name]=STATE['input_identities'][name].get(code)
            elif frame is not None:
                identity[name] = stock_row_identity(frame, FIELDS[name], frame.dtypes.to_dict())
            else:
                identity[name] = None
        row = dict(code=code, rows=rows, input_identity=identity, phase_present=status.present,
            special_positive_gap_edges=0)
        if status.excluded:
            return {**row, 'status': 'excluded', 'reason': 'certified_phase'}
        if not any(rows.values()):
            return {**row, 'status': 'no_evidence', 'reason': 'empty_three_table_stock_day'}
        template = {name: STATE['templates'][name] for name in FIELDS}
        frames = [template[name].iloc[:0] if frame is None else frame
            for name, frame in zip(FIELDS, frames)]
        frames = [frame if frame.data_time.dtype == np.dtype('datetime64[ns]')
            else frame.assign(data_time=pd.to_datetime(frame.data_time, format='mixed')) for frame in frames]
        mark = active_monotonic()
        from algobench.formal_sse_inputs import stock_event_stream
        events = stock_event_stream(*frames, day=day)
        row['normalize_seconds'] = active_monotonic()-mark
        mark = active_monotonic()
        shared = STATE.get('fixed_stock_preparation')
        value, diagnostics = adapter.build_public_input(events, window_spec=SPEC,
            channel_index=STATE['clocks'][int(events.channel_no.iloc[0])], phase=status,
            kernel_projection=phase == 'kernel' and shared is None,
            calibration_projection=phase == 'structural' or shared is not None)
        row.update(events=len(events), orders=len(value.lifecycle), public_input_seconds=active_monotonic()-mark,
            adapter_phases=diagnostics['phases'])
        quote = resolve_quote_tick_metadata(date=day, code=code, exchange='XSHG')
        if shared is None:
            collect_stock_support(row, value, quote, phase, hot=STATE['hot'], scales=STATE['scales'])
            return row
        second = dict(row)
        pruned_windows = uses_structural_pruning(row)
        if uses_structural_sharding(row):
            collect_stock_support(row, value, quote, 'kernel', hot=STATE['hot'], scales=None)
            started, cpu_mark = active_monotonic(), time.process_time()
            collect_stock_support(second, value, quote, 'structural', hot=shared['hot'],
                scales=shared['scales'])
        elif pruned_windows or shared.get('fuse_native_candidates',False):
            started, cpu_mark = active_monotonic(), time.process_time()
            config = STATE['config']
            sink, gap, entry = kernel_summary_sink(quote, config), SpecialGapSink(), {}
            native = shared['structural_native_options'] if not pruned_windows else None
            with stock_pair_math(native, frozen=True) if native else nullcontext():
                collect_stock_support(second, value, quote, 'structural', hot=shared['hot'],
                    scales=shared['scales'], diagnostic_sinks=(sink, gap))
            second['execution']['shared_pair_collection'] = True
            second['execution']['native_shared_pair_collection'] = native is not None
            row['kernel'] = finish_kernel_summary(value, sink, window_spec=SPEC, quote=quote,
                config=config, marketability_out=entry)
            row.update(supports={'theta_marketability_ticks': entry['sample'].support},
                special_positive_gap_edges=gap.count, kernel_collect_seconds=0.)
            finish_stock_support(row)
        else:
            from algobench.formal_memory_pairs import CurrentRunPairReplay
            from algobench.formal_pair_reducers import PAIR_REDUCER_STREAM_COLUMNS
            native = shared['structural_native_options']
            replay = CurrentRunPairReplay(value, window=SPEC, quote=quote,
                columns=() if native else PAIR_REDUCER_STREAM_COLUMNS, budget=shared['budget'],
                capture_candidates=not native)
            try:
                collect_stock_support(row, value, quote, 'kernel', hot=STATE['hot'], scales=None, replay=replay)
                started, cpu_mark = active_monotonic(), time.process_time()
                with stock_pair_math(native, frozen=bool(native)) if native else nullcontext():
                    collect_stock_support(second, value, quote, 'structural', hot=shared['hot'],
                        scales=shared['scales'], replay=replay)
            finally:
                replay.close()
        second.update(worker_seconds=active_monotonic()-started,
            cpu_seconds=time.process_time()-cpu_mark+structural_child_cpu(second),
            worker_pid=os.getpid(), shared_stock_preparation=True)
        row['shared_structural_result'] = second
        return row
    except SSEDayExcluded as error:
        return dict(code=code, status='excluded', reason=error.reason)
    except Exception as error:
        return dict(code=code, status='error', error=str(error), traceback=traceback.format_exc())
    finally:
        gc.collect(0)
        if enabled:
            gc.enable()
        # Timings are attached by the wrapper so early returns remain measured.


@contextmanager
def stock_pair_math(options, *, frozen):
    from algobench.formal_pair_native import PairNativeExecution,pair_native_execution
    from algobench.formal_pair_native_bbo import frozen_bbo_math
    from algobench.formal_pair_native_stock import frozen_score_math
    settings = PairNativeExecution(**options, ledger=STATE.get('resource_ledger')) if options else PairNativeExecution()
    with pair_native_execution(settings), frozen_score_math(frozen), \
            frozen_bbo_math(window_exp=frozen, action_amplitudes=frozen):
        yield


def structural_child_cpu(row):
    return row.get('execution', {}).get('structural_pair_shards', {}).get('parallel_child_cpu_seconds', 0.)


def measured_stock_worker(code):
    stop=STATE.get('stop_event')
    if stop is not None and stop.is_set():
        return dict(code=code,status='error',error='earlier stock-day failure stopped this in-flight day')
    start, cpu = active_monotonic(), time.process_time()
    from algobench.formal_calibration_priority_native import calibration_priority_execution
    from algobench.formal_sse_pair_dispatch import sse_pair_dispatch_execution
    from algobench.formal_exactness_native import exact_object_execution
    from algobench.formal_sse_event_order_native import sse_event_order_execution
    frozen_math = STATE.get('frozen_structural_pair_math', False)
    with stock_pair_math(STATE.get('pair_native_options'), frozen=frozen_math), \
            calibration_priority_execution(STATE.get('priority_build')), exact_object_execution(STATE.get('exact_object_build')), \
            sse_event_order_execution(STATE.get('event_order_build')), \
            sse_pair_dispatch_execution(STATE.get('pair_dispatch'),ledger=STATE.get('resource_ledger')) as routes:
        row = profile_worker_call('stock',stock_worker,code)
    if STATE.get('pair_dispatch') is not None:
        row['pair_dispatch']=routes
    if row['status']=='error' and stop is not None:
        stop.set()
    child_cpu = structural_child_cpu(row.get('shared_structural_result') or row)
    row.update(worker_seconds=active_monotonic()-start, cpu_seconds=time.process_time()-cpu+child_cpu,
        worker_pid=os.getpid())
    return row


def validate_stock_rows(rows, codes):
    if sorted(row['code'] for row in rows) != sorted(codes):
        raise ValueError('SSE stock coverage differs')
    errors = [row for row in rows if row['status'] == 'error']
    if errors:
        raise ValueError('D7 unexplained stock day: '+str(errors[:1]))
    if any(row.get('special_positive_gap_edges', 0) for row in rows):
        raise ValueError('SSE positive special-gap invariant failed')


def select_full_period_p75(receipts):
    if len(receipts)!=601 or len({row['date'] for row in receipts})!=601:
        raise ValueError('D8 requires all 601 first-pass receipts')
    ordered=sorted(receipts,key=lambda row:(row['timing']['raw_rows'],row['date']))
    row=ordered[450]
    return dict(date=row['date'],raw_rows=row['timing']['raw_rows'],rank=451,dates=601,
        input_axis='first_pass_retained_three_table_rows',
        daily_receipts_sha256=content_hash([record['content_sha256'] for record in ordered]))


def check_day_determinism(codes,baseline,resource_ledger=None):
    global STATE
    fields=('code','status','reason','rows','input_identity','events','orders','support_identity',
        'variant_identity','censoring','special_positive_gap_edges','f40_source')
    def science(rows):
        return [{key:row[key] for key in fields if key in row} for row in sorted(rows,key=lambda row:row['code'])]
    expected=science(baseline)
    root=STATE['hot']
    results=[]
    try:
        for workers,order in ((1,codes),(16,list(reversed(codes)))):
            with tempfile.TemporaryDirectory(prefix='determinism-',dir=root) as temporary:
                STATE['hot']=Path(temporary)
                if resource_ledger is None:
                    rows,timing=adapter.pool_run(measured_stock_worker,order,budget=600,max_workers=workers)
                else:
                    with ProcessPoolExecutor(max_workers=workers,mp_context=multiprocessing.get_context('fork')) as pool:
                        rows,timing=adapter.pool_run(measured_stock_worker,order,budget=600,max_workers=workers,
                            executor=StockExecutor(pool,resource_ledger))
                validate_stock_rows(rows,codes)
                observed=science(rows)
                if canonical(expected)!=canonical(observed):
                    raise ValueError('H3 determinism differs: '+str(dict(expected=expected,observed=observed)))
                results.append(dict(workers=workers,order=list(order),timing=timing,
                    science_sha256=hashlib.sha256(canonical(observed)).hexdigest()))
    finally:
        STATE['hot']=root
    return dict(passed=True,codes=list(codes),baseline_workers=16,checks=results)


class Calibration:
    def __init__(self, args):
        self.a = args
        self.pub = ObjectPublication(str(MOUNT), 'quota/wenjie',native_control_reads=True)
        self.a.control.mkdir(parents=True, exist_ok=True)
        self.a.hot.mkdir(parents=True, exist_ok=True)
        self.timings = []
        self.receipt_bytes={}
        self.config = kernel_config(method_version=3)
        self.identity = None
        self.fixed_day_input = None
        self.fixed_stock_inputs = None
        self.fixed_stock_scales = None
        self.fixed_stock_results = None
        self.precollected_structural = {}
        self.capacity_objects = None
        self.capacity_registered = {}
        self.f40_inventory_pending = False
        driver = getattr(args, 'prepared_mysql', None)
        self.prepared_mysql = None
        if driver is not None:
            from snapshot.native_doris_prepared import prepared_mysql_identity
            self.prepared_mysql = prepared_mysql_identity(driver)

    def native_options(self, *, f40=False):
        manifest=getattr(self.a,'pair_native_build',None)
        structural_only = getattr(self.a, 'frozen_structural_pair_math', False)
        if manifest is None or structural_only and f40:
            return None
        return dict(enabled=True,fused_stock=True,build_manifest=str(manifest),
            threads=1 if f40 else self.a.pair_native_threads,
            maximum_workspace_bytes=(1024 if f40 else 256)*1024**2,
            maximum_state_bytes=2*1024**3,root_state_bytes=512*1024**2,
            partition_state_bytes=64*1024**2,finalization_state_bytes=512*1024**2)

    def native_identity(self):
        options=self.native_options()
        if options is None:
            return None
        from algobench.formal_pair_native import PairNativeExecution,pair_native_execution,current_native_library
        with pair_native_execution(PairNativeExecution(**options)):
            library=dict(current_native_library().identity)
        if (getattr(self.a,'native_bbo_price_window_count',False)
                and 'bbo_price_window_source_sha256' not in library):
            raise ValueError('pair build lacks the native BBO price window index')
        arithmetic = (dict(structural_math='frozen_float64_ufuncs_v1', kernel_execution=None)
            if getattr(self.a, 'frozen_structural_pair_math', False) else {})
        return dict(library=library,stock_execution=options,f40_execution=self.native_options(f40=True), **arithmetic,
            parent_stock_reservation_bytes=4*1024**3,
            reservation_contract='parent_covers_input_root_all_partition_states_workspace_and_finalization')

    def assignment_identity(self):
        path=getattr(self.a,'f40_assignment_build',None)
        if path is None:return None
        from algobench.formal_calibration_assignment_native import load_calibration_assignment
        native = load_calibration_assignment(str(path))
        if getattr(self.a,'f40_certified_reverse',False) and not native.certified_reverse:
            raise ValueError('F40 assignment build lacks certified reverse solving')
        return dict(build_manifest=str(path),library=native.identity)

    def priority_identity(self):
        path=getattr(self.a,'priority_build',None)
        if path is None:return None
        from algobench.formal_calibration_priority_native import load_calibration_priority
        return dict(build_manifest=str(path),library=load_calibration_priority(str(path)).identity)

    def exact_object_identity(self):
        path=getattr(self.a,'exact_object_build',None)
        if path is None:return None
        from algobench.formal_exactness_native import load_exact_object_library
        return dict(build_manifest=str(path),library=load_exact_object_library(str(path)).identity)

    def event_order_identity(self):
        path=getattr(self.a,'event_order_build',None)
        if path is None:return None
        from algobench.formal_sse_event_order_native import load_sse_event_order
        return dict(build_manifest=str(path),library=load_sse_event_order(str(path)).identity)

    def dispatch_configuration(self):
        path=getattr(self.a,'pair_dispatch_policy',None)
        if path is None:return None
        from algobench.formal_sse_pair_dispatch import load_sse_pair_policy
        policy=load_sse_pair_policy(path)
        options=dict(enabled=True,production_algorithms=True,threads=1,logical_partitions=1,
            build_manifest=str(self.a.pair_dispatch_build),maximum_workspace_bytes=1024**3,
            maximum_state_bytes=2*1024**3)
        return dict(**policy,native_options=options)

    def dispatch_identity(self):
        configuration=self.dispatch_configuration()
        if configuration is None:return None
        from algobench.formal_pair_native import PairNativeExecution,pair_native_execution,current_native_library
        with pair_native_execution(PairNativeExecution(**configuration['native_options'])):
            library=dict(current_native_library().identity)
        return dict(configuration=configuration,library=library,
            parent_stock_reservation_bytes=4*1024**3)

    def publish(self, relative, value):
        relative=Path(relative)
        compressed=(len(relative.parts)==3 and relative.parts[0] in ('kernel','structural')
            and relative.name in ('receipt.json','stocks.json'))
        if compressed:
            relative=relative.with_suffix('.json.gz')
        local = self.a.control / relative
        if compressed:
            raw=(json.dumps(cleaned(value),ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
            durable_bytes(local,gzip.compress(raw,compresslevel=6,mtime=0))
        else:
            durable_json(local, cleaned(value))
        result = self.publish_file(local, self.a.output / relative)
        if compressed and relative.name=='receipt.json.gz':
            self.receipt_bytes[(relative.parts[0],relative.parts[1])]=result['bytes']
        local.unlink()
        return result

    def publish_file(self, local, target):
        digest = sha(local)
        publish_file(local, target, expected_sha256=digest, prepare_parent=False, object_publication=self.pub)
        reference=dict(path=str(target), sha256=digest, bytes=local.stat().st_size)
        self.capacity_registered[str(target)]=reference['bytes']
        return reference

    def references(self):
        from algobench.audits.server_inputs import cfg
        from algobench.formal_reference import load_formal_universe
        catalog, catalog_sha = self.pub.read_json(PHASE_ROOT/'catalog.json', with_sha256=True)
        complete,complete_sha = self.pub.read_json(PHASE_ROOT/'complete.json',with_sha256=True)
        if (complete_sha!='a3ec954eefd4c72526f3aca9e06c02abcd407aaa4739baf0e95b090468af564e'
                or catalog_sha!='cb1509ca339ae6a7d72f6d8ba4437b9309936df4d0e4b80bb038dfa1e3f3f908'):
            raise ValueError('H1 complete receipt or phase catalog identity differs')
        all_dates = sorted(catalog['days'])
        if len(all_dates) != 601:
            raise ValueError('H1 phase inventory is incomplete')
        dates = self.a.dates or all_dates
        if (dates != sorted(set(dates)) or not set(dates) <= set(all_dates)
                or (not self.a.timing_only and dates != all_dates)):
            raise ValueError('formal calibration requires the complete calendar')
        page_model=None
        if getattr(self.a,'page_workload_model',None) is not None:
            from algobench.anchors.sse_reference import load_reference,reference_root
            from algobench.formal_sse_inputs import workload_page_hints
            model=check_signed(self.pub.read_json(self.a.page_workload_model))
            universe=load_reference(reference_root(cfg()),dates)
            if universe.attrs['xshg_reference_identity']!=model['reference_identity']:
                raise ValueError('page workload source differs from accepted L1 reference')
            self.a.page_workloads={day:workload_page_hints(frame,model) for day,frame in universe.groupby('date')}
            page_model=model['content_sha256']
        else:
            universe=load_formal_universe(cfg(),dates,exchanges=('XSHG',))
        members = {day: sorted(frame.code.astype(str)) for day, frame in universe.groupby('date')}
        if set(members) != set(dates):
            raise ValueError('SSE PIT universe missing')
        self.identity = signed(dict(schema_version='sse-public340-calibration-identity-v1',
            daily_control_codec='gzip-v1',
            kernel_config_sha256=self.config.config_hash, scope_sha256=SCOPE,
            structural_config_sha256=sha(self.a.structural_config),
            phase_catalog_sha256=catalog_sha, dates=dates, timing_only=self.a.timing_only,
            stock_keys={day: content_hash(codes) for day, codes in members.items()},
            scientific_code=self.scientific_code(), engineering_kernel=self.a.engineering_kernel_sha256,
            **({"fixed_f40_inputs": self.a.engineering_kernel_sha256} if getattr(self.a,"fixed_stage_inputs",False) else {}),
            coordinator_scientific_sha256=coordinator_scientific_sha()))
        self.identity=signed({k:v for k,v in self.identity.items() if k!='content_sha256'} |
            dict(pair_native_execution=self.native_identity(),f40_assignment_native=self.assignment_identity(),
                priority_native=self.priority_identity(),
                exact_object_native=self.exact_object_identity(),
                event_order_native=self.event_order_identity(),
                pair_dispatch=self.dispatch_identity(),
                **({'prepared_mysql': self.prepared_mysql} if self.prepared_mysql else {}),
                f40_date_schedule=dict(days=self.a.f40_day_concurrency,anchor_days=self.a.f40_anchor_concurrency,borrow_sides=getattr(self.a,'f40_borrow_sides',False),
                    prepared_use_dictionary=not getattr(self.a,'f40_prepared_plain',False),
                    **({'grouped_cost': True} if getattr(self.a,'f40_grouped_cost',False) else {}),
                    **({'grouped_observation': True} if getattr(self.a,'f40_grouped_observation',False) else {}),
                    **({'certified_reverse': True} if getattr(self.a,'f40_certified_reverse',False) else {})),
                structural_reduction_workers=self.a.structural_reduction_workers,
                daily_schedule=dict(overlap_days=self.a.overlap_days,raw_memory_budget_bytes=16*1024**3,
                    parser_threads=getattr(self.a,'parser_threads',4),
                    clock_gc='disabled_during_channel_task',raw_admission='shared_actual_bytes_v1',
                    maximum_raw_day_bytes=raw_day_limit(self.a.overlap_days),
                    **({'group_arrow_pages': True} if getattr(self.a, 'arrow_page_grouping', False) else {}),
                    **({'structural_artifact_workers': 2}
                       if getattr(self.a,'parallel_structural_publication',False) else {}),
                    **({'fixed_native_candidate_stream': 'shared'}
                       if getattr(self.a,'fuse_fixed_native_candidates',False) else {}),
                    **({'structural_price_window_counter': 'native'}
                       if getattr(self.a,'native_bbo_price_window_count',False) else {}),
                    **({'structural_pruned_min_rows': self.a.structural_pruned_min_rows}
                       if getattr(self.a,'structural_pruned_min_rows',None) is not None else {}),
                    **({'structural_shard_min_rows': self.a.structural_shard_min_rows}
                       if getattr(self.a,'structural_shard_min_rows',None) is not None else {}),
                    **({'fixed_day_inputs':'shared_memory'} if getattr(self.a,'reuse_fixed_day_inputs',False) else {}),
                    **({'fixed_stock_replay_bytes': FIXED_STOCK_REPLAY_BYTES,
                        'fixed_stock_preparation': 'per_date'}
                       if getattr(self.a,'share_fixed_stock_preparation',False) else {})),
                batch_input_identities=getattr(self.a,'batch_input_identities',False)))
        self.identity=signed({k:v for k,v in self.identity.items() if k!='content_sha256'} |
            dict(page_workload=dict(model_sha256=page_model,target=getattr(self.a,'page_workload_target',.8))))
        prior = self.pub.read_json(self.a.output/'run_identity.json', optional=True)
        self.fresh_day_checkpoints=False
        if prior is None:
            from cleanup_s3_retired_trials import client
            prefix=self.a.output.relative_to(MOUNT).as_posix()+'/'
            existing=client('wenjie').page(prefix,delimiter='/')
            if (not existing['complete'] or any(child in {prefix+'kernel/',prefix+'structural/'}
                    for child in existing['children']) or any(Path(row['key']).name in
                    {'COMPLETE.json','FROZEN_KERNEL_SCALE_BUNDLE.json','structural_calibration.json'}
                    for row in existing['rows'])):
                raise ValueError('existing calibration outputs have no matching run identity')
            self.fresh_day_checkpoints=True
        if prior is not None and prior != self.identity:
            if not compatible_kernel_checkpoint(prior,self.identity):
                raise ValueError('calibration resume scientific identity differs')
            check_signed(prior)
            self.publish('checkpoint_compatibility.json',signed(dict(
                source_identity_sha256=prior['content_sha256'],target_identity_sha256=self.identity['content_sha256'],
                target_scientific_code=self.identity['scientific_code'],
                changed_functions=['formal_scorers.score_response_template','derived_object_IO'],
                unchanged_ast_outside_function=True,allowed_reuse_phase='kernel',
                source_revision='9411eed33aa39525f53c74f2cbb3d571540bf802',target_revision=self.a.expected_revision)))
            self.identity=prior
            self.compatible_kernel_only=True
        self.publish('run_identity.json', self.identity)
        return dates, members, catalog

    def scientific_code(self):
        from algobench.formal_sse_clock_native import clock_build
        from algobench.formal_sse_order_ledger_native import order_ledger_build
        from algobench.formal_calibration_lineage import scientific_code_identity
        source=scientific_code_identity()
        native=self.native_identity()
        assignment=self.assignment_identity()
        priority=self.priority_identity()
        exact_object=self.exact_object_identity()
        event_order=self.event_order_identity()
        dispatch=self.dispatch_identity()
        clock = clock_build()
        order_ledger = order_ledger_build()
        if all(item is None for item in (native, assignment, priority, exact_object, event_order, dispatch, clock, order_ledger)):
            return source
        return signed(dict(source_identity=source,pair_native_execution=native,
            f40_assignment_native=assignment,priority_native=priority,exact_object_native=exact_object,
            event_order_native=event_order,pair_dispatch=dispatch,
            **({"clock_support_native": clock[1]} if clock else {}),
            **({"order_ledger_native": order_ledger[1]} if order_ledger else {})))

    def accepted(self, phase, day):
        name='receipt.json.gz' if self.identity.get('daily_control_codec')=='gzip-v1' else 'receipt.json'
        path = self.a.output / phase / day / name
        receipt = self.pub.read_json(path, optional=True)
        if receipt is None:
            return None
        if (getattr(self,'compatible_kernel_only',False) and phase!='kernel'
                and receipt.get('execution_scientific_code_sha256')!=self.scientific_code()['content_sha256']):
            raise ValueError('compatibility proof admits only the collected kernel checkpoints')
        check_signed(receipt)
        coordinator=receipt.get('coordinator_scientific_sha256') or coordinator_scientific_sha(
            receipt.get('executed_revision','9411eed33aa39525f53c74f2cbb3d571540bf802'))
        if coordinator!=coordinator_scientific_sha():
            raise ValueError('completed day coordinator science differs')
        if receipt['identity_sha256'] != self.identity['content_sha256']:
            raise ValueError('completed day belongs to different science')
        for item in receipt['artifacts'].values():
            if self.pub.readback_sha256(item['path']) != item['sha256']:
                raise ValueError('completed day artifact changed')
        return receipt

    def prepare_day(self, phase, day, codes, catalog, scales):
        global STATE
        hot = self.a.hot / phase / day
        structural_only = getattr(self.a, 'frozen_structural_pair_math', False)
        native_options = self.native_options() if not structural_only or phase == 'structural' else None
        phase_math = dict(pair_native_options=native_options,
                          frozen_structural_pair_math=structural_only and phase == 'structural',
                          structural_pruned_min_rows=getattr(self.a,'structural_pruned_min_rows',None),
                          structural_shard_min_rows=getattr(self.a,'structural_shard_min_rows',None))
        reuse = getattr(self.a, 'reuse_fixed_day_inputs', False)
        if reuse and phase == 'structural' and self.fixed_day_input is not None:
            if STATE['day'] != day or STATE['phase'] != 'kernel' or set(STATE['phases']) != set(codes):
                raise ValueError('fixed-day input cache differs from the structural date or stock pool')
            telemetry, clock_timing = self.fixed_day_input
            self.fixed_day_input = None
            hot.mkdir(parents=True, exist_ok=True)
            STATE = dict(STATE, phase=phase, scales=scales, hot=hot, **phase_math)
            return (dict(telemetry, cache_state='reused_kernel_phase', reused_from_phase='kernel',
                         elapsed_seconds=0.0, cpu_seconds=0.0),
                    dict(wall_seconds=0.0, cpu_seconds=0.0, reused_from_phase='kernel',
                         source_measurement=clock_timing),
                    adapter.scope_sample())
        import resource
        extraction_cpu=time.process_time()+sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])
        resource_ledger=getattr(self.a,'resource_ledger',None)
        ledger = self.a.control.parent/'cold-read-ledger.json'
        cold = record_day_read(ledger,day)
        parser_threads=getattr(self.a,'parser_threads',4)
        transport = {}
        prepared = (getattr(self, 'identity', None) or {}).get('prepared_mysql')
        if prepared != getattr(self, 'prepared_mysql', None):
            raise ValueError('Doris 预处理客户端与沪市定参签收身份不同')
        if prepared:
            from snapshot.native_doris_prepared import prepared_mysql_factory
            transport['popen_factory'] = prepared_mysql_factory(prepared['path'],expected_sha256=prepared['sha256'])
        with resource_lease(resource_ledger,parser_threads):
            raw, telemetry = load_memory_day(day, maximum_bytes=raw_day_limit(self.a.overlap_days) if resource_ledger else 16*1024**3,
                arrow_threads=parser_threads,
                group_arrow_pages=getattr(self.a, 'arrow_page_grouping', False),
                page_density_history_path=self.a.control/'paging-density.json',
                workload_by_code=getattr(self.a,'page_workloads',{}).get(day),workload_target=getattr(self.a,'page_workload_target',.8),
                **transport)
        resize=getattr(self.a,'raw_day_resize',None)
        if resize is not None:resize(telemetry['raw_retained_bytes'])
        telemetry['cache_state'] = 'first_recorded_task_read' if cold else 'previously_read_task_date'
        telemetry['cpu_seconds']=time.process_time()+sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])-extraction_cpu
        extraction = adapter.scope_sample()
        hot.mkdir(parents=True, exist_ok=True)
        with resource_lease(resource_ledger,1,4*1024**3):
            pa.set_cpu_count(1)
            pa.set_io_thread_count(1)
            phases = read_day(self.pub, catalog['days'][day], scratch=hot)
            statuses = adapter.phase_statuses(phases, codes)
            templates = {name: next(iter(raw.table_frames[name].values())) for name in FIELDS}
            tables = {name: pd.concat(list(raw.table_frames[name].values()), ignore_index=True) for name in FIELDS}
            adapter.DAY = day
            profile_root=self.a.hot/'function-profiles'/phase if self.a.profile_daily_only else None
            STATE=dict(resource_ledger=resource_ledger,function_profile_root=profile_root)
            if resource_ledger is not None:
                adapter.channel_worker=ledger_channel_worker
            try:
                clock_cpu=time.process_time()+sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])
                clocks, clock_timing = adapter.channel_indices(tables, input_sha256=content_hash(
                    dict(date=day, tables=telemetry['tables'])))
                clock_timing['cpu_seconds']=time.process_time()+sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])-clock_cpu
                clock_timing['average_effective_cores']=clock_timing['cpu_seconds']/clock_timing['wall_seconds']
                clock_timing['cpu_boundary']='completed_day_clock_process_tree'
            finally:
                adapter.channel_worker=ORIGINAL_CHANNEL_WORKER
            del tables
        # 身份任务借用 raw 帧，工作副本由各工作进程的租约覆盖。
        input_identities=None
        if getattr(self.a,'batch_input_identities',False):
            mark=active_monotonic()
            cpu_mark=time.process_time()+sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])
            with resource_lease(resource_ledger,1):
                STATE['identity_frames']={name:{code:frame for code,frame in raw.table_frames[name].items()
                    if code in statuses} for name in FIELDS}
            try:
                identity_rows,identity_timing=adapter.pool_run(batch_identity_worker,list(FIELDS),budget=600,max_workers=3)
                with resource_lease(resource_ledger,1):
                    if len(identity_rows)!=3 or any(row['status']!='completed' for row in identity_rows):
                        raise ValueError('batch source identities incomplete')
                    input_identities={row['code']:row['identities'] for row in identity_rows}
            finally:
                STATE.pop('identity_frames')
            clock_timing['batch_input_identity_seconds']=active_monotonic()-mark
            clock_timing['batch_input_identity_cpu_seconds']=(time.process_time()
                +sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])-cpu_mark)
            clock_timing['batch_input_identity_workers']=identity_timing
        STATE = dict(raw=raw, templates=templates, phases=statuses, clocks=clocks,
            day=day, phase=phase, scales=scales, config=self.config, hot=hot,
            resource_ledger=resource_ledger,
            priority_build=str(self.a.priority_build) if getattr(self.a,'priority_build',None) else None,
            exact_object_build=str(self.a.exact_object_build) if getattr(self.a,'exact_object_build',None) else None,
            event_order_build=str(self.a.event_order_build) if getattr(self.a,'event_order_build',None) else None,
            pruned_price_window_build=str(self.a.pair_native_build)
                if getattr(self.a,'native_bbo_price_window_count',False) else None,
            pair_dispatch=self.dispatch_configuration(),
            input_identities=input_identities,
            function_profile_root=profile_root,
            stop_event=getattr(self.a,'stop_event',None), **phase_math)
        if reuse and phase == 'kernel':
            self.fixed_day_input = telemetry, clock_timing
        return telemetry,clock_timing,extraction

    def collect_day(self, phase, day, codes, catalog, scales):
        global STATE
        import resource
        before, start = adapter.scope_sample(), active_monotonic()
        tree_cpu_before=time.process_time()+sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])
        resource_ledger=getattr(self.a,'resource_ledger',None)
        paired = getattr(self, 'fixed_stock_results', None) if phase == 'structural' else None
        shared = None
        if paired is not None:
            accepted_day, rows, telemetry, clock_timing, ordered = paired
            if accepted_day != day or set(ordered) != set(codes) or scales != self.fixed_stock_scales:
                raise ValueError('precomputed stock supports differ from structural day or upstream')
            self.fixed_stock_results = None
            hot = self.a.hot/phase/day
            telemetry = dict(telemetry, cache_state='shared_stock_preparation', elapsed_seconds=0., cpu_seconds=0.)
            clock_timing = dict(wall_seconds=0., cpu_seconds=0., reused_from_phase='kernel', source_measurement=clock_timing)
            compute_started = active_monotonic()
            compute = dict(reused_from_phase='kernel', cpu_seconds=0.)
        else:
            telemetry,clock_timing,_=self.prepare_day(phase,day,codes,catalog,scales)
            raw,hot=STATE['raw'],STATE['hot']
            weights = {code: sum(len(raw.table_frames[name].get(code, ())) for name in FIELDS) for code in codes}
            ordered = sorted(codes, key=lambda code: (-weights[code], code))
            del raw
            if phase == 'kernel' and getattr(self, 'fixed_stock_scales', None) is not None:
                from algobench.formal_worker_memory import SharedByteBudget
                shared = dict(budget=SharedByteBudget(FIXED_STOCK_REPLAY_BYTES,multiprocessing.get_context('fork')),
                    scales=self.fixed_stock_scales, hot=self.a.hot/'structural'/day,
                    structural_native_options=self.native_options() if getattr(self.a,'frozen_structural_pair_math',False) else None,
                    fuse_native_candidates=getattr(self.a,'fuse_fixed_native_candidates',False))
                STATE['fixed_stock_preparation'] = shared
            compute_started=active_monotonic()
            if resource_ledger is None:
                rows, compute = adapter.pool_run(measured_stock_worker, ordered,
                    budget=self.a.day_timeout_seconds, max_workers=self.a.workers)
            else:
                with ProcessPoolExecutor(max_workers=self.a.workers,mp_context=multiprocessing.get_context('fork')) as pool:
                    executor=StockExecutor(pool,resource_ledger)
                    rows, compute = adapter.pool_run(measured_stock_worker, ordered,
                        budget=self.a.day_timeout_seconds,max_workers=self.a.workers,executor=executor)
                compute.update(cpu_seconds=sum(row.get('cpu_seconds',0) for row in rows),
                    cpu_boundary='sum_stock_process_cpu',resource_ledger=resource_ledger.snapshot())
        try:
            validate_stock_rows(rows, codes)
        except Exception:
            self.publish(Path(phase)/day/'failure.json', dict(rows=[{k:v for k,v in row.items()
                if k not in ('supports','variants','shared_structural_result')} for row in rows], telemetry=telemetry))
            raise
        if shared is not None:
            if shared['budget'].used.value:
                raise ValueError('paired stock workers left candidate replay memory reserved')
            second = [row.pop('shared_structural_result') if row['status'] == 'passed' else dict(row) for row in rows]
            validate_stock_rows(second, codes)
            self.fixed_stock_results = day, second, telemetry, clock_timing, ordered
            compute.update(shared_candidate_peak_bytes=shared['budget'].peak.value,
                shared_candidate_replays=sum(item.get('execution',{}).get('candidate_replay',{}).get('used',False) for item in second),
                shared_pair_input_preparations=sum(item.get('execution',{}).get('candidate_replay',{}).get(
                    'prepared_inputs_reused',False) for item in second))
        if phase=='structural' and getattr(self.a,'p75_date',None)==day:
            heavy=ordered[:7]
            proof=check_day_determinism(heavy,[row for row in rows if row['code'] in heavy],resource_ledger)
            self.publish('D8_H3_DETERMINISM.json',proof)
        after = adapter.scope_sample()
        compute_ended=active_monotonic()
        retained = getattr(self.a,'retain_day_memory',False) or self.fixed_day_input is not None
        if not retained:
            STATE = {}
        elif not self.a.timing_only:
            raise ValueError('raw day retention is restricted to the bounded correctness anchor')
        gc.collect()
        resize=getattr(self.a,'raw_day_resize',None)
        if resize is not None and not retained:resize(0)
        good = sorted((row for row in rows if row['status'] == 'passed'), key=lambda row: row['code'])
        artifacts = {}
        parallel = phase == 'structural' and getattr(self.a,'parallel_structural_publication',False)
        publishers = ThreadPoolExecutor(max_workers=1) if parallel else nullcontext()
        artifact_workers = 2 if parallel else 1
        artifact_seconds = {}
        with resource_lease(resource_ledger,artifact_workers,(artifact_workers+1)*1024**3), publishers as publisher:
            if phase == 'structural':
                sources = [row['f40_source'] for row in good]
                sidecar = Path('daily_supports')/('date='+day)
                archive_task = publisher.submit(self.publish_f40_archive, hot, sidecar, sources) if parallel else None
            pack_started = active_monotonic()
            pack = self.make_pack(good, codes, day)
            local = hot/'day_pack.arrow'
            day_runner._write_day_pack_arrow(pack, local)
            artifacts['supports'] = self.publish_file(local, self.a.output/phase/day/'day_pack.arrow')
            local.unlink()
            artifact_seconds['supports'] = active_monotonic()-pack_started
            if phase == 'structural':
                archive, archive_reference, archive_seconds = (archive_task.result() if archive_task is not None
                    else self.publish_f40_archive(hot, sidecar, sources))
                artifacts['f40_archive'] = archive_reference
                artifact_seconds['f40_archive'] = archive_seconds
                source = dict(date=day, business_revision=self.a.expected_revision, universe_hash=content_hash(codes),
                    expected_stock_days=len(codes), sources=sources, archive=archive,
                    no_evidence_codes=sorted(set(codes)-{row['code'] for row in good}))
                artifacts['f40_sources'] = self.publish(Path(phase)/day/'f40_sources.json', source)
                reference = self.publish(sidecar/'f40_sources.json', source)
                self.publish(sidecar/'receipt.json', dict(date=day, business_revision=self.a.expected_revision,
                    universe_hash=content_hash(codes), f40_sources_sha256=reference['sha256']))
            science_rows = []
            for row in sorted(rows, key=lambda row: row['code']):
                science_rows.append({key: value for key, value in row.items()
                    if key not in ('supports','variants','f40_source')})
            stocks_started = active_monotonic()
            artifacts['stocks'] = self.publish(Path(phase)/day/'stocks.json', science_rows)
            artifact_seconds['stock_audit'] = active_monotonic()-stocks_started
            timing = dict(date=day, phase=phase, extraction=telemetry, clock=clock_timing, compute=compute,
                artifact_publication_seconds=artifact_seconds, artifact_workers=artifact_workers,
                day_owner_pid=os.getpid(),
                started_active_seconds=start,compute_started_active_seconds=compute_started,
                compute_ended_active_seconds=compute_ended,ended_active_seconds=active_monotonic(),
                extraction_cpu_seconds=telemetry['cpu_seconds'],
                day_cpu_seconds=time.process_time()+sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])-tree_cpu_before,
                cpu_boundary='completed_day_process_tree',
                compute_lower_bound_seconds=(time.process_time()+sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])-tree_cpu_before)/16,
                longest_stock_seconds=max((row.get('worker_seconds',0) for row in rows), default=0),
                raw_rows=sum(item['retained_rows'] for item in telemetry['tables']))
            receipt = signed(dict(schema_version='sse-public340-calibration-day-v1', date=day, phase=phase,
                executed_revision=self.a.expected_revision,
                coordinator_scientific_sha256=coordinator_scientific_sha(),
                execution_scientific_code_sha256=self.scientific_code()['content_sha256'],
                identity_sha256=self.identity['content_sha256'], artifacts=artifacts,
                expected_stock_days=len(codes), passed_stock_days=len(good),
                status_counts={status: sum(row['status']==status for row in rows)
                    for status in ('passed','excluded','no_evidence','error')},
                input_content_sha256=content_hash([(row['code'],row.get('input_identity')) for row in sorted(rows,key=lambda row:row['code'])]),
                kernel_summaries=[row['kernel'] for row in good] if phase=='kernel' else None,
                censoring=sum_censoring_counts(row['censoring'] for row in good) if phase=='structural' else None,
                special_positive_gap_edges=0, timing=timing, active_wall_seconds=active_monotonic()-start))
            if not getattr(self.a,'defer_acceptance',False):
                self.publish(Path(phase)/day/'receipt.json', receipt)
        self.timings.append(timing)
        print(json.dumps(dict(event='day_computed' if getattr(self.a,'defer_acceptance',False) else 'day_accepted', phase=phase, date=day,
            seconds=active_monotonic()-start, stocks=len(codes))), flush=True)
        return receipt

    def publish_f40_archive(self, hot, sidecar, sources):
        from algobench.formal_f40_stages import archive_f40_sources
        started = active_monotonic()
        local = hot/'f40-facts.tar.zst'
        archive = archive_f40_sources(hot/'f40_sources', local, sources, compression='zstd')
        reference = self.publish_file(local, self.a.output/sidecar/local.name)
        local.unlink()
        return archive, reference, active_monotonic()-started

    def make_pack(self, rows, codes, day):
        names = tuple(sorted(rows[0]['supports'])) if rows else ()
        supports = {name: merge_equal_stock_days([row['supports'][name] for row in rows]) for name in names}
        stock = {name: {row['code']: row['supports'][name] for row in rows} for name in names}
        for variant in ('px','act'):
            selected = [row['variants'][variant] for row in rows if variant in row.get('variants',{})]
            if selected:
                name = 'lambda42_'+variant
                supports[name] = merge_equal_stock_days(selected)
                stock[name] = {row['code']:row['variants'][variant] for row in rows}
        coverage = {name: dict(eligible_stock_days=sum(run.eligible_observations>0 for run in stock[name].values()),
            eligible_observations=sum(run.eligible_observations for run in stock[name].values()),
            missing_stock_days=len(codes)-sum(run.eligible_observations>0 for run in stock[name].values())) for name in supports}
        return dict(date=day, business_revision=self.a.expected_revision, supports=supports,
            grouped_supports={}, stock_supports=stock, coverage=coverage,
            stock_metadata={code:dict(exchange='XSHG',board='STAR' if code.startswith('688') else 'Main',
                liquidity='global') for code in codes})

    def collect_fixed_stock_day(self, day, codes, catalog, scales):
        defer = getattr(self.a, 'defer_acceptance', False)
        self.a.defer_acceptance = True
        self.fixed_stock_scales = scales
        try:
            kernel = self.collect_day('kernel',day,codes,catalog,None)
            structural = self.collect_day('structural',day,codes,catalog,scales)
            if (kernel['input_content_sha256'] != structural['input_content_sha256']
                    or structural['timing']['compute'].get('reused_from_phase') != 'kernel'):
                raise ValueError('fixed-stock phases must share the same accepted input')
            return kernel, structural
        finally:
            self.a.defer_acceptance = defer
            self.fixed_stock_scales = None
            self.fixed_stock_results = None
            STATE.clear()

    def publish_fixed_stock_day(self, receipts):
        kernel, structural = receipts
        day = kernel['date']
        self.publish(Path('kernel')/day/'receipt.json',kernel)
        self.publish(Path('structural')/day/'receipt.json',structural)
        self.precollected_structural[day] = structural
        return kernel

    def iter_days(self, phase, dates, members, catalog, scales):
        fresh = getattr(self,'fresh_day_checkpoints',False)
        precollected = getattr(self,'precollected_structural',{}) if phase == 'structural' else {}
        fixed_inputs = getattr(self,'fixed_stock_inputs',None)
        existing = {day:precollected.get(day) or (None if fresh else self.accepted(phase,day)) for day in dates}
        paired_days = set()
        if phase == 'kernel' and fixed_inputs is not None:
            paired_days = {day for day in dates if existing[day] is None
                           and (fresh or self.accepted('structural',day) is None)}
        if self.a.overlap_days==1:
            for day in dates:
                if phase == 'structural' and existing[day] is not None and self.fixed_day_input is not None:
                    self.fixed_day_input = None
                    STATE.clear()
                if day in paired_days:
                    receipts = self.collect_fixed_stock_day(day,members[day],catalog,fixed_inputs)
                    yield self.publish_fixed_stock_day(receipts)
                else:
                    yield existing[day] or self.collect_day(phase,day,members[day],catalog,scales)
            return
        from snapshot.day_pipeline import DayPipeline
        context=multiprocessing.get_context('fork')
        stop=context.Event()
        ledger_path=str(self.a.hot/'resource-ledgers'/phase/str(time.monotonic_ns()))
        pipeline=DayPipeline(max_days=self.a.overlap_days)
        from algobench.formal_worker_memory import SharedByteBudget
        raw_budget=SharedByteBudget(16*1024**3,context)
        with ProcessPoolExecutor(max_workers=self.a.overlap_days,mp_context=context,initializer=initialize_day_process,
                initargs=(self.a,self.identity,catalog,scales,ledger_path,stop,raw_budget)) as pool:
            # Create day owners before DayPipeline starts its coordinator threads.
            probes=[pool.submit(ready_day_process) for _ in range(self.a.overlap_days)]
            for probe in probes:
                probe.result()
            def collect(day,tail):
                if stop.is_set():
                    raise RuntimeError('D7 stopped subsequent dates')
                future = None
                if existing[day] is None:
                    options = {'paired_scales':fixed_inputs} if day in paired_days else {}
                    future = pool.submit(collect_day_process,(phase,day,members[day]),**options)
                tail()
                return existing[day] if future is None else future.result()
            with PhaseSampler() as sampler:
                iterator=pipeline.map(dates,collect)
                try:
                    for result in iterator:
                        if result.error is not None:
                            raise result.error
                        receipt=result.value
                        if isinstance(receipt, tuple):
                            receipt = self.publish_fixed_stock_day(receipt)
                        elif existing[receipt['date']] is None:
                            self.publish(Path(phase)/receipt['date']/'receipt.json',receipt)
                        yield receipt
                finally:
                    stop.set()
                    iterator.close()
            if raw_budget.used.value:raise ValueError('day owners left retained raw-memory reservations')
            self.publish(Path('pipelines')/(phase+'.json'),dict(peak_days=pipeline.peak_days,
                peak_active_days=pipeline.peak_active_days,
                dispatched=pipeline.dispatched,delivered=pipeline.delivered,unaccepted=pipeline.unaccepted,
                resource_ledger=ledger_path,raw_memory_limit_bytes=16*1024**3,
                raw_memory_per_day_bytes=raw_day_limit(self.a.overlap_days),
                raw_memory_peak_bytes=raw_budget.peak.value,
                compute_memory_limit_bytes=64*1024**3,samples=sampler.samples))

    def incremental_capacity(self, receipts):
        from release_factor_computation_h0 import quota
        from _open5m_t1_storage import local_bytes
        from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
        system=quota()
        _,control_root,hot_root=capacity_roots(self.a)
        hot,control=local_bytes(hot_root),local_bytes(control_root)
        if system['available_bytes']<SYSTEM_FREE_RESERVE_BYTES or hot>16*1024**3 or control>64*1024**2:
            raise ValueError('SSE daily system/control/hot storage boundary failed: '+str(dict(
                system_available_bytes=system['available_bytes'],system_reserve_bytes=SYSTEM_FREE_RESERVE_BYTES,
                hot_bytes=hot,hot_limit_bytes=16*1024**3,control_bytes=control,control_limit_bytes=64*1024**2)))
        result=dict(system=system,hot_bytes=hot,control_bytes=control)
        for phase,limit in (('kernel',5_000_000_000),('structural',320_000_000_000)):
            selected=[row for row in receipts if row['phase']==phase]
            for row in selected:
                key=(phase,row['date'])
                if key not in self.receipt_bytes:
                    raw=(json.dumps(cleaned(row),ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
                    self.receipt_bytes[key]=len(gzip.compress(raw,compresslevel=6,mtime=0)) if self.identity.get(
                        'daily_control_codec')=='gzip-v1' else len(raw)
            payload=sum(sum(item['bytes'] for item in row['artifacts'].values())+
                self.receipt_bytes[(phase,row['date'])] for row in selected)
            fixed=getattr(self,'h1_retained_bytes',0) if phase=='kernel' else 0
            size=payload+fixed
            forecast=storage_forecast(payload,len(selected),len(self.identity['dates']),fixed) if len(selected)>=5 else None
            if size>limit or forecast is not None and forecast>limit:
                raise ValueError('SSE daily five-date storage projection exceeds its envelope')
            result[phase]=dict(bytes=size,forecast_bytes=forecast,envelope_bytes=limit)
        return result

    def account_capacity_baseline(self, account, retained_root):
        path=self.a.output/'ACCOUNT_CAPACITY_BASELINE.json'
        stored=self.pub.read_json(path,optional=True,with_sha256=True)
        quota=account['details']['quota']['quota']
        if stored is None:
            prior=self.pub.read_json(self.a.output/'admission.json',optional=True,with_sha256=True)
            baseline,source=account['size'],None
            if prior is not None:
                document,source=prior
                if 'account_baseline_reference' in document:
                    raise ValueError('SSE account baseline certificate is missing')
                previous=document.get('account',{})
                if previous.get('name')!='wenjie' or document.get('hard_quota_bytes')!=min(644_245_094_400,quota):
                    raise ValueError('SSE source account admission identity differs')
                baseline=previous['size']
            if type(baseline) is not int or baseline<0:
                raise ValueError('SSE account baseline bytes are invalid')
            document=signed(dict(schema_version='sse-account-capacity-baseline-v1',account='wenjie',
                baseline_bytes=baseline,quota_bytes=quota,output_root=str(self.a.output),
                retained_root=str(retained_root),run_identity_sha256=self.identity['content_sha256'],
                source_admission_sha256=source))
            reference=self.publish('ACCOUNT_CAPACITY_BASELINE.json',document)
        else:
            document,digest=stored
            reference=dict(path=str(path),sha256=digest)
        check_signed(document)
        if (document.get('schema_version')!='sse-account-capacity-baseline-v1'
                or document.get('account')!='wenjie' or document.get('quota_bytes')!=quota
                or document.get('output_root')!=str(self.a.output)
                or document.get('retained_root')!=str(retained_root)
                or document.get('run_identity_sha256')!=self.identity['content_sha256']
                or type(document.get('baseline_bytes')) is not int or document['baseline_bytes']<0):
            raise ValueError('SSE account baseline identity differs')
        return document['baseline_bytes'],reference

    def admit_f40_stage(self, stage, parameters, theta_length, manifests):
        from algobench.formal_worker_memory import reclaim_worker_memory,freeze_shared_runtime
        before=adapter.scope_sample()
        reclaimed=reclaim_worker_memory()
        frozen=None
        if not getattr(self,'_f40_shared_core_frozen',False):
            frozen=freeze_shared_runtime()
            self._f40_shared_core_frozen=True
        after=adapter.scope_sample()
        limit=32*1024**3
        record=dict(stage=stage,scope_before_bytes=before['memory_bytes'],
            scope_after_bytes=after['memory_bytes'],scope_limit_bytes=limit,
            admitted=after['memory_bytes']<limit,shared_core_freeze=frozen,**reclaimed)
        self.publish(Path('f40_memory_admission')/(stage+'.json'),record)
        if not record['admitted']:
            raise MemoryError('F40 stage scope exceeds its parent admission after reclaim')

    def capacity(self, *, completed=0, receipts=()):
        started=active_monotonic()
        cpu_started=time.process_time()
        from cleanup_s3_retired_trials import client
        from release_factor_computation_h0 import quota
        from _open5m_t1_storage import local_bytes,account_peak
        from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
        objects = client('wenjie')
        account = objects.account()
        system = quota()
        retained_root,control_root,hot_root=capacity_roots(self.a)
        control_bytes, hot_bytes = local_bytes(control_root), local_bytes(hot_root)
        envelope = 20_000_000_000 if self.a.timing_only else 325_000_000_000
        baseline,baseline_reference=self.account_capacity_baseline(account,retained_root)
        prefix = retained_root.relative_to(MOUNT).as_posix()+'/'
        current_prefix=self.a.output.relative_to(MOUNT).as_posix()+'/'
        phase_bytes=dict(kernel=0,structural=0)
        kernel_files={'FROZEN_KERNEL_SCALE_BUNDLE.json','date_medians.json','kernel_freeze_timing.json',
            'kernel_phase_timing.json','D8_P75_DATE.json'}
        registered=dict(self.capacity_registered)
        for receipt in receipts:
            for item in receipt['artifacts'].values():
                registered.setdefault(item['path'],item['bytes'])
            if receipt['phase']=='structural':
                sidecar=self.a.output/'daily_supports'/('date='+receipt['date'])
                registered.setdefault(str(sidecar/'f40_sources.json'),receipt['artifacts']['f40_sources']['bytes'])
                registered.setdefault(str(sidecar/'receipt.json'),None)
        discovery_prefix=prefix if self.capacity_objects is None else current_prefix if self.f40_inventory_pending else None
        if discovery_prefix is not None:
            publication = self.pub if self.a.timing_only else None
            for row in discover_calibration_artifacts(objects, discovery_prefix, self.a.hot,
                                                      publication=publication,
                                                      campaign=discovery_prefix != current_prefix):
                registered.setdefault(str(MOUNT/row['key']),row['bytes'])
        inventory=reconcile_capacity_inventory(objects,retained_root,self.capacity_objects or [],registered,
            changed=set(self.capacity_registered),pending=unaccepted_capacity_paths(
                self.a.output,self.capacity_objects or [],self.identity['dates']))
        self.capacity_objects=inventory
        self.capacity_registered.clear()
        self.f40_inventory_pending=False
        known=sum(row['bytes'] for row in inventory)
        count=len(inventory)
        retained_dates={phase:set() for phase in phase_bytes}
        calendar=set(self.identity['dates'])
        receipt_name='receipt.json.gz' if self.identity.get('daily_control_codec')=='gzip-v1' else 'receipt.json'
        for row in inventory:
            if row['key'].startswith(current_prefix):
                relative=row['key'][len(current_prefix):]
                phase='kernel' if relative.startswith('kernel/') or relative in kernel_files else 'structural'
                phase_bytes[phase]+=row['bytes']
                parts=relative.split('/')
                if len(parts)==3 and parts[0] in retained_dates and parts[1] in calendar and parts[2]==receipt_name:
                    retained_dates[parts[0]].add(parts[1])
        if not hasattr(self,'h1_retained_bytes'):
            frozen,digest=self.pub.read_json(PHASE_ROOT/'complete.json',with_sha256=True)
            if (digest!='a3ec954eefd4c72526f3aca9e06c02abcd407aaa4739baf0e95b090468af564e'
                    or frozen['completed']!=601 or not frozen['admitted']
                    or self.pub.readback_sha256(PHASE_ROOT/'catalog.json')!=frozen['catalog_sha256']):
                raise ValueError('frozen H1 storage ledger identity differs')
            self.h1_retained_bytes=frozen['retained_bytes']+sum(self.pub.object_size(PHASE_ROOT/name)
                for name in ('catalog.json','complete.json'))
        h1_bytes=self.h1_retained_bytes
        if h1_bytes>1_000_000_000:
            raise ValueError('frozen H1 projection exceeded its kernel sub-budget')
        control_limit = 64*1024**2 if self.a.timing_only else 300*1024**2
        future_control_budget=control_limit if self.a.timing_only else 900*1024**2
        required = SYSTEM_FREE_RESERVE_BYTES + max(0, future_control_budget-control_bytes)
        projection=account_peak(account,baseline=baseline,task_bytes=known,envelope=envelope,
            pending=8_000_000_000,reserve=64_000_000_000)
        peak=projection['planned_peak_bytes']
        result = dict(account=account, known_write_bytes=known, objects=count, envelope_bytes=envelope,
            inventory_method='registered-object-head-v1',inventory_identity_sha256=content_hash(inventory),
            conservative_peak_bytes=peak, hard_quota_bytes=644_245_094_400,
            conservative_account_bytes=projection['conservative_bytes'],account_baseline_bytes=baseline,
            remaining_envelope_bytes=projection['remaining_envelope_bytes'],
            account_baseline_reference=baseline_reference,
            system=system, control_bytes=control_bytes, hot_bytes=hot_bytes,
            control_limit_bytes=control_limit, required_system_free_bytes=required,
            completed=completed)
        if (peak > min(644_245_094_400, account['details']['quota']['quota']) or known>envelope
                or system['available_bytes']<required or control_bytes>control_limit or hot_bytes>16*1024**3):
            raise ValueError('SSE calibration capacity admission failed: '+str(result))
        for phase, limit in (('kernel',5_000_000_000),('structural',320_000_000_000)):
            selected = [row for row in receipts if row['phase']==phase]
            fixed=h1_bytes if phase=='kernel' else 0
            size = phase_bytes[phase]+fixed
            coverage=len(retained_dates[phase] | {row['date'] for row in selected})
            forecast = storage_forecast(phase_bytes[phase],coverage,len(self.identity['dates']),fixed) if coverage>=5 else None
            preview=storage_forecast(phase_bytes[phase],coverage,601,fixed) if coverage else None
            result[phase] = dict(written_bytes=size,current_run_bytes=phase_bytes[phase],
                frozen_projection_bytes=fixed,forecast_bytes=forecast,full_period_preview_bytes=preview,
                forecast_coverage_dates=coverage,envelope_bytes=limit)
            if size>limit or (forecast is not None and forecast>limit):
                raise ValueError('SSE calibration five-date forecast exceeds envelope')
        result['active_wall_seconds']=active_monotonic()-started
        result['cpu_seconds']=time.process_time()-cpu_started
        return result

    def freeze_kernels(self, dates, receipts):
        mark = active_monotonic()
        cpu_mark=adapter.scope_sample()['cpu_seconds']
        summaries = [dict(row) for receipt in receipts for row in receipt['kernel_summaries']]
        for row in summaries:
            for name in self.config.scale_names:
                if row[name+'__median'] is None:
                    row[name+'__median'] = math.nan
        fit = calibrate_hierarchical_kernel_scales(summaries, config=self.config, expected_dates=dates)
        bundle = fit.as_bundle(config=self.config, input_manifest_hash=content_hash(
            [row['content_sha256'] for row in receipts]), run_revision=self.a.expected_revision)
        values, binding = bind_marketability({name: value.theta for name,value in fit.scales.items()},
            source_sha256=content_hash(cleaned(summaries)), method_version=3)
        bundle.update(marketability_binding=binding, timing_only=self.a.timing_only, scope_sha256=SCOPE)
        from calibrate_kernel_scales import bundle_content_sha256
        bundle['bundle_sha256'] = bundle_content_sha256(bundle)
        reference = self.publish('FROZEN_KERNEL_SCALE_BUNDLE.json', bundle)
        self.publish('date_medians.json', fit.date_medians)
        self.publish('kernel_freeze_timing.json', dict(seconds=active_monotonic()-mark,
            cpu_seconds=adapter.scope_sample()['cpu_seconds']-cpu_mark))
        return values, bundle, reference

    def freeze_structural(self, dates, receipts, kernel_reference, stages, members, values):
        from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT
        mark = active_monotonic()
        cpu_mark=adapter.scope_sample()['cpu_seconds']
        rows = [dict(date=row['date'], pack_path=row['artifacts']['supports']['path'],
            sha256=row['artifacts']['supports']['sha256']) for row in receipts]
        names = ('f16.queue_improvement_ratio','f16.price_priority_ticks','f31.bottleneck_quality',
            'lambda42.best_R','f85.two_sided_best_depth','lambda_RV.v32','p03.depletion', 'lambda42_px','lambda42_act')
        quantiles, qualities = {}, {}
        depth=None
        def serial_reductions():
            for name in names:
                yield name,*reducer._global_support(rows,name)
        if self.a.structural_reduction_workers>1:
            from algobench.formal_sse_structural_reduction import parallel_support_quantiles
            quantiles,qualities,reduction_timing,depth=parallel_support_quantiles(rows,names,
                ledger_root=self.a.hot/'structural-reduction-ledger'/str(time.monotonic_ns()),
                workers=self.a.structural_reduction_workers,with_depth=True)
            self.publish('structural_reduction_timing.json',reduction_timing)
        for name,run,coverage in serial_reductions() if not quantiles else ():
            if not run.eligible_observations:
                raise ValueError('required full-period structural support empty: '+name)
            probabilities = (.01,.05,.1) if name.startswith('lambda42') else (.5,.75,.9) if name.startswith('f31') else (.1,) if name=='lambda_RV.v32' else (.5,)
            from algobench.formal_calibration_quantiles import right_continuous_quantiles
            quantiles[name] = right_continuous_quantiles([run],probabilities)
            qualities[name] = reducer._support_quality(run,coverage)
            del run
        q = lambda name,p: quantiles[name][p]
        group = reducer._group_result
        groups = {}
        groups['f16_priority_scales'] = group('f16_priority_scales','positive_weighted_median_div_ln2_v1',
            dict(q0=0.,c_queue=q(names[0],.5)/math.log(2),c_priceprio=q(names[1],.5)/math.log(2)),
            {name:qualities[name] for name in names[:2]})
        groups['f31_bottleneck_threshold'] = group('f31_bottleneck_threshold','positive_weighted_quantile_p75_v1',
            dict(tau_hc=q(names[2],.75),telemetry_quantiles=dict(p50=q(names[2],.5),p90=q(names[2],.9))),{names[2]:qualities[names[2]]})
        for name,support,field,p,method in (
            ('lambda42','lambda42.best_R','lambda42',.05,'combined_own_opp_positive_weighted_p05_v1'),
            ('lambda_RV','lambda_RV.v32','lambda_RV',.1,'spread_normalized_contiguous_32s_positive_weighted_p10_v1'),
            ('p03_depletion_scale','p03.depletion','theta_D_p03',.5,'positive_real_depletion_weighted_median_v1')):
            groups[name] = group(name,method,{field:q(support,p)},{support:qualities[support]})
        groups['lambda42']['values']['telemetry_quantiles'] = dict(p01=q('lambda42.best_R',.01),p10=q('lambda42.best_R',.1))
        if depth is None:
            depth = reducer._depth_statistics(rows, 'f85.two_sided_best_depth', include_stock_scales=False)
        assignments = {}
        for key, metadata in depth['metadata_by_group'].items():
            level, source, scale = reducer._resolve_group_fallback(metadata,depth)
            assignments[key] = dict(theta_D_f85=scale,source_level=level,source_key=source)
        history = {}
        for day,codes in sorted(members.items()):
            for code in codes:
                if code not in history:
                    history[code] = [dict(date=day, exchange='XSHG', board='STAR' if code.startswith('688') else 'Main',liquidity='global')]
        groups['f85_depth_scale'] = group('f85_depth_scale','positive_weighted_median_preregistered_fallback_v1',
            dict(theta_D_f85_by_exchange_board_liquidity=assignments,group_depth_scales=depth['group_scales'],
                stock_metadata=depth['metadata_by_stock'],stock_metadata_history=history,minimum_group_stock_days=50),
            {'global':qualities['f85.two_sided_best_depth'],'groups':depth['group_quality']})
        parameters = stages['parameters']
        groups['f40_matching_gates'] = group('f40_matching_gates','positive_weighted_p99_p999_single_match_path_v2',
            dict(episode_wall_seconds=parameters['f40_episode_wall_seconds'],episode_event_gate=parameters['f40_episode_event_gap'],
                search_wall_seconds=parameters['f40_search_wall_seconds'],search_event_gate=parameters['f40_search_event_gap'],
                price_upper_ticks=parameters['f40_price_upper_ticks'],theta40_L=stages['theta40_L'],merge_rounds=1),dict(stages=stages['stages']))
        groups['lambda40'] = group('lambda40','candidate_episode_positive_weighted_p05_v1',
            dict(lambda40=parameters['lambda40']),dict(stages=[row for row in stages['stages'] if row['stage']=='cost']))
        for item in groups.values():
            item['calibrated_exchanges'] = ['XSHG']
        result = dict(schema_version='sse-public340-structural-bundle-v1', dates=dates,
            selected_dates_sha256=hashlib.sha256(('\n'.join(dates)+'\n').encode()).hexdigest(),
            scope_sha256=SCOPE,calibration_status='complete', labels_or_returns_read=False,
            kernel_source=kernel_reference, parameter_groups={name:groups[name] for name in CORRECTED344_GROUPS},
            parameter_contracts={name:PARAMETER_CONTRACTS[name] for name in CORRECTED344_GROUPS},
            execution_contract=PARAMETER_EXECUTION_CONTRACT,f40_stages=stages,
            kernel_values_used=values, engineering_kernel_source_sha256=self.a.engineering_kernel_sha256,
            response_variant_quantiles={name:quantiles['lambda42_'+name] for name in ('px','act')},
            daily_receipts={row['date']:row['content_sha256'] for row in receipts})
        if self.a.timing_only and self.a.engineering_kernel_sha256 is None:
            result['kernel_estimation_scope'] = 'selected_dates'
        result = json.loads(canonical(result))
        reference = self.publish('FROZEN_STRUCTURAL_BUNDLE.json', result)
        self.publish('structural_freeze_timing.json',dict(seconds=active_monotonic()-mark,
            cpu_seconds=adapter.scope_sample()['cpu_seconds']-cpu_mark))
        return result, reference

    def engineering_inputs(self):
        engineering, digest = self.pub.read_json(self.a.engineering_kernel, with_sha256=True)
        if digest != self.a.engineering_kernel_sha256:
            raise ValueError('engineering kernel source hash differs')
        values = engineering.get('pilot_scales', engineering.get('parameters'))
        if values is None or set(values) != set(self.config.scale_names):
            raise ValueError('engineering kernel has no exact six-scale inventory')
        if not getattr(self.a, 'fixed_stage_inputs', False):
            return values, None
        from algobench.formal_sse_runtime import validate_sse_runtime
        validate_sse_runtime(engineering, verify_sources=False)
        for name in ('kernel', 'structural'):
            ref = engineering['source_files'][name]
            original, checksum = self.pub.read_json(Path(ref['path']), with_sha256=True)
            if checksum != ref['sha256'] or original != engineering[name+'_calibration']:
                raise ValueError('formal stage reference component differs')
        return values, engineering['structural_calibration']['f40_stages']

    def run(self):
        before, started = adapter.scope_sample(), active_monotonic()
        dates,members,catalog = self.references()
        admission = self.capacity()
        self.publish('admission.json',admission)
        from snapshot.account_sql import configure_account_sql
        self.publish('account_sql.json',configure_account_sql(self.a.sql_limit))
        from algobench.audits.server_inputs import Budget
        budget = Budget(self.a.control/'query-budget')
        budget.value['XSHG'].update(max_queries=len(dates)*300,max_bytes=len(dates)*8_000_000_000)
        budget.install('sse-public340-two-pass-calibration')
        from algobench.event_prestate_accel import prepare_event_prestate_kernel
        from algobench.formal_lifecycle_accel import prepare_lifecycle_kernel
        from algobench.formal_real_data_calibration import _prepare_structural_numeric_kernels
        prepare_event_prestate_kernel(); prepare_lifecycle_kernel(); _prepare_structural_numeric_kernels()
        kernel_receipts,structural_receipts = [],[]
        values = None
        fixed_stages = None
        engineering = self.engineering_inputs() if getattr(self.a, 'fixed_stage_inputs', False) else None
        if engineering is not None:
            from calibrate_open5m_f40_stages import fixed_interval_stage_inputs
            fixed_interval_stage_inputs(engineering[1], dates)
        if getattr(self.a, 'share_fixed_stock_preparation', False):
            self.fixed_stock_inputs = engineering[0]
        for phase,receipts in (('kernel',kernel_receipts),('structural',structural_receipts)):
            phase_before,phase_start=adapter.scope_sample(),active_monotonic()
            control_seconds=[]
            if phase=='structural' and self.a.engineering_kernel is not None:
                values,fixed_stages = engineering if engineering is not None else self.engineering_inputs()
            iterator=self.iter_days(phase,dates,members,catalog,values)
            try:
                for receipt in iterator:
                    control_start=active_monotonic()
                    day=receipt['date']
                    receipts.append(receipt)
                    if phase=='structural':
                        month = sum_censoring_counts(row['censoring'] for row in receipts if row['date'][:7]==day[:7])
                        self.publish(Path('monthly')/(day[:7]+'.json'),month)
                        if not month['passed']:
                            raise ValueError('D9 monthly right-censoring gate failed: '+day[:7])
                    self.publish('progress.json',dict(phase=phase,completed_dates=[row['date'] for row in receipts]))
                    admitted_structural = (list(self.precollected_structural.values())
                                           if phase == 'kernel' else structural_receipts)
                    admitted_receipts = kernel_receipts+admitted_structural
                    self.publish('daily_capacity.json',self.incremental_capacity(admitted_receipts))
                    if len(receipts)%50==0 or day==dates[-1] or len(receipts)==5:
                        self.publish('capacity.json',self.capacity(completed=len(receipts),receipts=admitted_receipts))
                    control_seconds.append(active_monotonic()-control_start)
            finally:
                iterator.close()
            phase_after=adapter.scope_sample()
            self.publish(phase+'_phase_timing.json',dict(active_wall_seconds=active_monotonic()-phase_start,
                cpu_seconds=phase_after['cpu_seconds']-phase_before['cpu_seconds'],
                overlap_days=self.a.overlap_days,completed_dates=dates,
                per_date_control_seconds=control_seconds))
            if phase=='kernel':
                if not self.a.timing_only:
                    p75=select_full_period_p75(receipts)
                    self.a.p75_date=p75['date']
                    self.publish('D8_P75_DATE.json',p75)
                values,kernel,kernel_reference = self.freeze_kernels(dates,receipts)
        if self.a.profile_daily_only:
            result=signed(dict(schema_version='sse-two-pass-daily-profile-complete-v1',
                revision=self.a.expected_revision,dates=dates,formal_601_days_started=False,
                engineering_kernel_source_sha256=self.a.engineering_kernel_sha256,
                daily_receipts={phase:[row['content_sha256'] for row in receipts] for phase,receipts in
                    (('kernel',kernel_receipts),('structural',structural_receipts))},
                active_wall_seconds=active_monotonic()-started,
                intended_use='whole_day_function_cost_diagnosis_excluded_from_speed_gate'))
            self.publish('DAILY_PROFILE_COMPLETE.json',result)
            return result
        capacity_kernel_receipts=[{name:row[name] for name in ('phase','date','artifacts')}
            for row in kernel_receipts]
        kernel_receipts.clear()
        from calibrate_open5m_f40_stages import calibrate_f40_stages
        stage_before=adapter.scope_sample()
        stage_start,stage_cpu = stage_before['wall'],stage_before['cpu_seconds']
        stage_measurements={}
        from algobench.formal_pair_native import PairNativeExecution,pair_native_execution
        native=self.native_options(f40=True)
        grouped_cost = getattr(self.a,'f40_grouped_cost',False)
        grouped_observation = getattr(self.a,'f40_grouped_observation',False)
        certified_reverse = getattr(self.a,'f40_certified_reverse',False)
        from algobench.formal_calibration_assignment_native import calibration_assignment_execution
        with PhaseSampler() as f40_sampler, pair_native_execution(PairNativeExecution(**native) if native else PairNativeExecution()), calibration_assignment_execution(getattr(self.a,'f40_assignment_build',None)):
            stages = calibrate_f40_stages(output_root=self.a.output/'f40',source_root=self.a.output,
                dates=dates,revision=self.a.expected_revision,
                progress_path=self.a.control/'f40-progress.json',
                dates_sha256=hashlib.sha256(('\n'.join(dates)+'\n').encode()).hexdigest(),
                workers=16,day_concurrency=self.a.f40_day_concurrency,component_workers=1,borrow_sides=getattr(self.a,'f40_borrow_sides',False),
                stage_admission=self.admit_f40_stage,
                stage_day_concurrency=dict(anchor=self.a.f40_anchor_concurrency),
                prepared_use_dictionary=not getattr(self.a,'f40_prepared_plain',False),
                process_context='fork',stage_measurements=stage_measurements,resource_sample=adapter.scope_sample,
                initial_parameters=StructuralCalibrationParameters(**values),input_cache_bytes=8*1024**3,
                **({'grouped_cost': grouped_cost, 'grouped_observation': grouped_observation,
                    'certified_reverse': certified_reverse, 'assignment_build': self.a.f40_assignment_build}
                   if grouped_cost or grouped_observation or certified_reverse else {}),
                **({"fixed_stages": fixed_stages} if fixed_stages is not None else {}))
        stage_after=adapter.scope_sample()
        endpoints=[dict(active_seconds=row['wall'],cpu_seconds=row['cpu_seconds'],memory_bytes=row['memory_bytes'])
            for row in (stage_before,stage_after)]
        self.publish('f40_timing.json',dict(seconds=stage_after['wall']-stage_start,
            cpu_seconds=stage_after['cpu_seconds']-stage_cpu,stages=stage_measurements,
            scope_samples=[endpoints[0],*f40_sampler.samples,endpoints[1]]))
        self.f40_inventory_pending=True
        structural,structural_reference = self.freeze_structural(dates,structural_receipts,kernel_reference,stages,members,values)
        from algobench.formal_sse_runtime import build_sse_runtime,verify_sse_resolvers
        runtime_start,runtime_cpu=active_monotonic(),adapter.scope_sample()['cpu_seconds']
        runtime = build_sse_runtime(kernel,structural,source_files=dict(kernel=kernel_reference,structural=structural_reference),
            timing_only=self.a.timing_only)
        acceptance = verify_sse_resolvers(runtime,members,timing_only=self.a.timing_only)
        runtime_reference = self.publish('runtime_parameters.json',runtime)
        self.publish('runtime_timing.json',dict(seconds=active_monotonic()-runtime_start,
            cpu_seconds=adapter.scope_sample()['cpu_seconds']-runtime_cpu))
        self.publish('final_capacity.json',self.capacity(completed=len(dates),
            receipts=capacity_kernel_receipts+structural_receipts))
        after = adapter.scope_sample()
        result = signed(dict(schema_version='sse-public340-calibration-complete-v1', timing_only=self.a.timing_only,
            revision=self.a.expected_revision,identity_sha256=self.identity['content_sha256'],
            runtime=runtime_reference,acceptance=acceptance,dates=dates,
            active_wall_seconds=active_monotonic()-started,cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
            memory_peak_bytes=after['memory_peak_bytes'],timings=self.timings,
            engineering_kernel_used_for_second_pass=self.a.engineering_kernel_sha256,
            formal_601_days_started=not self.a.timing_only))
        self.publish('COMPLETE.json',result)
        return result


def storage_forecast(payload_bytes,completed,total,fixed_bytes=0):
    if completed<1 or total<completed or min(payload_bytes,fixed_bytes)<0:
        raise ValueError('storage forecast requires positive coverage and nonnegative bytes')
    return fixed_bytes+payload_bytes+payload_bytes/completed*(total-completed)*1.25


def unaccepted_capacity_paths(root,prior,dates):
    paths = (MOUNT/row['key'] for row in prior)
    rows = [(path, path.relative_to(root).parts) for path in paths if path.is_relative_to(root)]
    committed={(parts[0],parts[1]) for _,parts in rows if len(parts)==3
        and parts[0] in ('kernel','structural') and parts[2] in ('receipt.json','receipt.json.gz')}
    calendar=set(dates)
    result=set()
    for path,parts in rows:
        if len(parts)!=3:
            continue
        if parts[0] in ('kernel','structural'):
            phase,day=parts[:2]
        elif parts[0]=='daily_supports' and parts[1].startswith('date='):
            phase,day='structural',parts[1][5:]
        else:
            continue
        if day in calendar and (phase,day) not in committed:
            result.add(str(path))
    return result


def reconcile_capacity_inventory(objects,root,prior,registered,*,changed=(),pending=()):
    from algobench.formal_object_inventory import measure_registered_artifacts
    from _storage_reads import storage_read
    previous={str(MOUNT/row['key']):row for row in prior}
    pending=set(pending)
    sizes={path:row['bytes'] for path,row in previous.items() if path not in pending}
    sizes.update({path:size for path,size in registered.items() if size is not None})
    paths={Path(path) for path in (*previous,*registered)}
    actual=measure_registered_artifacts(objects,root,paths,set(),sizes,
        mount=MOUNT,uid=1005,read=storage_read,workers=8,include_identity=True)
    for row in actual:
        path=str(MOUNT/row['key'])
        if path in previous and path not in changed and path not in pending and row!=previous[path]:
            raise ValueError('registered calibration object identity changed: '+row['key'])
    return actual


def discover_calibration_artifacts(objects, prefix, hot, *, publication=None, campaign=False):
    from cleanup_wangly_s3 import StorageError, mc_inventory, tree_inventory

    def read_rows(directory, summary):
        rows = [row for page in sorted(directory.glob('page-*.json'))
                for row in json.loads(page.read_text(encoding='utf-8'))['rows']]
        if len(rows) != summary['objects']:
            raise ValueError('calibration directory inventory coverage differs')
        return rows

    def native_rows(request):
        requested, directory = request
        summary = mc_inventory(objects, requested, directory, max_pages=8, seconds=8, page_size=1000,
                               publication=publication)
        values = read_rows(directory, summary) if summary['complete'] else None
        return values, summary.get('error_kind') == 'TimeoutExpired'

    def tree_rows(requested, directory, executor):
        for _ in range(3):
            summary = tree_inventory(objects, requested, directory, max_pages=10_000, seconds=180,
                page_size=100, page_executor=executor)
            if summary['complete']:
                return read_rows(directory, summary)
        raise ValueError('bounded calibration directory inventory incomplete: '+str({key:summary.get(key)
            for key in ('pages','objects','pending','blocked','error')}))

    with tempfile.TemporaryDirectory(prefix='capacity-discovery-',dir=hot) as directory:
        root = Path(directory)
        rows = None
        if publication is not None:
            if campaign:
                try:
                    page = objects.page(prefix, delimiter='/', limit=100)
                except StorageError:
                    page = None
                if page is not None and page['complete']:
                    children = page['children']
                    if len(set(children)) != len(children) or any(not child.startswith(prefix)
                            or '/' in child[len(prefix):-1] or child == prefix or not child.endswith('/')
                            for child in children):
                        raise ValueError('calibration campaign inventory contains invalid child prefixes')
                    native_workers = 4
                    requests = [(key, root/f'run-{index}') for index, key in enumerate(children)]
                    with ThreadPoolExecutor(max_workers=native_workers) as executor:
                        initial = list(executor.map(native_rows, requests[:native_workers]))
                        # A full wave of timeouts is enough to use bounded directory reads for this inventory.
                        if len(initial) < native_workers or not all(timeout for _, timeout in initial):
                            results = initial + list(executor.map(native_rows, requests[native_workers:]))
                            rows = list(page['rows'])
                            for index, (key, (values, _)) in enumerate(zip(children, results, strict=True)):
                                if values is None:
                                    values = tree_rows(key, root/f'tree-{index}', executor)
                                rows.extend(values)
            else:
                rows, _ = native_rows((prefix, root/'native'))
        if rows is None:
            with ThreadPoolExecutor(max_workers=4) as executor:
                rows = tree_rows(prefix, root/'tree', executor)
        keys=[row['key'] for row in rows]
        if len(rows)>100_000 or len(keys)!=len(set(keys)) or any(not key.startswith(prefix) for key in keys):
            raise ValueError('calibration directory inventory coverage differs')
        return sorted(rows,key=lambda row:row['key'])


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--hot', type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--dates', nargs='+')
    parser.add_argument('--timing-only', action='store_true')
    parser.add_argument('--formal-run', action='store_true')
    parser.add_argument('--profile-daily-only',action='store_true')
    parser.add_argument('--engineering-kernel', type=Path)
    parser.add_argument('--engineering-kernel-sha256')
    parser.add_argument('--fixed-stage-inputs', action='store_true',
                        help='单日定参测速逐阶段采用完整正式冻结包的六核和 F40 上游输入')
    parser.add_argument('--reuse-fixed-day-inputs', action='store_true',
                        help='固定上游的单日试算在两遍计算间共用已核验的内存行情和时钟')
    parser.add_argument('--share-fixed-stock-preparation', action='store_true',
                        help='固定上游试算按日期和股票复用盘口制备与候选流')
    parser.add_argument('--fuse-fixed-native-candidates', action='store_true',
                        help='共享固定上游逐股制备时，一遍原生候选扫描同时归约六核和结构支持')
    parser.add_argument('--workers', type=int, choices=(1,4,8,16), default=16)
    parser.add_argument('--day-timeout-seconds', type=int, default=1800)
    parser.add_argument('--f40-borrow-sides',action='store_true')
    parser.add_argument('--parallel-structural-publication', action='store_true',
                        help='有界定参并行发布结构支持与 F40 事实归档')
    parser.add_argument('--native-bbo-price-window-count', action='store_true',
                        help='在结构剪枝路径中复用原生报价区间计数')
    parser.add_argument('--f40-day-concurrency', type=int, choices=(1,2,3,6), default=1)
    parser.add_argument('--f40-anchor-concurrency', type=int, choices=(1,2,3,6), default=1)
    parser.add_argument('--overlap-days',type=int,choices=(1,2,3,4,6),default=1)
    parser.add_argument('--f40-prepared-plain',action='store_true')
    parser.add_argument('--parser-threads',type=int,choices=(1,2,4),default=4)
    parser.add_argument('--sql-limit', type=int, default=2)
    parser.add_argument('--prepared-mysql', type=Path, help='绑定有界定参取数使用的 Doris 预处理客户端')
    parser.add_argument('--arrow-page-grouping', action='store_true',
                        help='有界试算在 Arrow 页内分组后转为逐股行情帧')
    parser.add_argument('--pair-native-build',type=Path)
    parser.add_argument('--frozen-structural-pair-math', action='store_true',
                        help='结构阶段使用原生融合和冻结浮点运算，六核与 F40 各自保留签收执行契约')
    parser.add_argument('--structural-pruned-min-rows', type=int,
                        help='达到该三表行数的股票使用已验证的报价窗口剪枝收集结构支持')
    parser.add_argument('--structural-shard-min-rows', type=int,
                        help='达到该三表行数的剪枝股票可借用空闲工位，按交错撤单锚归约结构支持')
    parser.add_argument('--f40-assignment-build',type=Path)
    parser.add_argument('--f40-grouped-cost',action='store_true',
                        help='沪市 F40 成本定参对符合数值条件的重股按同价同量分组')
    parser.add_argument('--f40-grouped-observation',action='store_true',
                        help='沪市 F40 匹配对重股按同价同量区间统计并写入候选')
    parser.add_argument('--f40-certified-reverse',action='store_true',
                        help='沪市大匹配分量在验证唯一最优后采用倒序指派')
    parser.add_argument('--priority-build',type=Path)
    parser.add_argument('--exact-object-build',type=Path)
    parser.add_argument('--event-order-build',type=Path)
    parser.add_argument('--pair-dispatch-policy',type=Path)
    parser.add_argument('--pair-dispatch-build',type=Path)
    parser.add_argument('--pair-native-threads',type=int,choices=(1,4,8,16),default=4)
    parser.add_argument('--batch-input-identities',action='store_true')
    parser.add_argument('--page-workload-model',type=Path)
    parser.add_argument('--page-workload-target',type=float,default=.8)
    parser.add_argument('--structural-reduction-workers',type=int,choices=(1,16),default=16)
    parser.add_argument('--structural-config', type=Path,
        default=REPO/'因子/algobench/configs/formal_real_data_calibration_sse_public_340_v1.yaml')
    args=parser.parse_args(argv)
    if (args.f40_grouped_cost or args.f40_grouped_observation or args.f40_certified_reverse) and args.f40_assignment_build is None:
        parser.error('selected F40 execution requires a native assignment build')
    if args.parallel_structural_publication and not args.timing_only:
        parser.error('parallel structural publication requires a bounded timing run')
    if args.native_bbo_price_window_count and (not args.timing_only or args.pair_native_build is None
            or args.structural_pruned_min_rows is None):
        parser.error('native BBO price window counts require bounded structural pruning and a pair build')
    if args.fuse_fixed_native_candidates and (not args.share_fixed_stock_preparation
            or not args.frozen_structural_pair_math):
        parser.error('native candidate fusion requires shared stock preparation and frozen structural math')
    if args.f40_grouped_observation and not args.timing_only:
        parser.error('F40 grouped observation requires bounded timing')
    if args.f40_certified_reverse and not args.timing_only:
        parser.error('F40 certified reverse assignment requires bounded timing')
    from algobench.formal_calibration_assignment_native import preferred_assignment_build
    try:
        args.f40_assignment_build = preferred_assignment_build(args.f40_assignment_build)
    except ValueError as error:
        parser.error(str(error))
    if (args.engineering_kernel is None) != (args.engineering_kernel_sha256 is None):
        parser.error('engineering kernel requires both its path and SHA-256')
    date_count = len(args.dates or ())
    if args.fixed_stage_inputs and (not args.timing_only or not 1 <= date_count <= 5 or not args.engineering_kernel):
        parser.error("fixed stage inputs require one to five timing-only dates and an authenticated full-period runtime")
    if args.reuse_fixed_day_inputs and (not args.fixed_stage_inputs or date_count != 1
            or args.overlap_days != 1 or args.profile_daily_only):
        parser.error('fixed-day input reuse requires the single-date fixed-stage timing entry')
    if args.share_fixed_stock_preparation and (not args.fixed_stage_inputs
            or args.profile_daily_only or args.reuse_fixed_day_inputs):
        parser.error('shared stock preparation requires fixed stage inputs and its own timing scope')
    if bool(args.pair_dispatch_policy)!=bool(args.pair_dispatch_build):
        parser.error('SSE selective pairing requires both policy and native build')
    if args.pair_dispatch_policy is not None:
        if args.overlap_days < 2 and not (args.reuse_fixed_day_inputs and args.frozen_structural_pair_math):
            parser.error('SSE selective pairing requires the shared stock ledger')
        if args.pair_native_build is not None:
            from algobench.formal_sse_pair_dispatch import load_sse_pair_policy
            try:
                policy = load_sse_pair_policy(args.pair_dispatch_policy)['policy']
            except (OSError, ValueError) as error:
                parser.error(str(error))
            if not args.frozen_structural_pair_math or policy['minimum_workload']['structural'] is not None:
                parser.error('combined SSE native pairing requires kernel-only dispatch and frozen structural math')
    if args.f40_borrow_sides and args.pair_native_build is not None and not args.frozen_structural_pair_math:
        parser.error('F40 side borrowing requires the Python pairing path')
    if args.f40_anchor_concurrency>args.f40_day_concurrency:
        parser.error('F40 anchor concurrency must fit the date budget')
    if args.pair_native_build is not None and args.overlap_days < 2:
        if not (args.reuse_fixed_day_inputs or args.share_fixed_stock_preparation and args.frozen_structural_pair_math):
            parser.error('single-day native calibration requires fixed-day inputs or frozen shared stock preparation')
    if args.frozen_structural_pair_math and (args.pair_native_build is None or not args.timing_only):
        parser.error('frozen structural math requires a bounded calibration and a native pair build')
    if args.structural_pruned_min_rows is not None and (args.structural_pruned_min_rows < 1
            or not args.frozen_structural_pair_math):
        parser.error('structural window pruning requires a positive row threshold and frozen structural scoring')
    if args.structural_shard_min_rows is not None and (args.structural_pruned_min_rows is None
            or args.structural_shard_min_rows < args.structural_pruned_min_rows):
        parser.error('structural sharding requires a row threshold within the pruned structural path')
    if args.profile_daily_only and (not args.timing_only or len(args.dates or [])!=1):
        parser.error('daily profiling requires timing-only and exactly one date')
    if args.arrow_page_grouping and not args.timing_only:
        parser.error('Arrow page grouping requires bounded timing')
    return args


def main(argv=None):
    args = parse_args(argv)
    from algobench.formal_factor_resources import observe_scope_resources
    resources = observe_scope_resources()
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()
    if (os.name!='posix' or os.getuid()!=1005 or revision!=args.expected_revision
            or resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3):
        raise ValueError('SSE calibration requires wenjie, published SHA and 16-core/100-GiB guard')
    if not args.timing_only and not args.formal_run:
        raise ValueError('601-day formal run has not been authorized')
    if args.timing_only and (not args.dates or not 1<=len(args.dates)<=5):
        raise ValueError('bounded calibration requires one through five dates')
    capacity_roots(args)
    if args.formal_run and (args.timing_only or args.engineering_kernel is not None
            or not args.output.is_relative_to(MOUNT/'outputs/sirui')
            or not args.output.name.startswith('sse-public340-calibration-')):
        raise ValueError('formal calibration requires its own root and full-period kernels')
    os.environ['SIRUI_F40_TEMP_ROOT'] = str(args.hot/'f40-temp')
    Path(os.environ['SIRUI_F40_TEMP_ROOT']).mkdir(parents=True,exist_ok=True)
    if args.overlap_days == 1 and args.pair_native_build is not None:
        from snapshot.resource_ledger import ResourceLedger
        ledger = args.hot / 'resource-ledgers' / 'fixed-day' / str(time.monotonic_ns())
        args.resource_ledger = ResourceLedger(str(ledger), 16, 64*1024**3)
    campaign = Calibration(args)
    try:
        campaign.run()
    except Exception as error:
        campaign.publish('STOPPED.json',dict(error=str(error),traceback=traceback.format_exc(),
            stopped_new_dates=True,revision=revision))
        raise
    finally:
        campaign.fixed_stock_results = None
        if campaign.fixed_day_input is not None:
            campaign.fixed_day_input = None
            STATE.clear()


if __name__=='__main__':
    main()
