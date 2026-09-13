"""验证审计记录的共享事件、共享动作与跨列压缩是否逐值无损。"""
import collections
import json
import re
import tempfile
import time
from pathlib import Path
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import zstandard as zstd
from algobench.formal_exactness import frame_exactness_identity

RUN = 'history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02'
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank') / RUN
CACHE = Path('/home/wenjie/.cache/sirui-f40/history-recovery-20260913')


def shared(table, columns, keys):
    axis = pd.MultiIndex.from_frame(table.select(keys).to_pandas())
    indices, labels = axis.factorize(sort=False)
    first = np.flatnonzero(~axis.duplicated())
    values = table.select(columns).take(pa.array(first))
    return values, pa.array(indices.astype(np.int32))


def main():
    root = ROOT / 'derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935/date=2024-11-28'
    with (root / 'manifest.json').open() as stream:
        head = stream.read(300000)
    pos = re.search(r'"components"\s*:\s*', head).end()
    components, _ = json.JSONDecoder().raw_decode(head[pos:])
    generation = re.search(r'"generation_id"\s*:\s*"([^"]+)"', head).group(1)
    component = next(c for c in components if c['name'] == 'response_template_winners__000')
    path = root / 'generations' / generation / component['relative_path']
    table = pq.ParquetFile(path).read()
    identity = frame_exactness_identity(table.to_pandas())
    results = dict(source_bytes=path.stat().st_size, source_rows=len(table), recipes=[])
    with tempfile.TemporaryDirectory(prefix='audit-layout-', dir='/tmp') as local:
        local = Path(local)
        numeric_ids = {f.name: 'DELTA_BINARY_PACKED' for f in table.schema if pa.types.is_int64(f.type)}
        dictionary = [f.name for f in table.schema if f.name not in numeric_ids]
        for name, options in (
            ('integers_delta', dict(use_dictionary=dictionary, column_encoding=numeric_ids)),
            ('dictionary16m', dict(dictionary_pagesize_limit=16*1024**2)),
            ('dictionary64m', dict(dictionary_pagesize_limit=64*1024**2)),
        ):
            target = local / 'candidate.parquet'
            began = time.perf_counter()
            pq.write_table(table, target, compression='zstd', compression_level=3, **options)
            seconds = time.perf_counter()-began
            assert frame_exactness_identity(pq.ParquetFile(target).read().to_pandas()) == identity
            results['recipes'].append(dict(recipe=name, bytes=target.stat().st_size, seconds=seconds))
        event_columns = ['event_seq', 'event_ts_ns', 'event_type', 'event_branch', 'trigger_order_ids']
        action_columns = ['response_order_id', 'old_order_id', 'side_code', 'action_seq', 'action_ts_ns',
            'action_kind', 'pair_quality', 'old_submit_seq', 'old_terminal_seq',
            'channel_chase', 'channel_active', 'channel_active_priority', 'channel_retreat', 'channel_shrink',
            'pair_wall_seconds', 'pair_event_distance', 'replacement_quantity', 'remaining_quantity',
            'residual_log_quantity_distance', 'symmetric_quantity_distance']
        began = time.perf_counter()
        events, event_ref = shared(table, event_columns, ['code', 'event_seq', 'event_type', 'event_branch'])
        actions, action_ref = shared(table, action_columns, ['code', 'old_order_id', 'action_seq', 'action_kind'])
        retained = [name for name in table.column_names if name not in event_columns + action_columns]
        rows = table.select(retained).append_column('_event', event_ref).append_column('_action', action_ref)
        arrays = {name: table[name] for name in retained}
        arrays.update({name: events[name].take(event_ref) for name in event_columns})
        arrays.update({name: actions[name].take(action_ref) for name in action_columns})
        restored = pa.Table.from_pydict(arrays, schema=table.schema)
        assert frame_exactness_identity(restored.to_pandas()) == identity
        files = {}
        for name, values in [('events', events), ('actions', actions), ('rows', rows)]:
            target = local / (name + '.parquet')
            pq.write_table(values, target, compression='zstd', compression_level=3)
            files[name] = dict(rows=len(values), bytes=target.stat().st_size)
        results['recipes'].append(dict(recipe='shared_events_actions', files=files,
            bytes=sum(v['bytes'] for v in files.values()), seconds=time.perf_counter()-began, exactness_passed=True))
        raw = local / 'uncompressed.parquet'
        pq.write_table(table, raw, compression=None)
        for level in (3, 9):
            target = local / 'whole-frame.zst'
            params = zstd.ZstdCompressionParameters.from_level(level, window_log=28, enable_ldm=True, threads=0)
            began = time.perf_counter()
            with raw.open('rb') as source, target.open('wb') as out:
                zstd.ZstdCompressor(compression_params=params).copy_stream(source, out)
            seconds = time.perf_counter()-began
            restored_path = local / 'restored.parquet'
            with target.open('rb') as source, restored_path.open('wb') as out:
                zstd.ZstdDecompressor(max_window_size=512*1024**2).copy_stream(source, out)
            assert raw.read_bytes() == restored_path.read_bytes()
            results['recipes'].append(dict(recipe='whole_frame_zstd'+str(level), bytes=target.stat().st_size, seconds=seconds, exactness_passed=True))
    print(json.dumps(results), flush=True)
    manifest = json.loads((root / 'manifest.json').read_text())
    entries = manifest['metadata']['entries']
    metadata_sizes = collections.Counter()
    for rows in entries.values():
        for item in rows.values():
            payload = json.dumps(item['metadata'], sort_keys=True, separators=(',', ':'))
            metadata_sizes[payload] += 1
    result = dict(original_bytes=(root/'manifest.json').stat().st_size,
        entry_count=sum(len(rows) for rows in entries.values()), unique_metadata_count=len(metadata_sizes),
        repeated_metadata_compact_bytes=sum(len(k.encode())*v for k,v in metadata_sizes.items()),
        unique_metadata_compact_bytes=sum(len(k.encode()) for k in metadata_sizes))
    results['manifest'] = result
    (CACHE / 'audit-storage-layout-probe.json').write_text(json.dumps(results, indent=2))
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
