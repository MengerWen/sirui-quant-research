"""Diagnose the approved ETF day and acquire only the 76 missing daily primitives."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import time

import pandas as pd
import pyarrow as pa

import check_factor_candidates_batch3b as common
import factor_candidates_batch3b as math3
from factor_candidates_batch3b_trades import PRE, ETFS, COLUMNS, query_etf_trade
from factor_candidates_round10_support import scopes
from run_factor_candidates_batch1a import write_frame
from run_factor_candidates_round8 import native_readback
from algobench.audits.server_inputs import Budget, bounded_snapshot_sql
from algobench.durable_control import durable_json
from algobench.read_cache import set_read_cache_policy, sha256_file, release_read_cache
from sirui_trading_window import seconds_until_allowed
from snapshot.io import build_select_sql
from snapshot.query_plan import QueryPlan

DAY = '2026-06-30'
PROBE_CODES = ('510050', '510300')
KNOWN_DIRECTION_DAYS = frozenset(('2026-07-13', '2026-07-14'))
TASK_BUDGET = 16 << 20


class TradeProbeBudget(Budget):
    def record(self, row, market='XSHG'):
        super().record(dict(row, table='trade'), market=market)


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
        if not args.model_release_notice_at:
            raise ValueError('wait for the current V4 release notice')
        notice = datetime.fromisoformat(args.model_release_notice_at)
        if notice.tzinfo is None or notice > common.moment() or notice <= datetime.fromisoformat('2026-11-05T00:32:00+08:00'):
            raise ValueError('wait for the current V4 release notice')
    workflow_round = getattr(args, 'workflow_round', 15)
    if workflow_round not in (15, 16):
        raise ValueError('unapproved PRESSURE workflow round')
    expected = Path('/home/'+account+'/hdd-store/scratch/sirui/factor-candidates/round'+str(workflow_round)+'-batch3b')
    if not args.root.is_absolute() or expected not in args.root.parents:
        raise ValueError('F output must stay in its account scratch task directory')
    actual = subprocess.check_output(['git','rev-parse','HEAD'], cwd=common.REPO, text=True).strip()
    if actual != revision or seconds_until_allowed(common.moment()):
        raise ValueError('execution revision or trading-window admission failed')
    peers = scopes()
    if sum(r['cpu'] for r in peers) > 16:
        raise ValueError('aggregate account CPU admission failed')
    if guarded:
        group = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
        if not any(r['group'] == group and r['cpu'] == 2 for r in peers):
            raise ValueError('F requires its two-core guard')
        memory = (Path('/sys/fs/cgroup')/group.lstrip('/')/'memory.max').read_text().strip()
        ceiling = (100 if workflow_round == 16 else 20) << 30
        if memory == 'max' or int(memory) > ceiling:
            raise ValueError('F guard exceeds the approved memory ceiling')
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
    if not env['complete'] or env['lock_sha256'] != sha256_file(common.REPO/'requirements/server-py314.lock'):
        raise ValueError('locked server environment differs')
    proof = dict(status='passed',account=args.account,revision=args.revision,at=common.moment().isoformat(),
        peers=peers,cpu=2,guard_memory_max_bytes=2 << 30,
        hard_memory_ceiling_bytes=(100 if getattr(args,'workflow_round',15)==16 else 20) << 30,
        memory_basis='two 64MiB page buffers plus Arrow/Python; previous four-probe guard peak 94035968 bytes; serial F acquisition',
        current_account=account,projected_peak_bytes=peak,quota_bytes=quota,
        task_budget_bytes=TASK_BUDGET,other_growth_bytes=args.other_growth_bytes,failure_reserve_bytes=reserve,
        system_remaining_bytes=remaining,system_reserve_bytes=SYSTEM_FREE_RESERVE_BYTES,
        environment=str(environment),environment_sha256=sha256_file(environment),python=os.sys.executable,
        scientific='round'+str(getattr(args,'workflow_round',15))+' PRESSURE; unchanged definitions; P07; no raw L2 persistence',
        scale=dict(missing_days=76,etfs=9,total_expected_etf_days=764*9),
        recovery='immutable per-ETF scalar receipts and per-day payloads; signed old 688 days reused on wangly',
        stability='bounded research gateway reused; new full 76-day continuity and end-to-end time measured during acquisition',
        duration='only missing days; no column/model computation on the constrained account')
    path = args.root/('preflight-'+args.attempt+'.json')
    if path.exists():
        raise ValueError('preflight attempt already exists')
    durable_json(path, proof)
    native_readback(args.root,[dict(path=str(path),sha256=sha256_file(path))])
    print(json.dumps(dict(stage='preflight',status='passed',path=str(path))),flush=True)


def require(args):
    identity(args,args.revision)
    proof = read_json(args.root/('preflight-'+args.attempt+'.json'))
    age = (common.moment()-pd.Timestamp(proof['at']).to_pydatetime()).total_seconds()
    if proof['status'] != 'passed' or proof['revision'] != args.revision or not 0 <= age <= 900:
        raise ValueError('F preflight is stale or mismatched')
    return proof


def diagnostic_sql(code):
    if code not in PROBE_CODES:
        raise ValueError('unapproved diagnostic ETF')
    plan = QueryPlan.for_research(DAY,[code],tables=('trade',),columns_by_table={'trade':COLUMNS})
    return build_select_sql(plan.code_range_spec('trade',[code])).rstrip().removesuffix(';')+' LIMIT 5'


def diagnose(args):
    proof = require(args)
    path = args.root/'diagnostic.json'
    if path.exists():
        raise ValueError('retain the diagnostic; do not repeat its queries')
    budget = TradeProbeBudget(args.root/'diagnostic-budget')
    budget.value['XSHG'].update(max_queries=3,max_bytes=3*((64 << 20)+1))
    if budget.value['XSHG']['query_count']:
        raise ValueError('diagnostic attempts already exist; stop instead of requerying')
    results = []
    wall,cpu = time.perf_counter(),time.process_time()
    for code in PROBE_CODES:
        require(args)
        frame = bounded_snapshot_sql(diagnostic_sql(code),list(COLUMNS),budget,
                                     stage='round15-ETF-trade-diagnostic',day=DAY)
        times = pd.to_datetime(frame.data_time,errors='raise')
        results.append(dict(code=code,rows=len(frame),first_event=None if frame.empty else str(times.min()),
            last_event=None if frame.empty else str(times.max()),source_time_basis=None,run_id=None,
            identity_fields='l2.trade research projection exposes data_time; source_time_basis/run_id are not in this projection',
            raw_rows_persisted=False))
    absent = all(r['rows'] == 0 for r in results)
    result = dict(status='confirmed_absence_in_probed_ETFs' if absent else 'nonempty_trade_clock_requires_review',
        date=DAY,probes=results,
        clock_resolution='no event rows to identify' if absent else 'trade clock verification pending',
        processing='missing under the approved empty-window rule' if absent else 'stop PRESSURE for trade clock verification',
        preflight=proof,revision=args.revision,account=args.account,at=common.moment().isoformat(),
        diagnostic_queries=budget.value['XSHG']['query_count'],
        remaining_diagnostic_queries=3-budget.value['XSHG']['query_count'],raw_l2_persisted=False,
        wall_seconds=time.perf_counter()-wall,cpu_seconds=time.process_time()-cpu)
    durable_json(path,result)
    native_readback(args.root,[dict(path=str(path),sha256=sha256_file(path))])
    print(json.dumps(dict(stage='diagnostic',status=result['status'],queries=result['diagnostic_queries'])),flush=True)


def empty_stop(rows, denominator=764*9):
    empty = sum(bool(r['empty_window']) and r['date'] not in KNOWN_DIRECTION_DAYS for r in rows)
    return dict(empty_etf_days=empty,total_etf_days=denominator,rate=empty/denominator,stop=empty*20>denominator)


def missing_dates():
    old = read_json(common.REPO/'research/factor-candidates/reviews/2026-11-04-batch3b-acceptance.json')
    days = old['primitive_coverage']['ETF']['missing_days']
    if len(days) != 76 or days[0] != DAY:
        raise ValueError('signed prior missing-day census differs')
    return days


def acquire(args):
    require(args)
    diagnostic = read_json(args.root/'diagnostic.json')
    expected = ('confirmed_empty_opening_window' if getattr(args,'workflow_round',15)==16
                else 'confirmed_absence_in_probed_ETFs')
    if diagnostic['status'] != expected:
        raise ValueError('PRESSURE diagnosis has not established an approved continuation case')
    days = missing_dates()
    wall,cpu = time.perf_counter(),time.process_time()
    outcomes,receipts = [],[]
    args.root.joinpath('work/primitives').mkdir(parents=True,exist_ok=True)
    for day in days:
        parts = []
        item = args.root/'ETF-scalars'/(day+'.json')
        saved = read_json(item) if item.exists() else {}
        for etf in ETFS:
            identity(args,args.revision)
            if etf in saved:
                row = saved[etf]
                if row['date'] != day or row['etf'] != etf or row['preregister_sha256'] != sha256_file(PRE):
                    raise ValueError('scalar recovery identity differs')
            else:
                diagnosed_empty = getattr(args,'workflow_round',15)==16 and day==DAY and etf=='510050'
                if diagnosed_empty:
                    from snapshot.io import StreamMetrics
                    frame,metrics = pd.DataFrame(columns=COLUMNS),StreamMetrics()
                else:
                    frame,metrics = query_etf_trade(day,etf,args.revision,args.root/'progress'/('ETF-query-'+day+'.json'),
                        arrow_threads=1,clock_offset_hours=0,identity_check=lambda revision:identity(args,revision))
                reduced = math3.trade_flows(frame,day,[etf]).reset_index().iloc[0]
                row = dict(date=day,etf=etf,preregister_sha256=sha256_file(PRE),revision=args.revision,
                    empty_window=len(frame)==0,known_direction_date=day in KNOWN_DIRECTION_DAYS,
                    values={k:None if pd.isna(v) else float(v) for k,v in reduced.items() if k!='etf'},
                    telemetry=asdict(metrics),raw_l2_persisted=False,at=common.moment().isoformat())
                if diagnosed_empty:
                    row['source_diagnostic'] = dict(path=str(args.root/'diagnostic.json'),
                        sha256=sha256_file(args.root/'diagnostic.json'))
                saved[etf] = row
                durable_json(item,saved)
                del frame
            outcomes.append(row)
            stop = empty_stop(outcomes)
            if stop['stop']:
                durable_json(args.root/'acquisition-stop.json',dict(stop,outcomes=outcomes,at=common.moment().isoformat()))
                raise ValueError('empty ETF days exceed the approved five-percent full-period ceiling')
            parts.append(dict(etf=etf,**row['values']))
        result = pd.DataFrame(parts).assign(date=day)
        result[['net_flow','total_amount','classified_fraction','rows']] = result[
            ['net_flow','total_amount','classified_fraction','rows']].astype(float)
        path = args.root/'work/primitives'/('etf-'+day+'.parquet')
        record = write_frame(result,path) if not path.exists() else dict(path=str(path),sha256=sha256_file(path),bytes=path.stat().st_size,rows=len(result))
        pd.testing.assert_frame_equal(result,pd.read_parquet(path),check_exact=True)
        receipt = path.with_suffix('.json')
        if receipt.exists():
            checked = read_json(receipt)
            if checked['file'] != record or checked['source_scalars']['sha256'] != sha256_file(item):
                raise ValueError('daily ETF signed payload differs')
        else:
            checked = dict(contract='batch3b-etf-flow-v1',date=day,revision=args.revision,
                preregister_sha256=sha256_file(PRE),file=record,raw_l2_persisted=False,
                source_scalars=dict(path=str(item),sha256=sha256_file(item)))
            durable_json(receipt,checked)
        native_readback(args.root,[record,dict(path=str(receipt),sha256=sha256_file(receipt))])
        receipts.append(checked)
        release_read_cache(path)
        print(json.dumps(dict(stage='ETF_daily',date=day,completed_days=len(receipts),empty_etf_days=stop['empty_etf_days'])),flush=True)
    summary = dict(status='signed_76_missing_days',account=args.account,revision=args.revision,days=receipts,outcomes=outcomes,
        empty_window_gate=empty_stop(outcomes),at=common.moment().isoformat(),
        wall_seconds=time.perf_counter()-wall,cpu_seconds=time.process_time()-cpu,
        daily_counts=[dict(date=d,empty_window=sum(r['empty_window'] for r in outcomes if r['date']==d),
            direction_below_95=sum(r['values']['classified_fraction'] is not None and r['values']['classified_fraction']<.95 for r in outcomes if r['date']==d)) for d in days])
    durable_json(args.root/'acquisition.json',summary)
    native_readback(args.root,[dict(path=str(args.root/'acquisition.json'),sha256=sha256_file(args.root/'acquisition.json'))])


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
