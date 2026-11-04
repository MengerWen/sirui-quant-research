"""等待在途完整BBO侧，强制复用四侧后补齐整日和全期签收。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import traceback
from unittest.mock import patch

sys.path.insert(0,str(Path.cwd()/'scripts'))
import _bootstrap
sys.path.insert(0,str(Path(__file__).resolve().parent))
import run_sse_public340_factor_production as production
import run_sse_factor_batch as batch
from run_sse_incremental_factor_campaign import Campaign
from continue_sse_factor_task import request_namespace, guard_without_trading_pause, verify_process, read_guard_manifest


def full_stock_command(argv, control, output, attempt):
    values=list(argv)
    if (len(values)<3 or Path(values[1]).name!='recover_sse_bbo_exclusive.py'
            or values[2]!='stock' or '--save-stock-result' not in values):
        raise ValueError('接续必须使用原已验收完整单股入口并保存正式股票结果')
    for flag,expected in (('--date','2026-07-27'),('--code','688825')):
        if values.count(flag)!=1 or values[values.index(flag)+1]!=expected:
            raise ValueError('接续股票日超出已授权范围')
    for flag,value in (('--control',control),('--output',output),('--attempt',attempt)):
        if values.count(flag)!=1:
            raise ValueError('完整单股命令缺少唯一绑定：'+flag)
        values[values.index(flag)+1]=str(value)
    if '--require-bbo-reuse' not in values:
        values.append('--require-bbo-reuse')
    return values


def await_guard(source, pub):
    pointer=source/'guards/last-side.json'
    launch=json.loads((source/'launch.json').read_text())
    if not pointer.exists():
        raw=b'\0'.join(str(value).encode() for value in launch['command'])+b'\0'
        expected=dict(uid=os.getuid(),start_ticks=launch['start_ticks'],
            argv_sha256=hashlib.sha256(raw).hexdigest())
        try:fd=os.pidfd_open(launch['pid'])
        except ProcessLookupError:
            if not pointer.exists():raise
        else:
            try:
                verify_process(launch['pid'],expected)
                select.select([fd],[],[])
            finally:os.close(fd)
    location=Path(pointer.read_text().strip())
    value=read_guard_manifest(location,pub)
    if (value['argv']!=launch['command'][launch['command'].index('--')+1:]
            or value['git_revision']!=launch['production_revision']):
        raise ValueError('在途BBO侧guard与启动身份不一致')
    if (value.get('exit_code')!=0 or value.get('guard_error') is not None
            or value.get('killed_by_guard') or value.get('sentinel_exit_code')!=0):
        raise ValueError('在途BBO侧未正常完成；保留已有结果，不派发整股')
    return location,value


def run(args):
    production.revision(args.expected_revision)
    for name in ('continue_sse_factor_after_bbo.py','continue_sse_factor_task.py'):
        raw=subprocess.check_output(['git','show',args.helper_revision+':scripts/'+name],cwd=production.ROOT)
        if hashlib.sha256(raw).digest()!=hashlib.sha256(Path(__file__).with_name(name).read_bytes()).digest():
            raise ValueError('BBO后续入口与已发布Git对象不一致')
    if (args.control/'progress.json').exists():
        raise ValueError('接续控制根已存在进度，拒绝重复派发')
    source=args.source_control.resolve(strict=True)
    if args.control.parent.resolve(strict=True)!=source.parent:
        raise ValueError('接续控制根必须属于同一冻结任务')
    original=source.parent/'r13'
    request=json.loads((original/'operator-request.json').read_text())
    pub=production.publication()
    prior=read_guard_manifest(Path((original/'guards/sse683-incremental-a-large27-score-tk13.json').read_text().strip()),pub)
    old=list(prior['argv'])
    retained=[Path(old[i+1]) for i,value in enumerate(old[:-1]) if value=='--stock-result-root']
    namespace=request_namespace(request,args.control,retained);namespace.attempt='tk18n'
    c=Campaign(namespace)
    if c.args.expected_revision!=args.expected_revision or c.args.end_date!='2026-10-30':
        raise ValueError('接续的评分版本或截止日改变')
    target=set(c.target_dates());day='2026-07-27'
    if len(target)!=80 or day not in target or '2026-11-02' in target:
        raise ValueError('接续的完整日期范围改变')
    original_state=c.state
    def state(stage,**values):
        result=original_state(stage,**values)
        print(json.dumps(dict(event='factor_continuation_state',stage=stage,
            label=values.get('current_label'),accepted_count=values.get('accepted_count'))),flush=True)
        return result
    c.state=state
    guarded=c.guarded
    def routed(label, command):
        command=list(command)
        if len(command)>1 and Path(command[1]).name=='run_sse_public340_factor_production.py':
            command=[command[0],request['channel_helper_path'],'--channel-helper-revision',
                request['channel_helper_revision'],'--entry','production',*command[2:]]
        return guarded(label,command)
    c.guarded=routed
    run_command=subprocess.run
    def continuous(argv,*positional,**keywords):
        return run_command(guard_without_trading_pause(argv,args.control),*positional,**keywords)
    try:
        c.state('waiting_for_bbo_side',current_label='own-bbo-S',pending_dates=[day],
            source_control=str(source),trading_window='off')
        production.durable_json(args.control/'ready.json',dict(passed=True,source_control=str(source),
            source_guard=json.loads((source/'launch.json').read_text()),
            next_step='verify_four_side_checkpoints_then_full_stock_with_required_reuse',
            trading_window='off',numerical_revision=args.expected_revision,operation_revision=args.helper_revision))
        manifest,result=await_guard(source,pub)
        handoff=json.loads((source/'last-side/grid-handoff.json').read_text())
        checkpoint=handoff['metadata']['checkpoint']
        if checkpoint['bbo_checkpoint_identity']!=args.expected_bbo_identity:
            raise ValueError('完整侧恢复点不属于已验收来源')
        from algobench.formal_bbo_checkpoint import load_side
        sides=[load_side(checkpoint,(spec,side)) for spec in (0,1) for side in (0,1)]
        if any(row is None or not row['checkpoint_reused'] for row in sides):
            raise ValueError('四个完整BBO侧未全部实际回读')
        for index in (0,2):
            if sides[index]['stats'].candidate_row_count+sides[index+1]['stats'].candidate_row_count!=3276804311:
                raise ValueError('完整BBO买卖侧候选计数改变')
        production.durable_json(args.control/'four-side-readback.json',dict(passed=True,
            source_manifest=str(manifest),source_identity=args.expected_bbo_identity,
            sides=[{k:row[k] for k in ('specification','side','checkpoint_key','graph_edges')} for row in sides]))
        del sides
        c.inventory_path=Path(old[old.index('--admission-inventory')+1]);c.load_inventory([day])
        if target-set(c.accepted_dates())!={day}:
            raise ValueError('完整日缺口改变，停止重复派发')
        account=Path('/sys/fs/cgroup/user.slice')/('user-'+str(os.getuid())+'.slice')
        if int((account/'memory.current').read_text())+104*1024**3>=int((account/'memory.max').read_text()):
            raise MemoryError('账户当前工作集不足以准入完整单股及4GiB余量')
        if production.quota()['available_bytes']<production.SYSTEM_FREE_RESERVE_BYTES+600*1024**2:
            raise MemoryError('完整单股恢复的系统盘准入不足')
        stock=c.args.output/'stock-20260727-688825-complete-r18'
        stock_control=args.control/'stock';stock_control.mkdir()
        old_control=Path(old[old.index('--control')+1])
        (stock_control/'preflight.json').write_bytes((old_control/'preflight.json').read_bytes())
        command=full_stock_command(old,stock_control,stock,'tk18-stock')
        with patch.object(batch.subprocess,'run',continuous):
            c.guarded('large27-stock-reuse',command)
            index=pub.read_json(stock/'stock_results/index.json')
            operation=pub.read_json(stock/'exclusive-bbo-operation.json')
            if ('2026-07-27/688825' not in index['stocks'] or operation.get('passed') is not True
                    or operation.get('factor_production_accepted') is not True):
                raise ValueError('完整单股未形成正式签收')
            c.result_roots.append(stock)
            c.prepare_normal('large27-day-ready')
            binding=c.run_dates([day],'large27-day')
            c.finish(binding)
    except BaseException:
        c.state('failed',first_cause=traceback.format_exc(),next_step='preserve_all_results_then_diagnose')
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('source-control','control'):
        parser.add_argument('--'+name,type=Path,required=True)
    for name in ('expected-revision','helper-revision','expected-bbo-identity'):
        parser.add_argument('--'+name,required=True)
    run(parser.parse_args())


if __name__=='__main__':main()
