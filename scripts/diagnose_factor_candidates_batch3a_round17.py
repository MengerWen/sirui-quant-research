"""Diagnose signed INSTABILITY gaps without producing candidate values."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO/'因子/algobench/src'), str(REPO/'lv2_snapshot_workspace/src')]
import numpy as np
import pandas as pd
import factor_candidates_batch3a as math3
from algobench.durable_control import durable_json

BOOK = tuple(f'{s}_{k}_{i}' for s in ('bid', 'ask') for k in ('price', 'qty') for i in range(1, 6))


def sample_sql(spec, rules):
    """Use the gateway's second-resolution contract with an inclusive 09:25 frame."""
    from snapshot.external_snapshot import event_time_sql
    sql = event_time_sql(spec, rules)
    for hours in set(rules.values()):
        last = pd.Timestamp(spec.date+' 09:25:00')+pd.Timedelta(hours=hours)
        end = last+pd.Timedelta(seconds=1)
        sql = sql.replace("source_event_time < '"+str(end)+"'", "source_event_time <= '"+str(last)+"'")
    return sql


def diagnose(frame, day):
    f = math3.canonical(frame, day, '09:15:00', '09:25:00.000001')
    valid = f.loc[f.source_event_time.lt(pd.Timestamp(day+' 09:25'))]
    valid = valid.loc[math3.auction_valid(valid)]
    _, ok = math3.grid(valid, day, '09:20:00', 5, 60, 15, strict=True)
    good = np.flatnonzero(ok)
    gap_missing = bool(len(good) >= 2 and np.diff(good).max()*5 > 15)
    gaps = []
    # Compare consecutive published frames, including invalid auction quotes.
    for i in range(1, len(f)):
        a, b = f.iloc[i-1], f.iloc[i]
        seconds = (b.source_event_time-a.source_event_time).total_seconds()
        if seconds <= 15:
            continue
        missing = [c for c in BOOK if pd.isna(a[c]) or pd.isna(b[c])]
        differences = {c: [None if pd.isna(a[c]) else float(a[c]),
                           None if pd.isna(b[c]) else float(b[c])]
                       for c in BOOK if not ((pd.isna(a[c]) and pd.isna(b[c])) or a[c] == b[c])}
        gaps.append(dict(before=str(a.source_event_time), after=str(b.source_event_time),
                         seconds=seconds, fully_identical=not missing and not differences,
                         unknown_fields=missing, differences=differences))
    return dict(coverage_below_80=bool(ok.sum() < 48), grid_gap_above_15=gap_missing,
                valid_grid_points=int(ok.sum()), tail_below_10=bool(ok[-12:].sum() < 10),
                tail_valid_points=int(ok[-12:].sum()), gaps=gaps)


