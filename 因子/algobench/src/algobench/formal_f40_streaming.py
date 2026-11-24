"""分批统计和回放完整候选，直接建立精确匹配的 CSR 图。"""

import numpy as np
import pandas as pd
import json
import os
import time
import tempfile
import hashlib
import mmap
from pathlib import Path
from contextlib import contextmanager, nullcontext
from concurrent.futures import ThreadPoolExecutor
from scipy import sparse, optimize

from .formal_structural_calibration import njit
from .formal_sparse_assignment import rectangular_sparse_assignment

_CANDIDATE_REPLAY_MIN_ORDERS = 20_000
_OBSERVATION_MIN_EDGES = 1_000_000


_INT32_MAX = int(np.iinfo(np.int32).max)
_GROUPED_PARALLEL_FILL_MIN_EDGES = 64_000_000
_CERTIFIED_REVERSE_MIN_EDGES = 32_000_000


def _large_f40_graph_buffer(count, dtype):
    """Keep first-touch compaction out of the grouped writer's large buffers."""
    if not hasattr(mmap, "MADV_NOHUGEPAGE"):
        return np.empty(count, dtype=dtype)
    size = count * np.dtype(dtype).itemsize
    mapping = None
    try:
        mapping = mmap.mmap(-1, size, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
        mapping.madvise(mmap.MADV_NOHUGEPAGE)
    except OSError:
        if mapping is not None:
            mapping.close()
        return np.empty(count, dtype=dtype)
    return np.ndarray(count, dtype=dtype, buffer=mapping)


def _borrow_f40_workers(execution, label, memory_per_worker, *, prioritize=False):
    ledger = execution.matching_compute_ledger
    if ledger is None or ledger.workers <= 1:
        return None
    from snapshot.resource_ledger import scope_memory_headroom
    slots = min(7, ledger.workers - 1)

    def acquire(admission=None):
        return ledger.acquire(slots, memory_per_worker, label=label, allow_fewer=True,
            headroom_bytes=scope_memory_headroom(reserve_bytes=1024**3), admission_token=admission)

    lease = acquire()
    if lease is not None or not prioritize:
        return lease
    if scope_memory_headroom(reserve_bytes=1024**3) < memory_per_worker:
        return None
    # Leave current stock tasks running and let their released slots reach the large graph.
    with ledger.child_admission() as admission:
        if admission is None:
            return None
        deadline = time.monotonic() + .75
        while True:
            lease = acquire(admission)
            if (lease is not None and lease.slots >= min(3, slots)) or time.monotonic() >= deadline:
                return lease
            if lease is not None:
                lease.release()
            time.sleep(.025)


class _CompactF40Graph:
    """Use int64 row offsets and int32 stock-local columns for graphs above two billion edges."""

    def __init__(self, data, indices, indptr, shape):
        self.data, self.indices, self.indptr = data, indices, indptr
        self.shape = (int(shape[0]), int(shape[1]))
        self.nnz = len(data)
        self.has_canonical_format = False

    def _scipy_blocks(self):
        start = 0
        while start < self.shape[0]:
            offset = int(self.indptr[start])
            stop = int(np.searchsorted(self.indptr, offset + _INT32_MAX, side="right")) - 1
            if stop <= start:
                raise ValueError("F40 row exceeds the int32 column population")
            end = int(self.indptr[stop])
            local = (self.indptr[start:stop + 1] - offset).astype(np.int32)
            # A buffer restricted to this stripe lets SciPy retain short slices of a much larger allocation.
            columns = np.frombuffer(memoryview(self.indices)[offset:end], dtype=self.indices.dtype)
            weights = np.frombuffer(memoryview(self.data)[offset:end], dtype=self.data.dtype)
            part = sparse.csr_matrix((weights, columns, local), shape=(stop - start, self.shape[1]), copy=False)
            if len(columns) and not (np.shares_memory(columns, part.indices) and np.shares_memory(weights, part.data)):
                raise ValueError("F40 CSR block must borrow its edge arrays")
            yield start, stop, part
            start = stop

    def canonicalize(self):
        for _, _, block in self._scipy_blocks():
            block.sort_indices()
            if not block.has_canonical_format:
                raise ValueError("F40 streaming requires unique candidate pairs")
        self.has_canonical_format = True

    def row_slice(self, start, stop):
        begin, end = self.indptr[start], self.indptr[stop]
        part = _CompactF40Graph(self.data[begin:end], self.indices[begin:end],
                                self.indptr[start:stop + 1] - begin, (stop - start, self.shape[1]))
        part.has_canonical_format = self.has_canonical_format
        return part

    def weights_at(self, rows, columns):
        result = np.empty(len(rows), dtype=self.data.dtype)
        for start, stop, block in self._scipy_blocks():
            positions = np.flatnonzero((rows >= start) & (rows < stop))
            if len(positions):
                result[positions] = np.asarray(block[rows[positions] - start, columns[positions]]).reshape(-1)
        return result



def _bind_candidate_axes(builder, axes):
    from .formal_structural_calibration import build_f40_candidates
    if builder is build_f40_candidates:
        from functools import partial
        return partial(builder, candidate_axes=axes)
    return builder


def _node_axes(episode_axis, order_axis):
    return (pd.Index(episode_axis.episode_id), pd.Index(order_axis.order_id),
            episode_axis.end_seq.to_numpy(dtype=np.int64, copy=True),
            order_axis.submit_seq.to_numpy(dtype=np.float64).astype(np.int64))

class _CandidateReplay:
    """只暂存已过冻结门的候选，回读前核对完整文件身份。"""

    def __init__(self, builder, path):
        self.builder, self.path = builder, path
        self.generate = builder
        self.result = None
        self.digest = None
        self.bound_call = None
        self.node_axes = None

    def bind_node_axes(self, episode_axis, order_axis):
        if self.result is not None:
            raise ValueError("F40 replay node axes must be bound before candidate construction")
        self.node_axes = _node_axes(episode_axis, order_axis)
        self.generate = _bind_candidate_axes(self.builder, self.node_axes)
        if not self.node_axes[0].is_unique or not self.node_axes[1].is_unique:
            raise ValueError("F40 replay node axes must be unique")

    def _encode(self, batch):
        if self.node_axes is None or (self.generate is not self.builder and "_left" in batch):
            return batch
        left, right, end_seq, submit_seq = self.node_axes
        rows, columns = left.get_indexer(batch["episode_id"]), right.get_indexer(batch["replacement_order_id"])
        if (np.any(rows < 0) or np.any(columns < 0)
            or not np.array_equal(end_seq[rows], batch["episode_end_seq"])
            or not np.array_equal(submit_seq[columns], batch["replacement_submit_seq"])):
            raise ValueError("F40 replay candidates differ from the bound node axes")
        dtype = np.int32 if max(len(left), len(right)) <= np.iinfo(np.int32).max else np.int64
        return {"_left": rows.astype(dtype), "_right": columns.astype(dtype), "W": batch["W"]}

    def _decode(self, batch):
        if self.node_axes is None:
            return batch
        left, right, end_seq, submit_seq = self.node_axes
        rows, columns = batch["_left"], batch["_right"]
        return {"episode_id": left.to_numpy(dtype=np.int64)[rows], "episode_end_seq": end_seq[rows],
            "replacement_order_id": right.to_numpy(dtype=np.int64)[columns],
            "replacement_submit_seq": submit_seq[columns], "W": batch["W"]}

    def __call__(self, episodes, orders, parameters, **kwargs):
        import pyarrow as pa
        sink = kwargs.pop("candidate_sink", None)
        identity = (id(episodes), id(orders), parameters, kwargs)
        if self.result is None:
            self.bound_call = identity
            with self.path.open("wb") as handle:
                writer = None
                def collect(batch):
                    nonlocal writer
                    batch = self._encode(batch)
                    record = pa.record_batch(batch)
                    if writer is None:
                        writer = pa.ipc.new_stream(handle, record.schema)
                    writer.write_batch(record)
                    if sink is not None:
                        sink(batch)
                try:
                    self.result = self.generate(episodes, orders, parameters, candidate_sink=collect, **kwargs)
                finally:
                    if writer is not None:
                        writer.close()
            from .formal_f40_stages import file_sha256
            self.digest = file_sha256(self.path, release_cache=True)
            return self.result
        if identity != self.bound_call:
            raise ValueError("F40 candidate replay input identity changed")
        from .formal_f40_stages import _archive_reader
        frames = []
        count = 0
        with _archive_reader(self.path) as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != self.digest:
                raise ValueError("F40 candidate replay file hash mismatch")
            handle.seek(0)
            if self.result[0].attrs["streamed_candidate_count"]:
                for batch in pa.ipc.open_stream(handle):
                    batch.validate(full=True)
                    count += batch.num_rows
                    values = {name: batch.column(i).to_numpy(zero_copy_only=True)
                        for i, name in enumerate(batch.schema.names)}
                    if sink is None:
                        frames.append(pa.record_batch(self._decode(values)))
                    else:
                        sink(values)
        if count != self.result[0].attrs["streamed_candidate_count"]:
            raise ValueError("F40 candidate replay row count changed")
        if sink is None and frames:
            frame = pa.Table.from_batches(frames).to_pandas()
            frame.attrs.update(self.result[0].attrs)
            return frame, self.result[1]
        return self.result


class _CandidateMemoryReplay(_CandidateReplay):
    """在固定字节预算内复用只读候选，超出预算时按原规则重新生成。"""

    def __init__(self, builder, max_bytes):
        super().__init__(builder, None)
        self.max_bytes = int(max_bytes)
        self.retained_bytes = 0
        self.batches = []
        self.replayed_rows = 0
        self.available = self.max_bytes > 0

    def release_batches(self):
        """Keep the measured cache size while releasing its candidate arrays."""
        self.available = False
        self.batches.clear()

    def __call__(self, episodes, orders, parameters, **kwargs):
        sink = kwargs.pop("candidate_sink", None)
        identity = (id(episodes), id(orders), parameters, kwargs)
        if self.result is None:
            self.bound_call = identity

            def collect(batch):
                if self.available:
                    batch = self._encode(batch)
                    size = sum(value.nbytes for value in batch.values())
                    if self.retained_bytes + size <= self.max_bytes:
                        # bytes 持有独立且不可修改的快照，生成器和消费者均不能改写缓存。
                        batch = {name: np.frombuffer(value.tobytes(), dtype=value.dtype).reshape(value.shape)
                            for name, value in batch.items()}
                        self.batches.append(batch)
                        self.retained_bytes += size
                    else:
                        self.batches.clear()
                        self.retained_bytes = 0
                        self.available = False
                if sink is not None:
                    sink(batch)

            self.result = self.generate(episodes, orders, parameters, candidate_sink=collect, **kwargs)
            return self.result
        if identity != self.bound_call:
            raise ValueError("F40 candidate replay input identity changed")
        if not self.available:
            return self.generate(episodes, orders, parameters, candidate_sink=sink, **kwargs)
        count = sum(len(batch["W"]) for batch in self.batches)
        if count != self.result[0].attrs["streamed_candidate_count"]:
            raise ValueError("F40 candidate replay row count changed")
        self.replayed_rows += count
        if sink is not None:
            for batch in self.batches:
                sink(batch)
            return self.result
        if self.batches:
            import pyarrow as pa
            frame = pa.Table.from_batches([pa.record_batch(self._decode(batch)) for batch in self.batches]).to_pandas()
            frame.attrs.update(self.result[0].attrs)
            return frame, self.result[1]
        return self.result


def _observe(phase, **details):
    destination = os.environ.get("SIRUI_F40_TELEMETRY_DIR")
    if not destination:
        return
    import resource
    row = {"phase": phase, "time": time.time(), "pid": os.getpid(),
        "stock": os.environ.get("SIRUI_F40_CURRENT_STOCK"),
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)*1024, **details}
    with (Path(destination) / f"matching-{os.getpid()}.jsonl").open("a") as handle:
        handle.write(json.dumps(row, sort_keys=True)+"\n")


