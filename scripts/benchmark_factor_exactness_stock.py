"""在真实单股生命周期和事件表上交替比较完整 v1 精确身份。"""
import argparse
import json
from pathlib import Path
import statistics
import subprocess
from types import SimpleNamespace
import time

import _bootstrap
from benchmark_pair_native_stock import run_szse, json_value
from algobench import algorithm_purpose_factors as purpose
from algobench.formal_array_native import ArrayNativeExecution, array_native_execution
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_exactness_native import load_exact_object_library
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime', 'build-manifest', 'array-build-manifest', 'hot', 'output'):
        parser.add_argument('--'+name, required=True, type=Path)
    parser.add_argument('--parameter-sources', type=Path)
    parser.add_argument('--full-stock-check', action='store_true')
    for name in ('date', 'code', 'expected-revision'):
        parser.add_argument('--'+name, required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('exactness component revision differs')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True, exist_ok=False)
    native = load_exact_object_library(str(args.build_manifest))
    reference = purpose._cancel_price_association
    records = []
    def capture(lifecycle, events, **options):
        for name, frame in (('lifecycle', lifecycle), ('event_prestate', events)):
            runs = []
            diagnostics = []
            original_hashes = native.hashes
            for enabled in (False, True):
                with array_native_execution(ArrayNativeExecution(enabled, str(args.array_build_manifest),
                        object_hash_manifest=str(args.build_manifest))):
                    native.hashes = lambda series:original_hashes(series, diagnostic_sink=diagnostics.append)
                    try:
                        frame_exactness_identity(frame)
                    finally:
                        native.hashes = original_hashes
            for trial in range(5):
                for mode in (('python','native') if trial % 2 == 0 else ('native','python')):
                    settings = ArrayNativeExecution(mode=='native', str(args.array_build_manifest),
                        object_hash_manifest=str(args.build_manifest))
                    with array_native_execution(settings):
                        cpu,wall = time.process_time(),time.perf_counter()
                        result = frame_exactness_identity(frame)
                        cpu,wall = time.process_time()-cpu,time.perf_counter()-wall
                    runs.append(dict(mode=mode,trial=trial,cpu_seconds=cpu,wall_seconds=wall,identity=result))
            if len({json.dumps(row['identity'],sort_keys=True) for row in runs}) != 1:
                raise ValueError('full v1 frame identity differs')
            records.append(dict(table=name,rows=len(frame),columns=len(frame.columns),runs=runs,object_columns=diagnostics,
                warmup_calls_per_mode=1,
                median_cpu={mode:statistics.median(row['cpu_seconds'] for row in runs if row['mode']==mode)
                    for mode in ('python','native')}))
        return reference(lifecycle,events,**options)
    if not args.full_stock_check:
        purpose._cancel_price_association = capture
    stock = SimpleNamespace(**vars(args), bounded_python=False, reference_only=not args.full_stock_check,
        counterfactual=False, profile_pair=False, native_array_cancel_price=True,
        native_array_build_manifest=args.array_build_manifest if args.full_stock_check else None,
        native_object_hash_manifest=str(args.build_manifest))
    ledger = ResourceLedger(str(args.hot/'ledger'),16,80*1024**3)
    payload = dict(revision=revision,date=args.date,code=args.code,build=native.identity,
        components=records,raw_data_persisted=False,boundary_flips=[])
    try:
        with ledger.acquire(1,28*1024**3,label='exactness-component-stock'):
            payload['stock'] = run_szse(stock,PairNativeExecution(),ledger)
        if args.full_stock_check and payload['stock']['formal_bit_identical'] is not True:
            raise ValueError('complete factor row bits differ')
        if not args.full_stock_check and not records:
            raise ValueError('stock did not exercise exactness component')
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        purpose._cancel_price_association = reference
        args.output.write_text(json.dumps(payload,default=json_value,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(dict(code=args.code,components=[dict(table=r['table'],rows=r['rows'],median_cpu=r['median_cpu']) for r in records])),flush=True)


if __name__ == '__main__':
    main()
