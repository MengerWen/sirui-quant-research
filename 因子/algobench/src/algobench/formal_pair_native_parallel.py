"""固定逻辑分区的 C++ 股内并行；共享账本准入，按撤单轴归并。"""
import ctypes as ct
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
import time

import numpy as np

from .formal_pair_native import _P, _pointer, _thread_slots, current_pair_native_execution, submit_pair_task
from .formal_pair_native_stock import COUNT_NAMES

_CONTINUATION_SCAN_POSITIONS = 1_000_000


def _component_profile(native, handle):
    if not current_pair_native_execution().profile_components:
        return None
    values, batches = np.empty(10), np.empty(6,np.int64)
    native.check(native.library.pair_partition_profile(handle,_pointer(values),_pointer(batches)))
    names = ('enumeration_gate_audit','score_local','group_burst_transform','response','bbo')
    return dict(batch_count=int(batches[0]),maximum_raw_positions_per_batch=1024,
        response_work=dict(zip(('candidate_rows','invalid_groups','bounds_lookups','zero_consistency_rules','queried_rules'),
            map(int,batches[1:]))),
        stages={name:dict(cpu_seconds=float(values[i]),wall_seconds=float(values[i+5])) for i,name in enumerate(names)})


def _run_streamed_partitions(plan,audit,summaries,cuts,estimated,worker_budget,memory_limited_workers):
    settings = current_pair_native_execution()
    native,cursor = plan.native,plan.cursor
    logical = len(cuts)-1
    owners,completed = {},[]
    counts = np.zeros(len(COUNT_NAMES),np.int64)
    peak = maximum_scanned = maximum_emitted = scan_calls = flush_calls = 0
    driver_cpu = 0.
    def create(index):
        wall,cpu = time.perf_counter(),time.thread_time()
        handle = _P()
        native.check(native.library.pair_partition_create(plan._handle,int(cuts[index]),int(cuts[index+1]),
            int(audit.fingerprint),worker_budget,ct.byref(handle)))
        return handle,dict(index=index,cpu_seconds=time.thread_time()-cpu,wall_seconds=time.perf_counter()-wall)
    def advance(handle):
        wall,cpu = time.perf_counter(),time.thread_time()
        info = np.empty(5,np.int64)
        native.check(native.library.pair_partition_advance(handle,_CONTINUATION_SCAN_POSITIONS,_pointer(info)))
        flush = bool(info[0]) or bool(native.library.pair_partition_flush_required(handle))
        return info,time.thread_time()-cpu,time.perf_counter()-wall,flush
    with _thread_slots(replace(settings,threads=memory_limited_workers),estimated,worker_budget) as workers:
        with (ThreadPoolExecutor(max_workers=workers) if workers > 1 else nullcontext(None)) as pool:
            try:
                for offset in range(0,logical,workers):
                    indices = list(range(offset,min(offset+workers,logical)))
                    pending = [submit_pair_task(pool,create,index) for index in indices] if pool else []
                    timings,errors = {},[]
                    for number,index in enumerate(indices):
                        try:
                            handle,timing = pending[number].result() if pool else create(index)
                            owners[index],timings[index] = handle,timing
                        except BaseException as error: errors.append(error)
                    if errors: raise errors[0]
                    for index in indices:
                        native.check(native.library.pair_partition_stream(plan._handle,owners[index],settings.partition_graph_bytes))
                    active = indices
                    while active:
                        pending = [submit_pair_task(pool,advance,owners[index]) for index in active] if pool else []
                        following,errors = [],[]
                        for number,index in enumerate(active):
                            try:
                                info,cpu,wall,flush = pending[number].result() if pool else advance(owners[index])
                                timings[index]['cpu_seconds'] += cpu;timings[index]['wall_seconds'] += wall
                                scan_calls += 1
                                peak = max(peak,int(info[1]))
                                maximum_scanned = max(maximum_scanned,int(info[3]))
                                maximum_emitted = max(maximum_emitted,int(info[4]))
                                if flush:
                                    started = time.thread_time()
                                    native.check(native.library.pair_partition_flush_bbo(plan._handle,owners[index]))
                                    driver_cpu += time.thread_time()-started
                                    flush_calls += 1
                                if not info[0]: following.append(index)
                            except BaseException as error: errors.append(error)
                        if errors: raise errors[0]
                        active = following
                    for index in indices:
                        handle = owners[index]
                        current,info = np.empty(len(COUNT_NAMES),np.int64),np.empty(2,np.int64)
                        started = time.thread_time()
                        native.check(native.library.pair_partition_merge(plan._handle,handle,_pointer(current),_pointer(info)))
                        if audit.fingerprint and info[0]:
                            pointer = native.library.pair_partition_hashes(handle)
                            hashes = np.ctypeslib.as_array(ct.cast(pointer,ct.POINTER(ct.c_uint64)),shape=(int(info[0]),))
                            for summary in summaries:
                                if summary._fingerprint_hasher is not None: summary._fingerprint_hasher.update(hashes.view(np.uint8))
                        driver_cpu += time.thread_time()-started
                        timings[index]['components'] = _component_profile(native,handle)
                        counts += current;completed.append(timings[index])
                        native.library.pair_partition_destroy(handle)
                        del owners[index]
            finally:
                if pool: pool.shutdown(wait=True,cancel_futures=True)
                for handle in owners.values(): native.library.pair_partition_destroy(handle)
    return counts,scan_calls,maximum_scanned,maximum_emitted,dict(logical_partitions=logical,
        actual_workers=workers,requested_workers=settings.threads,worker_state_budget=worker_budget,
        memory_limited_workers=memory_limited_workers,peak_partition_bytes=peak,
        root_state_budget=settings.root_state_bytes or settings.maximum_state_bytes//4,
        estimated_window_positions=estimated,cuts=list(map(int,cuts)),partitions=completed,
        streamed_bbo_graphs=True,partition_graph_limit=settings.partition_graph_bytes,
        scan_calls=scan_calls,flush_calls=flush_calls,driver_cpu_seconds=driver_cpu)


