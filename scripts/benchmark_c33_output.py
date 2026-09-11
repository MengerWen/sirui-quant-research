"""用可复现的派生关系数据测量输出全链路，不读取 L2。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / '因子/algobench/src'))

import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.c33_table_sink import C33TableSink, frame_from_columns


def benchmark_summary_tables(source_run, root, runtime):
    import pyarrow.parquet as pq
    from algobench.c33_table_sink import value_digest
    business = json.loads((source_run / 'business_result.json').read_text(encoding='utf-8'))
    manifest = json.loads((source_run / 'run_manifest.json').read_text(encoding='utf-8'))
    if manifest.get('schema') != 'c33-full-market-summary-v2' or not business.get('complete_business_run'):
        raise ValueError('output probe requires complete v2 derived tables')
    tables = {name: pq.read_table(source_run / 'tables' / f'{name}.parquet', use_threads=False) for name in business['tables']}
    expected = {name: value_digest(table) for name, table in tables.items()}
    started, cpu = time.perf_counter(), time.process_time()
    with C33TableSink(Path(root) / 'tables', workers=runtime.publication_workers,
        publication_workers=runtime.publication_workers, max_pending_bytes=runtime.publication_pending_bytes,
        row_group_size=runtime.row_group_size, part_bytes=runtime.parquet_part_bytes,
        spool_root=Path(root) / 'spool') as sink:
        for name, table in tables.items():
            sink(name, table)
        sink.close_and_verify()
    for name, digest in expected.items():
        if value_digest(pq.read_table(Path(root) / 'tables' / f'{name}.parquet', use_threads=False)) != digest:
            raise ValueError('v2 output probe changed logical values')
    return dict(scope='derived_v2_output_probe', source_run=str(source_run), runtime_config_hash=runtime.fingerprint,
                wall_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu,
                rows=dict(sink.rows), timings=sink.timing_snapshot(), logical_values_equal=True)


def benchmark_gap_layout(rows, gaps_per_relation=32):
    from algobench.c33_table_sink import pack_indexed_recurrence_gaps, pack_recurrence_gaps, value_digest
    from algobench.c33_recurrence import expand_gap_entries
    rng = np.random.default_rng(910)
    keys = np.column_stack((np.arange(rows), rng.integers(0, 3, (rows, 4))))
    entries = np.column_stack((np.repeat(np.arange(rows), gaps_per_relation),
        rng.integers(1, 30000, rows * gaps_per_relation), rng.integers(1, 20, rows * gaps_per_relation)))
    def identifiers(block):
        return {f'key_{i}': block[:, i] for i in range(5)}
    pack_indexed_recurrence_gaps(keys[:0], entries[:0], identifiers)
    observations, digests = [], []
    for indexed in (False, True):
        started = time.perf_counter()
        if indexed:
            table = pack_indexed_recurrence_gaps(keys, entries, identifiers, time_unit_ns=10_000_000)
        else:
            table = pack_recurrence_gaps(expand_gap_entries(keys, entries), identifiers, time_unit_ns=10_000_000)
        observations.append(dict(indexed=indexed, wall_seconds=time.perf_counter() - started,
            intermediate_bytes=entries.nbytes if indexed else len(entries) * 7 * 8))
        digests.append(value_digest(table))
        del table
    assert digests[0] == digests[1]
    return dict(relations=rows, histogram_entries=len(entries), observations=observations, exact_values_equal=True)


def benchmark(*, rows=262144, workers=4, root=None, publication_workers=0):
    options = dict(workers=workers, part_bytes=4 * 1024**2)
    if publication_workers:
        options['publication_workers'] = publication_workers
    sink = C33TableSink(root, **options)
    def produce(slot):
        n = rows // workers + int(slot < rows % workers)
        rng = np.random.default_rng(20260909 + slot)
        for start in range(0, n, 65536):
            size = min(65536, n - start)
            occurrence = rng.integers(1, 256, size=size)
            frame = frame_from_columns(dict(date='2026-04-01', mechanism='Q', scale_definition='qty',
                scale_tolerance_bps=0, time_tolerance_ms=rng.choice([20, 100, 1000], size),
                side_relation=pd.Categorical.from_codes(rng.integers(0, 3, size), ['BB', 'SS', 'BS']),
                stock_a=rng.integers(0, 2886, size), stock_b=rng.integers(0, 2886, size),
                qty=100, pair_count=occurrence * 3, occurrence_count=occurrence,
                minute_count=5, max_occurrence_pairs=3, mean_gap_ns=10000000.,
                min_occurrence_qty_ratio=1., max_occurrence_qty_ratio=1.,
                min_occurrence_scale=100., max_occurrence_scale=100.,
                valid_anchor_amount_limit_count=occurrence, valid_anchor_amount_mid_count=occurrence,
                min_anchor_amount_limit_ratio=1., max_anchor_amount_limit_ratio=1.1,
                min_anchor_amount_mid_ratio=1., max_anchor_amount_mid_ratio=1.1), size, categorical=True)
            sink('pair_recurrence', frame)
            offsets = pa.array(np.arange(size + 1) * 8, type=pa.int32())
            sink('recurrence_gaps', pa.table(dict(relation_id=np.arange(start, start + size) + slot * rows,
                gap_ns=pa.ListArray.from_arrays(offsets, pa.array(rng.integers(1, 100, size * 8) * 10000000)),
                gap_count=pa.ListArray.from_arrays(offsets, pa.array(rng.integers(1, 10, size * 8))))))
    started, cpu = time.perf_counter(), time.process_time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(produce, range(workers)))
    sink('repeated_scale_ratios', pd.DataFrame(dict(time_tolerance_ms=[20], grid_offset_ms=[0],
        scale_definition=['qty'], observation_count=[1], prior_count=[0], relative_change_from_prior=[np.nan])))
    receipts = sink.close_and_verify()
    displays = sink.display_tables()
    wall, cpu = time.perf_counter() - started, time.process_time() - cpu
    assert receipts['pair_recurrence']['rows'] == rows
    assert receipts['recurrence_gaps']['rows'] == rows
    assert displays['T'].relation_count.sum() == rows
    return dict(rows=rows, workers=workers, publication_workers=publication_workers,
        wall_seconds=wall, process_cpu_seconds=cpu,
        effective_cores=cpu / wall, bytes=sum(p.stat().st_size for p in sink.verified_file_hashes),
        timings=sink.timing_snapshot())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rows', type=int, default=262144)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--publication-workers', type=int, default=0)
    parser.add_argument('--output-json', type=Path)
    parser.add_argument('--temporary-root', type=Path)
    parser.add_argument('--gap-layout', action='store_true')
    parser.add_argument('--source-run', type=Path)
    parser.add_argument('--runtime-config', type=Path)
    args = parser.parse_args()
    if args.source_run:
        from algobench.c33_contract import load_c33_runtime_config
        if args.runtime_config is None or args.temporary_root is None:
            parser.error('v2 output probe requires runtime-config and local temporary-root')
        with tempfile.TemporaryDirectory(prefix='c33-output-probe-', dir=args.temporary_root) as root:
            result = benchmark_summary_tables(args.source_run, root, load_c33_runtime_config(args.runtime_config))
    elif args.gap_layout:
        result = benchmark_gap_layout(args.rows)
    else:
        with tempfile.TemporaryDirectory(prefix='c33-output-probe-', dir=args.temporary_root) as root:
            result = benchmark(rows=args.rows, workers=args.workers, root=root, publication_workers=args.publication_workers)
    payload = json.dumps(result, indent=2)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(payload + '\n', encoding='utf-8')
    print(payload)
