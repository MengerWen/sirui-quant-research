"""用同一候选 visitor 交叉评估真实股票的响应赢家近并列。"""
from dataclasses import replace
import math

import numpy as np
import pandas as pd

from algobench.formal_pair_native import PairNativeExecution, pair_native_execution


def prepared_axes(call):
    if '_probe_axes' in call: return call['_probe_axes']
    from algobench import formal_pairing as pairing
    from algobench.formal_pair_stream import PreparedPairCandidateInputs
    kwargs = call['kwargs']
    prepared = kwargs.get('prepared_inputs')
    if prepared is None:
        orders = pairing._prepare_order_columns(call['lifecycle'])
        prepared = PreparedPairCandidateInputs(orders,pairing._flatten_cancel_columns(orders),pairing._build_child_event_csr(orders))
    orders,cancels = prepared.orders,prepared.cancels
    segments = pairing._encode_segments(kwargs.get('source_events'))
    os,cs = segments.lookup(orders.submit_seq),segments.lookup(cancels.cancel_seq)
    spreads = pairing._prepare_spread_lookup(call['prestate']).lookup(cancels.cancel_seq,orders.order_id[cancels.cancel_old_position])
    projection = pairing._prepare_pair_tick_projection(orders,spreads,kwargs['quote_tick_metadata'])
    call['_probe_axes'] = prepared,os,cs,spreads,projection
    return call['_probe_axes']


def probe_lookups(call,prepared):
    from algobench import formal_pairing as pairing
    if '_probe_lookups' not in call:
        orders,cancels = prepared.orders,prepared.cancels
        call['_probe_lookups'] = (
            {(int(order),int(seq)):i for i,(order,seq) in enumerate(zip(
                orders.order_id[cancels.cancel_old_position],cancels.cancel_seq,strict=True))},
            {int(value):i for i,value in enumerate(orders.order_id)},pairing._build_child_event_lookup(prepared.child_csr))
    return call['_probe_lookups']


