"""Measure H01 source coverage on signed Shanghai ten-level snapshot samples."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.high_frequency_open_depth import depth_flow, opening_depth
from algobench.ml.contracts import ContractError
from run_baseline_fill_rules import verify_context
from sse_certification_r2_external import QUEUE_COLUMNS, snapshot_ns, snapshot_signature

SOURCE = Path('/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/snapshot-coverage.json')
SAMPLE = {'2024-10-08': ('600000', '600030', '688615'),
          '2026-06-30': ('600000', '600030', '688615')}
GAP_SECONDS = (6, 9, 15)


def stock_summary(frame, day):
    by_time = defaultdict(set)
    rejected = set()
    for row in frame.to_dict('records'):
        stamp = snapshot_ns(day, row['mdtime'])
        try:
            by_time[stamp].add(snapshot_signature(row))
        except (ValueError, ArithmeticError, TypeError):
            rejected.add(stamp)
            by_time.setdefault(stamp, set())
    stamps = sorted(by_time)
    signatures = [next(iter(by_time[s])) if len(by_time[s]) == 1 and s not in rejected
                  else ((0,) * 10,) * 4 for s in stamps]
    arrays = np.asarray(signatures, dtype=np.float64).reshape((-1, 4, 10))
    start = pd.Timestamp(day + ' 09:30:00').value
    end = pd.Timestamp(day + ' 09:35:00').value
    profiles = {}
    for limit in GAP_SECONDS:
        depth = opening_depth(stamps, arrays[:, [0, 2]], arrays[:, [1, 3]], start=start,
                              end=end, maximum_gap=limit * 10**9)
        flow, levels = depth_flow(depth)
        profiles[str(limit)] = dict(valid_frames=int(depth.valid.sum()), comparable_pairs=int(depth.adjacent.sum()),
            covered_seconds=float(depth.seconds.sum()), full_flow=bool(np.isfinite(flow).all()),
            historical_depth_inputs=bool(np.isfinite(levels).all()))
    return dict(source_rows=len(frame), distinct_stamps=len(stamps),
                conflicting_stamps=sum(len(rows) > 1 for rows in by_time.values()),
                invalid_stamps=len(rejected), profiles=profiles)


def run(args):
    account, control, _, _, capacity = verify_context(args, run_name='high-frequency-increment')
    if account != 'wenjie':
        raise ContractError('Read the Shanghai certification sample on its original account')
    started = monotonic()
    publication = ObjectPublication.for_path(SOURCE)
    source, source_sha = publication.read_json(SOURCE, with_sha256=True)
    if source['source'] != 'l2.official_snapshot_history_raw':
        raise ContractError('Unexpected source for the ten-level Shanghai snapshot sample')
    results, verified = {}, []
    with TemporaryDirectory(prefix='snapshot-', dir=control) as hot:
        for day, codes in SAMPLE.items():
            day_entry, = (row for row in source['days'] if row['date'] == day)
            parts = []
            for entry in day_entry['pages']:
                lo, hi = map(int, entry['code_range'])
                if not any(lo <= int(code) <= hi for code in codes):
                    continue
                path = Path(entry['path'])
                local = Path(hot) / path.name
                publication.stage_verified(path, local, expected_sha256=entry['sha256'], maximum_bytes=64 << 20)
                parquet = pq.ParquetFile(local)
                if parquet.metadata.num_rows != entry['rows']:
                    raise ContractError('Shanghai snapshot page row count differs')
                frame = parquet.read(columns=['nescsecurityid', 'mdtime', *QUEUE_COLUMNS]).to_pandas()
                frame['code'] = frame.nescsecurityid.astype(str).str[:6]
                parts.append(frame.loc[frame.code.isin(codes)])
                verified.append(dict(day=day, path=str(path), sha256=entry['sha256'], rows=entry['rows']))
                local.unlink()
            frame = pd.concat(parts, ignore_index=True)
            results[day] = {}
            for code in codes:
                rows = frame.loc[frame.code.eq(code), ['mdtime', *QUEUE_COLUMNS]]
                results[day][code] = stock_summary(rows, day)
    summary = dict(schema='high-frequency-sse-depth-sample-v1', account=account, revision=args.revision,
        source_path=str(SOURCE), source_sha256=source_sha, source_days=len(source['days']),
        observed=results, verified_pages=verified, capacity=capacity, elapsed_seconds=monotonic()-started)
    durable_json(control / 'depth-sample.json', summary)
    counts = Counter(profile['full_flow'] for day in results.values() for row in day.values()
                     for limit, profile in row['profiles'].items() if limit == '9')
    print(f'H01 depth coverage on {len(verified)} signed pages: {counts[True]} complete and {counts[False]} incomplete stock-days',
          flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    run(parser.parse_args())
