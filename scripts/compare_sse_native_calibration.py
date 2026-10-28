"""Compare bounded SSE calibration outputs under the structural rewrite contract."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile

import _bootstrap
import numpy as np
import pandas as pd

from algobench.artifact_io import ObjectPublication
from algobench.formal_calibration_quantiles import merge_equal_stock_days
from algobench.formal_sse_calibration_records import read_day_receipt
from algobench.formal_tolerance import frame_tolerance_comparison,stock_support_tolerance_comparison
from benchmark_sse_h2_h3_speed import OUTPUT,HOT,persist,same_bits
from run_sse_public340_calibration import check_signed,signed,canonical


def tree_comparison(left,right,*,strict_floats=False):
    """Use the shared column comparator for numeric leaves and exact typed structure."""
    numeric=[{},{}]; differences=[]; difference_count=0
    def difference(path,reason,a,b):
        nonlocal difference_count
        difference_count+=1
        if len(differences)<100:
            differences.append(dict(path=path,reason=reason,left=a,right=b))
    def visit(a,b,path='root',column='root'):
        if type(a) is not type(b):
            difference(path,'type',type(a).__name__,type(b).__name__);return
        if type(a) is float and not strict_floats and not column.rsplit('.',1)[-1].endswith(('_count','_counts')):
            numeric[0].setdefault(column,[]).append(a)
            numeric[1].setdefault(column,[]).append(b);return
        if isinstance(a,dict):
            for key in sorted(set(a)|set(b)):
                if key not in a or key not in b:
                    difference(path+'.'+key,'key_presence',key in a,key in b)
                else:visit(a[key],b[key],path+'.'+key,column+'.'+key)
        elif isinstance(a,(tuple,list)):
            if len(a)!=len(b):difference(path,'length',len(a),len(b))
            for i,(x,y) in enumerate(zip(a,b)):visit(x,y,path+'['+str(i)+']',column+'[]')
        elif not same_bits(a,b):difference(path,'discrete_value',a,b)
    visit(left,right)
    if difference_count:
        return dict(passed=False,status='defect',reason='typed_structure_or_discrete_value',
            difference_count=difference_count,diagnostics_complete=difference_count==len(differences),
            differences=differences)
    reports={name:frame_tolerance_comparison(pd.DataFrame({name:a}),pd.DataFrame({name:numeric[1][name]}))
        for name,a in numeric[0].items()}
    return dict(passed=all(row['passed'] for row in reports.values()),columns=reports)


def maximum_relative_error(value):
    if isinstance(value,dict):
        return max([float(value.get('max_relative_error',0.)),
            *(maximum_relative_error(child) for child in value.values())])
    if isinstance(value,list):return max((maximum_relative_error(child) for child in value),default=0.)
    return 0.


def run_comparison(baseline,candidate,*,f40_proof=None):
    from build_open5m_selected_date_calibration_result import _selected_runs
    from algobench.formal_f40_stages import local_f40_sources
    import pyarrow as pa
    import pyarrow.ipc as ipc
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    roots=[OUTPUT/baseline,OUTPUT/candidate]
    complete=[check_signed(pub.read_json(root/'COMPLETE.json')) for root in roots]
    if complete[0]['dates']!=complete[1]['dates']:
        raise ValueError('comparison calendars differ')
    if f40_proof is not None:
        f40_proof=check_signed(json.loads(Path(f40_proof).read_text()))
        if (not f40_proof['passed'] or f40_proof['baseline']!=baseline or f40_proof['candidate']!=candidate
                or f40_proof['complete_sha256']!=[row['content_sha256'] for row in complete]):
            raise ValueError('F40 selected-edge proof does not certify these signed outputs')
    totals=dict(checks=0,bitwise_checks=0,tolerance_checks=0,stock_supports=0,derived_day_supports=0)
    failures=[]
    maximum=0.
    def check(label,a,b,comparison=tree_comparison):
        nonlocal maximum
        totals['checks']+=1
        if same_bits(a,b):
            totals['bitwise_checks']+=1
            return
        result=comparison(a,b)
        totals['tolerance_checks']+=1
        maximum=max(maximum,maximum_relative_error(result))
        if not result['passed']:failures.append(dict(label=label,result=result))
    def exact(label,a,b):
        totals['checks']+=1
        if same_bits(a,b):totals['bitwise_checks']+=1
        else:failures.append(dict(label=label,reason='discrete_or_unaffected_path',
            result=tree_comparison(a,b,strict_floats=True)))
    fields=('code','status','reason','rows','input_identity','phase_present','events','orders','kernel',
        'censoring','special_positive_gap_edges')
    for phase in ('kernel','structural'):
        for day in complete[0]['dates']:
            label=phase+'/'+day
            receipts=[check_signed(read_day_receipt(pub,root,phase,day)) for root in roots]
            for field in ('expected_stock_days','passed_stock_days','status_counts','input_content_sha256',
                    'censoring','special_positive_gap_edges'):
                exact(label+'/'+field,receipts[0][field],receipts[1][field])
            stocks=[pub.read_json(row['artifacts']['stocks']['path']) for row in receipts]
            check(label+'/stock_science',[[{key:row[key] for key in fields if key in row} for row in records]
                for records in stocks][0],[[{key:row[key] for key in fields if key in row} for row in records]
                for records in stocks][1])
            with tempfile.TemporaryDirectory(prefix='sse-native-compare-',dir=HOT) as temporary:
                files=[]
                for number,row in enumerate(receipts):
                    ref=row['artifacts']['supports'];local=Path(temporary)/str(number)
                    pub.stage_verified(ref['path'],local,expected_sha256=ref['sha256'],maximum_bytes=4*1024**3)
                    files.append(local)
                with pa.memory_map(str(files[0]),'r') as source:
                    names=sorted({row['name'] for row in json.loads(ipc.open_file(source).schema.metadata[b'support_descriptors'])})
                arrays=[{(name,kind,key):run for name,kind,key,run in _selected_runs(path,names,
                    kinds=('support','stock','grouped'))[1]} for path in files]
                exact(label+'/support_keys',sorted(arrays[0]),sorted(arrays[1]))
                for key in sorted(set(arrays[0])&set(arrays[1])):
                    a,b=[mapping[key] for mapping in arrays]
                    exact(label+'/'+str(key)+'/eligible',a.eligible_observations,b.eligible_observations)
                    bits=(a.values.dtype==b.values.dtype and a.weights.dtype==b.weights.dtype
                        and a.values.shape==b.values.shape and a.values.tobytes()==b.values.tobytes()
                        and a.weights.tobytes()==b.weights.tobytes())
                    totals['checks']+=1
                    if bits:
                        totals['bitwise_checks']+=1
                        continue
                    name,kind,group=key
                    if kind=='stock':
                        result=stock_support_tolerance_comparison(a,b)
                        totals['stock_supports']+=1
                    elif kind=='support':
                        proofs=[]
                        for mapping,run in zip(arrays,(a,b)):
                            sources=[value for (n,k,g),value in sorted(mapping.items()) if n==name and k=='stock']
                            rebuilt=merge_equal_stock_days(sources)
                            proofs.append(bool(rebuilt.eligible_observations==run.eligible_observations
                                and rebuilt.values.tobytes()==run.values.tobytes()
                                and rebuilt.weights.tobytes()==run.weights.tobytes()))
                        result=dict(passed=all(proofs),within_version_exact_reduction=proofs,
                            contract='exact_same_reducer_from_individually_compared_stock_distributions')
                        totals['derived_day_supports']+=1
                    else:
                        result=frame_tolerance_comparison(pd.DataFrame(dict(values=a.values,weights=a.weights)),
                            pd.DataFrame(dict(values=b.values,weights=b.weights)))
                    totals['tolerance_checks']+=1
                    maximum=max(maximum,maximum_relative_error(result))
                    if not result['passed']:failures.append(dict(label=label+'/'+str(key),result=result))
            if phase=='structural':
                sources=[pub.read_json(row['artifacts']['f40_sources']['path']) for row in receipts]
                if sources[0]['archive']['sha256']==sources[1]['archive']['sha256']:
                    for row in receipts:
                        ref=row['artifacts']['f40_archive']
                        exact(label+'/f40_archive_readback',pub.readback_sha256(ref['path']),ref['sha256'])
                else:
                    with ExitStack() as stack:
                        folders=[stack.enter_context(local_f40_sources(root/'daily_supports'/('date='+day)/'f40_sources.json',source))
                            for root,source in zip(roots,sources)]
                        exact(label+'/fact_files',sorted(row['file'] for row in sources[0]['sources']),
                            sorted(row['file'] for row in sources[1]['sources']))
                        for entry in sources[0]['sources']:
                            result=frame_tolerance_comparison(*[pd.read_parquet(folder/entry['file']) for folder in folders])
                            totals['checks']+=1
                            maximum=max(maximum,maximum_relative_error(result))
                            if not result['passed']:failures.append(dict(label=label+'/facts/'+entry['file'],result=result))
    runtimes=[pub.read_json(root/'runtime_parameters.json') for root in roots]
    exact('resolve_acceptance',complete[0]['acceptance'],complete[1]['acceptance'])
    for field in ('schema_version','scope_sha256','timing_only','execution_policy','parameters'):
        check('runtime/'+field,runtimes[0][field],runtimes[1][field])
    quality_proofs=[]
    from build_open5m_selected_date_calibration_result import _global_support,_support_quality
    for index,(root,runtime) in enumerate(zip(roots,runtimes)):
        rows=[dict(date=day,pack_path=read_day_receipt(pub,root,'structural',day)['artifacts']['supports']['path'])
            for day in complete[index]['dates']]
        for group,name in (('f31_bottleneck_threshold','f31.bottleneck_quality'),('lambda42','lambda42.best_R')):
            run,coverage=_global_support(rows,name)
            quality=_support_quality(run,coverage)
            expected=runtime['structural_calibration']['parameter_groups'][group]['sample_quality'][name]
            exact('quality_rebuild/'+str(index)+'/'+name,quality,expected)
            quality_proofs.append(dict(run=index,support=name,quality=quality))
    def science(value):
        if isinstance(value,dict):
            return {key:science(child) for key,child in value.items() if key not in
                ('stage_evidence','wall_seconds','phase_wall_seconds','daily_receipt_hashes')
                and not ('merged_support_sha256' in value and key in ('merged_support_sha256','support_count'))}
        if isinstance(value,list):return [science(item) for item in value]
        return value
    for field in ('parameter_groups','response_variant_quantiles','kernel_values_used'):
        check('structural/'+field,*[science(runtime['structural_calibration'][field]) for runtime in runtimes])
    check('six_kernel_scales',*[pub.read_json(root/'FROZEN_KERNEL_SCALE_BUNDLE.json')['scales'] for root in roots])
    check('date_medians',*[pub.read_json(root/'date_medians.json') for root in roots])
    stages=[runtime['structural_calibration']['f40_stages']['stages'] for runtime in runtimes]
    for left,right in zip(*stages,strict=True):
        check('f40_global/'+left['stage'],science(left),science(right))
        for day in complete[0]['dates']:
            paths=[root/'f40/f40_stages'/left['stage']/('date='+day) for root in roots]
            records=[pub.read_json(path/'receipt.json') for path in paths]
            for field in ('schema_version','stage','eligible','counts','completed_stocks'):
                exact('f40/'+left['stage']+'/'+day+'/'+field,records[0][field],records[1][field])
            check('f40/'+left['stage']+'/'+day+'/parameters',records[0]['parameters'],records[1]['parameters'])
            with tempfile.TemporaryDirectory(prefix='sse-native-f40-compare-',dir=HOT) as temporary:
                files=[];audits=[]
                for number,(path,record) in enumerate(zip(paths,records)):
                    local=Path(temporary)/str(number)
                    pub.stage_verified(path/'supports.npz',local,expected_sha256=record['support_sha256'],maximum_bytes=4*1024**3)
                    files.append(local)
                    audit=Path(temporary)/(str(number)+'.jsonl')
                    pub.stage_verified(path/'stock_audit.jsonl',audit,expected_sha256=record['audit_sha256'],maximum_bytes=64*1024**2)
                    audits.append([{k:v for k,v in json.loads(line).items() if k not in
                        ('worker_pid','worker_process_peak_rss_bytes','worker_wall_seconds')}
                        for line in audit.read_text().splitlines()])
                with np.load(files[0],allow_pickle=False) as a,np.load(files[1],allow_pickle=False) as b:
                    exact('f40/array_names',sorted(a.files),sorted(b.files))
                    for name in a.files:
                        if a[name].dtype!=b[name].dtype:
                            raise ValueError('F40 dtype differs: '+name)
                        if f40_proof is not None and left['stage']=='cost' and name in ('lambda40_values','lambda40_weights'):
                            # The proof checks every stock distribution and rebuilds both day arrays exactly.
                            totals['checks']+=1
                            totals['tolerance_checks']+=1
                            maximum=max(maximum,f40_proof['max_relative_error'])
                            continue
                        check('f40/'+left['stage']+'/'+day+'/'+name,a[name].tolist(),b[name].tolist())
                if f40_proof is not None and left['stage']=='match_1':
                    audits=[[{key:value for key,value in row.items() if key!='matching_sha256'} for row in records]
                        for records in audits]
                check('f40/'+left['stage']+'/'+day+'/scientific_audit',*audits)
    result=signed(dict(schema_version='sse-native-calibration-comparison-v1',baseline=baseline,candidate=candidate,
        passed=not failures,totals=totals,max_relative_error=maximum,failures=failures,boundary_flips=[],
        support_identity_policy='input_identity_exact_float_support_hashes_diagnostic_values_compared',
        source_revisions=[row['revision'] for row in complete],quality_reduction_proofs=quality_proofs,
        f40_selected_edge_proof_sha256=f40_proof['content_sha256'] if f40_proof is not None else None))
    if len(canonical(result))>8*1024**2:
        raise ValueError('comparison diagnostics exceed the 8 MiB control publication budget')
    persist(candidate+'-native-comparison.json',result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',required=True)
    parser.add_argument('--candidate',required=True)
    parser.add_argument('--f40-proof',type=Path)
    args=parser.parse_args()
    for name in (args.baseline,args.candidate):
        if Path(name).name!=name:raise ValueError('comparison requires direct task run names')
    result=run_comparison(args.baseline,args.candidate,f40_proof=args.f40_proof)
    print(json.dumps({key:value for key,value in result.items() if key!='failures'}),flush=True)
    if not result['passed']:raise ValueError('SSE structural comparison requires review or repair')


if __name__=='__main__':main()
