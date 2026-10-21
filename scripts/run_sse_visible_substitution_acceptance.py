"""wenjie 认证缓存上的可见输入正确性验收，固定 v6，不设速度门。"""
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

import numpy as np

import run_sse_visible_substitution as source
from algobench.audits.visible_factors import read_receipt, save_receipt

common = source.common
REFERENCE = Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-substitution-20261021/delivery/reference.json.gz')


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
    with ProcessPoolExecutor(max_workers=args.workers,
            mp_context=multiprocessing.get_context('fork')) as pool:
        futures = [pool.submit(native_worker, code) for code in source.NATIVE_CODES]
        for future in as_completed(futures):
            record = future.result()
            if record['status'] == 'completed':
                values = record['values']
                record['reference_comparison'] = common.differences(golden[record['code']],
                    common.aligned_values(values), bitwise=True)
                record['scope344_values'] = {c: values[c] for c in columns344}
                record['status'] = ('passed' if record['reference_comparison']['passed'] else 'needs_repair')
                record['values'] = common.aligned_values(values).tolist()
            records.append(record)
            print(json.dumps({k: v for k, v in record.items()
                  if k not in ('values', 'scope344_values', 'depth')}, ensure_ascii=False), flush=True)
            receipt = dict(schema='sse-visible-substitution-default-acceptance-v1', identity=identity,
                reference_path=str(REFERENCE), reference_revision=reference['identity']['code_revision'],
                reference_columns=len(common.COLUMNS), scope344_columns=columns344,
                scope344_without_saved_reference=sorted(set(columns344)-set(common.COLUMNS)),
                records=records, workers=args.workers, read_seconds=read_seconds,
                compute_seconds=time.perf_counter()-compute, wall_seconds=time.perf_counter()-started,
                new_queries=0, persisted_raw_rows=0, persisted_order_scores=0)
            save_receipt(args.output, receipt)
    return 0 if all(r['status'] == 'passed' for r in records) else 2


if __name__ == '__main__':
    raise SystemExit(main())
