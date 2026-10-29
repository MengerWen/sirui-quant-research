"""对照真实股票中命中的清洁账本子事件物化组件。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import _bootstrap
from _factor_component_benchmark import alternate_component
from benchmark_pair_native_stock import run_szse,json_value
from algobench import formal_lifecycle_accel as lifecycle
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_lifecycle_children_native import load_lifecycle_children_library
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger
import pandas as pd


def child_identity(pair):
    frame=pd.DataFrame({name:pd.Series(value,dtype=object) for name,value in zip(('trades','cancels'),pair,strict=True)})
    keys=hashlib.sha256()
    for column in pair:
        for events in column:
            for event in events:
                keys.update(json.dumps(list(event),separators=(',',':')).encode())
    return dict(frame=frame_exactness_identity(frame),key_order_sha256=keys.hexdigest())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('runtime','build-manifest','array-build-manifest','hot','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--parameter-sources',type=Path)
    parser.add_argument('--full-stock-check',action='store_true')
    parser.add_argument('--object-hash-manifest',type=Path)
    parser.add_argument('--calls-per-trial',type=int,choices=(1,5),default=1)
    for name in ('date','code','expected-revision'):
        parser.add_argument('--'+name,required=True)
    args=parser.parse_args()
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('lifecycle child component revision differs')
    if args.output.exists():
        raise FileExistsError(args.output)
    args.hot.mkdir(parents=True,exist_ok=False)
    native=load_lifecycle_children_library(str(args.build_manifest))
    reference=lifecycle.materialize_lifecycle_children
    records=[]
    def capture(**arguments):
        result=alternate_component(lambda:lifecycle.materialize_lifecycle_children_python(**arguments),
            lambda:native.materialize(**arguments),identity=child_identity,calls_per_trial=args.calls_per_trial)
        records.append(dict(selected_orders=arguments['selected_count'],trade_rows=len(arguments['trade_pos']),
            cancel_rows=len(arguments['cancel_pos']),**result))
        return lifecycle.materialize_lifecycle_children_python(**arguments)
    if not args.full_stock_check:
        lifecycle.materialize_lifecycle_children=capture
    stock=SimpleNamespace(**vars(args),bounded_python=False,reference_only=not args.full_stock_check,
        counterfactual=False,profile_pair=False,native_array_cancel_price=True,
        native_array_build_manifest=args.array_build_manifest if args.full_stock_check else None,
        native_object_hash_manifest=str(args.object_hash_manifest) if args.object_hash_manifest else None,
        native_lifecycle_children_manifest=str(args.build_manifest))
    ledger=ResourceLedger(str(args.hot/'ledger'),16,80*1024**3)
    payload=dict(revision=revision,date=args.date,code=args.code,build=native.identity,
        components=records,raw_data_persisted=False,boundary_flips=[])
    try:
        with ledger.acquire(1,28*1024**3,label='lifecycle-children-component-stock'):
            payload['stock']=run_szse(stock,PairNativeExecution(),ledger)
        if args.full_stock_check and payload['stock']['formal_bit_identical'] is not True:
            raise ValueError('complete factor row bits differ')
        if not args.full_stock_check and not records:
            raise ValueError('stock did not use the clean-lifecycle child materializer')
    except BaseException as error:
        payload['error']=repr(error)
        raise
    finally:
        lifecycle.materialize_lifecycle_children=reference
        args.output.write_text(json.dumps(payload,default=json_value,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(dict(code=args.code,components=[{k:v for k,v in row.items() if k!='runs'} for row in records])),flush=True)


if __name__ == '__main__':
    main()
