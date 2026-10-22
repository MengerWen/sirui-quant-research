"""wenjie 单日三版本独立任务，全市场逐位回归与 union 充分统计。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager, ExitStack
from dataclasses import replace
import json
import multiprocessing
import os
from pathlib import Path
import threading
import time
import traceback
from unittest.mock import patch

import numpy as np
import pandas as pd

import diagnose_sse_priorityworse as diag
import run_sse_public_corrections as run
from algobench.audits.server_inputs import sha, write
from algobench.audits.visible_factors import save_receipt
from summarize_sse_substitution_acceptance_r2 import exact_equal

EXPECTED, CURRENT, ATTRIBUTION = {}, {}, {}
UNCHANGED = None
DEFINITION = 'v4'
START = 0.
REVISION = ''
ROOTS = ('f16_queueimp_same_c', 'f16_frontkeep_c', 'f16_priorityworse_c', 'f33_bbofollow_c',
         'f76_algo_trend8_align_eventmatch_c', 'f78_algo_trend32_align_eventmatch_c')


def compact_union(capture, *, public):
    from algobench.formal_consensus import FORMAL_FAMILY_GROUPS
    from algobench.sse_visible_v3 import EXCLUDED_MEMBERS
    winners, names = {}, {}
    for family, groups in FORMAL_FAMILY_GROUPS.items():
        members = tuple(m for g in groups for m in g.members)
        matrix = np.column_stack([np.zeros(len(capture['ids'])) if public and m in EXCLUDED_MEMBERS
            else np.nan_to_num(capture['scores'][m], nan=0.) for m in members])
        winners[family] = np.where(matrix.max(axis=1)>0, matrix.argmax(axis=1), -1).astype(np.int16)
        names[family] = ('no_evidence',)+members
    families = capture['families']
    return dict(ids=capture['ids'], union=capture['union'],
        winner=np.where(families.max(axis=1)>0, families.argmax(axis=1), -1).astype(np.int8),
        family_winners=winners, family_names=names)


def confusion(old, new, size):
    return np.bincount((old.astype(np.int64)+1)*size+new.astype(np.int64)+1,
                       minlength=size*size).reshape(size, size).tolist()


def union_statistics(native, public):
    index = pd.Index(native['ids']).get_indexer(public['ids'])
    if (index<0).any():
        raise ValueError('public union identity absent from native')
    x, y = native['union'][index], public['union']
    old, new = native['winner'][index], public['winner']
    families = {}
    for family in ('L', 'P', 'C', 'R'):
        a, b = native['family_winners'][family][index], public['family_winners'][family]
        names = public['family_names'][family]
        active = (a>=0) | (b>=0)
        families[family] = dict(labels=names, confusion=confusion(a, b, len(names)),
            eligible=int(active.sum()), changed=int(np.count_nonzero(active & (a!=b))))
    return dict(moments=dict(n=len(x), x=float(x.sum()), y=float(y.sum()),
        xx=float(x@x), yy=float(y@y), xy=float(x@y)),
        family_winner_changed=int(np.count_nonzero(old!=new)),
        family_winner_eligible=int(np.count_nonzero((old>=0)|(new>=0))),
        family_confusion=confusion(old, new, 5), family_labels=('no_evidence','L','P','C','R'),
        family_member_winners=families)


class AttributionObserver:
    def __init__(self):
        self.edges, self.primitives, self.chains = {}, {}, {}
        self.aggregation = None

    @contextmanager
    def activate(self):
        import algobench.formal_engine as engine
        import algobench.formal_scorers as scorers
        from algobench.formal_structural_calibration import build_f16_priority_primitives
        original_matched, original_chain = scorers._matched_pair_output, scorers._chain_output
        original_bank = engine.build_formal_proxy_bank
        observer = self
        def matched(artifacts, name, edges, params):
            result = original_matched(artifacts, name, edges, params)
            if name.startswith('queue_priority_component:'):
                member = 'f16_'+name.split(':')[-1]+'_c'
                observer.edges[member] = edges.copy(deep=True)
                primitive = build_f16_priority_primitives(edges,
                    artifacts.event_prestate.loc[artifacts.event_prestate.event_leg.eq('cancel')], artifacts.order_prestate)
                observer.primitives[member] = dict(old_ahead=primitive.old_ahead,
                    new_ahead=primitive.new_ahead, directed=primitive.directed_price_ticks,
                    observable=primitive.observable)
            return result
        def chain(artifacts, name, artifact, scores):
            result = original_chain(artifacts, name, artifact, scores)
            if name=='bbo_following_run':
                observer.edges['f33_bbofollow_c'] = artifact.edges.copy(deep=True)
                observer.chains['f33_bbofollow_c'] = artifact.chains.copy(deep=True)
            return result
        def bank(**kwargs):
            result = original_bank(**kwargs)
            observer.aggregation = kwargs['aggregation_context']
            return result
        with patch.object(scorers, '_matched_pair_output', matched), patch.object(scorers, '_chain_output', chain), patch.object(engine, 'build_formal_proxy_bank', bank):
            yield self

    def compact(self, capture, facts, replay):
        ids, axis = capture['ids'], self.aggregation
        visible = facts.reindex(ids)
        native = replay.lifecycle.set_index('order_id').reindex(ids)
        p = np.where(visible.has_add.fillna(False), visible.display_price, visible.execution_price)
        flags = dict(pure=~visible.has_add.fillna(True).to_numpy(bool),
            public_price_differs_native=p!=native.effective_price_tick_pre.to_numpy(float),
            public_quantity_differs_native=visible.quantity.to_numpy(float)!=native.submit_qty.to_numpy(float),
            public_first_time_differs_native=pd.to_datetime(visible.first_time).to_numpy()!=pd.to_datetime(native.submit_ts).to_numpy())
        return dict(ids=ids, scores={m:capture['scores'][m] for m in ROOTS},
            base=axis.count_base_mask, buy=axis.buy_side_mask, sell=axis.sell_side_mask,
            denominator=float(axis.window_count), edges=self.edges, primitives=self.primitives,
            chains=self.chains, flags=flags)


def attribution_selection(columns):
    selected, ranks = {}, []
    codes = np.array(sorted(set(EXPECTED)&set(CURRENT)))
    targets = [(c, v) for c in columns for v in ('px','act')
        if c.startswith(tuple(m+'__' for m in ROOTS))
        and (not c.startswith('f33_') or '__side_buy__' in c)
        and (not c.startswith(('f76_', 'f78_')) or v=='act')]
    for column, version in targets:
        j = columns.index(column)
        left = np.array([EXPECTED[c]['values']['native'][j] for c in codes], float)
        right = np.array([CURRENT[c]['values'][version][j] for c in codes], float)
        finite = np.isfinite(left)&np.isfinite(right)
        scale = np.median(np.abs(left[finite]))
        if not scale:
            positive = np.abs(left[finite & (left!=0)])
            scale = np.median(positive) if len(positive) else 1.
        difference = np.where(finite, np.abs(right-left)/np.maximum(np.abs(left), scale), -1.)
        for rank, k in enumerate(np.lexsort((codes, -difference))[:5], 1):
            code = str(codes[k])
            selected.setdefault(code, []).append((column, version))
            ranks.append(dict(code=code, column=column, version=version, rank=rank, relative=float(difference[k])))
    return selected, ranks


def pair_difference_flags(native, public, member, ids):
    left, right = native['edges'].get(member), public['edges'].get(member)
    if left is None or right is None:
        return {}
    lm, rm = diag.pair_map(left), diag.pair_map(right)
    changed = {old for old in set(lm)|set(rm) if lm.get(old, set())!=rm.get(old, set())}
    affected = set(changed)
    for old in changed:
        affected.update(lm.get(old, set())); affected.update(rm.get(old, set()))
    flags = {'配对对象不同':np.isin(ids, list(affected))}
    if member in native['primitives'] and member in public['primitives']:
        keycols = ['cancel_order_id', 'replacement_order_id', 'cancel_seq']
        a = left[keycols].copy(); b = right[keycols].copy()
        for name in ('old_ahead', 'new_ahead', 'directed', 'observable'):
            a[name], b[name] = native['primitives'][member][name], public['primitives'][member][name]
        joined = a.merge(b, on=keycols, suffixes=('_native','_public'))
        definitions = [
            ('公开价格改变同价判据', (joined.directed_native.eq(0)!=joined.directed_public.eq(0)).to_numpy()),
            ('即时完成新单前排量置零', ~exact_equal(joined.new_ahead_native, joined.new_ahead_public)),
            ('旧单前排量口径', ~exact_equal(joined.old_ahead_native, joined.old_ahead_public)),
            ('优先级可观测域不同', joined.observable_native.to_numpy()!=joined.observable_public.to_numpy()),
        ]
        for reason, mask in definitions:
            endpoints = np.concatenate([joined.loc[mask, c].to_numpy(np.int64) for c in keycols[:2]])
            flags[reason] = np.isin(ids, endpoints)
    if member in native['chains'] and member in public['chains']:
        a, b = native['chains'][member], public['chains'][member]
        def chain_by_order(frame):
            return {int(oid):row for row in frame.itertuples(index=False) for oid in row.order_ids}
        ac, bc = chain_by_order(a), chain_by_order(b)
        changed_membership, changed_residual, changed_repricing = [], [], []
        for oid in set(ac)&set(bc):
            x,y=ac[oid],bc[oid]
            if set(x.order_ids)!=set(y.order_ids):changed_membership.append(oid)
            elif x.bbo_follow_residual_mean!=y.bbo_follow_residual_mean:changed_residual.append(oid)
            elif x.repricing_edge_fraction!=y.repricing_edge_fraction:changed_repricing.append(oid)
        flags['匹配后的链成员不同']=np.isin(ids,changed_membership)
        flags['同链BBO跟随残差不同']=np.isin(ids,changed_residual)
        flags['同链非零价变边比例不同']=np.isin(ids,changed_repricing)
    return flags


def decompose_stock(code, captures):
    native, px, act = (captures[v] for v in ('native','px','act'))
    ids = native['ids']
    def align(values, source):
        return pd.Series(values, index=source['ids']).reindex(ids, fill_value=0.).to_numpy()
    rows, checks = [], []
    for column, version in ATTRIBUTION[code]:
        member, side = column.split('__')[0], 'buy' if '__side_buy__' in column else 'sell'
        public = captures[version]
        old = np.asarray(native['scores'][member], float)
        new = align(public['scores'][member], public)
        selected_old = native['base'] & native[side]
        selected_new = align(public['base'] & public[side], public).astype(bool)
        before = np.where(selected_old, np.nan_to_num(old, nan=0.)/native['denominator'], 0.)
        after = np.where(selected_new, np.nan_to_num(new, nan=0.)/public['denominator'], 0.)
        delta = after-before
        parts = []
        if member.startswith(('f76_', 'f78_')) and version=='act':
            middle = align(px['scores'][member], px)
            middle = np.where(align(px['base'] & px[side], px), np.nan_to_num(middle, nan=0.)/px['denominator'], 0.)
            parts.append(('act 版追价口径', after-middle, 'same_public_input_px_to_act_counterfactual'))
            residual = middle-before
        else:
            residual = delta.copy()
        flags = pair_difference_flags(native, public, member, ids)
        for reason, flag in flags.items():
            piece = np.where(flag, residual, 0.)
            parts.append((reason, piece, 'observed_matching_or_primitive_difference'))
            residual = np.where(flag, 0., residual)
        for name, reason in (('public_price_differs_native','公开pX或挂出价与原有效价不同'),
                             ('public_quantity_differs_native','Qv与原申报量不同'),
                             ('public_first_time_differs_native','首条公开消息与提交时刻不同')):
            flag = native['flags'][name] | align(public['flags'][name], public).astype(bool)
            piece = np.where(flag, residual, 0.)
            parts.append((reason, piece, 'observed_contract_difference_group'))
            residual = np.where(flag, 0., residual)
        parts.append(('未解释', residual, 'unattributed'))
        reconstructed = sum(p for _, p, _ in parts)
        if not np.allclose(reconstructed, delta, rtol=5e-12, atol=5e-14):
            raise AssertionError('attribution does not close '+code+'/'+column+'/'+version)
        for reason, piece, status in parts:
            mask = piece!=0.
            if not mask.any():
                continue
            rows.append(dict(code=code, column=column, version=version, reason=reason,
                causal_status=status, orders=int(mask.sum()), signed_contribution=float(piece.sum()),
                absolute_contribution=float(np.abs(piece).sum()),
                examples=[dict(order_id=int(ids[i]), native_contribution=float(before[i]),
                    public_contribution=float(after[i]), attributed_difference=float(piece[i])) for i in np.flatnonzero(mask)[:3]]))
        checks.append(dict(code=code,column=column,version=version,native_value=float(before.sum()),
            public_value=float(after.sum()),difference=float(delta.sum()),
            absolute_order_difference=float(np.abs(delta).sum()),
            closure_maximum=float(np.max(np.abs(reconstructed-delta), initial=0.))))
    return rows, checks


def evaluate_task(task):
    code, variant = task
    started, cpu = time.perf_counter(), time.process_time()
    try:
        import algobench.formal_engine as engine
        from algobench.event_windows import canonicalize_event_block, split_event_windows
        from algobench.formal_event_replay import build_formal_event_replay
        from algobench.sse_visible_input import substitute_public_input
        raw, events, plan, facts, baselines = run.source.stock_inputs(code)
        run.prior.validate_stock_day(raw,events,plan,run.source.REPLAY,run.common.DAY)
        replay = build_formal_event_replay(split_event_windows(canonicalize_event_block(events,window_spec=run.common.WINDOW)),
            mode='fused', replay_options=run.source.REPLAY, replay_plan=plan)
        native_dm, public_dm, _ = run.common.depth_projection(events, facts, plan)
        public = None if variant=='native' else substitute_public_input(events,replay,facts,variant=variant,public_definition=DEFINITION)
        observer = AttributionObserver()
        with ExitStack() as stack:
            stack.enter_context(patch.object(engine, 'build_formal_event_replay', lambda *a,**k:replay))
            if code in ATTRIBUTION:
                stack.enter_context(observer.activate())
            values, capture, timing = run.common.evaluate(events if public is None else public.events,
                baselines, plan if public is None else None, factor_input=public)
        vector = run.common.aligned_values({**values, **(native_dm if public is None else public_dm)})
        reference = EXPECTED[code]['values']['native'] if public is None else CURRENT[code]['values'][variant]
        equal = exact_equal(vector, reference)
        keep = np.ones(len(vector), bool) if public is None else UNCHANGED
        class12 = run.common.INVENTORY.set_index('column').reindex(run.common.COLUMNS).recommended_class.isin((1,2)).to_numpy()
        domain_equal = exact_equal(vector, EXPECTED[code]['values']['native'])
        if not equal[keep].all() or public is not None and not domain_equal[class12].all():
            raise AssertionError('BITWISE_REGRESSION_MISMATCH '+str([c for c,s,k in zip(run.common.COLUMNS,equal,keep) if k and not s]))
        return dict(code=code,variant=variant,status='completed',execution_revision=REVISION,values=vector.tolist(),timing=timing,
            checks=dict(reference_columns=int(keep.sum()),reference_bitwise_equal=True,
                        class12_columns=int(class12.sum()),class12_bitwise_equal=bool(domain_equal[class12].all())),
            union_capture=compact_union(capture, public=public is not None),
            attribution_capture=observer.compact(capture,facts,replay) if code in ATTRIBUTION else None,
            task_start=started-START,task_finish=time.perf_counter()-START,
            wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)
    except run.prior.UnavailableStockDay as error:
        return dict(code=code,variant=variant,status='unavailable',error=str(error))
    except Exception as error:
        return dict(code=code,variant=variant,status='needs_repair',error=str(error),traceback=traceback.format_exc())


def worker(task):
    from algobench.formal_worker_memory import reclaim_worker_memory
    result=evaluate_task(task)
    started,cpu=time.perf_counter(),time.process_time()
    result['worker_memory']=reclaim_worker_memory()
    result['wall_seconds']=result.get('wall_seconds',0.)+time.perf_counter()-started
    result['cpu_seconds']=result.get('cpu_seconds',0.)+time.process_time()-cpu
    result['task_finish']=time.perf_counter()-START
    return result


def task_reservation(task):
    return (8 if task[0]=='000725' else 4)*1024**3


def reusable_records(receipt,attribution):
    groups={}
    for row in receipt['records']:groups.setdefault(row['code'],{})[row['variant']]=row
    checks={(r['code'],r['column'],r['version']) for r in receipt.get('attribution_checks',[])}
    reusable=set()
    for code,group in groups.items():
        if set(group)!=set(('native','px','act')) or not all(r['status']=='completed' for r in group.values()):continue
        if not any(set(r.get('union',{}))=={'px','act'} for r in group.values()):continue
        if any((code,column,version) not in checks for column,version in attribution.get(code,[])):continue
        reusable.add(code)
    return [dict(r,execution_revision=r.get('execution_revision',receipt['identity']['code_revision']))
            for r in receipt['records'] if r['code'] in reusable]


def ordered_tasks(codes):
    variants = ('native','px','act')
    first = [('000725',v) for v in variants] if '000725' in codes else []
    rest = [(c,v) for c in codes if c!='000725' for v in variants]
    def cost(task):
        c,v = task
        source = EXPECTED[c] if v=='native' else CURRENT[c]
        return source['timing'][v]['cpu_seconds']
    return first+sorted(rest,key=lambda task:(-cost(task),task))


def main():
    global EXPECTED,CURRENT,ATTRIBUTION,UNCHANGED,DEFINITION,START,REVISION
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--definition',choices=('v4','v5'),required=True)
    parser.add_argument('--codes',nargs='+')
    parser.add_argument('--resume',type=Path)
    args=parser.parse_args()
    if os.environ.get('USER')!='wenjie':
        parser.error('wenjie only')
    START=time.perf_counter();run.START=START
    args.output.mkdir(parents=True,exist_ok=True)
    checked=diag.verify_cache()
    if sha(run.REFERENCE)!=run.REFERENCE_SHA:
        raise ValueError('STOP_REFERENCE_HEADER_HASH_MISMATCH')
    reference,current=(run.prior.read_acceptance_receipt(p) for p in (run.REFERENCE,diag.V4))
    EXPECTED={r['code']:r for r in reference['records'] if r['status']=='completed' and r['code']!='302132'}
    CURRENT={r['code']:r for r in current['records'] if r['status']=='completed' and r['code']!='302132'}
    if set(EXPECTED)!=set(CURRENT) or len(EXPECTED)!=2888:
        raise ValueError('reference population differs')
    identity=run.common.prepare()
    REVISION=identity['code_revision']
    run.common.ENGINE.config=replace(run.common.ENGINE.config,replay_options=run.source.REPLAY)
    if run.source.REPLAY.version!='szse-matching-episodes-v6':
        raise ValueError('v6 required')
    DEFINITION=args.definition
    if DEFINITION=='v5':
        from algobench.sse_visible_v3 import priorityworse_revision_reasons
        UNCHANGED=np.array([not priorityworse_revision_reasons(c) for c in run.common.COLUMNS])
    else:
        UNCHANGED=np.ones(len(run.common.COLUMNS),bool)
    ATTRIBUTION,ranks=attribution_selection(list(run.common.COLUMNS))
    codes=args.codes or sorted(EXPECTED)
    records,attributions,closures=[],[],[]
    if args.resume:
        saved=run.prior.read_acceptance_receipt(args.resume)
        if saved['identity']['public_definition']!=DEFINITION or saved['identity']['columns']!=list(run.common.COLUMNS) or saved['identity']['reference']['sha256']!=sha(run.REFERENCE) or saved['identity']['v4']['sha256']!=sha(diag.V4) or saved['identity']['parameter_sha256']!=identity['parameter_sha256']:
            raise ValueError('resume scientific or input identity differs')
        records=reusable_records(saved,ATTRIBUTION)
        reused={r['code'] for r in records}
        records=[r for r in records if r['code'] in codes]
        attributions=[r for r in saved.get('attribution_rows',[]) if r['code'] in reused]
        closures=[r for r in saved.get('attribution_checks',[]) if r['code'] in reused]
        identity['resume']=dict(path=str(args.resume),sha256=sha(args.resume),reused_codes=sorted(reused),reused_tasks=len(records),
            non_reusable_saved_tasks=len(saved['records'])-len(records))
    reused={r['code'] for r in records}
    tasks=ordered_tasks([c for c in codes if c not in reused])
    identity.update(public_definition=DEFINITION,replay=run.source.REPLAY.metadata(),verified_shards=checked,raw_queries=0,
        reference=dict(path=str(run.REFERENCE),sha256=sha(run.REFERENCE)),v4=dict(path=str(diag.V4),sha256=sha(diag.V4)),
        ordered_tasks=tasks,unaffected_columns=[c for c,k in zip(run.common.COLUMNS,UNCHANGED) if k],
        attribution_selection=ranks,workers=16,memory_admission=dict(shared_gib=16,worker_gib=4,code000725_worker_gib=8,
            dispatch_reservation_gib=64,scope_admit_below_gib=76,planned_gib=80,guard_gib=100),worker_memory_reclaim='formal_worker_memory.reclaim_worker_memory')
    save_receipt(args.output/'identity.json.gz',identity)
    pending,diagnostics={},{}
    samples,stop=[run.resource_sample()],threading.Event()
    def sample():
        while not stop.wait(5):samples.append(run.resource_sample())
    sampler=threading.Thread(target=sample,daemon=True);sampler.start()
    from algobench.formal_worker_memory import reclaim_worker_memory
    identity['parent_memory_reclaim']=reclaim_worker_memory()
    save_receipt(args.output/'identity.json.gz',identity)
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
        futures={};next_task=0;reserved=0
        while futures or next_task<len(tasks):
            while next_task<len(tasks) and len(futures)<16:
                task=tasks[next_task];reservation=task_reservation(task)
                if reserved+reservation>64*1024**3 or run.resource_sample()['memory_bytes']>=76*1024**3:break
                futures[pool.submit(worker,task)]=(task,reservation)
                reserved+=reservation;next_task+=1
            if not futures:raise MemoryError('scope memory exceeds task admission after worker reclaim')
            completed,_=wait(futures,return_when=FIRST_COMPLETED)
            for future in completed:
                _,reservation=futures.pop(future);reserved-=reservation
                row=future.result();code,variant=row['code'],row['variant']
                consume_result(row,records,pending,diagnostics,attributions,closures)
                if len(records)%64==0 or row['status']!='completed':
                    run.prior.save_acceptance_receipt(args.output/'progress.json.gz',dict(identity=identity,records=records,
                        attribution_rows=attributions,attribution_checks=closures,cpu_samples=samples))
                print(json.dumps(dict(code=code,variant=variant,status=row['status'],completed=len(records),total=3*len(codes),error=row.get('error'))),flush=True)
    stop.set();sampler.join();samples.append(run.resource_sample())
    receipt=dict(identity=identity,records=sorted(records,key=lambda r:(r['code'],r['variant'])),
        wall_seconds=time.perf_counter()-START,cpu_samples=samples,attribution_rows=attributions,
        attribution_checks=closures,pending_codes=sorted(pending),pending_attribution=sorted(diagnostics))
    run.prior.save_acceptance_receipt(args.output/'full.json.gz',receipt)
    write(args.output/'resources.json',dict(wall_seconds=receipt['wall_seconds'],cpu_samples=samples,
        worker_cpu_seconds=sum(r.get('cpu_seconds',0.) for r in records),
        failed=[dict(code=r['code'],variant=r['variant'],error=r.get('error')) for r in records if r['status']=='needs_repair']))
    return int(any(r['status']=='needs_repair' for r in records))


def consume_result(row,records,pending,diagnostics,attributions,closures):
    code,variant=row['code'],row['variant']
    if row['status']=='completed':
        pending.setdefault(code,{})[variant]=row.pop('union_capture')
        detail=row.pop('attribution_capture')
        if detail is not None:diagnostics.setdefault(code,{})[variant]=detail
        if len(pending[code])==3:
            captures=pending.pop(code)
            row['union']={v:union_statistics(captures['native'],captures[v]) for v in ('px','act')}
        if code in diagnostics and len(diagnostics[code])==3:
            r,c=decompose_stock(code,diagnostics.pop(code))
            vectors={r['variant']:r['values'] for r in records+[row] if r['code']==code}
            for check in c:
                j=run.common.COLUMNS.index(check['column'])
                check['formal_native_value']=vectors['native'][j]
                check['formal_public_value']=vectors[check['version']][j]
                if not np.isclose(check['native_value'],check['formal_native_value'],rtol=5e-12,atol=5e-14) or not np.isclose(check['public_value'],check['formal_public_value'],rtol=5e-12,atol=5e-14):
                    raise AssertionError('attribution formal vector differs '+str(check))
            attributions.extend(r);closures.extend(c)
    records.append(row)


if __name__=='__main__':
    raise SystemExit(main())
