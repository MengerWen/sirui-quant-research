"""Task-local observers and offline reductions; production returns stay untouched."""
from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import replace
import math
from unittest.mock import patch

import numpy as np
import pandas as pd

W1 = ('f40_iceberg_c','f13_refresh_c','f33_bbofollow_c',
      'f42_bq_own_targetrepair_c','f42_bq_opp_targetrepair_c',
      'f16_priorityworse_c','f36_escalate_c')
RESPONSE = {'best_quote_response_own_bbo':'f42_bq_own_c',
    'best_quote_response_opposite_bbo':'f42_bq_opp_c',
    'depletion_or_large_trade_response':'f44_deplete_c',
    'spread_widening_response':'f45_spread_wid_c',
    'imbalance_flip_response':'f46_imbflip_c',
    'volatility_jump_response':'f47_voljump_c'}
LOGIC = {'same_level_refresh':'f13_refresh_c',
    'queue_priority_component:priorityworse':'f16_priorityworse_c',
    'queue_priority_component:queueimp_same':'f16_queueimp_same_c',
    'queue_priority_component:frontkeep':'f16_frontkeep_c',
    'bbo_following_run':'f33_bbofollow_c','aggressive_escalation_run':'f36_escalate_c',
    'state_adaptive_run':'f38_adaptive_c','reactive_nonperiodic_run':'f41_reactive_c'}


def clean_frame(frame):
    result = frame.copy()
    result.attrs = {}
    return result


def dual_scores(frame, ids):
    result = np.zeros(len(ids),float)
    index = pd.Index(ids)
    for key in ('cancel_order_id','replacement_order_id'):
        if key not in frame:
            continue
        positions = index.get_indexer(frame[key])
        scores = pd.to_numeric(frame.edge_score,errors='coerce').to_numpy(float)
        good = (positions>=0)&np.isfinite(scores)
        np.maximum.at(result,positions[good],scores[good])
    return result


