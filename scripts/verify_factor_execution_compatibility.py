"""复用完整样本及科学审计生成跨版本执行兼容凭证；不计算因子。"""
import argparse
import json
from functools import partial
from pathlib import Path

import _bootstrap
from algobench.formal_factor_execution_compatibility import certify_comparison
from algobench.formal_factor_performance_contract import compare_complete_days
from algobench.ml.artifacts import atomic_write_json
from algobench.formal_exactness import frame_exactness_identity
from build_szse_model328_performance_gate import read_reference, scientific_audits


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-reference',type=Path,required=True)
    parser.add_argument('--target-reference',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    references=[json.loads(path.read_text(encoding='utf-8')) for path in (args.source_reference,args.target_reference)]
    source,target=map(read_reference,references)
    comparison=compare_complete_days(source,target,
        old_evidence=partial(scientific_audits,audit_frame_identity=frame_exactness_identity))
    result=certify_comparison(source,target,comparison,source_reference=references[0],target_reference=references[1])
    if args.output.exists():
        raise ValueError('执行兼容凭证必须使用新路径')
    atomic_write_json(args.output,result)
    print(json.dumps(dict(status='accepted',source_revision=result['source_revision'],
        target_revision=result['target_revision'],factor_computation_calls=0)))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
