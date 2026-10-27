"""固定逻辑分区的 C++ 股内并行；共享账本准入，按撤单轴归并。"""
import ctypes as ct
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
import time

import numpy as np

from .formal_pair_native import _P, _pointer, _thread_slots, current_pair_native_execution, submit_pair_task
from .formal_pair_native_stock import COUNT_NAMES


def run_native_partitions(plan, audit, summaries):
    from .formal_parallel_production_pairs import candidate_pair_workload, contiguous_workload_cuts
    from .formal_pair_stream import PreparedPairCandidateInputs
    cursor, native = plan.cursor, plan.native
    settings = current_pair_native_execution()
    prepared = PreparedPairCandidateInputs(cursor.orders, cursor.cancels, None)
    workload = candidate_pair_workload(prepared, cursor._wall_seconds)
    estimated = int(workload.sum())
    logical_partitions = 16 if estimated >= settings.minimum_parallel_rows else 1
    cuts = contiguous_workload_cuts(workload, logical_partitions)
    cursor._started = True
    # Root state and audit have a separate quarter of the configured total.
    # Each admitted worker reserves a complete bounded partition, including hashes.
    root_budget = settings.root_state_bytes or settings.maximum_state_bytes//4
    worker_pool_budget = settings.maximum_state_bytes-root_budget
    worker_budget = settings.partition_state_bytes or worker_pool_budget//max(settings.threads, 1)
    memory_limited_workers = max(1,min(settings.threads,worker_pool_budget//worker_budget))
    fingerprint = audit.fingerprint
    handles, completed = [], []

    def partition(index):
        handle = _P()
        native.check(native.library.pair_partition_create(plan._handle, int(cuts[index]), int(cuts[index+1]),
            int(fingerprint), worker_budget, ct.byref(handle)))
        try:
            wall, cpu = time.perf_counter(), time.thread_time()
            native.check(native.library.pair_partition_run(handle))
            return handle, dict(index=index, cpu_seconds=time.thread_time()-cpu, wall_seconds=time.perf_counter()-wall)
        except BaseException:
            native.library.pair_partition_destroy(handle)
            raise

    counts = np.zeros(len(COUNT_NAMES), np.int64)
    maximum_scanned = maximum_emitted = peak_partition = 0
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
        estimated_window_positions=estimated, cuts=list(map(int,cuts)), partitions=completed)
