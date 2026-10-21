"""wenjie 认证缓存上的可见输入正确性验收，固定 v6，不设速度门。"""
from __future__ import annotations

import argparse
import hashlib
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from contextlib import ExitStack
import json
import multiprocessing
import os
from collections import Counter
from pathlib import Path
import sys
import subprocess
import threading
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

import run_sse_visible_substitution as source
from algobench.audits.visible_factors import read_receipt, save_receipt
from sse_visible_acceptance_diagnostics import UnavailableStockDay, validate_stock_day, queue_residual_only

common = source.common
REFERENCE = Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-substitution-20261021/delivery/reference.json.gz')
INTEGRITY = False
QUEUE = False
SHARDS = {}


def read_acceptance_receipt(path):
    receipt = read_receipt(path)
    if 'record_shards' in receipt:
        records = []
        for item in receipt['record_shards']:
            source_path = Path(path).parent/item['path']
            if common.sha(source_path) != item['sha256']:
                raise ValueError('验收结果分片哈希不符: '+str(source_path))
            rows = read_receipt(source_path)['records']
            if len(rows)!=item['records']:
                raise ValueError('验收结果分片记录数不符')
            records.extend(rows)
        receipt['records'] = records
    return receipt


def save_acceptance_receipt(path, receipt):
    if len(receipt['records'])<=64:
        save_receipt(path,receipt)
        return
    directory = path.with_name(path.name.removesuffix('.json.gz')+'-parts')
    index = []
    for start in range(0,len(receipt['records']),64):
        rows = receipt['records'][start:start+64]
        target = directory/f'records-{start//64:04}.json.gz'
        cached = SHARDS.get(str(target))
        if cached is None or cached['records']!=len(rows):
            save_receipt(target,dict(records=rows))
            cached = dict(path=str(target.relative_to(path.parent)),records=len(rows),
                sha256=common.sha(target),bytes=target.stat().st_size)
            SHARDS[str(target)] = cached
        index.append(cached)
    header = {k:v for k,v in receipt.items() if k!='records'}
    save_receipt(path,dict(header,record_shards=index,record_count=len(receipt['records'])))


def hidden_mutation(raw, events, replay, facts, encoding):
    """只扰动原生回放之后因子本可误读的隐字段，盘口和公开分类固定。"""
    price, kind = encoding
    pure_ids = facts.index[~facts.has_add]
    changed_order = raw[0].copy()
    changed_order['ord_type'] = kind
    changed_order.loc[changed_order.order_id.isin(pure_ids), 'price'] = price/10000.
    changed_events = common.events_from_tables(changed_order, raw[1], raw[2], common.CONFIG,
        continuous_only=False, passthrough_vendor_side=True)
    life = replay.lifecycle.copy()
    prestate = replay.event_prestate.copy()
    prestate.attrs = dict(prestate.attrs)

    def mutate(frame, key, names):
        if 'ord_type' in frame:
            frame['ord_type'] = kind
        selected = frame[key].isin(pure_ids)
        for name in names:
            if name in frame:
                frame[name] = frame[name].astype(float)
                frame.loc[selected, name] = price

    mutate(life, 'order_id', ('submit_price_tick','effective_price_tick_pre','amount_reference_price_tick_pre'))
    mutate(prestate, 'action_order_id', ('effective_price_tick_pre','amount_reference_price_tick_pre'))
    selected = prestate.event_leg.eq('order') & prestate.action_order_id.isin(pure_ids)
    prestate['price_tick'] = prestate.price_tick.astype(float)
    prestate.loc[selected, 'price_tick'] = price
    holder = prestate.attrs.get('szse_post_state_frame')
    if holder is not None:
        post = holder.frame.copy()
        mutate(post, 'action_order_id', ('effective_price_tick_pre','amount_reference_price_tick_pre'))
        selected = post.event_leg.eq('order') & post.action_order_id.isin(pure_ids)
        post['price_tick'] = post.price_tick.astype(float)
        post.loc[selected, 'price_tick'] = price
        prestate.attrs['szse_post_state_frame'] = type(holder)(post)
    return changed_events, SimpleNamespace(lifecycle=life, event_prestate=prestate)


