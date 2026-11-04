"""Diagnose the approved ETF day and acquire only the 76 missing daily primitives."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import time

import pandas as pd
import pyarrow as pa

import run_factor_candidates_batch3b as source
from algobench.audits.server_inputs import Budget, bounded_snapshot_sql
from algobench.durable_control import durable_json
from algobench.read_cache import set_read_cache_policy, sha256_file, release_read_cache
from sirui_trading_window import seconds_until_allowed
from snapshot.io import build_select_sql
from snapshot.query_plan import QueryPlan

DAY = '2026-06-30'
PROBE_CODES = ('510050', '510300')
SNAPSHOT_COLUMNS = ('code', 'source_event_time', 'source_time_basis', 'run_id', 'raw_fields_json', 'decoded_json')
KNOWN_DIRECTION_DAYS = frozenset(('2026-07-13', '2026-07-14'))
TASK_BUDGET = 16 << 20


def read_json(path):
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    release_read_cache(path)
    return value


def identity(args, revision, *, guarded=True):
    import pwd
    account = pwd.getpwuid(os.getuid()).pw_name
    if account != args.account or Path.home() != Path('/home/'+account):
        raise ValueError('approved execution account differs')
    if account == 'wangly':
        from run_factor_candidates_batch3b_compute import release_notice
        if not args.model_release_notice_at:
            raise ValueError('wait for the current V4 release notice')
        notice = release_notice(args.model_release_notice_at)
        if notice <= pd.Timestamp('2026-11-05T00:32:00+08:00').to_pydatetime():
            raise ValueError('wait for the current V4 release notice')
    expected = Path('/home/'+account+'/hdd-store/scratch/sirui/factor-candidates/round15-batch3b')
    if not args.root.is_absolute() or expected not in args.root.parents:
        raise ValueError('F output must stay in its account scratch task directory')
    actual = subprocess.check_output(['git','rev-parse','HEAD'], cwd=source.common.REPO, text=True).strip()
    if actual != revision or seconds_until_allowed(source.common.moment()):
        raise ValueError('execution revision or trading-window admission failed')
    peers = source.guard.scopes()
    if sum(r['cpu'] for r in peers) > 16:
        raise ValueError('aggregate account CPU admission failed')
    if guarded:
        group = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
        if not any(r['group'] == group and r['cpu'] == 2 for r in peers):
            raise ValueError('F requires its two-core guard')
        memory = (Path('/sys/fs/cgroup')/group.lstrip('/')/'memory.max').read_text().strip()
        if memory == 'max' or int(memory) > 20 << 30:
            raise ValueError('F guard exceeds the approved 20GiB ceiling')
    return peers


def preflight(args):
    peers = identity(args, args.revision, guarded=False)
    if peers:
        raise ValueError('wait for the account to become idle; existing scopes remain untouched')
    if args.other_growth_bytes is None or args.other_growth_bytes < 0:
        raise ValueError('current other-task pending-write budget is required')
    from cleanup_s3_retired_trials import client
    from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
    account = client(args.account).account()
    quota = int(account['details']['quota']['quota'])
    reserve = 1 << 30
    peak = int(account['size']) + args.other_growth_bytes + TASK_BUDGET + reserve
    if peak > quota:
        raise ValueError('F S3 capacity admission failed')
    result = subprocess.run(['quota','-w'],capture_output=True,text=True)
    q = next(r.split() for r in result.stdout.splitlines() if '/dev/' in r)
    remaining = (int(q[3])-int(q[1]))*1024
    if remaining < SYSTEM_FREE_RESERVE_BYTES+(128 << 20):
        raise ValueError('personal system disk reserve and checkout do not fit')
    environment = Path(os.sys.prefix).parent/'COMPLETE.json'
    env = read_json(environment)
    if not env['complete'] or env['lock_sha256'] != sha256_file(source.common.REPO/'requirements/server-py314.lock'):
        raise ValueError('locked server environment differs')
    proof = dict(status='passed',account=args.account,revision=args.revision,at=source.common.moment().isoformat(),
        peers=peers,cpu=2,guard_memory_max_bytes=2 << 30,hard_memory_ceiling_bytes=20 << 30,
        memory_basis='two 64MiB page buffers plus Arrow/Python; previous four-probe guard peak 94035968 bytes; serial F acquisition',
        current_account=account,projected_peak_bytes=peak,quota_bytes=quota,
        task_budget_bytes=TASK_BUDGET,other_growth_bytes=args.other_growth_bytes,failure_reserve_bytes=reserve,
        system_remaining_bytes=remaining,system_reserve_bytes=SYSTEM_FREE_RESERVE_BYTES,
        environment=str(environment),environment_sha256=sha256_file(environment),python=os.sys.executable,
        scientific='round15 F; unchanged pressure definitions; P07; no raw L2 persistence',
        scale=dict(missing_days=76,etfs=9,total_expected_etf_days=764*9),
        recovery='immutable per-ETF scalar receipts and per-day payloads; signed old 688 days reused on wangly',
        stability='bounded research gateway reused; new full 76-day continuity and end-to-end time measured during acquisition',
        duration='only missing days; no column/model computation on the constrained account')
    path = args.root/('preflight-'+args.attempt+'.json')
    if path.exists():
        raise ValueError('preflight attempt already exists')
    durable_json(path, proof)
    source.batch2.native_readback(args.root,[dict(path=str(path),sha256=sha256_file(path))])
    print(json.dumps(dict(stage='preflight',status='passed',path=str(path))),flush=True)


def require(args):
    identity(args,args.revision)
    proof = read_json(args.root/('preflight-'+args.attempt+'.json'))
    age = (source.common.moment()-pd.Timestamp(proof['at']).to_pydatetime()).total_seconds()
    if proof['status'] != 'passed' or proof['revision'] != args.revision or not 0 <= age <= 900:
        raise ValueError('F preflight is stale or mismatched')
    return proof


def diagnostic_sql(code):
    if code not in PROBE_CODES:
        raise ValueError('unapproved diagnostic ETF')
    plan = QueryPlan.for_research(DAY,[code],tables=('trade',),columns_by_table={'trade':source.COLUMNS})
    return build_select_sql(plan.code_range_spec('trade',[code])).rstrip().removesuffix(';')+' LIMIT 5'


def diagnose(args):
    proof = require(args)
    path = args.root/'diagnostic.json'
    if path.exists():
        raise ValueError('retain the diagnostic; do not repeat its queries')
    budget = Budget(args.root/'diagnostic-budget')
    budget.value['XSHG'].update(max_queries=3,max_bytes=3*((64 << 20)+1))
    if budget.value['XSHG']['query_count']:
        raise ValueError('diagnostic attempts already exist; stop instead of requerying')
    results = []
    wall,cpu = time.perf_counter(),time.process_time()
    for code in PROBE_CODES:
        require(args)
        frame = bounded_snapshot_sql(diagnostic_sql(code),list(source.COLUMNS),budget,
                                     stage='round15-ETF-trade-diagnostic',day=DAY)
        times = pd.to_datetime(frame.data_time,errors='raise')
        results.append(dict(code=code,rows=len(frame),first_event=None if frame.empty else str(times.min()),
            last_event=None if frame.empty else str(times.max()),source_time_basis=None,run_id=None,
            identity_fields='l2.trade research projection exposes data_time; source_time_basis/run_id are not in this projection',
            raw_rows_persisted=False))
    require(args)
    sql = (f"SELECT {','.join(SNAPSHOT_COLUMNS)} FROM l2.snapshot WHERE date = '{DAY}' "
           f"AND code >= '{PROBE_CODES[0]}' AND code <= '{PROBE_CODES[1]}' LIMIT 5")
    frame = bounded_snapshot_sql(sql,list(SNAPSHOT_COLUMNS),budget,stage='round15-ETF-snapshot-clock-context',day=DAY)
    from audit_factor_candidates_gap_coverage import clock_offset
    clocks = []
    for row in frame.to_dict('records'):
        hours,native = clock_offset(row,DAY)
        clocks.append(dict(code=row['code'],source_time_basis=row['source_time_basis'],run_id=row['run_id'],
                           snapshot_offset_hours=hours,native_clock_available=native is not None))
    absent = all(r['rows'] == 0 for r in results)
    result = dict(status='confirmed_absence_in_probed_ETFs' if absent else 'nonempty_trade_clock_requires_review',
        date=DAY,probes=results,snapshot_clock_context=clocks,
        snapshot_context_does_not_establish_trade_offset=True,
        processing='missing under the approved empty-window rule' if absent else 'stop PRESSURE; no offset inferred from snapshot',
        preflight=proof,revision=args.revision,account=args.account,at=source.common.moment().isoformat(),
        diagnostic_queries=budget.value['XSHG']['query_count'],raw_l2_persisted=False,
        wall_seconds=time.perf_counter()-wall,cpu_seconds=time.process_time()-cpu)
    durable_json(path,result)
    source.batch2.native_readback(args.root,[dict(path=str(path),sha256=sha256_file(path))])
    print(json.dumps(dict(stage='diagnostic',status=result['status'],queries=result['diagnostic_queries'])),flush=True)


def empty_stop(rows, denominator=764*9):
    empty = sum(bool(r['empty_window']) and r['date'] not in KNOWN_DIRECTION_DAYS for r in rows)
    return dict(empty_etf_days=empty,total_etf_days=denominator,rate=empty/denominator,stop=empty*20>denominator)


def missing_dates():
    old = read_json(source.common.REPO/'research/factor-candidates/reviews/2026-11-04-batch3b-acceptance.json')
    days = old['primitive_coverage']['ETF']['missing_days']
    if len(days) != 76 or days[0] != DAY:
        raise ValueError('signed prior missing-day census differs')
    return days


def acquire(args):
    require(args)
    diagnostic = read_json(args.root/'diagnostic.json')
    if diagnostic['status'] != 'confirmed_absence_in_probed_ETFs':
        raise ValueError('PRESSURE diagnosis has not established an approved continuation case')
    days = missing_dates()
    wall,cpu = time.perf_counter(),time.process_time()
    outcomes,receipts = [],[]
    args.root.joinpath('work/primitives').mkdir(parents=True,exist_ok=True)
    for day in days:
        parts = []
        item = args.root/'ETF-scalars'/(day+'.json')
        saved = read_json(item) if item.exists() else {}
        for etf in source.ETFS:
            identity(args,args.revision)
            if etf in saved:
                row = saved[etf]
                if row['date'] != day or row['etf'] != etf or row['preregister_sha256'] != sha256_file(source.PRE):
                    raise ValueError('scalar recovery identity differs')
            else:
                frame,metrics = source.query_etf_trade(day,etf,args.revision,args.root/'progress'/('ETF-query-'+day+'.json'),
                    arrow_threads=1,identity_check=lambda revision:identity(args,revision))
                reduced = source.math3.trade_flows(frame,day,[etf]).reset_index().iloc[0]
                row = dict(date=day,etf=etf,preregister_sha256=sha256_file(source.PRE),revision=args.revision,
                    empty_window=len(frame)==0,known_direction_date=day in KNOWN_DIRECTION_DAYS,
                    values={k:None if pd.isna(v) else float(v) for k,v in reduced.items() if k!='etf'},
                    telemetry=asdict(metrics),raw_l2_persisted=False,at=source.common.moment().isoformat())
                saved[etf] = row
                durable_json(item,saved)
                del frame
            outcomes.append(row)
            stop = empty_stop(outcomes)
            if stop['stop']:
                durable_json(args.root/'acquisition-stop.json',dict(stop,outcomes=outcomes,at=source.common.moment().isoformat()))
                raise ValueError('empty ETF days exceed the approved five-percent full-period ceiling')
            parts.append(dict(etf=etf,**row['values']))
        result = pd.DataFrame(parts).assign(date=day)
        result[['net_flow','total_amount','classified_fraction','rows']] = result[
            ['net_flow','total_amount','classified_fraction','rows']].astype(float)
        path = args.root/'work/primitives'/('etf-'+day+'.parquet')
        record = source.batch2.base.write_frame(result,path) if not path.exists() else dict(path=str(path),sha256=sha256_file(path),bytes=path.stat().st_size,rows=len(result))
        pd.testing.assert_frame_equal(result,pd.read_parquet(path),check_exact=True)
        receipt = path.with_suffix('.json')
        if receipt.exists():
            checked = read_json(receipt)
            if checked['file'] != record or checked['source_scalars']['sha256'] != sha256_file(item):
                raise ValueError('daily ETF signed payload differs')
        else:
            checked = dict(contract='batch3b-etf-flow-v1',date=day,revision=args.revision,
                preregister_sha256=sha256_file(source.PRE),file=record,raw_l2_persisted=False,
                source_scalars=dict(path=str(item),sha256=sha256_file(item)))
            durable_json(receipt,checked)
        source.batch2.native_readback(args.root,[record,dict(path=str(receipt),sha256=sha256_file(receipt))])
        receipts.append(checked)
        release_read_cache(path)
        print(json.dumps(dict(stage='ETF_daily',date=day,completed_days=len(receipts),empty_etf_days=stop['empty_etf_days'])),flush=True)
    summary = dict(status='signed_76_missing_days',account=args.account,revision=args.revision,days=receipts,outcomes=outcomes,
        empty_window_gate=empty_stop(outcomes),at=source.common.moment().isoformat(),
        wall_seconds=time.perf_counter()-wall,cpu_seconds=time.process_time()-cpu,
        daily_counts=[dict(date=d,empty_window=sum(r['empty_window'] for r in outcomes if r['date']==d),
            direction_below_95=sum(r['values']['classified_fraction'] is not None and r['values']['classified_fraction']<.95 for r in outcomes if r['date']==d)) for d in days])
    durable_json(args.root/'acquisition.json',summary)
    source.batch2.native_readback(args.root,[dict(path=str(args.root/'acquisition.json'),sha256=sha256_file(args.root/'acquisition.json'))])


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['preflight','diagnose','acquire'])
    p.add_argument('--revision',required=True)
    p.add_argument('--account',choices=['wenjie','wangly'],required=True)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--attempt',default='r01')
    p.add_argument('--other-growth-bytes',type=int)
    p.add_argument('--model-release-notice-at')
    a = p.parse_args()
    set_read_cache_policy(drop_cache=True);pa.set_cpu_count(1);pa.set_io_thread_count(1)
    {'preflight':preflight,'diagnose':diagnose,'acquire':acquire}[a.stage](a)
