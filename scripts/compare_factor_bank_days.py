"""用公共完整日对照检查两个已签收批次中的同一交易日。"""
import argparse
from dataclasses import asdict
from functools import partial
import json
from pathlib import Path

import _bootstrap
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_factor_performance_contract import compare_complete_days
from algobench.ml.artifacts import atomic_write_json
from build_factor_result_collection import collection_store
from build_szse_model328_performance_gate import read_reference,scientific_audits


def accepted_sample(item, *, day, exchange, hot_root):
    reference = dict(item['acceptance'])
    if item.get('object_publication'):
        reference.setdefault('object_publication', item['object_publication'])
    acceptance=read_reference(reference)
    if (acceptance.get('status')!='accepted' or day not in acceptance['canonical_dates']
            or acceptance['output_root']!=item['root']):
        raise ValueError('完整日对照需要同一日期的正式签收批次')
    store=collection_store(item,exchange=exchange,hot_root=hot_root)
    receipt=store.load(day,'model328')
    if receipt is None:
        raise ValueError('完整日对照缺少合并签收')
    return dict(date=day,columns=[row['model_column'] for row in store.manifest['features']],
        artifacts=receipt['artifacts'],output_root=str(store.root),identity=store.identity,
        **(dict(object_publication=asdict(store.publisher)) if store.publisher else {}))


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('request','output','hot-root'):
        parser.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args(argv)
    if args.output.exists():raise ValueError('对照凭证必须使用新路径')
    request=json.loads(args.request.read_text())
    if len(request['banks'])!=2:raise ValueError('完整日对照需要两个批次')
    samples=[accepted_sample(row,day=request['date'],exchange=request['exchange'],hot_root=args.hot_root)
        for row in request['banks']]
    if samples[0]['identity']['scientific_identity']!=samples[1]['identity']['scientific_identity']:
        raise ValueError('完整日对照的冻结科学身份不同')
    comparison=compare_complete_days(*samples,
        old_evidence=partial(scientific_audits,audit_frame_identity=frame_exactness_identity,
            retained_exactness=True))
    atomic_write_json(args.output,dict(schema_version='accepted-factor-day-comparison-v1',
        status='accepted',date=request['date'],banks=request['banks'],comparison=comparison,
        factor_computation_calls=0))
    print(json.dumps(comparison))
    return 0


if __name__=='__main__':raise SystemExit(main())