class Observer:
    def __init__(self, facts, variant):
        self.facts, self.variant = facts, variant
        self.edges, self.params, self.artifacts = {}, {}, None
        self.chains, self.chain_params, self.f40_episodes = {}, {}, None
        self.alt_edges = {mode:{} for mode in ('a','b')}
        self.alt_chains = {mode:{} for mode in ('a','b')}
        self.aggregation = self.registry = self.contexts = None
        self._chain_parameters = {}
        self.sink_states = {}
        self.potential_market = defaultdict(set)
        self.offline_batches = 0
        self.chain_response_current = {}
        self.passivity_counterfactual = {}
        self.production_bbo_inputs = set()
        self.bbo_candidates = defaultdict(list)
        self.bbo_sorted = {}
        self.bbo_previous = {}
        self.f40_market_hypothesis = dict(positive_market_order_count=0,market_order_types={},hypothetical_matched_edges=0)
        self.f36_price_scores = None
        self.horizons = {}
        self.chain_response_bound = {}
        self.hypothesis_reducers = {}
        self.hypothesis_local = {}
        self.hypothesis_transformed = {}
        self.hypothesis_template = {}
        self.template_pairs = None

    def alternative(self, mode, original):
        def profiles(context, signature, **kwargs):
            from algobench.formal_factor_input import lookup_column
            from algobench.formal_response_engine import response_retreat_profile_array
            result = original(context,signature,**kwargs)
            pos = context.order_prestate.positions(kwargs['replacement_ids'])
            pure = lookup_column(context.order_prestate,'visible_has_add',pos,default=1.)==0
            new = self.facts.reindex(kwargs['replacement_ids'])
            quantity = new.quantity.to_numpy(float)
            directed = np.zeros(len(pos),float)
            if mode=='b':
                oldpos = context.lifecycle.positions(kwargs['cancel_ids'])
                oldprice = lookup_column(context.lifecycle,'submit_price_tick',oldpos)
                side = lookup_column(context.order_prestate,'visible_side_sign',pos)
                directed = side*(new.execution_price.to_numpy(float)-oldprice)/100.
            retreat = response_retreat_profile_array(directed_price_change=directed,
                cancel_remaining_before=kwargs['cancel_remaining'],replacement_submit_qty=quantity,
                c_price=signature.c_price,c_quantity_reduction=signature.c_quantity_reduction)
            out = tuple(v.copy() for v in result)
            out[1][pure] = retreat[pure]
            return out
        return profiles

    @contextmanager
    def activate(self):
        import algobench.formal_engine as engine
        import algobench.formal_scorers as scorers
        import algobench.formal_f40_stages as f40
        import algobench.formal_factor_input as inputs
        import algobench.algorithm_purpose_factors as purposes
        from algobench.formal_pair_reducers import PairReducerSink
        from algobench.formal_response_engine import ResponseBatchEvaluator, ResponseArrayLocalBestReducer,ArrayLocalBestPairReducer,ScoredPairArrays
        from algobench.formal_bbo_matching import BboResponseCollector, BboResponseInputs
        originals = {name:getattr(scorers,name) for name in ('_matched_pair_output','_chain_output',
            '_chain_artifact','_collect_local_best_pair_edges','_unified_response_scores_for_edges')}
        original_path, original_proxy, original_context = f40.score_f40_paths, engine.build_formal_proxy_bank, engine.build_order_context_matrix
        original_f40_match = f40.match_f40_sources
        original_bind, original_consume, original_finish = PairReducerSink.bind_context, PairReducerSink._consume_response_sources, PairReducerSink.finish
        original_profiles = inputs.public_response_profiles
        original_bbo_prepare = BboResponseInputs.prepare_pairs
        original_aggregate = engine._StockDayExecution._aggregate_specification
        original_template_bank = scorers.score_response_factor_bank
        original_template_actions = scorers.build_response_action_table
        original_purposes = purposes._reduce_purposes_v2
        observer = self

        def matched(artifacts,name,edges,params):
            output = originals['_matched_pair_output'](artifacts,name,edges,params)
            member = LOGIC.get(name)
            if member:
                observer.edges[member] = clean_frame(edges)
                observer.params[member] = params
                observer.artifacts = artifacts
            return output

        def chain_artifact(artifacts,params):
            output = originals['_chain_artifact'](artifacts,params)
            observer._chain_parameters[id(output)] = params
            return output

        def chain_output(artifacts,name,artifact,score_by_chain):
            output = originals['_chain_output'](artifacts,name,artifact,score_by_chain)
            member = LOGIC.get(name)
            if member:
                observer.edges[member] = clean_frame(artifact.edges)
                observer.chains[member] = (artifact,dict(score_by_chain))
                observer.chain_params[member] = observer._chain_parameters[id(artifact)]
                observer.artifacts = artifacts
                if member in ('f38_adaptive_c','f41_reactive_c'):
                    observer.chain_response_bound[member] = dict(current=observer.chain_response_current.get(id(artifact.edges)),
                        **{mode:observer.alt_chains[mode].get(id(artifact.edges)) for mode in ('a','b')})
                if member=='f36_escalate_c':
                    from algobench.formal_primitives import sat
                    params = observer.chain_params[member]
                    values = {str(c.chain_id):float(c.edge_quality_mean)*sat(max(int(c.node_count)-1,0),c=params.theta_chain_length)
                        *float(c.quantity_conservation)*float(c.price_direction_consistency)
                        *sat(float(c.aggressive_price_change_total),c=params.c_price) for c in artifact.chains.itertuples(index=False)}
                    if observer.variant!='native':
                        values = {}
                        displayed = artifacts.lifecycle.set_index('order_id').visible_has_add
                        groups = dict(tuple(artifact.edges.groupby('chain_id',sort=False)))
                        for c in artifact.chains.itertuples(index=False):
                            edges = groups.get(c.chain_id)
                            price_strength = 0.
                            if edges is not None:
                                eligible = displayed.reindex(edges.cancel_order_id).to_numpy(bool)&displayed.reindex(edges.replacement_order_id).to_numpy(bool)
                                directed = edges.directed_price_change_ticks.to_numpy(float)
                                selected = directed[eligible&np.isfinite(directed)]
                                nonzero = selected[selected!=0]
                                consistency = abs(np.sign(nonzero).sum())/len(nonzero) if len(nonzero) else 0.
                                price_strength = consistency*sat(float(np.maximum(selected,0.).sum()),c=params.c_price)
                            values[str(c.chain_id)] = float(c.edge_quality_mean)*sat(max(int(c.node_count)-1,0),c=params.theta_chain_length)*float(c.quantity_conservation)*price_strength
                    observer.f36_price_scores = originals['_chain_output'](artifacts,name,artifact,values).scores
            return output

        def f40_match(episodes,orders,parameters,**kwargs):
            result = original_f40_match(episodes,orders,parameters,**kwargs)
            if observer.variant=='px' and observer.native_market_ids:
                hypothetical,_ = original_f40_match(episodes,observer.full_lifecycle,parameters,**kwargs)
                observer.f40_hypothetical = (hypothetical,episodes)
            return result

        def paths(matches,episodes,ids,**kwargs):
            output = original_path(matches,episodes,ids,**kwargs)
            observer.edges['f40_iceberg_c'] = clean_frame(output[1]).rename(columns={'path_score':'edge_score'})
            observer.f40_episodes = clean_frame(episodes)
            observer.f40_matches = clean_frame(matches)
            observer.f40_theta_length = kwargs['theta_length']
            return output

        def proxy(**kwargs):
            observer.aggregation = kwargs['aggregation_context']
            observer.registry = kwargs['registry']
            return original_proxy(**kwargs)

        def contexts(*args,**kwargs):
            result = original_context(*args,**kwargs)
            observer.contexts = result
            return result

        def template_actions(lifecycle,prestate,edges,**kwargs):
            result = original_template_actions(lifecycle,prestate,edges,**kwargs)
            observer.template_pairs = edges[['cancel_order_id','replacement_order_id','cancel_seq','abs_delta_event_count',
                'abs_delta_t_seconds','cancel_remaining_before']].rename(columns={'abs_delta_event_count':'pair_event_distance',
                'abs_delta_t_seconds':'pair_wall_seconds','cancel_remaining_before':'remaining_quantity'}).copy()
            return result

        def template_bank(lifecycle,events,actions,**kwargs):
            sink = kwargs.get('evidence_sink')
            def evidence(fragment):
                import pyarrow as pa
                import pyarrow.compute as pc
                table = fragment.table if hasattr(fragment,'table') else fragment
                frame = table.filter(pc.is_in(table['factor_id'],
                    value_set=pa.array(['f42_bq_own_targetrepair_c','f42_bq_opp_targetrepair_c']))).to_pandas()
                for member,group in frame.groupby('factor_id',sort=False):
                    selected = group.rename(columns={'old_order_id':'cancel_order_id','response_order_id':'replacement_order_id','score':'edge_score'})
                    selected = selected.merge(observer.template_pairs,on=['cancel_order_id','replacement_order_id','pair_event_distance',
                        'pair_wall_seconds','remaining_quantity'],how='left',validate='many_to_one')
                    if selected.cancel_seq.isna().any():
                        raise ValueError('Targetrepair winner lacks its exact cancellation candidate')
                    observer.edges[member] = clean_frame(selected)
                if sink is not None:
                    sink(fragment)
            result = original_template_bank(lifecycle,events,actions,**dict(kwargs,evidence_sink=evidence))
            if observer.variant=='px' and observer.native_market_ids:
                from algobench.formal_response_templates import _EncodedResponseActions
                if isinstance(actions,_EncodedResponseActions):
                    arrays = list(actions.action_arrays)
                    flags = arrays[13].copy()
                    flags[np.isin(arrays[1],observer.facts.index[~observer.facts.has_add])] = False
                    arrays[13] = flags
                    hypothetical_actions = replace(actions,action_arrays=tuple(arrays))
                else:
                    hypothetical_actions = actions.copy()
                    mask = hypothetical_actions.action_order_id.isin(observer.facts.index[~observer.facts.has_add])
                    hypothetical_actions.loc[mask,'new_is_market'] = False
                bank,_ = original_template_bank(lifecycle,events,hypothetical_actions,
                    **dict(kwargs,evidence_sink=None))
                observer.hypothesis_template = {member:bank[member] for member in W1 if 'targetrepair' in member}
            return result

        def aggregate(execution):
            result = original_aggregate(execution)
            if execution.alias in set(W1)|set(RESPONSE.values())|{'f38_adaptive_c','f41_reactive_c','f06_touchfleet_c'}:
                observer.horizons[execution.alias] = dict(horizon=execution.horizon,
                    window=execution.engine.config.window_spec,quality=execution.quality_mask.copy(),
                    ids=execution.artifacts.lifecycle.order_id.to_numpy(np.int64),
                    anchors=execution.horizon_anchors.copy(),available=execution.available.copy())
            return result

        def bind(sink,artifacts):
            result = original_bind(sink,artifacts)
            observer.production_bbo_inputs.add(id(sink._bbo_inputs))
            if observer.variant=='px':
                reducers = {}
                for signature in sink.plan.signatures:
                    if signature.display_only:
                        reducer = ArrayLocalBestPairReducer()
                        reducer.bind_context(sink._pair_stock_context)
                        reducers[signature] = reducer
                for spec in sink.plan.transform_specs:
                    if spec.signature.display_only:
                        reducer = ArrayLocalBestPairReducer()
                        reducer.bind_context(sink._pair_stock_context)
                        reducers[spec] = reducer
                observer.hypothesis_reducers[id(sink)] = reducers
            if observer.variant!='native':
                state = {}
                context = sink._pair_stock_context
                offline_artifacts = replace(artifacts,pair_stock_context=context)
                for mode in ('a','b'):
                    evaluator = ResponseBatchEvaluator(context=context,plan=sink.plan.response_plan,
                        execution_mode='optimized',enable_edge_pruning=True)
                    reducers = {spec:ResponseArrayLocalBestReducer() for spec in sink.plan.transform_specs
                        if spec.identity in sink._array_response_identities}
                    for reducer in reducers.values():
                        reducer.bind_context(context)
                    bbo_inputs = BboResponseInputs(offline_artifacts) if sink.plan.bbo_specs else None
                    collectors = {spec:BboResponseCollector(offline_artifacts,spec.params,inputs=bbo_inputs)
                        for spec in sink.plan.bbo_specs}
                    state[mode] = (evaluator,reducers,collectors,bbo_inputs)
                observer.sink_states[id(sink)] = state
            return result

        def bbo_prepare(inputs_object,arrays,params):
            result = original_bbo_prepare(inputs_object,arrays,params)
            if (result is not None and observer.variant!='native' and id(inputs_object) in observer.production_bbo_inputs
                    and observer.bbo_previous.get(id(inputs_object)) is not result):
                observer.bbo_previous[id(inputs_object)] = result
                positions = result['positions']
                pure = np.isin(result['new_id'][positions],observer.facts.index[~observer.facts.has_add])
                selected = np.flatnonzero(pure)
                for role in ('aggressive','retreat'):
                    oldids = result['old_id'][positions[selected]]
                    actionseq = result['action_seq'][selected]
                    amplitudes = result['scores'][positions[selected]]*result[role][selected]
                    order = np.lexsort((-amplitudes,actionseq,oldids))
                    keep = np.ones(len(order),bool)
                    if len(order)>1:
                        keep[1:] = (oldids[order[1:]]!=oldids[order[:-1]])|(actionseq[order[1:]]!=actionseq[order[:-1]])
                    chosen = selected[order[keep]]
                    chunk = np.empty(len(chosen),dtype=[('old','i8'),('action','i8'),('cancel','i8'),('remaining','f8'),('quantity','f8'),('amplitude','f8')])
                    chunk['old'] = result['old_id'][positions[chosen]]
                    chunk['action'] = result['action_seq'][chosen]
                    chunk['cancel'] = result['cancel_seq'][chosen]
                    chunk['remaining'] = arrays.array('cancel_remaining_before')[positions[chosen]]
                    chunk['quantity'] = arrays.array('cancel_event_qty')[positions[chosen]]
                    chunk['amplitude'] = result['scores'][positions[chosen]]*result[role][chosen]
                    observer.bbo_candidates[role].append(chunk)
            return result

        def consume(sink,view,scored,response):
            result = original_consume(sink,view,scored,response)
            state = observer.sink_states.get(id(sink))
            if state:
                for mode,(evaluator,reducers,collectors,bbo_inputs) in state.items():
                    with patch.object(inputs,'public_response_profiles',observer.alternative(mode,original_profiles)):
                        batches = evaluator.evaluate(view,response)
                        for spec,reducer in reducers.items():
                            if spec.identity in batches:
                                reducer.consume_response(response[spec.signature],batches[spec.identity])
                        for spec,collector in collectors.items():
                            collector.consume(scored[spec.signature])
                    if bbo_inputs is not None:
                        bbo_inputs.clear_batch()
                observer.offline_batches += 1
            # Count actual positive public candidates that have a hidden native market type.
            if observer.variant=='px':
                native_market = observer.native_market_ids
                for signature,arrays in scored.items():
                    if signature.display_only:
                        unrestricted = sink._score_view_signature_arrays(view,replace(signature,display_only=False))
                        observer.hypothesis_reducers[id(sink)][signature].consume_arrays(unrestricted)
                        for spec in sink.plan.transform_specs:
                            if spec.signature!=signature:
                                continue
                            transform = sink._array_transforms.get(spec)
                            if transform is not None:
                                values = transform(unrestricted)
                                columns = {name:unrestricted.array(name) for name in unrestricted.columns}
                                columns['edge_score'] = values
                                observer.hypothesis_reducers[id(sink)][spec].consume_arrays(ScoredPairArrays(columns))
                        ids = unrestricted.array('replacement_order_id')
                        positive = np.asarray(unrestricted.array('edge_score'))>0
                        specs = [s for s in sink.plan.transform_specs if s.signature==signature]
                        label = ','.join(sorted(set(s.base_logic+':'+s.params.registered_logic for s in specs))) or str(signature.cache_key)
                        observer.potential_market[label].update(int(i) for i in ids[positive] if i in native_market)
            return result

        def finish(sink,**kwargs):
            result = original_finish(sink,**kwargs)
            if observer.variant=='px':
                from algobench.formal_pair_reducers import pair_transform_identity
                for spec,reducer in observer.hypothesis_reducers.get(id(sink),{}).items():
                    frame = reducer.finish(**kwargs)
                    if hasattr(spec,'base_logic'):
                        params = replace(spec.params,display_only=False)
                        observer.hypothesis_transformed[pair_transform_identity(spec.base_logic,params)] = frame
                    else:
                        observer.hypothesis_local[replace(spec,display_only=False)] = frame
            for spec in sink.plan.transform_specs:
                member = RESPONSE.get(spec.params.registered_logic)
                if spec.base_logic=='best_quote_response' and 'targetrepair' in spec.params.registered_logic:
                    member = ('f42_bq_own_targetrepair_c' if 'own' in spec.params.registered_logic else 'f42_bq_opp_targetrepair_c')
                if member and spec.identity in result.transformed_local_best:
                    observer.edges[member] = clean_frame(result.transformed_local_best[spec.identity])
                    observer.params[member] = spec.params
            for spec in sink.plan.bbo_specs:
                member = RESPONSE.get(spec.params.registered_logic)
                if member:
                    frame = clean_frame(result.bbo_results[spec.identity].matches)
                    metadata = []
                    for row in frame.itertuples(index=False):
                        sign = 1. if row.side=='B' else -1.
                        role = 'aggressive' if sign*sink._bbo_inputs.delta[int(row.event_id)]>0 else 'retreat'
                        if role not in observer.bbo_sorted:
                            chunks = observer.bbo_candidates.get(role,[])
                            if chunks:
                                packed = np.concatenate(chunks)
                                order = np.lexsort((-packed['amplitude'],packed['action'],packed['old']))
                                packed = packed[order]
                                keep = np.ones(len(packed),bool)
                                keep[1:] = (packed['old'][1:]!=packed['old'][:-1])|(packed['action'][1:]!=packed['action'][:-1])
                                packed = packed[keep]
                                keys = np.empty(len(packed),dtype=[('old','i8'),('action','i8')])
                                keys['old'],keys['action'] = packed['old'],packed['action']
                                observer.bbo_sorted[role] = (keys,packed)
                                observer.bbo_candidates[role].clear()
                            else:
                                observer.bbo_sorted[role] = (np.empty(0,dtype=[('old','i8'),('action','i8')]),None)
                        keys,packed = observer.bbo_sorted[role]
                        key = np.array((int(row.cancel_order_id),int(row.action_seq)),dtype=keys.dtype)
                        position = int(np.searchsorted(keys,key))
                        entry = packed[position] if position<len(keys) and keys[position]==key else None
                        metadata.append(dict(cancel_seq=int(entry['cancel']) if entry is not None else -1,
                            cancel_remaining_before=float(entry['remaining']) if entry is not None else np.nan,
                            cancel_event_qty=float(entry['quantity']) if entry is not None else np.nan,response_source='BBO_'+role))
                    if metadata:
                        extra = pd.DataFrame(metadata,index=frame.index)
                        for column in extra:
                            frame[column] = extra[column]
                    observer.edges[member] = frame
                    observer.params[member] = spec.params
            for mode,(_,reducers,collectors,_) in observer.sink_states.get(id(sink),{}).items():
                for spec,reducer in reducers.items():
                    member = RESPONSE.get(spec.params.registered_logic)
                    frame = reducer.finish(**kwargs)
                    if member:
                        observer.alt_edges[mode][member] = clean_frame(frame)
                for spec,collector in collectors.items():
                    member = RESPONSE.get(spec.params.registered_logic)
                    if member:
                        observer.alt_edges[mode][member] = clean_frame(collector.finish().matches)
            return result

        def unified(artifacts,params,edges,**kwargs):
            result = originals['_unified_response_scores_for_edges'](artifacts,params,edges,**kwargs)
            observer.chain_response_current[id(edges)] = np.asarray(result).copy()
            if observer.variant!='native' and len(edges):
                from algobench.formal_response_engine import (ResponseActionProfileSignature,ResponseKernelSignature,
                    ResponseRuleSpec,ResponseComputeGroup,ResponseOutputSpec,ResponseReductionPlan,RESPONSE_EVALUATOR_IMPACT)
                signature = ResponseActionProfileSignature('replacement_action_profile_v1',params.c_price,
                    params.c_quantity_reduction,params.c_queue_improvement,theta_marketability_ticks=params.theta_marketability_ticks)
                pair = ('offline_chain',)
                group = ResponseComputeGroup('unified_response',RESPONSE_EVALUATOR_IMPACT,pair,
                    ResponseKernelSignature.from_parameters(params),signature,
                    tuple(ResponseRuleSpec(*r) for r in scorers._unified_response_rules()))
                identity = ('offline',)
                plan = ResponseReductionPlan(kernel_signatures=(group.kernel_signature,),rule_specs=group.rule_specs,
                    compute_groups=(group,),outputs=(ResponseOutputSpec(identity,'unified_response','offline',group),))
                for mode in ('a','b'):
                    evaluator = ResponseBatchEvaluator(context=artifacts.pair_stock_context,plan=plan,execution_mode='optimized')
                    with patch.object(inputs,'public_response_profiles',observer.alternative(mode,original_profiles)):
                        values = evaluator.evaluate(None,{pair:edges})[identity].edge_score
                    observer.alt_chains[mode][id(edges)] = np.nan_to_num(values,nan=0.)
            return result

        def purpose_reduce(aggregation,mechanisms,contributions,passive,aggressive,passive_valid,
                aggressive_valid,refill_valid,withdrawal_valid,states,telemetry,**kwargs):
            result = original_purposes(aggregation,mechanisms,contributions,passive,aggressive,passive_valid,
                aggressive_valid,refill_valid,withdrawal_valid,states,telemetry,**kwargs)
            if observer.variant!='native':
                partial = np.isin(aggregation.order_id,observer.facts.index[(observer.facts.initial_quantity>0)&observer.facts.has_add])
                adjusted = dict(contributions)
                for name in ('p01_maker_wide_spread','p02_maker_refresh','p03_maker_depletion_refill',
                        'p04_maker_against_book','p17_counterflow_buy_liquidity','p18_counterflow_sell_liquidity'):
                    adjusted[name] = contributions[name].copy()
                    adjusted[name][partial] = 0.
                alternative_passive = passive.copy()
                alternative_passive[partial] = 0.
                alternate = original_purposes(aggregation,mechanisms,adjusted,alternative_passive,aggressive,
                    passive_valid,aggressive_valid,refill_valid,withdrawal_valid,states,dict(telemetry),**kwargs)
                observer.passivity_counterfactual = {name:dict(current=float(result.values[name]),
                    entry_passivity=float(alternate.values[name])) for name in result.values
                    if name.startswith(('p01_','p02_','p03_','p04_','p06_','p17_','p18_'))}
            return result

        with ExitStack() as stack:
            for name,function in (('_matched_pair_output',matched),('_chain_artifact',chain_artifact),
                    ('_chain_output',chain_output),('_unified_response_scores_for_edges',unified)):
                stack.enter_context(patch.object(scorers,name,function))
            stack.enter_context(patch.object(f40,'score_f40_paths',paths))
            stack.enter_context(patch.object(f40,'match_f40_sources',f40_match))
            stack.enter_context(patch.object(engine,'build_formal_proxy_bank',proxy))
            stack.enter_context(patch.object(engine,'build_order_context_matrix',contexts))
            stack.enter_context(patch.object(PairReducerSink,'bind_context',bind))
            stack.enter_context(patch.object(PairReducerSink,'_consume_response_sources',consume))
            stack.enter_context(patch.object(PairReducerSink,'finish',finish))
            stack.enter_context(patch.object(BboResponseInputs,'prepare_pairs',bbo_prepare))
            stack.enter_context(patch.object(purposes,'_reduce_purposes_v2',purpose_reduce))
            stack.enter_context(patch.object(engine._StockDayExecution,'_aggregate_specification',aggregate))
            stack.enter_context(patch.object(scorers,'score_response_factor_bank',template_bank))
            stack.enter_context(patch.object(scorers,'build_response_action_table',template_actions))
            yield self

    def effective(self,member,output,ids):
        from algobench.formal_aggregation import factor_observability
        info = self.horizons[member]
        anchors = info['anchors'] if output.horizon_anchors is None else pd.Series(info['ids']).map(output.horizon_anchors)
        valid = factor_observability(anchors,info['horizon'],window_spec=info['window']).to_numpy(bool)&info['quality']
        values = output.scores.reindex(info['ids']).to_numpy(float)
        values = np.where(valid&np.isfinite(values),values,0.)
        return pd.Series(values,index=info['ids']).reindex(ids).to_numpy(float)

    def response_output(self,member,frame):
        import algobench.formal_scorers as scorers
        if member.startswith('f42_'):
            from types import SimpleNamespace
            from algobench.formal_pair_reducers import pair_transform_identity
            params = self.params[member]
            identity = pair_transform_identity('best_quote_response',params)
            store = SimpleNamespace(_pair_reduction_result=SimpleNamespace(bbo_results={identity:SimpleNamespace(matches=frame,telemetry={})}))
            return scorers.score_best_quote_response(replace(self.artifacts,pair_candidates=store),params)
        evidence = [((int(r.cancel_order_id),int(r.replacement_order_id)),float(r.edge_score),
            pd.Timestamp(r.response_action_ts),'diagnostic') for r in frame.itertuples(index=False) if np.isfinite(r.edge_score)]
        return scorers._evidence_output(self.artifacts,member,evidence)

    def alternative_scores(self,capture):
        from algobench.formal_primitives import sat
        result = {}
        for mode in ('a','b'):
            scores = {member:self.effective(member,self.response_output(member,frame),capture['ids'])
                for member,frame in self.alt_edges[mode].items()}
            for member in ('f38_adaptive_c','f41_reactive_c'):
                if member not in self.chains:
                    continue
                artifact,original = self.chains[member]
                bound = self.chain_response_bound.get(member,{})
                alternate = bound.get(mode)
                if alternate is None:
                    continue
                current = bound.get('current')
                if current is None:
                    continue
                table = pd.DataFrame({'chain':artifact.edges.chain_id.to_numpy(),'old':np.nan_to_num(current,nan=0.),'new':alternate})
                avg = table.groupby('chain',sort=False)[['old','new']].mean()
                by_chain = {}
                for row in artifact.chains.itertuples(index=False):
                    key = str(row.chain_id)
                    old,new = avg.loc[row.chain_id]
                    value = original[key]*new/old if old>0 else 0.
                    by_chain[key] = value
                import algobench.formal_scorers as scorers
                output = scorers._chain_output(self.artifacts,member,artifact,by_chain)
                scores[member] = self.effective(member,output,capture['ids'])
            result[mode] = scores
        return result

    def market_hypothesis(self,capture):
        import algobench.formal_scorers as scorers
        from algobench.formal_pair_reducers import PairReductionResult
        from algobench.formal_engine import ScorerOutput
        from types import SimpleNamespace
        reduced = PairReductionResult(local_best=self.hypothesis_local,split_groups={},merge_groups={},
            burst_evidence={},transformed_local_best=self.hypothesis_transformed,transform_errors={},
            telemetry_counts={},bbo_results={})
        artifacts = replace(self.artifacts,pair_candidates=SimpleNamespace(_pair_reduction_result=reduced,_pair_scoring_mode='stream'))
        result = []
        for member in W1:
            if member=='f40_iceberg_c':
                if self.native_market_ids:
                    from algobench.formal_f40_stages import score_f40_paths
                    matches,episodes = self.f40_hypothetical
                    ids = self.full_lifecycle.order_id.to_numpy(np.int64)
                    scored,evidence = score_f40_paths(matches,episodes,ids,theta_length=self.f40_theta_length)
                    anchors = pd.to_datetime(self.full_lifecycle.set_index('order_id').submit_ts).reindex(ids)
                    if len(evidence):
                        ends = pd.Series(anchors.reindex(evidence.replacement_order_id).to_numpy(),index=evidence.path_id).groupby(level=0,sort=False).max()
                        for column in ('source_order_id','replacement_order_id'):
                            membership = evidence[['path_id',column]].drop_duplicates(column)
                            anchors.loc[membership[column]] = ends.reindex(membership.path_id).to_numpy()
                    values = self.effective(member,ScorerOutput(pd.Series(scored,index=ids),anchors),capture['ids'])
                    selected = (values>0)&np.isin(capture['ids'],list(self.native_market_ids))
                    added = capture['ids'][selected]
                    self.f40_market_hypothesis = dict(positive_market_order_count=len(added),
                        market_order_types=self.native_types.reindex(added).value_counts().to_dict(),
                        hypothetical_matched_edges=len(matches))
                result.append(dict(member=member,scope='positive_effective_matched_path',**self.f40_market_hypothesis))
                continue
            if not self.native_market_ids:
                result.append(dict(member=member,scope='positive_effective_order_score',orders=0,types={},score=0.))
                continue
            if 'targetrepair' in member:
                output = ScorerOutput(scores=self.hypothesis_template[member])
                values = self.effective(member,output,capture['ids'])
                ids = capture['ids'][(values>0)&np.isin(capture['ids'],list(self.native_market_ids))]
                result.append(dict(member=member,scope='positive_effective_order_score',orders=len(ids),
                    types=self.native_types.reindex(ids).value_counts().to_dict(),score=float(values[np.isin(capture['ids'],ids)].sum())))
                continue
            params = self.params.get(member,self.chain_params.get(member))
            if params is None:
                continue
            params = replace(params,display_only=False)
            if member=='f13_refresh_c':
                output = scorers.score_same_level_refresh(artifacts,params)
            elif member=='f33_bbofollow_c':
                output = scorers.score_bbo_following_run(artifacts,params)
            elif member=='f16_priorityworse_c':
                output = scorers.score_queue_priority_component(artifacts,params)
            else:
                from algobench.formal_primitives import sat
                artifact,_ = self.chains[member]
                scores = {str(c.chain_id):float(c.edge_quality_mean)*sat(max(int(c.node_count)-1,0),c=params.theta_chain_length)
                    *float(c.quantity_conservation)*float(c.price_direction_consistency)
                    *sat(float(c.aggressive_price_change_total),c=params.c_price) for c in artifact.chains.itertuples(index=False)}
                output = scorers._chain_output(artifacts,member,artifact,scores)
            values = self.effective(member,output,capture['ids'])
            ids = capture['ids'][(values>0)&np.isin(capture['ids'],list(self.native_market_ids))]
            result.append(dict(member=member,scope='positive_effective_order_score',orders=len(ids),
                types=self.native_types.reindex(ids).value_counts().to_dict(),score=float(values[np.isin(capture['ids'],ids)].sum())))
        return result


