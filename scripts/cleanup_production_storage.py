"""按固定对象清单无损压缩生产日志并退役通过 Z5 的 r05 输出。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
from algobench import formal_large_artifact_retention as policy
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.formal_factor_run_schedule import SOURCES
from cleanup_s3_retired_trials import client, filesystem_check
from retire_large_s3_artifacts import put, raw_json, checked_references, BoundedReads

MOUNT = Path('/home/wangly/hdd-store')
PREFIX = policy.PRODUCTION_CERTIFICATE
AUDIT = ROOT/'reports/2026-11/2026-11-03-storage-audit-evidence'
EXPECTED = {'logs': (3606, 15_341_116_320), 'r05': (3553, 11_057_861_647)}
READER_FILES = ('因子/algobench/src/algobench/artifact_io.py',
    '因子/algobench/src/algobench/formal_large_artifact_retention.py',
    '因子/algobench/src/algobench/formal_object_inventory.py',
    'scripts/release_model328_order_audits.py')
_PROGRESS_LOCK = threading.Lock()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def item_id(key):
    return sha(key.encode())


def catalog(batch):
    name = 'wangly-production-log-heads.jsonl.gz' if batch == 'logs' else 'wangly-r05-panel-heads.jsonl.gz'
    encoded = (AUDIT/name).read_bytes()
    index = json.loads((AUDIT/'evidence-index.json').read_bytes())
    entry = next(row for row in index['files'] if row['file'] == name)
    if len(encoded) != entry['bytes'] or sha(encoded) != entry['sha256']:
        raise ValueError('approved object catalog differs from its committed evidence')
    selected = {}
    for line in gzip.decompress(encoded).splitlines():
        document = json.loads(line)
        for row in document.get('rows', []):
            identity = row['current'];key = identity['key']
            if batch == 'logs' and (key.endswith('.gz') or not identity['bytes']):
                continue
            expected_kind = 'production-log' if batch == 'logs' else 'r05-panel'
            if (policy.category('wangly', key) != expected_kind or key in selected
                    or identity.get('uid') != '1007' or not stat.S_ISREG(int(identity.get('mode') or '0'))):
                raise ValueError('object catalog is repeated or outside the approved category')
            selected[key] = identity
    rows = [selected[key] for key in sorted(selected)]
    if (len(rows), sum(v['bytes'] for v in rows)) != EXPECTED[batch]:
        raise ValueError('approved object count or bytes differ')
    return rows, sha(encoded)


def reference(objects, key):
    identity = objects.head(key)
    return dict(identity=identity, sha256=objects.hash(identity))


def verify_reference(objects, value, *, full=True):
    if objects.head(value['identity']['key']) != value['identity']:
        raise ValueError('retained native identity changed')
    if full and objects.hash(value['identity']) != value['sha256']:
        raise ValueError('retained content SHA changed')


def gate_reference(objects, path):
    raw = Path(path).read_bytes();value = json.loads(raw)
    from compare_factor_computation_panels import frozen_contract
    if (value.get('schema_version') != 'r05-retirement-z5-acceptance-v1'
            or value.get('passed') is not True or len(value.get('dates', [])) != 323
            or len(set(value['dates'])) != 323 or value.get('gate_violations') != []
            or len(value.get('columns', [])) != 344 or value.get('raw_factor_values_written') is not False
            or value.get('frozen_contract') != frozen_contract()
            or value.get('content_sha256') != policy.content_hash({k:v for k,v in value.items() if k != 'content_sha256'})):
        raise ValueError('r05 requires the complete passed Z5 gate')
    result = put(objects, 'wangly', PREFIX+'z5/COMPLETE.json', raw)
    return dict(key=result['identity']['key'], sha256=result['sha256'], passed=True, dates=323,
        identity=result['identity'])


def initialize(objects, control, batch, *, gate=None, workers=4):
    control = Path(control);control.mkdir(parents=True, exist_ok=True)
    path = control/'plan.json'
    targets, source_sha = catalog(batch)
    if path.exists():
        plan = json.loads(path.read_bytes())
        if (plan.get('batch') != batch or plan.get('catalog_sha256') != source_sha or plan['targets'] != targets):
            raise ValueError('existing cleanup plan scope differs')
        return plan, sha(path.read_bytes())
    selected_root = policy.PRODUCTION if batch == 'logs' else policy.R05
    if batch == 'r05' and gate is None:
        raise ValueError('r05 cleanup has no accepted Z5 reference')
    days = sorted({row['key'].split('/days/')[1][:10] if '/days/' in row['key'] else
        row['key'].split('date=')[1][:10] for row in targets if '/days/' in row['key'] or 'date=' in row['key']})
    keys = [selected_root+'run_identity.json', selected_root+'production_progress.json']
    for day in days:
        keys.append(selected_root+'production_days/'+day+'/inventory.json')
    with objects.request('GET', '/wangly/'+selected_root+'production_days/'+days[0]+'/inventory.json') as stream:
        source_names = json.load(stream)['source_receipts'].keys()
    if set(source_names) != {*SOURCES, 'model328'}:
        raise ValueError('accepted source inventory differs from the formal contract')
    keys.extend(selected_root+'day_receipts/'+day+'/'+source+'/receipt.json' for day in days for source in source_names)
    keys.extend(('outputs/sirui/f40-full-period-20261024/calibration/runtime_parameters.json',
        'outputs/sirui/szse-t1-structural-20261026/structural-601-v8/runtime_parameters.json'))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        preserved = list(pool.map(lambda key: reference(objects, key), keys))
    if gate:
        preserved.append(dict(identity=gate['identity'], sha256=gate['sha256']))
    plan = dict(schema_version='production-storage-cleanup-v1', batch=batch, account='wangly',
        revision=subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT, text=True).strip(),
        catalog_sha256=source_sha, targets=targets, preserved=preserved, z5_gate=gate,
        max_delete_bytes=sum(v['bytes'] for v in targets), signed_inventory_identity_preserved=True,
        physical_size_accounting='native replacement identities and final additions ledger')
    durable_json(path, plan)
    put(objects, 'wangly', PREFIX+batch+'/plan.json', path.read_bytes())
    return plan, sha(path.read_bytes())


def certificate_for(plan, plan_sha, identity, original_sha, replacement=None):
    value = dict(schema=policy.SCHEMA, account='wangly', key=identity['key'],
        category=policy.category('wangly', identity['key']), status='compressed' if replacement else 'retired',
        original_sha256=original_sha, original_bytes=identity['bytes'], original_identity=identity,
        plan_sha256=plan_sha, plan_revision=plan['revision'],
        reason='accepted original bytes preserved losslessly' if replacement else 'Z5 passed; old output payload retired')
    if replacement:value['replacement'] = replacement
    if plan['batch'] == 'r05':value['z5_gate'] = plan['z5_gate']
    return value


def validate_prepared(plan, plan_sha, row):
    record = policy.validate_record(row['record'])
    target = next((v for v in plan['targets'] if v['key'] == record['key']), None)
    if record['plan_sha256'] != plan_sha or record['original_identity'] != target:
        raise ValueError('prepared object differs from the fixed plan')
    if plan['batch'] == 'r05' and record['z5_gate'] != plan['z5_gate']:
        raise ValueError('prepared r05 object uses another Z5 gate')
    return record


def prepare_one(objects, plan, plan_sha, identity, control, hot):
    key = identity['key'];path = control/'prepared'/(item_id(key)+'.json')
    if path.exists():
        row = json.loads(path.read_bytes());record = validate_prepared(plan, plan_sha, row)
        if record.get('replacement'):verify_reference(objects, record['replacement'])
        return row
    if objects.head(key) != identity:
        raise ValueError('source changed since the approved live catalog')
    started, cpu = time.monotonic(), time.thread_time();replacement = None
    if plan['batch'] == 'logs':
        if identity['bytes'] > 32*1024**2:
            raise ValueError('log object exceeds the verified memory bound')
        with objects.request('GET', '/wangly/'+key, headers={'If-Match':identity['etag']}) as source:
            raw = source.read(identity['bytes']+1)
        if len(raw) != identity['bytes'] or objects.head(key) != identity:
            raise ValueError('source changed during complete read')
        original_sha = sha(raw);encoded = gzip.compress(raw, compresslevel=6, mtime=0)
        if len(encoded)+4096 >= len(raw):
            raise ValueError('log compression has no bounded net saving')
        replacement = put(objects, 'wangly', key+'.gz', encoded)
    else:
        original_sha = objects.hash(identity)
    value = certificate_for(plan, plan_sha, identity, original_sha, replacement)
    provisional = {**value, 'content_sha256':policy.content_hash(value)}
    if replacement:
        with policy.original_stream(str(MOUNT/key), objects=objects, record_value=provisional,
                maximum_bytes=32*1024**2) as restored:
            if hashlib.file_digest(restored, 'sha256').hexdigest() != original_sha:
                raise ValueError('restored original bytes differ')
    record = policy.publish_record(value)
    published = put(objects, 'wangly', PREFIX+plan['batch']+'/registry/'+item_id(key)+'.json', raw_json(record))
    row = dict(record=record, persistent_prepared=published, preparation_wall_seconds=time.monotonic()-started,
        preparation_cpu_seconds=time.thread_time()-cpu)
    durable_json(path, row)
    return row


def reader_ready():
    main = Path('/home/wangly/src/sirui-quant-research')
    checked_references([str(main)], account='wangly')
    for relative in READER_FILES:
        if (main/relative).read_bytes() != (ROOT/relative).read_bytes():
            raise ValueError('canonical runtime has not adopted the verified lossless reader')


def apply_one(objects, plan, plan_sha, identity, control):
    key = identity['key'];name = item_id(key);path = control/'prepared'/(name+'.json')
    if not path.exists():raise ValueError('object has no durable preparation')
    row = json.loads(path.read_bytes());record = validate_prepared(plan, plan_sha, row)
    verify_reference(objects, row['persistent_prepared'])
    proof = policy.record(str(MOUNT/key))
    if proof != record:raise ValueError('authoritative reader certificate differs')
    receipt = control/'removed'/(name+'.json')
    if record.get('replacement'):
        with policy.original_stream(str(MOUNT/key), objects=objects, maximum_bytes=32*1024**2,
                expected_sha256=record['original_sha256']) as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != record['original_sha256']:
                raise ValueError('prepared replacement cannot restore the accepted source')
    if not objects.absent(key):
        if objects.head(key) != identity or objects.hash(identity) != record['original_sha256']:
            raise ValueError('delete source content differs from the complete preparation')
        checked_references([str(MOUNT/key)], account='wangly')
        projection = filesystem_check('wangly', identity, objects)
        durable_json(control/'pending'/(name+'.json'), dict(plan_sha256=plan_sha, record_sha256=row['persistent_prepared']['sha256'], target=identity))
        objects.delete(identity)
    else:
        projection = dict(recovered_from_durable_prepared=True)
    if not objects.absent(key):raise ValueError('deleted object still exists')
    if record['status'] == 'compressed':
        actual = ObjectPublication.for_path(MOUNT/key).readback_sha256(MOUNT/key)
        if actual != record['original_sha256']:raise ValueError('normal historical reader SHA differs after deletion')
    else:
        from algobench.formal_artifact_retirement import HistoricalArtifactRetiredError
        try:policy.require_full(str(MOUNT/key))
        except HistoricalArtifactRetiredError:pass
        else:raise ValueError('retired full output reader did not reject replay')
    result = dict(key=key, bytes=identity['bytes'], original_sha256=record['original_sha256'],
        plan_sha256=plan_sha, source_absent=True, original_read_contract_verified=True)
    # The immutable S3 certificate is the prepared receipt; a missing completion receipt is recoverable.
    published = put(objects, 'wangly', PREFIX+plan['batch']+'/removed/'+name+'.json', raw_json(result))
    durable_json(receipt, dict(**result, receipt=published, projection=projection))
    return result


def process(objects, plan, plan_sha, control, hot, phase, *, workers=4, limit=None):
    if phase == 'apply':reader_ready()
    paths = plan['targets'];selected = []
    for identity in paths:
        name = item_id(identity['key'])
        if phase == 'apply' and not (control/'prepared'/(name+'.json')).exists():continue
        if phase == 'apply' and (control/'removed'/(name+'.json')).exists():continue
        selected.append(identity)
        if limit and len(selected) >= limit:break
    start, cpu = time.monotonic(), time.process_time();completed = 0;logical = 0
    def one(identity):
        nonlocal completed, logical
        if phase == 'prepare':result = prepare_one(objects, plan, plan_sha, identity, control, hot)
        else:result = apply_one(objects, plan, plan_sha, identity, control)
        with _PROGRESS_LOCK:
            completed += 1;logical += identity['bytes']
            durable_json(control/(phase+'-progress.json'), dict(phase=phase, completed=completed,
                selected=len(selected), logical_bytes=logical, wall_seconds=time.monotonic()-start, last_key=identity['key']))
        return result
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for _ in pool.map(one, selected):pass
    result = dict(phase=phase, completed=completed, selected=len(selected), source_bytes=logical,
        wall_seconds=time.monotonic()-start, cpu_seconds=time.process_time()-cpu, workers=workers)
    result['average_effective_cores'] = result['cpu_seconds']/max(result['wall_seconds'],1e-9)
    durable_json(control/(phase+'-last.json'), result)
    return result


def admit(objects, control, batch):
    state=objects.account();details=state['details']
    if details.get('versioning') or details.get('versioningSuspended'):
        raise ValueError('versioned storage requires a separate cleanup contract')
    quota=details['quota']['quota']
    with objects.request('GET','/wangly/'+policy.PRODUCTION+'production_progress.json') as source:
        progress=json.load(source)
    # Preserve the accepted historical conservative bound and cover the signed 82-day extension.
    floor=progress['storage']['conservative_bytes']+6_000_000_000
    extra=EXPECTED[batch][1] if batch=='logs' else 64*1024**2
    peak=max(state['size'],floor)+extra+20_000_000_000
    q=subprocess.check_output(['quota','-w'],text=True)
    row=next(line for line in q.splitlines() if '/dev/' in line).split()
    free=(int(row[3])-int(row[1]))*1024
    if peak>=quota or free<1024**3+256*1024**2:
        raise ValueError('conservative S3 peak or personal system reserve is insufficient')
    value=dict(account_summary=state,accepted_account_floor_bytes=floor,incremental_coverage_reserve_bytes=6_000_000_000,
        migration_bound_bytes=extra,other_tasks_and_fault_reserve_bytes=20_000_000_000,
        conservative_peak_bytes=peak,quota_bytes=quota,system_available_bytes=free,
        bytecode_and_control_budget_bytes=256*1024**2,system_quota=q)
    durable_json(control.parent/'admission.json',value)
    return value


def verify(objects, plan, plan_sha, control, *, workers=4):
    def one(identity):
        key=identity['key'];path=control/'removed'/(item_id(key)+'.json')
        if not path.exists():return False
        receipt=json.loads(path.read_bytes())
        if receipt['plan_sha256'] != plan_sha or not objects.absent(key):
            raise ValueError('completion receipt or exact source absence differs')
        verify_reference(objects, receipt['receipt'])
        row=json.loads((control/'prepared'/(item_id(key)+'.json')).read_bytes())
        record=validate_prepared(plan,plan_sha,row)
        if record['status']=='compressed':
            if ObjectPublication.for_path(MOUNT/key).readback_sha256(MOUNT/key)!=record['original_sha256']:
                raise ValueError('normal archived reader changed')
        return True
    with ThreadPoolExecutor(max_workers=workers) as pool:
        done=sum(pool.map(one,plan['targets']))
        list(pool.map(lambda value:verify_reference(objects,value),plan['preserved']))
    result=dict(passed=done==len(plan['targets']),removed=done,expected=len(plan['targets']),
        removed_bytes=sum(v['bytes'] for v in plan['targets'] if (control/'removed'/(item_id(v['key'])+'.json')).exists()),
        original_inventory_and_source_receipts_unchanged=True,plan_sha256=plan_sha)
    durable_json(control/'verification.json',result)
    return result


def verify_resume(objects,control):
    """走正式旧 runner 的签收加载和库存续跑入口，只读三个代表日。"""
    from algobench.formal_factor_run_schedule import ReceiptStore
    from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE,load_corrected344_manifest
    import run_corrected344_factor_production as production
    from release_model328_order_audits import CleanupPublication
    publisher=CleanupPublication(str(MOUNT),'sirui-wangly/wangly',objects)
    root=MOUNT/policy.PRODUCTION
    identity=publisher.read_json(root/'run_identity.json')
    store=ReceiptStore(root,control/'resume-hot',identity,load_corrected344_manifest(CURRENT_METHOD_SCOPE),publisher=publisher)
    dates=identity['canonical_dates'];selected=[dates[0],dates[len(dates)//2],dates[-1]]
    for day in selected:
        for source in (*SOURCES,'model328'):
            if store.load(day,source) is None:raise ValueError('accepted source would recompute on resume')
        path=root/'production_days'/day/'inventory.json'
        record,digest=publisher.read_json(path,with_sha256=True);own=objects.head(path.relative_to(MOUNT).as_posix())
        expected=dict(record_path=str(path),record_sha256=digest,record_identity=own,
            objects=len(record['artifacts'])+1,bytes=sum(r['bytes'] for r in record['artifacts'])+own['bytes'])
        production.reconcile_signed_inventory(objects,store,day,expected,record['registered_attempts'])
    result=dict(passed=True,dates=selected,sources_per_day=5,accepted_sources=15,
        signed_inventory_reconciliation=True,factor_computation_calls=0,doris_queries=0)
    durable_json(control/'resume-verification.json',result)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--batch',choices=EXPECTED,required=True)
    p.add_argument('--phase',choices=['prepare','apply','verify','resume'],required=True)
    p.add_argument('--control',type=Path,required=True)
    p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--z5-gate',type=Path)
    p.add_argument('--workers',type=int,default=4)
    p.add_argument('--limit',type=int)
    args=p.parse_args()
    if (os.getuid()!=1007 or Path.home()!=Path('/home/wangly') or not 1<=args.workers<=8
            or args.control!=Path('/home/wangly/.local/state/sirui/storage-cleanup-20261103-01a19d05')/args.batch
            or args.hot!=Path('/tmp/wangly-storage-cleanup-20261103-01a19d05/migration')
            or args.limit is not None and args.limit<=0):
        raise ValueError('cleanup account, exact task roots or concurrency differs')
    args.control.mkdir(parents=True,exist_ok=True);args.hot.mkdir(parents=True,exist_ok=True)
    os.environ['SIRUI_F40_TEMP_ROOT']=str(args.hot)
    os.environ['SIRUI_CLEANUP_ADDITIONS']=str(args.control.parent/'additions.jsonl')
    objects=BoundedReads(client('wangly'))
    admit(objects,args.control,args.batch)
    gate=gate_reference(objects,args.z5_gate) if args.batch=='r05' and args.z5_gate else None
    plan,plan_sha=initialize(objects,args.control,args.batch,gate=gate,workers=args.workers)
    result=(verify_resume(objects,args.control) if args.phase=='resume' else
        verify(objects,plan,plan_sha,args.control,workers=args.workers) if args.phase=='verify' else
        process(objects,plan,plan_sha,args.control,args.hot,args.phase,workers=args.workers,limit=args.limit))
    print(json.dumps(result),flush=True)
    return 0 if result.get('passed',True) else 1


if __name__=='__main__':
    raise SystemExit(main())
