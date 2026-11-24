"""撤单锚分片共享只读输入，各自归约后按固定顺序合并结构支持。"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import fields, is_dataclass, replace
import os
from pathlib import Path
import time
import threading

import numpy as np
import pandas as pd

_FORK_INPUT = None
_CURRENT_CPU_SLOT = threading.local()


def structural_cpu_capacity(root, default=16):
    try:
        value = int((Path(root) / 'active_capacity').read_text())
    except FileNotFoundError:
        return default
    if not 1 <= value <= 16:
        raise ValueError('active structural CPU capacity must be inside the sixteen-core budget')
    return value


def set_structural_cpu_capacity(root, capacity):
    if type(capacity) is not int or not 1 <= capacity <= 16:
        raise ValueError('active structural CPU capacity must be inside the sixteen-core budget')
    root = Path(root).resolve()
    if 'hdd-store' in root.parts:
        raise ValueError('structural CPU slots require local file locks')
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / f'.active_capacity-{os.getpid()}-{threading.get_ident()}.tmp'
    temporary.write_text(str(capacity))
    temporary.replace(root / 'active_capacity')


def structural_pair_workers(rows, *, workers, min_rows, overlap_min_rows, cpu_slots):
    if rows >= min_rows:
        reserved = 1 if os.environ.get('SIRUI_STRUCTURAL_STREAM_F40') == '1' else 0
        available = min(workers, int(os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY', '16')) - reserved)
        active = structural_cpu_capacity(cpu_slots) if cpu_slots is not None else 16
        if active < 16:
            # The parser owns the remaining slots until extraction finishes.
            overlap = int(os.environ.get('SIRUI_STRUCTURAL_LARGE_STOCK_OVERLAP_WORKERS', '4'))
            if not 1 <= overlap <= 16:
                raise ValueError('large-stock overlap workers must be inside the sixteen-core budget')
            return min(available, max(1, active - reserved), overlap)
        return available
    if (workers > 1 and overlap_min_rows > 0 and rows >= overlap_min_rows
            and cpu_slots is not None and structural_cpu_capacity(cpu_slots) < 16):
        return min(4, workers)
    return 1


@contextmanager
def structural_extraction_slots(root, *, capacity, parser_threads):
    if root is None:
        yield
        return
    import fcntl
    root = Path(root).resolve()
    if 'hdd-store' in root.parts or not 1 <= parser_threads < capacity <= 16:
        raise ValueError('extraction requires local shared slots within the sixteen-core budget')
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'extraction.lock').open('a+b') as extractor:
        fcntl.flock(extractor, fcntl.LOCK_EX)
        reserved = []
        try:
            set_structural_cpu_capacity(root, capacity - parser_threads)
            for index in range(capacity - parser_threads, capacity):
                handle = (root / f'slot-{index:02d}.lock').open('a+b')
                reserved.append(handle)
                fcntl.flock(handle, fcntl.LOCK_EX)
            yield
        finally:
            for handle in reserved:
                fcntl.flock(handle, fcntl.LOCK_UN)
                handle.close()
            set_structural_cpu_capacity(root, capacity)
            fcntl.flock(extractor, fcntl.LOCK_UN)


class _CpuSlot:
    def __init__(self, root, capacity):
        self.root = root
        self.handles = [(root / f"slot-{i:02d}.lock").open("a+b") for i in range(capacity)]
        self.acquired = None

    def acquire(self):
        import fcntl
        while self.acquired is None:
            limit = min(len(self.handles), structural_cpu_capacity(self.root, len(self.handles)))
            for handle in self.handles[:limit]:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.acquired = handle
                    break
                except BlockingIOError:
                    pass
            if self.acquired is None:
                time.sleep(.05)

    def release(self):
        import fcntl
        if self.acquired is not None:
            fcntl.flock(self.acquired, fcntl.LOCK_UN)
            self.acquired = None

    def close(self):
        self.release()
        for handle in self.handles:
            handle.close()


@contextmanager
def structural_cpu_slot(root, capacity=None):
    if root is None:
        yield
        return
    capacity = int(os.environ.get("SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY", "12")) if capacity is None else capacity
    if not 1 <= capacity <= 16:
        raise ValueError("structural CPU slot capacity must be inside the sixteen-core budget")
    root = Path(root).resolve()
    if "hdd-store" in root.parts:
        raise ValueError("structural CPU slots require local file locks")
    root.mkdir(parents=True, exist_ok=True)
    slot = _CpuSlot(root, capacity)
    previous = getattr(_CURRENT_CPU_SLOT, "lease", None)
    try:
        slot.acquire()
        _CURRENT_CPU_SLOT.lease = slot
        yield
    finally:
        _CURRENT_CPU_SLOT.lease = previous
        slot.close()


@contextmanager
def suspended_structural_cpu_slot():
    """父进程等待分片时交还名额，归约前重新取得，避免耗尽名额后互等。"""
    slot = getattr(_CURRENT_CPU_SLOT, "lease", None)
    if slot is None:
        yield
        return
    _CURRENT_CPU_SLOT.lease = None
    slot.release()
    try:
        yield
    finally:
        slot.acquire()
        _CURRENT_CPU_SLOT.lease = slot


def _freeze_input(value, seen=None):
    seen = seen if seen is not None else set()
    if id(value) in seen:
        return
    seen.add(id(value))
    if isinstance(value, np.ndarray):
        value.setflags(write=False)
    elif isinstance(value, pd.DataFrame):
        for block in value._mgr.blocks:
            if isinstance(block.values, np.ndarray):
                block.values.setflags(write=False)
    elif is_dataclass(value):
        for field in fields(value):
            _freeze_input(getattr(value, field.name), seen)
    elif isinstance(value, dict):
        for child in value.values():
            _freeze_input(child, seen)
    elif isinstance(value, (tuple, list)):
        for child in value:
            _freeze_input(child, seen)


def _run_shard(index):
    from .formal_engine import _produce_pair_candidate_source
    from .formal_pair_reducers import PairReducerSink
    source = _FORK_INPUT
    started = time.perf_counter()
    cpu_started = time.process_time()
    with structural_cpu_slot(source["cpu_slots"]):
        admitted = time.perf_counter()
        dual_sink = source.get("dual_sink")
        sink = dual_sink
        if sink is None:
            sink = PairReducerSink(source["plan"], response_execution_mode="optimized")
            sink.bind_context(source["context"])
        kwargs = source["kwargs"]
        shard_index, shard_count = index, source["shards"]
        if "cancel_ranges" in source:
            from .formal_pair_workload_routing import slice_prepared_cancels
            start, stop = source["cancel_ranges"][index]
            kwargs = dict(kwargs, prepared_inputs=slice_prepared_cancels(kwargs["prepared_inputs"], start, stop))
            shard_index, shard_count = 0, 1
        result = _produce_pair_candidate_source(source["lifecycle"], source["prestate"],
            pair_candidate_sinks=(sink,), cancel_shard_index=shard_index,
            cancel_shard_count=shard_count, cancel_shard_mode=source["shard_mode"], **kwargs)
        reduced = result._pair_reduction_result
        if reduced.split_groups or reduced.merge_groups or reduced.burst_evidence or reduced.transformed_local_best or reduced.transform_errors:
            raise ValueError("structural parallel pairs require only local best and BBO supports")
        bbo = dict(reduced.bbo_results)
        window_metrics = {}
        if dual_sink is not None:
            bbo = {("px", name): part for name, part in bbo.items()}
            bbo.update({("act", name): part for name, part in dual_sink.act_bbo_results.items()})
            window_metrics = dual_sink.window_features.telemetry() | dual_sink.shared_windows
        return {"index": index, "pid": os.getpid(), "stats": result.stats,
            "local_best": dict(reduced.local_best), "bbo_results": bbo,
            "telemetry_counts": dict(reduced.telemetry_counts), "stream_telemetry": dict(result.stream_telemetry),
            "telemetry_details": dict(reduced.telemetry_details),
            "window_metrics": window_metrics, "cpu_seconds": time.process_time()-cpu_started,
            "slot_wait_seconds": admitted-started, "compute_seconds": time.perf_counter()-admitted}


def _initialize_structural_shard():
    # 子进程使用父 scope 的 CPU 进度；不继承父进程后台报告线程的锁。
    from snapshot.scheduler import _ACTIVE_WORKER_PROGRESS
    _ACTIVE_WORKER_PROGRESS.set(None)


def merge_shards(shards):
    from .formal_bbo_matching import BboMatchingResult
    from .formal_pair_reducers import PairReductionResult
    from .formal_pairing import PairCandidateBuildStats, reduce_local_best
    ordered = sorted(shards, key=lambda row: row["index"])
    if [row["index"] for row in ordered] != list(range(len(ordered))):
        raise ValueError("structural pair shard inventory is incomplete")
    inventories = [(set(row["local_best"]), set(row["bbo_results"])) for row in ordered]
    if any(item != inventories[0] for item in inventories):
        raise ValueError("structural pair shard reduction inventories differ")
    stats = {}
    for field in fields(PairCandidateBuildStats):
        values = [getattr(row["stats"], field.name) for row in ordered]
        # 输入轴在每片中完整保留；漏斗和输出计数覆盖互不相交的撤单锚。
        stats[field.name] = max(values) if field.name in {"order_count", "valid_cancel_count", "max_raw_pair_count", "max_output_batch_rows"} else sum(values)
    local = {}
    for signature in ordered[0]["local_best"]:
        current = None
        for row in ordered:
            current = reduce_local_best(current, row["local_best"][signature])
        local[signature] = current
    bbo = {}
    for identity in ordered[0]["bbo_results"]:
        parts = [row["bbo_results"][identity] for row in ordered]
        first = parts[0]
        if any(part.event_best is None or not part.matches.empty for part in parts):
            raise ValueError("structural pair shards require event-indexed zero-penalty supports")
        best = np.zeros_like(first.event_best)
        for part in parts:
            if part.event_best.shape != best.shape:
                raise ValueError("structural pair shard event axes differ")
            np.maximum(best, part.event_best, out=best)
        best.setflags(write=False)
        telemetry = dict(first.telemetry)
        if any(part.telemetry["observable_transition_candidates"] != first.telemetry["observable_transition_candidates"] for part in parts):
            raise ValueError("structural pair shard observable event axes differ")
        for name in ("positive_response_candidates", "penalty_rejected_candidates", "matching_graph_edges", "matched_edges", "response_seconds", "matching_seconds"):
            telemetry[name] = sum(part.telemetry[name] for part in parts)
        telemetry["action_diagnostics"] = {"scope": "per_shard", "shards": [part.telemetry["action_diagnostics"] for part in parts]}
        bbo[identity] = BboMatchingResult(first.matches, best[best > 0], telemetry, event_best=best)
    counts = ordered[0]["telemetry_counts"]
    if any(row["telemetry_counts"] != counts for row in ordered):
        raise ValueError("structural pair shard plans differ")
    details = [row.get("telemetry_details", {}) for row in ordered]
    complete = all(item.get("special_positive_gap_edges") is not None and
        item.get("special_gap_audited_rows") == row["stats"].candidate_row_count
        for row, item in zip(ordered, details))
    reduced = PairReductionResult(local, {}, {}, {}, {}, {}, counts,
        telemetry_details={"parallel_shards": len(ordered),
            "accepted_pair_rows": stats["candidate_row_count"],
            "special_gap_audited_rows": sum(item.get("special_gap_audited_rows", 0) for item in details),
            "special_positive_gap_edges": (sum(item["special_positive_gap_edges"] for item in details)
                if complete else None)}, bbo_results=bbo)
    return PairCandidateBuildStats(**stats), reduced


def produce_parallel_structural_pairs(*, lifecycle, prestate, context, plan, workers, cpu_slots=None,
                                      dual_sink=None, shard_mode="contiguous", **kwargs):
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor
    from .formal_pair_stream import PairStreamSummary, ReducedPairCandidateSource
    if workers < 2 or workers > 16 or "fork" not in mp.get_all_start_methods():
        raise ValueError("structural pair workers require Linux fork and a budget from two to sixteen")
    if not plan.bbo_support_only or plan.transform_specs or plan.group_specs or plan.burst_specs:
        raise ValueError("parallel structural pair plan must contain only exact local best and BBO supports")
    if dual_sink is not None and (shard_mode != "interleaved" or cpu_slots is not None
                                  or kwargs.get("pair_candidate_replay") is not None):
        raise ValueError("dual structural shards require interleaved input and an admitted worker budget")
    global _FORK_INPUT
    if _FORK_INPUT is not None:
        raise RuntimeError("structural pair fork input is already active")
    shared = {"lifecycle": lifecycle, "prestate": prestate, "context": context, "plan": plan,
        "shards": workers, "kwargs": kwargs, "cpu_slots": cpu_slots,
        "dual_sink": dual_sink, "shard_mode": shard_mode}
    prepared = kwargs.get("prepared_inputs")
    if prepared is not None and shard_mode == "contiguous" and kwargs.get("pair_candidate_replay") is None:
        from .formal_parallel_production_pairs import candidate_pair_workload, contiguous_workload_cuts
        weights = candidate_pair_workload(prepared, kwargs["max_wall_seconds"])
        cuts = contiguous_workload_cuts(weights, workers)
        ranges = [(start, stop) for start, stop in zip(cuts, cuts[1:]) if start < stop] or [(0, 0)]
        shared["cancel_ranges"] = ranges
        shared["shards"] = len(ranges)
    _freeze_input(shared)
    _FORK_INPUT = shared
    started = time.perf_counter()
    try:
        with suspended_structural_cpu_slot():
            child_count = shared["shards"] - int(dual_sink is not None)
            with ProcessPoolExecutor(max_workers=child_count, mp_context=mp.get_context("fork"),
                    initializer=_initialize_structural_shard) as pool:
                if dual_sink is None:
                    shards = list(pool.map(_run_shard, range(shared["shards"])))
                else:
                    pending = [pool.submit(_run_shard, index) for index in range(1, shared["shards"])]
                    shards = [_run_shard(0), *(future.result() for future in pending)]
    finally:
        _FORK_INPUT = None
    stats, result = merge_shards(shards)
    layout = {"parallel_shard_mode": shard_mode}
    if dual_sink is not None:
        result = dual_sink.accept_structural_shards(result, [row["window_metrics"] for row in shards])
        layout["parallel_child_cpu_seconds"] = sum(row["cpu_seconds"] for row in shards[1:])
    if "cancel_ranges" in shared:
        if sum(row["stats"].valid_cancel_count for row in shards) != len(prepared.cancels):
            raise ValueError("structural shards must cover the full cancel axis")
        stats = replace(stats, valid_cancel_count=len(prepared.cancels))
        layout.update(cancel_ranges=ranges, estimated_candidates=[int(weights[a:b].sum()) for a, b in ranges])
    phases = {name: sum(row["stream_telemetry"].get("phase_seconds", {}).get(name, 0.) for row in shards)
        for name in shards[0]["stream_telemetry"].get("phase_seconds", {})}
    return ReducedPairCandidateSource(PairStreamSummary(stats, np.empty(0, dtype=np.int64), None),
        "stream", result, {"phase_seconds": phases, "parallel_wall_seconds": time.perf_counter()-started,
            "parallel_workers": shared["shards"], **layout, "shards": [{key: row[key] for key in ("index", "pid", "slot_wait_seconds", "compute_seconds")} for row in shards]},
        date=context.date, code=context.code)
