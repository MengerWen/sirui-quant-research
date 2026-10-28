"""Compare the complete SZSE 344-column stock through the delivered pair harness."""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import subprocess
from unittest.mock import patch

import _bootstrap
import numpy as np
import pandas as pd

import benchmark_pair_native_stock as pair_benchmark
from algobench.formal_factor_native_execution import native_factor_settings, native_factor_identity
from algobench.formal_factor_performance_contract import business_code_identity
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_model328_sources import resource_settings
from algobench.formal_exactness import frame_input_identities, table_exactness_identities, identities_sha256
from algobench.formal_derived_fragments import read_derived_fragment, write_raw_bank_audit_fragments
from algobench.formal_tolerance import DecisionBoundary, frame_tolerance_comparison
from snapshot.resource_ledger import ResourceLedger

ROOT = Path(__file__).resolve().parents[1]


def assemble_row(old, auxiliary, manifest):
    if len(old) != 1:
        raise ValueError('native integration requires one complete stock row')
    values = dict(date=old.iloc[0]['date'], code=old.iloc[0]['code'])
    for entry in manifest['features']:
        source, column = entry['source'], entry['original_column']
        values[entry['model_column']] = old.iloc[0][column] if source == 'old' else auxiliary[source][column]
    return pd.DataFrame([values], columns=['date','code',*[row['model_column'] for row in manifest['features']]])


def compare_details(left, right):
    result = []
    a = {row['kind']:row for row in left['derived_fragments']}
    b = {row['kind']:row for row in right['derived_fragments']}
    if a.keys() != b.keys():
        raise ValueError('native derived fragment inventory differs')
    for kind in a:
        x,y = read_derived_fragment(a[kind]['path']).to_pandas(),read_derived_fragment(b[kind]['path']).to_pandas()
        if kind == 'order_audit_summary':
            for table,fragment in ((x,a[kind]),(y,b[kind])):
                summary = json.loads(table.iloc[0]['verification_json'])
                if summary != fragment['metadata']['memory_verification'] or not summary['passed']:
                    raise ValueError('native order audit summary readback differs')
                for name, receipt in summary['tables'].items():
                    detail = (a if fragment is a[kind] else b)[name]
                    if (detail['row_count'] != receipt['row_count']
                            or detail['logical_fingerprint'] != receipt['logical_fingerprint']):
                        raise ValueError('native sample details differ from in-memory verification')
                    actual = read_derived_fragment(detail['path'])
                    _,identities = table_exactness_identities(actual,{'persisted':tuple(actual.column_names)},
                        arrow_int64_lists=name == 'response_template_winners',arrow_strings=True)
                    if (actual.num_rows != receipt['row_count']
                            or identities_sha256(identities['persisted']) != receipt['logical_fingerprint']):
                        raise ValueError('persisted native audit values differ from the complete memory summary')
            result.append(dict(name=kind, left=json.loads(x.iloc[0]['verification_json']),
                right=json.loads(y.iloc[0]['verification_json']), sample_readback_passed=True))
            continue
        discrete = [name for name in x if name.endswith(('_count','_id')) or name in
            ('rank','candidate_index','selected_index','cancel_index','order_index')]
        result.append(dict(name=kind, **frame_tolerance_comparison(x,y,discrete_columns=discrete)))
    return result


def counterfactual_audit_comparison(kind, left, right):
    boundaries = []
    if kind == 'raw_consensus_orders' and left.shape == right.shape:
        values = np.concatenate([left.maximum.to_numpy(),right.maximum.to_numpy()])
        finite = np.abs(values[np.isfinite(values) & (values != 0)])
        median = float(np.median(finite)) if len(finite) else 0.
        changed = np.flatnonzero(left.tied_member_bits.to_numpy() != right.tied_member_bits.to_numpy())
        for index in changed:
            a,b = left.iloc[index],right.iloc[index]
            if not np.isfinite([a.maximum,a.runner_up,b.maximum,b.runner_up]).all():
                continue
            boundaries.append(DecisionBoundary('tied_member_bits',int(index),'tie',
                float(a.maximum),float(a.runner_up),float(b.maximum),float(b.runner_up),median,
                left_key=dict(order_id=int(a.order_id),mechanism_group=int(a.mechanism_group),mask=int(a.tied_member_bits)),
                right_key=dict(order_id=int(b.order_id),mechanism_group=int(b.mechanism_group),mask=int(b.tied_member_bits))))
    discrete = [name for name in left if name.endswith(('_count','_id'))]
    return dict(name=kind, **frame_tolerance_comparison(left,right,discrete_columns=discrete,boundaries=boundaries))


