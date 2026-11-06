"""Project signed factor-bank inputs during the approved one-core wangly window."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO/'因子/algobench/src'),str(REPO/'lv2_snapshot_workspace/src')]
from algobench.durable_control import durable_json
from algobench.artifact_io import ObjectPublication
from build_factor_result_collection import load_collection
from algobench.formal_model328_sources import source_panel_frame
from sirui_trading_window import BEIJING, seconds_until_allowed
import pandas as pd
import pyarrow as pa

FACTORS = tuple(name+'__side_'+side+'__den_all_orders__win_0930_0935'
                for name in ('f54_algo_union_strength','f126_algo_shock_withdrawal','f133_directional_taker_net')
                for side in ('buy','sell'))
CONTROL = Path('/home/wangly/.local/state/sirui/szse344-b6-stage1-20261105-01a1a9ba')
CGROUP = Path('/sys/fs/cgroup/user.slice/user-1007.slice/user@1007.service/app.slice')
STAGE1_SCOPE = 'guard-sz344-b6-stage1-r03-7c4c3421.scope'
R2_REPORT = REPO/'research/factor-candidates/reviews/2026-11-06-batch1b-acceptance-r2.json'
_STOP = False


def model_scopes():
    return [p for p in CGROUP.glob('guard-*.scope') if model_unit(p.name)]


def model_unit(name):
    return any(marker in name.lower() for marker in ('b6', 'w5', 'stage2'))


def active_model_jobs():
    """Check the account's model units, scheduled work, and standalone launchers."""
    units = subprocess.check_output([
        'systemctl', '--user', 'list-units', '--type=scope,timer,service',
        '--all', '--plain', '--no-legend',
    ], text=True, timeout=5)
    jobs = []
    for line in units.splitlines():
        fields = line.split()
        if len(fields) >= 4 and model_unit(fields[0]):
            name, _, active, _ = fields[:4]
            if name.endswith('.timer') or active in ('active', 'activating', 'deactivating'):
                jobs.append(name)
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            args = (proc/'cmdline').read_bytes().split(b'\0')
        except (FileNotFoundError, ProcessLookupError):
            continue
        if any(arg.rsplit(b'/', 1)[-1] in (
            b'run_szse344_stage1.py', b'run_szse344_stage2.py', b'run_szse344_w5.py',
        ) for arg in args):
            jobs.append(f'pid:{proc.name}')
    return jobs


def require_model_idle():
    jobs = active_model_jobs()
    if jobs:
        raise ValueError('B6/W5 activity has priority: ' + ', '.join(jobs))


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def checked_projection(raw, expected_sha256, mapping):
    if sha(raw)!=expected_sha256:
        raise ValueError('signed full source checksum differs')
    frame = pd.read_parquet(io.BytesIO(raw),columns=['date','code',*mapping])
    return project_frame(frame,mapping)


def project_frame(frame, mapping):
    if list(mapping.values())!=list(FACTORS) or len(mapping)!=6:
        raise ValueError('exact six-column signed mapping required')
    if not set(['date','code',*mapping])<=set(frame.columns):
        raise ValueError('signed source lacks required projection columns')
    result = frame[['date','code',*mapping]].rename(columns=mapping).copy()
    if result.empty or result[['date','code']].isna().any().any() or result.duplicated(['date','code']).any():
        raise ValueError('signed projection keys must be unique and nonmissing')
    return result


def recover_record(record, *, source_sha256, request_sha256):
    if record['source_sha256']!=source_sha256 or record['request_sha256']!=request_sha256:
        raise ValueError('projection recovery input identity differs')
    p = Path(record['path'])
    if p.stat().st_size!=record['bytes'] or sha(p.read_bytes())!=record['sha256']:
        raise ValueError('completed projection checksum differs')
    return record


def stage1_finished():
    scope = CGROUP/STAGE1_SCOPE
    if scope.exists():
        raise ValueError('B6 stage1 scope still exists')
    for active in model_scopes():
        raise ValueError('another B6 scope exists; model line has priority')
    progress_path = CONTROL/'progress.json'
    progress = json.loads(progress_path.read_text()) if progress_path.exists() else {}
    complete_path = CONTROL/'complete.json'
    complete = json.loads(complete_path.read_text()) if complete_path.exists() else {}
    if not (progress.get('completed')==182 and progress.get('expected')==182 or complete.get('status')=='await_stage2_approval'):
        raise ValueError('B6 stage1 did not complete; wait for user/controller')


