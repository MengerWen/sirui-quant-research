"""Run the bounded R06 two-market cancellation cadence trial."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
from time import perf_counter, process_time

import _bootstrap
import numpy as np
import pandas as pd

from algobench.cancel_phase_factors import build_cancel_phase_event_table
from algobench.cancel_phase_panel import WINDOW, canonicalize_phase_events, compute_phase_from_lifecycle
from algobench.durable_control import durable_bytes, durable_json
from algobench.event_windows import split_event_windows
from algobench.formal_lifecycle import build_cancel_phase_lifecycle
from algobench.rolling_cancel_gap import CancelGapScan, MINUTE, SECOND, window_grid
from algobench.sse_reconstruction import phase_lifecycle, reconstruct_sse_orders
from baseline_fill_inputs import query
from snapshot.events import build_event_stream
from snapshot.io import DataTimeInterval, TABLE_COLUMNS, process_peak_rss_bytes
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code


SCHEMA = 'r06-cancel-gap-v1'
CODES = ('000001', '300941', '600000', '603586')
DAYS = ('2024-07-02', '2026-06-30')
SNAPSHOT_COLUMNS = ('code', 'source_event_time')
LEGACY_COLUMN = (
    'cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms'
    '__kernel_heat_20ms__den_event_pairs__win_0930_0935'
)
REPEATS = 100


class Timings:
    def __init__(self):
        self.stages = {}

    def __call__(self, name, operation, *args, repeats=1):
        wall = perf_counter()
        cpu = process_time()
        for _ in range(repeats):
            result = operation(*args)
        self.stages[name] = dict(wall_seconds=perf_counter()-wall,
                                 python_cpu_seconds=process_time()-cpu, repeats=repeats)
        return result


def timestamps(frame, column):
    value = pd.to_datetime(frame[column], format='mixed')
    if value.isna().any() or value.dt.tz is not None:
        raise ValueError(f'{column} must contain valid local exchange timestamps')
    return value.to_numpy(dtype='datetime64[ns]').view('int64')


def query_events(day, telemetry):
    stop = (DataTimeInterval(f'{day} 00:00:00', f'{day} 09:35:00'),)
    intervals = {'order': stop, 'trade': stop, 'cancel': (
        DataTimeInterval(f'{day} 00:00:00', f'{day} 11:30:00'),
        DataTimeInterval(f'{day} 13:00:00', f'{day} 14:57:00'),
    )}
    columns = {name: TABLE_COLUMNS[name] if name == 'cancel' else
               tuple(c for c in TABLE_COLUMNS[name] if c != 'received_time') for name in intervals}
    plan = QueryPlan.for_research(day, CODES, tables=tuple(intervals),
        columns_by_table=columns, data_time_intervals_by_table=intervals)
    return {raw.code: raw for raw in iter_raw_day_by_code(
        plan, arrow_threads=4, telemetry_sink=lambda row: telemetry.append(asdict(row)))}


def prepare(raw, snapshot, midnight):
    cancel = raw.cancel
    fields = ['channel_no', 'seq', 'order_id', 'qty']
    accepted = cancel.loc[cancel[fields].gt(0).all(axis=1)].drop_duplicates(
        [*fields, 'data_time'])
    if accepted.duplicated(['channel_no', 'seq']).any():
        raise ValueError(f'conflicting cancel identities for {raw.date}/{raw.code}')
    exchange = timestamps(accepted, 'data_time')
    heartbeat = timestamps(snapshot, 'source_event_time')
    if (np.any((exchange < midnight) | (exchange >= midnight + 1440*MINUTE))
            or np.any((heartbeat < midnight) | (heartbeat >= midnight + 1440*MINUTE))):
        raise ValueError('exchange/heartbeat date differs from the input partition')
    receive = pd.to_datetime(accepted['received_time'], format='mixed', errors='coerce')
    received = receive.to_numpy(dtype='datetime64[ns]').view('int64')
    same_day = (received >= midnight) & (received < midnight + 1440 * MINUTE)
    late = same_day & (received >= (exchange // MINUTE + 1) * MINUTE)
    clock = dict(raw_cancel_rows=len(cancel), accepted_cancel_rows=len(accepted),
                 distinct_cancel_clocks=len(np.unique(exchange)), snapshot_rows=len(heartbeat),
                 receive_same_date=int(same_day.sum()),
                 receive_before_event=int((same_day & (received < exchange)).sum()),
                 receive_at_or_after_next_minute=int(late.sum()))
    return exchange, heartbeat, clock


def naive(exchange, heartbeat, left, right):
    """Independent per-window recalculation, with no cross-window state."""
    selected = np.unique(exchange[(exchange >= left) & (exchange < right)])
    differences = np.diff(selected)
    kept = differences[(differences >= 1000_000_000) & (differences < 10000_000_000)]
    # Round to the nearest 500 ms lattice point using integer arithmetic.
    distance = kept - ((kept + 250_000_000) // 500_000_000) * 500_000_000
    hits = int(np.count_nonzero(np.abs(distance) <= 20_000_000))
    quotes = np.sort(heartbeat[(heartbeat >= left) & (heartbeat < right)])
    ok = bool(len(quotes) and np.max(np.diff(np.r_[left, quotes, right])) <= 9_000_000_000)
    return len(kept), hits, ok, hits / len(kept) if ok and len(kept) else np.nan


def audit_legacy(raw):
    """Measure the signed definition's 09:35 dependency separately from the proxy."""
    cutoff = pd.Timestamp(raw.date + ' 09:35:00')
    cancel = raw.cancel.loc[pd.to_datetime(raw.cancel.data_time, format='mixed') < cutoff]
    events = build_event_stream(raw.order, raw.trade, cancel)
    canonical = canonicalize_phase_events(events, day=raw.date)
    windows = split_event_windows(canonical)
    if raw.code.startswith('6'):
        replay = reconstruct_sse_orders(canonical.frame, window_spec=WINDOW)
        lifecycle = phase_lifecycle(replay, require_identified=False)
        events = replay.events
    else:
        lifecycle = build_cancel_phase_lifecycle(windows)
        events = canonical.frame

    values, diagnostics, _ = compute_phase_from_lifecycle(lifecycle, events)
    table = build_cancel_phase_event_table(lifecycle, events, window_spec=WINDOW)
    start = cutoff - pd.Timedelta(minutes=5)
    submission = {
        (row.channel_no, row.order_id): row.submit_ts
        for row in lifecycle.itertuples(index=False)
        if start <= row.submit_ts < cutoff and row.count_eligible_pre and row.conservation_ok
        and row.ref_complete and row.observable_for_lifecycle and not row.anomaly_reasons
    }
    lags = []
    for row in events.loc[events.etype.eq('cancel')].itertuples(index=False):
        submitted = submission.get((row.channel_no, row.order_id))
        if submitted is not None and start <= row.ts < cutoff:
            lag = (row.ts-submitted).value
            if SECOND <= lag < 10*SECOND:
                lags.append(lag)
    np.testing.assert_array_equal(sorted(lags), sorted(table.lag_ns))
    if len(submission) != table.all_order_count:
        raise ValueError('legacy eligible-order count differs')

    bins = np.bincount((np.asarray(lags, dtype=np.int64) // 10_000_000) % 50, minlength=50)
    frequency = np.arange(1, 26)
    weights = np.exp(-2*np.pi**2*(frequency*20/500)**2)
    weights[:-1] *= 2
    delta = np.arange(50)[:, None] - np.arange(50)[None, :]
    kernel = np.cos(2*np.pi*delta[:, :, None]*frequency/50) @ weights / weights.sum()
    pairs = bins[:, None] * bins[None, :] - np.diag(bins)
    oracle = float((pairs*kernel).sum()/pairs.sum()) if pairs.sum() else np.nan
    official = values[LEGACY_COLUMN]
    unknown = diagnostics.get('unidentified_cancel_origin_orders', 0)
    np.testing.assert_allclose(official, np.nan if unknown else oracle, rtol=0, atol=2e-12)
    return dict(panel_value=finite(official), identifiable_subset_value=finite(oracle),
                lags=len(lags), eligible_orders=len(submission), source_rows=len(events),
                unknown_cancel_origins=unknown,
                unknown_all_origins=diagnostics.get('unidentified_origin_orders', 0),
                abs_difference=finite(abs(official-oracle)))


def finite(value):
    return float(value) if np.isfinite(value) else None


def analyze(raw, snapshot):
    midnight = pd.Timestamp(raw.date).value
    ledger = Timings()
    exchange, heartbeat, clock = ledger('normalize', prepare, raw, snapshot, midnight)
    scan = ledger('prepare_scan', CancelGapScan, exchange, heartbeat)
    left, right, widths = window_grid(midnight)
    is_anchor = (right == midnight + 575*MINUTE) & (widths == 5)
    is_early = right <= midnight + 630*MINUTE
    masks = {'anchor': is_anchor, 'early': is_early, 'full': np.ones(len(right), dtype=bool)}
    measurements = {
        name: ledger('compute_'+name, scan.measure, left[mask], right[mask], repeats=REPEATS)
        for name, mask in masks.items()
    }
    reference = np.asarray(ledger('naive_full', lambda: [
        naive(exchange, heartbeat, start, end) for start, end in zip(left, right, strict=True)
    ])).T
    counts, hits, ok, ratio = measurements['full']
    np.testing.assert_array_equal(np.vstack((counts, hits, ok)), reference[:3])
    np.testing.assert_allclose(ratio, reference[3], rtol=0, atol=0, equal_nan=True)
    for name in ('anchor', 'early'):
        for values, full in zip(measurements[name], measurements['full'], strict=True):
            np.testing.assert_array_equal(values, full[masks[name]])

    legacy = ledger('legacy_anchor', audit_legacy, raw)
    stage = dict(
        date=raw.date, code=raw.code, market='XSHG' if raw.code.startswith('6') else 'XSHE',
        clocks=clock, timings=ledger.stages, legacy=legacy,
        anchor=dict(eligible=int(counts[is_anchor][0]), matched=int(hits[is_anchor][0]),
                    covered=bool(ok[is_anchor][0]), value=finite(ratio[is_anchor][0])),
        scopes={name: dict(
            windows=int(mask.sum()), covered=int(ok[mask].sum()),
            finite=int(np.isfinite(ratio[mask]).sum()), eligible_pairs=int(counts[mask].sum()),
            cancel_rows=int(np.count_nonzero((exchange >= midnight + 570*MINUTE)
                                           & (exchange < right[mask][-1]))),
            snapshot_rows=int(np.count_nonzero((heartbeat >= midnight + 570*MINUTE)
                                             & (heartbeat < right[mask][-1]))))
            for name, mask in masks.items()})
    panel = pd.DataFrame(dict(date=raw.date, market=stage['market'], code=raw.code,
        cutoff=pd.to_datetime(right, unit='ns'), width_minutes=widths, heartbeat_ok=ok,
        eligible_pairs=counts, matching_pairs=hits, cancel_gap_share=ratio))
    return panel, stage


def parquet_bytes(panel):
    buffer = io.BytesIO()
    panel.to_parquet(buffer, index=False, compression='zstd')
    return buffer.getvalue()


def validate_checkpoint(root, identity):
    receipt = json.loads((root / 'checkpoint.json').read_bytes())
    if receipt['identity'] != identity:
        raise ValueError('R06 checkpoint identity differs')
    path = root / 'full.parquet'
    expected = receipt['output']
    if path.stat().st_size != expected['bytes'] or expected['bytes'] > 2**20:
        raise ValueError('R06 checkpoint panel size differs')
    body = path.read_bytes()
    if sha256(body).hexdigest() != expected['sha256']:
        raise ValueError('R06 checkpoint panel hash differs')
    frame = pd.read_parquet(io.BytesIO(body))
    if (len(frame) != expected['rows'] or set(frame['code']) != set(identity['codes'])
            or set(frame['date']) != {identity['day']}
            or frame.duplicated(['date', 'market', 'code', 'cutoff', 'width_minutes']).any()):
        raise ValueError('R06 checkpoint panel coverage differs')
    return receipt


def run_day(root, identity):
    day = identity['day']
    ledger = Timings()
    if (root / 'checkpoint.json').is_file():
        receipt = ledger('resume_validate', validate_checkpoint, root, identity)
        return dict(day=day, reused=True, sql_queries=0,
                    timings=ledger.stages, verified_bytes=receipt['output']['bytes'])

    event_io, quote_io = [], Counter()
    raw = ledger('read_events', query_events, day, event_io)
    intervals = [(570*MINUTE, 690*MINUTE), (780*MINUTE, 897*MINUTE)]
    snapshots = ledger('read_heartbeat', lambda: dict(query(day, CODES, intervals, quote_io,
                                                             columns=SNAPSHOT_COLUMNS)))
    if set(raw) != set(CODES) or set(snapshots) - set(CODES):
        raise ValueError('R06 input stock coverage differs')
    panels, stocks = zip(*(analyze(raw[code], snapshots.get(
        code, pd.DataFrame(columns=SNAPSHOT_COLUMNS))) for code in CODES), strict=True)
    panel = ledger('assemble', pd.concat, panels)
    modes = dict(anchor=(panel.cutoff == day+' 09:35:00') & panel.width_minutes.eq(5),
                 early=panel.cutoff <= day+' 10:30:00')
    sizes = {}
    for name, mask in modes.items():
        sizes[name] = len(ledger('encode_'+name, parquet_bytes, panel.loc[mask]))
    full = ledger('encode_full', parquet_bytes, panel)
    ledger('write_readback_full', durable_bytes, root / 'full.parquet', full)
    receipt = dict(identity=identity, output=dict(bytes=len(full), rows=len(panel),
        sha256=sha256(full).hexdigest()), example_encoded_bytes=sizes,
        timings=ledger.stages, event_queries=event_io, heartbeat_queries=dict(quote_io),
        stocks=stocks, peak_python_rss_bytes=process_peak_rss_bytes())
    ledger('commit_checkpoint', durable_json, root / 'checkpoint.json', receipt)
    ledger('validate_new_checkpoint', validate_checkpoint, root, identity)
    return dict(day=day, reused=False, timings=ledger.stages, verified_bytes=len(full))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--control', required=True, type=Path)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--days', required=True, nargs='+', choices=DAYS)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.revision or len(set(args.days)) != len(args.days):
        parser.error('revision or date identity differs')
    for day in args.days:
        identity = dict(schema=SCHEMA, day=day, revision=revision, codes=list(CODES))
        print(json.dumps(run_day(args.control / day, identity), allow_nan=False), flush=True)


if __name__ == '__main__':
    main()
