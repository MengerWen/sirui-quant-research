"""Run a bounded Development-only H01 depth and flow sample."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from time import monotonic

import _bootstrap
import numpy as np
import pandas as pd

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.high_frequency_open_depth import depth_flow, opening_depth, residual_flow
from algobench.ml.contracts import ContractError
from baseline_fill_inputs import query
from run_baseline_fill_rules import verify_context
from sse340_sources import CALENDAR_SHA

CALENDAR = Path('/home/wangly/hdd-store/outputs/sirui/imported/wenjie/factor-candidates-reference'
                '/fc-batch1a-rq-20261102-r01/calendar.json')
CODES = ('600000', '600030', '688615')
PRICE = [f'{side}_price_{level}' for side in ('bid', 'ask') for level in range(1, 11)]
QUANTITY = [f'{side}_qty_{level}' for side in ('bid', 'ask') for level in range(1, 11)]
COLUMNS = ('code', 'source_event_time', *PRICE, *QUANTITY)
SECOND = 10**9
OPEN = (9 * 3600 + 30 * 60) * SECOND
STOP = OPEN + 5 * 60 * SECOND
DAYS = 24


def reduce_day(day, frame):
    fields = [*PRICE, *QUANTITY]
    if frame.empty:
        return np.full(10, np.nan), np.full(10, np.nan), dict(rows=0, valid_frames=0, covered_seconds=0.)
    frame = frame[['source_event_time', *fields]].copy()
    frame['source_event_time'] = pd.to_datetime(frame.source_event_time, format='mixed')
    if frame.source_event_time.isna().any() or frame.source_event_time.dt.tz is not None:
        raise ContractError('Expected the native Beijing snapshot clock')
    frame[fields] = frame[fields].apply(pd.to_numeric, errors='raise')
    frame = frame.drop_duplicates()
    conflicts = frame.source_event_time.duplicated(keep=False)
    frame.loc[conflicts, fields] = np.nan
    frame = frame.drop_duplicates('source_event_time').sort_values('source_event_time')
    window = pd.Timestamp(day).value
    depth = opening_depth(frame.source_event_time.astype('datetime64[ns]').astype(np.int64),
        frame[PRICE].to_numpy().reshape(-1, 2, 10), frame[QUANTITY].to_numpy().reshape(-1, 2, 10),
        start=window+OPEN, end=window+STOP, maximum_gap=9*SECOND)
    flow, averages = depth_flow(depth)
    return flow, averages, dict(rows=len(frame), conflicting_rows=int(conflicts.sum()),
        valid_frames=int(depth.valid.sum()), comparable_pairs=int(depth.adjacent.sum()),
        covered_seconds=float(depth.seconds.sum()), totals_available=bool(np.isfinite(flow).all()))


def run(args):
    account, control, _, _, capacity = verify_context(args, run_name='high-frequency-increment')
    if account != 'wangly':
        raise ContractError('Use the idle account for the bounded Shanghai Doris sample')
    calendar, sha = ObjectPublication.for_path(CALENDAR).read_json(CALENDAR, with_sha256=True)
    dates = [d for d in calendar['dates'] if '2024-01-02' <= d <= '2025-09-30'][:DAYS]
    if sha != CALENDAR_SHA or len(dates) != DAYS or dates[0] != '2024-01-02':
        raise ContractError('H01 Development sample calendar differs')
    started = monotonic()
    rows = {code: [] for code in CODES}
    profiles = {code: [] for code in CODES}
    costs = {}
    for day in dates:
        telemetry = Counter()
        found = dict(query(day, CODES, [(OPEN, STOP)], telemetry, columns=COLUMNS))
        if found.keys() - set(CODES):
            raise ContractError('Snapshot query returned an unregistered code')
        for code in CODES:
            flow, depths, profile = reduce_day(day, found.get(code, pd.DataFrame()))
            rows[code].append((flow, depths))
            profiles[code].append(dict(date=day, **profile))
        costs[day] = dict(telemetry)
    result = {}
    for code, daily in rows.items():
        flows, depths = (np.stack(x) for x in zip(*daily, strict=True))
        residual = residual_flow(flows, depths)
        result[code] = [
            dict(date=day, ofi_l2_to_l5=float(values[0]) if np.isfinite(values[0]) else None,
                 ofi_l6_to_l10=float(values[1]) if np.isfinite(values[1]) else None)
            for day, values in zip(dates, residual, strict=True)]
    receipt = dict(schema='high-frequency-sse-depth-development-sample-v1', source='l2.snapshot',
        revision=args.revision, account=account, dates=dates, calendar_sha256=sha, gap_seconds=9,
        capacity=capacity, profiles=profiles, residuals=result, per_day_queries=costs,
        sql_queries=sum(row.get('sql', 0) for row in costs.values()), seconds=monotonic()-started)
    durable_json(control / 'h01-development-sample.json', receipt)
    print(f'H01 Development sample finished on {len(dates)} sessions with {receipt["sql_queries"]} read queries.',
          flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    run(parser.parse_args())
