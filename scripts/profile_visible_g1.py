"""逐股票策略持久保存阶段、成员和函数热点摘要。"""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import multiprocessing
import os
from pathlib import Path
import time

from visible_g1_audit_common import prepare,evaluate
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import save_receipt


def job(task):
    code,variant,profile,output,execution=task
    result=evaluate(code,variant,profile=profile,execution=execution)
    save_receipt(Path(output)/f'{code}-{variant}.json.gz',result)
    print(json.dumps(dict(code=code,variant=variant,status=result['status'],seconds=result['wall_seconds'],
        candidates=result['candidates'],top_members=sorted(result['member_seconds'].items(),key=lambda x:x[1],reverse=True)[:4])),flush=True)
    return dict(code=code,variant=variant,seconds=result['wall_seconds'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--codes',nargs='+',default=['301630','002001','002712'])
    p.add_argument('--variants',nargs='+',choices=['original','v1','v2'],default=['original','v1','v2'])
    p.add_argument('--profile-code',default='301630')
    p.add_argument('--workers',type=int,default=3,choices=range(1,17))
    p.add_argument('--execution',choices=('memory','stream'),default='memory')
    p.add_argument('--price-reference',type=Path,required=True)
    p.add_argument('--sample',type=Path,required=True)
    p.add_argument('--runtime-cache',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        p.error('requires wenjie')
    args.output.mkdir(parents=True,exist_ok=True)
    identity=prepare(args.codes,price_reference=args.price_reference,sample=args.sample,runtime_cache=args.runtime_cache)
    save_receipt(args.output/'inputs.json.gz',identity)
    tasks=[(c,v,c==args.profile_code and v=='v2',str(args.output),args.execution) for c in args.codes for v in args.variants
           if not (args.output/f'{c}-{v}.json.gz').exists()]
    start=time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=multiprocessing.get_context('fork')) as pool:
        futures=[pool.submit(job,t) for t in tasks]
        records=[f.result() for f in as_completed(futures)]
    save_receipt(args.output/'complete.json.gz',dict(identity=identity,records=records,wall_seconds=time.perf_counter()-start,status='complete'))


if __name__=='__main__':
    main()
