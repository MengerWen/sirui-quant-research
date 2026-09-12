"""Retire inventoried old-bank payloads and regenerable caches with identity receipts."""
from pathlib import Path, PurePosixPath
from concurrent.futures import ThreadPoolExecutor
import argparse
import collections
import hashlib
import json
import os
import stat
import subprocess
import time

BASE = Path('/home/wenjie/.cache/sirui-f40/production-preparation-20260912')
HOT = BASE.parent
MOUNT = Path('/home/wenjie/hdd-store')
PREFIX = 'outputs/sirui/old-factor-bank/'
ROOT = MOUNT / PREFIX
EVIDENCE = ROOT / 'cleanup-production-20260912-r01'
REPO = Path('/home/wenjie/src/sirui-quant-research')
KEEP = {
    'full-c67c5524-20260113-e8c16q24p1-m80k20-pub16-direct-gzip-r01',
    'full-c67c5524-20260422-e8c16q24p1-m80k20-pub16-direct-gzip-r01',
}


def save(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
    if path.is_relative_to(MOUNT):
        target = 'quota/wenjie/' + str(path.relative_to(MOUNT))
        mc('pipe', target, data=raw)
        assert hashlib.sha256(mc('cat', target)).digest() == hashlib.sha256(raw).digest()
    else:
        path.write_bytes(raw)


def mc(*args, data=None):
    p = subprocess.run(['mc', *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if p.returncode:
        raise RuntimeError('mc ' + args[0] + ' failed: ' + p.stderr.decode(errors='replace')[:300])
    return p.stdout


def publish(name, raw):
    target = 'quota/wenjie/' + str((EVIDENCE / name).relative_to(MOUNT))
    mc('pipe', target, data=raw)
    assert hashlib.sha256(mc('cat', target)).digest() == hashlib.sha256(raw).digest()


def identity(row):
    return {k: row.get(k) for k in ('key', 'size', 'etag', 'lastModified', 'type')}


def processes(selected=()):
    selected = set(selected)
    forbidden = {'run_guarded.py', 'benchmark_launcher.py', 'run_open5m_raw_bank.py',
        'f40_capture_launcher.py', 'f40_capture_runner.py', 'production_launcher.py'}
    for p in Path('/proc').iterdir():
        if not p.name.isdecimal() or int(p.name) == os.getpid():
            continue
        try:
            if p.stat().st_uid != os.getuid():
                continue
            args = [a.decode(errors='replace') for a in (p / 'cmdline').read_bytes().split(b'\0') if a]
            assert not any(Path(a).name in forbidden for a in args), ('active business/guard process', p.name)
            assert not any(s in a for s in selected for a in args), ('referenced cleanup target', p.name)
            paths = []
            for f in [p / 'cwd', *(p / 'fd').iterdir()]:
                try:
                    paths.append(os.readlink(f).removesuffix(' (deleted)'))
                except OSError:
                    pass
            for line in (p / 'maps').read_text().splitlines():
                columns = line.split(None, 5)
                if len(columns) == 6:
                    paths.append(columns[5].removesuffix(' (deleted)'))
            assert not selected.intersection(paths), ('open cleanup target', p.name)
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            pass


def scan_root(name):
    rows = []
    raw = mc('ls', '--recursive', '--json', 'quota/wenjie/' + PREFIX + name + '/')
    for line in raw.splitlines():
        r = json.loads(line)
        assert r['status'] == 'success'
        if not r['key'].startswith(name + '/'):
            r['key'] = name + '/' + r['key'].lstrip('/')
        rows.append(identity(r))
    return rows


def object_json(key):
    return json.loads(mc('cat', 'quota/wenjie/' + PREFIX + key))


def local_row(path, reason):
    s = path.lstat()
    assert stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid()
    return dict(path=str(path), bytes=s.st_size, inode=s.st_ino, device=s.st_dev,
        mtime_ns=s.st_mtime_ns, reason=reason)


def plan():
    processes()
    assert not subprocess.check_output(['git', 'status', '--porcelain'], cwd=REPO).strip()
    objects = [identity(r) for r in json.loads((BASE / 'objects-inventory.json').read_text())]
    by_key = {r['key']: r for r in objects}
    assert len(by_key) == len(objects)
    retained = {}
    for name in sorted(KEEP):
        a = object_json(name + '/FACTOR_BANK_RESULT.json')
        c = object_json(name + '/factor_exact_comparison.json')
        l = object_json(name + '/launcher_result.json')
        assert a['business_correctness_passed'] and a['full_universe'] and c['passed']
        assert a['business_revision'] == 'c67c5524523d54b89fb6fadfca1af92a786d4013'
        assert l['exit_code'] == l['acceptance_exit_code'] == 0
        for r in a['factor_files']:
            assert hashlib.sha256(mc('cat', 'quota/wenjie/' + str(Path(r['path']).relative_to(MOUNT)))).hexdigest() == r['sha256']
        retained[name] = dict(acceptance=a, comparison=c, launcher=l)
    roots = sorted({r['key'].split('/')[0] for r in objects
        if r['key'].startswith(('full-', 'canary-', 'diagnostic-', 'profile-', 'explore-'))} - KEEP)

    def terminal(name):
        records = {}
        for file in ('run_identity.json', 'result.json', 'launcher_result.json', 'guard_manifest.path'):
            row = by_key.get(name + '/' + file)
            if row is None or row['size'] > 2 * 1024**2:
                continue
            raw = mc('cat', 'quota/wenjie/' + PREFIX + row['key'])
            if file == 'guard_manifest.path':
                path = Path(raw.decode().strip())
                path.relative_to(MOUNT / 'outputs/sirui/algobench/reports/guard')
                g = json.loads(path.read_text())
                assert g.get('end_ts') and g.get('exit_code') is not None, name
                records['guard'] = dict(path=str(path), exit_code=g['exit_code'], end_ts=g['end_ts'])
            else:
                records[file] = json.loads(raw)
        return name, records

    with ThreadPoolExecutor(max_workers=10) as pool:
        terminals = dict(pool.map(terminal, roots))
    selected = []
    reasons = collections.Counter()
    for r in objects:
        parts = PurePosixPath(r['key']).parts
        if len(parts) < 2 or parts[0] not in terminals or r['type'] == 'folder':
            continue
        record = terminals[parts[0]]
        if not record or not ('guard' in record or 'result.json' in record or 'launcher_result.json' in record):
            continue
        suffix = PurePosixPath(r['key']).suffix
        reason = None
        if parts[1] == 'derived_day_buckets' and suffix == '.parquet':
            reason = 'retired trial order audit; current complete accepted days and historical final panels retained'
        elif parts[1] == 'derived_day_buckets' and suffix == '.json' and r['size'] > 1024**2:
            reason = 'retired payload manifest; compact acceptance and exact-comparison receipts retained'
        elif parts[1] == 'f40_matches' and suffix == '.parquet':
            reason = 'retired trial matching payload; production computes its own matches without reuse'
        elif parts[1] == 'panel_win0930_0935' and 'factor_blocks' in parts and suffix == '.parquet':
            reason = 'redundant factor block; published final panel retained'
        elif parts[1] == 'panel_win0930_0935' and r['key'].endswith(('.telemetry.json', '.telemetry.json.gz')):
            reason = 'superseded stock telemetry; current complete accepted telemetry and historical performance receipts retained'
        elif parts[1] == 'formal_multiwindow' and suffix == '.json' and r['size'] > 1024**2:
            reason = 'retired duplicate full manifest; run identity and compact completion result retained'
        if reason:
            selected.append(dict(**r, reason=reason, run_root=parts[0]))
            reasons[reason] += r['size']

    local = []
    for directory, dirs, files in os.walk(HOT, followlinks=False):
        p = Path(directory)
        if p == HOT:
            dirs[:] = [d for d in dirs if d not in {
                'python-runtime-cp314-20260911-r02', BASE.name,
                'history-c67c5524-20240102-20260630-e8c16q24p1-m80k20-pub16-r01',
                'frozen-parameters-200-b086eab-r19', 'frozen-parameters-200-b086eab-r18'}]
        dirs[:] = [d for d in dirs if not (p / d).is_symlink()]
        for name in files:
            q = p / name
            if q.is_symlink():
                continue
            if q.suffix in {'.nbc', '.nbi', '.pyc'}:
                local.append(local_row(q, 'regenerable compiled cache'))
            elif p.is_relative_to(HOT / 'optimization-20260912') and q.suffix in {'.npy', '.npz', '.arrow'}:
                local.append(local_row(q, 'completed diagnostic numeric capture; probe results and metadata retained'))
    for p in Path('/tmp').iterdir():
        if not p.name.startswith('sirui-raw-bank-') or p.is_symlink() or p.lstat().st_uid != os.getuid():
            continue
        if p.name.startswith('sirui-raw-bank-history-'):
            continue
        for d, dirs, files in os.walk(p, followlinks=False):
            assert not any((Path(d) / n).is_symlink() for n in dirs + files)
            for name in files:
                local.append(local_row(Path(d) / name, 'retired temporary extraction and candidate spool'))
    paths = [str(ROOT / r['key']) for r in selected] + [r['path'] for r in local]
    processes(paths)
    result = dict(created_unix=time.time(), retained_runs=retained, retired_run_states=terminals,
        objects=selected, local_files=local, object_count=len(selected),
        object_bytes=sum(r['size'] for r in selected), local_count=len(local),
        local_bytes=sum(r['bytes'] for r in local), object_reason_bytes=dict(reasons))
    save(BASE / 'cleanup-plan.json', result)
    print(json.dumps({k: result[k] for k in ('object_count', 'object_bytes', 'local_count', 'local_bytes', 'object_reason_bytes')}), flush=True)


def apply():
    started = time.monotonic()
    p = json.loads((BASE / 'cleanup-plan.json').read_text())
    assert set(p['retained_runs']) == KEEP
    assert not subprocess.check_output(['git', 'status', '--porcelain'], cwd=REPO).strip()
    processes()
    version = mc('version', 'info', 'quota/wenjie').decode()
    assert 'is un-versioned' in version
    original = {r['key']: identity(r) for r in json.loads((BASE / 'objects-inventory.json').read_text())}
    selected = {r['key']: r for r in p['objects']}
    assert len(selected) == len(p['objects'])
    affected = sorted({r['run_root'] for r in p['objects']})
    with ThreadPoolExecutor(max_workers=12) as pool:
        before = {r['key']: r for rows in pool.map(scan_root, affected + sorted(KEEP)) for r in rows}
    for key, r in before.items():
        assert identity(r) == original[key], ('changed object before cleanup', key)
    assert selected.keys() <= before.keys()
    for key in selected:
        assert '..' not in PurePosixPath(key).parts and not key.startswith('/')
        assert PurePosixPath(key).parts[0] not in KEEP
        assert identity(selected[key]) == before[key]
    for r in p['local_files']:
        q = Path(r['path'])
        assert not q.is_symlink() and q.resolve() == q
        assert q.is_relative_to(HOT) or (q.is_relative_to('/tmp') and q.parts[2].startswith('sirui-raw-bank-'))
        assert local_row(q, r['reason']) == r
    processes([str(ROOT / k) for k in selected] + [r['path'] for r in p['local_files']])
    publish('cleanup-plan.json', (BASE / 'cleanup-plan.json').read_bytes())
    publish('objects-before.json', json.dumps(before).encode())
    publish('retire_old_payloads.py', Path(__file__).read_bytes())
    for name in affected:
        save(ROOT / name / 'payload_retirement.json', dict(status='retirement_in_progress',
            reason='old trial payloads retired for full-history production; final panel and audit receipts retained',
            cleanup_plan=str(EVIDENCE / 'cleanup-plan.json'), retained_complete_runs=sorted(KEEP)))
    targets = ('\n'.join('quota/wenjie/' + PREFIX + k for k in sorted(selected)) + '\n').encode()
    dry = mc('rm', '--json', '--force', '--stdin', '--dry-run', data=targets)
    publish('dry-run.jsonl', dry)
    print(json.dumps(dict(event='deletion_preflight_passed', objects=len(selected), bytes=p['object_bytes'])), flush=True)
    deleted = mc('rm', '--json', '--force', '--stdin', data=targets)
    publish('object-delete-receipts.jsonl', deleted)
    for r in p['local_files']:
        q = Path(r['path'])
        assert local_row(q, r['reason']) == r
        q.unlink()
    with ThreadPoolExecutor(max_workers=12) as pool:
        after = {r['key']: r for rows in pool.map(scan_root, affected + sorted(KEEP)) for r in rows}
    assert not selected.keys() & after.keys()
    retained = {k: r for k, r in before.items() if k not in selected and not k.endswith('/payload_retirement.json')}
    assert all(after.get(k) == r for k, r in retained.items()), 'retained objects changed'
    assert all(not Path(r['path']).exists() for r in p['local_files'])
    for name in affected:
        save(ROOT / name / 'payload_retirement.json', dict(status='retired', completed_unix=time.time(),
            resumable=False, payload_absence_verified=True, cleanup_plan=str(EVIDENCE / 'cleanup-plan.json'),
            retained_complete_runs=sorted(KEEP), final_panel_and_evidence_retained=True))
    summary = dict(passed=True, deleted_objects=len(selected), deleted_object_bytes=p['object_bytes'],
        deleted_local_files=len(p['local_files']), deleted_local_bytes=p['local_bytes'],
        retained_objects_verified=len(retained), retired_runs=len(affected), retained_complete_runs=sorted(KEEP),
        seconds=time.monotonic()-started, evidence_root=str(EVIDENCE), versioning=version,
        quota_after=subprocess.run(['quota', '-vs'], capture_output=True, text=True).stdout)
    save(BASE / 'cleanup-result.json', summary)
    publish('cleanup-result.json', (BASE / 'cleanup-result.json').read_bytes())
    publish('objects-after.json', json.dumps(after).encode())
    print(json.dumps(summary), flush=True)


def finalize():
    """Verify completed deletions and seal receipts without issuing another delete."""
    started = time.monotonic()
    p = json.loads((BASE / 'cleanup-plan.json').read_text())
    processes()
    before = json.loads(mc('cat', 'quota/wenjie/' + str((EVIDENCE / 'objects-before.json').relative_to(MOUNT))))
    selected = {r['key'] for r in p['objects']}
    affected = sorted({r['run_root'] for r in p['objects']})
    with ThreadPoolExecutor(max_workers=12) as pool:
        after = {r['key']: r for rows in pool.map(scan_root, affected + sorted(KEEP)) for r in rows}
    assert not selected.intersection(after)
    assert all(not Path(r['path']).exists() for r in p['local_files'])
    retained = {k: r for k, r in before.items() if k not in selected and not k.endswith('/payload_retirement.json')}
    assert all(after.get(k) == r for k, r in retained.items()), 'retained objects changed'
    def seal(name):
        save(ROOT / name / 'payload_retirement.json', dict(status='retired', completed_unix=time.time(),
            resumable=False, payload_absence_verified=True, cleanup_plan=str(EVIDENCE / 'cleanup-plan.json'),
            retained_complete_runs=sorted(KEEP), final_panel_and_evidence_retained=True))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(seal, affected))
    summary = dict(passed=True, deleted_objects=len(selected), deleted_object_bytes=p['object_bytes'],
        deleted_local_files=len(p['local_files']), deleted_local_bytes=p['local_bytes'],
        retained_objects_verified=len(retained), retired_runs=len(affected), retained_complete_runs=sorted(KEEP),
        final_verification_seconds=time.monotonic()-started, evidence_root=str(EVIDENCE),
        finalization_issues_no_delete=True,
        quota_after=subprocess.run(['quota', '-vs'], capture_output=True, text=True).stdout)
    save(BASE / 'cleanup-result.json', summary)
    publish('cleanup-result.json', (BASE / 'cleanup-result.json').read_bytes())
    publish('objects-after.json', json.dumps(after).encode())
    publish('retire_old_payloads.py', Path(__file__).read_bytes())
    print(json.dumps(summary), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--apply', action='store_true')
    modes.add_argument('--finalize', action='store_true')
    args = parser.parse_args()
    finalize() if args.finalize else apply() if args.apply else plan()

