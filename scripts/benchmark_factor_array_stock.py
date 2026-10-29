"""在同一真实股票输入上交替对照完整最大值审计组件。"""
from __future__ import annotations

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
from algobench import formal_raw_consensus_audit as audit
from algobench.formal_array_native import load_array_library
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger


def identity(value, evidence):
    digest = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode())
    for frame in evidence:
        for name, array in frame.items():
            digest.update(name.encode()+str(array.dtype).encode()+array.tobytes())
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
    revision = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('component revision differs from the published target')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True, exist_ok=False)
    native = load_array_library(str(args.build_manifest))
    reference, primitive = audit.maximum_audit, audit._maximum_primitives
    records = []
    def capture(*arguments, **options):
        rows = []
        group = dict(rows=len(arguments[0]), members=list(arguments[1]), runs=rows)
        records.append(group)
        for trial in range(5):
            modes = ('python','native') if trial % 2 == 0 else ('native','python')
            for mode in modes:
                audit._maximum_primitives = primitive if mode == 'python' else native.maximum_primitives
                evidence = []
                started, wall = time.process_time(), time.perf_counter()
                result = reference(*arguments, **{**options,'evidence_sink':evidence.append})
                cpu_seconds, wall_seconds = time.process_time()-started, time.perf_counter()-wall
                rows.append(dict(mode=mode,trial=trial,cpu_seconds=cpu_seconds,
                    wall_seconds=wall_seconds,sha256=identity(result,evidence)))
        audit._maximum_primitives = primitive
        if len({row['sha256'] for row in rows}) != 1:
            raise ValueError('complete maximum audit bytes or discrete choices differ')
        group['median_cpu'] = {mode:statistics.median(row['cpu_seconds'] for row in rows if row['mode']==mode) for mode in ('python','native')}
        group['cpu_range'] = {mode:[min(row['cpu_seconds'] for row in rows if row['mode']==mode),max(row['cpu_seconds'] for row in rows if row['mode']==mode)] for mode in ('python','native')}
        return reference(*arguments, **options)
    if not args.full_stock_check:
        audit.maximum_audit = capture
    stock = SimpleNamespace(**vars(args), bounded_python=False,reference_only=True,
        counterfactual=False,profile_pair=False)
    if args.full_stock_check:
        stock.reference_only = False
        stock.native_array_build_manifest = args.build_manifest
    ledger = ResourceLedger(str(args.hot/'ledger'),16,80*1024**3)
    payload = dict(revision=revision,date=args.date,code=args.code,build=native.identity,
        components=records,boundary_flips=[],raw_data_persisted=False)
    try:
        with ledger.acquire(1,28*1024**3,label='array-component-stock'):
            payload['stock'] = run_szse(stock,PairNativeExecution(),ledger)
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        audit.maximum_audit, audit._maximum_primitives = reference, primitive
        args.output.write_text(json.dumps(payload,default=json_value,ensure_ascii=False,indent=2),encoding='utf-8')
    if args.full_stock_check and payload['stock']['formal_bit_identical'] is not True:
        raise ValueError('complete formal factor row bytes differ')
    if not records and not args.full_stock_check:
        raise ValueError('production stock did not exercise maximum audit')
    print(json.dumps(dict(code=args.code,components=[dict(rows=row['rows'],members=len(row['members']),median_cpu=row['median_cpu'],cpu_range=row['cpu_range']) for row in records])),flush=True)


if __name__ == '__main__':
    main()
