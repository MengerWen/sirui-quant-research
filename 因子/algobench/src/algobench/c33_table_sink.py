"""Append derived tables with bounded readback and canonical value receipts."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from .c33_stream_metrics import stamp, record_since
from .prescreen_runtime import sha256, publish_file


def _canonical_values(array):
    if pa.types.is_dictionary(array.type):
        array = pc.dictionary_decode(array)
    valid = pc.is_valid(array)
    if pa.types.is_list(array.type) or pa.types.is_large_list(array.type):
        offsets = array.offsets.to_numpy()
        start, end = int(offsets[0]), int(offsets[-1])
        values = _canonical_values(array.values.slice(start, end - start))
        normalized = pa.ListArray.from_arrays(pa.array(offsets - start, type=pa.int32()), values,
                                              mask=pc.invert(valid))
        filled = pc.fill_null(normalized, pa.scalar([], type=normalized.type))
    elif pa.types.is_string(array.type) or pa.types.is_large_string(array.type):
        filled = pc.fill_null(pc.cast(array, pa.string()), '')
    elif pa.types.is_boolean(array.type):
        filled = pc.fill_null(array, False)
    elif pa.types.is_null(array.type):
        filled = pc.fill_null(pc.cast(array, pa.string()), '')
    else:
        filled = pc.fill_null(array, pa.scalar(0, type=array.type))
    return pa.StructArray.from_arrays([valid, filled], names=['valid', 'value'])


def value_digest(table):
    arrays = [_canonical_values(chunks.combine_chunks()) for chunks in table.columns]
    batch = pa.RecordBatch.from_arrays(arrays, names=table.column_names)
    return hashlib.sha256(batch.serialize()).hexdigest()


def frame_from_columns(columns, size, *, categorical=False):
    if categorical:
        columns = {name: pd.Categorical.from_codes(np.zeros(size, dtype=np.int8), [value])
                   if isinstance(value, str) else value for name, value in columns.items()}
    return pd.DataFrame(columns)


def table_from_columns(columns, size):
    """将原生结果列直接交给 Arrow，常量字符串保持字典编码。"""
    arrays = {}
    for name, value in columns.items():
        if isinstance(value, str):
            arrays[name] = pa.DictionaryArray.from_arrays(pa.array(np.zeros(size, dtype=np.int8)), pa.array([value]))
        elif np.isscalar(value):
            arrays[name] = pa.array(np.full(size, value), from_pandas=True)
        else:
            arrays[name] = pa.array(value, from_pandas=True)
    return pa.table(arrays)


def pack_recurrence_gaps(rows, identifiers, *, time_unit_ns=1):
    """Store each relation identifier once with its exact interval histogram."""
    if not len(rows):
        table = table_from_columns(identifiers(rows), 0)
        empty = pa.array([], type=pa.list_(pa.int64()))
        return table.append_column('gap_ns', empty).append_column('gap_count', empty)
    order = np.lexsort(tuple(rows[:, column] for column in range(4, -1, -1)))
    ordered = rows[order]
    offsets = np.r_[0, np.flatnonzero(np.any(ordered[1:, :5] != ordered[:-1, :5], axis=1)) + 1, len(rows)]
    table = table_from_columns(identifiers(ordered[offsets[:-1]]), len(offsets) - 1)
    array_offsets = pa.array(offsets, type=pa.int32())
    return table.append_column('gap_ns', pa.ListArray.from_arrays(array_offsets, pa.array(ordered[:, 5] * time_unit_ns)))        .append_column('gap_count', pa.ListArray.from_arrays(array_offsets, pa.array(ordered[:, 6])))


def pack_indexed_recurrence_gaps(keys, entries, identifiers, *, time_unit_ns=1):
    from .c33_recurrence import group_gap_entries
    rows, offsets, gaps, counts = group_gap_entries(len(keys), entries)
    table = table_from_columns(identifiers(keys[rows]), len(rows))
    offsets = pa.array(offsets, type=pa.int32())
    return table.append_column('gap_ns', pa.ListArray.from_arrays(offsets, pa.array(gaps * time_unit_ns))) \
        .append_column('gap_count', pa.ListArray.from_arrays(offsets, pa.array(counts)))


from concurrent.futures import Future, ThreadPoolExecutor
from threading import Condition, Lock, RLock, get_ident
from time import monotonic

T_MEASURES = ('relation_count', 'pair_count', 'amount_limit_profiled_relations', 'amount_limit_changed_relations',
              'amount_mid_profiled_relations', 'amount_mid_changed_relations')


class _PartPublisher:
    """按压缩字节限制在途文件；存储错误必须传回业务线程。"""
    def __init__(self, workers, max_pending_bytes, *, root=None, spool_root=None):
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='c33-publish')
        self.condition = Condition()
        self.limit = max(1, int(max_pending_bytes))
        self.pending_bytes = self.peak_bytes = 0
        self.error = None
        self.directories = {}
        self.completed = dict(calls=0, wall_seconds=0., thread_cpu_seconds=0., rows=0, bytes=0)
        self.root = Path(root).resolve() if root is not None else None
        self.spool_root = Path(spool_root).resolve() if spool_root is not None else None
        if self.spool_root is not None:
            if self.root is None or self.root == self.spool_root or self.root in self.spool_root.parents or self.spool_root in self.root.parents:
                raise ValueError('publication and spool roots must be disjoint')
            self.spool_root.mkdir(parents=True, exist_ok=True)

    def _prepare_directory(self, path):
        with self.condition:
            owner = path not in self.directories
            ready = self.directories.setdefault(path, Future())
        if owner:
            try:
                path.mkdir(parents=True, exist_ok=True)
                ready.set_result(None)
            except BaseException as error:
                ready.set_exception(error)
                raise
        else:
            ready.result()

    def submit(self, path, payload):
        size = len(payload)
        if self.spool_root is not None and size > self.limit:
            raise ValueError('compressed part exceeds local spool byte budget')
        with self.condition:
            # 超过预算的单个完整分片独占队列，不与其他分片叠加。
            self.condition.wait_for(lambda: self.error is not None or self.pending_bytes == 0
                or self.pending_bytes + size <= self.limit)
            if self.error is not None:
                raise self.error
            self.pending_bytes += size
            self.peak_bytes = max(self.peak_bytes, self.pending_bytes)
        def publish():
            started = stamp()
            try:
                self._prepare_directory(path.parent)
                if self.spool_root is None:
                    path.write_bytes(memoryview(payload))
                else:
                    local = self.spool_root / path.resolve().relative_to(self.root)
                    local.parent.mkdir(parents=True, exist_ok=True)
                    local.write_bytes(memoryview(payload))
                    publish_file(local, path, expected_sha256=hashlib.sha256(payload).hexdigest(),
                        remove_source=True, prepare_parent=False)
                finished = stamp()
                with self.condition:
                    self.completed['calls'] += 1
                    self.completed['wall_seconds'] += finished[0] - started[0]
                    self.completed['thread_cpu_seconds'] += finished[1] - started[1]
                    self.completed['bytes'] += size
                return finished[0] - started[0], finished[1] - started[1]
            except BaseException as error:
                with self.condition:
                    self.error = error
                raise
            finally:
                with self.condition:
                    self.pending_bytes -= size
                    self.condition.notify_all()
        try:
            return self.pool.submit(publish)
        except BaseException:
            with self.condition:
                self.pending_bytes -= size
                self.condition.notify_all()
            raise

    def close(self):
        self.pool.shutdown(wait=True)

    def snapshot(self):
        with self.condition:
            return dict(self.completed, pending_bytes=self.pending_bytes, peak_pending_bytes=self.peak_bytes)

class _C33Shard:
    def __init__(self, root, shard_id, *, row_group_size=131072, part_bytes=64 * 1024**2, publisher=None):
        self.root, self.row_group_size = Path(root), row_group_size
        self.shard_id = shard_id
        self.part_bytes = part_bytes
        self.schemas, self.receipts, self.files = {}, defaultdict(list), defaultdict(list)
        self.buffers, self.writers, self.part_receipts, self.directories = {}, {}, defaultdict(list), {}
        self.empty_frames = {}
        self.lock, self.closed = RLock(), set()
        self.pending_tables = defaultdict(list)
        self.pending_rows, self.pending_bytes = defaultdict(int), defaultdict(int)
        self.rows = defaultdict(int)
        self.display_parts = defaultdict(list)
        self.timings = {}
        self.file_hashes = {}
        self.publisher, self.publications = publisher, defaultdict(list)

    def record_timing(self, name, wall, cpu, rows=0):
        calls, prior_wall, prior_cpu, prior_rows = self.timings.get(name, (0, 0., 0., 0))
        self.timings[name] = calls + 1, prior_wall + wall, prior_cpu + cpu, prior_rows + rows

    def _path(self, name, part):
        if name not in self.directories:
            self.directories[name] = self.root / f'{name}.parquet'
            if self.publisher is None:
                self.directories[name].mkdir(parents=True, exist_ok=True)
        directory = self.directories[name]
        return directory / f'part-{self.shard_id:05d}-{part:06d}.parquet'

    def __call__(self, name, frame):
        with self.lock:
            self._append(name, frame)

    def _append(self, name, frame):
        if name in self.closed:
            raise ValueError(f'cannot append to finalized table: {name}')
        if name == 'pair_recurrence' and isinstance(frame, pd.DataFrame):
            frame = frame.copy(deep=False)
            for column in ('min_occurrence_qty_ratio', 'max_occurrence_qty_ratio', 'min_occurrence_scale', 'max_occurrence_scale'):
                if column not in frame:
                    frame[column] = np.nan
        if len(frame) == 0:
            if name not in self.empty_frames or isinstance(frame, pa.Table):
                self.empty_frames[name] = frame
            return
        started = stamp()
        table = frame if isinstance(frame, pa.Table) else pa.Table.from_pandas(frame, preserve_index=False)
        record_since(self, 'sink.arrow_encoding', started, len(table))
        if name not in self.schemas:
            self.schemas[name] = table.schema
        elif table.schema != self.schemas[name]:
            table = table.cast(self.schemas[name])
        self.pending_tables[name].append(table)
        self.pending_rows[name] += len(table)
        self.pending_bytes[name] += table.nbytes
        if self.pending_rows[name] >= self.row_group_size or self.pending_bytes[name] >= 32 * 1024 * 1024:
            self._flush(name)
        self.rows[name] += len(frame)
        started = stamp()
        self._display(name, table if name == 'pair_recurrence' else frame)
        self.compact_displays()
        record_since(self, 'sink.display_reduction', started, len(frame))

    def _flush(self, name):
        if not self.pending_tables[name]:
            return
        table = pa.concat_tables(self.pending_tables[name])
        if name not in self.writers:
            self.buffers[name] = pa.BufferOutputStream()
            self.writers[name] = pq.ParquetWriter(self.buffers[name], self.schemas[name], compression='zstd', compression_level=1, use_dictionary=True)
        output, writer, receipts = self.buffers[name], self.writers[name], self.part_receipts[name]
        for start in range(0, len(table), self.row_group_size):
            batch = table.slice(start, self.row_group_size)
            started = stamp()
            receipts.append({'rows': len(batch), 'value_sha256': value_digest(batch)})
            record_since(self, 'sink.canonical_hash', started, len(batch))
            started = stamp()
            writer.write_table(batch, row_group_size=self.row_group_size)
            record_since(self, 'sink.parquet_compression', started, len(batch))
        self.pending_tables[name].clear()
        self.pending_rows[name] = self.pending_bytes[name] = 0
        if output.tell() >= self.part_bytes:
            self._commit_part(name)

    def _commit_part(self, name):
        if name not in self.writers:
            return
        self.writers.pop(name).close()
        started = stamp()
        payload = self.buffers.pop(name).getvalue()
        receipts = self.part_receipts.pop(name)
        source = pq.ParquetFile(pa.BufferReader(payload))
        if source.num_row_groups != len(receipts):
            raise ValueError(f'row-group count mismatch: {name}')
        for group, receipt in enumerate(receipts):
            table = source.read_row_group(group, use_threads=False)
            if len(table) != receipt['rows'] or value_digest(table) != receipt['value_sha256']:
                raise ValueError(f'canonical value readback mismatch: {name}/{group}')
        digest = hashlib.sha256(payload).hexdigest()
        record_since(self, 'sink.parquet_value_readback', started)
        started = stamp()
        path = self._path(name, len(self.files[name]))
        if self.publisher is None:
            path.write_bytes(memoryview(payload))
            record_since(self, 'sink.durable_write', started)
        else:
            self.publications[name].append(self.publisher.submit(path, payload))
            record_since(self, 'sink.publication_backpressure', started)
        self.file_hashes[path] = digest
        receipts = [dict(row, part=path.name) for row in receipts]
        self.receipts[name].extend(receipts)
        self.files[name].append((path, receipts))

    def flush_table(self, name):
        with self.lock:
            if name in self.schemas:
                self._flush(name)
                self._commit_part(name)
                for future in self.publications.pop(name, []):
                    future.result()

    def finish_table(self, name):
        with self.lock:
            if name in self.schemas:
                self.flush_table(name)
                self.closed.add(name)

    def _display(self, name, frame):
        if name == 'pair_recurrence':
            keys = ['mechanism', 'scale_definition', 'scale_tolerance_bps', 'time_tolerance_ms', 'side_relation', 'occurrence_count']
            frame = frame if isinstance(frame, pa.Table) else pa.Table.from_pandas(frame, preserve_index=False)
            columns = {key: pc.dictionary_decode(frame[key]) if pa.types.is_dictionary(frame[key].type)
                       else frame[key] for key in keys}
            columns['pair_count'] = frame['pair_count']
            for coordinate in ('amount_limit', 'amount_mid'):
                count = f'valid_anchor_{coordinate}_count'
                profiled = pc.fill_null(pc.greater_equal(frame[count], 2), False) if count in frame.column_names else pa.array(np.zeros(len(frame), dtype=bool))
                changed = pc.fill_null(pc.not_equal(frame[f'min_anchor_{coordinate}_ratio'],
                    frame[f'max_anchor_{coordinate}_ratio']), True) if count in frame.column_names else profiled
                columns[f'{coordinate}_profiled_relations'] = pc.cast(profiled, pa.int64())
                columns[f'{coordinate}_changed_relations'] = pc.cast(pc.and_(profiled, changed), pa.int64())
            reduced = pa.table(columns).group_by(keys, use_threads=False).aggregate([
                ('pair_count', 'count', pc.CountOptions(mode='all')), ('pair_count', 'sum'),
                *[(column, 'sum') for column in T_MEASURES[2:]]])
            self.display_parts['T'].append(reduced.rename_columns(keys + list(T_MEASURES)).to_pandas())
        elif name == 'repeated_scale_ratios':
            keys = ['time_tolerance_ms', 'grid_offset_ms', 'scale_definition']
            self.display_parts['W'].append(frame.groupby(keys, as_index=False, observed=True).agg(
                observations=('observation_count', 'sum'), validated_observations=('prior_count', 'sum'),
                relation_change_sum=('relative_change_from_prior', 'sum'), relation_change_count=('relative_change_from_prior', 'count')))
        elif name in ('qty_pairs_exact', 'liquidity_response', 'scale_pair_distances', 'state_stratification', 'recurrence_state_changes'):
            module = dict(qty_pairs_exact='Q', liquidity_response='L', scale_pair_distances='A', state_stratification='R', recurrence_state_changes='R')[name]
            self.display_parts[module].append(frame.copy(deep=False))

    def compact_displays(self):
        for module in ('T', 'W'):
            parts = self.display_parts[module]
            if len(parts) > 32:
                frame = pd.concat(parts, ignore_index=True)
                measures = T_MEASURES if module == 'T' else (
                    'observations', 'validated_observations', 'relation_change_sum', 'relation_change_count')
                keys = [name for name in frame if name not in measures]
                self.display_parts[module] = [frame.groupby(keys, as_index=False, observed=True).sum(numeric_only=True)]

    def close_and_verify(self, empty_names=()):
        for name, frame in self.empty_frames.items():
            if name in empty_names and name not in self.schemas:
                table = frame if isinstance(frame, pa.Table) else pa.Table.from_pandas(frame, preserve_index=False)
                self.schemas[name] = table.schema
                path = self._path(name, 0)
                if self.publisher is not None:
                    self.publisher._prepare_directory(path.parent)
                output = pa.BufferOutputStream()
                with pq.ParquetWriter(output, table.schema):
                    pass
                payload = output.getvalue()
                if self.publisher is None:
                    path.write_bytes(memoryview(payload))
                else:
                    self.publications[name].append(self.publisher.submit(path, payload))
                self.file_hashes[path] = hashlib.sha256(payload).hexdigest()
                self.files[name].append((path, []))
                self.receipts[name] = []
                self._display(name, frame)
        for name in self.schemas:
            self.finish_table(name)
        for name, files in self.files.items():
            for path, receipts in files:
                started = stamp()
                if sha256(path) != self.file_hashes[path]:
                    raise ValueError(f'physical file readback mismatch: {name}/{path.name}')
                record_since(self, 'sink.physical_file_readback', started)
        return {name: {'rows': self.rows[name], 'row_groups': self.receipts[name],
            'schema': str(schema)} for name, schema in self.schemas.items()}

    def display_tables(self):
        result = {}
        for module, parts in self.display_parts.items():
            if not parts:
                continue
            frame = pd.concat(parts, ignore_index=True)
            if module == 'T':
                keys = [name for name in frame if name not in T_MEASURES]
                frame = frame.groupby(keys, as_index=False, observed=True).sum(numeric_only=True)
            elif module == 'W':
                keys = ['time_tolerance_ms', 'grid_offset_ms', 'scale_definition']
                frame = frame.groupby(keys, as_index=False, observed=True).sum(numeric_only=True)
                frame['mean_relation_change'] = frame.relation_change_sum / frame.relation_change_count.replace(0, np.nan)
                frame = frame.drop(columns=['relation_change_sum', 'relation_change_count'])
            result[module] = frame
        return result


class C33TableSink:
    """Give each native producer its own bounded writer and verify every shard."""

    def __init__(self, root, *, row_group_size=131072, on_progress=None, workers=16, part_bytes=64 * 1024**2,
                 publication_workers=0, max_pending_bytes=512 * 1024**2, spool_root=None):
        if spool_root is not None and not publication_workers:
            raise ValueError('local spool requires publication workers')
        self.root, self.row_group_size = Path(root), row_group_size
        self.root.mkdir(parents=True, exist_ok=True)
        self.on_progress, self.last_progress = on_progress, monotonic()
        self.workers = max(1, int(workers))
        self.part_bytes = max(1, int(part_bytes))
        self.lock, self.closed = RLock(), set()
        self.progress_lock = Lock()
        self.verification_completed = False
        self.shards = {}
        self.rows = defaultdict(int)
        self.publisher = _PartPublisher(publication_workers, max_pending_bytes, root=self.root,
            spool_root=spool_root) if publication_workers else None
        self.progress_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='c33-progress') if on_progress else None
        self.progress_future = None

    def __enter__(self):
        return self

    def __exit__(self, *error):
        if self.publisher is not None:
            self.publisher.close()
        if self.progress_pool is not None:
            self.progress_pool.shutdown(wait=True)

    def flush_progress(self):
        """阶段进度覆盖流式进度前，先等待前一份快照写完。"""
        if self.progress_future is not None:
            self.progress_future.result()

    @property
    def schemas(self):
        return {name: schema for shard in self.shards.values() for name, schema in shard.schemas.items()}

    @property
    def verified_file_hashes(self):
        if not self.verification_completed:
            raise ValueError('table file verification has not completed')
        return {path: digest for shard in self.shards.values() for path, digest in shard.file_hashes.items()}

    def _current_shard(self):
        thread = get_ident()
        if thread not in self.shards:
            self.shards[thread] = _C33Shard(self.root, len(self.shards), row_group_size=self.row_group_size,
                part_bytes=self.part_bytes, publisher=self.publisher)
        return self.shards[thread]

    def record_timing(self, name, wall, cpu, rows=0):
        with self.lock:
            shard = self._current_shard()
        shard.record_timing(name, wall, cpu, rows)

    def timing_snapshot(self):
        with self.lock:
            snapshots = [shard.timings.copy() for shard in self.shards.values()]
        result = {}
        for snapshot in snapshots:
            for name, values in snapshot.items():
                total = result.setdefault(name, dict(calls=0, wall_seconds=0., thread_cpu_seconds=0., rows=0))
                for key, value in zip(total, values):
                    total[key] += value
        if self.publisher is not None:
            result['sink.durable_write'] = self.publisher.snapshot()
        return result

    def __call__(self, name, frame):
        with self.lock:
            if name in self.closed:
                raise ValueError(f'cannot append to finalized table: {name}')
            self.verification_completed = False
            shard = self._current_shard()
        shard(name, frame)
        snapshot = None
        with self.lock:
            self.rows[name] += len(frame)
            if self.on_progress is not None and monotonic() - self.last_progress >= 10:
                snapshot = dict(self.rows)
                self.last_progress = monotonic()
        if snapshot is not None and self.progress_lock.acquire(blocking=False):
            try:
                if self.progress_future is None or self.progress_future.done():
                    self.flush_progress()
                    self.progress_future = self.progress_pool.submit(self.on_progress, snapshot)
            finally:
                self.progress_lock.release()

    def finish_table(self, name):
        with self.lock:
            self.closed.add(name)
            shards = list(self.shards.values())
        for shard in shards:
            shard.finish_table(name)

    def flush_tables(self, names):
        """持久化阶段尾部，后续坐标仍可追加到同一逻辑表。"""
        with self.lock:
            shards = list(self.shards.values())
        def flush(shard):
            for name in names:
                shard.flush_table(name)
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            list(pool.map(flush, shards))

    def close_and_verify(self):
        self.verification_completed = False
        shards = list(self.shards.values())
        nonempty = {name for shard in shards for name in shard.schemas}
        empty_owners = {}
        for index, shard in enumerate(shards):
            for name, frame in shard.empty_frames.items():
                if name not in nonempty and (name not in empty_owners or isinstance(frame, pa.Table)):
                    empty_owners[name] = index
        def finalize(item):
            index, shard = item
            empty_names = {name for name, owner in empty_owners.items() if owner == index}
            return shard, shard.close_and_verify(empty_names)
        result = {}
        try:
            self.flush_progress()
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                for shard, receipts in pool.map(finalize, enumerate(shards)):
                    for name, receipt in receipts.items():
                        combined = result.setdefault(name, {'rows': 0, 'row_groups': [], 'schema': receipt['schema']})
                        combined['rows'] += receipt['rows']
                        combined['row_groups'].extend(receipt['row_groups'])
        finally:
            if self.publisher is not None:
                self.publisher.close()
            if self.progress_pool is not None:
                self.progress_pool.shutdown(wait=True)
        self.closed.update(result)
        self.verification_completed = True
        return result

    def display_tables(self):
        combined = _C33Shard(self.root, -1)
        for shard in self.shards.values():
            for module, parts in shard.display_parts.items():
                combined.display_parts[module].extend(parts)
        return combined.display_tables()