@contextmanager
def _memory_slot(edges, *, nodes=0, largest_row=0):
    from .formal_f40_execution import current_f40_execution, exclusive_file_lock, weighted_file_slots
    from .formal_calibration_assignment_native import current_calibration_assignment
    settings = current_f40_execution()
    path = settings.matching_lock
    if not path or edges < 5_000_000:
        yield 0.
        return
    started = time.perf_counter()
    if settings.matching_memory_bytes:
        quantum = 1024**3
        reserved = edges * 64
        if current_calibration_assignment() is not None and nodes:
            # Original CSR, worst-case int32 component reindexing, row-sort scratch and solver axes.
            width = 8 if max(edges,nodes) > np.iinfo(np.int32).max else 4
            reserved = edges * (8 + width + 4) + nodes * 256 + largest_row * 32
        required = (reserved + 256 * 1024**2 + quantum - 1) // quantum
        capacity = settings.matching_memory_bytes // quantum
        if required > capacity:
            _observe("graph_admission", retained_edges=edges, required_gib=required, capacity_gib=capacity)
        admission = weighted_file_slots(path, required=required, capacity=capacity)
    else:
        admission = exclusive_file_lock(path)
    with admission:
        yield time.perf_counter() - started


def _compile(function):
    return njit(cache=True)(function) if njit is not None else function


