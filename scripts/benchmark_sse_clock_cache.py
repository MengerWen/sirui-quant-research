"""用已认证 Q_equity 派生索引测量内存中的 NPZ 往返，不访问 Doris。"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import time

import _bootstrap
import numpy as np
from algobench.artifact_io import ObjectPublication
from algobench.formal_factor_resources import observe_scope_resources
from algobench.sse_channel_sequence import ChannelSequenceIndex,EQUITY_CLOCK
from benchmark_sse_h2_h3_speed import CONTROL,OUTPUT,persist
from cleanup_s3_retired_trials import client
from profile_sse_channel_clock import same_index
from run_sse_public340_calibration import signed


def decoded(raw,manifest):
    with np.load(io.BytesIO(raw),allow_pickle=False) as arrays:
        index=ChannelSequenceIndex(manifest['day'],manifest['channel_no'],arrays['births'],
            arrays['residuals'],arrays['observed'],manifest['completeness'],manifest['input_sha256'],
            manifest['code_version'],manifest['descriptive_kappa'],manifest['clock'])
    if index.identity!={key:value for key,value in manifest.items() if key!='payload_sha256'}:
        raise ValueError('clock cache differs from its complete certified identity')
    return index


def round_trip(index,*,compressed):
    buffer=io.BytesIO();start,cpu=time.perf_counter(),time.process_time()
    writer=np.savez_compressed if compressed else np.savez
    writer(buffer,births=index.births,residuals=index.residuals,observed=index.observed)
    raw=buffer.getvalue();written=time.process_time()-cpu
    current=decoded(raw,index.identity)
    result=dict(bytes=len(raw),write_cpu_seconds=written,read_cpu_seconds=time.process_time()-cpu-written,
        wall_seconds=time.perf_counter()-start,payload_sha256=hashlib.sha256(raw).hexdigest())
    same_index(index,current)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--label',required=True)
    parser.add_argument('--capacity-proof',type=Path,required=True)
    args=parser.parse_args()
    if not re.fullmatch('[a-z0-9-]{1,64}',args.label):parser.error('label must be bounded')
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    resources=observe_scope_resources()
    if (revision!=args.expected_revision or os.getuid()!=1005 or resources['cpu_cores']!=16
            or resources['memory_max_bytes']!=100*1024**3):
        raise ValueError('clock cache requires the published wenjie sixteen-core/100-GiB guard')
    if not args.capacity_proof.is_relative_to(OUTPUT):raise ValueError('capacity proof is outside this task')
    if (CONTROL/(args.label+'.json')).exists():raise FileExistsError(args.label)
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    admission,admission_sha=pub.read_json(args.capacity_proof,with_sha256=True)
    if admission['known_write_bytes']+admission.get('planned_cycle_payload_bytes',0)+1024**2>admission['envelope_bytes']:
        raise ValueError('clock cache metadata exceeds the timing envelope')
    source=Path('/home/wenjie/hdd-store/outputs/sirui/sse-stage1-20261011/integrity/equity-2026-06-30-channel-1.npz')
    manifest,manifest_sha=pub.read_json(source.with_suffix('.npz.json'),with_sha256=True)
    if manifest['clock']!=EQUITY_CLOCK or manifest['day']!='2026-06-30' or manifest['channel_no']!=1:
        raise ValueError('clock cache source identity differs')
    objects=client('wenjie')
    key=source.relative_to('/home/wenjie/hdd-store').as_posix()
    identity=objects.head(key)
    if identity['bytes']>64*1024**2:raise ValueError('clock cache source exceeds its memory bound')
    with objects.request('GET','/wenjie/'+key) as stream:raw=stream.read()
    if objects.head(key)!=identity or len(raw)!=identity['bytes'] or hashlib.sha256(raw).hexdigest()!=manifest['payload_sha256']:
        raise ValueError('clock cache source changed')
    index=decoded(raw,manifest)
    records=[]
    for repeat in range(3):
        modes=[False,True] if repeat%2 else [True,False]
        for compressed in modes:records.append(dict(repeat=repeat,compressed=compressed,**round_trip(index,compressed=compressed)))
    result=signed(dict(revision=revision,source=str(source),source_manifest_sha256=manifest_sha,
        source_payload_sha256=manifest['payload_sha256'],source_identity=index.identity,records=records,resources=resources,
        capacity_proof=str(args.capacity_proof),capacity_sha256=admission_sha,passed=True,
        raw_doris_queries=0,raw_data_persisted=False,clock_arrays_persisted=False,formal_601_days_started=False,
        purpose='certified_derived_clock_serialization_selection_excluded_from_speed_projection'))
    persist(args.label+'.json',result)
    print(json.dumps(dict(passed=True,records=len(records),content_sha256=result['content_sha256'])),flush=True)


if __name__=='__main__':main()
