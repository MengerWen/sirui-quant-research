"""Compare aligned F40 backends on retained, verified SSE prepared inputs."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import time

import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_f40_execution import F40Execution, f40_execution
from algobench.formal_pair_native import (
    PairNativeExecution, pair_native_execution, current_native_library,
)
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench import formal_f40_stages as stages
from benchmark_pair_native_stock import frame_bit_identity
from benchmark_sse_f40_encoding import prepared_source
from benchmark_sse_h2_h3_speed import OUTPUT, HOT, persist
from calibrate_open5m_f40_stages import _load_sources
from run_sse_public340_calibration import check_signed, signed, support_identity


def evaluate(receipt, stage, parameters, theta_length, orders, episodes, tick, assignment=None):
    from algobench import formal_sparse_assignment as sparse_assignment
    frames = {}
    original = stages.match_f40_sources
    original_solver = sparse_assignment._rectangular_assignment

    def matching(*args, **kwargs):
        result = original(*args, **kwargs)
        frames['matches'] = result[0]
        return result

    stages.match_f40_sources = matching
    if assignment is not None:
        sparse_assignment._rectangular_assignment = assignment.solve
    try:
        start, cpu = time.perf_counter(), time.process_time()
        result = stages._collect_f40_frames(receipt, stage, parameters, theta_length, orders, episodes, tick)
        timing = dict(cpu_seconds=time.process_time()-cpu, wall_seconds=time.perf_counter()-start)
    finally:
        stages.match_f40_sources = original
        sparse_assignment._rectangular_assignment = original_solver
    bits = dict(frames={name:frame_bit_identity(frame) for name, frame in frames.items()},
                supports={name:support_identity(run) for name, run in result[2].items()},
                science=result[3])
    return timing, bits


def summary(records):
    retained = [row for row in records if row['repeat'] > 0]
    values = {mode:[row['timing']['cpu_seconds'] for row in retained if row['mode']==mode]
              for mode in ('python','native')}
    medians = {mode:statistics.median(v) for mode, v in values.items()}
    ranges = {mode:[min(v),max(v)] for mode, v in values.items()}
    benefit = medians['python'] - medians['native']
    return dict(median_cpu_seconds=medians, cpu_ranges=ranges,
                gain_fraction=benefit/medians['python'],
                exceeds_both_repeat_ranges=benefit>max(b-a for a,b in ranges.values()))


def compare_solver(receipt, parameters, theta_length, orders, episodes, tick, assignment):
    from algobench import formal_sparse_assignment as sparse_assignment
    original=sparse_assignment._rectangular_assignment
    largest=[]
    def capture(first,columns,costs,nr,nc):
        if not largest or len(costs)>len(largest[0][2]):
            largest[:]=[(first,columns,costs,nr,nc)]
        return original(first,columns,costs,nr,nc)
    sparse_assignment._rectangular_assignment=capture
    try:
        with pair_native_execution(PairNativeExecution()):
            _,science=evaluate(receipt,'match',parameters,theta_length,orders,episodes,tick)
    finally:
        sparse_assignment._rectangular_assignment=original
    if not largest:
        return dict(applicable=False,reason='no_sparse_component',science=science)
    arguments=largest[0]
    first,columns,costs,nr,nc=arguments
    records=[]
    reference=None
    for repeat in range(4):
        for mode in (('python','native') if repeat%2==0 else ('native','python')):
            start,cpu=time.perf_counter(),time.process_time()
            result=(assignment.solve if mode=='native' else original)(*arguments)
            timing=dict(cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-start)
            if reference is None:reference=result
            if not (result.dtype==reference.dtype and result.tobytes()==reference.tobytes()):
                raise ValueError('typed sparse assignment differs: '+receipt['code'])
            records.append(dict(mode=mode,repeat=repeat,timing=timing))
    identity={str(i):dict(dtype=str(a.dtype),shape=list(a.shape),sha256=hashlib.sha256(a.tobytes()).hexdigest())
              for i,a in enumerate(arguments[:3])}
    return dict(applicable=True,records=records,input_identity=identity,rows=nr,columns=nc,edges=len(costs),
                bitwise_passed=True,science=science,**summary(records))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--source',default='r11-public-copy-r01')
    parser.add_argument('--date',default='2025-02-10')
    parser.add_argument('--codes',nargs='+',default=['603322','600120','600839'])
    parser.add_argument('--build',type=Path)
    parser.add_argument('--assignment-build',type=Path)
    parser.add_argument('--solver-only',action='store_true')
    parser.add_argument('--label',required=True)
    args = parser.parse_args()
    if (args.build is None)==(args.assignment_build is None):
        parser.error('select exactly one aligned pair build or typed assignment build')
    if args.solver_only and args.assignment_build is None:
        parser.error('solver-only comparison requires the typed assignment build')
    if (not all(re.fullmatch('[a-z0-9-]{1,64}',s) for s in (args.source,args.label))
            or not 1<=len(args.codes)<=4 or len(set(args.codes))!=len(args.codes)):
        parser.error('comparison requires bounded labels and one through four unique stocks')
    if subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=args.expected_revision:
        raise ValueError('F40 comparison execution revision differs')
    scope = observe_scope_resources()
    if os.getuid()!=1005 or scope['cpu_cores']!=16 or scope['memory_max_bytes']!=100*1024**3:
        raise ValueError('F40 comparison requires the wenjie sixteen-core/100-GiB guard')
    pub = ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    root = OUTPUT/args.source
    complete = check_signed(pub.read_json(root/'COMPLETE.json'))
    if args.date not in complete['dates']:
        raise ValueError('F40 component date is outside the signed source')
    definitions, definition_sha = pub.read_json(root/'f40/f40_stages.json',with_sha256=True)
    definitions = check_signed(definitions)['stages']
    source_path, source = _load_sources(root,[args.date],complete['revision'])[args.date]
    path, manifest = prepared_source(pub,root,args.date,source)
    if sum(row['bytes'] for row in manifest['sources'])>1024**3:
        raise MemoryError('prepared component source exceeds one GiB')
    selected = {row['code']:row for row in manifest['sources'] if row['code'] in args.codes}
    if set(selected)!=set(args.codes):
        raise ValueError('F40 component stocks are absent from the signed prepared source')
    hot = HOT/args.label
    hot.mkdir(exist_ok=False)
    os.environ['SIRUI_F40_TEMP_ROOT'] = str(hot)
    settings = (PairNativeExecution(enabled=True,production_algorithms=True,threads=1,
        build_manifest=str(args.build),maximum_workspace_bytes=1024**3) if args.build is not None
        else PairNativeExecution())
    execution = F40Execution(matching_component_workers=1,matching_max_side_workers=1,
        candidate_memory_bytes=512*1024**2,matching_memory_bytes=48*1024**3)
    assignment = None
    if args.assignment_build is not None:
        from algobench.formal_calibration_assignment_native import load_calibration_assignment
        assignment = load_calibration_assignment(str(args.assignment_build))
        native_identity = assignment.identity
    else:
        with pair_native_execution(settings):
            native_identity = dict(current_native_library().identity)
    output = []
    with stages.local_f40_sources(path,manifest) as folder, f40_execution(execution):
        for code in args.codes:
            item = selected[code]
            specification = next(row for row in definitions if row['stage']=='match_1')
            parameters = StructuralCalibrationParameters(**specification['input_parameters'])
            orders, episodes, tick = stages.read_f40_prepared_source(folder/item['file'],item,parameters)
            if args.solver_only:
                row=dict(code=code,stage='sparse_assignment',**compare_solver(item,parameters,
                    specification['theta40_L_input'],orders,episodes,tick,assignment))
                output.append(row)
                print(json.dumps({k:v for k,v in row.items() if k not in ('science','records')}),flush=True)
                continue
            for name in (('match_1',) if assignment is not None else ('cost','match_1')):
                definition = next(row for row in definitions if row['stage']==name)
                parameters = StructuralCalibrationParameters(**definition['input_parameters'])
                records, reference = [], None
                for repeat in range(4):
                    for mode in (('python','native') if repeat%2==0 else ('native','python')):
                        active = settings if mode=='native' else PairNativeExecution()
                        with pair_native_execution(active):
                            timing, bits = evaluate(item,'match' if name=='match_1' else name,
                                parameters,definition['theta40_L_input'],orders,episodes,tick,
                                assignment=assignment if mode=='native' else None)
                        if reference is None:
                            reference = bits
                        if bits!=reference:
                            raise ValueError('F40 backend or repeat output differs: '+code+'/'+name+'/'+mode)
                        records.append(dict(repeat=repeat,mode=mode,timing=timing))
                row = dict(code=code,stage=name,source=item,orders=len(orders),episodes=len(episodes),
                    parameters=asdict(parameters),records=records,science=reference,bitwise_passed=True,
                    **summary(records))
                output.append(row)
                print(json.dumps({k:v for k,v in row.items() if k in
                    ('code','stage','median_cpu_seconds','cpu_ranges','gain_fraction','exceeds_both_repeat_ranges')}),flush=True)
    result = signed(dict(revision=args.expected_revision,source=str(root),date=args.date,
        source_complete_sha256=complete['content_sha256'],frozen_stage_sha256=definition_sha,
        native_identity=native_identity,pair_options=asdict(settings),f40_execution=asdict(execution),
        rows=output,raw_doris_queries=0,formal_601_days_started=False,
        purpose='interleaved_unprofiled_same_input_F40_component_selection'))
    persist(args.label+'.json',result,retain_control=False)


if __name__=='__main__':
    main()
