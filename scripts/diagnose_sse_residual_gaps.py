"""消费正式评分证据，闭合公开定义的剩余订单差异。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import time
import traceback
from unittest.mock import patch

import run_sse_adapter_closure as closure
import run_sse_priorityworse_acceptance as acceptance

a, common = closure.a, closure.common
np, pd = a.np, a.pd
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-residual-polish-20261024')
MEMBER = 'f16_priorityworse_c'
RESPONSE = ('f76_algo_trend8_align_eventmatch_c', 'f78_algo_trend32_align_eventmatch_c')
REFS = {}


def jsonable(value):
    if isinstance(value, np.ndarray):
        return jsonable(value.tolist())
    if isinstance(value, dict):
        return {k:jsonable(v) for k,v in value.items()}
    if isinstance(value, (list,tuple)):
        return [jsonable(v) for v in value]
    return value


class Observer(acceptance.AttributionObserver):
    def __init__(self):
        super().__init__()
        self.response = []

    @contextmanager
    def activate(self):
        import algobench.formal_scorers as scorers
        original = scorers.score_response_factor_bank

        def bank(*args, **kwargs):
            sink = kwargs.get('evidence_sink')
            def evidence(fragment):
                if sink is not None:
                    sink(fragment)
                table = fragment.table if hasattr(fragment, 'table') else fragment
                import pyarrow.compute as pc
                selected = table.filter(pc.is_in(table['factor_id'], value_set=a.pa.array(RESPONSE)))
                self.response.append(selected.to_pandas())
            kwargs['evidence_sink'] = evidence
            return original(*args, **kwargs)

        with super().activate(), patch.object(scorers, 'score_response_factor_bank', bank):
            yield self


def payload(capture, observer, facts, replay):
    result = observer.compact(capture, facts, replay)
    result['response'] = pd.concat(observer.response, ignore_index=True) if observer.response else pd.DataFrame()
    result['lifecycle'] = capture['lifecycle'].set_index('order_id')
    return result


def select_residual(refs):
    columns = refs['v5']['columns']
    codes = sorted(c for c,v in refs['v5']['vectors'] if v == 'px')
    selection, counts = {}, {}
    for side in ('buy', 'sell'):
        column = next(c for c in columns if c.startswith(MEMBER+'__side_'+side+'__'))
        chosen = [c for c in codes if not closure.exact(
            [refs['r2']['vectors'][(c,'native')][column]], [refs['v5']['vectors'][(c,'px')][column]])[0]]
        counts[side] = len(chosen)
        for code in chosen:
            selection.setdefault(code, []).append(column)
    return selection, counts


def details(code, captures):
    native = captures['native']
    ids = native['ids']
    records = []
    for variant in ('px', 'act'):
        if variant not in captures:
            continue
        public = captures[variant]
        members = (MEMBER,)+RESPONSE if code in ('000958','002661','301063') else (MEMBER,)
        for member in members:
            left = native['scores'][member]
            right = pd.Series(public['scores'][member], index=public['ids']).reindex(ids,fill_value=0.).to_numpy()
            keep = native['base'] & (np.nan_to_num(left) != np.nan_to_num(right))
            changed = ids[keep]
            flags = acceptance.pair_difference_flags(native, public, member, ids)
            # 每个非零残差保留证据分类，未命中项必须显式进入未解释集合。
            reasons = np.full(len(ids), 'unexplained', dtype=object)
            for name, flag in flags.items():
                reasons[(reasons=='unexplained') & flag] = name
            if member == MEMBER:
                edges = public['edges'][member]
                pure = edges.replacement_order_id.isin(public['ids'][public['flags']['pure']])
                ends = np.concatenate([edges.loc[pure,c].to_numpy(np.int64) for c in ('cancel_order_id','replacement_order_id')])
                reasons[(reasons=='unexplained') & np.isin(ids,ends)] = 'pure_replacement_score_zero'
            grouped = []
            for side in ('buy','sell'):
                for reason in sorted(set(reasons[keep])):
                    mask = keep & native[side] & (reasons==reason)
                    if mask.any():
                        delta = (np.nan_to_num(right[mask])-np.nan_to_num(left[mask]))/native['denominator']
                        grouped.append(dict(side=side,reason=reason,orders=int(mask.sum()),signed=float(delta.sum()),absolute=float(np.abs(delta).sum())))
            examples = []
            for oid in changed[:30 if member in RESPONSE else 3]:
                i = int(np.flatnonzero(ids==oid)[0])
                row = dict(order_id=int(oid),native=float(left[i]),public=float(right[i]),reason=str(reasons[i]),variants={})
                for label, data in (('native',native),(variant,public)):
                    edge = data['edges'].get(member,pd.DataFrame())
                    picked = edge.loc[edge.cancel_order_id.eq(oid)|edge.replacement_order_id.eq(oid)] if len(edge) else edge
                    evidence = data['response']
                    evidence = evidence.loc[evidence.factor_id.eq(member)&evidence.response_order_id.eq(oid)] if len(evidence) else evidence
                    related = {int(oid)} | set(evidence.old_order_id.astype(int)) if len(evidence) else {int(oid)}
                    if len(picked):
                        related.update(picked.cancel_order_id.astype(int)); related.update(picked.replacement_order_id.astype(int))
                    lc = data['lifecycle']
                    cols = [c for c in ('ord_type','submit_qty','effective_price_tick_pre','submit_seq','submit_ts','visible_has_add','visible_execution_price','visible_quantity') if c in lc]
                    row['variants'][label] = dict(edges=picked.to_dict('records'),response=evidence.to_dict('records'),lifecycle=lc.reindex(sorted(related))[cols].reset_index().to_dict('records'))
                examples.append(row)
            records.append(dict(member=member,variant=variant,changed_orders=len(changed),groups=grouped,examples=examples))
    return records


def worker(code):
    started,cpu = time.perf_counter(),time.process_time()
    try:
        import algobench.formal_engine as engine
        raw,events,plan,facts,baselines = a.source.stock_inputs(code)
        acceptance.run.prior.validate_stock_day(raw,events,plan,a.source.REPLAY,common.DAY)
        replay = a.build_formal_event_replay(a.split_event_windows(a.canonicalize_event_block(events,window_spec=common.WINDOW)),
            mode='fused',replay_options=a.source.REPLAY,replay_plan=plan)
        native_dm,public_dm,_ = common.depth_projection(events,facts,plan)
        captures,checks = {},{}
        variants = ('native','px','act') if code in ('000958','002661','301063') else ('native','px')
        for variant in variants:
            public = None if variant=='native' else a.substitute_public_input(events,replay,facts,variant=variant,public_definition='v5')
            observer = Observer()
            with observer.activate(), patch.object(engine,'build_formal_event_replay',lambda *args,**kwargs:replay):
                values,capture,_ = common.evaluate(events if public is None else public.events,baselines,plan if public is None else None,factor_input=public)
            vector = common.aligned_values({**values,**(native_dm if public is None else public_dm)})
            expected = REFS['r2' if variant=='native' else 'v5']['vectors'][(code,variant)]
            equal = closure.exact(vector,[expected[c] for c in common.COLUMNS])
            if not equal.all():
                raise ValueError('reference mismatch '+variant+' '+str([c for c,k in zip(common.COLUMNS,equal) if not k]))
            checks[variant] = dict(columns=len(vector),bitwise_equal=True)
            captures[variant] = payload(capture,observer,facts,replay)
        result = dict(code=code,status='completed',checks=checks,details=details(code,captures))
    except Exception as error:
        result = dict(code=code,status='error',error=str(error),traceback=traceback.format_exc())
    result.update(wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)
    from algobench.formal_worker_memory import reclaim_worker_memory
    reclaim_worker_memory()
    return result


def main():
    global REFS
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--label',required=True)
    p.add_argument('--codes',nargs='+')
    p.add_argument('--budget',type=float,default=1500)
    args=p.parse_args()
    if os.environ.get('USER')!='wenjie': p.error('wenjie only')
    ROOT.mkdir(exist_ok=True)
    REFS=closure.references()
    selection,counts=select_residual(REFS)
    codes=args.codes or sorted(set(selection)|{'000958','002661','301063'})
    identity=common.prepare()
    common.ENGINE.config=replace(common.ENGINE.config,replay_options=a.source.REPLAY)
    rows,timing=a.pool_run(worker,codes,budget=args.budget)
    a.write(ROOT/(args.label+'.json'),jsonable(dict(identity=identity,selection=selection,counts=counts,records=rows,timing=timing)))
    print(json.dumps(dict(counts=counts,stocks=len(codes),errors=[r for r in rows if r['status']!='completed'],timing=timing)),flush=True)
    return int(any(r['status']!='completed' for r in rows))


if __name__=='__main__':
    raise SystemExit(main())
