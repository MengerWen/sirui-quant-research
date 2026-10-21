"""wenjie 认证输入上的替换层验收；固定 v6，不访问 Doris。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
import json
import multiprocessing
import os
from pathlib import Path
import time
import traceback
from collections import Counter
import signal
import sys
import threading
from unittest.mock import patch

import numpy as np
import pandas as pd

import run_sse_visible_v3_acceptance as common
from algobench.replay_options import OBSERVABLE_REPLAY, ReplayOptions
from algobench.szse_replay import ReplayPlan
from algobench.sse_visible_v3 import VisibleV3Policy, public_order_facts
from algobench.audits.visible_factors import save_receipt, read_receipt

REPLAY = ReplayOptions(OBSERVABLE_REPLAY, True)
MODE = 'reference'
NATIVE_CODES = ('000725', '300750', '000001', '000333', '300577')


class SingleConstructionBudgetExceeded(RuntimeError):
    pass


def probe_worker(code):
    from algobench.event_windows import canonicalize_event_block, split_event_windows
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.sse_visible_input import substitute_public_input
    started, cpu = time.perf_counter(), time.process_time()
    samples = Counter()
    result = dict(code=code, status='needs_repair', variants={})
    try:
        raw, events, plan, facts, baselines = stock_inputs(code)
        if facts.empty:
            return dict(code=code,status='no_public_orders',variants={})
        window = split_event_windows(canonicalize_event_block(events,window_spec=common.WINDOW))
        replay = build_formal_event_replay(window,mode='fused',replay_options=REPLAY,replay_plan=plan)
        result['replay_seconds'] = time.perf_counter()-started
        for variant in ('px','act'):
            adapt_start = time.process_time()
            public = substitute_public_input(events,replay,facts,variant=variant)
            adapter_cpu = time.process_time()-adapt_start
            stopped = threading.Event()
            main_thread = threading.get_ident()
            def sample():
                while not stopped.wait(.05):
                    frame = sys._current_frames().get(main_thread)
                    while frame is not None:
                        filename = frame.f_code.co_filename
                        if 'algobench' in filename or 'snapshot' in filename:
                            samples[(filename,frame.f_code.co_name,frame.f_lineno)] += 1
                        frame = frame.f_back
            sampler = threading.Thread(target=sample,daemon=True)
            thread_cpu = time.thread_time()
            def budget(signum, frame):
                elapsed = time.thread_time()-thread_cpu
                if elapsed > 60.:
                    raise SingleConstructionBudgetExceeded(f'{code}/{variant}: {elapsed:.6f} CPU seconds')
                signal.setitimer(signal.ITIMER_PROF,60.01-elapsed)
            previous = signal.signal(signal.SIGPROF,budget)
            sampler.start()
            signal.setitimer(signal.ITIMER_PROF,60.05)
            begin = time.perf_counter()
            try:
                values, _, timing = common.evaluate(public.events,baselines,None,factor_input=public)
                result['variants'][variant] = dict(values=common.aligned_values(
                    {**values,**{c:np.nan for c in common.COLUMNS if c.startswith('dm')}}).tolist(),
                    adapter_cpu_seconds=adapter_cpu,**timing)
            except SingleConstructionBudgetExceeded as error:
                result.update(status='stop_speed_gate',stop_reason=str(error))
                result['variants'][variant] = dict(cpu_lower_bound=time.thread_time()-thread_cpu,
                    wall_seconds=time.perf_counter()-begin,adapter_cpu_seconds=adapter_cpu,
                    numerical_output_complete=False)
                break
            finally:
                signal.setitimer(signal.ITIMER_PROF,0.)
                signal.signal(signal.SIGPROF,previous)
                stopped.set()
                sampler.join(timeout=2.)
        else:
            result['status'] = 'probe_completed'
    except Exception as error:
        result.update(status='error',error=str(error),traceback=traceback.format_exc())
    result.update(cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-started,
        sampled_stacks=[dict(file=k[0],function=k[1],line=k[2],samples=v)
            for k,v in samples.most_common(40)])
    return result


def stock_inputs(code):
    raw = [common.TABLES[name].iloc[common.INDICES[name].get(code, [])]
           for name in ('order', 'trade', 'cancel')]
    events = common.events_from_tables(*raw, common.CONFIG, continuous_only=False,
                                      passthrough_vendor_side=True)
    plan = ReplayPlan.from_tables(*raw, day=common.DAY,
        cancel_classification=REPLAY.cancel_classification,
        terminal_closure=REPLAY.terminal_closure).with_channel_closures(common.CLOSURES)
    facts = public_order_facts(plan, raw[1])
    baselines = common.load_hist_baseline_bundle(common.ENGINE.config.output_root,
        date=common.DAY, code=code, window_spec=common.WINDOW,
        required_kinds=common.ENGINE.historical_baseline_kinds)
    return raw, events, plan, facts, baselines


def reference_worker(item):
    code, visible = item
    start, cpu = time.perf_counter(), time.process_time()
    try:
        raw, events, plan, facts, baselines = stock_inputs(code)
        native_dm, public_dm, depth = common.depth_projection(events, facts, plan)
        import algobench.formal_engine as module
        original = module.build_formal_event_replay
        cache = []
        def replay(*args, **kwargs):
            if not cache:
                cache.append(original(*args, **kwargs))
            return cache[0]
        values, phases = {}, {}
        with patch.object(module, 'build_formal_event_replay', replay):
            if code in NATIVE_CODES:
                output, _, phases['native'] = common.evaluate(events, baselines, plan)
                values['native'] = common.aligned_values({**output, **native_dm}).tolist()
            if visible:
                for version in ('px', 'act'):
                    policy = VisibleV3Policy(facts, variant=version)
                    output, _, phases[version] = common.evaluate(events, baselines, plan, policy=policy)
                    values[version] = common.aligned_values({**output, **public_dm}).tolist()
        result = dict(code=code, status='passed', values=values, phases=phases,
            native_columns=list(common.ENGINE.formal_columns),
            source_orders=len(raw[0]), visible_orders=len(facts),
            pure_orders=int((~facts.has_add).sum()), depth=depth,
            plan_contract=plan.diagnostics.get('cancel_classification'),
            replay=cache[0].event_prestate.attrs.get('replay_options'))
    except Exception as error:
        result = dict(code=code, status='error', error=str(error), traceback=traceback.format_exc())
    result.update(cpu_seconds=time.process_time()-cpu, wall_seconds=time.perf_counter()-start)
    return result


def population(available):
    path = common.ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv'
    activity = pd.read_csv(path, dtype={'code': str})
    ranked = activity.loc[activity.code.isin(available)].sort_values(['N', 'code'])
    if set(ranked.code) != set(available):
        raise ValueError('activity population does not cover the certified universe')
    return ranked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('reference','probe'), default='reference')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    parser.add_argument('--codes', nargs='+')
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('只能在 wenjie 执行')
    started = time.perf_counter()
    identity = common.prepare()
    common.ENGINE.config = replace(common.ENGINE.config, replay_options=REPLAY)
    identity['replay'] = REPLAY.metadata()
    if args.mode == 'probe':
        codes = args.codes or ['000725']
        records = []
        for code in codes:
            record = probe_worker(code)
            records.append(record)
            save_receipt(args.output,dict(schema='sse-visible-substitution-probe-v1',identity=identity,records=records))
            print(json.dumps({k:v for k,v in record.items() if k not in ('variants','sampled_stacks')},ensure_ascii=False),flush=True)
            if record['status'] in ('stop_speed_gate','error'):
                return 3 if record['status']=='stop_speed_gate' else 2
        return 0
    available = sorted(c for c in common.INDICES['order'] if c.startswith(('00', '30')))
    ranked = population(set(available))
    representatives = common.sample_codes(set(available))
    heavy = list(ranked.tail(20).code.iloc[::-1])
    excluded = set(heavy[:3])
    codes = args.codes or list(dict.fromkeys([*NATIVE_CODES, *representatives]))
    items = [(c, c not in excluded and c in representatives) for c in codes]
    records = []
    checkpoint = args.output.with_suffix('.checkpoint.json.gz')
    completed = read_receipt(checkpoint) if checkpoint.exists() else None
    if completed is not None:
        if completed['identity'] != identity:
            raise ValueError('参考检查点身份与本次执行不同')
        records = completed['records']
    done = {r['code'] for r in records if r['status'] == 'passed'}
    read_seconds = time.perf_counter()-started
    compute = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers,
            mp_context=multiprocessing.get_context('fork')) as pool:
        futures = [pool.submit(reference_worker, item) for item in items if item[0] not in done]
        for future in as_completed(futures):
            record = future.result()
            records.append(record)
            print(json.dumps({k: record[k] for k in ('code','status','cpu_seconds','wall_seconds')},
                             ensure_ascii=False), flush=True)
            save_receipt(checkpoint, dict(identity=identity, records=records))
    wall = time.perf_counter()-compute
    receipt = dict(schema='sse-visible-substitution-reference-v1', identity=identity,
        status='passed' if all(r['status']=='passed' for r in records) else 'needs_repair',
        population=len(available), representatives=representatives, heavy20=heavy,
        excluded_reference_codes=sorted(excluded), workers=args.workers,
        read_seconds=read_seconds, compute_seconds=wall,
        cpu_seconds=sum(r['cpu_seconds'] for r in records),
        records=sorted(records,key=lambda r:r['code']),
        new_queries=0, persisted_raw_rows=0, persisted_order_scores=0)
    save_receipt(args.output, receipt)
    print(json.dumps({k:receipt[k] for k in ('status','population','compute_seconds','cpu_seconds')}), flush=True)
    return 0 if receipt['status']=='passed' else 2


if __name__ == '__main__':
    raise SystemExit(main())