def compare_public_tables(left, right):
    for name in ('events', 'lifecycle', 'event_prestate'):
        a, b = getattr(left, name), getattr(right, name)
        aa, bb = a.copy(deep=False), b.copy(deep=False)
        aa.attrs, bb.attrs = {}, {}
        try:
            pd.testing.assert_frame_equal(aa, bb, check_exact=True)
        except AssertionError:
            different = [c for c in aa if c not in bb or not aa[c].equals(bb[c])]
            raise AssertionError('公开输入不一致: '+name+'; columns='+str(different)) from None
        ah, bh = a.attrs.get('szse_post_state_frame'), b.attrs.get('szse_post_state_frame')
        if (ah is None) != (bh is None):
            raise AssertionError('公开后态持有者不一致')
        if ah is not None:
            aa, bb = ah.frame.copy(deep=False), bh.frame.copy(deep=False)
            aa.attrs, bb.attrs = {}, {}
            try:
                pd.testing.assert_frame_equal(aa, bb, check_exact=True)
            except AssertionError:
                different = [c for c in aa if c not in bb or not aa[c].equals(bb[c])]
                raise AssertionError('公开后态输入不一致; columns='+str(different)) from None


def branch_reductions(stack, facts, rows):
    from algobench.formal_pair_reducers import PairReducerSink
    original = PairReducerSink.finish
    pure = set(facts.index[~facts.has_add])

    def append(frame, member, domain):
        if frame.empty or 'edge_score' not in frame:
            return
        if 'response_source' in frame:
            grouped = frame.groupby(['side', 'response_source'], sort=False)
        else:
            grouped = (((side, member), group) for side, group in frame.groupby('side', sort=False))
        for (side, branch), group in grouped:
            is_pure = group.replacement_order_id.isin(pure)
            rows.append(dict(member=member, branch=str(branch), side=str(side), domain=domain,
                total_score=float(group.edge_score.sum()), pure_score=float(group.loc[is_pure, 'edge_score'].sum()),
                rows=len(group), pure_rows=int(is_pure.sum())))

    def finish(sink, **kwargs):
        result = original(sink, **kwargs)
        for spec in sink.plan.transform_specs:
            frame = result.transformed_local_best.get(spec.identity)
            if frame is not None:
                append(frame, spec.params.registered_logic, 'response_local_best_edges')
        for spec in sink.plan.bbo_specs:
            result_bbo = result.bbo_results.get(spec.identity)
            if result_bbo is not None:
                append(result_bbo.matches, spec.params.registered_logic, 'bbo_global_matched_edges')
        return result
    stack.enter_context(patch.object(PairReducerSink, 'finish', finish))


def measured_evaluate(code, events, baselines, plan, *, factor_input=None, facts=None, trace=False):
    samples = Counter()
    stopped = threading.Event()
    main_thread = threading.get_ident()

    def sample():
        while not stopped.wait(.1):
            frame = sys._current_frames().get(main_thread)
            while frame is not None:
                filename = frame.f_code.co_filename
                if 'algobench' in filename:
                    samples[(filename, frame.f_code.co_name, frame.f_lineno)] += 1
                frame = frame.f_back

    sampler = threading.Thread(target=sample, daemon=True) if code == '000725' else None
    branches, diagnostic = [], []
    with ExitStack() as stack:
        if facts is not None:
            branch_reductions(stack, facts, branches)
        if trace:
            from audit_sse_visible_legacy import branch_trace
            branch_trace(stack, facts, diagnostic)
        if sampler is not None:
            sampler.start()
        try:
            values, capture, timing = common.evaluate(events, baselines, plan, factor_input=factor_input)
        finally:
            stopped.set()
            if sampler is not None:
                sampler.join(timeout=2.)
    timing['sampled_stacks'] = [dict(file=k[0], function=k[1], line=k[2], samples=v)
                               for k, v in samples.most_common(80)]
    return values, capture, timing, branches, diagnostic


