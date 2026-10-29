"""对照真实股票调用的完整多列方向归约。"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
from types import SimpleNamespace

import numpy as np
import _bootstrap
from _factor_component_benchmark import alternate_component
from benchmark_pair_native_stock import run_szse,json_value
from algobench import formal_aggregation as aggregation
from algobench.formal_directional_native import load_directional_library
from algobench.formal_pair_native import PairNativeExecution
from snapshot.resource_ledger import ResourceLedger


def identity(value):
    digest=hashlib.sha256(struct.pack('<d',value.denominator))
    for name in ('buy','sell','total','net','absnet'):
        array=getattr(value,name)
        digest.update(name.encode()+str(array.dtype).encode()+array.tobytes())
    return digest.hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('runtime','build-manifest','array-build-manifest','hot','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    for name in ('parameter-sources','object-hash-manifest','lifecycle-children-manifest','trade-payload-manifest','event-identity-manifest'):
        parser.add_argument('--'+name,type=Path)
    parser.add_argument('--full-stock-check',action='store_true')
    parser.add_argument('--minimum-c-cells',type=int,default=7983962)
    parser.add_argument('--minimum-f-rows',type=int,default=8847)
    parser.add_argument('--f-columns',type=int,default=7)
    for name in ('date','code','expected-revision'):parser.add_argument('--'+name,required=True)
    args=parser.parse_args()
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    if revision!=args.expected_revision:raise ValueError('directional component revision differs')
    if args.output.exists():raise FileExistsError(args.output)
    args.hot.mkdir(parents=True,exist_ok=False)
    native=load_directional_library(str(args.build_manifest))
    reference=aggregation._reduce_count_directional_matrix_reference
    records=[]
    def capture(context,contributions,**options):
        matrix=np.asarray(contributions)
        if options.get('preserve_column_sum_order',False) or matrix.ndim!=2 or matrix.shape[1]<=1:
            return reference(context,contributions,**options)
        measured=alternate_component(lambda:reference(context,contributions,**options),
            lambda:native.reduce(context,contributions,**options),identity=identity)
        records.append(dict(rows=len(matrix),columns=matrix.shape[1],strides=matrix.strides,
            c_contiguous=bool(matrix.flags.c_contiguous),f_contiguous=bool(matrix.flags.f_contiguous),**measured))
        return reference(context,contributions,**options)
    if not args.full_stock_check:aggregation._reduce_count_directional_matrix_reference=capture
    stock=SimpleNamespace(**vars(args),bounded_python=False,reference_only=not args.full_stock_check,
        counterfactual=False,profile_pair=False,native_array_cancel_price=True,
        native_array_build_manifest=args.array_build_manifest if args.full_stock_check else None,
        native_object_hash_manifest=str(args.object_hash_manifest) if args.object_hash_manifest else None,
        native_lifecycle_children_manifest=str(args.lifecycle_children_manifest) if args.lifecycle_children_manifest else None,
        native_directional_manifest=str(args.build_manifest),native_directional_minimum_c_cells=args.minimum_c_cells,
        native_directional_minimum_f_rows=args.minimum_f_rows,native_directional_f_columns=args.f_columns,
        native_trade_payload_manifest=str(args.trade_payload_manifest) if args.trade_payload_manifest else None,
        native_trade_execution_minimum_events=9857,native_trade_aggressive_minimum_orders=5000,
        native_event_identity_manifest=str(args.event_identity_manifest) if args.event_identity_manifest else None,
        native_event_identity_minimum_groups=154302,native_object_numeric_sequence_minimum_rows=30864)
    ledger=ResourceLedger(str(args.hot/'ledger'),16,80*1024**3)
    payload=dict(revision=revision,date=args.date,code=args.code,build=native.identity,
        components=records,raw_data_persisted=False,boundary_flips=[])
    try:
        with ledger.acquire(1,28*1024**3,label='directional-component-stock'):
            payload['stock']=run_szse(stock,PairNativeExecution(),ledger)
        if args.full_stock_check and payload['stock']['formal_bit_identical'] is not True:
            raise ValueError('complete factor row bits differ')
        if not args.full_stock_check and not records:raise ValueError('stock did not use a multicolumn directional reducer')
    except BaseException as error:
        payload['error']=repr(error)
        raise
    finally:
        aggregation._reduce_count_directional_matrix_reference=reference
        args.output.write_text(json.dumps(payload,default=json_value,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(dict(code=args.code,components=[{k:v for k,v in row.items() if k!='runs'} for row in records])),flush=True)


if __name__=='__main__':main()