def stop_requested(deadline):
    if _STOP or time.monotonic()>=deadline:
        return True
    return bool(model_scopes())


def request_stop(*_):
    global _STOP
    _STOP = True


def wait_for_coordinator(release, root, deadline):
    """Expose the real guard unit before any signed input is read."""
    own = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    scope = Path(own).name
    if not scope.startswith('guard-') or not scope.endswith('.scope'):
        raise ValueError('projection must be inside its guarded scope')
    durable_json(root/'ready.json',dict(scope=scope,pid=os.getpid(),account='wangly',release_file=str(release)))
    print(json.dumps(dict(event='ready_for_coordinator',scope=scope)),flush=True)
    hold_deadline=min(deadline,time.monotonic()+120)
    while not release.exists():
        if stop_requested(hold_deadline):
            raise ValueError('coordinator did not release the projection window')
        time.sleep(.2)
    stage1_finished()
    return scope


def enforce_window(scope, deadline, finished, *, check_model_jobs=False):
    """End this scope promptly even when a native input read is still blocked."""
    while not finished.wait(.5):
        try:
            stop = stop_requested(deadline) or (check_model_jobs and bool(active_model_jobs()))
        except (OSError, subprocess.SubprocessError):
            stop = True
        if stop:
            subprocess.run(['systemctl','--user','stop',scope],timeout=10,check=False)
            return


def source_admission(root):
    from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
    own=Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    scope=Path('/sys/fs/cgroup')/own.lstrip('/')
    cpu=(scope/'cpu.max').read_text().split()
    if cpu[0]=='max' or int(cpu[0])!=int(cpu[1]):raise ValueError('one-core source scope required')
    if int((scope/'memory.max').read_text())!=4<<30 or (scope/'memory.swap.max').read_text().strip()!='0':
        raise ValueError('source scope requires four GiB and zero swap')
    scopes=[]
    for p in CGROUP.glob('*.scope'):
        if 'populated 1' not in (p/'cgroup.events').read_text():continue
        values=(p/'cpu.max').read_text().split()
        if p.name=='init.scope':continue
        if values[0]=='max':raise ValueError('another active source scope has an unbounded CPU quota')
        scopes.append(dict(scope=p.name,cpu=int(values[0])/int(values[1])))
    if sum(r['cpu'] for r in scopes)>16:raise ValueError('account source CPU admission exceeds sixteen cores')
    account_memory=int(Path('/sys/fs/cgroup/user.slice/user-1007.slice/memory.current').read_text())
    if account_memory+(4<<30)>128<<30:raise ValueError('source account memory headroom insufficient')
    quota=subprocess.check_output(['quota','-w'],text=True)
    row=next(line.split() for line in quota.splitlines() if '/dev/' in line)
    free=(int(row[3])-int(row[1]))*1024
    if free<SYSTEM_FREE_RESERVE_BYTES+(16<<20):raise ValueError('source system disk reserve insufficient')
    capacity=os.statvfs('/tmp');tmp_free=capacity.f_bavail*capacity.f_frsize
    if tmp_free<4<<30:raise ValueError('source tmpfs peak reserve insufficient')
    receipt=Path(sys.prefix).parent/'COMPLETE.json';environment=json.loads(receipt.read_text())
    lock_sha=sha((REPO/'requirements/server-py314.lock').read_bytes())
    if not environment['complete'] or environment['lock_sha256']!=lock_sha:
        raise ValueError('source default environment identity differs')
    proof=dict(account='wangly',at=datetime.now(BEIJING).isoformat(),scopes=scopes,
        cpu=1,memory_max=4<<30,swap=0,account_memory_current_bytes=account_memory,
        system_free_bytes=free,tmp_free_bytes=tmp_free,lock_sha256=lock_sha,
        python=sys.executable,source_hdd_writes=0,temporary_peak_budget_bytes=4<<30)
    durable_json(root/'preflight.json',proof)
    return proof


