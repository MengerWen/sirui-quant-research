"""在真实同股输入上交替比较完整撤单价格关联组件。"""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
from types import SimpleNamespace
import time

import _bootstrap
from benchmark_pair_native_stock import run_szse, json_value
from algobench import algorithm_purpose_factors as purpose
from algobench.formal_array_native import ArrayNativeExecution, array_native_execution, load_array_library
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger


def identity(arrays):
    digest = hashlib.sha256()
    for array in arrays:
        digest.update(str(array.dtype).encode() + str(array.shape).encode() + array.tobytes())
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime', 'build-manifest', 'hot', 'output'):
        parser.add_argument('--'+name, required=True, type=Path)
    parser.add_argument('--parameter-sources', type=Path)
    parser.add_argument('--full-stock-check', action='store_true')
    for name in ('date', 'code', 'expected-revision'):
        parser.add_argument('--'+name, required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('cancel-price component revision differs')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True, exist_ok=False)
    native = load_array_library(str(args.build_manifest))
    reference = purpose._cancel_price_association
    records = []
    def capture(*arguments, **options):
        runs = []
        for trial in range(5):
            for mode in (('python', 'native') if trial % 2 == 0 else ('native', 'python')):
                settings = ArrayNativeExecution(mode == 'native', str(args.build_manifest), cancel_price=True)
                with array_native_execution(settings):
                    cpu, wall = time.process_time(), time.perf_counter()
                    result = reference(*arguments, **options)
                    cpu, wall = time.process_time()-cpu, time.perf_counter()-wall
                runs.append(dict(mode=mode, trial=trial, cpu_seconds=cpu,
                    wall_seconds=wall, sha256=identity(result)))
        if len({row['sha256'] for row in runs}) != 1:
            raise ValueError('cancel-price values, coverage or truncation bits differ')
        records.append(dict(rows=len(arguments[0]), events=len(arguments[1]), runs=runs,
            median_cpu={mode:statistics.median(row['cpu_seconds'] for row in runs if row['mode']==mode)
                for mode in ('python', 'native')}))
        return result
    if not args.full_stock_check:
        purpose._cancel_price_association = capture
    stock = SimpleNamespace(**vars(args), bounded_python=False, reference_only=not args.full_stock_check,
        counterfactual=False, profile_pair=False, native_array_cancel_price=True,
        native_array_build_manifest=args.build_manifest if args.full_stock_check else None)
    ledger = ResourceLedger(str(args.hot/'ledger'), 16, 80*1024**3)
    payload = dict(revision=revision, date=args.date, code=args.code, build=native.identity,
        components=records, raw_data_persisted=False, boundary_flips=[])
    try:
        with ledger.acquire(1, 28*1024**3, label='cancel-price-component-stock'):
            payload['stock'] = run_szse(stock, PairNativeExecution(), ledger)
        if args.full_stock_check and payload['stock']['formal_bit_identical'] is not True:
            raise ValueError('complete factor row bits differ')
        if not args.full_stock_check and not records:
            raise ValueError('stock did not exercise cancel-price component')
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        purpose._cancel_price_association = reference
        args.output.write_text(json.dumps(payload, default=json_value, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(code=args.code, components=records)), flush=True)


if __name__ == '__main__':
    main()
