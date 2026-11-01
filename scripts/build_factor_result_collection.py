"""用已验收批次生成不可变的沪深结果集合索引，不复制面板。"""
import argparse
import json
from pathlib import Path

import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.formal_factor_collection import FactorCollection,open_collection
from algobench.formal_factor_run_schedule import ReceiptStore
from algobench.ml.artifacts import atomic_write_json


def collection_store(item,*,exchange,hot_root):
    if exchange=='XSHE':
        from algobench.formal_corrected344_manifest import load_corrected344_manifest,CURRENT_METHOD_SCOPE
        manifest=load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    elif exchange=='XSHG':
        from algobench.formal_sse_production import production_manifest
        manifest=production_manifest()
    else:raise ValueError('结果集合必须指定沪深交易所')
    root=Path(item['root'])
    publisher=ObjectPublication(**item['object_publication']) if item.get('object_publication') else None
    identity=(publisher.read_json(root/'run_identity.json') if publisher else
        json.loads((root/'run_identity.json').read_text(encoding='utf-8')))
    return ReceiptStore(root,Path(hot_root)/item.get('identity_sha256','new'),identity,manifest,publisher=publisher)


def load_collection(path,*,hot_root):
    document=json.loads(Path(path).read_text(encoding='utf-8'))
    return open_collection(document,store_loader=lambda item:collection_store(item,exchange=document['exchange'],hot_root=hot_root))


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--hot-root',type=Path,required=True)
    args=parser.parse_args(argv)
    if args.output.exists():raise ValueError('结果集合索引必须使用新路径')
    request=json.loads(args.request.read_text(encoding='utf-8'))
    banks=[]
    if request.get('extend'):
        previous=load_collection(request['extend'],hot_root=args.hot_root)
        if previous.exchange!=request['exchange']:raise ValueError('新增批次交易所与原集合不同')
        banks.extend(previous.banks)
    for item in request['banks']:
        store=collection_store(item,exchange=request['exchange'],hot_root=args.hot_root)
        banks.append(dict(store=store,dates=item['dates'],acceptance=item['acceptance']))
    collection=FactorCollection(banks,exchange=request['exchange'])
    atomic_write_json(args.output,collection.index())
    print(json.dumps(dict(dates=len(collection.dates),columns=len(collection.columns),copied_panel_bytes=0)))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