def write_projected(frame, path, *, attempt=None):
    if path.exists():
        if attempt is None:
            raise ValueError('uncommitted output exists; preserve it for inspection')
        pd.testing.assert_frame_equal(frame, pd.read_parquet(path), check_exact=True)
    else:
        suffix = '.parquet.partial' if attempt is None else f'.parquet.{attempt}.partial'
        temporary = path.with_suffix(suffix)
        if temporary.exists():
            raise ValueError('uncommitted partial output exists; preserve it for inspection')
        frame.to_parquet(temporary,index=False,compression='zstd')
        pd.testing.assert_frame_equal(frame,pd.read_parquet(temporary),check_exact=True)
        temporary.replace(path)
    return dict(path=str(path),bytes=path.stat().st_size,sha256=sha(path.read_bytes()),rows=len(frame))


def physical_inventory(collection, request, deadline, days=None):
    rows=[]
    expected={r['date']:r for r in request['source_receipts']}
    if set(expected)!=set(collection.dates):
        raise ValueError('signed receipt request does not cover the collection')
    for day in collection.dates:
        if days is not None and day not in days:
            continue
        if stop_requested(deadline):
            raise ValueError('window ended during physical inventory')
        store=collection.store_for(day)
        source='old' if collection.exchange=='XSHE' else 'model328'
        marker=store.read_json(store._base(day,source)/'COMMIT.json')
        receipt_path=store.root/store._base(day,source)/'receipt.json'
        binding=expected[day]
        if str(receipt_path)!=binding['path'] or store.identity_hash!=binding['bank_identity_sha256']:
            raise ValueError('physical receipt differs from the prepared signed index')
        receipt,receipt_sha=store.publisher.read_json(receipt_path,with_sha256=True)
        if marker['receipt_sha256']!=receipt_sha or marker['run_identity_sha256']!=store.identity_hash:
            raise ValueError('signed source receipt or COMMIT changed')
        if (receipt.get('status')!='accepted' or receipt.get('business_correctness_passed') is not True
                or receipt.get('resource_passed') is not True or receipt.get('date')!=day
                or receipt.get('source')!=source or receipt.get('run_identity_sha256')!=store.identity_hash
                or receipt.get('stock_keys_sha256')!=store.identity['stock_keys_sha256'][day]):
            raise ValueError('source receipt is not scientifically accepted')
        panels=[r for r in receipt['artifacts'] if r['role']=='panel']
        if len(panels)!=1:
            raise ValueError('one signed source panel required')
        artifact=panels[0]
        size=store.publisher.object_size(artifact['path'])
        if size!=artifact['bytes']:
            raise ValueError('physical source size differs from its signed receipt')
        mapping={}
        for name in FACTORS:
            feature=next(r for r in store.manifest['features'] if r['model_column']==('old__'+name if source=='old' else name))
            original=feature.get('original_column',feature['model_column'])
            if original not in receipt['columns']:
                raise ValueError('receipt does not bind the required original column')
            mapping[original]=name
        rows.append(dict(date=day,artifact=artifact,physical_bytes=size,receipt_path=str(receipt_path),
                         receipt_sha256=receipt_sha,original_to_output=mapping))
    return rows


def rebuild_baseline(plan_bytes, request_sha):
    """Bind the missing dates to the original, committed projection receipts."""
    plan = json.loads(plan_bytes)
    original_bytes = R2_REPORT.read_bytes()
    if sha(original_bytes) != plan['report_sha256']:
        raise ValueError('original projection report checksum differs')
    report = json.loads(original_bytes)
    original = report['projection']['manifest']
    if not original['complete'] or original['request_sha256'] != request_sha:
        raise ValueError('original projection and request differ')
    dates = plan['days']
    if len(dates) != 654 or len(set(dates)) != len(dates):
        raise ValueError('rebuild requires the exact 654 missing projection dates')
    rows = {r['id']: r for r in original['records'] if r['kind'] == 'factor_projection'}
    retained = {r['id'] for r in report['transport']['local_relay']}
    if len(rows) != 683 or set(dates) != set(rows) - retained:
        raise ValueError('rebuild dates differ from the original missing projection set')
    return {day: rows[day] for day in dates}


def rebuild_comparison(record, original):
    keys = ('source_path', 'source_sha256', 'receipt_path', 'receipt_sha256',
            'original_to_output', 'model_to_original', 'rows')
    if any(record[key] != original[key] for key in keys):
        raise ValueError('rebuilt projection differs from the original source or row identity')
    same_bytes = record['sha256'] == original['sha256']
    return dict(original_projection_sha256=original['sha256'], original_projection_sha_match=same_bytes,
                exact_signed_source_row_value_match=True,
                sha_difference_reason=None if same_bytes else
                'Parquet bytes differ. Exact ordered keys, dtypes and values match the signed source projection; the original r2 Parquet was removed.')


