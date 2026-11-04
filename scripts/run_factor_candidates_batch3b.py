"""Acquire signed batch3b ETF primitives and measure the full-window source gate."""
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
import time
from types import SimpleNamespace

import check_factor_candidates_batch3b as common
import run_factor_candidates_batch2 as batch2
import factor_candidates_round10_support as guard
import factor_candidates_batch3b as math3
from algobench.durable_control import durable_json
from algobench.formal.preregister import load_preregister_document
from algobench.read_cache import set_read_cache_policy, sha256_file, release_read_cache
from algobench.anchors.rqdata_fetch import _atomic_write_parquet
from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan
import pandas as pd
import pyarrow as pa

PRE = common.REPO/'PLAN/factor_preregister_candidates_batch3b_v1.yaml'
ETFS = tuple(c for c in common.ETF_CODES if c != '159915')
COLUMNS = ('code', 'channel_no', 'seq', 'data_time', 'price', 'qty', 'side')
_ROOT = None
_REVISION = None
_ARROW_THREADS = 1
_MINUTES = None
_COVERAGE = None


def lead_init(root, revision, hot):
    global _MINUTES, _COVERAGE
    from check_factor_candidates_round12 import SignedMinutes
    worker_init(root, revision, 1)
    _MINUTES = {n: SignedMinutes(n, Path(hot)/str(os.getpid())) for n in ('full', 'prior')}
    index = _MINUTES['full'].json('coverage_index.json')
    _COVERAGE = {Path(r['path']).stem: r for r in index['files']}


def lead_minute_day(day):
    wall, cpu = time.perf_counter(), time.process_time()
    identity(_REVISION)
    receipt = _ROOT/'primitives'/('stock-endpoints-'+day+'.json')
    if receipt.exists():
        row = json.loads(receipt.read_text())
        release_read_cache(receipt)
        if row['contract'] != 'batch3b-stock-endpoints-v1' or row['preregister_sha256'] != sha256_file(PRE):
            raise ValueError('stock endpoint recovery identity differs')
        batch2.base.read_checked(row['file'])
        return row
    meta = _COVERAGE[day]
    full = _MINUTES['full']
    if meta['sha256'] != full.record(meta['path'])['sha256']:
        raise ValueError('stock minute coverage identity differs')
    coverage = full.frame(meta['path'])
    eligible = coverage.loc[coverage.status.isin(['prior', 'returned'])]
    if eligible.rq_code.duplicated().any():
        raise ValueError('stock minute sources overlap')
    parts, sources = [], [full.record(meta['path'])]
    for (run, relative), rows in eligible.groupby(['run_id', 'path'], sort=True):
        source = _MINUTES['prior'] if run == _MINUTES['prior'].root.name else full
        if run != source.root.name:
            raise ValueError('stock minute producer differs')
        bars = source.frame(relative, columns=['rq_code', 'timestamp', 'close', 'volume', 'total_turnover'], codes=rows.rq_code)
        reduced = math3.minute_primitives(bars, day)
        future = bars.copy()
        suffix = pd.to_datetime(future.timestamp).ge(pd.Timestamp(day+' 09:36'))
        future.loc[suffix, ['close', 'volume', 'total_turnover']] *= 997
        pd.testing.assert_frame_equal(reduced, math3.minute_primitives(future, day), check_exact=True)
        reduced['date'], reduced['code'] = day, reduced.index
        parts.append(reduced.reset_index(drop=True))
        sources.append(source.record(relative))
        del bars, future
    if not parts:
        raise ValueError('unexpected empty signed stock-minute coverage: '+day)
    result = pd.concat(parts, ignore_index=True)
    if result.code.duplicated().any():
        raise ValueError('duplicate stock endpoint identity')
    output = receipt.with_suffix('.parquet')
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError('unsigned endpoint payload requires reconciliation')
    _atomic_write_parquet(result, output, compression='zstd')
    pd.testing.assert_frame_equal(result, pd.read_parquet(output))
    release_read_cache(output)
    file = dict(path=str(output), sha256=sha256_file(output), bytes=output.stat().st_size, rows=len(result))
    row = dict(contract='batch3b-stock-endpoints-v1', date=day, revision=_REVISION,
        preregister_sha256=sha256_file(PRE), file=file, sources=sources,
        source_bytes=sum(r['bytes'] for r in sources), source_imports={k:v.identity for k,v in _MINUTES.items()},
        wall_seconds=time.perf_counter()-wall, cpu_seconds=time.process_time()-cpu,
        suffix_after_0935_unchanged=True, at=common.moment().isoformat())
    durable_json(receipt, row)
    batch2.native_readback(_ROOT, [file, dict(path=str(receipt), sha256=sha256_file(receipt))])
    return row