@_compile
def _count_edges(rows, columns, counts, right_degrees, parent, left_count):
    for i in range(len(rows)):
        row, column = rows[i], columns[i]
        counts[row] += 1
        right_degrees[column] += 1
        a, b = row, left_count + column
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        while parent[b] != b:
            parent[b] = parent[parent[b]]
            b = parent[b]
        if a != b:
            parent[max(a, b)] = min(a, b)


@_compile
def _top_two_edges(rows, columns, values, left_best, left_second, right_best, right_second):
    for i in range(len(rows)):
        row, column, value = rows[i], columns[i], values[i]
        if value > left_best[row]:
            left_second[row], left_best[row] = left_best[row], value
        elif value > left_second[row]:
            left_second[row] = value
        if value > right_best[column]:
            right_second[column], right_best[column] = right_best[column], value
        elif value > right_second[column]:
            right_second[column] = value


def candidate_margin_arrays(left_count, right_count):
    return tuple(np.full(count, -np.inf) for count in (left_count, left_count, right_count, right_count))


def candidate_margin_summary(arrays):
    from .formal_raw_consensus_audit import value_summary
    result = {}
    for axis, best, second in (("episode", *arrays[:2]), ("replacement_order", *arrays[2:])):
        complete = np.isfinite(second)
        result[axis] = dict(best=value_summary(best), second=value_summary(second),
            gap=value_summary(best[complete] - second[complete]),
            tied_best_nodes=int(np.count_nonzero(complete & (best == second))))
    return result


