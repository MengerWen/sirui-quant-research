"""在真实单股的有界撤单前缀上逐值核对候选与全部打分分量。"""
import argparse
from dataclasses import fields, replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import _bootstrap
import numpy as np
import pandas as pd
from benchmark_pair_native_stock import run_szse, measured, json_value
from benchmark_pair_native_boundaries import prepared_axes, probe_lookups
from algobench.formal_pair_native import PairNativeExecution, pair_native_execution, score_many, current_native_library
from algobench.formal_pair_native_stock import NativeCandidateCursor, VALUE_NAMES, COUNT_NAMES
from algobench.formal_pair_reducers import PairReducerSink
from algobench.formal_pairing import PairCandidateBatchView, _candidate_record_batch
from algobench.formal_tolerance import frame_tolerance_comparison
from snapshot.resource_ledger import ResourceLedger

ROOT = Path(__file__).resolve().parents[1]


def compare_candidates(call, settings):
    from algobench.formal_parallel_production_pairs import candidate_pair_workload
    sys.path.insert(0,str(ROOT/'因子/algobench/tests'))
    from test_formal_pair_native import reference_stock_candidates
    prepared,os,cs,spread,projection = prepared_axes(call)
    config,quote = call['kwargs']['candidate_gate_config'],call['kwargs']['quote_tick_metadata']
    workload = candidate_pair_workload(prepared,call['kwargs']['max_wall_seconds'])
    stop = min(32,int(np.searchsorted(np.cumsum(workload),1_000_000,side='right')))
    if stop < 1: raise ValueError('one cancellation exceeds the bounded real candidate comparison')
    cancels = replace(prepared.cancels,**{field.name:getattr(prepared.cancels,field.name)[:stop]
        for field in fields(prepared.cancels)})
    spread,cs = spread[:stop],cs[:stop]
    projection = dict(projection,cancel_spreads=projection['cancel_spreads'][:stop])
    orders,csr = prepared.orders,prepared.child_csr
    fixture = orders,cancels,csr,quote,spread,projection
    with pair_native_execution(PairNativeExecution()):
        expected,reference_time = measured(lambda:reference_stock_candidates(fixture,config,os,cs,True,1_000_000))
    def native():
        cursor = NativeCandidateCursor(orders,cancels,csr,order_segments=os,cancel_segments=cs,
            cancel_spreads=spread,tick_projection=projection,config=config,full_enumeration_audit=True)
        chunks,counts = [],np.zeros(len(COUNT_NAMES),np.int64)
        try:
            while not cursor.finished:
                chunk = cursor.next(1_000_000);chunks.append(chunk);counts += chunk.counts
        finally:
            cursor.close()
        return (np.vstack([np.concatenate([c.cancel_positions for c in chunks]),
            np.concatenate([c.replacement_positions for c in chunks])]),
            np.concatenate([c.values for c in chunks],axis=1),counts,
            np.concatenate([c.modes for c in chunks]),np.concatenate([c.gate_flags for c in chunks]))
    with pair_native_execution(settings):
        actual,native_time = measured(native)
    counts = frame_tolerance_comparison(pd.DataFrame([dict(zip(COUNT_NAMES[:14],expected[2][:14]))]),
        pd.DataFrame([dict(zip(COUNT_NAMES[:14],actual[2][:14]))]))
    comparisons = [dict(name='scientific_counts',**counts)]
    candidates = [pd.DataFrame(dict(zip(VALUE_NAMES,value[1]))) for value in (expected,actual)]
    for frame,value in zip(candidates,(expected,actual),strict=True):
        frame['cancel_position'],frame['replacement_position'] = value[0]
    comparisons.append(dict(name='candidate_values',**frame_tolerance_comparison(*candidates,
        discrete_columns=('abs_delta_event_count',))))
    if not all(row['passed'] for row in comparisons):
        return dict(cancel_prefix=stop,raw_window_upper_bound=int(workload[:stop].sum()),
            comparisons=comparisons,reference_candidates=reference_time,native_candidates=native_time)
    source = next(s for s in call['kwargs']['sinks'] if isinstance(s,PairReducerSink))
    _,_,child_lookup = probe_lookups(call,prepared)
    with pair_native_execution(PairNativeExecution()):
        batch = _candidate_record_batch(orders,cancels,child_lookup,cancel_positions=expected[0][0],
            replacement_positions=expected[0][1],cancel_segments=cs,order_segments=os,cancel_spreads=spread,
            wall_limit_ns=round(config.pair_horizon_seconds*1e9),event_limit=config.event_horizon,
            candidate_gate_config=config,quote_tick_metadata=quote,indices_prefiltered=True,
            encode_arrow=False,tick_projection=projection)
        view = PairCandidateBatchView.from_arrays(batch.view_arrays,metadata={})
    native_columns = dict(zip(VALUE_NAMES,actual[1]))
    native_columns.update(sequence_mode=np.where(actual[3]&1,'cancel_first','replace_first').astype(object),
        price_gate_lane=np.where(actual[4]&(1<<6),'limit_tick','special_or_marketable').astype(object))
    comparisons.append(dict(name='candidate_lanes',**frame_tolerance_comparison(
        pd.DataFrame({name:np.asarray(view.array(name),dtype=object) for name in ('sequence_mode','price_gate_lane')}),
        pd.DataFrame({name:native_columns[name] for name in ('sequence_mode','price_gate_lane')}))))
    cache = {}
    def reference_scores():
        return {signature:source._score_view_signature_arrays(view,signature,component_cache=cache)
            for signature in source.plan.signatures}
    with pair_native_execution(PairNativeExecution()):
        before,before_time = measured(reference_scores)
    with pair_native_execution(settings):
        after,after_time = measured(lambda:score_many(native_columns,source.plan.signatures))
    for signature in source.plan.signatures:
        sequence = signature.sequence.removeprefix('seq_')
        selected = slice(None) if sequence=='both' else native_columns['sequence_mode']==sequence
        names = ('time_similarity','quantity_similarity','price_similarity','edge_score')
        comparisons.append(dict(name='score/'+repr(signature),**frame_tolerance_comparison(
            pd.DataFrame({name:before[signature].array(name) for name in names}),
            pd.DataFrame({name:after[signature][name][selected] for name in names}))))
    return dict(cancel_prefix=stop,raw_window_upper_bound=int(workload[:stop].sum()),accepted_candidates=expected[0].shape[1],
        signatures=len(source.plan.signatures),reference_candidates=reference_time,native_candidates=native_time,
        reference_scores=before_time,native_scores=after_time,comparisons=comparisons)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime','build-manifest','output','hot'): parser.add_argument('--'+name,type=Path,required=True)
    for name in ('date','code','expected-revision'): parser.add_argument('--'+name,required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if revision != args.expected_revision: raise ValueError('real candidate comparison revision differs')
    from algobench.formal_factor_resources import observe_scope_resources
    resources = observe_scope_resources()
    if resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('real candidate comparison requires the sixteen-core, 100 GiB guard')
    if args.output.exists() or args.hot.exists(): raise FileExistsError('candidate comparison output must be new')
    args.hot.mkdir(parents=True)
    ledger = ResourceLedger(str(args.hot/'compute-ledger'),16,80*1024**3)
    settings = PairNativeExecution(True,str(args.build_manifest),ledger=ledger,maximum_workspace_bytes=512*1024**2)
    stock = SimpleNamespace(date=args.date,code=args.code,runtime=args.runtime,parameter_sources=None,
        hot=args.hot,reference_only=False,bounded_python=True,profile_pair=False,counterfactual=False)
    payload = dict(schema_version='pair-native-real-candidate-values-v1',revision=revision,date=args.date,code=args.code,
        raw_data_persisted=False,complete_day_receipt=False,passed=False,resources=resources,
        runtime_sha256=hashlib.sha256(args.runtime.read_bytes()).hexdigest())
    try:
        with ledger.acquire(1,28*1024**3,label='pair-native-real-candidates'):
            payload.update(run_szse(stock,settings,ledger,context_consumer=lambda call:compare_candidates(call,settings)))
        payload['passed'] = all(row['passed'] for row in payload['diagnostic']['comparisons'])
        with pair_native_execution(settings): payload['build_identity'] = current_native_library().identity
        payload['ledger'] = ledger.snapshot()
        if not payload['passed']: raise ValueError('bounded candidate values or scores differ')
    except BaseException as error:
        payload['error'] = str(error)
        raise
    finally:
        args.output.write_text(json.dumps(payload,ensure_ascii=False,indent=2,default=json_value)+'\n',encoding='utf-8')
        print(json.dumps({key:payload.get(key) for key in ('date','code','passed','error')}),flush=True)


if __name__ == '__main__': main()
