"""测量现有审计文件的列存储开销及无损编码空间。"""
from pathlib import Path
import collections
import hashlib
import json
import re
import tempfile
import time

import pyarrow as pa
import pyarrow.parquet as pq
from algobench.formal_exactness import frame_exactness_identity

RUN = 'history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02'
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank') / RUN
CACHE = Path('/home/wenjie/.cache/sirui-f40/history-recovery-20260913')
DAY = '2024-11-28'


def main():
    bucket = ROOT / f'derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935/date={DAY}'
    with (bucket / 'manifest.json').open() as stream:
        head = stream.read(300000)
    start = re.search(r'"components"\s*:\s*', head).end()
    components, _ = json.JSONDecoder().raw_decode(head[start:])
    generation = re.search(r'"generation_id"\s*:\s*"([^"]+)"', head).group(1)
    samples = [c for c in components if c['name'].endswith('__000')]
    records = []
    with tempfile.TemporaryDirectory(prefix='raw-bank-storage-probe-', dir='/tmp') as tmp:
        for component in samples:
            source = bucket / 'generations' / generation / component['relative_path']
            parquet = pq.ParquetFile(source)
            table = parquet.read()
            identity = frame_exactness_identity(table.to_pandas())
            sizes = collections.Counter()
            for index in range(parquet.metadata.num_row_groups):
                group = parquet.metadata.row_group(index)
                for column in range(group.num_columns):
                    item = group.column(column)
                    sizes[item.path_in_schema] += item.total_compressed_size
            dictionary = [f.name for f in table.schema if pa.types.is_string(f.type)
                          or f.name in ('side_code', 'mechanism_group', 'tied_member_bits', 'observed_member_count', 'order_type_code')]
            encodings = {f.name: 'BYTE_STREAM_SPLIT' if pa.types.is_float64(f.type) else 'DELTA_BINARY_PACKED'
                         for f in table.schema if f.name not in dictionary
                         and (pa.types.is_float64(f.type) or pa.types.is_int64(f.type))}
            recipes = {
                'zstd9': dict(compression_level=9),
                'typed_zstd3': dict(compression_level=3, use_dictionary=dictionary, column_encoding=encodings),
                'typed_zstd9': dict(compression_level=9, use_dictionary=dictionary, column_encoding=encodings),
                'typed_zstd9_rows64k': dict(compression_level=9, use_dictionary=dictionary,
                                           column_encoding=encodings, row_group_size=65536),
            }
            record = dict(component=component['name'], rows=len(table), bytes=source.stat().st_size,
                          arrow_bytes=table.nbytes, column_bytes=dict(sizes.most_common()), candidates=[])
            for name, options in recipes.items():
                target = Path(tmp) / (name + '.parquet')
                began = time.perf_counter()
                pq.write_table(table, target, compression='zstd', **options)
                encode_seconds = time.perf_counter() - began
                actual = frame_exactness_identity(pq.ParquetFile(target).read().to_pandas())
                assert identity == actual, (component['name'], name)
                record['candidates'].append(dict(recipe=name, bytes=target.stat().st_size,
                    ratio=target.stat().st_size/record['bytes'], encode_seconds=encode_seconds, exactness_passed=True))
                target.unlink()
            records.append(record)
            print(json.dumps(record), flush=True)
    (CACHE / 'audit-storage-probe.json').write_text(json.dumps(records, indent=2))


if __name__ == '__main__':
    main()