class BookFacts:
    """Derive bounded order stories from the already computed replay and raw input."""
    def __init__(self,raw,events,plan,facts,replay):
        self.raw,self.events,self.plan,self.facts,self.replay = raw,events,plan,facts,replay
        self.life = replay.lifecycle.set_index('order_id',drop=False)
        self.order = raw[0].set_index('order_id',drop=False)
        self.pre = replay.event_prestate
        order_rows = self.pre.loc[self.pre.event_leg.eq('order')].drop_duplicates('action_order_id')
        self.order_pre = order_rows.set_index('action_order_id',drop=False)
        self.cancel_pre = self.pre.loc[self.pre.event_leg.eq('cancel')].set_index(['action_order_id','seq'])
        self.axis = self.pre.sort_values(['seq','event_pos'],kind='stable').drop_duplicates('seq',keep='first')
        self.seqs = self.axis.seq.to_numpy(np.int64)
        trade = raw[1]
        source_seq = {oid:int(row.seq) for oid,row in plan.orders.items()}
        active = np.where(trade.bid_id.map(source_seq).to_numpy()>trade.ask_id.map(source_seq).to_numpy(),trade.bid_id,trade.ask_id)
        trade = trade.assign(active_order_id=active)
        self.trades = {int(oid):group.sort_values('seq',kind='stable') for oid,group in trade.groupby('active_order_id',sort=False)}
        self.public_ids = pd.Index(facts.index)
        self.memo = {}
        self.order_times = pd.to_datetime(raw[0].data_time).to_numpy(dtype='datetime64[ns]').astype(np.int64)
        self.time_order = np.argsort(self.order_times,kind='stable')
        self.sorted_times = self.order_times[self.time_order]

    @staticmethod
    def bbo(row):
        if row is None:
            return [np.nan,np.nan]
        values = [row.get('best_bid_tick_pre',np.nan),row.get('best_ask_tick_pre',np.nan)]
        return [np.nan if pd.isna(value) else float(value)/10000. for value in values]

    def at(self,seq,after=False):
        p = np.searchsorted(self.seqs,seq,side='right' if after else 'left')
        return self.axis.iloc[min(p,len(self.axis)-1)] if p<len(self.axis) else None

    def story(self,oid,old=None,oldseq=None,oldprice=None):
        oid = int(oid)
        if oid not in self.memo:
            source = self.order.loc[oid]
            fact = self.facts.loc[oid]
            fills = self.trades.get(oid,self.raw[1].iloc[:0])
            fills = fills.loc[fills.seq.le(fact.initial_end_seq)]
            submit = self.order_pre.loc[oid] if oid in self.order_pre.index else None
            side = source.side
            counterpart = fills.ask_id if side=='B' else fills.bid_id
            counterpart_rows = []
            for other,group in fills.groupby('ask_id' if side=='B' else 'bid_id',sort=False):
                other = int(other)
                other_source = self.order.loc[other]
                other_fact = self.facts.loc[other] if other in self.facts.index else None
                age = (pd.Timestamp(source.data_time)-pd.Timestamp(other_source.data_time)).total_seconds()
                bbo = self.bbo(submit)
                p = float(group.price.iloc[0])
                counterpart_rows.append(dict(order_id=other,price=p,quantity=float(group.qty.sum()) if 'qty' in group else float(group.volume.sum()),
                    resting_seconds=age,initial_aggressor_residual=bool(other_fact is not None and other_fact.initial_quantity>0 and other_fact.has_add),
                    best_before_new=(bool(abs(p-bbo[1 if side=='B' else 0])<1e-8)
                        if np.isfinite(bbo[1 if side=='B' else 0]) else None)))
            stamp = pd.Timestamp(source.data_time)
            left,right = np.searchsorted(self.sorted_times,[stamp.value-3_110_000_000,stamp.value+3_110_000_000],side='left')
            local = self.raw[0].iloc[self.time_order[left:right]]
            q = float(fact.quantity)
            near = (local.side.eq(side)&(local.price.sub(float(source.price)).abs()<=.010000001)
                &(local.qty.sub(q).abs()<=.1*max(q,1.)))
            neighbors = local.loc[near&local.order_id.ne(oid)]
            has_add = neighbors.order_id.map(self.facts.has_add).eq(True)
            result = dict(order_id=oid,time=str(stamp),side=str(side),ord_type=str(source.ord_type),
                order_price=float(source.price),quantity=q,initial_quantity=int(fact.initial_quantity),has_add=bool(fact.has_add),
                pX=float(fact.execution_price)/10000.,pX_equals_order_price=bool(abs(float(fact.execution_price)/10000.-float(source.price))<1e-8),
                swept_levels=int(fills.price.nunique()),counterparties=counterpart_rows,
                new_pre_bbo=self.bbo(submit),new_post_bbo=self.bbo(self.at(int(fact.initial_end_seq),after=True)),
                repeat_window_seconds=3.11,repeat_price_ticks=1,repeat_qty_fraction=.1,
                repeated_displayed=int(has_add.sum()),repeated_pure=int((~has_add&neighbors.order_id.isin(self.public_ids)).sum()),
                repeated_other=int((~neighbors.order_id.isin(self.public_ids)).sum()),
                repeated_before=int((pd.to_datetime(neighbors.data_time)<stamp).sum()),
                repeated_after=int((pd.to_datetime(neighbors.data_time)>stamp).sum()))
            self.memo[oid] = result
        result = dict(self.memo[oid])
        if old is not None:
            old = int(old)
            if old in self.life.index:
                row = self.life.loc[old]
                result.update(old_order_id=old,old_type=str(row.ord_type),old_price=float(row.submit_price_tick)/10000.,
                    old_submit_time=str(row.submit_ts),old_submit_quantity=float(row.submit_qty))
                seq = oldseq if oldseq is not None else int(row.submit_seq)
                cancel = self.cancel_pre.loc[(old,int(seq))] if (old,int(seq)) in self.cancel_pre.index else None
                if isinstance(cancel,pd.DataFrame):
                    cancel = cancel.iloc[0]
                result.update(old_event_seq=int(seq),old_event_pre_bbo=self.bbo(cancel if cancel is not None else self.at(seq)),
                    old_cancel_quantity=float(cancel.qty) if cancel is not None else None,
                    old_remaining_before=float(cancel.remaining_qty_pre) if cancel is not None and 'remaining_qty_pre' in cancel else None)
                comparison_price = float(oldprice)/10000. if oldprice is not None else result['old_price']
                directed = (1. if result['side']=='B' else -1.)*(result['order_price']-comparison_price)
                result['price_relation'] = 'same' if abs(directed)<1e-8 else 'more_aggressive' if directed>0 else 'more_conservative'
                result['comparison_price'] = comparison_price
        return result


