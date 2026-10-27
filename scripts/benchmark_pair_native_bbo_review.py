"""复用已保存的匹配选择，在原单股输入上补核来源边界；不重跑完整配对。"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import _bootstrap
from benchmark_pair_native_stock import run_szse, bounded_pair_comparison, json_value
from benchmark_pair_native_boundaries import bbo_boundaries
from algobench.formal_pair_native import PairNativeExecution, pair_native_execution, current_native_library
from snapshot.resource_ledger import ResourceLedger

ROOT = Path(__file__).resolve().parents[1]


def unclassified_bounded_comparisons(diagnostic):
    boundaries = diagnostic.get('boundaries') or {}
    response = {}
    for row in boundaries.get('response',{}).get('boundary_flips',[]):
        response.setdefault(row['output_identity'],set()).add(row['row'])
    matching = {row['graph'] for row in boundaries.get('bbo',{}).get('boundary_flips',[])}
    comparisons = diagnostic.get('comparisons',[])
    bbo = {row['name']:index for index,row in enumerate(
        value for value in comparisons if '/bbo_matches/' in value['name'])}
    unresolved = []
    for row in comparisons:
        if row['passed']: continue
        name = row['name']
        changes = row.get('discrete_differences',[])+row.get('float_differences',[])
        covered = name in bbo and bbo[name] in matching and not row.get('schema_differences')
        if '/transformed_local_best/' in name and not row.get('schema_differences'):
            allowed = response.get(name.split('/transformed_local_best/',1)[1],set())
            covered = bool(changes) and all(value['row'] in allowed for value in changes)
        if '/bbo_counts/' in name and not row.get('schema_differences'):
            group = bbo.get(name.replace('/bbo_counts/','/bbo_matches/'))
            covered = group in matching and bool(changes) and all(value['column']=='matched_edges' for value in changes)
        if not covered: unresolved.append(name)
    return unresolved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime','reference','build-manifest','output','hot'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--parameter-sources',type=Path)
    parser.add_argument('--bounded',action='store_true')
    parser.add_argument('--expected-revision',required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if revision != args.expected_revision: raise ValueError('boundary review revision differs')
    raw = args.reference.read_bytes()
    if args.reference.suffix == '.gz': raw = gzip.decompress(raw)
    if len(raw) > 256*1024**2: raise ValueError('boundary review evidence exceeds 256 MiB')
    reference = json.loads(raw)
    if reference['runtime_sha256'] != hashlib.sha256(args.runtime.read_bytes()).hexdigest():
        raise ValueError('boundary reference runtime identity differs')
    if args.output.exists() or args.hot.exists(): raise FileExistsError('review output must be new')
    args.hot.mkdir(parents=True)
    from algobench.formal_factor_resources import observe_scope_resources
    resources = observe_scope_resources()
    if resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100*1024**3:
        raise ValueError('boundary review requires sixteen cores and the 100 GiB guard')
    ledger = ResourceLedger(str(args.hot/'compute-ledger'),16,80*1024**3)
    settings = PairNativeExecution(True,str(args.build_manifest),ledger=ledger,fused_stock=True,
        maximum_workspace_bytes=8*1024**3,maximum_state_bytes=32*1024**3)
    stock = SimpleNamespace(runtime=args.runtime,parameter_sources=args.parameter_sources,hot=args.hot,
        date=reference['date'],code=reference['code'],reference_only=False,bounded_python=True,
        profile_pair=False,counterfactual=False)
    def review(call):
        if args.bounded:
            return bounded_pair_comparison(call,settings)
        import pandas as pd
        from algobench.formal_pair_reducers import PairReducerSink
        sink = next(value for value in call['kwargs']['sinks'] if isinstance(value,PairReducerSink))
        groups = {row['graph']:row for row in reference['boundaries']['bbo']['boundary_flips']}
        graphs = [[],[]]
        for number,spec in enumerate(sink.plan.bbo_specs):
            group = groups.get(number)
            if group is not None and group.get('complete_graph_comparison_performed') is not False:
                raise ValueError('source review requires retained selected matching records')
            for side,name in enumerate(('reference_selected','native_selected')):
                chosen = [] if group is None else group[name]
                graphs[side].append(dict(data=None,scores=None,matches=pd.DataFrame(chosen),
                    penalty=spec.params.lambda42,complete_graph_edges=0 if group is None else group['complete_graph_edges'][side]))
        return bbo_boundaries(dict(call,bbo_graphs=graphs[0]),dict(call,bbo_graphs=graphs[1]),settings)
    payload = dict(schema_version='pair-native-selected-source-review-v1',revision=revision,
        date=stock.date,code=stock.code,reference=str(args.reference),reference_sha256=hashlib.sha256(raw).hexdigest(),
        raw_data_persisted=False,complete_day_receipt=False,resources=resources,passed=False,
        bounded_comparison=args.bounded,
        runtime_sha256=reference['runtime_sha256'])
    try:
        expected = reference.get('input_identity')
        if expected is None and not args.bounded:
            raise ValueError('saved selected matching review requires the original input table identity')
        with pair_native_execution(settings):
            payload['build_identity'] = current_native_library().identity
        if reference.get('build_identity',payload['build_identity'])['source_sha256'] != payload['build_identity']['source_sha256']:
            raise ValueError('review source engine differs from the completed run')
        with ledger.acquire(1,48*1024**3,label='pair-native-boundary-review'):
            result = run_szse(stock,settings,ledger,context_consumer=review,expected_inputs=expected)
        payload.update(result)
        diagnostic = result['diagnostic']
        boundaries = diagnostic.get('boundaries') if args.bounded else dict(bbo=diagnostic)
        payload['boundaries'] = boundaries
        payload['unclassified_comparisons'] = unclassified_bounded_comparisons(diagnostic) if args.bounded else []
        payload['diagnostic_complete'] = not payload['unclassified_comparisons'] and all(
            not value.get('defects') for value in (boundaries or {}).values())
        payload['passed'] = payload['diagnostic_complete'] and not any(value.get('review_required') for value in (boundaries or {}).values())
        payload['ledger'] = ledger.snapshot()
        if not payload['diagnostic_complete']: raise ValueError('selected source boundary has an unresolved defect')
    except BaseException as error:
        payload['error'] = str(error)
        raise
    finally:
        args.output.write_text(json.dumps(payload,ensure_ascii=False,indent=2,default=json_value)+'\n',encoding='utf-8')
        print(json.dumps({key:payload.get(key) for key in ('date','code','diagnostic_complete','passed','error')}),flush=True)


if __name__ == '__main__': main()
