"""按已验收的固定清单退役大型历史正文，保留摘要与可恢复数值支持。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO/'scripts'))
sys.path.insert(0, str(REPO/'因子/algobench/src'))
from algobench import formal_large_artifact_retention as policy
from algobench.durable_control import durable_bytes, durable_json
from cleanup_calibration_storage import digest, no_references, UnverifiedProcessReferences
from cleanup_s3_retired_trials import ACCOUNTS, client, filesystem_check, validate as validate_common
import cleanup_wangly_s3 as storage
from retire_wangly_historical_artifacts import PrefetchedHashes
from _storage_reads import storage_read

BATCHES = ('audits', 'numeric', 'sources', 'legacy', 'small-s3')
EXPECTED = {
    ('wenjie','audits'):(3606,17_926_611_633), ('wangly','audits'):(601,16_932_659_372),
    ('wenjie','numeric'):(601,16_493_261_076), ('wangly','numeric'):(1427,26_603_644_050),
    ('wenjie','sources'):(1202,110_365_262_579), ('wenjie','legacy'):(1632,26_045_511_379),
    ('wenjie','small-s3'):(2,248_321_577), ('wangly','small-s3'):(4,507_868_931),
}
_ADDITION_LOCK = threading.Lock()


def _process_present(pid):
    value = str(pid)
    if not value.isdigit() or str(int(value)) != value or int(value) <= 0:
        raise ValueError('引用检查返回非规范进程号')
    try:
        (Path('/proc')/value).stat()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return True


def checked_references(paths, *, account):
    """仅对已消失的不可读进程重新执行原检查；活进程和真实引用立即拒绝。"""
    paths = list(dict.fromkeys(map(str,paths)))
    mount = f'/home/{account}/hdd-store/'
    paths += [ACCOUNTS[account][1]+'/'+account+'/'+p[len(mount):] for p in paths if p.startswith(mount)]
    for attempt in range(3):
        try:
            no_references(paths,login_user=account)
            return
        except UnverifiedProcessReferences as error:
            if error.matches or not error.unreadable or attempt == 2:
                raise
            deadline = time.monotonic()+2.
            storage.emit('waiting_reference_process_exit',pids=list(error.unreadable),maximum_seconds=2.)
            while any(_process_present(pid) for pid in error.unreadable):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.05)
            storage.emit('exited_reference_processes_rechecked',pids=list(error.unreadable),attempt=attempt+1)


class BoundedReads:
    """公共三次只读重试；PUT、条件删除及其提交不自动重放。"""
    def __init__(self,objects):
        self.objects=objects
    def __getattr__(self,name):
        value=getattr(self.objects,name)
        if name in ('head','page','account','hash','absent'):
            return lambda *args,**kwargs:storage_read(value,*args,**kwargs)
        return value
    def request(self,method,*args,**kwargs):
        if method in ('GET','HEAD'):
            return storage_read(self.objects.request,method,*args,**kwargs)
        return self.objects.request(method,*args,**kwargs)


def addition_intent(account,key,raw):
    path = os.environ.get('SIRUI_CLEANUP_ADDITIONS')
    if path:
        value = dict(account=account,key=key,bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
        with _ADDITION_LOCK:
            with Path(path).open('ab') as output:
                output.write(raw_json(value));output.flush();os.fsync(output.fileno())


def full_path(account, key):
    return f'/home/{account}/hdd-store/'+key


def raw_json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)+'\n').encode()


def read_document(objects, account, key, *, limit=16*1024**2):
    identity = objects.head(key)
    if identity['bytes'] > limit:
        raise ValueError('控制正文超过有界读取预算')
    with objects.request('GET', '/'+account+'/'+key, headers={'If-Match':identity['etag']}) as source:
        raw = source.read(limit+1)
    if len(raw) != identity['bytes'] or objects.head(key) != identity:
        raise ValueError('控制正文读取身份改变')
    return json.loads(gzip.decompress(raw) if key.endswith('.gz') else raw), dict(identity=identity, sha256=hashlib.sha256(raw).hexdigest())


def put(objects, account, key, raw):
    if not key.startswith(policy.CERTIFICATE) and not key.endswith('/supports.npz.gz'):
        raise ValueError('替代或凭证写入越界')
    if not key.startswith(policy.CERTIFICATE) and policy.category(account,key[:-3]) != 'supports':
        raise ValueError('数值替代对象越界')
    if len(raw) > 512*1024**2:
        raise ValueError('替代正文超过单对象预算')
    sha = hashlib.sha256(raw).hexdigest()
    if not objects.absent(key):
        identity = objects.head(key)
        if identity['bytes'] != len(raw) or objects.hash(identity) != sha:
            raise ValueError('已有替代正文不同')
        return dict(identity=identity, sha256=sha)
    addition_intent(account,key,raw)
    headers = {'Content-Type':'application/octet-stream', 'x-amz-meta-uid':str(policy.UIDS[account]),
        'x-amz-meta-gid':str(os.getgid()), 'x-amz-meta-mode':str(stat.S_IFREG|0o600)}
    with objects.request('PUT', '/'+account+'/'+key, headers=headers, data=raw) as response:
        response.read()
    identity = objects.head(key)
    if identity['bytes'] != len(raw) or objects.hash(identity) != sha:
        raise ValueError('替代正文持久回读不符')
    return dict(identity=identity, sha256=sha)


def check_budget(control):
    paths = (Path(control), policy.registry())
    size = sum(p.stat().st_size for root in paths if root.exists() for p in root.rglob('*') if p.is_file())
    if size > 1024**3:
        raise ValueError('维护控制和摘要超过账户1GiB预算')
    from release_factor_computation_h0 import quota
    if quota()['available_bytes'] < 1024**3:
        raise ValueError('个人系统盘低于1GiB余量')
    return size


def compact(value):
    """保留标量和小结构；大型展开保留身份、规模、极值与有界样本。"""
    if isinstance(value, dict):
        return {k:compact(v) for k,v in value.items()}
    if isinstance(value,float) and not math.isfinite(value):
        return {'nonfinite_float':'nan' if math.isnan(value) else ('+inf' if value>0 else '-inf')}
    if not isinstance(value, list):
        return value
    if len(value) <= 16:
        return [compact(v) for v in value]
    digest = hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',', ':'),allow_nan=True).encode()).hexdigest()
    result = dict(count=len(value),sha256=digest,encoding='python-json-nonfinite-v1',first=[compact(v) for v in value[:3]])
    if all(isinstance(v, (int,float)) and not isinstance(v, bool) for v in value):
        finite=[v for v in value if isinstance(v,int) or math.isfinite(v)]
        result.update(finite_count=len(finite),nonfinite_count=len(value)-len(finite))
        if finite:
            result.update(min=min(finite),max=max(finite),sum=compact(sum(finite)))
    return {'expanded_detail_summary':result}


def audit_summary(objects, account, identity, expected):
    hasher, total = hashlib.sha256(), 0
    class Reader:
        def read(self, size=-1):
            nonlocal total
            data = source.read(size)
            total += len(data)
            if total > identity['bytes']:
                raise ValueError('审计源超过登记字节')
            hasher.update(data)
            return data
    rows = []
    kind = policy.category(account, identity['key'])
    with objects.request('GET', '/'+account+'/'+identity['key'], headers={'If-Match':identity['etag']}) as source:
        if kind == 'audit':
            for line in iter(lambda:source.readline(64*1024**2), b''):
                total += len(line)
                if total > identity['bytes'] or not line.endswith(b'\n'):
                    raise ValueError('审计行超过64MiB或源字节不符')
                hasher.update(line)
                row = json.loads(line)
                exceptional = row.get('date') == '2025-07-16' and row.get('code') == '600930'
                rows.append(row if exceptional else compact(row))
        elif kind == 'stocks':
            with gzip.GzipFile(fileobj=Reader()) as decoded:
                raw = decoded.read(256*1024**2+1)
            if len(raw) > 256*1024**2:
                raise ValueError('逐股审计展开超过256MiB')
            original = json.loads(raw)
            if not isinstance(original, list):
                raise ValueError('逐股审计不是列表')
            rows = [compact(row) for row in original]
        elif kind == 'telemetry':
            from retire_completed_trial_payloads import telemetry_summary
            with gzip.GzipFile(fileobj=Reader()) as decoded:
                original = json.load(decoded)
            rows = telemetry_summary(original, expected)
        else:
            raise ValueError('目标不是可摘要审计')
    if total != identity['bytes'] or hasher.hexdigest() != expected or objects.head(identity['key']) != identity:
        raise ValueError('审计源完整 SHA 或身份不符')
    if kind == 'telemetry':
        document = rows
    else:
        codes = [row.get('code') for row in rows if row.get('code') is not None]
        if len(codes) != len(set(codes)):
            raise ValueError('逐股摘要代码重复')
        document = dict(schema=policy.SCHEMA, original_sha256=expected, original_bytes=identity['bytes'],
            rows=rows, stock_rows=len(rows), scalar_totals={name:sum(row.get(name,0) for row in rows)
                for name in ('episodes','candidates','matches','nonzero_orders','simple_path_edges')})
        if kind == 'audit':
            accepted,_ = read_document(objects,account,identity['key'].rsplit('/',1)[0]+'/receipt.json')
            if accepted.get('audit_sha256') != expected or accepted.get('completed_stocks') != len(rows):
                raise ValueError('审计摘要覆盖与阶段签收不符')
            if any(document['scalar_totals'].get(name) != amount for name,amount in accepted.get('counts',{}).items()):
                raise ValueError('审计摘要科学计数与阶段签收不符')
        elif kind == 'stocks':
            accepted,_ = read_document(objects,account,identity['key'].rsplit('/',1)[0]+'/receipt.json.gz')
            statuses = dict(Counter(row['status'] for row in rows))
            if accepted.get('expected_stock_days') != len(rows) or any(statuses.get(name,0) != amount for name,amount in accepted['status_counts'].items()):
                raise ValueError('逐股摘要覆盖与日签收不符')
    payload = gzip.compress(raw_json(document), compresslevel=6, mtime=0)
    if not 0 < len(payload) < identity['bytes'] or len(payload) > 8*1024**2:
        raise ValueError('摘要没有收益或超出8MiB')
    return payload


def _terminal(objects, account):
    if account == 'wenjie':
        value, control = read_document(objects, account, policy.SSE+'COMPLETE.json')
        if value.get('acceptance',{}).get('passed') is not True or len(value.get('dates',[])) != 601:
            raise ValueError('沪市定参未完整验收')
        keys = [policy.SSE+n for n in ('runtime_parameters.json','FROZEN_KERNEL_SCALE_BUNDLE.json','FROZEN_STRUCTURAL_BUNDLE.json')]
        dates = value['dates']
    else:
        summary, control = read_document(objects, account, policy.F40+'run_summary.json')
        acceptance, _ = read_document(objects, account, policy.F40+'final_acceptance.json')
        if summary.get('status') != 'complete' or summary.get('completed_date_count') != 601 or acceptance.get('passed') is not True:
            raise ValueError('深市F40未完整验收')
        staged, _ = read_document(objects, account, policy.F40+'f40_stages.json')
        dates = staged['dates']
        keys = [policy.F40+n for n in ('runtime_parameters.json','calibration_bundle.json','identity.json')]
        keys.append('outputs/sirui/szse-t1-structural-20261026/structural-601-v8/runtime_parameters.json')
    preserved = [control]
    for key in keys:
        _, row = read_document(objects, account, key)
        preserved.append(row)
    return dates, preserved


def targets(objects, account, batch, dates):
    def day_targets(day):
        rows = []
        if account == 'wenjie':
            if batch == 'audits':
                for phase in ('kernel','structural'):
                    value, _ = read_document(objects, account, policy.SSE+phase+'/'+day+'/receipt.json.gz')
                    source = value['artifacts']['stocks']
                    rows.append(dict(key=source['path'].removeprefix(f'/home/{account}/hdd-store/'),sha256=source['sha256']))
                for stage in ('episode','anchor','cost','match_1'):
                    prefix = policy.SSE+'f40/f40_stages/'+stage+'/date='+day+'/'
                    value, _ = read_document(objects, account, prefix+'receipt.json')
                    rows.append(dict(key=prefix+'stock_audit.jsonl',sha256=value['audit_sha256']))
            elif batch == 'numeric':
                prefix = policy.SSE+'f40/f40_stages/cost/date='+day+'/'
                value, _ = read_document(objects, account, prefix+'receipt.json')
                rows.append(dict(key=prefix+'supports.npz',sha256=value['support_sha256']))
            elif batch == 'sources':
                prefix = policy.SSE+'daily_supports/date='+day+'/'
                value, _ = read_document(objects, account, prefix+'f40_sources.json')
                rows.append(dict(key=prefix+value['archive']['file'],sha256=value['archive']['sha256']))
                cache = policy.SSE+'f40/f40_episode_cache/date='+day+'/'
                page = objects.page(cache, delimiter='/', limit=20)
                if not page['complete'] or len(page['children']) != 1:
                    raise ValueError('episode身份目录覆盖不符')
                manifest, _ = read_document(objects, account, page['children'][0]+'manifest.json')
                rows.append(dict(key=page['children'][0]+manifest['archive']['file'],sha256=manifest['archive']['sha256']))
        elif batch == 'audits':
            prefix = policy.F40+'f40_stages/match_1/date='+day+'/'
            value, _ = read_document(objects, account, prefix+'receipt.json')
            rows.append(dict(key=prefix+'stock_audit.jsonl',sha256=value['audit_sha256']))
        return rows
    if batch in ('audits','sources') or batch == 'numeric' and account == 'wenjie':
        with ThreadPoolExecutor(max_workers=4) as pool:
            result = [row for group in pool.map(day_targets,dates) for row in group]
    elif batch == 'numeric':
        value, _ = read_document(objects, account, 'outputs/sirui/f40-full-period-20261024/storage-after-retirement.json')
        if value.get('schema') != 'f40-retained-calibration-storage-inventory-v1':
            raise ValueError('F40登记清单版本不符')
        keys = [key for key,size in value['entries'].items() if size >= 1024**2 and key.endswith('/supports.npz')]
        def build(key):
            value, _ = read_document(objects, account, key.rsplit('/',1)[0]+'/receipt.json')
            return dict(key=key,sha256=value['support_sha256'])
        with ThreadPoolExecutor(max_workers=4) as pool:
            result = list(pool.map(build, keys))
    elif batch == 'legacy':
        value, registry_source = read_document(objects, account, policy.LEGACY+'storage.json')
        if registry_source['sha256']!='90633f9597d8495c716389e92cde30ea944a0a0a0d0e4dff5735c19bf29ce911' or len(value['files'])!=2215:
            raise ValueError('旧 v2 来源登记身份改变')
        result = []
        for row in value['files']:
            key = row['path'].removeprefix('/home/wenjie/hdd-store/')
            if not key.startswith(policy.LEGACY):
                key = policy.LEGACY+key
            if row['bytes'] > 0 and key.endswith('.parquet') and any(key.startswith(policy.LEGACY+part+'/') for part in ('orders','v2','raw')):
                result.append(dict(key=key,sha256=row['sha256'],proof=dict(registry_source=registry_source)))
    elif batch == 'small-s3' and account == 'wenjie':
        result = [dict(key='outputs/sirui/sse-calibration-speed-20261025/p75-r20/'+name,
            retained_source='outputs/sirui/sse-calibration-speed-20261025/p75-r19/'+name) for name in ('f40-facts.tar.zst','supports.npz')]
    elif batch == 'small-s3':
        result = [dict(key=policy.BASELINE+f'old256/runs/{day}/speed-baseline-r02/panel_win0930_0935/shards/date={day}.telemetry.json.gz')
            for day in ('2024-03-20','2026-03-19','2026-06-15')]
        result.append(dict(key=policy.QUALIFICATION+'old256/runs/2026-04-22/qualification-r01/panel_win0930_0935/shards/date=2026-04-22.telemetry.json.gz'))
    else:
        raise ValueError('本账户不存在该批次')
    if len(result) != len({r['key'] for r in result}):
        raise ValueError('目标重复')
    for row in result:
        policy.category(account,row['key'])
    return sorted(result,key=lambda r:r['key'])


def reference_roots(account, batch):
    if account == 'wenjie':
        return {'audits':[policy.SSE+p for p in ('kernel/','structural/','f40/f40_stages/')],
            'numeric':[policy.SSE+'f40/f40_stages/cost/'],
            'sources':[policy.SSE+p for p in ('daily_supports/','f40/f40_episode_cache/')],
            'legacy':[policy.LEGACY+p+'/' for p in ('orders','v2','raw')],
            'small-s3':['outputs/sirui/sse-calibration-speed-20261025/p75-r20/']}[batch]
    return {'audits':[policy.F40+'f40_stages/match_1/'],
        'numeric':[policy.F40+'f40_stages/'+p+'/' for p in ('anchor','cost','episode')],
        'small-s3':[policy.BASELINE,policy.QUALIFICATION]}[batch]


def verify_preserved(objects, rows, *, full=True):
    def check(row):
        if objects.head(row['identity']['key']) != row['identity'] or full and objects.hash(row['identity']) != row['sha256']:
            raise ValueError('保留来源身份或完整 SHA 改变')
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(check,rows))


def prepare(objects, account, batch, control, *, workers=2, limit=None):
    control = Path(control)
    plan_path = control/'plan.json'
    if plan_path.exists():
        plan = json.loads(plan_path.read_bytes())
        if plan['bucket'] != account or plan['batch'] != batch:
            raise ValueError('恢复计划身份不符')
        return plan
    dates, preserved = _terminal(objects, account)
    selected = targets(objects,account,batch,dates)
    if limit is not None:
        selected = selected[:limit]
    roots = reference_roots(account,batch)
    checked_references([full_path(account,p) for p in roots],account=account)
    control.mkdir(parents=True,exist_ok=True)
    check_budget(control)
    account_state=objects.account()
    extra=EXPECTED[(account,batch)][1] if batch in ('numeric','audits') else 1024**3
    quota=account_state['details']['quota']['quota']
    concurrent_reserve=80_000_000_000
    if account_state['size']+extra+concurrent_reserve>quota:
        raise ValueError('维护峰值加现存业务与故障预留超过账户硬限')
    def build(item):
        checkpoint = control/'prepared'/(hashlib.sha256(item['key'].encode()).hexdigest()+'.json')
        if checkpoint.exists():
            row = json.loads(checkpoint.read_bytes())
            if objects.head(item['key']) != row['target']:
                raise ValueError('准备断点原对象身份改变')
            return row
        identity = objects.head(item['key'])
        filesystem_check(account,identity,objects)
        kind = policy.category(account,item['key'])
        sha = item.get('sha256')
        proof = dict(category=kind,**item.get('proof',{}))
        if kind in ('stocks','audit','telemetry'):
            sha = sha or objects.hash(identity)
            payload = audit_summary(objects,account,identity,sha)
            key = policy.CERTIFICATE+'summaries/'+hashlib.sha256(identity['key'].encode()).hexdigest()+'.json.gz'
            proof['replacement'] = put(objects,account,key,payload)
            proof['status'] = 'summarized'
        elif kind == 'supports':
            if identity['bytes'] > 512*1024**2:
                raise ValueError('单个数值支持超过512MiB热预算')
            with tempfile.TemporaryDirectory(prefix='numeric-encode-',dir=os.environ.get('SIRUI_F40_TEMP_ROOT')) as local:
                encoded = Path(local)/'supports.npz.gz'
                h,total = hashlib.sha256(),0
                with encoded.open('xb') as output, gzip.GzipFile(fileobj=output,mode='wb',compresslevel=6,mtime=0,filename='') as zipped:
                    with objects.request('GET','/'+account+'/'+identity['key'],headers={'If-Match':identity['etag']}) as source:
                        for block in iter(lambda:source.read(1024**2),b''):
                            total += len(block)
                            if total > identity['bytes']:
                                raise ValueError('数值支持超过登记大小')
                            h.update(block);zipped.write(block)
                if total != identity['bytes'] or h.hexdigest() != sha or objects.head(identity['key']) != identity:
                    raise ValueError('数值支持原始 SHA 改变')
                payload = encoded.read_bytes()
            if len(payload)+4096 >= identity['bytes']:
                proof.update(status='retained',reason='无损压缩没有净收益')
            else:
                proof.update(status='compressed',replacement=put(objects,account,identity['key']+'.gz',payload))
                value = dict(schema=policy.SCHEMA,account=account,key=identity['key'],category=kind,status='compressed',
                    original_sha256=sha,original_bytes=identity['bytes'],plan_sha256='0'*64,replacement=proof['replacement'])
                value['content_sha256'] = policy.content_hash(value)
                with policy.original_stream(full_path(account,identity['key']),record_value=value,objects=objects) as restored:
                    if hashlib.file_digest(restored,'sha256').hexdigest() != sha:
                        raise ValueError('无损恢复原 SHA 不符')
        else:
            proof['status'] = 'retired'
        row = dict(target=identity,sha256=sha or objects.hash(identity),classification='obsolete',
            reason='用户已批准结束历史完整重演和成功审计展开；冻结结果、数值和异常证据保留',proof=proof)
        if item.get('retained_source'):
            row['classification'] = 'duplicate'
            row['retained_source'] = objects.head(item['retained_source'])
            if objects.hash(row['retained_source']) != row['sha256']:
                raise ValueError('重复对象与保留来源完整 SHA 不同')
        durable_json(checkpoint,row)
        storage.emit('large_artifact_prepared',key=identity['key'],bytes=identity['bytes'],category=kind,status=proof['status'])
        return row
    with ThreadPoolExecutor(max_workers=workers) as pool:
        entries = list(pool.map(build,selected))
    expected_count, expected_bytes = EXPECTED[(account,batch)]
    if limit is None and ((expected_count is not None and len(entries) != expected_count) or sum(r['target']['bytes'] for r in entries) != expected_bytes):
        raise ValueError('本批对象数量或字节与批准范围不同')
    skipped = [r for r in entries if r['proof']['status'] == 'retained']
    entries = [r for r in entries if r not in skipped]
    plan = dict(schema='wangly-s3-cleanup-v1',retention_schema=policy.SCHEMA,bucket=account,batch=batch,
        allowed_prefixes=roots,protected_prefixes=[],entries=entries,retained=preserved,
        max_delete_bytes=sum(r['target']['bytes'] for r in entries),skipped=skipped,
        execution_revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip(),
        calibration_replay_retention_ended=batch in ('sources','legacy'),sample_limit=limit,
        budget=dict(account_summary=account_state,migration_peak_bound_bytes=extra,concurrent_and_fault_reserve_bytes=concurrent_reserve,
            rationale='为既有正式生产60GB包络及20GB故障空间作保守预留；额外迁移最多一份选中审计/数值正文，其他批次保留1GiB控制峰值'))
    verify_preserved(objects,preserved)
    durable_json(plan_path,plan)
    put(objects,account,policy.CERTIFICATE+account+'/'+control.name+'/plan.json',plan_path.read_bytes())
    check_budget(control)
    return plan


def register(objects,plan,control,plan_sha,*,workers=2):
    def publish(row):
        proof = row['proof'];target = row['target']
        value = dict(schema=policy.SCHEMA,account=plan['bucket'],key=target['key'],category=proof['category'],
            status=proof['status'],original_sha256=row['sha256'],original_bytes=target['bytes'],plan_sha256=plan_sha,
            revision=plan['execution_revision'],reason=row['reason'])
        if proof.get('replacement'):
            reference = proof['replacement']
            value['replacement'] = reference
        if row.get('retained_source'):
            value['retained_source'] = row['retained_source']
        registered = policy.record(full_path(plan['bucket'],target['key']))
        if registered is not None and registered != {**value,'content_sha256':policy.content_hash(value)}:
            raise ValueError('恢复凭证与本计划绑定不同')
        if proof.get('replacement'):
            reference = proof['replacement']
            if (objects.head(reference['identity']['key']) != reference['identity'] or registered is None
                    and objects.hash(reference['identity']) != reference['sha256']):
                raise ValueError('提交处置凭证前替代源失效')
        value = policy.publish_record(value)
        put(objects,plan['bucket'],policy.CERTIFICATE+'records/'+plan['bucket']+'/'+hashlib.sha256(target['key'].encode()).hexdigest()+'.json',raw_json(value))
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        list(pool.map(publish,plan['entries']))
    finally:
        pool.shutdown(wait=True,cancel_futures=True)
    if plan['batch']=='legacy':
        value=policy.end_legacy_scope(plan_sha256=plan_sha,revision=plan['execution_revision'])
        put(objects,plan['bucket'],policy.CERTIFICATE+'scope-retirements/wenjie-legacy.json',raw_json(value))


def validate_entry(row,plan,expected_sha=None,objects=None):
    validate_common(row,plan)
    if plan.get('retention_schema') != policy.SCHEMA or policy.category(plan['bucket'],row['target']['key']) != row['proof']['category']:
        raise ValueError('大型材料删除类别不符')
    value = policy.record(full_path(plan['bucket'],row['target']['key']))
    if value is None or value['original_sha256'] != row['sha256'] or value['original_bytes'] != row['target']['bytes']:
        raise ValueError('删除前缺少正确的处置凭证')
    if (value['status'] != row['proof']['status'] or value.get('replacement') != row['proof'].get('replacement')
            or expected_sha is not None and value['plan_sha256'] != expected_sha):
        raise ValueError('删除前处置凭证与本计划不符')
    if value.get('replacement') and objects is not None and objects.head(value['replacement']['identity']['key']) != value['replacement']['identity']:
        raise ValueError('删除前替代来源身份改变')


def apply(objects,control,expected_sha,*,workers=2):
    control = Path(control);plan_path = control/'plan.json'
    if digest(plan_path) != expected_sha:
        raise ValueError('删除计划 SHA 不符')
    plan = json.loads(plan_path.read_bytes());account=plan['bucket']
    if account != storage.BUCKET:
        raise ValueError('对象客户端与删除计划账户不符')
    verify_preserved(objects,plan['retained'])
    register(objects,plan,control,expected_sha,workers=workers)
    receipt_path=control/'receipt.json'
    existing=json.loads(receipt_path.read_bytes()) if receipt_path.exists() else {}
    if existing.get('complete'):
        if existing.get('plan_sha256')!=expected_sha or len(existing.get('removed',[]))!=len(plan['entries']):
            raise ValueError('已完成回执与本计划不符')
        if any(not objects.absent(row['target']['key']) for row in plan['entries']):
            raise ValueError('已完成批次有目标重新出现')
        put(objects,account,policy.CERTIFICATE+account+'/'+control.name+'/receipt-final.json',receipt_path.read_bytes())
        replacement_bytes=sum(r['proof'].get('replacement',{}).get('identity',{}).get('bytes',0) for r in plan['entries'])
        result=dict(existing)
        result.update(replacement_body_bytes=replacement_bytes,body_net_reduction=result.get('removed_bytes',0)-replacement_bytes,
            retained_full_hashes_verified=True,skipped=len(plan['skipped']))
        durable_json(control/'final.json',result)
        put(objects,account,policy.CERTIFICATE+account+'/'+control.name+'/final.json',(control/'final.json').read_bytes())
        return result
    reference_paths = [full_path(account,p) for p in plan['allowed_prefixes']]
    checked_references(reference_paths,account=account)
    original_delete = objects.delete
    entries={r['target']['key']:r for r in plan['entries']}
    def delete(identity):
        row=entries[identity['key']]
        replacement=row['proof'].get('replacement')
        if replacement:
            if objects.head(replacement['identity']['key']) != replacement['identity'] or objects.hash(replacement['identity']) != replacement['sha256']:
                raise ValueError('删除前替代正文完整 SHA 改变')
            if row['proof']['status']=='compressed':
                with policy.original_stream(full_path(account,identity['key']),objects=objects) as restored:
                    if hashlib.file_digest(restored,'sha256').hexdigest()!=row['sha256']:
                        raise ValueError('删除前恢复原字节 SHA 不符')
        filesystem_check(account,identity,objects)
        original_delete(identity)
    objects.delete = delete
    def receipt(path,value):
        durable_json(path,value)
        prefix = policy.CERTIFICATE+account+'/'+control.name+'/'
        prepared = value.get('prepared')
        if prepared:
            name = hashlib.sha256(prepared['key'].encode()).hexdigest()
            put(objects,account,prefix+'journal/'+name+'-prepared.json',raw_json(dict(plan_sha256=expected_sha,verified=prepared)))
        elif value.get('removed'):
            last = value['removed'][-1]
            name = hashlib.sha256(last['key'].encode()).hexdigest()
            put(objects,account,prefix+'journal/'+name+'-removed.json',raw_json(dict(plan_sha256=expected_sha,verified=last)))
        if value.get('complete'):
            put(objects,account,prefix+'receipt-final.json',Path(path).read_bytes())
    previous = json.loads(receipt_path.read_bytes()) if receipt_path.exists() else {}
    removed = {r['key'] for r in previous.get('removed',[])}
    pending = previous.get('prepared')
    remaining = [r for r in plan['entries'] if r['target']['key'] not in removed and not
        (pending and pending['key']==r['target']['key'] and objects.absent(pending['key']))]
    prefetch = PrefetchedHashes(objects,remaining,workers=workers) if all(r['classification']=='obsolete' for r in remaining) else objects
    try:
        result = storage.apply(prefetch,plan_path,receipt_path,expected_sha,
            reference_check=lambda roots:checked_references(roots,account=account),entry_validator=lambda row,p:validate_entry(row,p,expected_sha,objects),receipt_writer=receipt)
    finally:
        if isinstance(prefetch,PrefetchedHashes):prefetch.close()
    verify_preserved(objects,plan['retained'])
    replacement_bytes = sum(r['proof'].get('replacement',{}).get('identity',{}).get('bytes',0) for r in plan['entries'])
    result.update(replacement_body_bytes=replacement_bytes,body_net_reduction=result.get('removed_bytes',0)-replacement_bytes,
        retained_full_hashes_verified=True,skipped=len(plan['skipped']))
    durable_json(control/'final.json',result)
    put(objects,account,policy.CERTIFICATE+account+'/'+control.name+'/final.json',(control/'final.json').read_bytes())
    return result


def verify(objects,control,expected_sha,*,workers=2):
    control=Path(control);path=control/'plan.json'
    if digest(path)!=expected_sha:
        raise ValueError('验收计划 SHA 不符')
    plan=json.loads(path.read_bytes());account=plan['bucket']
    if account!=storage.BUCKET or not json.loads((control/'receipt.json').read_bytes()).get('complete'):
        raise ValueError('批次账户或删除终态不符')
    def check(row):
        key=row['target']['key'];source=full_path(account,key)
        validate_entry(row,plan,expected_sha,objects)
        if not objects.absent(key):
            raise ValueError('验收目标仍存在')
        status=row['proof']['status']
        if status=='compressed':
            with policy.original_stream(source,objects=objects) as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest()!=row['sha256']:
                    raise ValueError('删除后数值原字节恢复不符')
        elif status=='summarized':
            raw=policy.summary_payload(source)
            if row['proof']['category']=='audit':
                if policy.audit_matches(source,row['sha256']) is not True:
                    raise ValueError('删除后阶段审计签收不符')
            elif row['proof']['category']=='stocks':
                if json.loads(gzip.decompress(raw)).get('original_sha256')!=row['sha256']:
                    raise ValueError('删除后逐股摘要来源不符')
        else:
            from algobench.formal_artifact_retirement import HistoricalArtifactRetiredError
            try:policy.require_full(source)
            except HistoricalArtifactRetiredError:pass
            else:raise ValueError('到期正文旧入口未拒绝完整重演')
        return row['proof']['category']
    with ThreadPoolExecutor(max_workers=workers) as pool:
        categories=dict(Counter(pool.map(check,plan['entries'])))
    verify_preserved(objects,plan['retained'])
    result=dict(passed=True,objects=len(plan['entries']),categories=categories,original_sha256_preserved=True,
        retired_full_read_rejected=True,execution_revision=plan['execution_revision'])
    durable_json(control/'verification.json',result)
    put(objects,account,policy.CERTIFICATE+account+'/'+control.name+'/verification.json',(control/'verification.json').read_bytes())
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('prepare','apply','verify'))
    parser.add_argument('--account',choices=tuple(policy.UIDS),required=True)
    parser.add_argument('--batch',choices=BATCHES,required=True)
    parser.add_argument('--control',type=Path,required=True)
    parser.add_argument('--workers',type=int,choices=(1,2,3,4),default=2)
    parser.add_argument('--plan-sha256')
    parser.add_argument('--limit',type=int)
    args=parser.parse_args()
    if os.getuid()!=policy.UIDS[args.account] or Path.home()!=Path('/home')/args.account:
        raise ValueError('运行账户不符')
    if (args.account,args.batch) not in EXPECTED or args.limit is not None and args.limit<=0:
        raise ValueError('批次或样本范围不符')
    objects=BoundedReads(client(args.account))
    if args.mode=='prepare':
        result=prepare(objects,args.account,args.batch,args.control,workers=args.workers,limit=args.limit)
        storage.emit('large_plan_ready',objects=len(result['entries']),bytes=result['max_delete_bytes'],sha256=digest(args.control/'plan.json'))
    elif args.mode=='apply':
        if args.limit is not None:
            raise ValueError('删除入口不接受临时范围覆盖')
        result=apply(objects,args.control,args.plan_sha256,workers=args.workers)
        storage.emit('large_cleanup_complete',removed_bytes=result['removed_bytes'],body_net_reduction=result['body_net_reduction'])
    else:
        result=verify(objects,args.control,args.plan_sha256,workers=args.workers)
        storage.emit('large_cleanup_verified',**result)


if __name__=='__main__':
    main()