def order_scores(capture,member,ids):
    source = capture['scores'].get(member)
    if source is None:
        return np.full(len(ids),np.nan)
    return pd.Series(source,index=capture['ids']).reindex(ids).to_numpy(float)


def summarize_stock(code,book,variants,observers,vectors):
    native = variants['native']
    ids = native['ids']
    pure_ids = book.facts.index[(book.facts.initial_quantity>0)&~book.facts.has_add]
    summary = dict(code=code,vectors=vectors,classification=[],w1_totals=[],w1_dimensions=[],samples=[],decomposition=[],retreat=[],retreat_samples=[],
        alternatives={},f16_missing=[],passivity=[],queue=[],schemas={},potential_market=[])
    observation = observers['native']
    summary['schemas'] = dict(lifecycle=list(book.life),prestate=list(book.pre),orders=list(book.raw[0]),trades=list(book.raw[1]),
        edges={m:list(f) for m,f in observation.edges.items()})
    for member in W1:
        score = order_scores(native,member,ids)
        if member=='f36_escalate_c' and observation.f36_price_scores is not None:
            score = observation.f36_price_scores.reindex(ids).to_numpy(float)
            mask = pd.Series(observation.horizons[member]['available'],index=observation.horizons[member]['ids']).reindex(ids).to_numpy(bool)
            score = np.where(mask,score,0.)
        selected = np.isin(ids,pure_ids)&(score>0)
        frame = observation.edges.get(member,pd.DataFrame())
        key = 'source_order_id' if member=='f40_iceberg_c' else 'cancel_order_id'
        best = {}
        if len(frame):
            for row in frame.itertuples(index=False):
                oid = int(row.replacement_order_id)
                value = float(getattr(row,'edge_score',1.))
                if oid not in best or value>best[oid][0]:
                    best[oid] = value,row
        groups = defaultdict(lambda:dict(orders=0,score=0.))
        dimensions = defaultdict(lambda:dict(orders=0,score=0.))
        examples = defaultdict(list)
        for oid,value in zip(ids[selected],score[selected]):
            item = best.get(int(oid))
            row = item[1] if item else None
            old = getattr(row,key,None) if row is not None else None
            oldseq = getattr(row,'cancel_seq',None) if row is not None else None
            oldprice = None
            if member=='f40_iceberg_c' and row is not None and observation.f40_episodes is not None:
                matching = observation.f40_matches.loc[observation.f40_matches.replacement_order_id.eq(oid)]
                if len(matching):
                    ep = observation.f40_episodes.set_index('episode_id').loc[matching.episode_id.iloc[0]]
                    oldprice = next((float(ep[c]) for c in ('price_tick','episode_price_tick','trade_price_tick') if c in ep),None)
                    oldseq = next((int(ep[c]) for c in ('episode_end_seq','end_seq') if c in ep),None)
            story = book.story(oid,old,oldseq,oldprice)
            if row is not None and hasattr(row,'event_seq'):
                shock_seq = int(row.event_seq)
                story.update(trigger_seq=shock_seq,trigger_time=str(pd.Timestamp(row.event_ts_ns)),
                    trigger_pre_bbo=book.bbo(book.at(shock_seq)),trigger_post_bbo=book.bbo(book.at(shock_seq,after=True)))
            counterpart = story['counterparties']
            category = (story.get('price_relation','unresolved_edge'),str(story['swept_levels']),
                str(story['pX_equals_order_price']),str(any(c['initial_aggressor_residual'] for c in counterpart)),
                story['ord_type'])
            groups[category]['orders'] += 1
            groups[category]['score'] += float(value)
            age = min((c['resting_seconds'] for c in counterpart),default=np.nan)
            age_bucket = ('unknown' if not np.isfinite(age) else 'under_1ms' if age<.001 else
                '1_to_100ms' if age<.1 else '100ms_to_1s' if age<1. else '1_to_3.11s' if age<3.11 else 'over_3.11s')
            bbo_old,bbo_new,bbo_after = story.get('old_event_pre_bbo',[np.nan,np.nan]),story['new_pre_bbo'],story['new_post_bbo']
            movement = 'unknown'
            if all(x is not None and np.isfinite(x) for x in bbo_old+bbo_new+bbo_after):
                movement = ('unchanged' if bbo_old==bbo_new==bbo_after else
                    'opponent_changed_before_new' if bbo_old[1 if story['side']=='B' else 0]!=bbo_new[1 if story['side']=='B' else 0] else
                    'only_same_side_or_post_changed')
            facts = dict(counterparty_youngest_age=age_bucket,
                hits_best_before_new=('unknown' if not counterpart or any(c['best_before_new'] is None for c in counterpart)
                    else str(all(c['best_before_new'] for c in counterpart))),
                repeat_displayed='0' if story['repeated_displayed']==0 else '1' if story['repeated_displayed']==1 else '2plus',
                repeat_pure='0' if story['repeated_pure']==0 else '1' if story['repeated_pure']==1 else '2plus',
                bbo_movement=movement)
            for dimension,category_value in facts.items():
                dimensions[(dimension,category_value)]['orders'] += 1
                dimensions[(dimension,category_value)]['score'] += float(value)
            if len(examples[category])<20:
                px = (observers['px'].f36_price_scores.reindex([oid]).iloc[0] if member=='f36_escalate_c' else order_scores(variants['px'],member,[oid])[0])
                act = (observers['act'].f36_price_scores.reindex([oid]).iloc[0] if member=='f36_escalate_c' else order_scores(variants['act'],member,[oid])[0])
                story.update(member=member,native_score=float(value),
                    native_final_score=float(order_scores(native,member,[oid])[0]),
                    px_score=float(px),act_score=float(act))
                examples[category].append(story)
        total = float(np.nansum(score))
        pure_total = float(np.nansum(score[selected]))
        summary['w1_totals'].append(dict(member=member,all_order_score=total,pure_order_score=pure_total,
            pure_orders=int(selected.sum()),all_orders=len(ids)))
        for category,stats in groups.items():
            summary['classification'].append(dict(member=member,price_relation=category[0],swept_levels=int(category[1]),
                pX_equals_order_price=category[2]=='True',hits_aggressor_residual=category[3]=='True',ord_type=category[4],
                **stats,all_order_score=total,pure_order_score=pure_total))
        for rows in examples.values():
            summary['samples'].extend(rows)
        for (dimension,category_value),stats in dimensions.items():
            summary['w1_dimensions'].append(dict(member=member,dimension=dimension,category=category_value,
                **stats,pure_order_score=pure_total,all_order_score=total))
    for member in ('f40_iceberg_c','f33_bbofollow_c'):
        union = sorted(set(ids)|set(variants['px']['ids']))
        a,b = (np.nan_to_num(order_scores(variants[v],member,union),nan=0.) for v in ('native','px'))
        pure = np.isin(union,pure_ids)
        for group,mask in (('pure_execution',pure),('displayed',np.isin(union,book.facts.index[book.facts.has_add])),
                ('other',~np.isin(union,book.facts.index))):
            summary['decomposition'].append(dict(member=member,group=group,orders=int(mask.sum()),
                changed=int(np.count_nonzero(a[mask]!=b[mask])),native_score=float(a[mask].sum()),px_score=float(b[mask].sum()),
                signed_difference=float((b[mask]-a[mask]).sum()),absolute_difference=float(np.abs(b[mask]-a[mask]).sum())))
    summary['f16_missing_totals'] = []
    from summarize_sse_substitution_acceptance_r2 import exact_equal
    for member in ('f16_queueimp_same_c','f16_frontkeep_c'):
        frames = {v:observers[v].edges.get(member,pd.DataFrame()) for v in ('native','px')}
        if not all('cancel_order_id' in f for f in frames.values()):
            continue
        n,p = (set(f.cancel_order_id) for f in frames.values())
        public_ids = variants['px']['ids']
        left,right = (order_scores(variants[v],member,public_ids) for v in ('native','px'))
        bucket = defaultdict(lambda:dict(orders=0,absolute_score_difference=0.))
        for pos in np.flatnonzero(~exact_equal(left,right)):
            oid = int(public_ids[pos])
            if oid in n and oid in p:
                continue
            kind = str(book.order.loc[oid].ord_type)
            location = 'both_missing' if oid not in n and oid not in p else 'native_missing' if oid not in n else 'public_missing'
            bucket[(kind,location)]['orders'] += 1
            bucket[(kind,location)]['absolute_score_difference'] += abs(float(np.nan_to_num(left[pos])-np.nan_to_num(right[pos])))
            if sum(r['member']==member and r['ord_type']==kind and r['missing']==location for r in summary['f16_missing'])<20:
                summary['f16_missing'].append(dict(member=member,order_id=oid,ord_type=kind,pure=oid in pure_ids,
                    missing=location,native_score=float(left[pos]),px_score=float(right[pos])))
        summary['f16_missing_totals'].extend(dict(member=member,ord_type=kind,missing=location,**stats)
            for (kind,location),stats in bucket.items())
    return summary


