"""封存大型 S3 清理的实际空间账；此后不再向本任务写入 S3 对象。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import retire_large_s3_artifacts as op
from algobench import formal_large_artifact_retention as policy
from algobench.durable_control import durable_json

BATCHES = {'wenjie': ('numeric','audits','sources','legacy','small-s3'),
           'wangly': ('audits','numeric','small-s3')}
SCHEMA = 'large-s3-cleanup-closeout-v1'


def completed_batches(objects, account, control):
    result, retained, replacements = [], {}, {}
    for batch in BATCHES[account]:
        folder = control/(batch+'-r01')
        documents = {}
        for local, remote in (('plan.json','plan.json'),('receipt.json','receipt-final.json'),
                              ('final.json','final.json'),('verification.json','verification.json')):
            raw = (folder/local).read_bytes()
            key = policy.CERTIFICATE+account+'/'+folder.name+'/'+remote
            if objects.hash(objects.head(key)) != hashlib.sha256(raw).hexdigest():
                raise ValueError('批次本地控制与 S3 签收不同')
            documents[local] = json.loads(raw)
        plan, receipt, final, verified = (documents[n] for n in ('plan.json','receipt.json','final.json','verification.json'))
        sha = op.digest(folder/'plan.json')
        selected = plan['entries']+plan['skipped']
        if (plan['bucket'] != account or plan['batch'] != batch or plan.get('sample_limit') is not None
                or (len(selected),sum(r['target']['bytes'] for r in selected)) != op.EXPECTED[(account,batch)]
                or receipt.get('complete') is not True or final.get('complete') is not True
                or receipt['plan_sha256'] != sha or final['plan_sha256'] != sha
                or verified.get('passed') is not True or verified.get('objects') != len(plan['entries'])):
            raise ValueError('批次未完整签收或与批准范围不同')
        targets = {r['target']['key'] for r in plan['entries']}
        if (len(targets) != len(plan['entries']) or {r['key'] for r in receipt['removed']} != targets
                or len(receipt['removed']) != len(targets)
                or final['removed_bytes'] != sum(r['target']['bytes'] for r in plan['entries'])):
            raise ValueError('删除覆盖或字节数不符')
        for row in plan['entries']:
            op.validate_entry(row,plan,sha,objects)
            if not objects.absent(row['target']['key']):
                raise ValueError('已完成清理的原对象重新出现')
            reference = row['proof'].get('replacement')
            if reference:
                key = reference['identity']['key']
                if key in replacements and replacements[key] != reference:
                    raise ValueError('替代对象的验收身份不一致')
                replacements[key] = reference
        for row in plan['retained']:
            key = row['identity']['key']
            if key in retained and retained[key] != row:
                raise ValueError('不同批次保留来源身份不一致')
            retained[key] = row
        result.append(dict(batch=batch,plan_sha256=sha,preparation_revision=plan['execution_revision'],
            removed_objects=len(targets),removed_bytes=final['removed_bytes'],
            replacement_body_bytes=final['replacement_body_bytes'],body_net_reduction=final['body_net_reduction'],
            skipped=len(plan['skipped']),verification=verified))
    op.verify_preserved(objects,list(retained.values()))
    return result,replacements


def actual_additions(objects, account, ledger, reserved, *, workers, verified_replacements):
    if ledger.stat().st_size > 128*1024**2:
        raise ValueError('空间账超过有界读取预算')
    seen = {}
    for line in ledger.read_bytes().splitlines():
        row = json.loads(line);key = op.storage.object_key(row['key'])
        if (row.get('account') != account or type(row.get('bytes')) is not int or row['bytes'] < 0
                or not re.fullmatch('[0-9a-f]{64}',row.get('sha256',''))):
            raise ValueError('新增写入账的账户或内容身份不符')
        if not key.startswith(policy.CERTIFICATE):
            if not key.endswith('/supports.npz.gz') or policy.category(account,key[:-3]) != 'supports':
                raise ValueError('新增写入账越出本次范围')
        if key in reserved:
            continue
        if key in seen and row != seen[key]:
            raise ValueError('同一新增对象出现不同内容身份')
        seen[key] = row
    if len(seen) > 50_000:
        raise ValueError('新增对象数超过本任务预算')
    def check(row):
        if objects.absent(row['key']):
            return None
        identity = objects.head(row['key'])
        if (identity['bytes'] != row['bytes'] or identity.get('uid') != str(policy.UIDS[account])
                or not stat.S_ISREG(int(identity.get('mode') or '0'))):
            raise ValueError('新增对象当前大小与写入回读记录不同')
        reference = verified_replacements.get(row['key'])
        if reference is not None:
            if reference != dict(identity=identity,sha256=row['sha256']):
                raise ValueError('已验收替代对象身份改变')
            verification = '完整批次内容验收；当前对象身份未变'
        else:
            if objects.hash(identity) != row['sha256']:
                raise ValueError('新增对象完整 SHA 与写入意图不同')
            verification = '封存时完整回读 SHA'
        return dict(**row,identity=identity,sha256_verification=verification)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        actual = [r for r in pool.map(check,seen.values()) if r is not None]
    actual.sort(key=lambda r:r['key'])
    return actual,len(seen)-len(actual)


def closeout(objects, account, control, *, workers=4):
    control = Path(control)
    if control != Path.home()/'.local/state/sirui/large-s3-cleanup-20261031' or control.resolve() != control:
        raise ValueError('清理控制根越界')
    batches,replacements = completed_batches(objects,account,control)
    prefix = policy.CERTIFICATE+account+'/'
    index_key, final_key = prefix+'actual-additions.json.gz',prefix+'closeout.json'
    actual, missing = actual_additions(objects,account,control/'s3-additions.jsonl',
        {index_key,final_key},workers=workers,verified_replacements=replacements)
    if not objects.absent(final_key):
        value, reference = op.read_document(objects,account,final_key)
        index, proof = op.read_document(objects,account,index_key,limit=32*1024**2)
        if (value.get('schema') != SCHEMA or value.get('account') != account or value['batches'] != batches
                or index['objects'] != actual or proof != value['additions_index']
                or value['removed_bytes'] != sum(b['removed_bytes'] for b in batches)
                or value['removed_objects'] != sum(b['removed_objects'] for b in batches)
                or value['added_objects_total'] != len(actual)+2
                or value['closeout_self_bytes'] != reference['identity']['bytes']
                or value['added_bytes_total'] != sum(r['bytes'] for r in actual)+proof['identity']['bytes']+reference['identity']['bytes']
                or value['net_logical_reduction'] != value['removed_bytes']-value['added_bytes_total']):
            raise ValueError('已封存空间账改变或封存后出现新对象')
        return dict(document=value,reference=reference)
    index = dict(schema='large-s3-cleanup-actual-additions-v1',account=account,objects=actual,
        failed_put_intents_not_present=missing)
    index_ref = op.put(objects,account,index_key,gzip.compress(op.raw_json(index),mtime=0))
    removed = sum(b['removed_bytes'] for b in batches)
    before = sum(r['bytes'] for r in actual)
    value = dict(schema=SCHEMA,account=account,utc=datetime.now(timezone.utc).isoformat(),batches=batches,
        removed_objects=sum(b['removed_objects'] for b in batches),removed_bytes=removed,
        added_objects_before_index=len(actual),added_bytes_before_index=before,additions_index=index_ref,
        closeout_key=final_key,closeout_self_bytes=0,added_objects_total=len(actual)+2,added_bytes_total=0,
        net_logical_reduction=0,account_summary=objects.account(),
        counting_basis='逐项条件删除回执减去实际新增对象。新增字节取当前 HEAD；替代正文复用完整批次内容验收且核对身份未变，其他新增对象封存时完整回读 SHA。账户摘要单列，可能滞后。')
    for _ in range(8):
        size = len(op.raw_json(value))
        if size == value['closeout_self_bytes']:
            break
        value.update(closeout_self_bytes=size,added_bytes_total=before+index_ref['identity']['bytes']+size,
            net_logical_reduction=removed-before-index_ref['identity']['bytes']-size)
    else:
        raise ValueError('空间账自身字节数未收敛')
    reference = op.put(objects,account,final_key,op.raw_json(value))
    return dict(document=value,reference=reference)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--account',choices=tuple(BATCHES),required=True)
    parser.add_argument('--control',type=Path,required=True)
    parser.add_argument('--workers',type=int,choices=(1,2,3,4),default=4)
    args = parser.parse_args()
    if os.getuid() != policy.UIDS[args.account] or Path.home() != Path('/home')/args.account:
        raise ValueError('空间封存执行账户不符')
    expected = args.control/'s3-additions.jsonl'
    if Path(os.environ.get('SIRUI_CLEANUP_ADDITIONS','')) != expected:
        raise ValueError('空间封存必须记录自身新增')
    result = closeout(op.BoundedReads(op.client(args.account)),args.account,args.control,workers=args.workers)
    closing = Path.home()/'.local/state/sirui/large-s3-cleanup-20261031-closeout'
    if closing.resolve() != closing:
        raise ValueError('空间封存输出根含链接')
    closing.mkdir(exist_ok=True)
    durable_json(closing/'closeout.json',result['document'])
    durable_json(closing/'closeout-reference.json',result['reference'])
    print(json.dumps({k:v for k,v in result['document'].items() if k not in ('batches','account_summary','additions_index')},ensure_ascii=False))


if __name__ == '__main__':
    main()