def visible_worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    try:
        import algobench.formal_engine as module
        from algobench.sse_visible_input import substitute_public_input
        from algobench.depth_match_panel import project_depth_match_events
        from algobench.depth_match_factors import aggregate_depth_match
        raw, events, plan, facts, baselines = source.stock_inputs(code)
        validate_stock_day(raw, events, plan, source.REPLAY, common.DAY)
        book_projection = project_depth_match_events(events, replay_plan=plan)
        native_depth, native_diag = aggregate_depth_match(book_projection)
        public_depth, public_diag = common.public_depth_projection(book_projection, events, facts)
        depth = dict(native=native_diag, visible=public_diag)
        original_replay = module.build_formal_event_replay
        cached = []

        def replay(*args, **kwargs):
            if not cached:
                cached.append(original_replay(*args, **kwargs))
            return cached[0]

        outputs, timing, unions, trace, audits = {}, {}, {}, {}, {}
        queue_rows = []
        with patch.object(module, 'build_formal_event_replay', replay):
            values, native_capture, timing['native'], _, _ = measured_evaluate(code, events, baselines, plan)
            outputs['native'] = common.aligned_values({**values, **native_depth}).tolist()
            if QUEUE:
                with queue_residual_only(facts, queue_rows):
                    values, _, timing['native_residual'], _, _ = measured_evaluate(code, events, baselines, plan)
                outputs['native_residual'] = common.aligned_values({**values, **native_depth}).tolist()
            for variant in ('px', 'act'):
                before = time.process_time()
                public = substitute_public_input(events, cached[0], facts, variant=variant)
                adapter_cpu = time.process_time()-before
                values, capture, timing[variant], branches, rows = measured_evaluate(code,
                    public.events, baselines, None, factor_input=public, facts=facts, trace=code == '300577')
                timing[variant]['adapter_cpu_seconds'] = adapter_cpu
                outputs[variant] = common.aligned_values({**values, **public_depth}).tolist()
                unions[variant] = common.compare_union(native_capture, capture)
                trace[variant] = dict(rows=rows, member_scores={name:dict(
                    finite=int(np.isfinite(v).sum()), positive=int((v > 0).sum()), sum=float(np.nansum(v)))
                    for name, v in capture['scores'].items() if name.startswith(('f38_', 'f40_', 'f41_', 'f43_', 'f51_'))},
                    template_branches=capture['branch_rows'], selected_classic_branches=branches,
                    order_score_contributions={member:dict(total_score=float(np.nansum(scores)),
                        pure_score=float(np.nansum(scores[np.isin(capture['ids'], facts.index[~facts.has_add])])),
                        orders=len(scores)) for member, scores in capture['scores'].items()})
                audits[variant] = []
                if INTEGRITY:
                    for encoding in ((0., 'M'), (-987654321., 'UNPUBLISHED')):
                        changed_events, changed_replay = hidden_mutation(raw, events, cached[0], facts, encoding)
                        changed = substitute_public_input(changed_events, changed_replay, facts, variant=variant)
                        compare_public_tables(public, changed)
                        dm_cpu = time.process_time()
                        changed_depth, _ = common.public_depth_projection(book_projection, changed.events, facts)
                        dm_seconds = time.process_time()-dm_cpu
                        changed_values, _, changed_timing, _, _ = measured_evaluate(code,
                            changed.events, baselines, None, factor_input=changed)
                        compared = common.differences(outputs[variant],
                            common.aligned_values({**changed_values, **changed_depth}), bitwise=True)
                        if not compared['passed']:
                            raise AssertionError('隐藏字段扰动改变输出: '+str(compared))
                        audits[variant].append(dict(encoding=encoding, input_tables_bitwise_equal=True,
                            output_columns=compared, timing=changed_timing,
                            dm_recomputed_columns=len(changed_depth), dm_cpu_seconds=dm_seconds))
                        del changed, changed_replay, changed_events
                del public, capture
        result = dict(code=code, status='completed', values=outputs, timing=timing,
            union=unions, trace=trace, audits=audits, depth=depth, public_orders=len(facts),
            pure_orders=int((~facts.has_add).sum()), queue_events=queue_rows,
            native_depth_values=native_depth)
    except UnavailableStockDay as error:
        result = dict(code=code, status='unavailable', reason=str(error), availability=error.evidence)
    except Exception as error:
        result = dict(code=code, status='error', error=str(error), traceback=traceback.format_exc())
    result.update(cpu_seconds=time.process_time()-cpu, wall_seconds=time.perf_counter()-started)
    return result