def retreat_review(summary,book,variants,observers):
    from algobench.formal_response_engine import response_action_profile_values
    from algobench.formal_proxy_bank import reduce_source_projections
    from summarize_sse_substitution_acceptance_r2 import exact_equal
    pure_ids = book.facts.index[(book.facts.initial_quantity>0)&~book.facts.has_add]
    for variant in ('px','act'):
        obs,capture = observers[variant],variants[variant]
        summary['alternatives'][variant] = {}
        alternate = obs.alternative_scores(capture)
        for mode,scores in alternate.items():
            summary['alternatives'][variant][mode] = reduce_source_projections(registry=obs.registry,
                aggregation_context=obs.aggregation,scorer_scores=scores) if scores else {}
        for member in RESPONSE.values():
            frame = obs.edges.get(member,pd.DataFrame())
            if frame.empty:
                continue
            params = obs.params[member]
            recon = obs.effective(member,obs.response_output(member,frame),capture['ids'])
            current = order_scores(capture,member,capture['ids'])
            supported = np.isclose(recon,np.nan_to_num(current,nan=0.),rtol=1e-12,atol=1e-14)
            select = frame.replacement_order_id.isin(pure_ids).to_numpy()
            if 'response_source' in frame:
                sources = frame.response_source.astype(str).to_numpy()
                retreat_branch = np.array([any(token in s for token in ('retreat','widening','volatility_jump','opponent_bbo_toward')) for s in sources])
            elif 'action_profile' in frame:
                retreat_branch = frame.action_profile.astype(str).eq('retreat').to_numpy()
            elif 'action_kind' in frame:
                retreat_branch = frame.action_kind.astype(str).str.contains('retreat').to_numpy()
            else:
                retreat_branch = np.ones(len(frame),bool)
            stats = []
            for index,row in enumerate(frame.itertuples(index=False)):
                if not select[index]:
                    continue
                old,new = int(row.cancel_order_id),int(row.replacement_order_id)
                seq = int(row.cancel_seq)
                cancel = book.cancel_pre.loc[(old,seq)] if (old,seq) in book.cancel_pre.index else None
                if isinstance(cancel,pd.DataFrame):
                    cancel = cancel.iloc[0]
                oldq = float(getattr(row,'cancel_remaining_before',0.))
                if not oldq and cancel is not None:
                    oldq = next((float(cancel[k]) for k in ('remaining_qty_pre','remaining_before','remaining_qty') if k in cancel),0.)
                quantity = float(cancel.qty) if cancel is not None else float(getattr(row,'cancel_event_qty',0.))
                current_retreat = min(max(quantity/oldq,0.),1.) if oldq>0 else 0.
                if current_retreat<=0 or not retreat_branch[index]:
                    continue
                fact = book.facts.loc[new]
                native_price = float(book.life.loc[new].submit_price_tick)
                oldprice = float(book.life.loc[old].submit_price_tick)
                sign = 1. if book.life.loc[new].side=='B' else -1.
                native_directed = (sign*(native_price-oldprice)/100.
                    if book.life.loc[new].ord_type=='L' and book.life.loc[old].ord_type=='L' else np.nan)
                pX_directed = sign*(float(fact.execution_price)-oldprice)/100.
                arguments = dict(cancel_remaining_before=oldq,replacement_submit_qty=float(fact.quantity),
                    c_price=params.c_price,c_quantity_reduction=params.c_quantity_reduction)
                native_arguments = dict(arguments,replacement_submit_qty=float(book.life.loc[new].submit_qty))
                native_retreat = response_action_profile_values(directed_price_change=native_directed,**native_arguments)[1]
                a = response_action_profile_values(directed_price_change=0.,**arguments)[1]
                b = response_action_profile_values(directed_price_change=pX_directed,**arguments)[1]
                stats.append(dict(cancel_order_id=old,replacement_order_id=new,cancel_seq=seq,
                    retreat=current_retreat,native_retreat=native_retreat,alternative_a=a,alternative_b=b,
                    cancel_remaining_before=oldq,
                    edge_score=float(row.edge_score),source=str(getattr(row,'response_source',getattr(row,'action_profile','BBO')))))
            st = pd.DataFrame(stats)
            if st.empty:
                summary['retreat'].append(dict(member=member,variant=variant,edges=0,reconstruction_mismatch=int((~supported).sum())))
                continue
            # Allocate each final winning order exactly once, retaining endpoint ownership.
            best = {}
            keys = {(int(r.cancel_order_id),int(r.replacement_order_id),int(r.cancel_seq)) for r in st.itertuples(index=False)}
            for row in frame.itertuples(index=False):
                is_selected = (int(row.cancel_order_id),int(row.replacement_order_id),int(row.cancel_seq)) in keys
                for role,key in (('old','cancel_order_id'),('new','replacement_order_id')):
                    oid = int(getattr(row,key))
                    value = float(row.edge_score)
                    if oid not in best or value>best[oid][0]:
                        best[oid] = (value,role,is_selected)
            effective_by_id = dict(zip(capture['ids'],current))
            old_sum = sum(min(v,float(effective_by_id.get(oid,0.))) for oid,(v,role,selected) in best.items() if selected and role=='old')
            new_sum = sum(min(v,float(effective_by_id.get(oid,0.))) for oid,(v,role,selected) in best.items() if selected and role=='new')
            summary['retreat'].append(dict(member=member,variant=variant,edges=len(st),
                retreat_quantiles={str(q):float(st.retreat.quantile(q)) for q in (0,.25,.5,.75,.95,1)},
                native_retreat_quantiles={str(q):float(st.native_retreat.quantile(q)) for q in (0,.25,.5,.75,.95,1)},
                edge_score_sum=float(st.edge_score.sum()),credited_old_order_score=float(old_sum),credited_new_order_score=float(new_sum),
                all_order_score=float(np.nansum(current)),reconstruction_mismatch=int((~supported).sum()),
                native_zero=int(st.native_retreat.eq(0).sum()),alternative_a_zero=int(st.alternative_a.eq(0).sum()),
                alternative_b_zero=int(st.alternative_b.eq(0).sum())))
            for row in st.sort_values('edge_score',ascending=False,kind='stable').head(20).itertuples(index=False):
                story = book.story(row.replacement_order_id,row.cancel_order_id,row.cancel_seq)
                story['old_remaining_before'] = row.cancel_remaining_before
                original_row = frame.loc[frame.cancel_order_id.eq(row.cancel_order_id)&frame.replacement_order_id.eq(row.replacement_order_id)&frame.cancel_seq.eq(row.cancel_seq)].iloc[0]
                shock_seq = int(original_row.episode_end_seq) if 'episode_end_seq' in original_row else None
                if shock_seq is None:
                    import algobench.formal_scorers as scorers
                    strength = {'trade_pressure_retreat':'retreat_trade_pressure_strength',
                        'spread_widening':'spread_widening_strength','imbalance_flip_retreat':'retreat_imbalance_flip_strength',
                        'volatility_jump':'volatility_jump_strength'}.get(row.source)
                    if strength:
                        edge = next(frame.loc[[original_row.name]].itertuples(index=False))
                        action_seq,action_ts = scorers._response_action_anchor(edge)
                        link = float(edge.time_similarity)**params.w_t*float(edge.quantity_similarity)**params.w_q
                        candidates = scorers._response_candidates_for_edge(obs.artifacts,edge,None,action_seq=action_seq,
                            action_ts=action_ts,link_score=link,action_profile={'retreat':row.retreat},params=params,
                            rules=((strength,'retreat',row.source),))
                        if candidates:
                            chosen = max(candidates,key=lambda c:(float(c['score']),int(c['shock_seq']),str(c['response_kind'])))
                            shock_seq = int(chosen['shock_seq'])
                            story['shock_score_reconstructed'] = float(chosen['score'])
                            story['shock_score_matches_edge'] = bool(np.isclose(chosen['score'],row.edge_score,rtol=1e-10,atol=1e-12))
                if shock_seq is not None:
                    shock = book.at(shock_seq)
                    story.update(shock_seq=shock_seq,shock_time=str(shock.ts),shock_type=str(shock.etype),
                        shock_pre_bbo=book.bbo(shock),shock_post_bbo=book.bbo(book.at(shock_seq,after=True)),
                        shock_quantity=float(shock.qty))
                story.update(member=member,variant=variant,retreat=row.retreat,native_retreat=row.native_retreat,
                    alternative_a=row.alternative_a,alternative_b=row.alternative_b,edge_score=row.edge_score,source=row.source,
                    native_old_score=float(order_scores(variants['native'],member,[row.cancel_order_id])[0]),
                    native_new_score=float(order_scores(variants['native'],member,[row.replacement_order_id])[0]),
                    px_old_score=float(order_scores(variants['px'],member,[row.cancel_order_id])[0]),
                    px_new_score=float(order_scores(variants['px'],member,[row.replacement_order_id])[0]),
                    act_old_score=float(order_scores(variants['act'],member,[row.cancel_order_id])[0]),
                    act_new_score=float(order_scores(variants['act'],member,[row.replacement_order_id])[0]))
                summary['retreat_samples'].append(story)


