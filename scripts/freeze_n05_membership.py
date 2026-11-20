"""Freeze effective-date component histories for the R01 evaluation calendar."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter
from hashlib import sha256
import json
import lzma
import os
from pathlib import Path
import sys
import time

from audit_base_position_events import load_sources
from probe_baseline_base_position import outside_window


INDEXES = {'csi500': '000905.XSHG', 'csi1000': '000852.XSHG',
           'csi2000': '932000.INDX', 'cni2000': '399303.XSHE'}
START, END = '2024-07-01', '2026-10-30'
SCHEMA = 'n05-effective-membership-v1'
EXPECTED = {'csi500': 500, 'csi1000': 1000, 'cni2000': 2000}


def expand(snapshots, dates):
    stamps = sorted(snapshots)
    if not stamps or stamps[0] > dates[0]:
        raise ValueError('Missing start-of-period constituent set')
    return {day: snapshots[stamps[bisect_right(stamps, day) - 1]] for day in dates}


def compact(snapshots):
    result, prior = {}, None
    for day, members in sorted(snapshots.items()):
        if members != prior:
            result[day] = members
            prior = members
    return result


def checked_members(values):
    if (not values or len(set(values)) != len(values)
            or any(len(code) != 11 or not code[:6].isdigit() or code[6] != '.' for code in values)):
        raise ValueError('Invalid constituent population')
    return sorted(values)


def csi2000_calendar():
    rows, _ = load_sources()
    reference = {r['date']: checked_members(r['members']) for r in rows if START <= r['date'] <= END}
    dates = sorted(reference)
    if len(dates) != 566 or dates[0] != START or dates[-1] != END:
        raise ValueError('R01 calendar differs')
    return dates, reference


def freeze(client, dates, reference):
    import pandas as pd

    snapshots, lineage, requests = {'csi2000': compact(reference)}, {}, []
    months = sorted({day[:7] for day in dates})
    for pool, expected in EXPECTED.items():
        events, changes = {}, {}
        span = min(3, 80_000 // (31 * expected))
        for offset in range(0, len(months), span):
            chunk = set(months[offset:offset + span])
            days = [day for day in dates if day[:7] in chunk]
            start, end = days[0], days[-1]
            outside_window(False)
            begun = time.monotonic()
            result = client.index_components(INDEXES[pool], start_date=start, end_date=end,
                                             return_create_tm=True)
            if not isinstance(result, dict) or not result:
                raise ValueError(f'Missing RQ component response: {pool}/{start}')
            rows = sum(len(values) for values, _ in result.values())
            if rows > 80_000:
                raise ValueError(f'RQ component request exceeds row budget: {pool}/{start}: {rows}')
            batch = {}
            for stamp, (values, stored) in sorted(result.items()):
                day = pd.Timestamp(stamp).date().isoformat()
                if not start <= day <= end or day in events:
                    raise ValueError(f'Unexpected constituent event date: {pool}/{day}')
                members = checked_members(values)
                batch[day] = (members, None if pd.isna(stored) else str(stored))
            if start not in batch:
                raise ValueError(f'RQ omitted range-start anchor: {pool}/{start}')
            encoded = json.dumps(batch, separators=(',', ':'), sort_keys=True).encode()
            if len(encoded) > 32 << 20:
                raise ValueError(f'RQ component request exceeds byte budget: {pool}/{start}')
            for day, (members, stored) in batch.items():
                events[day] = members
                changes[day] = stored
            requests.append(dict(pool=pool, start=start, end=end, rows=rows, bytes=len(encoded),
                                 sha256=sha256(encoded).hexdigest(), seconds=time.monotonic()-begun))
        daily = expand(events, dates)
        if any(not 0 < len(members) <= expected for members in daily.values()):
            raise ValueError(f'Unexpected constituent count: {pool}')
        snapshots[pool] = compact(daily)
        lineage[pool] = {day: changes[day] for day in snapshots[pool]}
    return dict(schema=SCHEMA, dates=dates, indexes=INDEXES, effective_sets=snapshots,
                rq_create_time=lineage, requests=requests,
                daily_sizes={key: dict(sorted(Counter(map(len, expand(rows, dates).values())).items()))
                             for key, rows in snapshots.items()}, rqdatac=client.__version__)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    outside_window(False)
    os.environ['RQDATAC_CONF'] = json.load(sys.stdin)['rqdatac_conf']
    import rqdatac

    dates, reference = csi2000_calendar()
    rqdatac.init()
    result = freeze(rqdatac, dates, reference)
    content = lzma.compress(json.dumps(result, sort_keys=True, separators=(',', ':')).encode())
    with args.output.open('xb') as handle:
        handle.write(content)
    print(json.dumps(dict(path=str(args.output), sha256=sha256(content).hexdigest(), bytes=len(content),
                          daily_sizes=result['daily_sizes'], rqdatac=result['rqdatac'],
                          requests=len(result['requests']))))


if __name__ == '__main__':
    main()
