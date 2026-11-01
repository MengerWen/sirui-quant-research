"""在当前解释器和继承环境的子进程中核验业务依赖与Parquet读取。"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

import _bootstrap
from algobench.formal_factor_runtime import inspect_runtime
from algobench.ml.artifacts import atomic_write_json


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request',type=Path,required=True)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--child',action='store_true')
    args=parser.parse_args(argv)
    request=json.loads(args.request.read_text(encoding='utf-8'))
    current=inspect_runtime(request)
    if args.child:
        print(json.dumps(current));return 0
    if args.output is None or args.output.exists():
        raise ValueError('业务环境验收必须提供新的输出路径')
    result=subprocess.run([sys.executable,str(Path(__file__).resolve()),'--request',str(args.request),'--child'],
        capture_output=True,text=True,encoding='utf-8',timeout=120,check=True)
    child=json.loads(result.stdout)
    if child!=current:
        raise ValueError('子进程未继承相同解释器、依赖或参考数据')
    document=dict(current,child_process_verified=True)
    from algobench.formal_model328_manifest import content_hash
    document['content_sha256']=content_hash({k:v for k,v in document.items() if k!='content_sha256'})
    atomic_write_json(args.output,document)
    print(json.dumps(dict(status='accepted',child_process_verified=True,l2_sql_calls=0,factor_computation_calls=0)))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
