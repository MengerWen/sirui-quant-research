"""对照真实股票中成交事件数组准备与主动成交摘要。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import _bootstrap
from _factor_component_benchmark import alternate_component
from benchmark_pair_native_stock import run_szse, json_value
from algobench import formal_scorers as scorers, formal_chains as chains
from algobench.formal_trade_payload_native import load_trade_payload_library
from algobench.formal_exactness import frame_exactness_identity
import pandas as pd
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
        raise ValueError('trade payload component revision differs')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True, exist_ok=False)
    native = load_trade_payload_library(str(args.build_manifest))
    records = []
    references = ((scorers,'_native_execution_event_arrays',scorers._native_execution_event_arrays_python,
        native.execution_arrays), (chains,'_aggressive_trade_summaries',chains._aggressive_trade_summaries_python,
        native.aggressive_summaries))
    def identity(value):
        if value is None:
            return 'null'
        digest = hashlib.sha256()
        for field in value:
            if hasattr(field,'tobytes'):
                digest.update(str(field.dtype).encode()+field.tobytes())
            else:
                digest.update(json.dumps(frame_exactness_identity(pd.DataFrame(dict(cells=field))),
                    sort_keys=True).encode())
        return digest.hexdigest()
    originals = []
    for module,name,reference,implementation in references:
        originals.append((module,name,getattr(module,name)))
        def capture(value,reference=reference,implementation=implementation,name=name):
            result = implementation(value)
            supported = result is not None
            del result
            def run_native():
                result = implementation(value)
                return reference(value) if result is None else result
            measured = alternate_component(lambda:reference(value),run_native,identity=identity)
            records.append(dict(function=name,rows=len(value),native_supported=supported,**measured))
            return reference(value)
        setattr(module,name,capture)
    stock = SimpleNamespace(**vars(args), bounded_python=False, reference_only=True,
        counterfactual=False, profile_pair=False)
    ledger = ResourceLedger(str(args.hot/'ledger'), 16, 80*1024**3)
    payload = dict(revision=revision, date=args.date, code=args.code, components=records,
        raw_data_persisted=False, boundary_flips=[], build=native.identity)
    try:
        with ledger.acquire(1, 28*1024**3, label='trade-payload-component-stock'):
            payload['stock'] = run_szse(stock, PairNativeExecution(), ledger)
        if not records:
            raise ValueError('stock did not use trade payload components')
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        for module,name,original in originals:
            setattr(module,name,original)
        args.output.write_text(json.dumps(payload, default=json_value, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(code=args.code, components=[{k:v for k,v in row.items() if k!='runs'}
        for row in records])), flush=True)


if __name__ == '__main__':
    main()
