"""复用原生范围响应和完整侧断点，在100GiB内分阶段完成BBO图匹配。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd() / 'scripts'))
import _bootstrap
sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np
import recover_sse_bbo_exclusive as exclusive
from algobench import formal_bbo_side_execution as sides
from algobench.formal_bbo_checkpoint import save_side
from algobench.formal_pair_native import NativePairLibrary
from algobench.formal_pairing import PairCandidateBuildStats
from algobench.formal_worker_memory import _resident_bytes, reclaim_worker_memory
from sse_bbo_grid import BboTimeGrid
from sse_bbo_grid_exec import MemfdStore, transition, restore
from sse_bbo_grid_match import match_grid
from sse_bbo_runtime_control import RuntimeBboControl
from sse_bbo_windows import bind_parallel_windows

FILES = ('recover_sse_bbo_grid.py','sse_bbo_grid.py','sse_bbo_grid_exec.py',
         'sse_bbo_grid_match.py','recover_sse_bbo_exclusive.py','sse_bbo_runtime_control.py',
         'sse_bbo_windows.py')


class CompleteSideSaved(BaseException):
    pass


def verify_bundle(revision):
    for name in FILES:
        expected = subprocess.check_output(['git','show',revision + ':scripts/' + name],
            cwd=exclusive.production.ROOT)
        if hashlib.sha256(expected).digest() != hashlib.sha256(Path(__file__).with_name(name).read_bytes()).digest():
            raise ValueError('BBO恢复入口与已发布Git对象不符：' + name)


def execution_resources(args):
    windows=getattr(args,'window_workers',1)
    if (type(windows) is not int or not 1<=windows<=15 or type(args.event_workers) is not int
            or not 1<=args.event_workers<=16):
        raise ValueError('BBO窗口或事件worker超出允许范围')
    buffered=getattr(args,'buffered_events',False)
    window_slots=windows if windows>1 else 0
    events=(max(0,args.event_workers-1) if buffered or not window_slots else
        args.event_workers if args.event_workers>1 else 0)
    if events+window_slots+1>16:
        raise ValueError('BBO窗口、事件和主线程合计超过16核')
    if getattr(args,'parallel_event_dispatch',False) and (not buffered or args.event_workers<3):
        raise ValueError('并行派发需要至少两条稳定事件队列')
    if (getattr(args,'fast_range_counts',False) or getattr(args,'parallel_event_dispatch',False)) and not window_slots:
        raise ValueError('端点检查或并行派发需要窗口准备线程')
    return dict(extra_slots=events+window_slots,event_slots=events,window_slots=window_slots,
        memory_bytes=events*768*1024**2+(768*1024**2 if window_slots else 0))


def bounded_side(source, task, args):
    resources=execution_resources(args)
    if not resources['extra_slots']:
        return _bounded_side(source, task, args)
    ledger = source.get('resource_ledger')
    if ledger is None:
        raise ValueError('BBO事件并发要求原父任务共享资源账本')
    lease = ledger.acquire(resources['extra_slots'],resources['memory_bytes'],label='bbo-event-window-workers')
    if lease is None:
        raise MemoryError('BBO事件worker超过原共享CPU或内存预算')
    with lease:
        return _bounded_side(source, task, args)


def _bounded_side(source, task, args):
    started, cpu = time.monotonic(), time.process_time()
    specification, side = task
    stage = bool(args.grid_side_only)
    if stage and not source.get('bbo_native_build_manifest'):
        raise ValueError('巨型BBO网格恢复必须绑定已验收原生构建')
    base = sides.BboSideSink
    store = MemfdStore() if stage else None
    runtime=RuntimeBboControl(args.control,profile_first=args.profile_first_bbo_batch,
        label=f'{specification}-'+('B' if side==0 else 'S'))
    requested_affinity=getattr(args,'construction_cpus',None)
    original_affinity=None
    consumers=[]
    if requested_affinity:
        requested_affinity={int(value) for value in requested_affinity.split(',')}
        original_affinity=os.sched_getaffinity(0)
        if not requested_affinity or len(requested_affinity)>16 or not requested_affinity<=original_affinity:
            raise ValueError('BBO构图CPU亲和性超出原可用范围或16核预算')
    class GridSink(base):
        def bind_context(self, context):
            super().bind_context(context)
            if len(self._bbo_collectors) != 1:
                raise ValueError('BBO网格入口必须独立运行一个完整侧')
            collector = next(iter(self._bbo_collectors.values()))
            prepared = source['kwargs']['prepared_inputs']
            collector._accumulator = BboTimeGrid(prepared.orders, prepared.cancels,
                collector.ts, collector.seq, collector.bid_changed, own=collector.own, side=side,
                max_wall_seconds=source['kwargs']['max_wall_seconds'],
                allocate=store.allocate if store else None,
                native_manifest=source.get('bbo_native_build_manifest'),event_workers=args.event_workers,
                range_engine=getattr(args,'range_engine','local'),
                buffered_events=getattr(args,'buffered_events',False),
                event_owner_block=getattr(args,'event_owner_block',512),
                event_dispatch_batch=getattr(args,'event_dispatch_batch',1))
            grid=collector._accumulator
            if getattr(args,'window_workers',1)>1:
                grid.planned_peak+=768*1024**2
                if grid.planned_peak>100*1024**3:
                    raise MemoryError('BBO窗口准备工作区超出100GiB准入')
            grid.minimum_event_workers=3 if getattr(args,'parallel_event_dispatch',False) else 1
            dispatcher=bind_parallel_windows(collector,getattr(args,'window_workers',1),
                fast_ranges=getattr(args,'fast_range_counts',False),
                parallel_dispatch=getattr(args,'parallel_event_dispatch',False))
            consumers.append((collector,grid,dispatcher))
            collector.general_range_index = True
            runtime.bind(collector._accumulator)
            reclaim_worker_memory()
            if stage and _resident_bytes() > 32 * 1024**3:
                raise MemoryError('BBO独立来源超过已准入32GiB工作集')
            grid = collector._accumulator
            if args.prefault_grid:
                prefault_started=time.monotonic()
                print(json.dumps(dict(event='bbo_grid_prefault_started',cells=grid.cells)),flush=True)
                for name in ('scores','times','sequences','cancels','ordinals'):
                    getattr(grid,name).fill(0)
                print(json.dumps(dict(event='bbo_grid_prefault_complete',
                    seconds=time.monotonic()-prefault_started,resident_bytes=_resident_bytes())),flush=True)
            print(json.dumps(dict(event='bbo_grid_admitted', specification=specification,
                side='B' if side == 0 else 'S', cells=grid.cells, grid_bytes=grid.cells * 28,
                planned_peak_bytes=grid.planned_peak, resident_bytes=_resident_bytes(),
                general_range_index=True,event_workers=grid.event_workers)), flush=True)
            if stage:
                exclusive.production.save(args, Path('grid-admission.json'), dict(
                    passed=True, factor_production_accepted=False, source_identity=source['bbo_checkpoint_identity'],
                    cells=grid.cells, grid_bytes=grid.cells * 28, planned_peak_bytes=grid.planned_peak,
                    source_resident_bytes=_resident_bytes(), operation_revision=args.helper_revision,
                    raw_three_tables_persisted=False,event_workers=grid.event_workers))

        def _consume_response_sources(self,view,scored_arrays,response_arrays):
            collector=next(iter(self._bbo_collectors.values()))
            grid=collector._accumulator
            def calculate():
                result=super(GridSink,self)._consume_response_sources(view,scored_arrays,response_arrays)
                started=time.perf_counter()
                grid.flush()
                collector.elapsed+=time.perf_counter()-started
                return result
            return runtime.consume(grid,calculate)

        def finish(self, *, stats):
            for _,_,dispatcher in consumers:
                if dispatcher is not None:
                    dispatcher.close()
            for collector in self._bbo_collectors.values():
                collector._accumulator.close_workers()
            if original_affinity is not None:
                os.sched_setaffinity(0,original_affinity)
                print(json.dumps(dict(event='bbo_matching_affinity_restored',
                    construction_cpus=sorted(requested_affinity),
                    matching_cpus=sorted(os.sched_getaffinity(0)))),flush=True)
            if not stage:
                return super().finish(stats=stats)
            collector = next(iter(self._bbo_collectors.values()))
            grid = collector._accumulator
            grid.close_workers()
            metadata = dict(specification=specification, side='B' if side == 0 else 'S',
                stats=asdict(stats), started_monotonic=started, started_cpu=cpu,
                matching_started_monotonic=time.monotonic(), production_revision=args.expected_revision,
                output=str(args.output), control=str(args.control),
                checkpoint={name:str(source[name]) for name in
                    ('bbo_checkpoint_identity','bbo_checkpoint_root','bbo_checkpoint_scratch')},
                native_graph_identity=NativePairLibrary(source['bbo_native_build_manifest']).identity,
                telemetry=dict(registered_logic=collector.params.registered_logic,
                    single_side_bbo_events=len(collector.ts), observable_transition_candidates=collector.event_count,
                    positive_response_candidates=int(collector.positive_count),
                    penalty_rejected_candidates=int(collector.rejected_count),
                    matching_graph_edges=grid.count, traversal_diagnostics=dict(collector.traversal_diagnostics),
                    action_diagnostics=dict(collector.action_diagnostics), graph_storage=grid.telemetry(),
                    execution_control=runtime.summary(),
                    parallel_windows=consumers[0][2].summary() if consumers[0][2] is not None else None,
                    response_seconds=collector.elapsed), penalty=collector.penalty)
            transition(store, grid, collector.best, metadata, args.control/'grid-handoff.json',
                Path(__file__), args.helper_revision)
            raise RuntimeError('BBO匹配进程交接未执行')
    original_backend = sides.native_graph_accumulator
    def backend(storage, manifest):
        if isinstance(storage, BboTimeGrid):
            if str(storage.native_manifest) != str(manifest):
                raise ValueError('BBO网格与原生响应构建不一致')
            return storage
        return original_backend(storage, manifest)
    try:
        if original_affinity is not None:
            os.sched_setaffinity(0,requested_affinity)
        with patch.object(sides, 'BboSideSink', GridSink), patch.object(sides, 'native_graph_accumulator', backend):
            return sides.run_bbo_side(source, task)
    finally:
        active_error=sys.exc_info()[0] is not None
        cleanup_error=None
        for collector,grid,dispatcher in consumers:
            try:
                if dispatcher is not None:
                    dispatcher.close()
                grid.close_workers()
            except BaseException as error:
                if not active_error and cleanup_error is None:
                    cleanup_error=error
                print(json.dumps(dict(event='bbo_worker_cleanup_error',error=repr(error))),flush=True)
        if original_affinity is not None:
            os.sched_setaffinity(0,original_affinity)
        if cleanup_error is not None:
            raise cleanup_error


def finish_matching(args):
    verify_bundle(args.helper_revision)
    record, grid, best, mappings = restore(args.manifest, args.manifest_sha256, args.helper_revision)
    meta = record['metadata'];production = exclusive.production
    production.revision(meta['production_revision'])
    planned = grid.cells * 20 + (grid.count + len(grid.ts)) * (
        16 if grid.count + len(grid.ts) > np.iinfo(np.int32).max else 12) + 4 * 1024**3
    if planned > 100 * 1024**3:
        raise MemoryError('BBO完整网格与稀疏匹配目标超出100GiB准入')
    resources = production.observe_scope_resources()
    if resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100 * 1024**3:
        raise ValueError('BBO分阶段匹配要求原16核100GiB guard')
    print(json.dumps(dict(event='bbo_grid_source_heap_released', pid=record['pid'],
        resident_bytes=_resident_bytes(), planned_matching_peak_bytes=planned,
        graph_edges=grid.count, retained_payload_bytes=record['numerical_payload_bytes'])), flush=True)
    matches = match_grid(grid, grid.ts, grid.seq, meta['penalty'])
    matching_seconds = time.monotonic() - meta['matching_started_monotonic']
    telemetry = dict(meta['telemetry'], matched_edges=len(matches), matching_seconds=matching_seconds)
    row = dict(specification=meta['specification'], side=meta['side'], pid=record['pid'],
        stats=PairCandidateBuildStats(**meta['stats']), matches=matches, best_positive=best[best > 0],
        telemetry=telemetry, transferred_graph_edges=0, matching_seconds=matching_seconds,
        response_seconds=telemetry['response_seconds'], graph_edges=grid.count,
        traversal=telemetry['traversal_diagnostics'], native_graph_identity=meta['native_graph_identity'],
        wall_seconds=time.monotonic() - meta['started_monotonic'], cpu_seconds=time.process_time() - meta['started_cpu'])
    save_side(meta['checkpoint'], (meta['specification'], 0 if meta['side'] == 'B' else 1), row)
    result = dict(passed=True, factor_production_accepted=False, source_identity=meta['checkpoint']['bbo_checkpoint_identity'],
        checkpoint_key=row['checkpoint_key'], graph_edges=grid.count, matches=len(matches),
        side=meta['side'], specification=meta['specification'], operation_revision=args.helper_revision,
        production_revision=meta['production_revision'], same_process_handoff=True,
        matching_seconds=matching_seconds, response_seconds=row['response_seconds'],
        wall_seconds=row['wall_seconds'], cpu_seconds=row['cpu_seconds'],
        planned_matching_peak_bytes=planned, raw_three_tables_persisted=False)
    namespace=argparse.Namespace(control=Path(meta['control']),output=Path(meta['output']))
    production.save(namespace, Path('grid-side-complete.json'), result)
    print(json.dumps(dict(event='bbo_grid_side_complete', **result)), flush=True)


def main():
    if sys.argv[1:2] == ['match']:
        parser=argparse.ArgumentParser()
        parser.add_argument('stage',choices=['match'])
        parser.add_argument('--manifest',type=Path,required=True)
        parser.add_argument('--manifest-sha256',required=True)
        parser.add_argument('--helper-revision',required=True)
        return finish_matching(parser.parse_args())
    production=exclusive.production
    parser=production.parser(commands=('stock',))
    parser.add_argument('--helper-revision',required=True)
    parser.add_argument('--grid-side-only',action='store_true')
    parser.add_argument('--expected-bbo-identity')
    parser.add_argument('--specification',type=int,default=1)
    parser.add_argument('--event-workers',type=int,default=1,choices=range(1,17))
    parser.add_argument('--window-workers',type=int,default=1,choices=range(1,16))
    parser.add_argument('--range-engine',choices=('local','direct'),default='local')
    parser.add_argument('--buffered-events',action='store_true')
    parser.add_argument('--event-owner-block',type=int,default=512)
    parser.add_argument('--event-dispatch-batch',type=int,default=1,choices=range(1,65))
    parser.add_argument('--parallel-event-dispatch',action='store_true')
    parser.add_argument('--fast-range-counts',action='store_true')
    parser.add_argument('--prefault-grid',action='store_true')
    parser.add_argument('--profile-first-bbo-batch',action='store_true')
    parser.add_argument('--construction-cpus',help='构图阶段的CPU编号，逗号分隔；匹配前恢复原亲和性')
    args=parser.parse_args()
    execution_resources(args)
    if len(args.date or []) != 1 or len(args.code or []) != 1 or args.stock_mode != 'candidate':
        raise ValueError('BBO网格恢复只接受单日单股candidate')
    if args.save_stock_result or args.require_bbo_reuse:
        raise ValueError('BBO网格入口只签收完整侧或有界对照，不保存整股结果')
    production.revision(args.expected_revision);verify_bundle(args.helper_revision)
    preflight=production.load_preflight(args)
    def single(*, lifecycle,prestate,context,sink,settings,**kwargs):
        source,_=exclusive.complete_side_source(lifecycle,prestate,context,sink.plan,settings,kwargs)
        if not args.expected_bbo_identity or source.get('bbo_checkpoint_identity') != args.expected_bbo_identity:
            raise ValueError('独立BBO侧的来源与已保存断点不一致')
        row=bounded_side(source,(args.specification,1),args)
        if row.get('checkpoint_reused') is not True:
            raise ValueError('独立完整侧没有进入匹配交接或复用原生断点')
        raise CompleteSideSaved()
    if not args.grid_side_only and args.stock_baseline_output is None:
        raise ValueError('完整网格对照必须绑定已签收的真实股票日')
    def call(source,task):return bounded_side(source,task,args)
    with patch.object(exclusive.parallel,'produce_parallel_production_pairs',
                      single if args.grid_side_only else exclusive.produce_complete_sides), \
            patch.object(exclusive,'run_bbo_side',call), \
            patch.object(production,'accepted_stock_reference',exclusive.accepted_stock_reference):
        try:
            return production.stock_probe(args,preflight)
        except CompleteSideSaved:
            return None


if __name__ == '__main__':
    main()
