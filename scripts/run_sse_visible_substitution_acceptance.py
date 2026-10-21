"""wenjie 认证缓存上的可见输入正确性验收，固定 v6，不设速度门。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from contextlib import ExitStack
import json
import multiprocessing
import os
from pathlib import Path
import time
import traceback
from unittest.mock import patch

import numpy as np

import run_sse_visible_substitution as source
from algobench.audits.visible_factors import read_receipt, save_receipt

common = source.common
REFERENCE = Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-substitution-20261021/delivery/reference.json.gz')


def visible_worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    try:
        import algobench.formal_engine as module
        from algobench.sse_visible_input import substitute_public_input
        from audit_sse_visible_legacy import branch_trace
        raw, events, plan, facts, baselines = source.stock_inputs(code)
        native_depth, public_depth, depth = common.depth_projection(events, facts, plan)
        original_replay = module.build_formal_event_replay
        cached = []

        def replay(*args, **kwargs):
            if not cached:
                cached.append(original_replay(*args, **kwargs))
            return cached[0]

        outputs, timing, unions, trace = {}, {}, {}, {}
        with patch.object(module, 'build_formal_event_replay', replay):
            values, native_capture, timing['native'] = common.evaluate(events, baselines, plan)
            outputs['native'] = common.aligned_values({**values, **native_depth}).tolist()
            for variant in ('px', 'act'):
                before = time.process_time()
                public = substitute_public_input(events, cached[0], facts, variant=variant)
                adapter_cpu = time.process_time()-before
                rows = []
                with ExitStack() as stack:
                    if code == '300577':
                        branch_trace(stack, facts, rows)
                    values, capture, timing[variant] = common.evaluate(public.events, baselines, None,
                        factor_input=public)
                timing[variant]['adapter_cpu_seconds'] = adapter_cpu
                outputs[variant] = common.aligned_values({**values, **public_depth}).tolist()
                unions[variant] = common.compare_union(native_capture, capture)
                trace[variant] = dict(rows=rows, member_scores={name:dict(
                    finite=int(np.isfinite(v).sum()), positive=int((v > 0).sum()), sum=float(np.nansum(v)))
                    for name, v in capture['scores'].items() if name.startswith(('f38_', 'f40_', 'f43_', 'f51_'))},
                    template_branches=capture['branch_rows'])
                del public, capture
        result = dict(code=code, status='completed', values=outputs, timing=timing,
            union=unions, trace=trace, depth=depth, public_orders=len(facts),
            pure_orders=int((~facts.has_add).sum()))
    except Exception as error:
        result = dict(code=code, status='error', error=str(error), traceback=traceback.format_exc())
    result.update(cpu_seconds=time.process_time()-cpu, wall_seconds=time.perf_counter()-started)
    return result


def native_worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    try:
        from algobench.depth_match_panel import project_depth_match_events
        from algobench.depth_match_factors import aggregate_depth_match
        _, events, plan, _, baselines = source.stock_inputs(code)
        depth, diagnostics = aggregate_depth_match(project_depth_match_events(events, replay_plan=plan))
        values, _, timing = common.evaluate(events, baselines, plan)
        result = dict(code=code, status='completed', values={**values, **depth},
                      timing=timing, depth=diagnostics)
    except Exception as error:
        result = dict(code=code, status='error', error=str(error), traceback=traceback.format_exc())
    result.update(cpu_seconds=time.process_time()-cpu, wall_seconds=time.perf_counter()-started)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    parser.add_argument('--mode', choices=('default', 'sample', 'full'), default='default')
    parser.add_argument('--codes', nargs='+')
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('只能在 wenjie 执行')
    started = time.perf_counter()
    reference = read_receipt(REFERENCE)
    identity = common.prepare()
    common.ENGINE.config = replace(common.ENGINE.config, replay_options=source.REPLAY)
    identity['replay'] = source.REPLAY.metadata()
    if tuple(reference['identity']['columns']) != common.COLUMNS:
        raise ValueError('参考列身份与当前列清单不同')
    golden = {r['code']: r['values']['native'] for r in reference['records']
              if 'native' in r.get('values', {})}
    if set(golden) != set(source.NATIVE_CODES):
        raise ValueError('五股默认参考不完整')
    scope = json.loads((common.ROOT/'因子/algobench/configs/open5m_corrected_344_scope_v1.json').read_text())
    columns344 = [row['original_column']+('__side_'+row['source'][7:]
                  if row['source'].startswith('cancel_') else '') for row in scope['features']]
    read_seconds = time.perf_counter()-started
    records = []
    compute = time.perf_counter()
    available = set(c for c in common.INDICES['order'] if c.startswith(('00', '30')))
    codes = (list(source.NATIVE_CODES) if args.mode == 'default' else
             common.sample_codes(available) if args.mode == 'sample' else list(available))
    codes = args.codes or codes
    ranked = source.population(available).set_index('code').N
    codes = sorted(codes, key=lambda c: (-int(ranked[c]), c))
    class12 = common.INVENTORY.loc[common.INVENTORY.recommended_class.isin([1, 2]), 'column'].tolist()
    if len(class12) != 86:
        raise ValueError('第 1/2 类必须包含 86 列')
    selected12 = np.array([common.COLUMNS.index(c) for c in class12])
    legacy = {r['code']: r.get('values', {}) for r in reference['records']}
    with ProcessPoolExecutor(max_workers=args.workers,
            mp_context=multiprocessing.get_context('fork')) as pool:
        futures = [pool.submit(native_worker if args.mode == 'default' else visible_worker, code) for code in codes]
        for future in as_completed(futures):
            record = future.result()
            if record['status'] == 'completed' and args.mode == 'default':
                values = record['values']
                record['reference_comparison'] = common.differences(golden[record['code']],
                    common.aligned_values(values), bitwise=True)
                record['scope344_values'] = {c: values[c] for c in columns344}
                record['status'] = ('passed' if record['reference_comparison']['passed'] else 'needs_repair')
                record['values'] = common.aligned_values(values).tolist()
            elif record['status'] == 'completed':
                record['class12'] = {}
                record['legacy_comparison'] = {}
                for variant in ('px', 'act'):
                    left = np.asarray(record['values']['native'], float)
                    right = np.asarray(record['values'][variant], float)
                    equal = (left.view(np.uint64) == right.view(np.uint64)) | (np.isnan(left) & np.isnan(right))
                    record['class12'][variant] = [common.COLUMNS[i] for i in selected12 if not equal[i]]
                    if variant in legacy.get(record['code'], {}):
                        record['legacy_comparison'][variant] = common.differences(
                            legacy[record['code']][variant], right, bitwise=True)
                if record['code'] in golden:
                    record['native_reference'] = common.differences(golden[record['code']],
                        record['values']['native'], bitwise=True)
                record['status'] = 'completed'
            records.append(record)
            print(json.dumps({k: v for k, v in record.items()
                  if k not in ('values', 'scope344_values', 'depth', 'trace', 'timing', 'union')}, ensure_ascii=False), flush=True)
            receipt = dict(schema='sse-visible-substitution-default-acceptance-v1', identity=identity,
                reference_path=str(REFERENCE), reference_revision=reference['identity']['code_revision'],
                reference_columns=len(common.COLUMNS), scope344_columns=columns344,
                scope344_without_saved_reference=sorted(set(columns344)-set(common.COLUMNS)),
                records=records, workers=args.workers, read_seconds=read_seconds,
                mode=args.mode, selected_codes=codes, class12_columns=class12,
                compute_seconds=time.perf_counter()-compute, wall_seconds=time.perf_counter()-started,
                new_queries=0, persisted_raw_rows=0, persisted_order_scores=0)
            save_receipt(args.output, receipt)
    return 0 if all(r['status'] in ('passed', 'completed') for r in records) else 2


if __name__ == '__main__':
    raise SystemExit(main())
