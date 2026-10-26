"""Measure the production stock-list reuse on one accepted L1 date without SQL."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench import formal_model328_sources as source
from algobench.config import load_config
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_model328_manifest import content_hash
from algobench.audits.server_inputs import sha
from run_sse_adapter_acceptance import scope_sample
from _factor_speed_storage import benchmark_storage, HOT_ROOT, CONTROL

REPO=Path(__file__).resolve().parents[1]
DAY='2024-12-30'


def run(args):
    resources=observe_scope_resources()
    if (os.name!='posix' or os.getuid()!=1005 or resources['cpu_cores']!=16
            or subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=args.expected_revision):
        raise ValueError('universe benchmark execution identity differs')
    if not args.run_id or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in args.run_id):
        raise ValueError('invalid benchmark run id')
    control=CONTROL/args.run_id
    if control.exists():raise ValueError('universe benchmark requires a fresh receipt namespace')
    admission=benchmark_storage(HOT_ROOT/args.run_id)
    durable_json(control/'storage-admission.json',admission)
    if not admission['admitted']:raise ValueError('universe benchmark storage admission failed')
    cfg=load_config(REPO/'因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml')
    expected=sorted(source.load_formal_universe(cfg,[DAY]).code.astype(str).tolist())
    instance=source.ModelSources.__new__(source.ModelSources)
    instance.cfg=cfg;instance.identity={'stock_keys_sha256':{DAY:content_hash(expected)}}
    instance._codes_by_day={}
    calls=0;steps=[]
    original=source.load_formal_universe
    def observed(*a,**k):
        nonlocal calls
        calls+=1
        return original(*a,**k)
    source.load_formal_universe=observed
    before=scope_sample()
    try:
        for _ in range(6):
            if not args.reuse:instance._codes_by_day.clear()
            mark=scope_sample()
            actual=instance.codes(DAY)
            if actual!=expected:raise ValueError('stock-list reuse differs from the accepted L1 universe')
            steps.append(scope_sample()['wall']-mark['wall'])
    finally:
        source.load_formal_universe=original
    after=scope_sample()
    result=dict(revision=args.expected_revision,date=DAY,reuse=bool(args.reuse),stock_count=len(expected),
        stock_keys_sha256=content_hash(expected),passed=True,load_calls=calls,requests=6,
        wall_seconds=after['wall']-before['wall'],cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
        peak_bytes=after['memory_peak_bytes'],steps=steps,admission=admission,
        boundary='six production stock-list requests; accepted reference warmed once in both modes')
    result['average_effective_cores']=result['cpu_seconds']/result['wall_seconds']
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    output=Path('/home/wenjie/hdd-store/outputs/sirui/factor-speed-20261026')/args.run_id/'universe.json'
    durable_json(control/'universe.json',result)
    publication.upload(control/'universe.json',output)
    if publication.readback_sha256(output)!=sha(control/'universe.json'):
        raise ValueError('universe benchmark receipt readback differs')
    print(json.dumps(result),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id',required=True)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--reuse',type=int,choices=(0,1),required=True)
    run(parser.parse_args())
