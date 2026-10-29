"""对照真实股票中数值序列单元格的完整规范化哈希。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import _bootstrap
from _factor_component_benchmark import alternate_component
from benchmark_pair_native_stock import run_szse, json_value
from algobench import formal_exactness as exactness
from algobench.formal_exactness_native import load_exact_object_library
from algobench.formal_exactness import frame_exactness_identity
import pandas as pd
import time
import numpy as np
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime', 'build-manifest', 'array-build-manifest', 'hot', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--parameter-sources', type=Path)
    for name in ('date', 'code', 'expected-revision'):
        parser.add_argument('--'+name, required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('sequence exactness component revision differs')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True, exist_ok=False)
    native = load_exact_object_library(str(args.build_manifest))
    records = []
    reference = exactness._plain_numeric_sequence_column_hashes
    seen = set()
    def capture(series):
        result = reference(series)
        key = str(series.name)
        if result is not None and len(series) >= 128 and key not in seen and len(seen) < 10:
            seen.add(key)
            measured = alternate_component(lambda:reference(series),lambda:native.hashes(series),
                identity=lambda value:hashlib.sha256(value.tobytes()).hexdigest())
            from algobench import formal_numeric_cell_hash as cells
            if not cells.prepare_numeric_cell_hash_kernel():
                raise ValueError('compiled sequence hash prerequisite is unavailable')
            original = cells._sequence_hashes
            nested = []
            def kernel(*args,**kwargs):
                started = time.process_time()
                try:
                    return original(*args,**kwargs)
                finally:
                    nested.append(time.process_time()-started)
            cells._sequence_hashes = kernel
            try:
                started = time.process_time()
                reference(series)
                total = time.process_time()-started
            finally:
                cells._sequence_hashes = original
            records.append(dict(column=key,rows=len(series),kernel_diagnostic=dict(
                total_cpu_seconds=total,compiled_kernel_cpu_seconds=sum(nested),compiled_kernel_calls=len(nested),
                other_preparation_cpu_seconds=total-sum(nested),included_in_alternating_timing=False),**measured))
        return result
    exactness._plain_numeric_sequence_column_hashes = capture
    stock = SimpleNamespace(**vars(args), bounded_python=False, reference_only=True,
        counterfactual=False, profile_pair=False)
    ledger = ResourceLedger(str(args.hot/'ledger'), 16, 80*1024**3)
    payload = dict(revision=revision, date=args.date, code=args.code, components=records,
        raw_data_persisted=False, boundary_flips=[], build=native.identity)
    try:
        with ledger.acquire(1, 28*1024**3, label='sequence-exactness-component-stock'):
            payload['stock'] = run_szse(stock, PairNativeExecution(), ledger)
        payload['component_exercised'] = bool(records)
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        exactness._plain_numeric_sequence_column_hashes = reference
        args.output.write_text(json.dumps(payload, default=json_value, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(code=args.code, components=[{k:v for k,v in row.items() if k!='runs'}
        for row in records])), flush=True)


if __name__ == '__main__':
    main()