def passivity_review(summary,book,variants,observers):
    partial_ids = book.facts.index[(book.facts.initial_quantity>0)&book.facts.has_add]
    target = ('f06_touchfleet_c','f98_','f99_','f100_','f101_','f103_','f114_','f115_')
    for variant in ('px','act'):
        context = observers[variant].contexts
        if context is None:
            continue
        native_context = observers['native'].contexts
        ids = context.order_ids
        x = context['x06_passive_neartouch']
        old = pd.Series(native_context['x06_passive_neartouch'],index=native_context.order_ids).reindex(ids).to_numpy(float)
        partial = np.isin(ids,partial_ids)
        summary['passivity'].append(dict(kind='x06',variant=variant,partial_orders=int(partial.sum()),
            changed=int(np.count_nonzero(partial&~np.isclose(old,x,rtol=0,atol=1e-15))),
            native_sum=float(np.nansum(old[partial])),public_sum=float(np.nansum(x[partial])),
            purpose_counterfactual=observers[variant].passivity_counterfactual))
        aggregation = observers[variant].aggregation
        union = pd.Series(variants[variant]['union'],index=variants[variant]['ids']).reindex(ids).to_numpy(float)
        for side,mask in (('buy',aggregation.buy_side_mask),('sell',aggregation.sell_side_mask)):
            selected = partial&aggregation.count_base_mask&mask
            summary['passivity'].append(dict(kind='f63_fixed_union_marginal',variant=variant,side=side,
                public_value=float(np.sum(union[selected]*x[selected])/aggregation.window_count),
                entry_passivity_value=0.,orders=int(selected.sum())))
        for member in variants[variant]['scores']:
            if not member.startswith(target):
                continue
            public = order_scores(variants[variant],member,partial_ids)
            native = order_scores(variants['native'],member,partial_ids)
            summary['passivity'].append(dict(kind='partial_order_score',member=member,variant=variant,
                orders=len(partial_ids),changed=int(np.count_nonzero(~np.isclose(native,public,rtol=1e-12,atol=1e-14,equal_nan=True))),
                native_sum=float(np.nansum(native)),public_sum=float(np.nansum(public))))