def select_samples(frame):
    f = frame.copy()
    f['market'] = np.where(f.code.astype(str).str[:1].isin(['5', '6', '9']), 'sse', 'szse')
    f['year'] = f.date.astype(str).str[:4]
    candidates = f.loc[f.wiggle.isna() & f.auction_valid.ge(48)].sort_values(['date', 'code'])
    samples = []
    for market in ('sse', 'szse'):
        chosen = []
        for year, count in [('2024', 4), ('2025', 3), ('2026', 3)]:
            part = candidates.loc[candidates.market.eq(market) & candidates.year.eq(year)].head(count)
            if len(part) != count:
                raise ValueError('not enough signed gap-only sample candidates: '+market+'/'+year)
            chosen.extend(dict(date=str(r.date), code=str(r.code).zfill(6), market=market,
                               signed_valid_grid_points=int(r.auction_valid)) for r in part.itertuples())
        samples.extend(chosen)
    return samples


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--inputs', type=Path, required=True)
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--revision', required=True)
    a = p.parse_args()
    from sirui_trading_window import BEIJING, seconds_until_allowed
    from snapshot.external_snapshot import external_gateway
    from snapshot import io as gateway
    from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
    from snapshot.query_plan import QueryPlan
    from algobench.factor_candidates_gap import normalized_snapshots
    import pyarrow as pa
    if os.getuid() != 1005 or Path.home() != Path('/home/wenjie'):
        raise ValueError('wenjie account required')
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() != a.revision:
        raise ValueError('executing revision differs')
    if seconds_until_allowed(datetime.now(BEIJING)):
        raise ValueError('protected trading window')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    document = json.loads(a.inputs.read_text())
    frames, clock = [], None
    for row in document['files']:
        raw = Path(row['target']).read_bytes()
        if len(raw) != row['bytes'] or hashlib.sha256(raw).hexdigest() != row['sha256']:
            raise ValueError('transferred signed input differs: '+row['target'])
        if row['kind'] == 'clock':
            clock = json.loads(raw)
        else:
            frames.append(pd.read_parquet(row['target']))
    if not clock or not clock['complete']:
        raise ValueError('signed clock map required')
    rules = clock['rules']
    signed = pd.concat(frames, ignore_index=True)
    samples = select_samples(signed)
    a.root.mkdir(parents=True, exist_ok=True)
    if (a.root/'query-intents.json').exists():
        raise ValueError('query intents already exist; do not repeat the 20-query budget')
    intents, results = [], []
    started, tick = datetime.now(BEIJING).isoformat(), time.perf_counter()
    for item in samples:
        day, code = item['date'], item['code']
        with external_gateway(day, math3.COLUMNS, history=False, date_column='date', physical={}, clock_rules=rules):
            plan = QueryPlan.for_research(day, [code], tables=('snapshot',),
                columns_by_table={'snapshot': math3.COLUMNS},
                data_time_intervals_by_table={'snapshot': (DataTimeInterval(day+' 09:15:00', day+' 09:25:01'),)},
                code_range_page_size=1, adaptive_page_size=False)
            spec = plan.code_range_spec('snapshot', [code])
            sql = sample_sql(spec, rules)
            intents.append(dict(**item, sql=sql, query_number=len(intents)+1))
            if len(intents) > 20:
                raise ValueError('query budget exceeded')
            durable_json(a.root/'query-intents.json', dict(intents=intents))
            metrics = StreamMetrics()
            with patch.object(gateway, 'build_select_sql', lambda current: sample_sql(current, rules)):
                parts = load_table_code_range(spec, arrow_threads=1, metrics=metrics)
        if metrics.query_count != 1:
            raise ValueError('single-code page used more than one query')
        raw = pd.concat(parts.values(), ignore_index=True) if parts else pd.DataFrame(columns=math3.COLUMNS)
        normalized = normalized_snapshots(raw, rules)
        result = diagnose(normalized, day)
        if not result['grid_gap_above_15'] or result['valid_grid_points'] != item['signed_valid_grid_points']:
            raise ValueError('current snapshot does not reproduce the signed gap eligibility')
        gaps = result.pop('gaps')
        results.append(dict(**item, **result, query=asdict(metrics), gap_count=len(gaps),
            identical_gaps=sum(x['fully_identical'] for x in gaps),
            unknown_gaps=sum(bool(x['unknown_fields']) for x in gaps),
            different_examples=[x for x in gaps if x['differences']][:3]))
        proof = dict(schema='batch3a-round17-instability-diagnosis-v1', revision=a.revision,
            started=started, updated=datetime.now(BEIJING).isoformat(), elapsed_seconds=time.perf_counter()-tick,
            complete=len(results)==20, queries=sum(r['query']['query_count'] for r in results),
            reason_scope='20 purposively selected signed gap-only stock-days; no population inference',
            history_denominator_reason=None, history_reason_note='daily primitives retired; historical denominator is not reconstructable from selected days',
            inputs=document, samples=results, raw_snapshots_persisted=False, candidate_values_recomputed=False)
        durable_json(a.root/'diagnosis.json', proof)
        print(json.dumps(dict(completed=len(results), date=day, code=code, gaps=len(gaps))), flush=True)
        del parts, raw, normalized


if __name__ == '__main__':
    main()