def native_worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    try:
        from algobench.depth_match_panel import project_depth_match_events
        from algobench.depth_match_factors import aggregate_depth_match
        raw, events, plan, _, baselines = source.stock_inputs(code)
        validate_stock_day(raw, events, plan, source.REPLAY, common.DAY)
        depth, diagnostics = aggregate_depth_match(project_depth_match_events(events, replay_plan=plan))
        values, _, timing = common.evaluate(events, baselines, plan)
        result = dict(code=code, status='completed', values={**values, **depth},
                      timing=timing, depth=diagnostics)
    except UnavailableStockDay as error:
        result = dict(code=code, status='unavailable', reason=str(error), availability=error.evidence)
    except Exception as error:
        result = dict(code=code, status='error', error=str(error), traceback=traceback.format_exc())
    result.update(cpu_seconds=time.process_time()-cpu, wall_seconds=time.perf_counter()-started)
    return result


def main():
    global INTEGRITY, QUEUE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    parser.add_argument('--mode', choices=('default', 'sample', 'full'), default='default')
    parser.add_argument('--codes', nargs='+')
    parser.add_argument('--integrity', action='store_true')
    parser.add_argument('--queue', action='store_true')
    parser.add_argument('--resume', type=Path)
    args = parser.parse_args()
    INTEGRITY = args.integrity or args.mode == 'full'
    QUEUE = args.queue or args.mode == 'full'
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('只能在 wenjie 执行')
    started = time.perf_counter()
    reference = read_receipt(REFERENCE)
    identity = common.prepare()
    identity['scientific_source_sha256'] = scientific_source_identity()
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
    depth_reference = read_receipt(common.ROOT/'reports/2026-10/2026-10-21-sse-visible-v3-substitution-acceptance-evidence/historical-depth-trace.json.gz')
    if depth_reference['identity']['code_revision'] != reference['identity']['code_revision']:
        raise ValueError('补充 DM 参考版本不同')
    read_seconds = time.perf_counter()-started
    records = []
    compute = time.perf_counter()
    available = set(c for c in common.INDICES['order'] if c.startswith(('00', '30')))
    codes = (list(source.NATIVE_CODES) if args.mode == 'default' else
             common.sample_codes(available) if args.mode == 'sample' else list(available))
    codes = args.codes or codes
    if args.mode == 'sample' and not args.codes:
        codes = list(dict.fromkeys([*codes, *source.NATIVE_CODES,
            *[c for c,v in legacy_values(reference).items() if 'px' in v]]))
    ranked = source.population(available).set_index('code').N
    codes = sorted(codes, key=lambda c: (-int(ranked[c]), c))
    class12 = common.INVENTORY.loc[common.INVENTORY.recommended_class.isin([1, 2]), 'column'].tolist()
    if len(class12) != 86:
        raise ValueError('第 1/2 类必须包含 86 列')
    selected12 = np.array([common.COLUMNS.index(c) for c in class12])
    legacy = {r['code']: r.get('values', {}) for r in reference['records']}
    resumed = None
    if args.resume:
        resumed = read_acceptance_receipt(args.resume)
        if {k:v for k,v in resumed['identity'].items() if k!='code_revision'} != {
                k:v for k,v in identity.items() if k!='code_revision'}:
            raise ValueError('恢复材料的科学代码、缓存、参数或环境身份不符')
        if not resumed.get('integrity') or not resumed.get('queue_sensitivity'):
            raise ValueError('恢复材料必须包含实际 DM 双扰动及 W7 对照')
        records = [r for r in resumed['records'] if r['code'] in codes and r['status'] in ('completed','unavailable')]
        for record in records:
            if record['status']=='completed' and any(len(record['audits'][v])!=2 for v in ('px','act')):
                raise ValueError('恢复材料的双扰动检查不完整')
    done = {r['code'] for r in records}
    with ProcessPoolExecutor(max_workers=args.workers,
            mp_context=multiprocessing.get_context('fork')) as pool:
        futures = [pool.submit(native_worker if args.mode == 'default' else visible_worker, code) for code in codes if code not in done]
        for future in as_completed(futures):
            record = future.result()
            if record['status'] == 'completed' and args.mode == 'default':
                values = record['values']
                record['reference_comparison'] = common.differences(golden[record['code']],
                    common.aligned_values(values), bitwise=True)
                record['scope344_values'] = {c: values[c] for c in columns344}
                reference_values = dict(zip(common.COLUMNS,golden[record['code']]))
                reference_values.update(depth_reference['depth'][record['code']])
                left = np.array([reference_values[c] for c in columns344],float)
                right = np.array([values[c] for c in columns344],float)
                equal = (left.view(np.uint64)==right.view(np.uint64)) | (np.isnan(left)&np.isnan(right))
                record['scope344_comparison'] = dict(passed=bool(equal.all()),
                    changed_columns=[c for c,ok in zip(columns344,equal) if not ok], compared_columns=len(columns344))
                record['status'] = ('passed' if record['reference_comparison']['passed'] and equal.all() else 'needs_repair')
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
                    old = dict(zip(common.COLUMNS,golden[record['code']]))
                    old.update(depth_reference['depth'][record['code']])
                    new = dict(zip(common.COLUMNS,record['values']['native']))
                    new.update(record['native_depth_values'])
                    a,b = (np.array([v[c] for c in columns344],float) for v in (old,new))
                    equal = (a.view(np.uint64)==b.view(np.uint64)) | (np.isnan(a)&np.isnan(b))
                    record['scope344_comparison'] = dict(passed=bool(equal.all()),compared_columns=len(columns344),
                        changed_columns=[c for c,ok in zip(columns344,equal) if not ok])
                record['status'] = 'completed'
            records.append(record)
            print(json.dumps({k: v for k, v in record.items()
                  if k in ('code', 'status', 'error', 'traceback', 'cpu_seconds', 'wall_seconds', 'class12')}, ensure_ascii=False), flush=True)
            receipt = dict(schema='sse-visible-substitution-acceptance-r2-v1', identity=identity,
                reference_path=str(REFERENCE), reference_revision=reference['identity']['code_revision'],
                reference_columns=len(common.COLUMNS), scope344_columns=columns344,
                scope344_without_saved_reference=sorted(set(columns344)-set(common.COLUMNS)),
                records=records, workers=args.workers, read_seconds=read_seconds,
                mode=args.mode, selected_codes=codes, class12_columns=class12,
                compute_seconds=time.perf_counter()-compute, wall_seconds=time.perf_counter()-started,
                new_queries=0, persisted_raw_rows=0, persisted_order_scores=0,
                integrity=INTEGRITY, queue_sensitivity=QUEUE, population=len(codes),
                available_count=sum(r['status'] in ('passed','completed') for r in records),
                unavailable=[{k:r[k] for k in ('code','reason','availability')} for r in records if r['status']=='unavailable'])
            if resumed is not None:
                receipt.update(resumed_from=str(args.resume),resumed_records=len(done),
                    resumed_wall_seconds=resumed['wall_seconds'],resumed_compute_seconds=resumed['compute_seconds'])
            if len(records) % 128 == 0 or record['status'] in ('error','unavailable','needs_repair') or len(records) == len(codes):
                save_acceptance_receipt(args.output, receipt)
    return 0 if all(r['status'] in ('passed', 'completed', 'unavailable') for r in records) else 2


def legacy_values(reference):
    return {r['code']:r.get('values',{}) for r in reference['records']}


def scientific_source_identity():
    names = subprocess.check_output(['git','-c','core.quotepath=false','ls-files',
        '因子/algobench/src','因子/algobench/configs','lv2_snapshot_workspace/src',
        'scripts/run_sse_visible_substitution_acceptance.py','scripts/run_sse_visible_v3_acceptance.py',
        'scripts/run_sse_visible_substitution.py','scripts/sse_visible_acceptance_diagnostics.py'],text=True).splitlines()
    digest = hashlib.sha256()
    for name in sorted(names):
        digest.update(name.encode('utf-8')+b'\0')
        digest.update((common.ROOT/name).read_bytes())
    return digest.hexdigest()


if __name__ == '__main__':
    raise SystemExit(main())