@_compile
def _roots(parent):
    for i in range(len(parent)):
        a = i
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        parent[i] = a
    return parent


@_compile
def _fill_edges(rows, columns, values, row_map, column_map, cursors, ends, indices, weights):
    for i in range(len(rows)):
        row = row_map[rows[i]]
        column = column_map[columns[i]]
        if row < 0 or column < 0:
            raise ValueError("F40 replay introduced a new node")
        position = cursors[row]
        if position >= ends[row]:
            raise ValueError("F40 replay exceeds counted row capacity")
        indices[position] = column
        weights[position] = values[i]
        cursors[row] += 1


@_compile
def _objective_data(indptr, indices, weights, right_count, penalty, outptr, outindex, outvalue, column_offset=0):
    dummy = np.nextafter(0., 1.)
    for row in range(len(indptr)-1):
        start = outptr[row]
        for position in range(indptr[row], indptr[row+1]):
            outindex[start] = indices[position] - column_offset
            outvalue[start] = weights[position] - penalty
            start += 1
        outindex[start] = right_count + row
        outvalue[start] = dummy


def _solve_component(graph, penalty, allow_dense, column_offset=0, column_count=None):
    started = time.perf_counter()
    left_count, right_count = graph.shape
    if column_count is not None:
        right_count = column_count
    if not allow_dense:
        from .formal_calibration_assignment_native import current_calibration_assignment
        native = current_calibration_assignment()
        if native is not None:
            from .formal_f40_execution import current_f40_execution
            execution = current_f40_execution()
            proof = {}
            if (execution.certified_reverse and graph.nnz >= _CERTIFIED_REVERSE_MIN_EDGES
                    and graph.indices.dtype == np.int32):
                proof_graph = graph
                if graph.indptr.dtype != np.int64:
                    # The proof interface needs wide row offsets and can borrow the edge arrays.
                    proof_graph = _CompactF40Graph(graph.data, graph.indices, graph.indptr.astype(np.int64), graph.shape)
                    proof_graph.has_canonical_format = graph.has_canonical_format
                lease = None
                if graph.nnz > 1_000_000_000 and native.certified_priced and left_count <= 187_500:
                    lease = _borrow_f40_workers(execution, 'f40-sparse-pricing', 192 * 1024**2)
                    if lease is not None and lease.slots < 3:
                        lease.release()
                        lease = None
                if lease is None:
                    matched, certified = native.solve_f40_certified_reverse(proof_graph, penalty, column_offset, right_count)
                    proof['certified_reverse'] = certified
                else:
                    with lease:
                        pricing_workers = 1 + lease.slots
                        matched, strategy = native.solve_f40_certified_priced(
                            proof_graph, penalty, column_offset, right_count, pricing_workers)
                    proof.update(certified_reverse=strategy == 'reverse', certified_priced=strategy == 'priced',
                        pricing_workers=pricing_workers)
            else:
                matched = native.solve_f40(graph, penalty, column_offset, right_count)
            if graph.nnz >= _OBSERVATION_MIN_EDGES:
                _observe("component_solver", edges=graph.nnz, left_nodes=left_count, right_nodes=right_count,
                         dense=False, objective_build_seconds=0., solver_seconds=time.perf_counter()-started,
                         objective_storage="borrowed_csr", **proof)
            return np.arange(left_count), matched
    if allow_dense:
        objective = np.full((left_count, right_count + left_count), -np.inf)
        for row in range(left_count):
            start, stop = graph.indptr[row:row+2]
            objective[row, graph.indices[start:stop] - column_offset] = graph.data[start:stop] - penalty
        objective[np.arange(left_count), right_count + np.arange(left_count)] = 0.
        solver = optimize.linear_sum_assignment
    else:
        size = graph.nnz + left_count
        dtype = np.int32 if max(size, left_count + right_count) <= np.iinfo(np.int32).max else np.int64
        indptr = graph.indptr.astype(dtype) + np.arange(left_count+1, dtype=dtype)
        indices = np.empty(size, dtype=dtype)
        values = np.empty(size, dtype=np.float64)
        _objective_data(graph.indptr, graph.indices, graph.data, right_count, penalty, indptr, indices, values, column_offset)
        objective = sparse.csr_matrix((values, indices, indptr), shape=(left_count, left_count+right_count), copy=False)
        solver = rectangular_sparse_assignment
    solver_started = time.perf_counter()
    result = solver(objective, maximize=True)
    if graph.nnz >= _OBSERVATION_MIN_EDGES:
        _observe("component_solver", edges=graph.nnz, left_nodes=left_count, right_nodes=right_count,
            dense=allow_dense, objective_build_seconds=solver_started-started,
            solver_seconds=time.perf_counter()-solver_started)
    return result


