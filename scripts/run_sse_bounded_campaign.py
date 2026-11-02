"""按固定请求串行运行最多四日的正式进程，逐日签收后才推进。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

import _bootstrap
from algobench.durable_control import durable_json
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES
import run_guarded_request as guarded
import run_sse_public340_factor_production as production


def checked_plan(path):
    raw=Path(path).read_bytes()
    plan=json.loads(raw)
    pending=production.dates(plan['dates'],formal=True)
    requests=[];combined=[];identities=set()
    for path in plan['requests']:
        request,digest=guarded.checked_request(path)
        command=request['command'];business=command[command.index('--')+1:]
        if Path(business[1]).resolve()!=production.ROOT/'scripts/run_sse_public340_factor_production.py':
            raise ValueError('有界接续只能调用正式沪市生产入口')
        args=production.parser().parse_args(business[2:])
        selected=production.selected_dates(args)
        if (args.command!='run' or not args.formal_production or args.skip_date
                or len(selected)>4 or args.expected_revision!=plan['execution_revision']
                or request['execution_revision']!=plan['execution_revision']
                or str(args.control)!=plan['control'] or str(args.hot)!=plan['hot']
                or str(args.output)!=plan['output']):
            raise ValueError('有界请求的版本、目录或四日上限不一致')
        for key in ('launch_path','exit_path','log'):
            target=str(Path(request[key]).resolve())
            if target in identities:raise ValueError('有界请求的控制路径重复')
            identities.add(target)
        combined.extend(selected)
        requests.append((Path(path),request,digest,list(selected)))
    if combined!=list(pending):raise ValueError('有界请求必须按序完整覆盖待算日且无重叠')
    return plan,hashlib.sha256(raw).hexdigest(),requests


def verify_dates(store,days):
    for day in days:
        for source in (*SOURCES,'model328'):
            if store.load(day,source) is None:raise ValueError('子批次缺少完整签收：'+day+'/'+source)


def execute_requests(plan,digest,requests,store,*,execute=guarded.execute):
    root=Path(plan['controller']);accepted=[]
    root.mkdir(parents=True,exist_ok=True)
    prior=root/'identity.json'
    if prior.exists() and json.loads(prior.read_bytes())['plan_sha256']!=digest:
        raise ValueError('控制器恢复计划身份改变')
    durable_json(prior,dict(plan_sha256=digest,execution_revision=plan['execution_revision']))
    for path,request,request_sha,days in requests:
        exit_path=Path(request['exit_path'])
        if exit_path.exists():
            exited=json.loads(exit_path.read_bytes())
            launch=json.loads(Path(request['launch_path']).read_bytes())
            if (exited.get('request_sha256')!=request_sha or exited.get('exit_codes')!=[0]
                    or launch.get('request_sha256')!=request_sha):
                raise ValueError('已启动子批次缺少绑定请求的正常退出，须先诊断')
        else:
            if Path(request['launch_path']).exists():raise ValueError('子批次退出状态不明，禁止重复启动')
            durable_json(root/'progress.json',dict(status='running',active_request=str(path),
                accepted_dates=accepted,plan_sha256=digest,updated_epoch=time.time()))
            status=execute(path)
            if status:raise RuntimeError('子批次异常退出，停止后续派发：'+str(status))
            exited=json.loads(exit_path.read_bytes())
            launch=json.loads(Path(request['launch_path']).read_bytes())
            if (exited.get('request_sha256')!=request_sha or exited.get('exit_codes')!=[0]
                    or launch.get('request_sha256')!=request_sha):
                raise ValueError('子批次退出证据不完整')
        verify_dates(store,days)
        accepted.extend(days)
        durable_json(root/'progress.json',dict(status='accepted',accepted_dates=accepted,
            plan_sha256=digest,updated_epoch=time.time()))
    value=dict(passed=True,dates=accepted,plan_sha256=digest,
        execution_revision=plan['execution_revision'],updated_epoch=time.time())
    durable_json(root/'complete.json',value)
    return value


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan',type=Path,required=True)
    parser.add_argument('--detach',action='store_true')
    args=parser.parse_args(argv)
    plan,digest,requests=checked_plan(args.plan)
    production.revision(plan['execution_revision'])
    root=Path(plan['controller']);root.mkdir(parents=True,exist_ok=True)
    if args.detach:
        log=root/'controller.log'
        with log.open('x') as stream:
            child=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--plan',str(args.plan)],
                cwd=production.ROOT,stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
        durable_json(root/'supervisor.json',dict(pid=child.pid,plan_sha256=digest,log=str(log)))
        print(json.dumps(dict(pid=child.pid,plan_sha256=digest)))
        return 0
    preflight=json.loads((Path(plan['control'])/'preflight.json').read_bytes())
    pub=production.publication();bank=Path(plan['output'])/'factor-bank'
    if (preflight['revision']!=plan['execution_revision'] or not set(plan['dates'])<=set(preflight['dates'])):
        raise ValueError('有界计划与规范日历或预检版本不一致')
    class AcceptedStore:
        store=None
        def load(self,day,source):
            if self.store is None:
                identity=pub.read_json(bank/'run_identity.json')
                if identity['canonical_dates']!=preflight['dates']:raise ValueError('签收规范日历改变')
                self.store=ReceiptStore(bank,Path(plan['hot'])/'bounded-readback',identity,preflight['manifest'],publisher=pub)
            return self.store.load(day,source)
    store=AcceptedStore()
    try:execute_requests(plan,digest,requests,store)
    except BaseException as error:
        durable_json(root/'failure.json',dict(error_type=type(error).__name__,message=str(error),
            plan_sha256=digest,updated_epoch=time.time()))
        raise
    return 0


if __name__=='__main__':raise SystemExit(main())