def registered(path=PRE):
    path = Path(path)
    pre = load_preregister_document(path)
    if path != PRE:
        original = subprocess.check_output(['git', 'show', 'HEAD:PLAN/factor_preregister_candidates_batch3b_v1.yaml'],
                                           cwd=common.REPO)
        if PRE.read_bytes().replace(b'\r\n',b'\n') != original:
            raise ValueError('original batch3b registry content differs from its Git blob')
        expected = {'VAR-EVENT-AGE-001-01', 'VAR-EVENT-CONGESTION-001-01', 'VAR-EVENT-CONGESTION-001-02'}
        if (pre.get('replaces_registry') != 'PLAN/factor_preregister_candidates_batch3b_v1.yaml'
                or pre.get('replaces_registry_sha256') != hashlib.sha256(original).hexdigest()
                or pre.get('classification_policy') != 'round15_title'
                or {r['variant_id'] for r in pre['records']} != expected or len(pre['records']) != 3):
            raise ValueError('round15 EVENT replacement identity differs')
        relative = path.resolve().relative_to(common.REPO.resolve()).as_posix()
        frozen = subprocess.check_output(['git', 'log', '-1', '--format=%H', '--', relative],
                                         cwd=common.REPO, text=True).splitlines()
        if len(frozen) != 1:
            raise ValueError('supplement must have a committed version')
        frozen = frozen[0]
        import yaml
        registry_blob = subprocess.check_output(['git', 'show', frozen+':'+relative], cwd=common.REPO)
        if hashlib.sha256(registry_blob).hexdigest() != sha256_file(path):
            raise ValueError('committed supplement bytes differ')
        for record in pre['records']:
            family = record['source_family']
            blob = subprocess.check_output(['git', 'show', frozen+':'+family['path']], cwd=common.REPO)
            if hashlib.sha256(blob).hexdigest() != family['sha256']:
                raise ValueError('supplement family identity differs')
            variant = next(v for v in yaml.safe_load(blob)['variants'] if v['variant_id'] == record['variant_id'])
            if not record['definition'].startswith(variant['definition']):
                raise ValueError('supplement variant definition differs')
        return pre
    frozen = pre['input_versions']['catalog']['git_revision']
    for record in pre['records']:
        source = record['source_family']
        blob = subprocess.check_output(['git', 'show', frozen+':'+source['path']], cwd=common.REPO)
        if hashlib.sha256(blob).hexdigest() != source['sha256']:
            raise ValueError('frozen batch3b family definition differs')
    if len(pre['records']) != 9:
        raise ValueError('nine registered variants required')
    return pre


