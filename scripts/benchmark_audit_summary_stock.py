"""对照真实股票中响应赢家的分组审计摘要。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import _bootstrap
from _factor_component_benchmark import alternate_component
from benchmark_pair_native_stock import run_szse, json_value
from algobench import formal_response_audit as response, formal_raw_consensus_audit as audit
from algobench.formal_audit_summary_native import load_audit_summary_library
from algobench.formal_exactness import frame_exactness_identity
import pandas as pd
from algobench.formal_array_native import ArrayNativeExecution,array_native_execution
import math
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime', 'build-manifest', 'array-build-manifest', 'hot', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--parameter-sources', type=Path)
    parser.add_argument('--maximum-rows',type=int,default=128)
    for name in ('date', 'code', 'expected-revision'):
        parser.add_argument('--'+name, required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('audit summary component revision differs')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True, exist_ok=False)
    native = load_audit_summary_library(str(args.build_manifest))
    records = []
    reference = response._response_factor_side_summary
    def identity(value):
        return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
    def capture(frame,columns):
        def run(enabled):
            settings = ArrayNativeExecution(enabled,str(args.array_build_manifest),
                audit_summary_manifest=str(args.build_manifest),audit_summary_maximum_rows=args.maximum_rows)
            with array_native_execution(settings):
                return reference(frame,columns)
        measured = alternate_component(lambda:run(False),lambda:run(True),identity=identity)
        records.append(dict(component='complete_factor_side_summary',rows=len(frame),
            maximum_rows=args.maximum_rows,**measured))
        view=pd.DataFrame(frame,copy=False)
        indices=view.groupby(['factor_id','side_code'],sort=True,observed=True).indices
        seen=set()
        for positions in indices.values():
            key=int(math.log2(max(1,len(positions))))
            if key in seen:
                continue
            seen.add(key)
            values=view[columns[0]].to_numpy()[positions]
            measured=alternate_component(lambda:audit._value_summary_python(values),
                lambda:native.summary(values),identity=identity)
            records.append(dict(component='array_summary',rows=len(values),**measured))
        return run(False)
    response._response_factor_side_summary = capture
    stock = SimpleNamespace(**vars(args), bounded_python=False, reference_only=True,
        counterfactual=False, profile_pair=False)
    ledger = ResourceLedger(str(args.hot/'ledger'), 16, 80*1024**3)
    payload = dict(revision=revision, date=args.date, code=args.code, components=records,
        raw_data_persisted=False, boundary_flips=[], build=native.identity)
    try:
        with ledger.acquire(1, 28*1024**3, label='audit-summary-component-stock'):
            payload['stock'] = run_szse(stock, PairNativeExecution(), ledger)
        if not records:
            raise ValueError('stock did not use audit summary components')
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        response._response_factor_side_summary = reference
        args.output.write_text(json.dumps(payload, default=json_value, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(code=args.code, components=[{k:v for k,v in row.items() if k!='runs'}
        for row in records])), flush=True)


if __name__ == '__main__':
    main()
