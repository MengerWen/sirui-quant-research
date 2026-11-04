"""V2三日窄投影实测，只保留窗口汇总和有界诊断。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import _bootstrap
import numpy as np
import pandas as pd
import psutil
import pyarrow as pa

import prepare_szse344_labels as b4
import prepare_szse344_model_inputs as sources
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.formal_factor_resources import observe_scope_resources
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_quotes import (WINDOWS, SNAPSHOT_COLUMNS, build_quote_labels,
    iter_snapshot_summaries, minute_capacity)
from algobench.ml.szse344_runtime import sha256
from cleanup_s3_retired_trials import client
from release_factor_computation_h0 import quota
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES

REPO = Path(__file__).resolve().parents[1]
TASK = 'szse344-labels-v2-20261104-01a1a0ce'
CONTROL = Path('/home/wangly/.local/state/sirui') / TASK
HOT = Path('/tmp/wangly-' + TASK)
OUTPUT = Path('/home/wangly/hdd-store/outputs/sirui') / TASK
CAPACITY_PROOF = REPO/'reports/2026-11/2026-11-03-model-szse344-u7-evidence/publication-capacity.json'
PERSISTENT_LIMIT = 32 << 20
CONTROL_LIMIT = 16 << 20
HOT_LIMIT = 256 << 20


def validate_days(days):
    if (len(days) != 3 or days != sorted(set(days))
            or [pd.Timestamp(d).year for d in days] != [2024, 2025, 2026]
            or any(pd.Timestamp(d).strftime('%Y-%m-%d') != d for d in days)):
        raise ContractError('V2只能取2024、2025、2026各一个唯一交易日')
    return days


def distribution(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if not len(values):
        return dict(n=0)
    return dict(n=len(values), mean=float(values.mean()), **dict(zip(
        ('min', 'p01', 'p05', 'p25', 'p50', 'p75', 'p95', 'p99', 'max'),
        map(float, np.quantile(values, [0, .01, .05, .25, .5, .75, .95, .99, 1])))))


class QuoteAudit:
    def __init__(self, day):
        self.day = day
        self.edges = (0., 5., 10., 20., 50., 100., np.inf)
        self.spreads = [[] for _ in self.edges[:-1]]
        self.relative = [[] for _ in self.edges[:-1]]
        self.rows = self.crossed = self.off_grid = self.retained_bytes = 0
        self.examples = []

    def consume(self, frame):
        stamps = frame.source_event_time
        keep = np.zeros(len(frame), dtype=bool)
        for start, end in WINDOWS.values():
            keep |= stamps.ge(pd.Timestamp(f'{self.day} {start}')) & stamps.lt(pd.Timestamp(f'{self.day} {end}'))
        work = frame.loc[keep]
        bid, ask = work.bid_price_1.to_numpy(), work.ask_price_1.to_numpy()
        both = (np.isfinite(bid) & (bid > 0) & work.bid_qty_1.gt(0).to_numpy()
                & np.isfinite(ask) & (ask > 0) & work.ask_qty_1.gt(0).to_numpy())
        self.rows += len(work)
        off_grid = work.source_event_time.to_numpy(dtype='datetime64[ns]').astype(np.int64) % 3_000_000_000 != 0
        crossed = both & (bid > ask)
        self.off_grid += int(off_grid.sum()); self.crossed += int(crossed.sum())
        if len(self.examples) < 20:
            for row in work.loc[off_grid | crossed].head(20-len(self.examples)).itertuples():
                self.examples.append(dict(code=row.code, anomaly='crossed_quote'
                    if row.bid_price_1 > row.ask_price_1 else 'off_grid_quote'))
        mid, spread = (bid[both]+ask[both])/2, ask[both]-bid[both]
        for i, (left, right) in enumerate(zip(self.edges, self.edges[1:])):
            selected = (mid >= left) & (mid < right)
            values = spread[selected].copy(); relative = values/mid[selected]*1e4
            self.spreads[i].append(values); self.relative[i].append(relative)
            self.retained_bytes += values.nbytes + relative.nbytes
        if self.retained_bytes > HOT_LIMIT:
            raise ContractError('价差诊断内存超过256MiB有界预算')

    def result(self):
        rows = []
        for i, (left, right) in enumerate(zip(self.edges, self.edges[1:])):
            rows.append(dict(price_band=f'[{left:g},{right:g})',
                spread_yuan=distribution(np.concatenate(self.spreads[i]) if self.spreads[i] else []),
                spread_bp=distribution(np.concatenate(self.relative[i]) if self.relative[i] else [])))
        return dict(window_snapshot_rows=self.rows, crossed_quotes=self.crossed,
                    off_grid_quotes=self.off_grid, spread_by_price=rows, examples=self.examples,
                    diagnostic_arrays_bytes=self.retained_bytes)


def capacity_projection(account, proof, *, own_budget=None):
    if account['name'] != 'wangly' or proof['account']['name'] != 'wangly':
        raise ContractError('容量凭证账户不同')
    ceiling = account['details']['quota']['quota']
    if ceiling != proof['account']['details']['quota']['quota']:
        raise ContractError('容量配额已变化，须重新对账')
    floor = proof['receiving_existing_floor'] + proof['imported_bytes'] + proof['own_kept_bytes']
    own_budget = PERSISTENT_LIMIT if own_budget is None else own_budget
    projected = (max(account['size'], floor) + proof['own_envelope_bytes']
                 + proof['other_pending_bytes'] + proof['failure_reserve_bytes'] + own_budget)
    return dict(account=account, prior_proof_sha256=sha256(CAPACITY_PROOF),
        source='committed_U7_capacity_floor_and_existing_envelopes',
        receiving_existing_floor=proof['receiving_existing_floor'], existing_floor=floor,
        other_pending_bytes=proof['other_pending_bytes'], failure_reserve_bytes=proof['failure_reserve_bytes'],
        existing_model_envelope_bytes=proof['own_envelope_bytes'], own_envelope_bytes=own_budget,
        projected_bytes=projected, admitted=projected <= ceiling)


def admission():
    resources = observe_scope_resources()
    objects = client('wangly')
    capacity = capacity_projection(objects.account(), json.loads(CAPACITY_PROOF.read_text()))
    system = quota()
    hot_fs = os.statvfs('/tmp')
    free_hot = hot_fs.f_bavail * hot_fs.f_frsize
    if (not capacity['admitted'] or system['available_bytes'] < SYSTEM_FREE_RESERVE_BYTES+CONTROL_LIMIT
            or free_hot < HOT_LIMIT):
        raise ContractError('V2容量准入未通过')
    return dict(resources=resources, capacity=capacity, system_quota=system,
                hot_available_bytes=free_hot, hot_limit_bytes=HOT_LIMIT,
                utc=datetime.now(timezone.utc).isoformat())


class Monitor:
    def __init__(self):
        self.scope = Path(observe_scope_resources()['scope'])
        self.stop = threading.Event()
        self.samples = []
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def sample(self):
        cpu = dict(line.split() for line in (self.scope/'cpu.stat').read_text().splitlines())
        external = []
        for process in psutil.process_iter(['pid', 'name', 'uids', 'cpu_times']):
            try:
                if process.info['uids'].real != os.getuid():
                    continue
                cgroup = Path(f'/proc/{process.pid}/cgroup').read_text()
                if str(self.scope).removeprefix('/sys/fs/cgroup') not in cgroup and process.info['name'].startswith(('python', 'mysql')):
                    if any(TASK in value for value in process.cmdline()):
                        continue
                    external.append(dict(pid=process.pid, name=process.info['name'],
                                         cpu_seconds=sum(process.info['cpu_times'][:2])))
            except (ProcessLookupError, FileNotFoundError, PermissionError, psutil.NoSuchProcess):
                continue
        row = dict(monotonic=time.monotonic(), cpu_seconds=int(cpu['usage_usec'])/1e6,
            memory_current_bytes=int((self.scope/'memory.current').read_text()),
            memory_peak_bytes=int((self.scope/'memory.peak').read_text()), external_tasks=external,
            memory_events=dict((k, int(v)) for k, v in (line.split() for line in (self.scope/'memory.events').read_text().splitlines())))
        self.samples.append(row)
        with (CONTROL/'resources.jsonl').open('a') as stream:
            stream.write(json.dumps(row)+'\n')
        return row

    def watch(self):
        while not self.stop.wait(10):
            self.sample()


def read_b4_json(relative, expected=None):
    document, digest = ObjectPublication.for_path(sources.OUTPUT).read_json(sources.OUTPUT/relative, with_sha256=True)
    if expected is not None and digest != expected:
        raise ContractError('B4来源身份不同：'+relative)
    return document, digest


def publish(path):
    target = OUTPUT/path.relative_to(CONTROL)
    publication = ObjectPublication.for_path(target)
    if sum(p.stat().st_size for p in CONTROL.rglob('*') if p.is_file()) > CONTROL_LIMIT:
        raise ContractError('V2控制材料超过16MiB')
    objects = client('wangly'); key = target.relative_to('/home/wangly/hdd-store').as_posix()
    if not objects.absent(key):
        raise ContractError('V2输出已存在，不覆盖已签收结果')
    publication.upload(path, target)
    if publication.readback_sha256(target) != sha256(path):
        raise ContractError('V2发布完整回读不同')
    return dict(path=str(target), sha256=sha256(path), bytes=path.stat().st_size)


def load_quote_sources():
    features, features_sha = read_b4_json('features.json')
    missing_doc, missing_sha = read_b4_json('reference-supplements.json', b4.MISSING_REFERENCE_SHA)
    halt_audit, halt_sha = read_b4_json('halt-audit-v2.json')
    missing = b4.approved_missing_references(halt_audit, missing_doc)
    calendar, calendar_sha = ObjectPublication.for_path(b4.CALENDAR_ROOT).read_json(b4.CALENDAR_ROOT/'calendar.json', with_sha256=True)
    if calendar_sha != b4.CALENDAR_SHA:
        raise ContractError('B4独立交易日历不同')
    calendar = sources.unwrap(calendar)
    if isinstance(calendar, dict):
        calendar = calendar['dates']
    l1_manifest, l1_sha = ObjectPublication.for_path(sources.L1_ROOT).read_json(sources.L1_ROOT/'manifest.json', with_sha256=True)
    if l1_sha != sources.L1_MANIFEST_SHA or not l1_manifest['complete']:
        raise ContractError('B4 L1签收不同')
    return dict(features=features, missing=missing, calendar=calendar, l1_manifest=l1_manifest,
        identity=dict(features_sha256=features_sha, missing_sha256=missing_sha, halt_audit_sha256=halt_sha,
                      calendar_sha256=calendar_sha, l1_sha256=l1_sha))


def prepare_quote_day(day, context):
    if day not in set(context['calendar']) & set(context['features']['dates']):
        raise ContractError('日期不在独立交易日历与B4签收集合')
    feature = next(r for r in context['features']['days'] if r['date'] == day)
    feature_record = feature['artifacts']['features']
    codes = sources.read_frame({**feature_record, 'path':feature_record.get('persistent_path', feature_record['path'])},
                               columns=['code']).code.astype(str).tolist()
    if logical_hash(codes) != feature['code_sha256']:
        raise ContractError('B4股票池SHA不同')
    receipt, receipt_sha = read_b4_json('receipts/labels-'+day+'.json')
    month = next(r for r in context['l1_manifest']['files'] if r['month'] == day[:7])
    l1 = sources.read_frame(month); l1 = l1.loc[l1.date.eq(day)]
    names = sources.read_frame(dict(path=str(sources.OUTPUT/'names'/(day+'.parquet')), sha256=receipt['reference']['names_sha256']))
    halts = sources.read_frame(dict(path=str(sources.OUTPUT/'halts-v2'/(day+'.parquet')), sha256=receipt['reference']['halt_sha256']))
    reference = b4.reference_frame(day, l1, codes, context['calendar'], names, halts,
                                   missing=context['missing'].get(day, ()))
    return codes, reference, receipt_sha


def v2b_gate(days, baseline):
    expected = ['2024-10-08','2025-07-01','2026-06-30']
    if [r['date'] for r in days] != expected or baseline['dates'] != expected or not baseline['complete']:
        raise ContractError('V2b比较必须使用原V2三个完整日期')
    rows = []
    for row, old in zip(days, baseline['days'], strict=True):
        exhausted = all(case['start_search_complete'] and case['queried_to_0925'] for case in row['missing_start_cases'])
        limit = old['snapshot_wall_seconds']*1.5
        rows.append(dict(date=row['date'],seconds=row['snapshot_wall_seconds'],limit_seconds=limit,
            elapsed_ratio=row['snapshot_wall_seconds']/old['snapshot_wall_seconds'],
            missing_start_search_passed=exhausted,wall_passed=row['snapshot_wall_seconds']<=limit,
            remaining_missing_start_windows=len(row['missing_start_cases'])))
    return dict(passed=all(r['missing_start_search_passed'] and r['wall_passed'] for r in rows),days=rows)


def run(days):
    validate_days(days)
    if days != ['2024-10-08','2025-07-01','2026-06-30']:
        raise ContractError('V2b只授权原V2的三个交易日')
    if os.getuid() != 1007:
        raise ContractError('V2只使用总控安排的wangly')
    pa.set_cpu_count(4); pa.set_io_thread_count(1)
    started = time.monotonic()
    check = admission()
    if CONTROL.exists() or HOT.exists():
        raise ContractError('V2任务目录已存在，须核对恢复状态，不能重置')
    CONTROL.mkdir(parents=True); (HOT/'reads').mkdir(parents=True)
    durable_json(CONTROL/'admission.json', check)
    from snapshot.account_sql import account_sql_limit
    document = dict(schema='szse344-quotes-v2b-measurement-v1', dates=days, complete=False,
        purpose='three_day_0925_backtracking_and_symmetric_excess_gate', raw_snapshot_persisted=False,
        revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip(),
        interpreter=sys.executable, pandas=pd.__version__, pyarrow=pa.__version__,
        snapshot_columns=SNAPSHOT_COLUMNS, sql_concurrency=account_sql_limit(), parser_threads=4,
        extra_compute_parallelism=0, windows=WINDOWS, sources={}, days=[])
    monitor = Monitor(); monitor.sample(); monitor.thread.start()
    try:
        context = load_quote_sources()
        document['sources'].update(context['identity'])
        old_hot = sources.HOT
        sources.HOT = HOT
        for day in days:
            day_started = time.monotonic(); before = monitor.sample()
            codes, reference, receipt_sha = prepare_quote_day(day, context)
            all_reference = reference.set_index('code').reindex(codes).rename_axis('code').reset_index()
            audit = QuoteAudit(day); telemetry = []; backfill = []
            fetch_start = time.monotonic(); fetch_cpu = monitor.sample()['cpu_seconds']
            frames = list(iter_snapshot_summaries(day, codes, all_reference,
                telemetry_sink=lambda value:telemetry.append(asdict(value)), diagnostic_sink=audit.consume,
                backfill_sink=backfill.append))
            fetch_seconds = time.monotonic()-fetch_start
            fetch_cpu = monitor.sample()['cpu_seconds']-fetch_cpu
            summaries = pd.concat(frames, ignore_index=True); del frames
            bars, minute_origins = b4.minute_day(day, codes)
            capacities = minute_capacity(bars, codes, day=day); del bars
            summaries = summaries.merge(capacities, on=['date', 'code', 'window'], validate='one_to_one')
            differences = []
            for window, selected in summaries.groupby('window'):
                relative = (selected.mid_mean/selected.minute_vwap-1)*1e4
                differences.append(dict(window=window, relative_mid_minus_minute_vwap_bp=distribution(relative),
                                        absolute_difference_bp=distribution(np.abs(relative))))
            known = reference.code.tolist()
            labels = build_quote_labels(summaries.loc[summaries.code.isin(known)], reference, known, day=day)
            for frame in labels.values():
                frame['delisting'] = reference.set_index('code').delisting.reindex(frame.code).to_numpy(bool)
            labels = b4.complete_label_universe(labels, codes, day=day)
            label_audit = [dict(horizon=h, valid=int(f.label_valid.sum()), no_long=int(f.no_long.sum()),
                no_short=int(f.no_short.sum()), halted=int(f.halted.sum()),
                missing_reference=int(f.missing_reference.sum()),
                missing_quote=int(f.exclusion_reason.eq('missing_quote').sum()),
                no_limit_price=int(f.exclusion_reason.eq('no_limit_price').sum()),
                exclusions=f.loc[~f.label_valid,'exclusion_reason'].value_counts().to_dict(),
                review_required=int(f.quote_review_required.sum())) for h,f in labels.items()]
            path = CONTROL/(day+'-windows.parquet')
            summaries.to_parquet(path, index=False, compression='zstd')
            pd.testing.assert_frame_equal(pd.read_parquet(path), summaries, check_exact=True)
            artifact = publish(path)
            active = set(reference.loc[~reference.halted,'code'])
            unresolved = summaries.loc[summaries.code.isin(active) & ~summaries.start_quote_present]
            missing_start_cases = []
            for row in unresolved.itertuples():
                required = (pd.Timestamp(f'{day} {WINDOWS[row.window][0]}')-pd.Timestamp(f'{day} 09:25:00')).total_seconds()
                missing_start_cases.append(dict(code=row.code, window=row.window,
                    start_search_complete=bool(row.start_search_complete),
                    queried_to_0925=bool(row.lookback_queried_seconds>=required)))
            last = monitor.sample()
            record = dict(date=day, codes=len(codes), rows=len(summaries), quote_audit=audit.result(),
                comparisons=differences, telemetry=telemetry, snapshot_wall_seconds=fetch_seconds,
                snapshot_cpu_seconds=fetch_cpu, snapshot_effective_cores=fetch_cpu/fetch_seconds,
                day_wall_seconds=time.monotonic()-day_started, day_cpu_seconds=last['cpu_seconds']-before['cpu_seconds'],
                scope_memory_peak_bytes=last['memory_peak_bytes'], artifact=artifact, label_audit=label_audit,
                b4_receipt_sha256=receipt_sha, minute_sources=minute_origins, backfill=backfill,
                missing_start_cases=missing_start_cases,
                other_quote_cases=dict(both_missing_windows=int(summaries.both_missing_seconds.gt(0).sum()),
                    both_missing_seconds=float(summaries.both_missing_seconds.sum()),
                    uncovered_start_windows=int((summaries.uncovered_seconds.gt(0)&~summaries.missing_quote).sum()),
                    missing_windows=int(summaries.missing_quote.sum()),
                    unknown_execution_windows=int((~summaries.missing_quote & (summaries.bid_mean.isna()|summaries.ask_mean.isna())).sum())),
                maximum_snapshot_gap_seconds=float(summaries.max_gap_seconds.max()))
            document['days'].append(record)
            durable_json(CONTROL/'measurement.json', document)
            print(json.dumps(dict(event='v2_day',date=day,fetch_seconds=fetch_seconds,rows=telemetry[0]['read_rows'],
                                  missing_windows=record['other_quote_cases']['missing_windows'])), flush=True)
            del summaries, labels, audit, capacities
        sources.HOT = old_hot
        walls = np.array([r['snapshot_wall_seconds'] for r in document['days']])
        document['extrapolation'] = {str(n):dict(mean_seconds=float(walls.mean()*n),
            sampled_min_max_seconds=[float(walls.min()*n), float(walls.max()*n)],
            boundary='observed_account_shared_SQL_read_parse_and_stock_reduction_no_second_concurrency_division') for n in (425,683)}
        document['minute_import_sources'] = {k:v.identity for k,v in sources._sources.items()}
        document['wall_seconds'] = time.monotonic()-started
        baseline_path = REPO/'reports/2026-11/2026-11-04-model-szse344-labels-v2-v12-evidence/v2-measurement.json'
        if sha256(baseline_path) != 'b575c327e637caf32bc14c2bc7d505e8988eaf4065a29da417b944fe25dbbf8b':
            raise ContractError('V2b原V2计时凭证身份不同')
        document['v2b_gate'] = v2b_gate(document['days'], json.loads(baseline_path.read_text()))
        document['complete'] = True
    finally:
        monitor.stop.set(); monitor.thread.join(); monitor.sample()
        if CONTROL.exists():
            document['resource_summary'] = dict(first=monitor.samples[0], last=monitor.samples[-1], samples=len(monitor.samples),
                external_tasks_observed=any(r['external_tasks'] for r in monitor.samples))
            durable_json(CONTROL/'measurement.json', document)
    artifacts = [publish(CONTROL/'admission.json'), publish(CONTROL/'resources.jsonl'), publish(CONTROL/'measurement.json')]
    durable_json(CONTROL/'publication.json',dict(complete=True, artifacts=artifacts,
        total_retained_bytes=sum(p.stat().st_size for p in CONTROL.iterdir() if p.is_file()),
        hot_files_remaining=[str(p) for p in HOT.rglob('*') if p.is_file()]))
    publish(CONTROL/'publication.json')
    print(json.dumps(dict(event='v2_complete',control=str(CONTROL),output=str(OUTPUT),complete=document['complete'])),flush=True)


def main():
    global TASK, CONTROL, HOT, OUTPUT, PERSISTENT_LIMIT, CONTROL_LIMIT, HOT_LIMIT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--days', nargs=3, required=True)
    args = parser.parse_args()
    TASK = 'szse344-quotes-v2b-20261104-01a1a0ce'
    CONTROL = Path('/home/wangly/.local/state/sirui')/TASK
    HOT = Path('/tmp/wangly-'+TASK)
    OUTPUT = Path('/home/wangly/hdd-store/outputs/sirui')/TASK
    PERSISTENT_LIMIT, CONTROL_LIMIT, HOT_LIMIT = 64<<20, 32<<20, 512<<20
    run(args.days)


if __name__ == '__main__':
    main()