def select_dates(amount):
    cold = amount.loc[~amount.index.isin(['2023-08-31', '2026-07-03', '2026-07-06'])]
    ordered = cold.sort_values(kind='stable')
    candidates = [ordered.index[-1], ordered.index[0], ordered.index[len(ordered)//2],
                  '2026-10-22', '2026-10-29', *ordered.index[::-1]]
    chosen = list(dict.fromkeys(d for d in candidates if d in cold.index))[:5]
    if len(chosen) != 5 or cold.idxmax() not in chosen:
        raise ValueError('five full-window source dates including the maximum are required')
    return chosen


def inputs():
    raw, days = batch2.base.load_inputs(SimpleNamespace(root=guard.RAW))
    pool = batch2.base.lifecycle_grid(raw, days)
    pool = batch2.attach_market(pool.loc[pool.pool].copy())
    formal = pool.loc[pool.date.ge('2024-01-02')]
    if len(days) != 764 or formal.date.nunique() != 683 or len(formal) != 3517578:
        raise ValueError('signed research universe differs')
    return raw, days, pool


def identity(revision):
    guard.identity(revision)
    peers = guard.scopes()
    group = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    if sum(p['cpu'] for p in peers) > 16 or not any(p['group'] == group for p in peers):
        raise ValueError('account aggregate and guarded execution required')
    return peers


def worker_init(root, revision, arrow_threads):
    global _ROOT, _REVISION, _ARROW_THREADS
    _ROOT, _REVISION, _ARROW_THREADS = Path(root), revision, arrow_threads
    pa.set_cpu_count(arrow_threads)
    pa.set_io_thread_count(1)
    set_read_cache_policy(drop_cache=True)


def query_etf_trade(day, etf, revision, journal_path, *, arrow_threads=1,
                    identity_check=None, clock_offset_hours=0):
    """Use one daily gateway query and retain its attempt even if validation fails."""
    (identity_check or identity)(revision)
    if clock_offset_hours not in (0, 8):
        raise ValueError('ETF clock offset requires the verified zero/eight-hour source rule')
    if journal_path.exists():
        journal=json.loads(journal_path.read_text())
        release_read_cache(journal_path)
    else:
        journal=dict(date=day,attempts=[])
    metrics = StreamMetrics()
    start = pd.Timestamp(day+' 09:30:00') + pd.Timedelta(hours=clock_offset_hours)
    end = pd.Timestamp(day+' 09:35:00') + pd.Timedelta(hours=clock_offset_hours)
    plan = QueryPlan.for_research(day, [etf], tables=('trade',), columns_by_table={'trade': COLUMNS},
        data_time_intervals_by_table={'trade': (DataTimeInterval(str(start), str(end)),)})
    entry=dict(etf=etf,revision=revision,clock_offset_hours=clock_offset_hours,
               started_at=common.moment().isoformat(),status='started')
    journal['attempts'].append(entry);durable_json(journal_path,journal)
    try:
        pages = load_table_code_range(plan.code_range_spec('trade', [etf]), arrow_threads=arrow_threads,
            max_rows=1000000, max_bytes=64 << 20, query_timeout_seconds=90, metrics=metrics)
        entry['status']='returned'
    except Exception as exc:
        entry.update(status='query_failed',error_type=type(exc).__name__)
        raise
    finally:
        entry.update(completed_at=common.moment().isoformat(),telemetry=asdict(metrics))
        durable_json(journal_path,journal);release_read_cache(journal_path)
    frame = pd.concat(pages.values(), ignore_index=True) if pages else pd.DataFrame(columns=COLUMNS)
    if clock_offset_hours and not frame.empty:
        frame['data_time'] = pd.to_datetime(frame.data_time, errors='raise') - pd.Timedelta(hours=clock_offset_hours)
    return frame, metrics


def acquire(day):
    wall, cpu = time.perf_counter(), time.process_time()
    identity(_REVISION)
    receipt = _ROOT/'primitives'/('etf-'+day+'.json')
    if receipt.exists():
        row = json.loads(receipt.read_text())
        release_read_cache(receipt)
        if row['contract'] != 'batch3b-etf-flow-v1' or row['preregister_sha256'] != sha256_file(PRE):
            raise ValueError('daily ETF recovery identity differs')
        batch2.base.read_checked(row['file'])
        return row
    parts, telemetry = [], []
    journal_path=_ROOT/'progress'/('ETF-query-'+day+'.json')
    for etf in ETFS:
        frame,metrics = query_etf_trade(day,etf,_REVISION,journal_path,arrow_threads=_ARROW_THREADS)
        reduced = math3.trade_flows(frame, day, [etf]).reset_index()
        if len(frame) == 0:
            raise ValueError('unexpected empty ETF source window: '+day+'/'+etf)
        parts.append(reduced)
        telemetry.append(dict(etf=etf, **asdict(metrics)))
        del frame
    result = pd.concat(parts, ignore_index=True)
    result['date'] = day
    output = receipt.with_suffix('.parquet')
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError('unsigned daily ETF payload requires reconciliation')
    _atomic_write_parquet(result, output, compression='zstd')
    pd.testing.assert_frame_equal(result, pd.read_parquet(output))
    release_read_cache(output)
    file = dict(path=str(output), sha256=sha256_file(output), bytes=output.stat().st_size, rows=len(result))
    journal=json.loads(journal_path.read_text());release_read_cache(journal_path)
    row = dict(contract='batch3b-etf-flow-v1', date=day, revision=_REVISION,
        preregister_sha256=sha256_file(PRE), file=file, telemetry=telemetry,
        query_journal=dict(path=str(journal_path),sha256=sha256_file(journal_path),
                           cumulative_queries=sum(r.get('telemetry',{}).get('query_count',0) for r in journal['attempts'])),
        wall_seconds=time.perf_counter()-wall, cpu_seconds=time.process_time()-cpu,
        raw_l2_persisted=False, rows=int(result.rows.sum()), at=common.moment().isoformat())
    durable_json(receipt, row)
    batch2.native_readback(_ROOT, [file, dict(path=str(receipt), sha256=sha256_file(receipt))])
    return row


def admitted_inputs(args):
    peers = identity(args.revision)
    own = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    if len(peers) != 1 or peers[0]['group'] != own or peers[0]['cpu'] != 16:
        raise ValueError('exclusive sixteen-core source measurement required')
    registered()
    capacity = json.loads(args.capacity.read_text())
    release_read_cache(args.capacity)
    if capacity['status'] != 'capacity_facet_passed' or capacity['projected_peak_bytes'] > capacity['quota_bytes']:
        raise ValueError('full batch3b capacity envelope has not passed')
    if (common.moment()-datetime.fromisoformat(capacity['completed_at'])).total_seconds() > 7200:
        raise ValueError('capacity facet must be refreshed after two hours')
    source = json.loads((args.input_root/'downloads.json').read_text())
    release_read_cache(args.input_root/'downloads.json')
    if not source['stages'].get('weights', {}).get('complete'):
        raise ValueError('full monthly weights required before PRESSURE pilot')
    raw, days, pool = inputs()
    amount = raw.loc[raw.date.isin(days)].groupby('date').total_turnover.sum().reindex(days)
    dates = select_dates(amount)
    return raw, days, pool, dates


def pilot(args):
    raw, days, pool, dates = admitted_inputs(args)
    output = args.root/'source-gate.json'
    if output.exists():
        raise ValueError('source gate receipt is immutable')
    args.root.mkdir(parents=True, exist_ok=True)
    started, wall = common.moment().isoformat(), time.perf_counter()
    rows = []
    try:
        with ProcessPoolExecutor(max_workers=2, mp_context=mp.get_context('fork'), initializer=worker_init,
                initargs=(str(args.root), args.revision, 4)) as executor:
            for row in executor.map(acquire, dates):
                rows.append(row)
                print(json.dumps(dict(stage='ETF_source_pilot', date=row['date'], rows=row['rows'])), flush=True)
        scale = len(days)/len(dates)
        estimates = dict(two_worker_mean_seconds=sum(r['wall_seconds'] for r in rows)*scale/2,
            longest_day_seconds=max(r['wall_seconds'] for r in rows)*len(days)/2,
            sixteen_core_cpu_floor_seconds=sum(r['cpu_seconds'] for r in rows)*scale/16)
        gate = dict(status='stopped_source_floor_over_6h' if estimates['two_worker_mean_seconds'] > 21600
                    else 'remaining_end_to_end_stages_required', full_run_admitted=False,
            acquisition_estimates=estimates, source_days=rows,
            unmeasured=['history transforms', 'independent ten-prefix checks per column', 'future mutations',
                        'full correlations', 'publication and cleanup', 'LEAD signed stock-minute extraction'])
    except Exception as exc:
        gate = dict(status='blocked_source_pilot', full_run_admitted=False, error_type=type(exc).__name__,
                    error=str(exc)[:1000], source_days=rows)
        raise
    finally:
        gate.update(account='wangly', code_sha=args.revision, selected_dates=dates, started_at=started,
            completed_at=common.moment().isoformat(), wall_seconds=time.perf_counter()-wall,
            capacity_path=str(args.capacity), capacity_sha256=sha256_file(args.capacity),
            formal_rows=len(pool.loc[pool.date.ge('2024-01-02')]), research_days=len(days),
            output_role='ETF daily sufficient statistics; no final factor column accepted')
        durable_json(output, gate)
        batch2.native_readback(args.root, [dict(path=str(output), sha256=sha256_file(output))])


def lead_pilot(args):
    raw, days, pool, dates = admitted_inputs(args)
    amount = raw.loc[raw.date.ge('2024-01-02')].groupby('date').total_turnover.sum()
    dates = select_dates(amount)
    prefix = json.loads(args.prefix_result.read_text())
    release_read_cache(args.prefix_result)
    if prefix.get('status') != 'checked' or not prefix['result']['passed']:
        raise ValueError('ETF prefix check has not passed; stop ETF-LEAD only')
    ledger = json.loads((args.input_root/'downloads.json').read_text())
    release_read_cache(args.input_root/'downloads.json')
    if not ledger['stages'].get('etf_minutes', {}).get('complete'):
        raise ValueError('full ETF minutes required before LEAD pilot')
    if any(d < '2024-01-02' for d in dates):
        raise ValueError('stock-minute pilot dates must be inside the signed minute history')
    output = args.root/'lead-source-gate.json'
    if output.exists():
        raise ValueError('LEAD source gate receipt is immutable')
    args.root.mkdir(parents=True, exist_ok=True)
    args.hot.mkdir(parents=True, exist_ok=True)
    started, wall = common.moment().isoformat(), time.perf_counter()
    rows = []
    try:
        with ProcessPoolExecutor(max_workers=5, mp_context=mp.get_context('fork'), initializer=lead_init,
                initargs=(str(args.root), args.revision, str(args.hot))) as executor:
            for row in executor.map(lead_minute_day, dates):
                rows.append(row)
                print(json.dumps(dict(stage='LEAD_source_pilot', date=row['date'], rows=row['file']['rows'])), flush=True)
        elapsed = time.perf_counter()-wall
        projection = elapsed*683/len(dates)
        gate = dict(status='stopped_source_floor_over_6h' if projection > 21600 else 'remaining_end_to_end_stages_required',
            full_run_admitted=False, configured_workers=5, source_days=rows,
            full_stock_minute_acquisition_seconds=projection, measured_wall_seconds=elapsed,
            unmeasured=['ETF basket/history transforms', 'independent column prefixes', 'full correlations',
                        'publication and cleanup'], remote_storage_cache_state='unverified; unique local staging used')
    except Exception as exc:
        gate = dict(status='blocked_LEAD_source_pilot', full_run_admitted=False, error_type=type(exc).__name__,
                    error=str(exc)[:1000], source_days=rows)
        raise
    finally:
        gate.update(account='wangly', code_sha=args.revision, selected_dates=dates, started_at=started,
            completed_at=common.moment().isoformat(), wall_seconds=time.perf_counter()-wall,
            capacity_path=str(args.capacity), capacity_sha256=sha256_file(args.capacity),
            prefix_result_sha256=sha256_file(args.prefix_result),
            output_role='signed stock minute endpoints; no final factor column accepted')
        durable_json(output, gate)
        batch2.native_readback(args.root, [dict(path=str(output), sha256=sha256_file(output))])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['pilot', 'lead_pilot'])
    parser.add_argument('--revision', required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--input-root', type=Path, required=True)
    parser.add_argument('--capacity', type=Path, required=True)
    parser.add_argument('--prefix-result', type=Path)
    parser.add_argument('--hot', type=Path)
    args = parser.parse_args()
    set_read_cache_policy(drop_cache=True)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    {'pilot':pilot, 'lead_pilot':lead_pilot}[args.stage](args)
