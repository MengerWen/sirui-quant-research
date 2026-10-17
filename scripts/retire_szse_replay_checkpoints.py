"""正式股票日结果签收后，结束本任务检查点恢复义务并清理重复载荷。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'因子/algobench/src'))
from cleanup_calibration_storage import checked_stat,digest,no_references,verify_row
from export_szse_replay_evidence import factor_records,read,write_json
from algobench.formal_artifact_retirement import content_hash

SCHEMA='szse-replay-checkpoint-retirement-v1'
ROOT=Path('/home/wenjie/hdd-store/outputs/sirui/szse-replay-rule-verification-20261017')
DIRECTORIES={'B-canary-checkpoints':'impact-full.json.gz',
    'impact-pilot-r02-checkpoints':'impact-full.json.gz',
    'impact-pilot-r03-checkpoints':'impact-full-r02.json.gz'}


def verify_registry(value):
    if value.get('schema')!=SCHEMA or value.get('status')!='retired' or value.get('content_sha256')!=content_hash(
        {key:item for key,item in value.items() if key!='content_sha256'}):
        raise ValueError('检查点到期凭证身份或摘要不符')
    return value


def publish_registry(path,value):
    value['content_sha256']=content_hash({key:item for key,item in value.items() if key!='content_sha256'})
    write_json(path,value);verify_registry(read(path))


def read_checkpoint(path):
    """旧入口先查显式到期凭证，避免把到期材料当作缺失输入重算。"""
    path=Path(path).resolve()
    registry=path.parent.parent/'checkpoint-retirement.json'
    if registry.exists():
        value=verify_registry(read(registry))
        for entry in value['targets']:
            if entry['path']==str(path):
                raise ValueError('检查点已退役；请使用当前正式股票日收据：'+value['retained']['impact-full-r02.json.gz']['path'])
    return read(path)


def retire(root, *, expected_stocks):
    root=Path(root).resolve();registry=root/'checkpoint-retirement.json'
    retained={};tables={};columns={}
    for name in sorted(set(DIRECTORIES.values())):
        path=root/name;value=read(path)
        if value.get('complete') is not True or value.get('errors') or value.get('scope')!='full' or value.get('mode')!='impact':
            raise ValueError('正式股票日结果未完整签收')
        if name=='impact-full-r02.json.gz' and (value['stocks']!=expected_stocks or not value.get('temporal_state_contract')):
            raise ValueError('正式股票轴或时间状态合同不完整')
        tables[name]={row['code']:row for row in factor_records(value)}
        if len(tables[name])!=value['stocks']:raise ValueError('正式股票日身份重复或缺失')
        columns[name]=value['columns']
        retained[name]=dict(path=str(path),sha256=digest(path))
    directories=[root/name for name in DIRECTORIES]
    for directory in directories:
        if directory.exists() and (directory.is_symlink() or directory.resolve()!=directory
                or directory.stat().st_uid!=os.getuid() or directory.stat().st_dev!=root.stat().st_dev):
            raise ValueError('检查点目录身份改变')
    no_references(directories,login_user='wenjie')
    if registry.exists():
        plan=verify_registry(read(registry))
        if plan['retained']!=retained:
            raise ValueError('检查点到期凭证与保留源不一致')
    else:
        targets=[]
        for directory in directories:
            if not directory.exists():continue
            canonical=retained[DIRECTORIES[directory.name]]
            for path in sorted(directory.iterdir()):
                if not re.fullmatch(r'\d{6}\.json\.gz',path.name):raise ValueError('检查点目录含未登记材料')
                identity=checked_stat(path,root);value=read(path);row=value['record'];code=path.name[:6]
                if row['code']!=code or value['columns']!=columns[DIRECTORIES[directory.name]]:
                    raise ValueError('检查点股票或列身份不一致')
                source=tables[DIRECTORIES[directory.name]][code]
                if any(source['values'].get(name)!=values for name,values in row['values'].items()):
                    raise ValueError('检查点数值与正式股票日结果不同')
                targets.append(dict(path=str(path),root=str(root),**identity,sha256=digest(path),
                    canonical_receipt=canonical,code=code))
        plan=dict(schema=SCHEMA,status='retired',retained=retained,targets=targets,physical_deletion_complete=False,
            expired_capability='原检查点字节和中间进度恢复；正式股票日数值、来源身份及完整单日重算能力保留')
        publish_registry(registry,plan)
    for row in plan['targets']:
        path=Path(row['path'])
        if path.parent.parent!=root or path.parent.name not in DIRECTORIES or not re.fullmatch(r'\d{6}\.json\.gz',path.name) or row['root']!=str(root):
            raise ValueError('到期目标越出显式检查点目录')
        if path.exists():
            verify_row(row)
            current=read(path)['record'];source=tables[DIRECTORIES[path.parent.name]][current['code']]
            if any(source['values'].get(name)!=values for name,values in current['values'].items()):
                raise ValueError('待删除检查点与正式结果不同')
            path.unlink()
        if path.exists():raise ValueError('检查点删除后仍可见')
    for directory in directories:
        if directory.exists():directory.rmdir()
    if any(digest(value['path'])!=value['sha256'] for value in retained.values()):
        raise ValueError('检查点清理期间正式结果改变')
    plan.update(physical_deletion_complete=True,retired_checkpoints=len(plan['targets']),
        removed_logical_bytes=sum(row['bytes'] for row in plan['targets']),
        physical_bucket_release='未测量；不把S3FS逻辑删除字节当成桶配额变化')
    publish_registry(registry,plan)
    return dict(retired_checkpoints=plan['retired_checkpoints'],removed_logical_bytes=plan['removed_logical_bytes'],
        receipt=str(registry),sha256=digest(registry))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--expected-stocks',type=int,default=2894)
    a=p.parse_args()
    if os.name!='posix' or os.getuid()!=1005:raise SystemExit('仅wenjie账户可清理本任务检查点')
    if ROOT.is_symlink() or ROOT.resolve()!=ROOT:raise SystemExit('本任务结果根身份改变')
    import json
    print(json.dumps(retire(ROOT,expected_stocks=a.expected_stocks)))
