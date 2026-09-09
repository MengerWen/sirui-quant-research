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


def value_digest(table):
    arrays, names = [], []
    for name, chunks in zip(table.column_names, table.columns):
        array = chunks.combine_chunks()
        if pa.types.is_dictionary(array.type):
            array = pc.dictionary_decode(array)
        if pa.types.is_string(array.type) or pa.types.is_large_string(array.type):
            array = pc.cast(array, pa.string())
            fill = ''
        elif pa.types.is_boolean(array.type):
            fill = False
        elif pa.types.is_null(array.type):
            array = pc.cast(array, pa.string())
            fill = ''
        else:
            fill = pa.scalar(0, type=array.type)
        arrays.extend((pc.is_valid(array), pc.fill_null(array, fill)))
        names.extend((name + ':valid', name + ':value'))
    batch = pa.RecordBatch.from_arrays(arrays, names=names)
    return hashlib.sha256(batch.serialize().to_pybytes()).hexdigest()


from threading import RLock
from time import monotonic


class C33TableSink:
    def __init__(self, root, *, row_group_size=131072, on_progress=None):
        self.root, self.row_group_size = Path(root), row_group_size
        self.root.mkdir(parents=True, exist_ok=True)
        self.writers, self.schemas, self.receipts = {}, {}, defaultdict(list)
        self.empty_frames = {}
        self.on_progress, self.last_progress = on_progress, monotonic()
        self.lock, self.closed = RLock(), set()
        self.rows = defaultdict(int)
        self.display_parts = defaultdict(list)

    def __call__(self, name, frame):
        with self.lock:
            self._append(name, frame)

    def _append(self, name, frame):
        if name in self.closed:
            raise ValueError(f'cannot append to finalized table: {name}')
        if name == 'pair_recurrence':
            frame = frame.copy(deep=False)
            for column in ('min_occurrence_qty_ratio', 'max_occurrence_qty_ratio', 'min_occurrence_scale', 'max_occurrence_scale'):
                if column not in frame:
                    frame[column] = np.nan
        if frame.empty:
            self.empty_frames[name] = frame
            return
        table = pa.Table.from_pandas(frame, preserve_index=False)
        if name not in self.writers:
            self.schemas[name] = table.schema
            self.writers[name] = pq.ParquetWriter(self.root / f'{name}.parquet', table.schema,
                compression='zstd', compression_level=1, use_dictionary=True)
        elif table.schema != self.schemas[name]:
            table = table.cast(self.schemas[name])
        for start in range(0, len(table), self.row_group_size):
            batch = table.slice(start, self.row_group_size)
            self.receipts[name].append({'rows': len(batch), 'value_sha256': value_digest(batch)})
            self.writers[name].write_table(batch, row_group_size=self.row_group_size)
        self.rows[name] += len(frame)
        self._display(name, frame)
        self.compact_displays()
        if self.on_progress is not None and monotonic() - self.last_progress >= 10:
            self.on_progress(dict(self.rows))
            self.last_progress = monotonic()

    def finish_table(self, name):
        with self.lock:
            if name in self.writers:
                self.writers.pop(name).close()
                self.closed.add(name)

    def _display(self, name, frame):
        if name == 'pair_recurrence':
            keys = ['mechanism', 'scale_definition', 'scale_tolerance_bps', 'time_tolerance_ms', 'side_relation', 'occurrence_count']
            self.display_parts['T'].append(frame.groupby(keys, as_index=False).agg(
                relation_count=('pair_count', 'size'), pair_count=('pair_count', 'sum')))
        elif name == 'repeated_scale_ratios':
            keys = ['time_tolerance_ms', 'grid_offset_ms', 'scale_definition']
            self.display_parts['W'].append(frame.groupby(keys, as_index=False).agg(
                observations=('observation_count', 'sum'), validated_observations=('prior_count', 'sum'),
                relation_change_sum=('relative_change_from_prior', 'sum'), relation_change_count=('relative_change_from_prior', 'count')))
        elif name in ('qty_pairs_exact', 'liquidity_response', 'scale_pair_distances', 'state_stratification'):
            module = dict(qty_pairs_exact='Q', liquidity_response='L', scale_pair_distances='A', state_stratification='R')[name]
            self.display_parts[module].append(frame.copy(deep=False))

    def compact_displays(self):
        for module in ('T', 'W'):
            parts = self.display_parts[module]
            if len(parts) > 32:
                frame = pd.concat(parts, ignore_index=True)
                measures = ('relation_count', 'pair_count') if module == 'T' else (
                    'observations', 'validated_observations', 'relation_change_sum', 'relation_change_count')
                keys = [name for name in frame if name not in measures]
                self.display_parts[module] = [frame.groupby(keys, as_index=False).sum(numeric_only=True)]

    def close_and_verify(self):
        for name, frame in self.empty_frames.items():
            if name not in self.schemas:
                table = pa.Table.from_pandas(frame, preserve_index=False)
                self.schemas[name] = table.schema
                self.writers[name] = pq.ParquetWriter(self.root / f'{name}.parquet', table.schema)
                self.receipts[name] = []
                self._display(name, frame)
        for name in list(self.writers):
            self.finish_table(name)
        for name, receipts in self.receipts.items():
            source = pq.ParquetFile(self.root / f'{name}.parquet')
            if source.num_row_groups != len(receipts):
                raise ValueError(f'row-group count mismatch: {name}')
            for group, receipt in enumerate(receipts):
                table = source.read_row_group(group)
                if len(table) != receipt['rows'] or value_digest(table) != receipt['value_sha256']:
                    raise ValueError(f'canonical value readback mismatch: {name}/{group}')
        return {name: {'rows': self.rows[name], 'row_groups': self.receipts[name],
            'schema': str(schema)} for name, schema in self.schemas.items()}

    def display_tables(self):
        result = {}
        for module, parts in self.display_parts.items():
            frame = pd.concat(parts, ignore_index=True)
            if module == 'T':
                keys = [name for name in frame if name not in ('relation_count', 'pair_count')]
                frame = frame.groupby(keys, as_index=False).sum(numeric_only=True)
            elif module == 'W':
                keys = ['time_tolerance_ms', 'grid_offset_ms', 'scale_definition']
                frame = frame.groupby(keys, as_index=False).sum(numeric_only=True)
                frame['mean_relation_change'] = frame.relation_change_sum / frame.relation_change_count.replace(0, np.nan)
                frame = frame.drop(columns=['relation_change_sum', 'relation_change_count'])
            result[module] = frame
        return result