def compare_counterfactual_details(reference, tables, *, root, date, code):
    fragments = write_raw_bank_audit_fragments(root,run_id='counterfactual',date=date,code=code,
        tables=tables,metadata=dict(role='counterfactual_pair_choices'))
    (root/'fragment-inventory.json').write_text(json.dumps([fragment.as_payload() for fragment in fragments],
        ensure_ascii=False,default=pair_benchmark.json_value)+'\n',encoding='utf-8')
    current = {fragment.kind:fragment for fragment in fragments}
    comparisons = []
    for fragment in reference:
        kind = fragment['kind']
        if kind != 'order_audit_summary':
            comparisons.append(counterfactual_audit_comparison(kind,
                read_derived_fragment(fragment['path']).to_pandas(),
                read_derived_fragment(current[kind].path).to_pandas()))
    return comparisons


def run(args, settings, ledger):
    from algobench.formal_cancel_source import CancellationConsumer
    from algobench.formal_depth_source import DepthConsumer
    import algobench.formal_panel as public_panel
    original_consumer = public_panel.FormalPanelConsumer
    manifest = json.loads((ROOT/'因子/algobench/configs/open5m_corrected_344_scope_v3.json').read_bytes())
    saved = {}
    counterfactual_details = []
    class CompleteStock:
        def __init__(self, consumer):
            self.consumer = replace(consumer, stock_scoring_mode='matrix', share_depth_replay=True,
                order_audit_storage='both')
            self.mode = 'native' if self.consumer.pair_native_resources.enabled else 'python'
        def prepare_profile(self, item):
            return self.consumer.prepare_profile(item)
        def __call__(self, item):
            if item.input_rows > args.maximum_input_rows:
                raise ValueError('bounded native integration input row budget exceeded')
            cancel = CancellationConsumer(replay_options=self.consumer.replay_options)(item).payload
            result = self.consumer(item)
            depth = DepthConsumer(replay_options=self.consumer.replay_options)(item).payload
            auxiliary = {**{'cancel_'+side:row[0] for side,row in cancel['results'].items()}, 'depth':depth[0]}
            saved[self.mode] = dict(primary=result.payload, auxiliary=auxiliary,
                auxiliary_audits={**{'cancel_'+side:row[1] for side,row in cancel['results'].items()},'depth':depth[1]},
                input_multisets={table:frame_input_identities(getattr(item,table))['multiset']
                    for table in ('order','trade','cancel')})
            return replace(result, payload={**result.payload,'row':assemble_row(result.payload['row'],auxiliary,manifest)})
    counterfactual = pair_benchmark.counterfactual_pair_choices
    def complete_counterfactual(*a,**kw):
        from algobench.formal_engine import _StockDayExecution
        assemble = _StockDayExecution._assemble_result
        captured = []
        def capture(execution):
            result = assemble(execution)
            captured.append(result.audit_tables)
            return result
        with patch.object(_StockDayExecution,'_assemble_result',capture):
            row,timing = counterfactual(*a,**kw)
        if len(captured) != 1:
            raise ValueError('counterfactual audit ownership differs')
        complete = assemble_row(row,saved['python']['auxiliary'],manifest)
        complete.to_parquet(args.hot/'counterfactual-formal-row.parquet',index=False)
        counterfactual_details.extend(compare_counterfactual_details(saved['python']['primary']['derived_fragments'],
            captured[0],root=args.hot/'counterfactual-derived',date=args.date,code=args.code))
        return complete,timing
    def consumer(**kwargs):
        return CompleteStock(original_consumer(**kwargs))
    with patch.object(public_panel,'FormalPanelConsumer',consumer), patch.object(
            pair_benchmark,'counterfactual_pair_choices',complete_counterfactual):
        result = pair_benchmark.run_szse(args,settings,ledger)
    if saved['python']['input_multisets'] != saved['native']['input_multisets']:
        raise ValueError('native integration input multisets differ')
    auxiliary = []
    for name in ('auxiliary','auxiliary_audits'):
        a,b = saved['python'][name],saved['native'][name]
        for source in a:
            x,y = pd.DataFrame([a[source]]),pd.DataFrame([b[source]])
            pd.testing.assert_frame_equal(x,y,check_exact=True)
            auxiliary.append(dict(name=name+'/'+source,passed=True,rows=len(x),columns=len(x.columns)))
    result.update(full_344_columns=True, input_multisets=saved['python']['input_multisets'],
        auxiliary_comparisons=auxiliary,counterfactual_derived_comparisons=counterfactual_details)
    checkpoint = dict(result=result, fragments={mode:value['primary']['derived_fragments'] for mode,value in saved.items()})
    (args.hot/'integration-comparison-checkpoint.json').write_text(json.dumps(
        checkpoint,ensure_ascii=False,default=pair_benchmark.json_value)+'\n',encoding='utf-8')
    result['derived_comparisons'] = compare_details(saved['python']['primary'],saved['native']['primary'])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime','resource-config','output','hot'):
        parser.add_argument('--'+name,type=Path,required=True)
    for name in ('expected-revision','date','code'):
        parser.add_argument('--'+name,required=True)
    parser.add_argument('--maximum-input-rows',type=int,default=200_000)
    parser.add_argument('--native-threads',type=int,choices=range(1,17))
    parser.add_argument('--parameter-sources',type=Path)
    args = parser.parse_args()
    if (args.date,args.code) == ('2024-12-30','001391'):
        raise ValueError('use the retained extreme-tail evidence and bounded engine check')
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if revision != args.expected_revision or subprocess.check_output(
            ['git','status','--porcelain=v1','--untracked-files=all'],cwd=ROOT,text=True).strip():
        raise ValueError('native integration requires the clean published revision')
    scope = observe_scope_resources()
    if scope['cpu_cores'] != 16 or scope['memory_max_bytes'] != 100*1024**3:
        raise ValueError('native integration requires the sixteen-core, 100G guard')
    if args.hot.exists() or args.output.exists():
        raise FileExistsError('native integration output roots must be new')
    resources = json.loads(args.resource_config.read_bytes())
    if args.native_threads is not None:
        resources['native_pair_engine']['threads'] = args.native_threads
    resource_settings(resources)
    args.hot.mkdir(parents=True)
    ledger = ResourceLedger(str(args.hot/'compute-ledger'),16,resources['scheduler']['streaming_memory_budget_bytes'])
    settings,parent = native_factor_settings(resources,ledger=ledger)
    if not settings.enabled:
        raise ValueError('native integration requires an enabled candidate configuration')
    args.reference_only=args.bounded_python=args.profile_pair=False
    args.counterfactual=True
    args.build_manifest=Path(settings.build_manifest)
    payload = dict(schema_version='szse-native-integration-stock-v1',revision=revision,date=args.date,code=args.code,
        raw_data_persisted=False,complete_day_receipt=False,passed=False,resources=scope,
        business_code=business_code_identity(ROOT,resources),native_pair_engine=native_factor_identity(resources))
    try:
        lease=ledger.acquire(1,parent+args.maximum_input_rows*resources['scheduler']['streaming_memory_bytes_per_input_row'],
            label='native integration parent and bounded input')
        if lease is None:
            raise MemoryError('native integration parent memory was not admitted')
        with lease:
            payload.update(run(args,settings,ledger))
        comparisons = payload['comparisons'] + [row for row in payload['derived_comparisons'] if 'passed' in row]
        payload['passed'] = all(row['passed'] for row in comparisons)
        payload['status'] = 'accepted' if payload['passed'] else 'unaccepted'
    except BaseException as error:
        payload.update(status='failed',error=dict(type=type(error).__name__,message=str(error)))
        raise
    finally:
        payload['ledger']=ledger.snapshot()
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(payload,ensure_ascii=False,indent=2,default=pair_benchmark.json_value)+'\n',encoding='utf-8')
        print(json.dumps({key:payload.get(key) for key in ('status','passed','error','date','code')}),flush=True)
    if not payload['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
