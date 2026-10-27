"""在真实 P75 单股上核对线程、进程数与股票次序的输出字节。"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import _bootstrap
from benchmark_pair_native_stock import run_szse
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger

ROOT = Path(__file__).resolve().parents[1]


def encode(value):
    import numpy as np
    import pandas as pd
    if isinstance(value,np.generic): return value.item()
    if isinstance(value,np.ndarray): return value.tolist()
    if isinstance(value,(Path,pd.Timestamp)): return str(value)
    raise TypeError(type(value).__name__)


def worker(values):
    code,mode,root,runtime,sources,manifest,threads,ledger_path = values
    hot = Path(root)/mode/code
    hot.mkdir(parents=True)
    ledger = ResourceLedger(ledger_path,16,80*1024**3)
    settings = PairNativeExecution(True,manifest,threads=threads,ledger=ledger,fused_stock=True,
        maximum_workspace_bytes=512*1024**2,maximum_state_bytes=16*1024**3)
    args = SimpleNamespace(date='2026-03-19',code=code,runtime=Path(runtime),parameter_sources=None if sources is None else Path(sources),hot=hot,
        reference_only=False,bounded_python=True,profile_pair=False,counterfactual=False)
    lease = ledger.acquire(1,28*1024**3,label='pair-native-determinism-stock')
    while lease is None:
        time.sleep(.05)
        lease = ledger.acquire(1,28*1024**3,label='pair-native-determinism-stock')
    with lease:
        result = run_szse(args,settings,ledger)
    (hot/'result.json').write_text(json.dumps(result,ensure_ascii=False,default=encode)+'\n',encoding='utf-8')
    return dict(code=code,mode=mode,bits=result['native_bit_identity'],modes=result['modes'],
        bounded_python=result['bounded_python'],queries=result['queries'],input_identity=result['input_identity'],
        runtime_sha256=result['runtime_sha256'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime','build-manifest','hot','output'): parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--parameter-sources',type=Path)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--codes',nargs='+',default=['300164','000988','002565','300502'])
    args = parser.parse_args()
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if revision != args.expected_revision: raise ValueError('determinism acceptance revision differs')
    if args.output.exists() or args.hot.exists(): raise FileExistsError('determinism evidence paths must be new')
    args.hot.mkdir(parents=True)
    ledger_path = str(args.hot/'compute-ledger')
    def jobs(mode,threads,codes):
        return [(code,mode,str(args.hot),str(args.runtime),None if args.parameter_sources is None else str(args.parameter_sources),str(args.build_manifest),threads,ledger_path)
            for code in codes]
    sequential = [worker(value) for value in jobs('one-process-one-thread',1,args.codes)]
    with ProcessPoolExecutor(max_workers=2,mp_context=multiprocessing.get_context('spawn')) as pool:
        concurrent = list(pool.map(worker,jobs('two-processes-sixteen-threads',16,list(reversed(args.codes)))))
    reference = {row['code']:row['bits'] for row in sequential}
    inputs = {row['code']:row['input_identity'] for row in sequential}
    comparisons = [dict(code=row['code'],output_bytes_equal=row['bits'] == reference[row['code']],
        input_identity_equal=row['input_identity'] is not None and row['input_identity'] == inputs[row['code']],
        passed=row['bits'] == reference[row['code']] and row['input_identity'] is not None
            and row['input_identity'] == inputs[row['code']]) for row in concurrent]
    payload = dict(schema_version='pair-native-real-stock-determinism-v1',revision=revision,
        orders=[args.codes,list(reversed(args.codes))],processes=[1,2],threads=[1,16],
        comparisons=comparisons,passed=all(row['passed'] for row in comparisons),runs=sequential+concurrent,
        ledger=ResourceLedger(ledger_path,16,80*1024**3).snapshot(),raw_data_persisted=False,complete_day_receipt=False)
    args.output.write_text(json.dumps(payload,ensure_ascii=False,indent=2,default=encode)+'\n',encoding='utf-8')
    print(json.dumps(dict(passed=payload['passed'],comparisons=comparisons)),flush=True)
    if not payload['passed']: raise ValueError('native stock determinism failed')


if __name__ == '__main__': main()