def prepare_copies(items, root, state, completed, request_sha, already_transferred, deadline):
    """Every unprojected input has a full verified hash before projection starts."""
    for item in items:
        if stop_requested(deadline):
            return False
        name='copy-'+item['sha256']+'-'+Path(item['path']).name
        identifier='copy:'+item['sha256']+':'+item['path']
        if identifier in completed:
            recover_record(completed[identifier],source_sha256=item['sha256'],request_sha256=request_sha)
            continue
        target=root/name
        publication=ObjectPublication.for_path(item['path'])
        if target.exists():
            if sha(target.read_bytes())!=item['sha256']:
                raise ValueError('unregistered copy differs; preserve it for inspection')
            if publication.readback_sha256(item['path'])!=item['sha256']:
                raise ValueError('duplicate source full checksum differs')
        else:
            publication.stage_verified(item['path'],target,
                expected_sha256=item['sha256'],maximum_bytes=item['bytes'])
        if target.stat().st_size!=item['bytes']:
            raise ValueError('unprojected file size differs')
        record=dict(id=identifier,path=str(target),bytes=target.stat().st_size,sha256=sha(target.read_bytes()),
            source_path=item['path'],source_sha256=item['sha256'],request_sha256=request_sha,kind=item['kind'])
        state['records'].append(record);completed[identifier]=record
        if sum(r['bytes'] for r in state['records'])+already_transferred>3<<30:
            raise ValueError('copy transfer budget exceeded')
        durable_json(root/'projection-manifest.json',state)
        print(json.dumps(dict(stage='copy_verified',completed=len(completed),bytes=record['bytes'])),flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request',type=Path,required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--revision',required=True)
    parser.add_argument('--release-file',type=Path,required=True)
    parser.add_argument('--rebuild-plan',type=Path)
    parser.add_argument('--maximum-seconds',type=int,default=1740)
    a = parser.parse_args()
    if os.getuid()!=1007 or Path.home()!=Path('/home/wangly'):
        raise ValueError('approved wangly window required')
    if subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=a.revision:
        raise ValueError('executing revision differs')
    if not 0<a.maximum_seconds<=1800 or seconds_until_allowed(datetime.now(BEIJING)):
        raise ValueError('runtime or trading-window admission failed')
    if a.root.parent!=Path('/tmp') or not a.root.name.startswith('wangly-fc-round18-a-') or a.root.is_symlink():
        raise ValueError('projection root outside registered temporary namespace')
    stage1_finished()
    if a.rebuild_plan is not None:
        require_model_idle()
    deadline=time.monotonic()+a.maximum_seconds
    signal.signal(signal.SIGTERM,request_stop)
    signal.signal(signal.SIGINT,request_stop)
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    raw_request=a.request.read_bytes();request=json.loads(raw_request);request_sha=sha(raw_request)
    root=a.root;root.mkdir(parents=True,exist_ok=True)
    if a.release_file.parent!=root:
        raise ValueError('coordinator release must be inside the task root')
    if a.release_file.exists():
        raise ValueError('each attempt requires a fresh coordinator release file')
    scope=wait_for_coordinator(a.release_file,root,deadline)
    if a.rebuild_plan is not None:
        require_model_idle()
    finished=threading.Event()
    monitor=threading.Thread(target=enforce_window,args=(scope,deadline,finished),
        kwargs={'check_model_jobs': a.rebuild_plan is not None}, daemon=True)
    monitor.start()
    try:
        source_admission(root)
        project_inputs(a,request,request_sha,root,deadline)
    finally:
        finished.set();monitor.join(timeout=2)


