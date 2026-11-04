"""Date-specific refresh of the ten approved snapshot clock identities."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import time

import run_factor_candidates_gap as gap
import factor_candidates_round14_support as support
from algobench.audits.server_inputs import Budget
from sirui_trading_window import BEIJING
import pandas as pd

DAYS = ('2026-10-22','2026-10-23','2026-10-28','2026-10-29','2026-10-30')
CODES = dict(szse='000001',sse='600000')
CLOCK = support.guard.ROOT/'batch1a/fc-batch1a-20261102-r02/coverage/clock-map.json'
CLOCK_SHA = 'c3a6769982316c6ea8b5326acf013beb2080de96712174a875afa6f5fe4258c7'


def tasks_from_clock(clock):
    tasks = []
    for day in DAYS:
        for market,code in CODES.items():
            samples = [s for p in clock['probes'] if p['date']==day and p['market']==market for s in p['samples']]
            identities = sorted({(s['source_time_basis'],s['run_id']) for s in samples})
            if not identities: raise ValueError('signed date/market identity absent')
            for basis,run in identities:
                key = basis+'|'+run
                tasks.append(dict(date=day,market=market,code=code,source_time_basis=basis,run_id=run,
                                  old_offset=clock['rules'][key]))
    if len(tasks)>20: raise ValueError('signed identities exceed the approved twenty-query budget')
    return tasks


def refresh_identity(task,budget):
    frame = pd.DataFrame([dict(code=task['code'],source_time_basis=task['source_time_basis'],run_id=task['run_id'])])
    probes = gap.verify_page_clocks(frame,task['date'],force=True,query_budget=budget)
    if len(probes) != 1: raise ValueError('one forced identity probe required')
    p = probes[0]
    for s in p['samples']:
        if s['code'] != task['code'] or s['source_time_basis'] != task['source_time_basis'] or s['run_id'] != task['run_id']:
            raise ValueError('returned clock identity differs')
    return dict(**task,status='verified',current_offset=p['offset_hours'],probe=p)


def clock_output(args):
    name = getattr(args, 'clock_name', 'clock-map-r14.json')
    if Path(name).name != name or Path(name).suffix != '.json':
        raise ValueError('clock output must be a JSON basename')
    return args.root/name


def refresh(args):
    output = clock_output(args)
    if output.exists():
        raise ValueError('clock receipt already exists; use a new output identity')
    support.require(args,'round14-clock-refresh',cpu=1)
    if support.base._sha256_file(CLOCK) != CLOCK_SHA: raise ValueError('signed clock-map bytes differ')
    clock = json.loads(CLOCK.read_text())
    tasks = tasks_from_clock(clock)
    gap.initialize_clocks(CLOCK.parents[1])
    gap._ROOT = gap._PROGRESS_ROOT = args.root/'clock-control'
    budget = Budget(args.root/'clock-control/query-budget')
    budget.value['XSHG'].update(max_queries=20,max_bytes=21*(64 << 20))
    start, wall = datetime.now(BEIJING).isoformat(),time.perf_counter()
    results = []
    for task in tasks:
        name = task['date']+'-'+task['market']+'-'+hashlib.sha256((task['source_time_basis']+'|'+task['run_id']).encode()).hexdigest()[:12]+'.json'
        path = args.root/'clock-control/probes'/name
        if path.exists():
            row = json.loads(path.read_text())
            support.batch2.native_readback(args.root,[dict(path=str(path),sha256=support.base._sha256_file(path))])
        else:
            try: row = refresh_identity(task,budget)
            except (ValueError,KeyError,TypeError) as e:
                row = dict(**task,status='blocked',reason=type(e).__name__+': '+str(e))
            support.immutable_json(path,row)
        results.append(row)
        print(json.dumps(dict(stage='clock_refresh',date=task['date'],market=task['market'],status=row['status'],
                              old=task['old_offset'],current=row.get('current_offset'))),flush=True)
    by_date = {}
    for r in results:
        if r['status'] != 'verified': continue
        target = by_date.setdefault(r['date'],{})
        key = r['source_time_basis']+'|'+r['run_id']
        if key in target and target[key] != r['current_offset']:
            raise ValueError('one date/identity has conflicting offsets')
        target[key] = r['current_offset']
    proof = dict(schema='factor-candidates-event-clock-map-round14-v1',complete=all(r['status']=='verified' for r in results),
        revision=args.revision,account='wangly',start=start,end=datetime.now(BEIJING).isoformat(),wall_seconds=time.perf_counter()-wall,
        source=dict(path=str(CLOCK),sha256=CLOCK_SHA),base_rules=clock['rules'],by_date=by_date,probes=results,
        query_count=budget.value['XSHG']['query_count'],bytes_read=budget.value['XSHG']['bytes_read'],
        old_clock_unchanged=support.base._sha256_file(CLOCK)==CLOCK_SHA,
        empty_window_policy='known identity + nonempty date/market pool + empty complete window: force one date/market refresh; unchanged and still empty stops that date/market',
        raw_payloads_persisted=False)
    if proof['query_count']>20: raise ValueError('approved clock budget exceeded')
    support.immutable_json(output,proof)
    print(json.dumps(dict(stage='clock_map_complete',complete=proof['complete'],queries=proof['query_count'],
        path=str(output),sha256=support.base._sha256_file(output))),flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['preflight','refresh'])
    p.add_argument('--root',type=Path,required=True);p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--revision',required=True);p.add_argument('--attempt',default='clock-r01')
    p.add_argument('--clock-name',default='clock-map-r14.json')
    args = p.parse_args()
    if args.stage=='preflight': support.preflight(args,'round14-clock-refresh',cpu=1)
    else: refresh(args)


if __name__=='__main__':main()