def match_streamed_f40(episodes, orders, parameters, *, raw_units_per_tick, builder):
    from .formal_f40_execution import current_f40_execution
    execution = current_f40_execution()
    spool = execution.candidate_spool_root
    if spool and len(orders) >= _CANDIDATE_REPLAY_MIN_ORDERS:
        root = Path(spool)
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="f40-candidates-", dir=root) as local:
            return _match_streamed_f40(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick,
                builder=_CandidateReplay(builder, Path(local)/"candidates.arrow"))
    replay = (_CandidateMemoryReplay(builder, execution.candidate_memory_bytes)
        if execution.candidate_memory_bytes > 0 else builder)
    result = _match_streamed_f40(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick, builder=replay)
    if (isinstance(replay,_CandidateMemoryReplay) and execution.candidate_memory_reservation_bytes
            and execution.matching_cache_telemetry is not None):
        execution.matching_cache_telemetry.setdefault('candidate_memory_replays', []).append(
            dict(retained_bytes=replay.retained_bytes, replayed_rows=replay.replayed_rows))
    return result


def _match_streamed_f40(episodes, orders, parameters, *, raw_units_per_tick, builder):
    """节点轴和 CSR 列序与完整图一致；候选权重保留原始 float64。"""
    from . import formal_structural_calibration as structural
    started = time.perf_counter()

    episode_keys = ["end_ts", "end_seq", "order_id", "episode_id"]
    order_keys = ["submit_ts", "submit_seq", "order_id"]
    episode_axis = pd.DataFrame(episodes, copy=False).loc[:, episode_keys].sort_values(episode_keys, kind="stable")
    order_axis = pd.DataFrame(orders, copy=False).loc[:, order_keys].sort_values(order_keys, kind="stable")
    left_ids = pd.Index(episode_axis.episode_id)
    right_ids = pd.Index(order_axis.order_id)
    source_builder = builder.builder if isinstance(builder, _CandidateReplay) else builder
    if isinstance(builder, _CandidateReplay):
        builder.bind_node_axes(episode_axis, order_axis)
    else:
        builder = _bind_candidate_axes(builder, _node_axes(episode_axis, order_axis))
    left_count, right_count = len(left_ids), len(right_ids)
    counts = np.zeros(left_count, dtype=np.int64)
    right_degrees = np.zeros(right_count, dtype=np.int64)
    margins = candidate_margin_arrays(left_count, right_count)
    parent = np.arange(left_count+right_count, dtype=np.int64)

    def endpoints(batch):
        if "_left" in batch and "_right" in batch:
            return batch["_left"], batch["_right"]
        rows = left_ids.get_indexer(batch["episode_id"])
        columns = right_ids.get_indexer(batch["replacement_order_id"])
        if (rows < 0).any() or (columns < 0).any():
            raise ValueError("F40 candidate references an absent node")
        return rows, columns

    from .formal_calibration_assignment_native import current_calibration_assignment
    native = current_calibration_assignment()

    def count(batch):
        rows, columns = endpoints(batch)
        if native is not None:
            native.observe_edges(rows, columns, batch["W"], counts, right_degrees, parent, margins)
        else:
            _count_edges(rows, columns, counts, right_degrees, parent, left_count)
            _top_two_edges(rows, columns, batch["W"], *margins)

    from .formal_f40_execution import current_f40_execution
    execution = current_f40_execution()
    grouped = False
    observation_workers = 1
    if (execution.grouped_observation and source_builder is structural.build_f40_candidates
            and left_count >= 8192 and right_count >= 32768):
        direct_builder = builder.generate if isinstance(builder, _CandidateReplay) else builder
        lease = (_borrow_f40_workers(execution, 'f40-grouped-observation',
                                     max(64 * 1024**2, 192 * (left_count + right_count)),
                                     prioritize=left_count >= 32_768)
                 if native is not None and left_count >= 16_384 and right_count >= 65_536 else None)
        with lease if lease is not None else nullcontext():
            observation_workers = 1 + lease.slots if lease is not None else 1
            empty, _ = direct_builder(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick,
                minimum_weight=parameters.lambda40,
                group_observation=(counts, right_degrees, parent, observation_workers))
        if empty is not None:
            active_nodes = int(max(np.count_nonzero(counts), np.count_nonzero(right_degrees)))
            grouped = active_nodes > structural._DENSE_MATCHING_MAX_NODES
            if grouped:
                builder = direct_builder
            else:
                counts.fill(0)
                right_degrees.fill(0)
                parent[:] = np.arange(len(parent), dtype=parent.dtype)
    if not grouped:
        empty, _ = builder(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick,
            minimum_weight=parameters.lambda40, candidate_sink=count)
    telemetry = {"candidates": empty.attrs["full_candidate_count"],
        "retained_candidates": empty.attrs["streamed_candidate_count"]}
    from .formal_f40_stages import candidate_degree_summary
    telemetry["positive_candidate_degrees"] = candidate_degree_summary(counts, right_degrees)
    if not grouped:
        telemetry["positive_candidate_margins"] = candidate_margin_summary(margins)
    edge_count = int(counts.sum())
    if edge_count != telemetry["retained_candidates"]:
        raise ValueError("F40 streaming count mismatch")
    observed = edge_count >= _OBSERVATION_MIN_EDGES
    counted_at = time.perf_counter()
    if observed:
        _observe("counted", edges=edge_count, left_nodes=left_count, right_nodes=right_count,
            count_seconds=counted_at-started, observation_workers=observation_workers if grouped else 1)
    if not edge_count:
        empty.attrs.clear()
        return empty, telemetry
    if max(np.count_nonzero(counts), np.count_nonzero(right_degrees)) <= structural._DENSE_MATCHING_MAX_NODES:
        from .formal_f40_stages import match_f40_candidates
        candidates, _ = builder(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick,
            minimum_weight=parameters.lambda40)
        return match_f40_candidates(candidates, episodes, orders, penalty=parameters.lambda40), telemetry
    with _memory_slot(edge_count, nodes=left_count+right_count, largest_row=int(counts.max())) as lock_wait_seconds:
        graph_started = time.perf_counter()
        if observed:
            _observe("lock_acquired", edges=edge_count, lock_wait_seconds=lock_wait_seconds)
        active_left, active_right = np.flatnonzero(counts), np.flatnonzero(right_degrees)
        parent = _roots(parent)
        active_left = active_left[np.argsort(parent[active_left], kind="stable")]
        active_right = active_right[np.argsort(parent[left_count+active_right], kind="stable")]
        left_components = parent[active_left]
        right_components = parent[left_count+active_right]
        left_map = np.full(left_count, -1, dtype=np.int64)
        right_map = np.full(right_count, -1, dtype=np.int64)
        left_map[active_left] = np.arange(len(active_left))
        right_map[active_right] = np.arange(len(active_right))
        compact = (native is not None and native.shared_f40 and edge_count > _INT32_MAX
                   and max(len(active_left), len(active_right)) <= _INT32_MAX)
        dtype = np.int32 if max(edge_count, left_count + right_count) <= _INT32_MAX else np.int64
        indptr = np.empty(len(active_left)+1, dtype=dtype)
        indptr[0] = 0
        np.cumsum(counts[active_left], out=indptr[1:])
        allocate = (_large_f40_graph_buffer if grouped and edge_count >= _GROUPED_PARALLEL_FILL_MIN_EDGES
                    else np.empty)
        indices = allocate(edge_count, dtype=np.int32 if compact else dtype)
        weights = allocate(edge_count, dtype=np.float64)
        private_small_pages = isinstance(indices.base, mmap.mmap) and isinstance(weights.base, mmap.mmap)
        fill_workers = 1
        if grouped:
            lease = (_borrow_f40_workers(execution, 'f40-grouped-csr-fill', 64 * 1024**2,
                                         prioritize=edge_count >= 100_000_000)
                     if private_small_pages else None)
            with lease if lease is not None else nullcontext():
                if lease is not None:
                    fill_workers += lease.slots
                replay, _ = builder(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick,
                    minimum_weight=parameters.lambda40,
                    group_fill=(left_map, right_map, indptr, indices, weights, margins, fill_workers))
            telemetry["positive_candidate_margins"] = candidate_margin_summary(margins)
        else:
            cursors = indptr[:-1].copy()
            scatter = native.fill_edges if native is not None else _fill_edges

            def fill(batch):
                rows, columns = endpoints(batch)
                scatter(rows, columns, batch["W"], left_map, right_map, cursors, indptr[1:], indices, weights)

            replay, _ = builder(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick,
                minimum_weight=parameters.lambda40, candidate_sink=fill)
            if not np.array_equal(cursors, indptr[1:]):
                raise ValueError("F40 candidate replay differs from counted row sizes")
        if (replay is None or replay.attrs["streamed_candidate_count"] != edge_count
                or replay.attrs["full_candidate_count"] != telemetry["candidates"]):
            raise ValueError("F40 candidate replay differs from counting pass")
        if isinstance(builder, _CandidateMemoryReplay):
            builder.release_batches()
        filled_at = time.perf_counter()
        shape = (len(active_left), len(active_right))
        graph = (_CompactF40Graph(weights, indices, indptr, shape) if compact
                 else sparse.csr_matrix((weights, indices, indptr), shape=shape, copy=False))
        if grouped:
            graph.has_canonical_format = True
        elif compact:
            graph.canonicalize()
        else:
            graph.sort_indices()
            if not graph.has_canonical_format:
                raise ValueError("F40 streaming requires unique candidate pairs")
        csr_ready_at = time.perf_counter()
        if observed:
            _observe("csr_ready", edges=edge_count, csr_bytes=graph.data.nbytes+graph.indices.nbytes+graph.indptr.nbytes,
                graph_build_seconds=csr_ready_at-graph_started, fill_seconds=filled_at-graph_started,
                canonicalization_seconds=csr_ready_at-filled_at, grouped_fill=grouped,
                private_small_pages=private_small_pages, fill_workers=fill_workers)
        selected_rows, selected_columns, selected_weights = [], [], []
        components, row_starts, row_counts = np.unique(left_components, return_index=True, return_counts=True)
        right_labels, column_starts, column_counts = np.unique(right_components, return_index=True, return_counts=True)
        if not np.array_equal(components, right_labels):
            raise ValueError("F40 component endpoints are incomplete")
        component_edges = graph.indptr[row_starts + row_counts] - graph.indptr[row_starts]
        if observed:
            largest = int(np.argmax(component_edges))
            _observe("components_ready", edges=edge_count, components=len(components),
                component_edges=component_edges.tolist(), largest_component=int(components[largest]),
                largest_component_edges=int(component_edges[largest]),
                largest_component_left_nodes=int(row_counts[largest]),
                largest_component_right_nodes=int(column_counts[largest]))
        def solve_component(bounds):
            component_started = time.perf_counter()
            row_start, row_count, column_start, column_count = bounds
            rows = np.arange(row_start, row_start + row_count)
            columns = np.arange(column_start, column_start + column_count)
            if len(components) == 1:
                part = graph
            elif compact:
                part = graph.row_slice(row_start, row_start + row_count)
            else:
                # 连续边段共用原列编码；构造求解目标时再平移，避免复制大分量索引。
                start, stop = graph.indptr[rows[0]], graph.indptr[rows[-1]+1]
                part = sparse.csr_matrix((graph.data[start:stop], graph.indices[start:stop],
                    graph.indptr[rows[0]:rows[-1]+2]-start), shape=(len(rows), graph.shape[1]), copy=False)
            threshold = structural._DENSE_MATCHING_MAX_NODES if len(components) == 1 else structural._DENSE_COMPONENT_MATCHING_MAX_NODES
            component_ready_at = time.perf_counter()
            matched_rows, matched_columns = _solve_component(part, parameters.lambda40,
                max(len(rows), len(columns)) <= threshold, int(column_start), int(column_count))
            if observed:
                _observe("component_complete", edges=part.nnz, left_nodes=len(rows), right_nodes=len(columns),
                    component=int(left_components[row_start]), component_build_seconds=component_ready_at-component_started,
                    objective_and_solve_seconds=time.perf_counter()-component_ready_at)
            actual = matched_columns < len(columns)
            matched_rows, matched_columns = matched_rows[actual], matched_columns[actual]
            global_columns = matched_columns + column_start
            matched_weights = (part.weights_at(matched_rows, global_columns) if compact
                               else np.asarray(part[matched_rows, global_columns]).reshape(-1))
            return active_left[rows[matched_rows]], active_right[columns[matched_columns]], matched_weights

        from .formal_f40_execution import current_f40_execution
        component_workers = min(current_f40_execution().matching_component_workers, len(components))
        bounds = zip(row_starts, row_counts, column_starts, column_counts, strict=True)
        # 分量没有共用节点；map 保留原分量次序，求解器内的节点次序也保持不变。
        with ThreadPoolExecutor(max_workers=component_workers) as executor:
            if component_workers > 1:
                from .formal_pair_native import submit_pair_task
                futures = [submit_pair_task(executor, solve_component, bound) for bound in bounds]
                results = (future.result() for future in futures)
            else:
                results = map(solve_component, bounds)
            for part_rows, part_columns, part_weights in results:
                selected_rows.append(part_rows)
                selected_columns.append(part_columns)
                selected_weights.append(part_weights)
        rows, columns = np.concatenate(selected_rows), np.concatenate(selected_columns)
        if observed:
            _observe("solved", edges=edge_count, components=len(components), matches=len(rows),
                component_setup_and_solve_wall_seconds=time.perf_counter()-csr_ready_at)
        result = pd.DataFrame({"episode_id": left_ids.to_numpy(dtype=np.int64)[rows],
            "replacement_order_id": right_ids.to_numpy(dtype=np.int64)[columns],
            "episode_end_seq": episode_axis.end_seq.to_numpy(dtype=np.int64)[rows],
            "replacement_submit_seq": order_axis.submit_seq.to_numpy(dtype=np.int64)[columns],
            "W": np.concatenate(selected_weights)})
        del graph, weights, indices
        return result.sort_values(["episode_end_seq", "replacement_submit_seq", "replacement_order_id"], kind="stable").reset_index(drop=True), telemetry
