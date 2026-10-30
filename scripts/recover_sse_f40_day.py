"""用原版单 worker 独占图模式签收一个已核验 F40 交易日。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import re
import subprocess
import time

import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_worker_memory import reclaim_worker_memory, freeze_shared_runtime
from benchmark_sse_h2_h3_speed import HOT
from calibrate_open5m_f40_stages import _initialize_f40_worker, _day_stage
from probe_sse_f40_admission import verified_day_inputs
from run_sse_adapter_acceptance import scope_sample
from run_sse_public340_calibration import check_signed, signed


def recovery_memory_plan(proof, inputs, *, day):
    identity=inputs['identity']
    if (proof['date']!=day or proof['source_run_identity_sha256']!=identity['content_sha256']
            or proof['parameter_receipt_sha256']!=inputs['parameter_receipt_sha256']
            or proof['source_manifest_identity']!=inputs['prepared']['identity_sha256']):
        raise ValueError('exclusive recovery proof differs from the verified inputs')
    edges=max(row['edges'] for stock in proof['stocks'] for row in stock['sides'])
    if proof['selection_offset']!=0 or proof['next_maximum_possible_edges']>edges:
        raise ValueError('candidate probe does not bound the remaining source inventory')
    # 图和目标各持有一组 float64/int64；最大化另持有一份负成本。
    arrays=40*edges
    reserve=4*1024**3
    prepared_bytes=sum(row['bytes'] for row in inputs['prepared']['sources'])
    admitted=arrays+reserve<100*1024**3 and prepared_bytes<=512*1024**2
    return dict(maximum_edges=edges,graph_and_solver_array_bytes=arrays,
        runtime_and_input_reserve_bytes=reserve,planned_peak_bytes=arrays+reserve,
        prepared_input_bytes=prepared_bytes,account_limit_bytes=100*1024**3,
        workers=1,matching_memory_bytes=0,admission_mode='exclusive_file_lock',admitted=admitted)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root',type=Path,required=True)
    parser.add_argument('--control',type=Path,required=True)
    parser.add_argument('--date',required=True)
    parser.add_argument('--parameter-date',required=True)
    parser.add_argument('--admission-proof',type=Path,required=True)
    parser.add_argument('--label',required=True)
    args=parser.parse_args()
    if os.getuid()!=1005 or not re.fullmatch('[a-z0-9-]{1,64}',args.label):
        parser.error('exclusive recovery requires wenjie and a bounded label')
    for path in (args.source_root,args.admission_proof):
        if ('..' in path.parts or not path.is_absolute()
                or Path('/home/wenjie/hdd-store/outputs/sirui') not in path.parents):
            parser.error('recovery sources must be below the canonical result root')
    if ('..' in args.control.parts or not args.control.is_absolute()
            or Path('/home/wenjie/.local/state/sirui') not in args.control.parents):
        parser.error('recovery control must be below the canonical state root')
    resources=observe_scope_resources()
    if resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('exclusive recovery requires the sixteen-core/100-GiB guard')
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    inputs=verified_day_inputs(publication,args.source_root,args.date,args.parameter_date,revision)
    proof,proof_sha=publication.read_json(args.admission_proof,with_sha256=True)
    check_signed(proof)
    memory=recovery_memory_plan(proof,inputs,day=args.date)
    reclaimed=reclaim_worker_memory()
    frozen=freeze_shared_runtime()
    memory['scope_before_pool_bytes']=scope_sample()['memory_bytes']
    memory['admitted'] &= memory['scope_before_pool_bytes']<=1024**3
    hot=HOT/args.label
    hot.mkdir(exist_ok=False)
    os.environ['SIRUI_F40_TEMP_ROOT']=str(hot)
    telemetry=hot/'telemetry'
    telemetry.mkdir()
    os.environ['SIRUI_F40_TELEMETRY_DIR']=str(telemetry)
    before=scope_sample()
    started=time.monotonic()
    admission=signed(dict(revision=revision,date=args.date,source_run_identity_sha256=inputs['identity']['content_sha256'],
        proof_sha256=proof_sha,memory=memory,reclaimed=reclaimed,shared_runtime=frozen))
    local=args.control/(args.label+'-admission.json')
    local.write_text(json.dumps(admission,indent=2)+'\n')
    target=args.source_root/(args.label+'-admission.json')
    publication.upload(local,target)
    if publication.readback_sha256(target)!=hashlib.sha256(local.read_bytes()).hexdigest():
        raise ValueError('exclusive recovery admission readback differs')
    print(json.dumps(dict(stage='exclusive_recovery_admission',**memory)),flush=True)
    if not memory['admitted']:
        raise MemoryError('exclusive recovery exceeds its measured memory envelope')
    lock=hot/'matching.lock'
    with ProcessPoolExecutor(max_workers=1,mp_context=multiprocessing.get_context('fork'),
            initializer=_initialize_f40_worker,initargs=(str(lock),1,0,512*1024**2)) as pool:
        _,receipt=_day_stage(root=args.source_root/'f40',day=args.date,
            source_path=inputs['source_path'],source=inputs['source'],stage='match_1',
            parameters=StructuralCalibrationParameters(**inputs['parameters']),
            theta_length=1.,pool=pool,progress_path=args.control/'state/f40-progress.json',
            prepared_use_dictionary=inputs['identity']['f40_date_schedule'].get('prepared_use_dictionary',True))
    receipt_path=args.source_root/'f40/f40_stages/match_1'/('date='+args.date)/'receipt.json'
    actual,receipt_sha=publication.read_json(receipt_path,with_sha256=True)
    if actual!=receipt or publication.readback_sha256(receipt_path.parent/'supports.npz')!=receipt['support_sha256']:
        raise ValueError('exclusive recovery day receipt or support readback differs')
    result=signed(dict(schema_version='sse-f40-single-day-recovery-v1',revision=revision,date=args.date,
        source_run_identity_sha256=inputs['identity']['content_sha256'],admission_proof_sha256=proof_sha,
        receipt=dict(path=str(receipt_path),sha256=receipt_sha),completed_stocks=receipt['completed_stocks'],
        seconds=time.monotonic()-started,cpu_seconds=scope_sample()['cpu_seconds']-before['cpu_seconds'],
        memory=memory,purpose='signed_day_recovery_using_original_matching_functions'))
    local=args.control/(args.label+'-complete.json')
    local.write_text(json.dumps(result,indent=2)+'\n')
    target=args.source_root/local.name
    publication.upload(local,target)
    if publication.readback_sha256(target)!=hashlib.sha256(local.read_bytes()).hexdigest():
        raise ValueError('exclusive recovery result readback differs')
    print(json.dumps(result),flush=True)


if __name__=='__main__':
    main()
