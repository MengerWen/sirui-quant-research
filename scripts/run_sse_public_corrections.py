"""wenjie 认证单日：公开 v4 两遍，深市仅复核 r2 的 30 股。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import replace
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import threading
import time
import traceback
from unittest.mock import patch

import numpy as np
import pandas as pd

import run_sse_visible_substitution_acceptance as prior
from algobench.audits.server_inputs import sha, write
from algobench.audits.visible_factors import read_receipt, save_receipt
from algobench.sse_visible_v3 import public_revision_reasons
from summarize_sse_substitution_acceptance_r2 import exact_equal

common, source = prior.common, prior.source
REFERENCE = Path('/home/wenjie/hdd-store/outputs/sirui/open5m-queue-f16-dm-20261021/market/full.json.gz')
REFERENCE_SHA = '620cbf9350f04c0aa59dc1f67e981ae55f18a82d8891ca72480fab458d06e05d'
PILOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-substitution-acceptance-r2-20261021/pilot-certified.json.gz')
SAMPLE = Path('/home/wenjie/hdd-store/outputs/sirui/pure-execution-sample-review-20261022/selection.json')
EXPECTED, NATIVE_CODES, SAMPLE_CODES = {}, set(), set()
UNCHANGED = None
START = 0.


def resource_sample():
    cgroup = next(line.split(':', 2)[2].strip() for line in Path('/proc/self/cgroup').read_text().splitlines()
                  if line.startswith('0:'))
    root = Path('/sys/fs/cgroup')/cgroup.lstrip('/')
    fields = dict(line.split() for line in (root/'cpu.stat').read_text().splitlines())
    return dict(wall=time.perf_counter()-START, cpu_seconds=int(fields['usage_usec'])/1e6,
                memory_bytes=int((root/'memory.current').read_text()),
                memory_peak_bytes=int((root/'memory.peak').read_text()))


def order_differences(native, public, facts, replay):
    """互斥特征分组只作定位证据；不能解释的分差保留为残差。"""
    index = pd.Index(native['ids']).get_indexer(public['ids'])
    if (index < 0).any():
        raise ValueError('public order absent from native capture')
    visible = facts.reindex(public['ids'])
    original = replay.lifecycle.set_index('order_id').reindex(public['ids'])
    pure = ~visible.has_add.to_numpy(bool)
    true_type = original.ord_type.astype(str).to_numpy()
    native_price = original.effective_price_tick_pre.to_numpy(float)
    public_price = np.where(pure, visible.execution_price, visible.display_price)
    flags = [
        ('pure_true_market_type', pure & np.isin(true_type, ('M', 'V'))),
        ('pX_differs_native_effective_price', pure & (public_price != native_price)),
        ('Qv_differs_submit_quantity', visible.quantity.to_numpy(float) != original.submit_qty.to_numpy(float)),
        ('first_public_message_differs_submit_time',
         pd.to_datetime(visible.first_time).to_numpy() != pd.to_datetime(original.submit_ts).to_numpy()),
        ('display_price_differs_native_effective_price', ~pure & (public_price != native_price)),
    ]
    rows = []
    for member, values in public['scores'].items():
        left = np.asarray(native['scores'][member], float)[index]
        right = np.asarray(values, float)
        changed = ~exact_equal(left, right)
        available = np.isfinite(left) & np.isfinite(right)
        remaining = changed.copy()
        for reason, flag in flags + [('unattributed_order_score_residual', np.ones(len(pure), bool))]:
            selected = remaining & flag
            if not selected.any():
                continue
            valid = selected & available
            delta = right[valid]-left[valid]
            rows.append(dict(member=member, reason=reason, orders=int(selected.sum()),
                finite_orders=int(valid.sum()), score_difference=float(delta.sum()),
                absolute_score_difference=float(np.abs(delta).sum()),
                causal_status='unattributed' if reason.startswith('unattributed') else 'observed_contract_difference_group',
                examples=[dict(order_id=int(public['ids'][i]), native_score=float(left[i]),
                    public_score=float(right[i]), native_type=str(true_type[i]), pure=bool(pure[i]),
                    native_effective_price=float(native_price[i]), public_price=float(public_price[i]),
                    Qv=int(visible.quantity.iloc[i]), native_submit_quantity=float(original.submit_qty.iloc[i]))
                    for i in np.flatnonzero(valid)[:3]]))
            remaining[selected] = False
    return rows


def worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    try:
        import algobench.formal_engine as engine
        from algobench.event_windows import canonicalize_event_block, split_event_windows
        from algobench.formal_event_replay import build_formal_event_replay
        from algobench.sse_visible_input import substitute_public_input
        raw, events, plan, facts, baselines = source.stock_inputs(code)
        prior.validate_stock_day(raw, events, plan, source.REPLAY, common.DAY)
        replay = build_formal_event_replay(
            split_event_windows(canonicalize_event_block(events, window_spec=common.WINDOW)),
            mode='fused', replay_options=source.REPLAY, replay_plan=plan)
        native_dm, public_dm, depth = common.depth_projection(events, facts, plan)
        outputs, timing, checks, unions, evidence, contributions = {}, {}, {}, {}, {}, {}
        native_capture = None
        if code in NATIVE_CODES:
            with patch.object(engine, 'build_formal_event_replay', lambda *a, **k: replay):
                values, native_capture, timing['native'] = common.evaluate(events, baselines, plan)
            vector = common.aligned_values({**values, **native_dm})
            equal = exact_equal(vector, EXPECTED[code]['values']['native'])
            checks['native'] = dict(passed=bool(equal.all()), columns=len(equal),
                mismatches=[c for c, same in zip(common.COLUMNS, equal) if not same])
            if not equal.all():
                raise AssertionError('NATIVE_DEFAULT_MISMATCH '+str(checks['native']))
        for variant in ('px', 'act'):
            public = substitute_public_input(events, replay, facts, variant=variant)
            values, capture, timing[variant] = common.evaluate(public.events, baselines, None, factor_input=public)
            vector = common.aligned_values({**values, **public_dm})
            outputs[variant] = vector.tolist()
            equal = exact_equal(vector, EXPECTED[code]['values'][variant])
            class12 = common.INVENTORY.set_index('column').reindex(common.COLUMNS).recommended_class.isin((1, 2)).to_numpy()
            native_equal = exact_equal(vector, EXPECTED[code]['values']['native'])
            checks[variant] = dict(unaffected_passed=bool(equal[UNCHANGED].all()),
                unaffected_columns=int(UNCHANGED.sum()),
                unaffected_mismatches=[c for c, same, keep in zip(common.COLUMNS, equal, UNCHANGED) if keep and not same],
                class12_columns=int(class12.sum()), class12_passed=bool(native_equal[class12].all()),
                class12_mismatches=[c for c, same, keep in zip(common.COLUMNS, native_equal, class12) if keep and not same],
                changed_columns=[c for c, same in zip(common.COLUMNS, equal) if not same])
            if not equal[UNCHANGED].all() or not native_equal[class12].all():
                raise AssertionError('UNAFFECTED_OR_CLASS12_MISMATCH '+str(checks[variant]))
            pure = np.isin(capture['ids'], facts.index[~facts.has_add])
            contributions[variant] = {m:dict(pure_orders=int((pure & np.isfinite(s) & (s > 0)).sum()),
                pure_score=float(np.nansum(s[pure])), total_score=float(np.nansum(s)))
                for m, s in capture['scores'].items()}
            if native_capture is not None:
                unions[variant] = common.compare_union(native_capture, capture)
                evidence[variant] = order_differences(native_capture, capture, facts, replay)
        return dict(code=code, status='completed', values=outputs, timing=timing, checks=checks,
            union=unions, order_differences=evidence, contributions=contributions,
            depth=depth, sample27=code in SAMPLE_CODES, native30=code in NATIVE_CODES,
            wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu,
            task_start=started-START, task_finish=time.perf_counter()-START)
    except prior.UnavailableStockDay as error:
        return dict(code=code, status='unavailable', error=str(error))
    except Exception as error:
        return dict(code=code, status='needs_repair', error=str(error), traceback=traceback.format_exc())


def main():
    global EXPECTED, NATIVE_CODES, SAMPLE_CODES, UNCHANGED, START
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--codes', nargs='+')
    parser.add_argument('--workers', type=int, default=16, choices=(4, 8, 16))
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('wenjie only')
    START = time.perf_counter()
    args.output.mkdir(parents=True, exist_ok=True)
    if sha(REFERENCE) != REFERENCE_SHA:
        raise ValueError('STOP_REFERENCE_HEADER_HASH_MISMATCH')
    reference = prior.read_acceptance_receipt(REFERENCE)
    EXPECTED = {r['code']:r for r in reference['records'] if r['status']=='completed' and r['code']!='302132'}
    if len(EXPECTED) != 2888:
        raise ValueError('reference population differs')
    pilot = prior.read_acceptance_receipt(PILOT)
    NATIVE_CODES = {r['code'] for r in pilot['records'] if r['status']=='completed' and r['code']!='302132'}
    if len(NATIVE_CODES) != 30:
        raise ValueError('r2 representative population differs: '+str(sorted(NATIVE_CODES)))
    SAMPLE_CODES = {r['code'] for r in json.loads(SAMPLE.read_text())['selected']}
    if len(SAMPLE_CODES) != 27:
        raise ValueError('original sample population differs')
    identity = common.prepare()
    common.ENGINE.config = replace(common.ENGINE.config, replay_options=source.REPLAY)
    if source.REPLAY.version != 'szse-matching-episodes-v6':
        raise ValueError('v6 required')
    if list(common.COLUMNS) != reference['identity']['columns']:
        raise ValueError('reference column axis differs')
    UNCHANGED = np.array([not public_revision_reasons(c) for c in common.COLUMNS])
    def cost(code):
        return sum(EXPECTED[code]['timing'][v]['cpu_seconds'] for v in ('px', 'act'))
    codes = sorted(args.codes or EXPECTED, key=lambda c:(c!='000725', -cost(c), c))
    identity.update(reference=str(REFERENCE), reference_sha256=REFERENCE_SHA, raw_queries=0,
        replay=source.REPLAY.metadata(), public_definition='v4', native30=sorted(NATIVE_CODES),
        sample27=sorted(SAMPLE_CODES), ordered_codes=codes, workers=args.workers,
        unaffected_columns=[c for c, keep in zip(common.COLUMNS, UNCHANGED) if keep],
        memory_admission=dict(worker_gib=4, shared_gib=16, planned_gib=16+4*args.workers, guard_gib=100))
    save_receipt(args.output/'identity.json.gz', identity)
    print(json.dumps(dict(stage='prepared', codes=len(codes), first=codes[0], native30=len(NATIVE_CODES)), ensure_ascii=False), flush=True)
    records, samples, stop = [], [resource_sample()], threading.Event()
    def sample():
        while not stop.wait(5):
            samples.append(resource_sample())
    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('fork')) as pool:
        futures = {pool.submit(worker, code):code for code in codes}
        for future in as_completed(futures):
            row = future.result()
            records.append(row)
            print(json.dumps(dict(code=row['code'], status=row['status'], completed=len(records),
                                  total=len(codes), error=row.get('error')), ensure_ascii=False), flush=True)
            if len(records) % 64 == 0 or row['status']=='needs_repair':
                prior.save_acceptance_receipt(args.output/'progress.json.gz', dict(identity=identity, records=records))
    stop.set()
    sampler.join()
    samples.append(resource_sample())
    receipt = dict(identity=identity, records=sorted(records, key=lambda r:r['code']),
        wall_seconds=time.perf_counter()-START, cpu_samples=samples,
        engine_runs=dict(public=2*sum(r['status']=='completed' for r in records),
                         native=sum(r.get('native30', False) for r in records)))
    prior.save_acceptance_receipt(args.output/'full.json.gz', receipt)
    write(args.output/'resources.json', dict(wall_seconds=receipt['wall_seconds'], cpu_samples=samples,
        worker_cpu_seconds=sum(r.get('cpu_seconds', 0.) for r in records),
        failed=[dict(code=r['code'], error=r.get('error')) for r in records if r['status']=='needs_repair']))
    return int(any(r['status']=='needs_repair' for r in records))


if __name__ == '__main__':
    raise SystemExit(main())
