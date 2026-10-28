"""Verify F40 stock distributions and selected edges from retained signed facts."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

import _bootstrap
import numpy as np

from algobench.artifact_io import ObjectPublication
from algobench.formal_calibration_quantiles import merge_equal_stock_days
from algobench.formal_f40_stages import (local_f40_sources, read_f40_prepared_source,
    collect_f40_stage, match_f40_sources, _bind_f40_parameters)
from algobench.formal_pair_native import PairNativeExecution, pair_native_execution
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_tolerance import frame_tolerance_comparison, stock_support_tolerance_comparison
from benchmark_sse_h2_h3_speed import OUTPUT, HOT, persist
from run_sse_public340_calibration import check_signed, signed, canonical
from compare_sse_native_calibration import maximum_relative_error
from calibrate_open5m_f40_stages import _matching_pool, _bounded_map, _archive_reader

STATE={}


def stock_evidence(task):
    path,source=task
    cost=StructuralCalibrationParameters(**STATE['cost'])
    parameters=_bind_f40_parameters(source,StructuralCalibrationParameters(**STATE['match']))
    orders,episodes,tick=read_f40_prepared_source(Path(path),source,parameters)
    runs=[];matches=[];hashes=[]
    for enabled in (False,True):
        with pair_native_execution(PairNativeExecution(enabled=enabled,fused_stock=enabled,
                build_manifest=STATE['build'] if enabled else None,threads=1,
                maximum_workspace_bytes=1024**3,maximum_state_bytes=2*1024**3)):
            runs.append(collect_f40_stage((path,source,'cost',asdict(cost),1.))[2]['lambda40'])
            frame,_=match_f40_sources(episodes,orders,parameters,raw_units_per_tick=tick)
            hashes.append(hashlib.sha256(frame.to_json(orient='split',double_precision=15).encode()).hexdigest())
            matches.append(frame)
    cost_result=stock_support_tolerance_comparison(*runs)
    match_result=frame_tolerance_comparison(*matches,key_columns=('episode_id','replacement_order_id'),
        discrete_columns=tuple(name for name in matches[0] if name.endswith(('_seq','_id'))))
    replay=[hashes[i]==STATE['audits'][i][source['code']]['matching_sha256'] for i in range(2)]
    return dict(code=source['code'],runs=runs,passed=cost_result['passed'] and match_result['passed'] and all(replay),
        max_relative_error=max(maximum_relative_error(cost_result),maximum_relative_error(match_result)),
        matching_readback_exact=replay,selected_edges=len(matches[0]),
        failures=[] if cost_result['passed'] and match_result['passed'] and all(replay) else
            [dict(cost=cost_result,matching=match_result,matching_readback_exact=replay)])


def verify(baseline,candidate,build):
    global STATE
    from cleanup_s3_retired_trials import client
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    objects=client('wenjie'); roots=[OUTPUT/baseline,OUTPUT/candidate]
    completes=[check_signed(pub.read_json(root/'COMPLETE.json')) for root in roots]
    assert completes[0]['dates']==completes[1]['dates']
    days=[]
    for day in completes[0]['dates']:
        facts=[pub.read_json(root/'daily_supports'/('date='+day)/'f40_sources.json') for root in roots]
        assert facts[0]['archive']['sha256']==facts[1]['archive']['sha256']
        records={stage:[pub.read_json(root/'f40/f40_stages'/stage/('date='+day)/'receipt.json') for root in roots]
            for stage in ('cost','match_1')}
        assert all(rows[0]['parameters']==rows[1]['parameters'] for rows in records.values())
        prefix=(roots[1]/'f40/f40_episode_cache'/('date='+day)).relative_to('/home/wenjie/hdd-store').as_posix()+'/'
        page=objects.page(prefix);assert page['complete']
        manifests=[row['key'] for row in page['rows'] if row['key'].endswith('/manifest.json')]
        assert len(manifests)==1
        source_path=Path('/home/wenjie/hdd-store')/manifests[0]
        source=pub.read_json(source_path)
        STATE=dict(cost=records['cost'][0]['parameters'],match=records['match_1'][0]['parameters'],build=build)
        with tempfile.TemporaryDirectory(prefix='sse-f40-evidence-',dir=HOT) as temporary:
            audits=[]
            for i,root in enumerate(roots):
                p=Path(temporary)/str(i)
                pub.stage_verified(root/'f40/f40_stages/match_1'/('date='+day)/'stock_audit.jsonl',p,
                    expected_sha256=records['match_1'][i]['audit_sha256'],maximum_bytes=64*1024**2)
                audits.append({row['code']:row for row in map(json.loads,p.read_text().splitlines())})
            STATE['audits']=audits
            with local_f40_sources(source_path,source) as local, _matching_pool(16,process_context='fork') as pool:
                tasks=[(str(local/row['file']),row) for row in source['sources']]
                tasks.sort(key=lambda task:(-task[1]['episodes']*task[1]['orders'],task[1]['code']))
                results=list(_bounded_map(pool,tasks,stock_evidence))
            reduction=[]
            for i,root in enumerate(roots):
                merged=merge_equal_stock_days([row['runs'][i] for row in sorted(results,key=lambda row:row['code'])])
                with _archive_reader(root/'f40/f40_stages/cost'/('date='+day)/'supports.npz') as stream, np.load(stream,allow_pickle=False) as arrays:
                    reduction.append(bool(merged.values.tobytes()==arrays['lambda40_values'].tobytes()
                        and merged.weights.tobytes()==arrays['lambda40_weights'].tobytes()
                        and merged.eligible_observations==records['cost'][i]['eligible']['lambda40']))
            rows=[{key:value for key,value in row.items() if key!='runs'} for row in results]
        days.append(dict(date=day,stocks=len(rows),selected_edges=sum(row['selected_edges'] for row in rows),
            cost_day_reduction_exact=reduction,passed=all(row['passed'] for row in rows) and all(reduction),
            max_relative_error=max(row['max_relative_error'] for row in rows),
            failures=[row for row in rows if not row['passed']]))
        print(json.dumps(days[-1]),flush=True)
    result=signed(dict(schema_version='sse-native-f40-selected-edge-proof-v1',baseline=baseline,candidate=candidate,
        complete_sha256=[row['content_sha256'] for row in completes],days=days,passed=all(row['passed'] for row in days),
        max_relative_error=max(row['max_relative_error'] for row in days),
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()))
    if len(canonical(result))>8*1024**2:raise ValueError('F40 evidence requires smaller per-stock diagnostic batches')
    persist(candidate+'-f40-native-proof.json',result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',required=True);parser.add_argument('--candidate',required=True)
    parser.add_argument('--build',type=Path,required=True)
    args=parser.parse_args()
    assert os.getuid()==1005
    for name in (args.baseline,args.candidate):assert Path(name).name==name
    if not verify(args.baseline,args.candidate,args.build)['passed']:raise ValueError('F40 comparison failed')


if __name__=='__main__':main()
