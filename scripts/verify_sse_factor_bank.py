"""完整回读沪市签收批次，生成公共结果集合可消费的正式验收凭证。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

import _bootstrap
from algobench.artifact_io import publish_file
from algobench.durable_control import durable_json
from algobench.formal_factor_bank_acceptance import verify_bank
from algobench.formal_factor_collection import scientific_identity
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES
from algobench.formal_model328_manifest import content_hash
from algobench.formal_model328_sources import source_panel_frame
from cleanup_s3_retired_trials import client
from verify_sse_factor_campaign import verify_stock_rows
import run_sse_public340_factor_production as production
from continue_sse_factor_task import read_guard_manifest
from run_sse_channel_production import published_source


def checked_bank_command(guard,bank,preflight,*,published=published_source):
    argv=list(guard['argv'])
    if len(argv)>1 and Path(argv[1]).name=='run_sse_channel_production.py':
        if (len(argv)<7 or argv[2]!='--channel-helper-revision'
                or len(argv[3])!=40 or any(c not in '0123456789abcdef' for c in argv[3])
                or argv[4:6]!=['--entry','production']
                or any(flag in argv[6:] for flag in ('--entry','--entry-script','--channel-helper-revision'))):
            raise ValueError('正式验收频道包装命令不一致')
        published(argv[3],'run_sse_channel_production.py',Path(argv[1]))
        published(argv[3],'run_sse_public340_factor_production.py',Path(argv[1]).with_name('run_sse_public340_factor_production.py'))
        argv=[argv[0],'scripts/run_sse_public340_factor_production.py',*argv[6:]]
    for option,expected in (('--output',str(Path(bank).parent)),('--expected-revision',preflight['revision'])):
        if argv.count(option)!=1 or argv[argv.index(option)+1]!=expected:
            raise ValueError('正式验收guard命令与批次输出或执行版本不一致')
    if len(argv)<3 or Path(argv[1]).name!='run_sse_public340_factor_production.py' or argv[2]!='run':
        raise ValueError('正式验收必须绑定完整沪市生产命令')


def inventory(args,objects,root):
    prefix=root.relative_to(production.MOUNT).as_posix()+'/'
    token=None;result={}
    for _ in range(10000):
        page=production.capacity_page(args,objects,prefix,token)
        result.update({row['key']:row for row in page['rows']})
        if page['complete']:return result
        token=page['next_token']
    raise ValueError('沪市批次原生对象数超过有界盘点范围')


def verify(args):
    production.revision(args.expected_revision)
    if getattr(args,'helper_revision',None):
        published_source(args.helper_revision,Path(__file__).name,__file__)
    args.control.mkdir(parents=True,exist_ok=True);args.hot.mkdir(parents=True,exist_ok=True)
    preflight=json.loads(args.preflight.read_bytes())
    if (preflight['content_sha256']!=content_hash({k:v for k,v in preflight.items() if k!='content_sha256'})
            or preflight['runtime_sha256']!=production.RUNTIME_SHA):
        raise ValueError('沪市批次预检身份不一致')
    pub=production.publication()
    guard,guard_sha=read_guard_manifest(args.guard_manifest,pub,with_sha256=True)
    checked_bank_command(guard,args.bank,preflight)
    exit_record=json.loads(args.exit_record.read_bytes())
    if 'exit_codes' not in exit_record:
        exit_record=dict(exit_codes=[exit_record['exit_code']],source_exit_record=exit_record)
    active=subprocess.run(['systemctl','--user','is-active',guard['scope_unit']],capture_output=True,text=True)
    if active.returncode not in (0,3,4):
        raise ValueError('无法核实原计算scope是否退出：'+active.stderr.strip())
    absent=active.stdout.strip() not in ('active','activating','deactivating','reloading')
    identity=pub.read_json(args.bank/'run_identity.json')
    manifest=production.production_manifest()
    canonical=identity['canonical_dates']
    days=json.loads(args.date_file.read_bytes()) if getattr(args,'date_file',None) else canonical
    if (canonical!=preflight['dates'] or not set(days)<=set(canonical)
            or identity['runtime_sha256']!=production.RUNTIME_SHA
            or identity['scope_sha256']!=manifest['scope_sha256']):
        raise ValueError('沪市批次规范日历、股票池或参数不一致')
    hot=args.hot/'bank';hot.mkdir(parents=True,exist_ok=True)
    store=ReceiptStore(args.bank,hot,identity,manifest,publisher=pub)
    rows=inventory(args,client('wenjie'),args.bank)
    coverage={day:dict(stock_days=len(preflight['members'][day]),
        stock_keys_sha256=content_hash(preflight['members'][day])) for day in days}
    columns=[row['model_column'] for row in manifest['features']]
    def verify_day(day):
        keys=set()
        merged=None
        for source in (*SOURCES,'model328'):
            receipt=store.load(day,source)
            if receipt is None:raise ValueError('批次日期缺少来源签收：'+day+'/'+source)
            keys.update(Path(row['path']).relative_to(production.MOUNT).as_posix() for row in receipt['artifacts'])
            base=store.root/store._base(day,source)
            keys.update((base/name).relative_to(production.MOUNT).as_posix() for name in ('COMMIT.json','receipt.json'))
            if source=='model328':merged=receipt
        panel=source_panel_frame(store,next(row for row in merged['artifacts'] if row['role']=='panel'))
        diagnostics=store.read_json(Path('stock_diagnostics')/(day+'.json.gz'))['stocks']
        verify_stock_rows(day,preflight['members'][day],diagnostics,panel,columns,{})
        keys.add((store.root/'stock_diagnostics'/(day+'.json.gz')).relative_to(production.MOUNT).as_posix())
        if not keys<=set(rows):raise ValueError('原生对象盘点缺少已签收载荷：'+day)
        return dict(objects=len(keys),bytes=sum(rows[key]['bytes'] for key in keys),
            keys_sha256=content_hash(sorted(keys)),float_bits_and_scientific_stock_audits_verified=True)
    result=verify_bank(store,days,coverage,exchange='XSHG',guard=guard,controller_exit=exit_record,
        scope_absent=absent,verify_inventory=verify_day,execution_revision=preflight['revision'])
    result.update(retained_bytes=sum(row['bytes'] for row in rows.values()),retained_objects=len(rows),
        guard=dict(path=str(args.guard_manifest),sha256=guard_sha),
        preflight_sha256=production.sha(args.preflight),all_stock_float_bits_verified=True,
        scientific_identity=scientific_identity(store,'XSHG'))
    if getattr(args,'helper_revision',None):result['verification_revision']=args.helper_revision
    if preflight.get('trade_side_recovery'):
        if identity.get('trade_side_recovery')!=preflight['trade_side_recovery']:
            raise ValueError('因子银行与恢复政策不一致')
        result['trade_side_recovery']=preflight['trade_side_recovery']
    if preflight.get('incremental_inputs'):
        ref=preflight['incremental_inputs']
        if pub.readback_sha256(Path(ref['path']))!=ref['sha256']:
            raise ValueError('验收增量输入来源原字节改变')
        inputs=inventory(args,client('wenjie'),Path(ref['path']).parent)
        result.update(inputs_complete=ref,input_retained_bytes=sum(row['bytes'] for row in inputs.values()))
    result['content_sha256']=content_hash({k:v for k,v in result.items() if k!='content_sha256'})
    if args.output.exists():raise ValueError('验收凭证必须使用独立新路径')
    durable_json(args.output,result)
    if args.publish is not None:
        publish_file(args.output,args.publish,object_publication=pub,prepare_parent=False)
    print(json.dumps(dict(event='sse_bank_accepted',dates=len(days),stock_days=result['stock_days'],columns=340)),flush=True)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--expected-revision',required=True)
    p.add_argument('--helper-revision')
    for name in ('control','hot','bank','preflight','guard-manifest','exit-record','output'):
        p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--publish',type=Path)
    p.add_argument('--date-file',type=Path,help='显式资格日期；默认验收完整规范日历')
    args=p.parse_args()
    args.formal_production=True;args.attempt='bank-final-acceptance'
    verify(args)


if __name__=='__main__':
    main()
