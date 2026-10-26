"""Measure canonical HEAD accounting on fifteen registered performance receipts."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import sha
from algobench.durable_control import durable_json
from algobench.formal_model328_manifest import content_hash
from algobench.formal_object_inventory import measure_registered_artifacts
from cleanup_s3_retired_trials import client
from run_sse_adapter_acceptance import scope_sample
from _storage_reads import storage_read
from _factor_speed_storage import benchmark_storage, CONTROL, HOT_ROOT


def run(args):
    repo=Path(__file__).resolve().parents[1]
    if os.name!='posix' or os.getuid()!=1005 or subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip()!=args.expected_revision:
        raise ValueError('inventory benchmark execution identity differs')
    if not args.run_id or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in args.run_id):
        raise ValueError('invalid run id')
    control=CONTROL/args.run_id
    if control.exists():raise ValueError('inventory benchmark requires a fresh namespace')
    admission=benchmark_storage(HOT_ROOT/args.run_id)
    durable_json(control/'storage-admission.json',admission)
    if not admission['admitted']:raise ValueError('inventory benchmark storage admission failed')
    mount=Path('/home/wenjie/hdd-store');root=mount/'outputs/sirui/factor-speed-20261026'
    paths={root/run/name for run in ('sql-c1-r02','sql-c2-r01','sql-c3-r01')
           for name in ('2024-10-08.json','2025-07-01.json','2026-06-30.json','grade.json','complete.json')}
    objects=client('wenjie');before=scope_sample();reference=None;steps=[]
    for _ in range(3):
        mark=scope_sample()
        rows=measure_registered_artifacts(objects,root,paths,set(),{},mount=mount,uid=1005,
            read=storage_read,workers=args.workers)
        if reference is not None and rows!=reference:raise ValueError('immutable inventory changed between measurements')
        reference=rows;steps.append(scope_sample()['wall']-mark['wall'])
    after=scope_sample()
    result=dict(revision=args.expected_revision,workers=args.workers,rounds=3,objects=len(rows),
        inventory_sha256=content_hash(rows),inventory=rows,passed=True,steps=steps,
        wall_seconds=after['wall']-before['wall'],cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
        peak_bytes=after['memory_peak_bytes'],admission=admission)
    result['average_effective_cores']=result['cpu_seconds']/result['wall_seconds']
    publication=ObjectPublication(str(mount),'quota/wenjie');target=root/args.run_id/'inventory.json'
    durable_json(control/'inventory.json',result);publication.upload(control/'inventory.json',target)
    if publication.readback_sha256(target)!=sha(control/'inventory.json'):
        raise ValueError('inventory benchmark receipt readback differs')
    print(json.dumps(result),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id',required=True)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--workers',type=int,choices=(1,8),required=True)
    run(parser.parse_args())
