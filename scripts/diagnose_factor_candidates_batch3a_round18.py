"""Record every auction gap and frame cadence for thirty signed stock-days."""
from __future__ import annotations

import argparse
from collections import Counter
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

import diagnose_factor_candidates_batch3a_round17 as previous
import factor_candidates_batch3a as math3
import numpy as np
import pandas as pd
from algobench.durable_control import durable_json

REPO = previous.REPO
DIAGNOSTIC_DAYS = ('2024-08-13', '2025-03-18', '2025-08-26', '2026-01-14')


def distribution(values):
    counts = Counter(float(x) for x in values)
    return [dict(seconds=k, count=counts[k]) for k in sorted(counts)]


def cadence(frame, day):
    """Partition within-segment intervals; keep boundary crossings explicit."""
    f = math3.canonical(frame, day, '09:15:00', '09:25:00.000001')
    stamps = f.source_event_time.to_list()
    split, end = pd.Timestamp(day+' 09:20'), pd.Timestamp(day+' 09:25')
    values, before, after, crossings = [], [], [], []
    for a, b in zip(stamps, stamps[1:]):
        seconds = (b-a).total_seconds()
        values.append(seconds)
        if b < split:
            before.append(seconds)
        elif a >= split and b < end:
            after.append(seconds)
        else:
            crossings.append(dict(before=str(a), after=str(b), seconds=seconds))
    counts = Counter(values)
    maximum = max(counts.values(), default=0)
    return dict(frames=len(f), intervals=len(values), before_0920=distribution(before),
                grid_0920_0925=distribution(after), boundary_intervals=crossings,
                modes=sorted(k for k,v in counts.items() if v == maximum),
                maximum_seconds=max(values, default=None), all_intervals=distribution(values))


def describe(frame, day):
    result = previous.diagnose(frame, day)
    left, right = pd.Timestamp(day+' 09:20'), pd.Timestamp(day+' 09:25')
    for gap in result['gaps']:
        a, b = pd.Timestamp(gap['before']), pd.Timestamp(gap['after'])
        gap['overlaps_grid'] = bool(b > left and a < right)
        gap['overlap_seconds'] = max(0., (min(b,right)-max(a,left)).total_seconds())
    result['cadence'] = cadence(frame, day)
    return result


def select_controls(frames, records):
    selected = []
    record = next(r for r in records if r['variant_id']=='VAR-AUCTION-INSTABILITY-001-01')
    for market in ('sse', 'szse'):
        f = frames[market].copy()
        f['date'] = pd.to_datetime(f.date).dt.strftime('%Y-%m-%d')
        f['code'] = f.code.astype(str).str.zfill(6)
        column = record['market_columns'][market]
        f = f.loc[f.date.isin(DIAGNOSTIC_DAYS) & np.isfinite(pd.to_numeric(f[column],errors='coerce'))]
        f = f.sort_values(['date','code'])
        for year, count in (('2024',2),('2025',2),('2026',1)):
            part = f.loc[f.date.str.startswith(year)].head(count)
            if len(part) != count:
                raise ValueError('not enough signed nonmissing controls: '+market+'/'+year)
            selected.extend(dict(date=str(r['date']),code=str(r['code']),market=market,
                                 group='nonmissing_control',signed_value=float(r[column]))
                            for r in part.to_dict('records'))
    return selected


