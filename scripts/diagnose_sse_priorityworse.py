"""wenjie v6 认证输入上的 priorityworse 匹配对象与匹配后置零诊断。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import replace
import json
import multiprocessing
import os
from pathlib import Path
import time
from unittest.mock import patch

import numpy as np
import pandas as pd

import run_sse_public_corrections as run
from algobench.audits.server_inputs import OLD, sha, write
from algobench.audits.visible_factors import read_receipt, save_receipt
from summarize_sse_substitution_acceptance_r2 import exact_equal

V4 = Path('/home/wenjie/hdd-store/outputs/sirui/sse-public-retreat-pure-passivity-20261022/market/full.json.gz')
MEMBER = 'f16_priorityworse_c'
EXPECTED, CURRENT = {}, {}


def verify_cache():
    certified = read_receipt(Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-factor-contract-20261016/G0-sample.json.gz'))
    if certified['status'] != 'passed':
        raise ValueError('STOP_CERTIFIED_CACHE_MANIFEST_NOT_PASSED')
    items = []
    for table in ('order', 'trade', 'cancel'):
        path = OLD/'szse-input'/(table+'-complete.json')
        if sha(path) != certified['sources'][table]['sha256']:
            raise ValueError('STOP_CERTIFIED_CACHE_MANIFEST_HASH_MISMATCH '+str(path))
        items.extend(json.loads(path.read_text())['files'])
    def verify(item):
        if sha(item['path']) != item['sha256']:
            raise ValueError('STOP_CERTIFIED_CACHE_SHARD_HASH_MISMATCH '+item['path'])
        return dict(path=item['path'], sha256=item['sha256'], bytes=Path(item['path']).stat().st_size)
    with ThreadPoolExecutor(max_workers=16) as pool:
        return list(pool.map(verify, items))


class PriorityObserver:
    def __init__(self, facts, *, offline=False):
        self.facts, self.offline = facts, offline
        self.edges, self.horizons = {}, {}
        self.alternative = self.alternative_edges = self.unzeroed = None

    @contextmanager
    def activate(self):
        import algobench.formal_engine as engine
        import algobench.formal_scorers as scorers
        original = scorers._matched_pair_output
        aggregate = engine._StockDayExecution._aggregate_specification
        observer = self
        def matched(artifacts, name, edges, params):
            output = original(artifacts, name, edges, params)
            if name.startswith('queue_priority_component:'):
                observer.edges[name.split(':')[-1]] = edges.copy(deep=True)
                if observer.offline and name.endswith(':priorityworse'):
                    shared = {}
                    def collect(a, n, e, p):
                        shared['edges'] = e.copy(deep=True)
                        return original(a, n, e, p)
                    with patch.object(scorers, '_matched_pair_output', collect):
                        observer.unzeroed = scorers.score_queue_priority_component(artifacts, replace(params, display_only=False))
                    zeroed = shared['edges']
                    pure = zeroed.replacement_order_id.isin(observer.facts.index[~observer.facts.has_add])
                    zeroed.loc[pure, 'edge_score'] = 0.
                    observer.alternative_edges = zeroed
                    observer.alternative = original(artifacts, name, zeroed, replace(params, display_only=False))
            return output
        def reduced(execution):
            result = aggregate(execution)
            if execution.alias.startswith('f16_'):
                observer.horizons[execution.alias] = dict(horizon=execution.horizon,
                    window=execution.engine.config.window_spec, quality=execution.quality_mask.copy(),
                    ids=execution.artifacts.lifecycle.order_id.to_numpy(np.int64),
                    anchors=execution.horizon_anchors.copy())
            return result
        with patch.object(scorers, '_matched_pair_output', matched), patch.object(engine._StockDayExecution, '_aggregate_specification', reduced):
            yield self

    def effective(self, output, ids):
        from algobench.formal_aggregation import factor_observability
        info = self.horizons[MEMBER]
        anchors = info['anchors'] if output.horizon_anchors is None else pd.Series(info['ids']).map(output.horizon_anchors)
        valid = factor_observability(anchors, info['horizon'], window_spec=info['window']).to_numpy(bool) & info['quality']
        values = output.scores.reindex(info['ids']).to_numpy(float)
        return pd.Series(np.where(valid & np.isfinite(values), values, 0.), index=info['ids']).reindex(ids).to_numpy(float)


def ranked_selection(reference, current):
    columns = reference['identity']['columns']
    codes = np.array(sorted(set(EXPECTED) & set(CURRENT)))
    selection, ranks = {'000001': ['fixed'], '300750': ['fixed']}, []
    for side in ('buy', 'sell'):
        column = next(c for c in columns if c.startswith(MEMBER+'__side_'+side+'__'))
        j = columns.index(column)
        native = np.array([EXPECTED[c]['values']['native'][j] for c in codes], float)
        public = np.array([CURRENT[c]['values']['px'][j] for c in codes], float)
        valid = np.isfinite(native) & np.isfinite(public)
        scale = np.median(np.abs(native[valid]))
        if not scale:
            nonzero = np.abs(native[valid & (native != 0)])
            scale = np.median(nonzero) if len(nonzero) else 1.
        relative = np.where(valid, np.abs(public-native)/np.maximum(np.abs(native), scale), -1.)
        order = np.lexsort((codes, -relative))[:10]
        for k in order:
            code = str(codes[k])
            selection.setdefault(code, []).append(column)
            ranks.append(dict(code=code, column=column, relative=float(relative[k]),
                              absolute_difference=float(abs(public[k]-native[k])), rank=len([r for r in ranks if r['column']==column])+1))
    return dict(selected=[dict(code=c, reasons=selection[c]) for c in sorted(selection)], ranks=ranks,
                selection_rule='per-side top10 r2-scaled relative difference, code ascending ties, plus fixed stocks')


def pair_map(edges):
    return {int(old): set(group.replacement_order_id.astype(int))
            for old, group in edges.groupby('cancel_order_id', sort=False)}


def worker(code):
    import algobench.formal_engine as engine
    from algobench.event_windows import canonicalize_event_block, split_event_windows
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.sse_visible_input import substitute_public_input
    started, cpu = time.perf_counter(), time.process_time()
    try:
        raw, events, plan, facts, baselines = run.source.stock_inputs(code)
        run.prior.validate_stock_day(raw, events, plan, run.source.REPLAY, run.common.DAY)
        replay = build_formal_event_replay(split_event_windows(canonicalize_event_block(events, window_spec=run.common.WINDOW)),
            mode='fused', replay_options=run.source.REPLAY, replay_plan=plan)
        native_dm, public_dm, _ = run.common.depth_projection(events, facts, plan)
        captures, observations, timing, checks = {}, {}, {}, {}
        for variant in ('native', 'px'):
            public = substitute_public_input(events, replay, facts, variant=variant, public_definition='v4') if variant!='native' else None
            observer = PriorityObserver(facts, offline=public is not None)
            with observer.activate(), patch.object(engine, 'build_formal_event_replay', lambda *a, **k: replay):
                values, capture, timing[variant] = run.common.evaluate(events if public is None else public.events,
                    baselines, plan if public is None else None, factor_input=public)
            vector = run.common.aligned_values({**values, **(native_dm if public is None else public_dm)})
            expected = EXPECTED[code]['values']['native'] if public is None else CURRENT[code]['values']['px']
            equal = exact_equal(vector, expected)
            if not equal.all():
                raise AssertionError('DIAGNOSTIC_REFERENCE_MISMATCH '+code+'/'+variant+' '+str(np.flatnonzero(~equal)))
            captures[variant], observations[variant] = capture, observer
            checks[variant] = dict(columns=len(equal), bitwise_equal=True)
        native, public = captures['native'], captures['px']
        no, po = observations['native'], observations['px']
        ids = public['ids']
        original_score = pd.Series(native['scores'][MEMBER], index=native['ids']).reindex(ids).to_numpy(float)
        public_score = public['scores'][MEMBER]
        offline = po.effective(po.alternative, ids)
        maps = {v: pair_map(o.edges['priorityworse']) for v, o in observations.items()}
        pure_ids = set(facts.index[~facts.has_add].astype(int))
        changed = {old for old in set(maps['native']) | set(maps['px']) if maps['native'].get(old, set()) != maps['px'].get(old, set())}
        rematched = {old for old in changed if maps['native'].get(old, set()) & pure_ids and maps['px'].get(old, set()) - pure_ids}
        shared = pair_map(po.alternative_edges)
        offline_changed = {old for old in set(shared) | set(maps['px']) if shared.get(old, set()) != maps['px'].get(old, set())}
        related = set(rematched)
        for old in rematched:
            related.update(maps['native'].get(old, set()))
            related.update(maps['px'].get(old, set()))
        aggregation = captures['px']['aggregation']
        rows = []
        for side, direction in (('buy', aggregation.buy_side_mask), ('sell', aggregation.sell_side_mask)):
            selected = aggregation.count_base_mask & direction
            delta, residual = public_score-original_score, offline-original_score
            remask, relmask = np.isin(ids, list(rematched)), np.isin(ids, list(related))
            valid = selected & np.isfinite(delta) & np.isfinite(residual)
            denom = float(aggregation.window_count)
            row = dict(side=side, old_orders_pair_changed=int(sum(int(o) in changed for o in ids[selected])),
                pure_to_display_old_orders=int(sum(int(o) in rematched for o in ids[selected])),
                old_order_absolute_difference=float(np.abs(delta[valid & remask]).sum()),
                related_order_absolute_difference=float(np.abs(delta[valid & relmask]).sum()),
                total_order_absolute_difference=float(np.abs(delta[valid]).sum()),
                offline_order_absolute_residual=float(np.abs(residual[valid]).sum()),
                native_value=float(original_score[selected].sum()/denom), v4_value=float(public_score[selected].sum()/denom),
                offline_value=float(offline[selected].sum()/denom),
                signed_difference=float(delta[valid].sum()), offline_signed_residual=float(residual[valid].sum()))
            total = row['total_order_absolute_difference']
            row['rematched_explanation_share'] = row['related_order_absolute_difference']/total if total else None
            row['offline_absolute_reduction'] = 1-row['offline_order_absolute_residual']/total if total else None
            rows.append(row)
        return dict(code=code, status='completed', checks=checks, rows=rows, timing=timing,
            old_orders_with_pair_change=len(changed), pure_to_display_old_orders=len(rematched),
            public_v4_to_shared_pair_changes=len(offline_changed),
            examples=[dict(old_order_id=o, native_new=sorted(maps['native'].get(o, set())),
                v4_new=sorted(maps['px'].get(o, set())), shared_new=sorted(shared.get(o, set()))) for o in sorted(rematched)[:5]],
            wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
    except run.prior.UnavailableStockDay as error:
        return dict(code=code, status='unavailable', error=str(error))


@contextmanager
def aggregation_capture():
    import algobench.formal_engine as engine
    original = engine.build_formal_proxy_bank
    def bank(**kwargs):
        result = original(**kwargs)
        CAPTURE['aggregation'] = kwargs['aggregation_context']
        return result
    with patch.object(engine, 'build_formal_proxy_bank', bank):
        yield


def observed_worker(code):
    original = run.common.evaluate
    def evaluate(*args, **kwargs):
        global CAPTURE
        CAPTURE = {}
        with aggregation_capture():
            values, capture, timing = original(*args, **kwargs)
        capture.update(CAPTURE)
        return values, capture, timing
    with patch.object(run.common, 'evaluate', evaluate):
        return worker(code)


def main():
    global EXPECTED, CURRENT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--codes', nargs='+')
    args = parser.parse_args()
    if os.environ.get('USER')!='wenjie':
        parser.error('wenjie only')
    args.output.mkdir(parents=True, exist_ok=True)
    checked = verify_cache()
    if sha(run.REFERENCE)!=run.REFERENCE_SHA:
        raise ValueError('STOP_REFERENCE_HEADER_HASH_MISMATCH')
    reference, current = (run.prior.read_acceptance_receipt(p) for p in (run.REFERENCE, V4))
    EXPECTED = {r['code']:r for r in reference['records'] if r['status']=='completed' and r['code']!='302132'}
    CURRENT = {r['code']:r for r in current['records'] if r['status']=='completed' and r['code']!='302132'}
    selection = ranked_selection(reference, current)
    write(args.output/'selection.json', selection)
    codes = args.codes or [r['code'] for r in selection['selected']]
    identity = run.common.prepare()
    run.common.ENGINE.config = replace(run.common.ENGINE.config, replay_options=run.source.REPLAY)
    if run.source.REPLAY.version!='szse-matching-episodes-v6':
        raise ValueError('fixed v6 required')
    started = time.perf_counter()
    records = []
    with ProcessPoolExecutor(max_workers=16, mp_context=multiprocessing.get_context('fork')) as pool:
        for future in as_completed([pool.submit(observed_worker, c) for c in codes]):
            row = future.result()
            records.append(row)
            print(json.dumps(dict(code=row['code'], status=row['status'], completed=len(records), total=len(codes))), flush=True)
    rows = [row for r in records if r['status']=='completed' for row in r['rows']]
    total = sum(r['total_order_absolute_difference'] for r in rows)
    explanation = sum(r['related_order_absolute_difference'] for r in rows)/total if total else 0.
    reduction = 1-sum(r['offline_order_absolute_residual'] for r in rows)/total if total else 0.
    decision = dict(rematched_explanation_share=explanation, offline_absolute_reduction=reduction,
                    implement_w2=bool(explanation>=.5 and reduction>=.5))
    save_receipt(args.output/'w1.json.gz', dict(identity=identity, verified_shards=checked,
        reference=dict(path=str(run.REFERENCE), sha256=sha(run.REFERENCE)),
        v4_reference=dict(path=str(V4), sha256=sha(V4)), selection=selection,
        records=sorted(records, key=lambda r:r['code']), decision=decision,
        wall_seconds=time.perf_counter()-started, raw_queries=0))
    print(json.dumps(decision), flush=True)


if __name__=='__main__':
    main()
