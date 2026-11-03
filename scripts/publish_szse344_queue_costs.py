"""发布U7有界成本与等价证据，完整回读后保留可恢复压缩源。"""
from __future__ import annotations
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_contract import immutable_json
from algobench.ml.szse344_runtime import sha256
import diagnose_szse344_queue as diagnostic
import measure_szse344_cohort_queue as trial


def compressed_copy(source, target):
    """压缩字节可完整恢复；已有同内容副本直接复用。"""
    source,target=Path(source),Path(target)
    digest=sha256(source)
    target.parent.mkdir(parents=True,exist_ok=True)
    if not target.exists():
        with target.open('xb') as output:
            with gzip.GzipFile(filename='',mode='wb',fileobj=output,mtime=0) as archive:
                with source.open('rb') as stream:shutil.copyfileobj(stream,archive,1024**2)
    restored=hashlib.sha256()
    with gzip.open(target,'rb') as stream:
        for block in iter(lambda:stream.read(1024**2),b''):restored.update(block)
    if restored.hexdigest()!=digest or sha256(source)!=digest:
        raise ContractError('压缩证据无法恢复原始字节')
    return dict(original_sha256=digest,original_bytes=source.stat().st_size)


def stop_comparison(before,after):
    old={r['id']:r for r in before['measurements'] if not r['censored']}
    new={r['id']:r for r in after['measurements'] if not r['censored']}
    shared=sorted(old.keys()&new.keys())
    differences=[dict(id=key,before=old[key]['stopped_iteration'],after=new[key]['stopped_iteration'])
        for key in shared if (old[key]['stopped_iteration'],old[key]['stop_reason'])!=
                            (new[key]['stopped_iteration'],new[key]['stop_reason'])]
    if differences:raise ContractError('共同停止轮次或停止原因不同')
    return dict(comparisons=len(shared),old_completed=len(old),new_completed=len(new),
        common_stops_bitwise_equal=True,
        rows=[dict(id=key,iteration=new[key]['stopped_iteration'],reason=new[key]['stop_reason']) for key in shared])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision',required=True)
    args=parser.parse_args()
    if os.name!='posix' or os.getuid()!=1007:
        raise ContractError('U7成本发布只在wangly执行')
    if subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=args.revision:
        raise ContractError('发布执行SHA不同')
    root=diagnostic.ROOT
    if json.loads((root/'retest/exit.json').read_text())['exit_codes']!=[0]:
        raise ContractError('U7复测guard尚未成功退出')
    if json.loads((root/'verification-complete/exit.json').read_text())['exit_codes']!=[0]:
        raise ContractError('U7完整终态核对尚未成功退出')
    measured=json.loads((root/'retest/measurement.json').read_text())
    if (measured['elapsed_seconds']>7200 or len(measured['measurements'])!=30 or
            measured['model_artifacts_created']!=0 or measured['execution_evaluation_workers']!=8 or
            (root/'retest/invalidation.json').exists() or
            any({'records','checkpoint_curve'}&set(r) for r in measured['measurements'])):
        raise ContractError('U7测量范围、用途或资源不符合要求')
    verification=json.loads((root/'equivalence/verified.json').read_text())
    if not verification['model_text_bitwise_equal'] or not verification['predictions_bitwise_equal']:
        raise ContractError('U7缺少逐位一致凭证')
    complete=json.loads((root/'equivalence-complete/verified.json').read_text())
    if (complete['comparisons']!=15 or not complete['model_text_bitwise_equal'] or
            not complete['predictions_bitwise_equal'] or complete['selected_units']!=verification['selected_units']):
        raise ContractError('U7缺少完整终态逐位一致凭证')
    subprocess.run([sys.executable,str(Path(__file__).with_name('analyze_szse344_queue_idle.py')),
        '--root',str(root/'retest'),'--output',str(root/'retest/idle.json')],check=True)
    original=Path(__file__).resolve().parents[1]/'reports/2026-11/2026-11-03-model-szse344-b5b-evidence/measurement.json'
    before=json.loads(original.read_text())
    if any(before[key]!=measured[key] for key in ('input_hash','contract_hash','subset_sha256')):
        raise ContractError('U7与B5b停止核对的输入或冻结清单不同')
    comparison=stop_comparison(before,measured)
    comparison.update(original_sha256=sha256(original),measurement_sha256=sha256(root/'retest/measurement.json'))
    immutable_json(root/'common-stops.json',comparison)
    capacity=trial.design.cost_capacity()
    if capacity['projected_bytes']+64*1024**2>capacity['account']['details']['quota']['quota']:
        raise ContractError('U7发布容量准入未通过')
    immutable_json(root/'publication-capacity.json',capacity)
    output=trial.design.inputs.PARENT/'u7-20261103'
    publication=ObjectPublication.for_path(output);objects=trial.design.inputs.client('wangly')
    guards=[]
    for stage in ('baseline','baseline-warm-r02','verification','retest','verification-complete'):
        path=Path((root/stage/'guard.path').read_text().strip())
        if not path.name.startswith('szse344-u7-'):
            raise ContractError('U7 guard身份不同')
        guards.append(dict(path=str(path),sha256=publication.readback_sha256(path),bytes=publication.object_size(path)))
    manifests=[]
    names=('admission.json','budget.json','measurement.json','minute.jsonl','operator-minute.jsonl',
           'units.jsonl','halfhour.jsonl','phase-totals.json','idle.json','request.json','launch.json','exit.json')
    files=[]
    for stage in ('baseline','baseline-warm-r02','retest'):
        files.extend((root/stage/name,Path(stage)/name,{}) for name in names if (root/stage/name).exists())
        for name in ('phases.jsonl','stacks.txt'):
            source=root/stage/name;relative=Path(stage)/(name+'.gz')
            archive=root/'publication'/relative
            identity=compressed_copy(source,archive)
            files.append((archive,relative,identity))
    files.extend((root/name,Path(name),{}) for name in
        ('equivalence/verified.json','equivalence-complete/verified.json','equivalence-complete/progress.jsonl',
         'common-stops.json','publication-capacity.json'))
    total=sum(source.stat().st_size for source,_,_ in files)
    if total>64*1024**2:raise ContractError('U7持久成本证据超过64MiB预算')
    for source,relative,identity in files:
        target=output/relative;digest=sha256(source)
        key=target.relative_to('/home/wangly/hdd-store').as_posix()
        if objects.absent(key):publication.upload(source,target)
        if publication.readback_sha256(target)!=digest:raise ContractError('U7发布证据回读不同')
        manifests.append(dict(path=str(target),relative=relative.as_posix(),sha256=digest,
            bytes=source.stat().st_size,**identity))
    receipt=dict(files=manifests,bytes=total,guards=guards,execution_revision=args.revision,
        scope='调度、资源、停止、删失和逐位一致证据；无收益、排名或筛选结果')
    immutable_json(root/'publication.json',receipt)
    target=output/'publication.json'
    if objects.absent(target.relative_to('/home/wangly/hdd-store').as_posix()):
        publication.upload(root/'publication.json',target)
    if publication.readback_sha256(target)!=sha256(root/'publication.json'):
        raise ContractError('U7发布清单回读不同')
    print(json.dumps(dict(files=len(manifests)+1,bytes=total+(root/'publication.json').stat().st_size,output=str(output))))


if __name__=='__main__':main()
