"""对照真实股票中单股前态准备边界的真实线程CPU分布。"""
import argparse
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import _bootstrap
from benchmark_pair_native_stock import run_szse, json_value
from algobench import event_prestate_accel as accel, formal_exactness as exactness
import time
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime', 'hot', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--parameter-sources', type=Path)
    for name in ('date', 'code', 'expected-revision'):
        parser.add_argument('--'+name, required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('prestate component revision differs')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True, exist_ok=False)
    accel.prepare_event_prestate_kernel()
    reference = accel.build_event_prestate_accelerated
    records=[]
    def capture(windows,events,**options):
        # 同一输入先预热一次，排除首次 Numba 载入和字典缓存准备。
        warmup=reference(windows,events,**options)
        del warmup
        phases={}
        stack=[dict(children=0.)]
        originals={}
        boundaries=[(accel,name) for name in ('_prepare_inputs','_prepare_episodes','_compiled_replay',
            '_materialize','_topn_lists','_attach_post_state','attach_replay_metadata')]
        boundaries += [(exactness,name) for name in ('numeric_sequence_column_hashes',
            'constant_string_column_hashes','dictionary_string_column_hashes')]
        for module,name in boundaries:
            original=getattr(module,name)
            originals[(module,name)]=original
            def boundary(*args,name=name,original=original,**kwargs):
                frame=dict(children=0.)
                stack.append(frame)
                started=time.thread_time()
                try:
                    return original(*args,**kwargs)
                finally:
                    cpu=time.thread_time()-started
                    stack.pop()
                    stack[-1]['children']+=cpu
                    row=phases.setdefault(name,dict(calls=0,cpu_seconds=0.,exclusive_cpu_seconds=0.))
                    row['calls']+=1;row['cpu_seconds']+=cpu
                    row['exclusive_cpu_seconds']+=cpu-frame['children']
            setattr(module,name,boundary)
        started,wall=time.thread_time(),time.perf_counter()
        try:
            result=reference(windows,events,**options)
            cpu,wall=time.thread_time()-started,time.perf_counter()-wall
            records.append(dict(input_rows=len(events),output_rows=None if result is None else len(result),
                thread_cpu_seconds=cpu,wall_seconds=wall,warmup_calls=1,parent_exclusive_cpu_seconds=cpu-stack[0]['children'],
                phases=phases))
            return result
        finally:
            for (module,name),original in originals.items():setattr(module,name,original)
    accel.build_event_prestate_accelerated=capture
    stock = SimpleNamespace(**vars(args), bounded_python=False, reference_only=True,
        counterfactual=False, profile_pair=False)
    ledger = ResourceLedger(str(args.hot/'ledger'), 16, 80*1024**3)
    payload = dict(revision=revision, date=args.date, code=args.code, components=records,
        raw_data_persisted=False, boundary_flips=[], method="function_boundary_thread_time_single_stock")
    try:
        with ledger.acquire(1, 28*1024**3, label='prestate-component-stock'):
            payload['stock'] = run_szse(stock, PairNativeExecution(), ledger)
        if not records:
            raise ValueError('stock did not use prestate components')
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        accel.build_event_prestate_accelerated = reference
        args.output.write_text(json.dumps(payload, default=json_value, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(code=args.code, components=[{k:v for k,v in row.items() if k!='runs'}
        for row in records])), flush=True)


if __name__ == '__main__':
    main()