def queue_review(summary,book):
    from algobench.formal_impacts import queue_evidence,_queue_dilution_arrays,QUEUE_HISTORICAL,build_market_impacts
    frame = queue_evidence(book.pre,book.plan)
    _,old = _queue_dilution_arrays(frame,queue_definition=QUEUE_HISTORICAL)
    _,new = _queue_dilution_arrays(frame)
    selected = (old>0)&(new==0)
    candidates = frame.loc[selected].copy()
    candidates['historical_strength'] = old[selected]
    candidates = candidates.drop_duplicates(['action_order_id','seq'])
    summary['queue_totals'] = dict(removed_events=len(candidates),historical_strength=float(candidates.historical_strength.sum()))
    impacts = build_market_impacts(frame)
    pressure_columns = [c for c in impacts if 'trade_pressure_strength' in c]
    positive_seq = impacts.loc[impacts[pressure_columns].max(axis=1).gt(0),'shock_seq'].drop_duplicates().sort_values().to_numpy(np.int64)
    starts = candidates.seq.to_numpy(np.int64)
    ends = candidates.action_order_id.map(book.facts.initial_end_seq).fillna(candidates.seq).to_numpy(np.int64)
    overlap = np.searchsorted(positive_seq,ends,side='right')>np.searchsorted(positive_seq,starts,side='left')
    summary['queue_totals']['also_f44_pressure_events'] = int(overlap.sum())
    for row in candidates.sort_values('historical_strength',ascending=False,kind='stable').head(20).itertuples(index=False):
        oid = int(row.action_order_id)
        story = book.story(oid)
        stamp = pd.Timestamp(row.ts)
        # Followers are displayed same-side orders alive and behind the incoming price.
        life = book.life
        alive = (pd.to_datetime(life.submit_ts).le(stamp)&pd.to_datetime(life.terminal_ts).ge(stamp)
            &life.side.eq(row.action_side)&life.order_id.isin(book.facts.index[book.facts.has_add]))
        price = life.submit_price_tick.to_numpy(float)
        behind = price<float(row.price_tick) if row.action_side=='B' else price>float(row.price_tick)
        followers = set(life.index[alive&behind])
        future = book.pre.loc[(pd.to_datetime(book.pre.ts)>stamp)&(pd.to_datetime(book.pre.ts)<=stamp+pd.Timedelta(seconds=3.11))]
        withdrawn = set(future.loc[future.event_leg.eq('cancel')&future.action_order_id.isin(followers),'action_order_id'])
        old_price = life.submit_price_tick
        replace_ids = set()
        for oldid in withdrawn:
            cancel_rows = future.loc[future.event_leg.eq('cancel')&future.action_order_id.eq(oldid)]
            later = future.loc[future.event_leg.eq('order')&(future.action_side.eq(row.action_side))
                &future.ts.ge(cancel_rows.ts.min())&future.price_tick.ne(old_price.loc[oldid])]
            if len(later):
                replace_ids.add(oldid)
        triggered = impacts.loc[impacts.shock_seq.between(int(row.seq),int(book.facts.loc[oid].initial_end_seq))]
        pressure_columns = [c for c in triggered if 'trade_pressure_strength' in c]
        pressure = float(triggered[pressure_columns].max().max()) if len(triggered) and pressure_columns else 0.
        story.update(historical_strength=float(row.historical_strength),displayed_followers=len(followers),
            cancelled_followers=len(withdrawn),price_changed_candidate_followers=len(replace_ids),
            no_cancel_followers=len(followers-withdrawn),f44_trade_pressure=pressure,
            price_change_link='same-side later different-price candidate; no trader identity inferred')
        summary['queue'].append(story)
