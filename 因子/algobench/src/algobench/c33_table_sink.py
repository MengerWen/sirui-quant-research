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
    return hashlib.sha256(batch.serialize().to_pybytes()).hexdigest()


def frame_from_columns(columns, size, *, categorical=False):
    if categorical:
        columns = {name: pd.Categorical.from_codes(np.zeros(size, dtype=np.int8), [value])
                   if isinstance(value, str) else value for name, value in columns.items()}
    return pd.DataFrame(columns)


def pack_recurrence_gaps(rows, identifiers, *, time_unit_ns=1):
    """Store each relation identifier once with its exact interval histogram."""
    if not len(rows):
        table = pa.Table.from_pandas(frame_from_columns(identifiers(rows), 0, categorical=True), preserve_index=False)
        empty = pa.array([], type=pa.list_(pa.int64()))
        return table.append_column('gap_ns', empty).append_column('gap_count', empty)
    order = np.lexsort(tuple(rows[:, column] for column in range(4, -1, -1)))
    ordered = rows[order]
    offsets = np.r_[0, np.flatnonzero(np.any(ordered[1:, :5] != ordered[:-1, :5], axis=1)) + 1, len(rows)]
    table = pa.Table.from_pandas(frame_from_columns(identifiers(ordered[offsets[:-1]]), len(offsets) - 1,
                                                   categorical=True), preserve_index=False)
    array_offsets = pa.array(offsets, type=pa.int32())
    return table.append_column('gap_ns', pa.ListArray.from_arrays(array_offsets, pa.array(ordered[:, 5] * time_unit_ns)))        .append_column('gap_count', pa.ListArray.from_arrays(array_offsets, pa.array(ordered[:, 6])))


from concurrent.futures import ThreadPoolExecutor
from threading import Lock, RLock, get_ident
from time import monotonic

T_MEASURES = ('relation_count', 'pair_count', 'amount_limit_profiled_relations', 'amount_limit_changed_relations',
              'amount_mid_profiled_relations', 'amount_mid_changed_relations')

class _C33Shard:
    def __init__(self, root, shard_id, *, row_group_size=131072, part_bytes=64 * 1024**2):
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

    def _path(self, name, part):
        if name not in self.directories:
            self.directories[name] = self.root / f'{name}.parquet'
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
        table = frame if isinstance(frame, pa.Table) else pa.Table.from_pandas(frame, preserve_index=False)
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
        self._display(name, frame)
        self.compact_displays()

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
            receipts.append({'rows': len(batch), 'value_sha256': value_digest(batch)})
            writer.write_table(batch, row_group_size=self.row_group_size)
        self.pending_tables[name].clear()
        self.pending_rows[name] = self.pending_bytes[name] = 0
        if output.tell() >= self.part_bytes:
            self._commit_part(name)

    def _commit_part(self, name):
        if name not in self.writers:
            return
        self.writers.pop(name).close()
        path = self._path(name, len(self.files[name]))
        path.write_bytes(memoryview(self.buffers.pop(name).getvalue()))
        receipts = [dict(row, part=path.name) for row in self.part_receipts.pop(name)]
        self.receipts[name].extend(receipts)
        self.files[name].append((path, receipts))

    def finish_table(self, name):
        with self.lock:
            if name in self.schemas:
                self._flush(name)
                self._commit_part(name)
                self.closed.add(name)

    def _display(self, name, frame):
        if name == 'pair_recurrence':
            keys = ['mechanism', 'scale_definition', 'scale_tolerance_bps', 'time_tolerance_ms', 'side_relation', 'occurrence_count']
            frame = frame.copy(deep=False)
            for coordinate in ('amount_limit', 'amount_mid'):
                count = f'valid_anchor_{coordinate}_count'
                profiled = frame[count].ge(2) if count in frame else pd.Series(False, index=frame.index)
                frame[f'{coordinate}_profiled_relations'] = profiled
                frame[f'{coordinate}_changed_relations'] = profiled & frame[f'min_anchor_{coordinate}_ratio'].ne(
                    frame[f'max_anchor_{coordinate}_ratio']) if count in frame else False
            self.display_parts['T'].append(frame.groupby(keys, as_index=False, observed=True).agg(
                relation_count=('pair_count', 'size'), pair_count=('pair_count', 'sum'),
                **{column: (column, 'sum') for column in T_MEASURES[2:]}))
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
                with pq.ParquetWriter(path, table.schema):
                    pass
                self.files[name].append((path, []))
                self.receipts[name] = []
                self._display(name, frame)
        for name in self.schemas:
            self.finish_table(name)
        for name, files in self.files.items():
            for path, receipts in files:
                source = pq.ParquetFile(path)
                if source.num_row_groups != len(receipts):
                    raise ValueError(f'row-group count mismatch: {name}/{path.name}')
                for group, receipt in enumerate(receipts):
                    table = source.read_row_group(group)
                    if len(table) != receipt['rows'] or value_digest(table) != receipt['value_sha256']:
                        raise ValueError(f'canonical value readback mismatch: {name}/{path.name}/{group}')
        return {name: {'rows': self.rows[name], 'row_groups': self.receipts[name],
            'schema': str(schema)} for name, schema in self.schemas.items()}

    def display_tables(self):
        result = {}
        for module, parts in self.display_parts.items():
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

    def __init__(self, root, *, row_group_size=131072, on_progress=None, workers=16, part_bytes=64 * 1024**2):
        self.root, self.row_group_size = Path(root), row_group_size
        self.root.mkdir(parents=True, exist_ok=True)
        self.on_progress, self.last_progress = on_progress, monotonic()
        self.workers = max(1, int(workers))
        self.part_bytes = max(1, int(part_bytes))
        self.lock, self.closed = RLock(), set()
        self.progress_lock = Lock()
        self.shards = {}
        self.rows = defaultdict(int)

    @property
    def schemas(self):
        return {name: schema for shard in self.shards.values() for name, schema in shard.schemas.items()}

    def __call__(self, name, frame):
        with self.lock:
            if name in self.closed:
                raise ValueError(f'cannot append to finalized table: {name}')
            thread = get_ident()
            if thread not in self.shards:
                self.shards[thread] = _C33Shard(self.root, len(self.shards), row_group_size=self.row_group_size, part_bytes=self.part_bytes)
            shard = self.shards[thread]
        shard(name, frame)
        snapshot = None
        with self.lock:
            self.rows[name] += len(frame)
            if self.on_progress is not None and monotonic() - self.last_progress >= 10:
                snapshot = dict(self.rows)
                self.last_progress = monotonic()
        if snapshot is not None and self.progress_lock.acquire(blocking=False):
            try:
                self.on_progress(snapshot)
            finally:
                self.progress_lock.release()

    def finish_table(self, name):
        with self.lock:
            self.closed.add(name)
            shards = list(self.shards.values())
        for shard in shards:
            shard.finish_table(name)

    def close_and_verify(self):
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
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for shard, receipts in pool.map(finalize, enumerate(shards)):
                for name, receipt in receipts.items():
                    combined = result.setdefault(name, {'rows': 0, 'row_groups': [], 'schema': receipt['schema']})
                    combined['rows'] += receipt['rows']
                    combined['row_groups'].extend(receipt['row_groups'])
        self.closed.update(result)
        return result

    def display_tables(self):
        combined = _C33Shard(self.root, -1)
        for shard in self.shards.values():
            for module, parts in shard.display_parts.items():
                combined.display_parts[module].extend(parts)
        return combined.display_tables()