def project_inputs(a, request, request_sha, root, deadline):
    plan_bytes = a.rebuild_plan.read_bytes() if a.rebuild_plan is not None else None
    baseline = rebuild_baseline(plan_bytes, request_sha) if plan_bytes is not None else None
    rebuild_sha = sha(plan_bytes) if plan_bytes is not None else None
    state_path=root/'projection-manifest.json'
    state=json.loads(state_path.read_text()) if state_path.exists() else dict(
        schema='factor-candidates-batch1b-projection-v1',request_sha256=request_sha,
        collection=request['collection'],records=[],complete=False)
    if state['request_sha256']!=request_sha:
        raise ValueError('projection request changed across resume')
    if state_path.exists() and state.get('rebuild_plan_sha256') != rebuild_sha:
        raise ValueError('rebuild plan changed across resume')
    if baseline is not None:
        state['rebuild_plan_sha256'] = rebuild_sha
    collection_path=Path(request['collection']['path'])
    publisher=ObjectPublication.for_path(collection_path)
    document,identity=publisher.read_json(collection_path,with_sha256=True)
    if identity!=request['collection']['sha256']:
        raise ValueError('signed collection checksum differs')
    local_collection=root/'signed-collection.json'
    local_collection.write_text(json.dumps(document),encoding='utf-8')
    collection=load_collection(local_collection,hot_root=root/'receipt-hot')
    if len(collection.dates)!=683 or collection.dates[0]!='2024-01-02' or collection.dates[-1]!='2026-10-30':
        raise ValueError('signed collection must cover exactly 683 formal days')
    completed={r['id']:r for r in state['records']}
    started=datetime.now(BEIJING).isoformat()
    inventory=physical_inventory(collection,request,deadline,days=baseline)
    if baseline is not None:
        for row in inventory:
            original = baseline[row['date']]
            if (row['artifact']['path'] != original['source_path'] or
                    row['artifact']['sha256'] != original['source_sha256'] or
                    row['receipt_sha256'] != original['receipt_sha256'] or
                    row['original_to_output'] != original['original_to_output']):
                raise ValueError('rebuild source receipt differs from r2: ' + row['date'])
    durable_json(root/'physical-source-manifest.json',dict(complete=True,request_sha256=request_sha,
        files=inventory,count=len(inventory),bytes=sum(r['physical_bytes'] for r in inventory)))
    print(json.dumps(dict(stage='physical_inventory_verified',files=len(inventory))),flush=True)
    copies_ready = baseline is not None or prepare_copies(
        request.get('copy_files',[]),root,state,completed,request_sha,
        request.get('already_transferred_unique_bytes',0),deadline)
    if copies_ready:
        for row in inventory:
            if stop_requested(deadline):
                break
            day=row['date'];artifact=row['artifact'];mapping=row['original_to_output']
            if day in completed:
                recover_record(completed[day],source_sha256=artifact['sha256'],request_sha256=request_sha)
                continue
            store=collection.store_for(day);store.hot_root.mkdir(parents=True,exist_ok=True)
            frame=source_panel_frame(store,artifact,columns=['date','code',*mapping])
            projected=project_frame(frame,mapping)
            attempt = a.release_file.name if baseline is not None else None
            record=write_projected(projected,root/(day+'.parquet'),attempt=attempt)
            source='old' if collection.exchange=='XSHE' else 'model328'
            record.update(id=day,source_path=artifact['path'],source_sha256=artifact['sha256'],
                          receipt_path=row['receipt_path'],receipt_sha256=row['receipt_sha256'],
                          original_to_output=mapping,model_to_original={('old__'+v if source=='old' else v):k for k,v in mapping.items()},
                          request_sha256=request_sha,kind='factor_projection')
            if baseline is not None:
                record.update(rebuild_comparison(record, baseline[day]))
            state['records'].append(record);completed[day]=record
            state.update(started=started,updated=datetime.now(BEIJING).isoformat(),revision=a.revision)
            if sum(r['bytes'] for r in state['records'])+request.get('already_transferred_unique_bytes',0)>3<<30:
                raise ValueError('projection transfer budget exceeded')
            durable_json(state_path,state)
            print(json.dumps(dict(stage='projected',files=sum(r['kind']=='factor_projection' for r in state['records']),day=day,bytes=record['bytes'])),flush=True)
    complete = (set(completed) == set(baseline) if baseline is not None
                else len(completed) == 683 + len(request.get('copy_files', [])))
    state.update(complete=complete,
        stopped=stop_requested(deadline),ended=datetime.now(BEIJING).isoformat(),revision=a.revision,
        output_bytes=sum(r['bytes'] for r in state['records']))
    durable_json(state_path,state)
    if not state['complete']:
        raise SystemExit(3)


if __name__=='__main__':
    main()
