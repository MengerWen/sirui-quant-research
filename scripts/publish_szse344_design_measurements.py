"""签收B5成本、guard和控制记录；不发布搜索合同或研究选择。"""
from __future__ import annotations

import argparse
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import shutil
import subprocess

import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_contract import immutable_json
from algobench.ml.szse344_runtime import sha256
import measure_szse344_search_design as design
from prepare_factor_computation_h0 import portable_snapshot,create_archive,restore_archive,verify_archive,content_identity


def freeze_control_snapshot(control,small,index):
    if index.exists():
        rows=json.loads(index.read_text())
        if any(sha256(small/r['name'])!=r['sha256'] for r in rows):
            raise ContractError('已冻结控制副本字节不同')
        return rows
    small.mkdir(exist_ok=True);rows=[]
    for path in sorted(control.iterdir()):
        if not path.is_file() or path.suffix not in ('.json','.jsonl','.path','.log') or path.name.startswith('b5-publish'):
            continue
        if path.is_symlink():raise ContractError('控制副本不能经过链接')
        row=dict(name=path.name,sha256=sha256(path));target=small/path.name
        if target.exists():
            if sha256(target)!=row['sha256']:raise ContractError('未完成控制副本字节不同')
        else:shutil.copy2(path,target)
        rows.append(row)
    immutable_json(index,rows)
    return rows


