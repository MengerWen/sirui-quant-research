"""对照真实股票中字符串列的规范化和最终逐单元格哈希。"""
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
from algobench.formal_exactness_native import native_string_column_hashes
from algobench.formal_numeric_hash import hash_array
from algobench.formal_array_native import ArrayNativeExecution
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
        raise ValueError('string exactness component revision differs')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True, exist_ok=False)
    settings = ArrayNativeExecution(True, str(args.array_build_manifest),
        object_hash_manifest=str(args.build_manifest), object_string_minimum_uniques=2048)
    reference = exactness._hashable_series
    records, seen = [], set()
    def capture(series):
        parts = exactness._string_hash_parts(series)
        if parts is not None:
            key = (str(series.name), str(series.dtype), len(parts[3]) >= 2048)
            if key not in seen and (len(parts[3]) >= 2048 or len(records) < 4):
                seen.add(key)
                measured = alternate_component(lambda: hash_array(reference(series)._values),
                    lambda: native_string_column_hashes(series, settings),
                    identity=lambda value: hashlib.sha256(value.tobytes()).hexdigest())
                records.append(dict(column=str(series.name), dtype=str(series.dtype), rows=len(series),
                    unique_values=len(parts[3]), **measured))
        return reference(series)
    exactness._hashable_series = capture
    stock = SimpleNamespace(**vars(args), bounded_python=False, reference_only=True,
        counterfactual=False, profile_pair=False)
    ledger = ResourceLedger(str(args.hot/'ledger'), 16, 80*1024**3)
    payload = dict(revision=revision, date=args.date, code=args.code, components=records,
        raw_data_persisted=False, boundary_flips=[])
    try:
        with ledger.acquire(1, 28*1024**3, label='string-exactness-component-stock'):
            payload['stock'] = run_szse(stock, PairNativeExecution(), ledger)
        if not records:
            raise ValueError('stock did not use string identities')
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        exactness._hashable_series = reference
        args.output.write_text(json.dumps(payload, default=json_value, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(code=args.code, components=[{k:v for k,v in row.items() if k!='runs'}
        for row in records])), flush=True)


if __name__ == '__main__':
    main()
