"""对照真实股票中事件分组触发订单身份。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import _bootstrap
from _factor_component_benchmark import alternate_component
from benchmark_pair_native_stock import run_szse, json_value
from algobench import formal_impacts as impacts
from algobench.formal_event_identity_native import load_event_identity_library
from algobench.formal_exactness import frame_exactness_identity
import pandas as pd
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime', 'build-manifest', 'array-build-manifest', 'hot', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--parameter-sources', type=Path)
    parser.add_argument('--calls-per-trial',type=int,default=1)
    for name in ('date', 'code', 'expected-revision'):
        parser.add_argument('--'+name, required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('event identity component revision differs')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True, exist_ok=False)
    native = load_event_identity_library(str(args.build_manifest))
    records = []
    reference = impacts._grouped_trigger_order_ids_python
    def identity(value):
        return frame_exactness_identity(pd.DataFrame(dict(ids=value)))
    def capture(ids,starts,stops):
        measured = alternate_component(lambda:reference(ids,starts,stops),
            lambda:native.grouped_order_ids(ids,starts,stops),identity=identity,calls_per_trial=args.calls_per_trial)
        records.append(dict(rows=len(ids),groups=len(starts),**measured))
        return reference(ids,starts,stops)
    impacts._grouped_trigger_order_ids = capture
    stock = SimpleNamespace(**vars(args), bounded_python=False, reference_only=True,
        counterfactual=False, profile_pair=False)
    ledger = ResourceLedger(str(args.hot/'ledger'), 16, 80*1024**3)
    payload = dict(revision=revision, date=args.date, code=args.code, components=records,
        raw_data_persisted=False, boundary_flips=[], build=native.identity)
    try:
        with ledger.acquire(1, 28*1024**3, label='event-identity-component-stock'):
            payload['stock'] = run_szse(stock, PairNativeExecution(), ledger)
        if not records:
            raise ValueError('stock did not use event identity components')
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        impacts._grouped_trigger_order_ids = reference
        args.output.write_text(json.dumps(payload, default=json_value, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(code=args.code, components=[{k:v for k,v in row.items() if k!='runs'}
        for row in records])), flush=True)


if __name__ == '__main__':
    main()
