"""Measure an F40 date schedule against a completed three-day SSE run."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import time
import tempfile
import numpy as np
import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.formal_pair_native import PairNativeExecution,pair_native_execution
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_calibration_quantiles import WeightedSupportRun
from benchmark_open5m_f40_resource_pipeline import compare_stage
from benchmark_sse_h2_h3_speed import OUTPUT,CONTROL,HOT,persist,same_bits
from run_sse_public340_calibration import Calibration,parse_args,check_signed,signed
from run_sse_adapter_acceptance import scope_sample
from calibrate_open5m_f40_stages import calibrate_f40_stages,_archive_reader
from sirui_trading_window import active_monotonic


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',required=True);parser.add_argument('--candidate',required=True)
    parser.add_argument('--build',type=Path,required=True)
    parser.add_argument('--days',type=int,choices=(1,2,3),required=True)
    parser.add_argument('--anchor-days',type=int,choices=(1,2,3),required=True)
    args=parser.parse_args();assert os.getuid()==1005
    for name in (args.source,args.candidate):assert Path(name).name==name
    assert args.anchor_days<=args.days
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    source=OUTPUT/args.source;root=OUTPUT/args.candidate
    assert pub.read_json(root/'f40/f40_stages.json',optional=True) is None
    complete=check_signed(pub.read_json(source/'COMPLETE.json'))
    runtime=pub.read_json(source/'runtime_parameters.json')
    prior=runtime['structural_calibration']['f40_stages']
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    job=Calibration(parse_args(['--output',str(root),'--control',str(CONTROL/args.candidate),
        '--hot',str(HOT/args.candidate),'--expected-revision',revision,'--timing-only','--overlap-days','2',
        '--pair-native-build',str(args.build),'--f40-day-concurrency',str(args.days),
        '--f40-anchor-concurrency',str(args.anchor_days),'--dates',*complete['dates']]))
    persist(args.candidate+'-admission.json',signed(job.capacity()))
    os.environ['SIRUI_F40_TEMP_ROOT']=str(job.a.hot/'f40-temp')
    Path(os.environ['SIRUI_F40_TEMP_ROOT']).mkdir(parents=True,exist_ok=True)
    native=job.native_options(f40=True);measurements={}
    start=active_monotonic();before=scope_sample()
    with pair_native_execution(PairNativeExecution(**native)):
        stages=calibrate_f40_stages(output_root=root/'f40',source_root=source,source_revision=complete['revision'],
            dates=complete['dates'],revision=revision,dates_sha256=prior['selected_dates_sha256'],
            progress_path=job.a.control/'f40-progress.json',workers=16,day_concurrency=args.days,
            stage_day_concurrency=dict(anchor=args.anchor_days),component_workers=1,process_context='fork',
            stage_measurements=measurements,resource_sample=scope_sample,
            initial_parameters=StructuralCalibrationParameters(**prior['stages'][0]['input_parameters']),input_cache_bytes=8*1024**3)
    elapsed=active_monotonic()-start;cpu=scope_sample()['cpu_seconds']-before['cpu_seconds']
    assert same_bits(stages['parameters'],prior['parameters'])
    checks=0
    for stage in ('episode','anchor','cost','match_1'):
        for day in complete['dates']:
            paths=[r/'f40/f40_stages'/stage/('date='+day) for r in (source,root)]
            records=[pub.read_json(p/'receipt.json') for p in paths]
            with tempfile.TemporaryDirectory(prefix='sse-f40-schedule-check-',dir=HOT) as temporary:
                compared=[]
                for i,(path,record) in enumerate(zip(paths,records)):
                    local=Path(temporary)/str(i)
                    audit=Path(temporary)/(str(i)+'.jsonl')
                    pub.stage_verified(path/'supports.npz',local,expected_sha256=record['support_sha256'],maximum_bytes=4*1024**3)
                    pub.stage_verified(path/'stock_audit.jsonl',audit,expected_sha256=record['audit_sha256'],maximum_bytes=64*1024**2)
                    with np.load(local,allow_pickle=False) as arrays:
                        supports={name:WeightedSupportRun(arrays[name+'_values'],arrays[name+'_weights'],eligible)
                            for name,eligible in record['eligible'].items()}
                    compared.append((supports,audit,record))
                assert compare_stage(*compared)['passed']
                checks+=1
    result=signed(dict(source=args.source,candidate=args.candidate,revision=revision,
        source_complete_sha256=complete['content_sha256'],seconds=elapsed,cpu_seconds=cpu,
        forecast_seconds=elapsed*601/len(complete['dates']),stages=measurements,
        day_concurrency=args.days,anchor_concurrency=args.anchor_days,checks=checks,bitwise_passed=True))
    persist(args.candidate+'-timing.json',result)
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
