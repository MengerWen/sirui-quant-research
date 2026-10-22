"""三股只读订单贡献诊断；逐列重建并核对正式向量，不改评分。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager, ExitStack
from dataclasses import replace
import json
import multiprocessing
from pathlib import Path
import time
from unittest.mock import patch

import numpy as np
import pandas as pd

import run_sse_public_corrections as run
from algobench.audits.server_inputs import write, sha
from algobench.audits.visible_factors import save_receipt
from summarize_sse_substitution_acceptance_r2 import exact_equal

EXPECTED, CURRENT = {}, {}
CODES = ('000001','300577','300750')


@contextmanager
def capture_products():
    import algobench.formal_engine as engine
    import algobench.algorithm_purpose_factors as purposes
    original_bank, original_purpose = engine.build_formal_proxy_bank, purposes._reduce_purposes_v2
    capture = {}
    def purpose(aggregation, mechanisms, contributions, passive, aggressive, passive_valid,
                aggressive_valid, refill_valid, withdrawal_valid, states, telemetry, **kwargs):
        result = original_purpose(aggregation, mechanisms, contributions, passive, aggressive, passive_valid,
            aggressive_valid, refill_valid, withdrawal_valid, states, telemetry, **kwargs)
        capture['purpose'] = dict(contributions=contributions, passive=passive, aggressive=aggressive,
            passive_valid=passive_valid, aggressive_valid=aggressive_valid, refill_valid=refill_valid,
            withdrawal_valid=withdrawal_valid)
        return result
    def bank(**kwargs):
        result = original_bank(**kwargs)
        capture['bank'] = kwargs
        capture['products'] = products(kwargs, capture['purpose'])
        errors = []
        for column, info in capture['products'].items():
            actual = float(np.sum(info['numerator'])/info['denominator'])
            expected = result.factor_values[column]
            if not (np.isnan(actual) and np.isnan(expected)) and not np.isclose(actual, expected, rtol=5e-12, atol=5e-14):
                errors.append(dict(column=column, reconstructed=actual, formal=float(expected)))
        if errors:
            raise AssertionError('order contribution reconstruction differs: '+str(errors[:10]))
        capture['reconstruction_columns'] = len(capture['products'])
        return result
    with patch.object(engine, 'build_formal_proxy_bank', bank), patch.object(purposes, '_reduce_purposes_v2', purpose):
        yield capture


def products(bank, purpose):
    registry, aggregation = bank['registry'], bank['aggregation_context']
    context, states, mechanisms = bank['order_contexts'], bank['window_states'], bank['mechanisms']
    ids, base = aggregation.order_id, aggregation.count_base_mask
    denominator = float(aggregation.window_count)
    sides = dict(buy=base & aggregation.buy_side_mask, sell=base & aggregation.sell_side_mask)
    suffix = '__den_all_orders__'+registry.factor_window_token
    result = {}
    def store(column, numerator, side, *, kind, divisor=None, selector=None, a=None, b=None,
              a_reason='source/union propagation', b_reason='public context or eligibility', inferred_b=False):
        selected = sides[side] if selector is None else selector
        source = np.asarray(numerator, float)
        source = np.where(selected & np.isfinite(source), source, 0.)
        d = denominator if divisor is None else float(divisor)
        zero_activity = d==0.
        if zero_activity:
            source = np.zeros(len(ids))
            d = 1.
        info = dict(numerator=source, denominator=d, kind=kind, zero_activity=zero_activity, inferred_b=inferred_b)
        if a is not None:
            info.update(a=np.asarray(a,float), b=np.where(selected,np.asarray(b,float),0.),
                        a_reason=a_reason, b_reason=b_reason)
        result[column] = info
    base_ids = [str(r['factor_id']) for r in registry.manifest if r.get('kind')=='base_scorer_projection']
    position = 0
    for alias in registry.scorers:
        scores = bank['scorer_scores'][alias]
        values = scores.reindex(ids).to_numpy(float) if hasattr(scores,'reindex') else np.asarray(scores,float)
        for side in registry.source_projections[alias]:
            store(base_ids[position], values, side, kind='base_scorer')
            position += 1
    families = mechanisms.family_values
    sorted_family = np.sort(families,axis=1)[:,::-1]
    consensus = [mechanisms.union, families.mean(axis=1), sorted_family[:,1], sorted_family[:,2]]
    for i, factor in enumerate(registry.consensus_factor_ids):
        for side in registry.projections:
            kwargs = dict(a=mechanisms.union,b=np.ones(len(ids)),a_reason='union A propagation') if i==0 else {}
            store(factor+'__side_'+side+suffix, consensus[i], side,
                  kind='family_consensus' if i else 'union', **kwargs)
            result[factor+'__side_'+side+suffix]['family_order'] = i
    for j, factor in enumerate(registry.context_factor_ids):
        x = np.where(context.coverage[:,j] & mechanisms.observable, context.values[:,j], 0.)
        for side in registry.projections:
            store(factor+'__side_'+side+suffix, mechanisms.union*x, side, kind='union_context',
                  a=mechanisms.union,b=x,a_reason='union A propagation',b_reason='public context '+context.ids[j])
    for j, factor in enumerate(registry.window_state_factor_ids):
        multiplier = float(states.values[j]) if states.coverage[j] else np.nan
        for side in registry.projections:
            column = factor+'__side_'+side+suffix
            if np.isfinite(multiplier):
                store(column,mechanisms.union*multiplier,side,kind='union_state',a=mechanisms.union,
                    b=np.full(len(ids),multiplier),a_reason='union A propagation',b_reason='window state '+states.ids[j])
    contributions = purpose['contributions']
    passive, aggressive = purpose['passive'], purpose['aggressive']
    score = lambda key:np.asarray(bank['scorer_scores'][key],float)
    refresh = np.maximum(score('f13_refresh_c'),score('f40_iceberg_c'))
    child_members = ('f27_childseq_c','f36_escalate_c') if mechanisms.audit.get('member_count')==57 else (
        'f27_childseq_c','f32_reprice_c','f36_escalate_c')
    child = np.maximum.reduce([score(m) for m in child_members])
    stale = np.maximum.reduce([score(m) for m in ('f13_refresh_c','f33_bbofollow_c','f42_bq_own_c','f42_bq_opp_c')])
    x = lambda key:context.values[:,context.ids.index(key)]
    for purpose_id, factor in zip(registry.purposes,registry.purpose_factor_ids,strict=True):
        for side in registry.projections:
            column = factor+'__side_'+side+suffix
            if column not in registry.formal_factor_ids:
                continue
            if purpose_id in contributions:
                numerator = contributions[purpose_id]
                kwargs = {}
                if purpose_id=='p02_maker_refresh':
                    kwargs = dict(a=refresh,b=passive,a_reason='f13/f40 refresh propagation',b_reason='entry passivity x06')
                elif purpose_id=='p03_maker_depletion_refill':
                    # At refresh=0 the product is identically zero. The multiplier
                    # has no unique extension there, so retain that boundary jointly.
                    multiplier = np.divide(numerator,refresh,out=np.zeros(len(ids)),where=refresh!=0)
                    kwargs = dict(a=refresh,b=multiplier,a_reason='f13/f40 refresh propagation',b_reason='entry passivity and recovery',inferred_b=True)
                elif purpose_id=='p07_stale_quote_refresh':
                    kwargs = dict(a=stale,b=x('x07_stale_quote_250ms'),a_reason='f13/f33/classic f42 propagation',b_reason='stale context')
                elif purpose_id in ('p12_taker_child_execution','p15_trend_execution_buy','p16_trend_execution_sell'):
                    multiplier = (aggressive if purpose_id.startswith('p12_') else x('x21_trend32_align')*
                                  (aggregation.buy_side_mask if purpose_id.startswith('p15_') else aggregation.sell_side_mask))
                    kwargs = dict(a=child,b=multiplier,a_reason='f27/f36 propagation and union A child exclusion of f32',b_reason='aggressive/trend context')
                elif purpose_id.startswith(('p01_','p04_','p09_','p10_','p11_','p13_','p14_','p17_','p18_','p24_','p25_','p26_','p27_','p28_','p29_','p30_','p31_')):
                    u = mechanisms.union
                    known = dict(p01_maker_wide_spread=passive*x('x01_spread_wide'),
                        p04_maker_against_book=passive*np.maximum(-x('x04_signed_book_imbalance'),0.),
                        p09_taker_aggressive=aggressive,p10_taker_depth_consuming=x('x16_depth_consuming'),
                        p11_taker_multilevel_sweep=x('x17_multilevel_sweep'),
                        p13_taker_buy_pressure=aggressive*x('x09_ofi8_align')*aggregation.buy_side_mask,
                        p14_taker_sell_pressure=aggressive*x('x09_ofi8_align')*aggregation.sell_side_mask,
                        p17_counterflow_buy_liquidity=passive*x('x10_ofi8_oppose')*aggregation.buy_side_mask,
                        p18_counterflow_sell_liquidity=passive*x('x10_ofi8_oppose')*aggregation.sell_side_mask)
                    multiplier = known.get(purpose_id)
                    inferred = multiplier is None
                    if inferred:
                        multiplier = np.divide(numerator,u,out=np.zeros(len(ids)),where=u!=0)
                    kwargs = dict(a=u,b=multiplier,a_reason='union A propagation',
                                  b_reason='public context/cancel/withdrawal propagation',inferred_b=inferred)
                store(column,numerator,side,kind=purpose_id,**kwargs)
            elif purpose_id=='p06_maker_balanced_sides':
                value = contributions['p01_maker_wide_spread']
                minimum = min(sides,key=lambda s:float(value[sides[s]].sum()))
                store(column,value,side,kind='balanced minimum-side propagation',selector=sides[minimum])
            elif purpose_id.startswith(('p32_','p33_')):
                positions = [next(j for j,key in enumerate(states.ids) if key.startswith(token)) for token in ('z10_','z11_','z12_')]
                if not states.coverage[positions].all():
                    continue
                multiplier = float(np.mean(states.values[positions]))
                u = mechanisms.union if purpose_id.startswith('p32_') else 1.-mechanisms.union
                store(column,u*multiplier,side,kind=purpose_id,a=u,b=np.full(len(ids),multiplier),
                      a_reason='union A or 1-union propagation',b_reason='illiquidity state')
            elif purpose_id=='p34_maker_minus_taker':
                joint = sides[side] & mechanisms.observable & purpose['passive_valid'] & purpose['aggressive_valid']
                divisor = float(np.sum(mechanisms.union[joint]*(passive[joint]+aggressive[joint])))
                store(column,mechanisms.union*(passive-aggressive),side,kind=purpose_id,divisor=divisor,
                    selector=joint,a=mechanisms.union,b=passive-aggressive,
                    a_reason='union A propagation',b_reason='entry passive/aggressive joint context')
            elif purpose_id=='p35_refill_minus_withdrawal':
                valid = base & purpose['refill_valid'] & purpose['withdrawal_valid']
                if valid.sum()/denominator < .8:
                    continue
                joint = valid & sides[side]
                refill, withdrawal = contributions['p03_maker_depletion_refill'], contributions['p29_algo_shock_withdrawal']
                divisor = float(np.sum(refill[joint]+withdrawal[joint]))
                store(column,refill-withdrawal,side,kind='refresh/passivity/union-withdrawal propagation',divisor=divisor,selector=joint)
            elif purpose_id=='p36_directional_taker_net':
                buy, sell = contributions['p13_taker_buy_pressure'],contributions['p14_taker_sell_pressure']
                divisor = float(np.sum(buy[base])+np.sum(sell[base]))
                store(column,buy if side=='buy' else sell,side,kind='directional union/aggressive/OFI propagation',
                      divisor=divisor,selector=base)
    return result


def decompose(code, variant, native, public, facts, replay):
    from algobench.sse_visible_v3 import EXCLUDED_MEMBERS, union_inventory
    left_bank, right_bank = native['bank'], public['bank']
    left_ids, right_ids = left_bank['aggregation_context'].order_id,right_bank['aggregation_context'].order_id
    ids = np.union1d(left_ids,right_ids)
    li, ri = pd.Index(left_ids).get_indexer(ids),pd.Index(right_ids).get_indexer(ids)
    def aligned(values,index):
        out = np.zeros(len(ids)); valid=index>=0
        out[valid] = np.asarray(values,float)[index[valid]]
        return out
    def native_scores(member):
        values = left_bank['scorer_scores'][member]
        return np.nan_to_num(values.reindex(left_ids).to_numpy(float) if hasattr(values,'reindex') else np.asarray(values,float),nan=0.)
    retained_families = np.column_stack([np.column_stack([native_scores(m) for m in members]).max(axis=1)
        for members in union_inventory().values()])
    retained_union = aligned(retained_families.max(axis=1),li)
    original = replay.lifecycle.set_index('order_id').reindex(ids)
    visible = facts.reindex(ids)
    pure = visible.has_add.eq(False).to_numpy()
    original_price = original.effective_price_tick_pre.to_numpy(float)
    projected = np.where(pure,visible.execution_price,visible.display_price)
    flags = [
        ('public economic order domain', (li<0)|(ri<0)),
        ('true market type vs public price eligibility',pure & original.ord_type.isin(('M','V')).to_numpy()),
        ('displayed true market type vs public L',~pure & visible.has_add.eq(True).to_numpy() & original.ord_type.isin(('M','V')).to_numpy()),
        ('displayed native U type vs public L',~pure & visible.has_add.eq(True).to_numpy() & original.ord_type.eq('U').to_numpy()),
        ('pX vs native effective order price',pure & (projected!=original_price)),
        ('Qv vs native submit quantity',visible.quantity.to_numpy(float)!=original.submit_qty.to_numpy(float)),
        ('first public message vs submission time',pd.to_datetime(visible.first_time).to_numpy()!=pd.to_datetime(original.submit_ts).to_numpy()),
        ('display price vs native effective order price',~pure & (projected!=original_price)),
    ]
    rows, checks = [], []
    for column in sorted(set(native['products']) & set(public['products'])):
        a,b = native['products'][column],public['products'][column]
        na,nb = aligned(a['numerator'],li),aligned(b['numerator'],ri)
        da,db = a['denominator'],b['denominator']
        delta = nb/db-na/da
        parts = []
        if a['zero_activity'] or b['zero_activity']:
            parts.append(('purpose zero-activity boundary',delta))
        elif 'a' in a and 'a' in b:
            aa,ab = aligned(a['a'],li),aligned(a['b'],li)
            ba,bb = aligned(b['a'],ri),aligned(b['b'],ri)
            boundary = ((aa==0)!=(ba==0)) & (delta!=0) if a['inferred_b'] or b['inferred_b'] else np.zeros(len(ids),bool)
            first,second = (ba-aa)*ab/da,ba*(bb-ab)/da
            denominator = nb*(1./db-1./da)
            first_parts = [(b['a_reason'],first)]
            if b['a_reason'].startswith('union A'):
                retained = 1.-retained_union if '1-union' in b['a_reason'] else retained_union
                first_parts = [('union A excludes '+','.join(sorted(EXCLUDED_MEMBERS)),(retained-aa)*ab/da),
                               ('retained member public-score propagation',(ba-retained)*ab/da)]
            for reason,values in first_parts+[(b['b_reason'],second),
                                  ('economic or purpose activity denominator',denominator)]:
                parts.append((reason,np.where(boundary,0.,values)))
            parts.append(('joint source/context zero boundary',np.where(boundary,delta,0.)))
        else:
            numerator = (nb-na)/da
            if a['kind']=='family_consensus':
                rank = a['family_order']
                values = retained_families.mean(axis=1) if rank==1 else np.sort(retained_families,axis=1)[:,::-1][:,rank-1]
                selector = left_bank['aggregation_context'].count_base_mask & (
                    left_bank['aggregation_context'].buy_side_mask if '__side_buy' in column else
                    left_bank['aggregation_context'].sell_side_mask)
                retained = aligned(np.where(selector,values,0.),li)
                parts.extend([('union A six-member exclusion in family statistic',(retained-na)/da),
                              ('retained member family values and ranking propagation',(nb-retained)/da)])
            elif a['kind']=='base_scorer':
                remaining = numerator!=0
                for reason,flag in flags:
                    chosen = remaining & flag
                    parts.append((reason,np.where(chosen,numerator,0.)))
                    remaining[chosen] = False
                parts.append(('unattributed matching/path/horizon score residual',np.where(remaining,numerator,0.)))
            else:
                parts.append((a['kind']+' propagation',numerator))
            parts.append(('economic or purpose activity denominator',nb*(1./db-1./da)))
        total = sum(values for _,values in parts)
        rounding = delta-total
        if np.max(np.abs(rounding),initial=0.) > 5e-13:
            raise AssertionError('order decomposition closure differs: '+column)
        if np.any(rounding):
            parts.append(('floating decomposition rounding',rounding))
        checks.append(dict(column=column,native=float((na/da).sum()),public=float((nb/db).sum()),
                           score_difference=float(delta.sum()),closure_maximum=float(np.max(np.abs(rounding),initial=0.))))
        for reason,values in parts:
            selected = np.flatnonzero(values!=0.)
            if not len(selected):
                continue
            rows.append(dict(code=code,column=column,version=variant,reason=reason,orders=len(selected),
                score_difference=float(values.sum()),absolute_score_difference=float(np.abs(values).sum()),
                score_domain='normalized contribution to this exact directional stock-day column',
                status='unattributed_residual' if reason.startswith('unattributed') else 'exact_arithmetic_decomposition',
                examples=[dict(order_id=int(ids[i]),native_contribution=float(na[i]/da),
                    public_contribution=float(nb[i]/db),component_difference=float(values[i]),
                    native_type=str(original.ord_type.iloc[i]),pure=bool(pure[i])) for i in selected[:3]]))
    return rows,checks


def worker(code):
    import algobench.formal_engine as engine
    from algobench.event_windows import canonicalize_event_block,split_event_windows
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.sse_visible_input import substitute_public_input
    start,cpu = time.perf_counter(),time.process_time()
    raw,events,plan,facts,baselines = run.source.stock_inputs(code)
    run.prior.validate_stock_day(raw,events,plan,run.source.REPLAY,run.common.DAY)
    replay = build_formal_event_replay(split_event_windows(canonicalize_event_block(events,window_spec=run.common.WINDOW)),
                                     mode='fused',replay_options=run.source.REPLAY,replay_plan=plan)
    native_dm,public_dm,_ = run.common.depth_projection(events,facts,plan)
    captures,timings,checks,rows,closure = {},{},{},[],[]
    for variant in ('native','px','act'):
        public = substitute_public_input(events,replay,facts,variant=variant) if variant!='native' else None
        with capture_products() as captured, ExitStack() as stack:
            if public is None:
                stack.enter_context(patch.object(engine,'build_formal_event_replay',lambda *a,**k:replay))
            values,_,timings[variant] = run.common.evaluate(events if public is None else public.events,
                baselines,plan if public is None else None,factor_input=public)
        vector = run.common.aligned_values({**values,**(native_dm if public is None else public_dm)})
        expected = EXPECTED[code]['values']['native'] if variant=='native' else CURRENT[code]['values'][variant]
        equal = exact_equal(vector,expected)
        if not equal.all():
            raise AssertionError('diagnostic vector differs '+code+'/'+variant+' '+str(np.flatnonzero(~equal)))
        checks[variant] = dict(columns=len(equal),bitwise_equal=True,reconstructed_order_columns=captured['reconstruction_columns'])
        captures[variant] = captured
        if variant!='native':
            r,c = decompose(code,variant,captures['native'],captured,facts,replay)
            rows.extend(r);closure.extend(dict(version=variant,**v) for v in c)
    return dict(code=code,checks=checks,rows=rows,closure=closure,timings=timings,
                cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-start)


def main():
    global EXPECTED,CURRENT
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    if run.os.environ.get('USER')!='wenjie':
        parser.error('wenjie only')
    if sha(run.REFERENCE)!=run.REFERENCE_SHA:
        raise ValueError('STOP_REFERENCE_HEADER_HASH_MISMATCH')
    reference=run.prior.read_acceptance_receipt(run.REFERENCE)
    current=run.prior.read_acceptance_receipt(args.root/'market/full.json.gz')
    EXPECTED={r['code']:r for r in reference['records'] if r['status']=='completed'}
    CURRENT={r['code']:r for r in current['records'] if r['status']=='completed'}
    identity=run.common.prepare()
    if run.source.REPLAY.version!='szse-matching-episodes-v6':
        raise ValueError('fixed v6 replay required')
    run.common.ENGINE.config=replace(run.common.ENGINE.config,replay_options=run.source.REPLAY)
    start=time.perf_counter()
    with ProcessPoolExecutor(max_workers=3,mp_context=multiprocessing.get_context('fork')) as pool:
        records=list(pool.map(worker,CODES))
    args.output.mkdir(parents=True,exist_ok=True)
    save_receipt(args.output/'order-columns.json.gz',dict(identity=identity,records=records,
        scope=list(CODES),engine_runs=9,wall_seconds=time.perf_counter()-start,raw_queries=0,
        reason='Required order-level attribution after full-market vectors; native limited to three existing representative/sample stocks'))
    print(json.dumps(dict(stocks=len(records),engine_runs=9,vector_checks_passed=True,
                         order_decomposition_rows=sum(len(r['rows']) for r in records))))


if __name__=='__main__':
    main()
