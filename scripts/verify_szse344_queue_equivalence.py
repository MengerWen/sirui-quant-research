"""正式输入的调度前后逐位核对；只保留模型及预测的内容指纹。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import subprocess

import _bootstrap
import diagnose_szse344_queue as diagnostic
import measure_szse344_cohort_queue as trial
from algobench.ml.cohort_scheduler import CohortBudgetExpired, run_cohort_queue
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_contract import load_contract, immutable_json
from algobench.ml.szse344_runtime import NativePath, sha256
from benchmark_szse344 import coordination_lock, create_dataset_cache


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    args=parser.parse_args()
    if os.name!='posix' or os.getuid()!=1007:
        raise ContractError('正式输入核对只在wangly运行')
    if subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=args.revision:
        raise ContractError('逐位核对执行SHA不同')
    trial.pa.set_cpu_count(1);trial.pa.set_io_thread_count(1)
    control=diagnostic.ROOT/'equivalence'
    control.mkdir(exist_ok=False)
    plan=json.loads(diagnostic.FROZEN.read_text())
    if sha256(diagnostic.FROZEN)!='b28c6b1a2174342fb1815be36b8a58b52791f26f4d4891c27b91c266bbe0c235':
        raise ContractError('原冻结清单不同')
    contract=load_contract()
    admission=json.loads((diagnostic.ROOT/'baseline/admission.json').read_text())
    if (contract.contract_hash()!=admission['contract_hash'] or
            sha256(__import__('lightgbm').basic._LIB._name)!=admission['library_sha256']):
        raise ContractError('原科学合同或LightGBM库不同')
    if sha256(trial.design.inputs.HOT/'inputs.json')!=trial.design.INPUT_SHA:
        raise ContractError('正式输入不同')
    started=time.monotonic()
    with coordination_lock(Path('/home/wangly/hdd-store/scratch/sirui/locks/heavy_task.lock')):
        data, _, jobs=trial.load_queue_jobs(contract, plan)
        chosen=[jobs[i] for i in (0,13,28)]
        identity={(j['unit']['candidates'][0]['candidate_id'],id(j['block_for'](fold.validation_dates[0]))):
                  (j['id'],fold.fold_id) for j in chosen for fold in j['folds']}
        cache=create_dataset_cache(trial.design.inputs.HOT/'inputs.json',diagnostic.HOT/'bins',1,
            input_identity=data['close'].document['input_hash'],temporary_root=diagnostic.HOT)
        cache.check_fields=trial.design.restore_current_weights
        observed={};lock=threading.Lock()
        def run(workers):
            fingerprints={}
            class Probe(NativePath):
                def __init__(self, c, candidate, train, validation, **kwargs):
                    self.key=identity[(candidate['candidate_id'],id(validation[0]))]
                    super().__init__(c,candidate,train,validation,**kwargs)
                def advance(self, iteration):
                    values=super().advance(iteration)
                    key=(*self.key,iteration)
                    row=dict(model_sha256=hashlib.sha256(self.booster.model_to_string().encode()).hexdigest(),
                        prediction_sha256=hashlib.sha256(b''.join(v.tobytes() for v in values)).hexdigest(),
                        shapes=[list(v.shape) for v in values],dtypes=[str(v.dtype) for v in values])
                    with lock:fingerprints[key]=row
                    if iteration>=30:
                        raise CohortBudgetExpired('逐位核对检查点完成，不作为自然停止观测')
                    return values
            result=run_cohort_queue(contract,chosen,workers=16,cohort_window=3,
                evaluation_workers=workers,dataset_cache=cache,path_factory=Probe,retain_metrics=False,
                deadline=started+1800)
            if len(fingerprints)!=45:
                raise ContractError(f'逐位核对未覆盖3单元×5折×3检查点：{len(fingerprints)}')
            return fingerprints
        try:
            before=run(0)
            after=run(8)
            if before!=after:
                raise ContractError('调度前后模型文本或预测字节不同')
            rows=[dict(unit=key[0],fold=key[1],iteration=key[2],**value) for key,value in sorted(before.items())]
            immutable_json(control/'verified.json',dict(revision=args.revision,
                input_sha256=trial.design.INPUT_SHA,contract_hash=contract.contract_hash(),
                library_sha256=sha256(__import__('lightgbm').basic._LIB._name),
                selected_units=[j['id'] for j in chosen],checkpoints=[10,20,30],comparisons=len(rows),
                model_text_bitwise_equal=True,predictions_bitwise_equal=True,rows=rows,
                wall_seconds=time.monotonic()-started,
                scope='正式输入3单元5折的前三个原检查点；完整停止另与B5b已完成单元核对'))
        finally:
            cache.close()


if __name__=='__main__':
    main()
