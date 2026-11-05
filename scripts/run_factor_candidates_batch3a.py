"""Admit and acquire the batch 3a daily primitives through the shared gateway."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import run_factor_candidates_gap as gap
import run_factor_candidates_batch2 as batch2
import factor_candidates_round10_support as guard
import factor_candidates_batch3a as math3
from algobench.durable_control import durable_json
from algobench.formal.preregister import load_preregister_document
from algobench.formal_exactness import frame_exactness_identity
from algobench.factor_candidates_gap import normalized_snapshots
from snapshot.account_sql import account_sql_limit
from snapshot.external_snapshot import external_gateway
from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan
from sirui_trading_window import BEIJING
import numpy as np
import pandas as pd
import pyarrow as pa

base = batch2.base
PRE = base.REPO/'PLAN/factor_preregister_candidates_batch3a_v1.yaml'
CLOCK_ROOT = guard.ROOT/'batch1a/fc-batch1a-20261102-r02'
CLOCK_SHA = 'c3a6769982316c6ea8b5326acf013beb2080de96712174a875afa6f5fe4258c7'
_POOL = _RAW = _HOT = _OUT = _MINUTES = _COVERAGE = None
MAX_NORMALIZED_PAGE_BYTES = 512 << 20


class _NormalizedPageBudgetExceeded(ValueError):
    pass


def frozen_registry():
    pre = load_preregister_document(PRE)
    for r in pre['records']:
        # Git blob bytes are the preregistration's explicit hash scope.
        blob = subprocess.check_output(['git', 'show', 'HEAD:'+r['source_family']['path']], cwd=base.REPO)
        if hashlib.sha256(blob).hexdigest() != r['source_family']['sha256']:
            raise ValueError('frozen family blob differs: '+r['family_id'])
    if len(pre['records']) != 39:
        raise ValueError('batch 3a requires exactly 39 registered variants')
    return pre


def select_dates(amount):
    """Cold full windows, stratified by signed full-day turnover, including the maximum."""
    excluded = {'2026-06-30', '2026-10-30', '2026-07-03', '2026-07-06'}
    cold = amount.loc[~amount.index.isin(excluded)].sort_values(kind='stable')
    shift = cold.loc[cold.index.isin(['2026-10-22', '2026-10-23', '2026-10-28', '2026-10-29'])]
    chosen = [cold.index[0], cold.index[len(cold)//2], cold.index[int((len(cold)-1)*.9)],
              cold.index[-1], shift.idxmax()]
    if len(set(chosen)) != 5:
        for day in cold.index[::-1]:
            if len(set(chosen)) == 5: break
            if day not in chosen: chosen.append(day)
        chosen = list(dict.fromkeys(chosen))[:5]
    if len(chosen) != 5 or amount.idxmax() not in chosen:
        raise ValueError('five cold strata cannot include the global turnover maximum')
    return chosen


def preflight(args):
    guard.identity(args.revision)
    peers = guard.scopes()
    if peers:
        raise ValueError('wait for existing account scopes, including exclusive model measurements')
    pre = frozen_registry()
    metadata = batch2.batch2_metadata()
    if any(r['status'] != 'signed_metadata_verified' for r in metadata):
        raise ValueError('signed source metadata admission failed')
    storage = batch2.capacity_admission(args.hot)
    extra = (3 << 30)+(64 << 20)
    if storage['projected_bytes']+extra > int(storage['account']['details']['quota']['quota']):
        raise ValueError('batch 3a S3 peak exceeds account quota')
    quota = subprocess.check_output(['quota', '-w'], text=True)
    q = next(x.split() for x in quota.splitlines() if '/dev/' in x)
    remaining = (int(q[3])-int(q[1]))*1024
    from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
    if remaining < SYSTEM_FREE_RESERVE_BYTES+(2 << 30)+(64 << 20):
        raise ValueError('batch 3a hot directory and system reserve do not fit')
    receipt = Path(sys.prefix).parent/'COMPLETE.json'
    environment = json.loads(receipt.read_text())
    if not environment['complete'] or environment['lock_sha256'] != base._sha256_file(base.REPO/'requirements/server-py314.lock'):
        raise ValueError('environment lock differs')
    schema_path = CLOCK_ROOT/'schema.json'
    schema = json.loads(schema_path.read_text())
    available = {r['Field'] for r in schema['fields']}
    if set(math3.COLUMNS)-available:
        raise ValueError('signed schema does not provide required batch 3a fields')
    if base._sha256_file(CLOCK_ROOT/'coverage/clock-map.json') != CLOCK_SHA:
        raise ValueError('signed clock map differs')
    proof = dict(status='passed', at=datetime.now(BEIJING).isoformat(), revision=args.revision, cpu=16,
        peers=peers, python=sys.executable, environment_receipt=str(receipt), environment_lock_sha256=environment['lock_sha256'],
        preregister_sha256=base._sha256_file(PRE), metadata=metadata, capacity=storage,
        projected_peak_bytes=storage['projected_bytes']+extra, additional_peak_bytes=extra,
        system_remaining_bytes=remaining, system_reserve_bytes=SYSTEM_FREE_RESERVE_BYTES,
        scale=pre['research_scope'], columns=39, schema=dict(path=str(schema_path), sha256=base._sha256_file(schema_path)),
        p10='high_price/low_price', clock_map_sha256=CLOCK_SHA,
        scientific='frozen definitions and focused numeric tests; actual opening-match comparison precedes acceptance',
        stability='bounded code pages; five complete days precede any full-period admission',
        recovery='immutable daily parquet + SHA; completed dates read back before reuse; raw snapshots not persisted',
        duration='five cold strata; acquisition lower bound is a stopping gate, never a full-run approval',
        memory=dict(account=128 << 30, guard=100 << 30, swap=0, fetch_processes=2, arrow_threads=4,
                    heavy_workers=15, native_threads=1, hot_limit=2 << 30))
    args.root.mkdir(parents=True, exist_ok=True)
    if (args.root/'preflight.json').exists():
        raise ValueError('preflight attempt is immutable')
    durable_json(args.root/'preflight.json', proof)
    print(json.dumps(dict(stage='preflight', status='passed', revision=args.revision)), flush=True)


def inputs():
    path = guard.RAW/'inputs/manifest.json'
    if base._sha256_file(path) != 'ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a':
        raise ValueError('signed 1a input manifest differs')
    raw, days = base.load_inputs(SimpleNamespace(root=guard.RAW))
    grid = base.lifecycle_grid(raw, days)
    pool = batch2.attach_market(grid.loc[grid.pool].copy())
    formal = pool.loc[pool.date.ge('2024-01-02')]
    if len(days) != 764 or len(formal) != 3517578 or formal.date.nunique() != 683:
        raise ValueError('formal or warmup universe differs')
    return raw, days, pool


def worker_init(hot, root):
    global _HOT, _OUT, _MINUTES, _COVERAGE
    _HOT, _OUT = Path(hot), Path(root)
    pa.set_cpu_count(4)
    pa.set_io_thread_count(1)
    gap.initialize_clocks(CLOCK_ROOT)
    gap._ROOT = gap._PROGRESS_ROOT = _OUT/'progress'
    _MINUTES = {name:batch2.SignedMinutes(name, _HOT/str(os.getpid())) for name in ('full', 'prior')}
    index = _MINUTES['full'].json('coverage_index.json')
    _COVERAGE = {Path(r['path']).stem:r for r in index['files']}


def minute_totals(day):
    if day not in _COVERAGE:
        return pd.DataFrame(columns=['code', 'minute_volume', 'auction_volume']), []
    source = _MINUTES['full']
    meta = _COVERAGE[day]
    if meta['sha256'] != source.record(meta['path'])['sha256']:
        raise ValueError('minute coverage identity differs')
    coverage = source.frame(meta['path'])
    eligible = coverage.loc[coverage.status.isin(['returned', 'prior'])]
    if eligible.rq_code.duplicated().any(): raise ValueError('duplicate signed minute stock-day')
    out, identities = [], [source.record(meta['path'])]
    for (run, relative), group in eligible.groupby(['run_id', 'path'], sort=True):
        origin = _MINUTES['prior'] if run == _MINUTES['prior'].root.name else source
        if run != origin.root.name: raise ValueError('unrecognized minute producer')
        f = origin.frame(relative, columns=['rq_code', 'timestamp', 'volume'], codes=group.rq_code)
        identities.append(origin.record(relative))
        for rq, part in f.groupby('rq_code', sort=False):
            stamps = pd.to_datetime(part.timestamp)
            expected = pd.date_range(day+' 09:31', periods=120, freq='min').append(pd.date_range(day+' 13:01', periods=120, freq='min'))
            if not pd.Index(stamps.sort_values()).equals(expected):
                raise ValueError('minute day is not the signed 240-label grid')
            v = pd.to_numeric(part.volume, errors='raise').to_numpy(float)
            if not np.isfinite(v).all() or (v < 0).any() or (v != np.floor(v)).any():
                raise ValueError('minute quantities are not integer shares')
            auction = float(part.loc[stamps.eq(pd.Timestamp(day+' 15:00')), 'volume'].iloc[0])
            out.append(dict(code=str(rq)[:6], minute_volume=float(v.sum()), auction_volume=auction))
    return pd.DataFrame(out, columns=['code', 'minute_volume', 'auction_volume']), identities


def acquire(day, codes, start, end, callback, *, clock_rules=None, page_consumer=None,
            before_page=None, page_failure=None, arrow_threads=4, progress=True):
    stats, outputs = [], []
    rules = dict(gap._CLOCK_OFFSETS if clock_rules is None else clock_rules)
    with external_gateway(day, math3.COLUMNS, history=False, date_column='date', physical={}, clock_rules=rules):
        plan = QueryPlan.for_research(day, codes, tables=('snapshot',), columns_by_table={'snapshot':math3.COLUMNS},
             data_time_intervals_by_table={'snapshot':(DataTimeInterval(day+' '+start, day+' '+end),)})
        for block in plan.code_range_blocks():
            offset, width = 0, 128
            while offset < len(block):
                selected = block[offset:offset+width]
                offset += len(selected)
                spec, metrics = plan.code_range_spec('snapshot', selected), StreamMetrics()
                if before_page is not None: before_page()
                started = time.perf_counter()
                def event(*, discarded=False):
                    return dict(code_range=spec.code_range, **asdict(metrics), wall_seconds=time.perf_counter()-started,
                        identity=frame_exactness_identity(raw), clock_probes=probes,
                        normalized_decoded_bytes=decoded_bytes, discarded_for_decoded_budget=discarded,
                        clock_offsets={k:gap._CLOCK_OFFSETS[k] for k in
                            (raw.source_time_basis.astype(str)+'|'+raw.run_id.astype(str)).unique()})
                try:
                    parts = load_table_code_range(spec, arrow_threads=arrow_threads, metrics=metrics)
                    raw = pd.concat(list(parts.values()), ignore_index=True) if parts else pd.DataFrame(columns=math3.COLUMNS)
                    probes = gap.verify_page_clocks(raw, day)
                    if clock_rules is not None: rules.update(gap._CLOCK_OFFSETS)
                    f = normalized_snapshots(raw, gap._CLOCK_OFFSETS)
                    decoded_bytes = int(f.memory_usage(index=True, deep=True).sum())
                    if decoded_bytes > MAX_NORMALIZED_PAGE_BYTES:
                        raise _NormalizedPageBudgetExceeded()
                    consumed = []
                    if page_consumer is not None: page_consumer(f)
                    else:
                        for code, part in f.groupby('code', sort=False):
                            consumed.append(callback(str(code), part))
                except _NormalizedPageBudgetExceeded:
                    if page_failure is not None: page_failure()
                    stats.append(event(discarded=True))
                    if len(selected) == 1:
                        raise ValueError('single-stock normalized page exceeds the 512MiB admission envelope: '
                                         + day+'/'+selected[0]+' bytes='+str(decoded_bytes)) from None
                    # 整股二分保留每股行序；先归还失败页名额，再申请子页。
                    offset -= len(selected)
                    width = max(1, len(selected)//2)
                    print(json.dumps(dict(stage='decoded_page_split',day=day,window=start,
                        code_range=spec.code_range,decoded_bytes=decoded_bytes,child_codes=width)),flush=True)
                    del parts,raw,f
                    continue
                except BaseException:
                    if page_failure is not None: page_failure()
                    raise
                outputs.extend(consumed)
                item = event()
                stats.append(item)
                if progress:
                    durable_json(_OUT/'progress'/('pages-'+str(os.getpid())+'.json'),
                        dict(date=day, start=start, end=end, pages=stats))
                print(json.dumps(dict(stage='page', day=day, window=start, rows=metrics.read_rows,
                                      seconds=item['wall_seconds'], code_range=spec.code_range)), flush=True)
                limits = [512, width*2]
                if metrics.bytes_read: limits.append(int((48 << 20)*len(selected)/metrics.bytes_read))
                if metrics.read_rows: limits.append(int(800000*len(selected)/metrics.read_rows))
                if decoded_bytes: limits.append(int(MAX_NORMALIZED_PAGE_BYTES*len(selected)/decoded_bytes))
                width = max(1, min(limits))
    return outputs, stats


def day_task(day):
    cpu, wall = time.process_time(), time.perf_counter()
    pool = _POOL.loc[_POOL.date.eq(day)].set_index('code')
    def consume(code, f):
        if code not in pool.index: raise ValueError('snapshot outside frozen pool')
        ref = pool.loc[code]
        row, arrays = math3.opening(f, day, ref.limit_down, ref.limit_up)
        # Future records must be rejected inside the production reducer, not only by SQL.
        future = f.tail(1).copy()
        future['source_event_time'] = pd.Timestamp(day+' 09:35:00')
        future.loc[:, list(math3.NUMERIC)] = 987654321.
        altered, altered_arrays = math3.opening(pd.concat([f, future], ignore_index=True), day, ref.limit_down, ref.limit_up)
        for k in row:
            if not (row[k] == altered[k] or (pd.isna(row[k]) and pd.isna(altered[k]))):
                raise ValueError('raw future perturbation changed '+k)
        for k in arrays:
            if not np.array_equal(arrays[k], altered_arrays[k]): raise ValueError('future changed breadth grid')
        row.update(date=day, code=code)
        if np.isfinite(row['auction_open']) and row['auction_open'] != ref.open:
            raise ValueError('opening match differs from signed L1: '+day+'/'+code)
        return row, arrays
    rows, events = acquire(day, sorted(pool.index), '09:15:00', '09:35:00', consume)
    if not rows: raise ValueError('unexpected empty full-market opening window')
    frame = pd.DataFrame([r[0] for r in rows])
    arrays = [r[1] for r in rows]
    bounds = dict(lower=dict(eligible=sum(a['lower_eligible'] for a in arrays),
                             valid=np.sum([a['visible']*a['lower_eligible'] for a in arrays], axis=0).tolist(),
                             blocked=np.sum([a['lower'] for a in arrays], axis=0).tolist()),
                  upper=dict(eligible=sum(a['upper_eligible'] for a in arrays),
                             valid=np.sum([a['visible']*a['upper_eligible'] for a in arrays], axis=0).tolist(),
                             blocked=np.sum([a['upper'] for a in arrays], axis=0).tolist()))
    record = base.write_frame(frame, _OUT/'primitives'/('open-'+day+'.parquet'))
    result = dict(date=day, kind='opening', file=record, bounds=bounds, events=events,
        rows=len(frame), pool_rows=len(pool), matched=int(frame.auction_open.notna().sum()), opening_mismatches=0,
        cpu_seconds=time.process_time()-cpu, wall_seconds=time.perf_counter()-wall, raw_future_check=True)
    durable_json(_OUT/'primitives'/('open-'+day+'.json'), result)
    return result


def collect(args):
    global _POOL, _RAW
    guard.require_admission(args.root, args.revision, 16)
    _RAW, days, _POOL = inputs()
    amount = _RAW.groupby('date').total_turnover.sum(min_count=1)
    selected = select_dates(amount)
    identity = dict(preregister_sha256=base._sha256_file(PRE), reducer_sha256=base._sha256_file(Path(math3.__file__)),
                    columns=math3.COLUMNS, window=['09:15:00', '09:35:00'], workers=2, arrow_threads=4)
    frozen = dict(code_sha=args.revision, identity=identity, dates=selected,
                  turnover={d:float(amount[d]) for d in selected}, all_turnover=float(amount.sum()),
                  days=days, pool_rows=len(_POOL), started_at=datetime.now(BEIJING).isoformat())
    path = args.root/'pilot-inputs.json'
    if path.exists():
        old = json.loads(path.read_text())
        if old['identity'] != json.loads(json.dumps(identity)) or old['dates'] != selected:
            raise ValueError('pilot science/configuration differs')
        frozen = old
    else: durable_json(path, frozen)
    completed, pending = [], []
    for day in selected:
        p = args.root/'primitives'/('open-'+day+'.json')
        if p.exists():
            row = json.loads(p.read_text()); base.read_checked(row['file']); completed.append(row)
        else: pending.append(day)
    started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=2, mp_context=mp.get_context('fork'),
            initializer=worker_init, initargs=(str(args.hot), str(args.root))) as executor:
        for row in executor.map(day_task, pending):
            completed.append(row)
            durable_json(args.root/'pilot-progress.json', dict(identity=identity, days=completed,
                         cumulative_new_wall_seconds=time.perf_counter()-started))
    # This is an acquisition lower bound. A passing value requires the remaining
    # history, validation, publication and cleanup measurements before full admission.
    seconds = sum(r['wall_seconds'] for r in completed)
    cpu = sum(r['cpu_seconds'] for r in completed)
    scale = float(amount.sum()/sum(amount[d] for d in selected))
    lower = max(seconds*scale/2, cpu*scale/16)
    proof = dict(status='stopped_acquisition_lower_bound' if lower > 43200 else 'remaining_stages_required',
                 full_admission=False, five_days=completed, selected=selected, turnover_scale=scale,
                 fetch_wall_sum=seconds, cpu_seconds=cpu, measured_new_wall_seconds=time.perf_counter()-started,
                 full_acquisition_lower_bound_seconds=lower, excluded_components=['close acquisition', 'history computation',
                 'independent prefix validation', 'publication', 'readback', 'cleanup', 'failure recovery'],
                 ended_at=datetime.now(BEIJING).isoformat(), code_sha=args.revision)
    durable_json(args.root/'acquisition-gate.json', proof)
    print(json.dumps({k:v for k,v in proof.items() if k != 'five_days'}), flush=True)


def acquisition_projection(pilot, rows):
    """Report a configured acquisition floor; omitted stages cannot grant admission."""
    if len(rows) != 5 or set(r['date'] for r in rows) != set(pilot['dates']):
        raise ValueError('five completed cold dates are required')
    population = int(pilot['pool_rows'])
    observed_rows = sum(r['pool_rows'] for r in rows)
    wall = sum(r['wall_seconds'] for r in rows)
    cpu = sum(r['cpu_seconds'] for r in rows)
    scale = population/observed_rows
    fastest = min(r['wall_seconds']/r['pool_rows'] for r in rows)
    estimates = dict(stock_day_mean_seconds=wall*scale/2,
                     fastest_observed_stock_day_seconds=fastest*population/2,
                     turnover_scaled_seconds=wall*pilot['all_turnover']/sum(pilot['turnover'].values())/2,
                     compute_sixteen_core_floor_seconds=cpu*scale/16)
    gateway = sum(e['elapsed_seconds'] for r in rows for e in r['events'])
    pages = sum(e['wall_seconds'] for r in rows for e in r['events'])
    return dict(status='stopped_over_12h' if estimates['fastest_observed_stock_day_seconds'] > 43200 else 'remaining_stages_required',
        full_admission=False, acquisition_estimates=estimates,
        basis='two fixed acquisition/reduction workers; stock-day scale includes all 81 warmup dates; fastest observed per-stock-day rate is an optimistic scenario, not a statistical bound',
        unmeasured_stages=['previous-day close source', 'full history', 'independent final-column prefixes',
                           'full final-column future checks', 'final panel publication/readback', 'cleanup and failure recovery'],
        components=dict(observed_worker_wall_seconds=wall, gateway_wall_sum_seconds=gateway,
                        page_reduction_and_clock_check_wall_seconds=pages-gateway,
                        serial_identity_checkpoint_readback_seconds=wall-pages,
                        observed_cpu_seconds=cpu, full_cpu_floor_seconds=estimates['compute_sixteen_core_floor_seconds'],
                        longest_day_seconds=max(r['wall_seconds'] for r in rows),
                        ideal_two_worker_five_day_seconds=wall/2),
        stock_day_scale=scale, formal_full_period_days=764, raw_source_persisted=False)


def assess(args):
    guard.identity(args.revision)
    pilot = json.loads((args.root/'pilot-inputs.json').read_text())
    rows = [json.loads((args.root/'primitives'/('open-'+d+'.json')).read_text()) for d in pilot['dates']]
    for row in rows: base.read_checked(row['file'])
    proof = acquisition_projection(pilot, rows)
    proof.update(acquisition_revision=pilot['code_sha'], assessor_revision=args.revision,
                 at=datetime.now(BEIJING).isoformat(), per_day=[{k:v for k,v in r.items() if k not in ('events','bounds')} for r in rows])
    output = args.root/'acquisition-assessment.json'
    if output.exists(): raise ValueError('assessment receipt is immutable')
    durable_json(output, proof)
    batch2.native_readback(args.root, [r['file'] for r in rows]+[dict(path=str(output), sha256=base._sha256_file(output))])
    print(json.dumps(proof), flush=True)


def probe(args):
    """Compare the signed per-date and global clock predicates on two fixed codes."""
    guard.require_admission(args.root, args.revision, 16)
    output = args.root/'clock-predicate-probe.json'
    if output.exists(): raise ValueError('clock predicate receipt is immutable')
    gap.initialize_clocks(CLOCK_ROOT)
    day = '2026-10-23'
    rows = []
    for mode, rules in [('date', gap._CLOCK_DAY_RULES[day]), ('global', gap._CLOCK_OFFSETS)]:
        for code in ('000001', '600000'):
            with external_gateway(day, math3.COLUMNS, history=False, date_column='date', physical={}, clock_rules=rules):
                plan = QueryPlan.for_research(day, [code], tables=('snapshot',), columns_by_table={'snapshot':math3.COLUMNS},
                    data_time_intervals_by_table={'snapshot':(DataTimeInterval(day+' 09:15:00', day+' 09:35:00'),)})
                spec, metrics = plan.code_range_spec('snapshot', [code]), StreamMetrics()
                from snapshot import io as gateway
                sql = gateway.build_select_sql(spec)
                parts = load_table_code_range(spec, arrow_threads=1, metrics=metrics)
                f = pd.concat(list(parts.values()), ignore_index=True) if parts else pd.DataFrame(columns=math3.COLUMNS)
                if len(f):
                    normal = normalized_snapshots(f, gap._CLOCK_OFFSETS)
                    clocks = dict(first=str(normal.source_event_time.min()), last=str(normal.source_event_time.max()))
                else: clocks = {}
                rows.append(dict(mode=mode, code=code, sql=sql, metrics=asdict(metrics), clocks=clocks,
                                 identity=frame_exactness_identity(f)))
    durable_json(output, dict(code_sha=args.revision, date=day, query_count=4, comparisons=rows))
    print(json.dumps(dict(stage='clock_predicate_probe', results=[dict(mode=r['mode'], code=r['code'],
                     read_rows=r['metrics']['read_rows'], clocks=r['clocks']) for r in rows])), flush=True)


def closeout(args):
    """Seal a source-blocked acquisition without turning partial data into factors."""
    guard.identity(args.revision)
    output = args.root/'snapshot-stage-closeout.json'
    if output.exists(): raise ValueError('stage closeout is immutable')
    pilot = json.loads((args.root/'pilot-inputs.json').read_text())
    accepted, missing, files = [], [], []
    for day in pilot['dates']:
        p = args.root/'primitives'/('open-'+day+'.json')
        if not p.exists(): missing.append(day); continue
        row = json.loads(p.read_text())
        f = base.read_checked(row['file'])
        if len(f) != row['rows'] or f.code.duplicated().any(): raise ValueError('daily primitive keys differ')
        pages = row['events']
        accepted.append(dict(**{k:v for k,v in row.items() if k not in ('events', 'bounds')},
            read_rows=sum(e['read_rows'] for e in pages), bytes_read=sum(e['bytes_read'] for e in pages),
            query_count=sum(e['query_count'] for e in pages), gateway_seconds=sum(e['elapsed_seconds'] for e in pages),
            page_seconds=sum(e['wall_seconds'] for e in pages),
            max_query_rows=max(e['max_completed_query_rows'] for e in pages),
            max_query_bytes=max(e['max_completed_query_bytes'] for e in pages),
            primitive_missing={c:int(f[c].isna().sum()) for c in f if c not in ('date','code')}))
        files.extend([row['file'], dict(path=str(p), sha256=base._sha256_file(p))])
    probe_path = args.root.parent/'r02/clock-predicate-probe.json'
    probe_proof = json.loads(probe_path.read_text())
    blocked = [json.loads(p.read_text()) for p in (args.root/'progress').glob('pages-*.json')
               if json.loads(p.read_text())['date'] in missing]
    if missing != ['2026-10-23'] or len(blocked) != 1 or any(p['read_rows'] for p in blocked[0]['pages']):
        raise ValueError('source-blocker evidence differs')
    if any(r['metrics']['read_rows'] for r in probe_proof['comparisons']):
        raise ValueError('clock predicate comparison does not confirm empty pages')
    guards = []
    for attempt in ('r01', 'r02'):
        control = args.root.parent/attempt
        pointer = control/'guard.path'
        path = Path(pointer.read_text().strip())
        g = json.loads(path.read_text())
        guards.append(dict(path=str(path), sha256=base._sha256_file(path), content=g))
        files.append(dict(path=str(path), sha256=base._sha256_file(path)))
    if any(g['content']['exit_code'] is None for g in guards): raise ValueError('guard still running')
    wall = sum(r['wall_seconds'] for r in accepted)
    scale = pilot['pool_rows']/sum(r['pool_rows'] for r in accepted)
    proof = dict(status='blocked_unexpected_empty_source_window', full_admission=False,
        account='wangly', acquisition_revision=pilot['code_sha'], closeout_revision=args.revision,
        at=datetime.now(BEIJING).isoformat(), selected_dates=pilot['dates'], accepted_days=accepted,
        missing_dates=missing, blocked_window=['09:15:00','09:35:00'],
        blocked_pages=blocked[0]['pages'], clock_predicate_probe=dict(path=str(probe_path),
            sha256=base._sha256_file(probe_path), comparisons=probe_proof['comparisons']), guards=guards,
        scientific_scope='daily acquisition primitives only; no final variants accepted',
        indicative_four_day_projection=dict(status='not_a_completed_five_day_gate',
            two_worker_stock_day_mean_seconds=wall*scale/2,
            two_worker_fastest_stock_day_seconds=min(r['wall_seconds']/r['pool_rows'] for r in accepted)*pilot['pool_rows']/2,
            sixteen_core_cpu_floor_seconds=sum(r['cpu_seconds'] for r in accepted)*scale/16,
            full_end_to_end_seconds=None, unmeasured=['previous-day close','full history','final-column acceptance','publication','cleanup','failure recovery']),
        raw_snapshots_persisted=0, accepted_final_columns=0, published_final_panel=False,
        files=files, retained_primitive_bytes=sum(r['file']['bytes'] for r in accepted))
    durable_json(output, proof)
    batch2.native_readback(args.root, files+[dict(path=str(probe_path),sha256=base._sha256_file(probe_path)),
        dict(path=str(output),sha256=base._sha256_file(output))])
    print(json.dumps(proof), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage', choices=['preflight', 'collect', 'assess', 'probe', 'closeout'])
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--hot', type=Path, required=True)
    p.add_argument('--revision', required=True)
    a = p.parse_args()
    {'preflight':preflight, 'collect':collect, 'assess':assess, 'probe':probe, 'closeout':closeout}[a.stage](a)


if __name__ == '__main__': main()