def run_native_partitions(plan, audit, summaries):
    from .formal_parallel_production_pairs import candidate_pair_workload, contiguous_workload_cuts
    from .formal_pair_stream import PreparedPairCandidateInputs
    cursor, native = plan.cursor, plan.native
    settings = current_pair_native_execution()
    prepared = PreparedPairCandidateInputs(cursor.orders, cursor.cancels, None)
    workload = candidate_pair_workload(prepared, cursor._wall_seconds)
    estimated = int(workload.sum())
    logical_partitions = settings.logical_partitions or (16 if estimated >= settings.minimum_parallel_rows else 1)
    cuts = contiguous_workload_cuts(workload, logical_partitions)
    native.check(native.library.pair_plan_profile(plan._handle,int(settings.profile_components)))
    cursor._started = True
    # Root state and audit have a separate quarter of the configured total.
    # Each admitted worker reserves a complete bounded partition, including hashes.
    root_budget = settings.root_state_bytes or settings.maximum_state_bytes//4
    worker_pool_budget = settings.maximum_state_bytes-root_budget
    worker_budget = settings.partition_state_bytes or worker_pool_budget//max(settings.threads, 1)
    memory_limited_workers = max(1,min(settings.threads,worker_pool_budget//worker_budget))
    if settings.partition_graph_bytes and plan._bbo_bundle is not None and any(
            not collector.support_only for collector in plan._bbo_bundle.collectors):
        return _run_streamed_partitions(plan,audit,summaries,cuts,estimated,worker_budget,memory_limited_workers)
    fingerprint = audit.fingerprint
    handles, completed = [], []

    def partition(index):
        create_cpu = time.thread_time()
        handle = _P()
        native.check(native.library.pair_partition_create(plan._handle, int(cuts[index]), int(cuts[index+1]),
            int(fingerprint), worker_budget, ct.byref(handle)))
        create_cpu = time.thread_time()-create_cpu
        try:
            wall, cpu = time.perf_counter(), time.thread_time()
            native.check(native.library.pair_partition_run(handle))
            return handle, dict(index=index, cpu_seconds=time.thread_time()-cpu, wall_seconds=time.perf_counter()-wall,
                create_cpu_seconds=create_cpu,components=_component_profile(native,handle))
        except BaseException:
            native.library.pair_partition_destroy(handle)
            raise

    counts = np.zeros(len(COUNT_NAMES), np.int64)
    maximum_scanned = maximum_emitted = peak_partition = 0
    driver_cpu = 0.
    with _thread_slots(replace(settings,threads=memory_limited_workers), estimated, worker_budget) as workers:
        with (ThreadPoolExecutor(max_workers=workers) if workers > 1 else nullcontext(None)) as pool:
            pending = []
            try:
                for offset in range(0, logical_partitions, workers):
                    # A bounded wave prevents completed out-of-order partitions
                    # from retaining an unbounded number of states.
                    pending = [submit_pair_task(pool, partition, i) for i in range(offset, min(offset+workers,logical_partitions))] if pool else []
                    for index in range(offset, min(offset+workers, logical_partitions)):
                        handle, timing = pending[index-offset].result() if pool else partition(index)
                        handles.append(handle)
                        driver_started = time.thread_time()
                        current, info = np.empty(len(COUNT_NAMES), np.int64), np.empty(2, np.int64)
                        native.check(native.library.pair_partition_merge(plan._handle, handle, _pointer(current), _pointer(info)))
                        if fingerprint and info[0]:
                            pointer = native.library.pair_partition_hashes(handle)
                            hashes = np.ctypeslib.as_array(ct.cast(pointer, ct.POINTER(ct.c_uint64)), shape=(int(info[0]),))
                            for summary in summaries:
                                if summary._fingerprint_hasher is not None:
                                    summary._fingerprint_hasher.update(hashes.view(np.uint8))
                        counts += current
                        maximum_scanned, maximum_emitted = max(maximum_scanned,int(current[14])), max(maximum_emitted,int(info[0]))
                        peak_partition = max(peak_partition,int(info[1]))
                        completed.append(timing)
                        native.library.pair_partition_destroy(handle)
                        driver_cpu += time.thread_time()-driver_started
                        handles.pop()
                    pending = []
            finally:
                if pool:
                    pool.shutdown(wait=True, cancel_futures=True)
                for future in pending:
                    if future.done() and not future.cancelled() and future.exception() is None:
                        handle, _ = future.result()
                        # Already merged handles were destroyed above.
                        if not any(row['index'] == pending.index(future)+offset for row in completed):
                            native.library.pair_partition_destroy(handle)
                for handle in handles:
                    # The unmerged handle may also occur in pending.
                    if not pool:
                        native.library.pair_partition_destroy(handle)
    return counts, logical_partitions, maximum_scanned, maximum_emitted, dict(logical_partitions=logical_partitions,
        actual_workers=workers, requested_workers=settings.threads, worker_state_budget=worker_budget,
        memory_limited_workers=memory_limited_workers,
        peak_partition_bytes=peak_partition, root_state_budget=root_budget,
        estimated_window_positions=estimated, cuts=list(map(int,cuts)), partitions=completed,
        driver_cpu_seconds=driver_cpu,component_clock_collected=settings.profile_components)