def run(revision,suite_name):
    inputs=design.inputs
    if (os.name!='posix' or os.getuid()!=1007 or suite_name not in ('b5-suite-r10','b5-suite-r11')
            or subprocess.check_output(['git','rev-parse','HEAD'],cwd=inputs.REPO,text=True).strip()!=revision):
        raise ContractError('B5发布账户、轮次或版本不同')
    exit_record=json.loads((inputs.CONTROL/(suite_name+'-exit.json')).read_text())
    if exit_record['exit_codes']!=[0]:raise ContractError('成本套件未正常结束')
    closeout=json.loads((inputs.CONTROL/'b5-measurement-closeout.json').read_text())
    if closeout['elapsed_seconds']>10800 or closeout['remaining_seconds']<0:
        raise ContractError('累计测量超过三小时')
    admitted=design.cost_capacity()
    work=inputs.HOT/'b5-publication-r01';work.mkdir(exist_ok=True)
    suite=json.loads((inputs.CONTROL/(suite_name+'.json')).read_text())
    planned={r['id']:r for r in design.cases(design.load_contract())}
    if len(suite['cases'])!=len(planned) or {r['case'] for r in suite['cases']}!=set(planned):
        raise ContractError('预登记成本覆盖不完整')
    identity=json.loads((inputs.HOT/'inputs.json').read_text())
    summary=dict(schema='szse344-b5-signed-costs-v1',purpose=design.PURPOSE,
        input_hash=identity['input_hash'],contract_hash=identity['contract_hash'],measurements=[],
        additional_measurements=[],approved=False)
    published=[]
    for item in suite['cases']:
        source=Path(item['measurement'])
        if source.parent.parent!=inputs.HOT/'b5' or sha256(source)!=item['sha256']:
            raise ContractError('成本源路径或哈希不同')
        signed=design.reusable_measurement(planned[item['case']],int(suite_name[-2:])+1)
        if signed is None or signed[0]!=source:raise ContractError('成本项未通过独立签收恢复')
        value=signed[1]
        artifact=inputs.publish_file(source,'b5/measurements/'+source.parent.name+'.json')
        published.append(artifact)
        summary['measurements'].append(dict(value,valid_cost_sample=True,native_source=artifact))
    if suite_name=='b5-suite-r11':
        previous_exit=json.loads((inputs.CONTROL/'b5-suite-r10-exit.json').read_text())
        if previous_exit['exit_codes']!=[0]:raise ContractError('延长前的套件没有完整签收')
        previous=json.loads((inputs.CONTROL/'b5-suite-r10.json').read_text())
        selected={r['measurement'] for r in suite['cases']}
        for item in previous['cases']:
            if item['measurement'] in selected:continue
            source=Path(item['measurement'])
            if source.parent.parent!=inputs.HOT/'b5' or sha256(source)!=item['sha256']:
                raise ContractError('延长前的成本原字节不同')
            artifact=inputs.publish_file(source,'b5/measurements/'+source.parent.name+'.json')
            published.append(artifact)
            summary['additional_measurements'].append(dict(json.loads(source.read_text()),valid_cost_sample=True,native_source=artifact))
    target=work/'measurements.json';immutable_json(target,summary)
    summary_artifact=inputs.publish_file(target,'b5/measurements.json');published.append(summary_artifact)
    small=work/'control-evidence'
    control_snapshot=freeze_control_snapshot(inputs.CONTROL,small,work/'control-snapshot-source.json')
    guards=[]
    for pointer in sorted(inputs.CONTROL.glob('b5*-guard.path')):
        if pointer.name.startswith('b5-publish'):continue
        remote=Path(pointer.read_text().strip())
        result=ObjectPublication.for_path(remote).read_json(remote,optional=True,with_sha256=True)
        if result is None:
            if pointer.name in {f'b5-suite-r{i:02}-guard.path' for i in (8,9,10)}:
                raise ContractError('有效成本的guard原记录缺失')
            guards.append(dict(path=str(remote),record=None,status='missing_for_unfinished_attempt'))
        else:
            value,digest=result;guards.append(dict(path=str(remote),sha256=digest,record=value))
    immutable_json(small/'native-guards.json',guards)
    rows=portable_snapshot(small)
    if any(r['kind'] not in ('d','f') for r in rows):raise ContractError('控制证据只允许普通文件和目录')
    if sum(r.get('bytes',0) for r in rows if r['kind']=='f')>32*1024**2:
        raise ContractError('控制证据超过登记包络')
    package=work/'control-evidence.tar'
    if package.exists():verify_archive(package,small.name,rows)
    else:create_archive(small,rows,package)
    archive=inputs.publish_file(package,'b5/control-evidence.tar');published.append(archive)
    downloaded=work/'control-evidence.readback.tar'
    if downloaded.exists():
        if sha256(downloaded)!=archive['sha256']:raise ContractError('既有回读归档字节不同')
    else:
        ObjectPublication.for_path(Path(archive['persistent_path'])).stage_verified(Path(archive['persistent_path']),downloaded,
            expected_sha256=archive['sha256'],maximum_bytes=40*1024**2)
    restored=work/'restored'
    if restored.exists():
        if content_identity(portable_snapshot(restored/small.name))!=content_identity(rows):
            raise ContractError('既有恢复内容不同')
    else:restore_archive(downloaded,small.name,rows,restored)
    if portable_snapshot(small)!=rows:raise ContractError('控制证据在归档中变化')
    if sum(r['bytes'] for r in published)>64*1024**2:raise ContractError('成本发布超过64MiB分项包络')
    report=dict(schema='szse344-b5-retention-v1',purpose=design.PURPOSE,revision=revision,
        measurement_revisions=sorted({g['record']['git_revision'] for g in guards if (g.get('record') or {}).get('git_revision')}),
        utc=datetime.now(timezone.utc).isoformat(),closeout=closeout,capacity=admitted,
        summary=summary_artifact,measurements=published[:-2],control_archive=archive,control_members=rows,
        control_snapshot=control_snapshot,
        restored_equal=True,new_objects_within_envelope_bytes=sum(r['bytes'] for r in published),
        models_archived=False,cache_archived=False,
        reproduction='保留正式输入、源码、参数、逐轮成本和控制原字节；模型和分箱可重建，不承诺原模型容器字节恢复',
        approved=False)
    manifest=work/'manifest.json'
    if manifest.exists():
        previous=json.loads(manifest.read_text())
        if any(previous[key]!=report[key] for key in ('summary','measurements','control_archive','control_members','closeout')):
            raise ContractError('已签收发布清单身份不同')
    else:immutable_json(manifest,report)
    artifact=inputs.publish_file(manifest,'b5/manifest.json')
    print(json.dumps(dict(event='cost_publication_complete',manifest=artifact,summary=summary_artifact,
        measurements=len(summary['measurements']),restored_equal=True)),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision',required=True)
    parser.add_argument('--suite',default='b5-suite-r10')
    args=parser.parse_args()
    with design.coordination_lock(Path('/home/wangly/hdd-store/scratch/sirui/locks/heavy_task.lock')):
        run(args.revision,args.suite)
