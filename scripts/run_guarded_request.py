"""按已记录的请求运行一个正式guard阶段，保存启动身份和退出状态。"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import _bootstrap
from algobench.durable_control import durable_json


ROOT = Path(__file__).resolve().parents[1]


def checked_request(path, root=None):
    root = ROOT if root is None else root
    raw = Path(path).read_bytes()
    request = json.loads(raw)
    command = request['command']
    if (not isinstance(command,list) or len(command) < 4
            or command[1] != str(root/'scripts/run_guarded.py') or command.count('--') != 1):
        raise ValueError('阶段必须使用仓库正式guard入口')
    split = command.index('--')
    options = command[:split]
    slots = request.get('cpu_slots', 16)
    if type(slots) is not int or not 1 <= slots <= 16:
        raise ValueError('正式阶段共享CPU槽必须是1至16的整数')
    required = {'--memory-max':'100G','--memory-swap-max':'0','--cpu-quota':f'{slots * 100}%',
        '--trading-window':'freeze','--lock-name':'heavy_task','--watchdog-check-interval':'30'}
    for flag, value in required.items():
        if options.count(flag) != 1 or options[options.index(flag)+1] != value:
            raise ValueError('正式阶段guard资源或交易窗口配置不一致')
    if '--watchdog-cpu-progress' not in options:
        raise ValueError('正式阶段需要进展监控')
    business = command[split+1:]
    if len(business) < 2 or business[1] in ('-c','-m'):
        raise ValueError('业务阶段必须调用已提交的脚本入口')
    entry = Path(business[1]).resolve()
    if entry.parent != (root/'scripts').resolve() or entry.suffix != '.py' or not entry.is_file():
        raise ValueError('业务阶段脚本不在正式仓库中')
    return request, hashlib.sha256(raw).hexdigest()


def execute(path):
    request, digest = checked_request(path)
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if (revision != request['execution_revision']
            or subprocess.check_output(['git','branch','--show-current'],cwd=ROOT,text=True).strip() != 'main'
            or subprocess.check_output(['git','status','--porcelain=v1','--untracked-files=all'],cwd=ROOT,text=True)):
        raise ValueError('正式阶段需要干净的已发布main执行版本')
    launch_path = Path(request['launch_path'])
    exit_path = Path(request['exit_path'])
    if launch_path.exists() or exit_path.exists():
        raise ValueError('每轮阶段必须使用独立启动和退出路径')
    launch = {**request,'request_sha256':digest,'supervisor_pid':os.getpid(),
        'utc':datetime.datetime.now(datetime.timezone.utc).isoformat()}
    durable_json(launch_path,launch)
    environment = {**os.environ,**request.get('environment',{})}
    try:
        result = subprocess.run(request['command'],cwd=ROOT,env=environment,stdin=subprocess.DEVNULL)
        code, error = result.returncode, None
    except BaseException as exception:
        code, error = 1, dict(type=type(exception).__name__,message=str(exception))
    durable_json(exit_path,dict(exit_codes=[code],error=error,request_sha256=digest,
        utc=datetime.datetime.now(datetime.timezone.utc).isoformat()))
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request',type=Path,required=True)
    parser.add_argument('--detach',action='store_true')
    args = parser.parse_args(argv)
    request, digest = checked_request(args.request)
    if args.detach:
        log = Path(request['log'])
        log.parent.mkdir(parents=True,exist_ok=True)
        with log.open('x') as stream:
            child = subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--request',str(args.request)],
                cwd=ROOT,stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
        durable_json(Path(request['launch_path']).with_suffix('.supervisor.json'),
            dict(pid=child.pid,request_sha256=digest,request=str(args.request),log=str(log)))
        print(json.dumps(dict(pid=child.pid,request=str(args.request),log=str(log))))
        return 0
    return execute(args.request)


if __name__ == '__main__':
    raise SystemExit(main())