def load_samples(document):
    source = json.loads((REPO/'research/factor-candidates/reviews/2026-11-05-batch3a-acceptance-r3.json').read_text(encoding='utf-8'))
    records = source['E']['production']['manifest']['records']
    frames = dict(sse=[],szse=[])
    rules = None
    for row in document['files']:
        p = Path(row['target'])
        with p.open('rb') as stream:
            digest = hashlib.file_digest(stream,'sha256').hexdigest()
        if p.stat().st_size != row['bytes'] or digest != row['sha256']:
            raise ValueError('signed input identity differs: '+str(p))
        if row['kind'] == 'clock':
            clock = json.loads(p.read_text())
            if not clock['complete']:
                raise ValueError('incomplete clock map')
            rules = clock['rules']
        elif row['kind'] == 'signed_values':
            market = row['market']
            column = next(r for r in records if r['variant_id']=='VAR-AUCTION-INSTABILITY-001-01')['market_columns'][market]
            frames[market].append(pd.read_parquet(p,columns=['date','code',column]))
    if not rules:
        raise ValueError('signed clock map missing')
    controls = select_controls({m:pd.concat(v,ignore_index=True) for m,v in frames.items()}, records)
    original = json.loads((REPO/'research/factor-candidates/reviews/2026-11-05-batch3a-instability-diagnosis.json').read_text(encoding='utf-8'))
    samples = [dict(date=r['date'],code=r['code'],market=r['market'],group='missing_gap',
                    signed_valid_grid_points=r['signed_valid_grid_points']) for r in original['samples']]
    samples += controls
    if len(samples)!=30 or len({(r['date'],r['code']) for r in samples})!=30:
        raise ValueError('thirty distinct signed samples required')
    return samples, rules


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--inputs',type=Path,required=True)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--revision',required=True)
    a = p.parse_args()
    from sirui_trading_window import BEIJING, seconds_until_allowed
    from snapshot.external_snapshot import external_gateway
    from snapshot import io as gateway
    from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
    from snapshot.query_plan import QueryPlan
    from algobench.factor_candidates_gap import normalized_snapshots
    import pyarrow as pa
    if os.getuid()!=1005 or Path.home()!=Path('/home/wenjie'):
        raise ValueError('wenjie account required')
    if subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=a.revision:
        raise ValueError('executing revision differs')
    if seconds_until_allowed(datetime.now(BEIJING)):
        raise ValueError('protected trading window')
    pa.set_cpu_count(1); pa.set_io_thread_count(1)
    document = json.loads(a.inputs.read_text())
    samples, rules = load_samples(document)
    a.root.mkdir(parents=True,exist_ok=True)
    if (a.root/'query-intents.json').exists():
        raise ValueError('query intents exist; do not repeat a consumed query budget')
    tick = time.perf_counter()
    start = datetime.now(BEIJING).isoformat()
    intents, results = [], []
    for item in samples:
        day, code = item['date'],item['code']
        with external_gateway(day,math3.COLUMNS,history=False,date_column='date',physical={},clock_rules=rules):
            plan = QueryPlan.for_research(day,[code],tables=('snapshot',),
                columns_by_table={'snapshot':math3.COLUMNS},
                data_time_intervals_by_table={'snapshot':(DataTimeInterval(day+' 09:15:00',day+' 09:25:01'),)},
                code_range_page_size=1,adaptive_page_size=False)
            spec = plan.code_range_spec('snapshot',[code])
            if len(intents)>=30:
                raise ValueError('thirty-query budget exceeded')
            intents.append(dict(**item,query_number=len(intents)+1,sql=previous.sample_sql(spec,rules)))
            durable_json(a.root/'query-intents.json',dict(intents=intents))
            metrics = StreamMetrics()
            with patch.object(gateway,'build_select_sql',lambda current:previous.sample_sql(current,rules)):
                parts = load_table_code_range(spec,arrow_threads=1,metrics=metrics)
        if metrics.query_count!=1:
            raise ValueError('single code must use one SQL page')
        raw = pd.concat(parts.values(),ignore_index=True) if parts else pd.DataFrame(columns=math3.COLUMNS)
        normalized = normalized_snapshots(raw,rules)
        result = describe(normalized,day)
        if item['group']=='missing_gap':
            if not result['grid_gap_above_15'] or result['valid_grid_points']!=item['signed_valid_grid_points']:
                raise ValueError('signed gap sample no longer reproduces')
        elif result['coverage_below_80'] or result['grid_gap_above_15']:
            raise ValueError('signed nonmissing control does not reproduce grid validity')
        results.append(dict(**item,**result,query=asdict(metrics)))
        proof = dict(schema='batch3a-round18-instability-diagnosis-v1',revision=a.revision,
            started=start,updated=datetime.now(BEIJING).isoformat(),elapsed_seconds=time.perf_counter()-tick,
            complete=len(results)==30,queries=sum(r['query']['query_count'] for r in results),
            inputs=document,samples=results,raw_snapshots_persisted=False,candidate_values_recomputed=False,
            interval_contract='within-segment pairs have both endpoints in the half-open segment; boundary pairs are retained separately; grid overlap requires positive duration')
        durable_json(a.root/'diagnosis.json',proof)
        print(json.dumps(dict(completed=len(results),group=item['group'],date=day,code=code)),flush=True)
        del parts,raw,normalized


if __name__=='__main__':
    main()
