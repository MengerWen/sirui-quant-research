"""Rebuild Q_equity from retained source pages and certify its logical topology.

Uses the stage1 hash-checked reader, channel builder and cache reader. No data
queries or factor/model computation are available from this entry point.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path
import subprocess
import tempfile
import time

import numpy as np
import pyarrow as pa

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import OLD, RUN, TABLES, load_raw, sha, write
from algobench.sse_channel_sequence import build_channel_index, ChannelSequenceIndex, EQUITY_CLOCK
from algobench.sse_channel_effect import corrected_event_distance

FRAMES = {}


def check_topology(index):
    """All retained messages plus entry slots form one gap-free logical axis."""
    mapped = index.map_sequence(index.observed)
    keep = ~np.isin(index.observed, index.residuals)
    entries = index.map_sequence(index.births) - 1
    logical = np.sort(np.concatenate((mapped[keep], entries)))
    if not np.array_equal(logical, np.arange(1, len(logical)+1, dtype=np.int64)):
        raise ValueError('logical topology has a collision or an unexplained gap')
    left, right = logical[:-1:101], logical[1::101]
    if not np.array_equal(corrected_event_distance(left, right), np.zeros(len(left))):
        raise ValueError('adjacent logical messages must have zero intervening events')
    if not np.array_equal(corrected_event_distance(right, left), np.zeros(len(left))):
        raise ValueError('event distance is not symmetric')
    return len(logical)


def channel_job(job):
    day, channel, retained_root = job
    wall, cpu = time.perf_counter(), time.process_time()
    frames = FRAMES[day]
    index = build_channel_index(frames['trade'], frames['order'], frames['cancel'],
                                day=day, channel_no=channel, clock=EQUITY_CLOCK)
    build_seconds = time.perf_counter()-wall
    retained = ChannelSequenceIndex.load(
        retained_root/f'equity-{day}-channel-{channel}.npz', expected_clock=EQUITY_CLOCK)
    if not all(np.array_equal(getattr(index, name), getattr(retained, name))
               for name in ('observed', 'births', 'residuals')):
        raise ValueError(f'{day} channel {channel}: source topology differs from retained cache')
    logical_count = check_topology(index)
    # Round-trip stays in temporary storage; only aggregate receipts persist.
    with tempfile.TemporaryDirectory(prefix='sse-sequence-audit-') as directory:
        payload = Path(directory)/'index.npz'
        index.save(payload)
        loaded = ChannelSequenceIndex.load(payload, expected_identity=index.identity, expected_clock=EQUITY_CLOCK)
        if loaded.identity != index.identity:
            raise ValueError('new index identity did not survive its cache round-trip')
    return dict(day=day, channel_no=channel, source_positions=len(index.observed),
                logical_positions=logical_count, births=len(index.births), residuals=len(index.residuals),
                source_cache_arrays_equal=True, logical_axis_gap_free=True, cache_roundtrip=True,
                build_seconds=build_seconds, wall_seconds=time.perf_counter()-wall,
                cpu_seconds=time.process_time()-cpu, identity=index.identity,
                retained_content_sha256=retained.identity['content_sha256'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--days', nargs='+', default=['2024-01-02', '2026-06-30'])
    parser.add_argument('--source-root', type=Path, default=OLD)
    parser.add_argument('--retained-root', type=Path, default=RUN/'integrity')
    parser.add_argument('--workers', type=int, default=12)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.workers <= 16 or len(args.days) != len(set(args.days)):
        parser.error('workers must be in 1..16 and days must be unique')
    if 'fork' not in multiprocessing.get_all_start_methods():
        parser.error('this cache validation requires the company Linux fork runtime')
    started = time.perf_counter()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    sources = []
    for day in args.days:
        root = args.source_root/f'sse-input-{day}'
        FRAMES[day] = {table: load_raw(root, table) for table in TABLES}
        sources.extend(dict(day=day, table=table, manifest=str(root/f'{table}-complete.json'),
                            sha256=sha(root/f'{table}-complete.json'), rows=len(FRAMES[day][table]))
                       for table in TABLES)
    read_seconds = time.perf_counter()-started
    jobs = [(day, channel, args.retained_root) for day in args.days for channel in range(1, 7)]
    compute_started = time.perf_counter()
    workers = min(args.workers, len(jobs))
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('fork')) as pool:
        rows = list(pool.map(channel_job, jobs, chunksize=1))
    compute_seconds = time.perf_counter()-compute_started
    value = dict(schema='sse-observable-sequence-cache-validation-v1', new_queries=0,
                 execution_commit=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
                 script_sha256=sha(Path(__file__)), workers=workers, sources=sources, records=rows,
                 cached_read_seconds=read_seconds, compute_and_roundtrip_seconds=compute_seconds,
                 child_cpu_seconds=sum(row['cpu_seconds'] for row in rows),
                 average_effective_child_cores=sum(row['cpu_seconds'] for row in rows)/compute_seconds,
                 source_positions=sum(row['source_positions'] for row in rows),
                 source_positions_per_compute_second=sum(row['source_positions'] for row in rows)/compute_seconds,
                 wall_before_receipt_seconds=time.perf_counter()-started,
                 scope='observable equity logical topology; original invisible messages are not certified')
    write(args.output, value)
    reread = json.loads(args.output.read_text())
    if reread['records'] != json.loads(json.dumps(rows)):
        raise ValueError('validation receipt readback differs')
    print(json.dumps(dict(records=len(rows), source_positions=value['source_positions'],
                          average_effective_child_cores=value['average_effective_child_cores'],
                          end_to_end_seconds=time.perf_counter()-started, output=str(args.output))), flush=True)


if __name__ == '__main__':
    main()
