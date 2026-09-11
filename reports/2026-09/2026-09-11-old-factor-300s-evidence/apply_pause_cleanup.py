"""Delete explicitly inventoried superseded payloads; preserve audit and cache evidence."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import subprocess
import time

BASE=Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank')
SEAL=BASE/'optimization-audit-20260911/pause-d3950ebf'
MOUNT=Path('/home/wenjie/hdd-store')
HOT=Path('/home/wenjie/.cache/sirui-f40')
PLAN=SEAL/'cleanup_plan.json'
assert hashlib.sha256(PLAN.read_bytes()).hexdigest()=='1fd0388ead49fa656416529b70180d1e803ec8ff44d59665c8bead6ae4ba81bd'
plan=json.loads(PLAN.read_text())


def save(path, value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')


def target(path):
    return 'quota/wenjie/'+str(path.relative_to(MOUNT))


def check(row):
    path=Path(row['path'])
    assert not path.is_symlink()
    resolved=path.resolve()
    boundary=BASE if row['kind'] in ('superseded_order_audit','redundant_factor_block','completed_publication_probe') else HOT if row['kind']=='regenerable_jit' else Path('/tmp')
    resolved.relative_to(boundary.resolve())
    assert all(not resolved.is_relative_to(Path(p)) for p in plan['retained_baselines'])
    info=path.stat()
    assert info.st_uid==os.getuid() and info.st_size==row['bytes']
    return path


additions=[]
for root in sorted(BASE.glob('full-*')):
    if str(root) in plan['retained_baselines']:
        continue
    if not (root/'run_identity.json').exists():
        continue
    for path in (root/'panel_win0930_0935/factor_blocks').rglob('*.parquet'):
        assert not path.is_symlink() and path.stat().st_uid==os.getuid()
        additions.append(dict(path=str(path),bytes=path.stat().st_size,kind='redundant_factor_block',
            run_root=str(root),reason='retain final panel shards, version identity and manifests; block payload is redundant'))
for path in (BASE/'optimization-20260911').rglob('*.parquet'):
    assert not path.is_symlink() and path.stat().st_uid==os.getuid()
    additions.append(dict(path=str(path),bytes=path.stat().st_size,kind='completed_publication_probe',
        sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
save(SEAL/'cleanup_reviewed_additions.json',additions)
files=plan['files']+additions
assert len({r['path'] for r in files})==len(files)
for row in files:
    check(row)
for proc in Path('/proc').iterdir():
    if not proc.name.isdigit():
        continue
    try:
        if proc.stat().st_uid!=os.getuid():
            continue
        command=(proc/'cmdline').read_bytes().replace(b'\0',b' ').decode()
        assert not any(name in command for name in ('scripts/run_open5m_raw_bank.py --config','benchmark_launcher-diagnostic-v1.py --run-name','benchmark_launcher-af942ee3.py --run-name')), 'active factor process '+proc.name
    except (FileNotFoundError,PermissionError,UnicodeDecodeError):
        pass

for root in {row.get('run_root') for row in files if row.get('run_root')}:
    selected=[row for row in files if row.get('run_root')==root]
    save(Path(root)/'payload_retirement.json',dict(status='retirement_in_progress',
        cleanup_plan=str(PLAN),reviewed_additions=str(SEAL/'cleanup_reviewed_additions.json'),
        retained_baselines=plan['retained_baselines'],files=len(selected),bytes=sum(r['bytes'] for r in selected),
        resumable=False,retained='final panel shards, matching caches and references, profiles, identities, manifests, logs'))

started=time.time()
remote=[row for row in files if Path(row['path']).is_relative_to(MOUNT)]
batches=[remote[i:i+64] for i in range(0,len(remote),64)]


def remove_batch(batch):
    paths=[check(row) for row in batch]
    result=subprocess.run(['mc','rm','--force','--json',*[target(path) for path in paths]],
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=120)
    if result.returncode:
        raise RuntimeError('explicit object removal failed')
    return dict(paths=[str(path) for path in paths],bytes=sum(r['bytes'] for r in batch))


completed=[]
with (SEAL/'cleanup_delete.jsonl').open('a') as log:
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(remove_batch,batches):
            completed.extend(result['paths'])
            log.write(json.dumps(result)+'\n');log.flush()
    for row in files:
        if row in remote:
            continue
        path=check(row)
        path.unlink()
        completed.append(str(path))
        log.write(json.dumps(dict(paths=[str(path)],bytes=row['bytes']))+'\n')
for root in map(Path,plan['trees']):
    boundary=HOT if root.is_relative_to(HOT) else Path('/tmp')
    root.resolve().relative_to(boundary.resolve())
    assert root!=boundary and not root.is_symlink()
    for path in sorted(root.rglob('*'),key=lambda p:len(p.parts),reverse=True):
        assert path.is_dir() and not path.is_symlink(), 'unexpected retained file '+str(path)
        path.rmdir()
    root.rmdir()

# Read the object service directly; FUSE directory caches are not deletion proof.
parents={str(Path(row['path']).parent) for row in remote}
remaining=[]
for start in range(0,len(parents),32):
    selected=sorted(parents)[start:start+32]
    result=subprocess.run(['mc','ls','--recursive','--json',*[target(Path(p))+'/' for p in selected]],
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,timeout=120)
    assert result.returncode==0
    for line in result.stdout.splitlines():
        row=json.loads(line)
        assert row.get('status')!='error'
        if row.get('type')=='file' and str(row.get('key','')).endswith('.parquet'):
            remaining.append(row)
assert not remaining, 'planned parquet objects remain'
assert len(completed)==len(files)
for root in {row.get('run_root') for row in files if row.get('run_root')}:
    path=Path(root)/'payload_retirement.json'
    record=json.loads(path.read_text());record.update(status='retired',completed_unix=time.time(),object_absence_verified=True)
    save(path,record)
record=dict(passed=True,started_unix=started,completed_unix=time.time(),
    files=len(files),bytes=sum(r['bytes'] for r in files),object_absence_verified=True,
    empty_local_trees_removed=len(plan['trees']),
    totals={kind:dict(files=sum(r['kind']==kind for r in files),bytes=sum(r['bytes'] for r in files if r['kind']==kind))
        for kind in sorted({r['kind'] for r in files})},
    quota_after=subprocess.run(['quota','-vs'],capture_output=True,text=True).stdout)
save(SEAL/'cleanup_result.json',record)
print(json.dumps(record),flush=True)