def response_probe(call, frames, settings, *, native):
    from algobench import formal_pairing as pairing
    from algobench.formal_pair_reducers import PairReducerSink
    from algobench.formal_response_engine import ResponseBatchEvaluator
    from algobench.formal_pair_native_stock import NativeCandidateCursor,NativePairReducerPlan
    from algobench.formal_pair_native_response import NativeResponseBundle
    from algobench.formal_factor_input import lookup_column
    from algobench.formal_pairing import PairCandidateBatchView
    source = next(s for s in call['kwargs']['sinks'] if isinstance(s,PairReducerSink))
    prepared,os,cs,spread,projection = prepared_axes(call)
    orders,cancels,csr = prepared.orders,prepared.cancels,prepared.child_csr
    cancel_positions,order_positions,child_lookup = probe_lookups(call,prepared)
    selected = np.asarray([(cancel_positions[int(row.cancel_order_id),int(row.cancel_seq)],
        order_positions[int(row.replacement_order_id)]) for row in frames.itertuples(index=False)],np.int64).T
    config,quote = call['kwargs']['candidate_gate_config'],call['kwargs']['quote_tick_metadata']
    context = source._native_artifacts.pair_stock_context
    scores = {}
    with pair_native_execution(replace(settings,threads=1,fused_stock=False) if native else PairNativeExecution()):
        if native:
            cursor = NativeCandidateCursor(orders,cancels,csr,order_segments=os,cancel_segments=cs,
                cancel_spreads=spread,tick_projection=projection,config=config,selected_pairs=selected)
            bundle = NativeResponseBundle(cursor,source.plan.signatures,source._response_evaluator)
            displayed = lookup_column(context.order_prestate,'visible_has_add',
                context.order_prestate.positions(orders.order_id),default=0.) > 0
            plan = None
            try:
                plan = NativePairReducerPlan(cursor,source.plan.signatures,responses=bundle,
                    order_displayed=displayed,state_budget=settings.maximum_state_bytes//4)
                while not cursor.finished: plan.advance(1_000_000)
                indices,values,_ = plan.response_snapshot()
                for i in range(indices.shape[1]):
                    group,cancel,new = map(int,indices[:3,i])
                    scores[bundle.groups[group],int(orders.order_id[cancels.cancel_old_position[cancel]]),
                        int(cancels.cancel_seq[cancel]),int(orders.order_id[new])] = float(values[3,i])
            finally:
                if plan is not None: plan.close()
                bundle.close(); cursor.close()
        else:
            batch = pairing._candidate_record_batch(orders,cancels,child_lookup,
                cancel_positions=selected[0],replacement_positions=selected[1],cancel_segments=cs,order_segments=os,
                cancel_spreads=spread,wall_limit_ns=round(config.pair_horizon_seconds*1e9),event_limit=config.event_horizon,
                candidate_gate_config=config,quote_tick_metadata=quote,indices_prefiltered=True,
                encode_arrow=False,tick_projection=projection)
            if len(batch.accepted_cancel_positions) != selected.shape[1]:
                raise ValueError('response boundary probe includes a rejected candidate')
            view = PairCandidateBatchView.from_arrays(batch.view_arrays,metadata={})
            scorer = PairReducerSink(source.plan)
            sources = {signature:scorer._score_view_signature_arrays(view,signature)
                for signature in source.plan.signatures}
            evaluator = ResponseBatchEvaluator(context=context,plan=source.plan.response_plan,
                execution_mode='optimized',enable_edge_pruning=False)
            batches = evaluator.evaluate(view,sources)
            for output in source.plan.response_plan.outputs:
                group = output.compute_group
                signature = next(s for s in source.plan.signatures if s.cache_key == group.pair_score_signature)
                arrays,result = sources[signature],batches[output.output_identity]
                positions = np.arange(arrays.num_rows) if result.source_edge_positions is None else result.source_edge_positions
                for i,position in enumerate(positions):
                    scores[group,int(arrays.array('cancel_order_id')[position]),int(arrays.array('cancel_seq')[position]),
                        int(arrays.array('replacement_order_id')[position])] = float(result.edge_score[i])
    return scores


def response_boundaries(before,after,settings):
    from algobench.formal_pair_reducers import PairReducerSink
    left = next(value for value in before['result'].sink_results if hasattr(value,'transformed_local_best'))
    right = next(value for value in after['result'].sink_results if hasattr(value,'transformed_local_best'))
    sink = next(value for value in after['kwargs']['sinks'] if isinstance(value,PairReducerSink))
    output_groups = {output.output_identity:output.compute_group for output in sink.plan.response_plan.outputs}
    records,unresolved = [],[]
    for identity,a in left.transformed_local_best.items():
        b = right.transformed_local_best[identity]
        if identity not in output_groups or len(a) != len(b) or a.empty: continue
        if not np.array_equal(a[['cancel_order_id','cancel_seq']].to_numpy(),b[['cancel_order_id','cancel_seq']].to_numpy()):
            unresolved.append(dict(identity=repr(identity),reason='cancel_axis_changed'));continue
        positions = np.flatnonzero(a.replacement_order_id.to_numpy() != b.replacement_order_id.to_numpy())
        if not len(positions): continue
        choices = a.iloc[positions].reset_index(drop=True),b.iloc[positions].reset_index(drop=True)
        # Each endpoint contains exactly one candidate per cancellation; no
        # local-best reduction can hide the cross-evaluated candidate.
        scores = [[response_probe(after,choice,settings,native=native) for choice in choices] for native in (False,True)]
        group = output_groups[identity]
        finite = np.concatenate((np.abs(a.edge_score.to_numpy()),np.abs(b.edge_score.to_numpy())))
        finite = finite[np.isfinite(finite) & (finite != 0)]
        median = float(np.median(finite)) if len(finite) else 0.
        for i,position in enumerate(positions):
            old,new = choices[0].iloc[i],choices[1].iloc[i]
            key_a = group,int(old.cancel_order_id),int(old.cancel_seq),int(old.replacement_order_id)
            key_b = group,int(new.cancel_order_id),int(new.cancel_seq),int(new.replacement_order_id)
            values = scores[0][0].get(key_a,math.nan),scores[0][1].get(key_b,math.nan),scores[1][0].get(key_a,math.nan),scores[1][1].get(key_b,math.nan)
            x,y,z,w = values
            consistent = (all(math.isfinite(value) for value in values)
                and abs(x-float(old.edge_score)) <= 1e-12*max(abs(x),abs(old.edge_score),median)
                and abs(w-float(new.edge_score)) <= 1e-12*max(abs(w),abs(new.edge_score),median))
            near = consistent and abs(x-y) <= 1e-12*max(abs(x),abs(y),median) and abs(z-w) <= 1e-12*max(abs(z),abs(w),median)
            record = dict(output_identity=repr(identity),row=int(position),cancel_order_id=int(old.cancel_order_id),
                cancel_seq=int(old.cancel_seq),old_replacement_order_id=int(old.replacement_order_id),
                new_replacement_order_id=int(new.replacement_order_id),reference_scores=[x,y],native_scores=[z,w],
                reference_margin=x-y,native_margin=w-z,median_nonzero=median,
                reference_winner_score=float(old.edge_score),native_winner_score=float(new.edge_score),
                old_tie_key=[float(old.abs_delta_t_seconds),int(old.replacement_submit_seq),int(old.replacement_order_id)],
                new_tie_key=[float(new.abs_delta_t_seconds),int(new.replacement_submit_seq),int(new.replacement_order_id)],
                boundary=near,probe_consistent_with_full_winner=consistent,downstream_pair_row=int(position),
                changed_pair_columns=[name for name in a.columns if str(old[name]) != str(new[name])])
            (records if near else unresolved).append(record)
    return dict(schema_version='pair-response-boundary-cross-score-v1',boundary_flips=records,
        defects=unresolved,review_required=bool(records),all_cross_scores_near_ties=not unresolved)


def bbo_source_probe(call,number,choices,settings,*,native):
    if not choices: return {}
    from algobench import formal_pairing as pairing
    from algobench.formal_pair_reducers import PairReducerSink
    from algobench.formal_bbo_matching import BboResponseCollector
    from algobench.formal_pair_native_stock import NativeCandidateCursor,NativePairReducerPlan
    from algobench.formal_pair_native_bbo import NativeBboBundle
    from algobench.formal_pairing import PairCandidateBatchView
    source = next(s for s in call['kwargs']['sinks'] if isinstance(s,PairReducerSink))
    spec = source.plan.bbo_specs[number]
    prepared,os,cs,spread,projection = prepared_axes(call)
    orders,cancels,csr = prepared.orders,prepared.cancels,prepared.child_csr
    _,order_positions,child_lookup = probe_lookups(call,prepared)
    old_ids = orders.order_id[cancels.cancel_old_position]
    selected = []
    config,quote = call['kwargs']['candidate_gate_config'],call['kwargs']['quote_tick_metadata']
    wall = round(config.pair_horizon_seconds*1e9)
    for choice in choices:
        new = order_positions[int(choice['replacement_order_id'])]
        positions = np.flatnonzero((old_ids == int(choice['cancel_order_id']))
            & (np.minimum(cancels.cancel_seq,orders.submit_seq[new]) == int(choice['action_seq']))
            & (np.minimum(cancels.cancel_ts_ns,orders.submit_ts_ns[new]) == int(choice['action_ts'])))
        selected.extend((int(cancel),new) for cancel in positions
            if abs(int(cancels.cancel_ts_ns[cancel])-int(orders.submit_ts_ns[new])) <= wall)
    selected = np.array(sorted(set(selected)),np.int64).reshape(-1,2).T
    if not len(selected[0]): raise ValueError('BBO source probe has no candidate source')
    if len(selected[0]) > 1_000_000: raise MemoryError('BBO source probe exceeds bounded candidate scope')
    with pair_native_execution(replace(settings,threads=1,fused_stock=False) if native else PairNativeExecution()):
        collector = BboResponseCollector(source._native_artifacts,spec.params)
        if native:
            cursor = NativeCandidateCursor(orders,cancels,csr,order_segments=os,cancel_segments=cs,
                cancel_spreads=spread,tick_projection=projection,config=config,selected_pairs=selected)
            bundle = NativeBboBundle(cursor,source.plan.signatures,(spec,),(collector,))
            plan = None
            try:
                plan = NativePairReducerPlan(cursor,source.plan.signatures,bbos=bundle,
                    state_budget=settings.maximum_state_bytes//4)
                while not cursor.finished: plan.advance(1_000_000)
                chunks = list(plan.bbo_graph_chunks(0))
                data = np.concatenate([value[0] for value in chunks],axis=1) if chunks else np.empty((9,0),np.int64)
                values = np.concatenate([value[1] for value in chunks]) if chunks else np.empty(0)
            finally:
                if plan is not None: plan.close()
                bundle.close();cursor.close()
        else:
            batch = pairing._candidate_record_batch(orders,cancels,child_lookup,
                cancel_positions=selected[0],replacement_positions=selected[1],cancel_segments=cs,order_segments=os,
                cancel_spreads=spread,wall_limit_ns=wall,event_limit=config.event_horizon,
                candidate_gate_config=config,quote_tick_metadata=quote,indices_prefiltered=True,
                encode_arrow=False,tick_projection=projection)
            view = PairCandidateBatchView.from_arrays(batch.view_arrays,metadata={})
            collector.consume(PairReducerSink(source.plan)._score_view_signature_arrays(view,spec.signature))
            graph = collector.export_graph()
            data,values = graph['data'],graph['scores']
        return {tuple(map(int,data[:3,i])):float(values[i]) for i in range(len(values))}


def bbo_boundaries(before,after,settings=None):
    """Cross-evaluate the two feasible matchings on both complete unique graphs."""
    from algobench.formal_tolerance import frame_tolerance_comparison
    left,right = before['bbo_graphs'],after['bbo_graphs']
    if len(left) != len(right): raise ValueError('BBO graph capture inventory differs')
    records,defects,comparisons = [],[],[]
    def key(row): return int(row.event_id),0 if row.side == 'B' else 1,int(row.replacement_order_id)
    for number,(a,b) in enumerate(zip(left,right,strict=True)):
        if a['data'] is None or b['data'] is None:
            if settings is None: raise ValueError('selected matching evidence requires explicit native settings')
            selected_comparison = frame_tolerance_comparison(a['matches'],b['matches'])
            comparisons.append(dict(graph=number,complete_graph_comparison_performed=False,
                scope='selected_matching_outputs',**selected_comparison))
            if selected_comparison['passed']: continue
            choices = [graph['matches'].to_dict('records') for graph in (a,b)]
            probes = [[bbo_source_probe(after,number,choice,settings,native=native)
                for choice in choices] for native in (False,True)]
            axes = [[(int(row['event_id']),0 if row['side'] == 'B' else 1,int(row['replacement_order_id']))
                for row in choice] for choice in choices]
            scores = [[np.array([probes[backend][choice].get(k,math.nan) for k in axes[choice]])
                for choice in (0,1)] for backend in (0,1)]
            consistency = [frame_tolerance_comparison(pd.DataFrame({'score':[row['edge_score'] for row in choices[i]]}),
                pd.DataFrame({'score':scores[i][i]})) for i in (0,1)]
            objectives = [[math.fsum(score-a['penalty']) for score in backend] for backend in scores]
            x,y = objectives[0];z,w = objectives[1]
            near = all(row['passed'] for row in consistency) and abs(x-y) <= 1e-12*max(abs(x),abs(y)) and abs(z-w) <= 1e-12*max(abs(z),abs(w))
            matched = [dict(zip(axis,choice,strict=True)) for axis,choice in zip(axes,choices,strict=True)]
            fields = ('action_ts','action_seq','cancel_order_id','replacement_submit_ts','replacement_submit_seq')
            pooled = np.array([abs(row['edge_score']) for choice in choices for row in choice
                if math.isfinite(row['edge_score']) and row['edge_score'] != 0])
            median = float(np.median(pooled)) if len(pooled) else 0.
            changed = []
            for k in sorted(set(matched[0]) | set(matched[1])):
                old,new = matched[0].get(k),matched[1].get(k)
                if old is not None and new is not None and all(old[field] == new[field] for field in fields): continue
                row = dict(event_id=k[0],side_code=k[1],replacement_order_id=k[2],reference=old,native=new,
                    source_cross_score_pending=False)
                if old is not None and new is not None:
                    a0,a1,b0,b1 = [probes[backend][choice].get(k,math.nan)
                        for backend,choice in ((0,0),(0,1),(1,0),(1,1))]
                    source_near = all(math.isfinite(value) for value in (a0,a1,b0,b1)) and (
                        abs(a0-a1) <= 1e-12*max(abs(a0),abs(a1),median)
                        and abs(b0-b1) <= 1e-12*max(abs(b0),abs(b1),median))
                    row.update(reference_source_scores=[a0,a1],native_source_scores=[b0,b1],
                        reference_source_margin=a0-a1,native_source_margin=b1-b0,median_nonzero=median,
                        source_boundary=source_near,probe_consistent_with_full_winner=all(c['passed'] for c in consistency))
                    near = near and source_near
                changed.append(row)
            record = dict(graph=number,complete_graph_edges=[a['complete_graph_edges'],b['complete_graph_edges']],
                complete_graph_comparison_performed=False,selected_source_probe_consistency=consistency,
                reference_objectives=objectives[0],native_objectives=objectives[1],reference_margin=x-y,
                native_margin=w-z,boundary=near,source_cross_score_pending=0,
                reference_selected=choices[0],native_selected=choices[1],changed_matches=changed)
            (records if near else defects).append(record)
            continue
        orders = [np.lexsort(data[:3][::-1]) for data in (a['data'],b['data'])]
        keys = [graph['data'][:3,order].T.copy() for graph,order in zip((a,b),orders,strict=True)]
        if not np.array_equal(keys[0],keys[1]):
            defects.append(dict(graph=number,reason='complete_graph_edge_keys_differ'));continue
        values = [graph['scores'][order] for graph,order in zip((a,b),orders,strict=True)]
        comparison = frame_tolerance_comparison(pd.DataFrame({'score':values[0]}),pd.DataFrame({'score':values[1]}))
        comparisons.append(dict(graph=number,**comparison))
        if not comparison['passed']:
            defects.append(dict(graph=number,reason='complete_graph_scores_exceed_tolerance'))
        matched = [{key(row):row for row in graph['matches'].itertuples(index=False)} for graph in (a,b)]
        if a['penalty'] != b['penalty']: raise ValueError('BBO matching penalty changed')
        dtype = np.dtype([('event','<i8'),('side','<i8'),('replacement','<i8')])
        axis = keys[0].view(dtype).reshape(-1)
        positions = []
        for chosen in matched:
            selected = np.array(list(chosen),np.int64).reshape(-1,3)
            selected = selected.view(dtype).reshape(-1)
            found = np.searchsorted(axis,selected)
            if np.any(found >= len(axis)) or not np.array_equal(axis[found],selected):
                raise ValueError('BBO cross-matching is infeasible on the complete graph')
            positions.append(found)
        objectives = [[math.fsum(float(score[i])-a['penalty'] for i in chosen)
            for chosen in positions] for score in values]
        x,y = objectives[0];z,w = objectives[1]
        near = abs(x-y) <= 1e-12*max(abs(x),abs(y)) and abs(z-w) <= 1e-12*max(abs(z),abs(w))
        objective_margins = x-y,w-z
        changed = []
        for k in sorted(set(matched[0]) | set(matched[1])):
            old,new = matched[0].get(k),matched[1].get(k)
            if old is not None and new is not None and all(getattr(old,name) == getattr(new,name)
                    for name in ('action_ts','action_seq','cancel_order_id','replacement_submit_ts','replacement_submit_seq')): continue
            source_changed = (old is not None and new is not None and any(
                getattr(old,name) != getattr(new,name) for name in ('action_ts','action_seq','cancel_order_id','replacement_submit_ts','replacement_submit_seq')))
            changed.append(dict(event_id=k[0],side_code=k[1],replacement_order_id=k[2],
                reference=None if old is None else old._asdict(),native=None if new is None else new._asdict(),
                source_cross_score_pending=source_changed))
        source_changes = [row for row in changed if row['source_cross_score_pending']]
        if source_changes and settings is not None:
            probes = [[bbo_source_probe(after,number,[row[choice] for row in source_changes],settings,native=native)
                for choice in ('reference','native')] for native in (False,True)]
            for row in source_changes:
                k = row['event_id'],row['side_code'],row['replacement_order_id']
                x,y,z,w = [probes[backend][choice].get(k,math.nan) for backend,choice in ((0,0),(0,1),(1,0),(1,1))]
                median = float(np.median(np.concatenate([np.abs(value[value != 0]) for value in values])))
                finite = all(math.isfinite(value) for value in (x,y,z,w))
                consistent = (finite and abs(x-row['reference']['edge_score']) <= 1e-12*max(abs(x),median)
                    and abs(w-row['native']['edge_score']) <= 1e-12*max(abs(w),median))
                boundary = consistent and abs(x-y) <= 1e-12*max(abs(x),abs(y),median) and abs(z-w) <= 1e-12*max(abs(z),abs(w),median)
                row.update(reference_source_scores=[x,y],native_source_scores=[z,w],reference_source_margin=x-y,
                    native_source_margin=w-z,source_boundary=boundary,probe_consistent_with_full_winner=consistent,
                    source_cross_score_pending=False)
                if not boundary: defects.append(dict(graph=number,reason='source_margin_exceeds_tolerance',**row))
        if changed:
            record = dict(graph=number,reference_objectives=objectives[0],native_objectives=objectives[1],
                reference_margin=objective_margins[0],native_margin=objective_margins[1],boundary=near,changed_matches=changed,
                source_cross_score_pending=sum(row['source_cross_score_pending'] for row in changed))
            (records if near and comparison['passed'] else defects).append(record)
    return dict(schema_version='pair-bbo-boundary-cross-objective-v1',graphs=comparisons,
        diagnostic_capture=[{key:graph[key] for key in graph if key.startswith('diagnostic_copy_')} for graph in (*left,*right)],
        boundary_flips=records,defects=defects,review_required=bool(records),
        source_cross_score_pending=sum(row.get('source_cross_score_pending',0) for row in records),
        all_objective_margins_near_ties=not defects)
