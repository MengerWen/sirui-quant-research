"""Archive terminal calibration hot files, reusing verified persistent F40 members."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile

from cleanup_calibration_storage import checked_stat, digest, no_references, verify_row, write_json


BASE = Path('/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1')
RUN = BASE / 'full-601d-exact-20261011T1209Z'
SOURCE = BASE / 'full-601d-20261010T1330Z' / 'calibration' / 'daily_supports'
ARCHIVES = Path('/home/wangly/hdd-store/outputs/sirui/cleanup-archives')
BENCHMARK_HOT = 'wangly-remaining-stage-acceptance-20261011T0910Z'
HOT_NAMES = (
    'wangly-structural-resume-full-601d-exact-20261011T1209Z',
    'wangly-launch-full-601d-exact-20261011T1209Z.log',
    'wangly-layered-reuse-acceptance-20261011T1210Z',
    'wangly-exact-date-quantile-linux-20261011T1205Z',
    'wangly-structural-resume-full-601d-remaining-20261011T0927Z',
    'wangly-full-601d-remaining-20261011T0927Z-launcher.log',
    'wangly-remaining-stage-acceptance-20261011T0910Z',
    'wangly-grouped-formal-full-601d-20261010T1330Z',
    'wangly-grouped-formal-full-601d-20261010T1325Z',
    'wangly-normal-60s-f010bbbc-20261010T1035Z',
    'wangly-global-estimate-summary-12b3ef2b.tar',
    'wangly-collection-overlap-summary-bd174420.tar',
    'wangly-f40-pipeline-summary-bd174420.tar',
    'wangly-action-projection-summary-c3b70dc9-20261010.tar',
    'wangly-structural-normal-3184ee9f-20261010',
    'wangly-old-factor-parameters-b1e88253-full',
    'wangly-old-factor-parameters-b1e88253-canary',
)


def terminal_proof():
    seal = json.loads((RUN / 'SEALED.json').read_text())
    result = json.loads((RUN / 'calibration/result.json').read_text())
    guard = json.loads((RUN / 'guard_manifest.json').read_text())
    acceptance = json.loads((RUN / 'calibration/final_acceptance.json').read_text())
    if (seal['status'] != 'sealed' or not seal['writers_exited'] or not result['passed']
            or result['selected_date_count'] != 601 or guard['exit_code'] != 0
            or not acceptance['passed']):
        raise ValueError('formal calibration is not terminal and accepted')
    if digest(RUN / 'evidence/SHA256SUMS') != seal['manifest_sha256']:
        raise ValueError('formal seal changed')
    if digest(RUN / 'calibration/runtime_parameters_v2.json') != seal['runtime_parameters_file_sha256']:
        raise ValueError('formal runtime changed')
    return {'run_root': str(RUN), 'seal_sha256': digest(RUN / 'SEALED.json'),
            'runtime_sha256': seal['runtime_parameters_file_sha256']}


def hot_root(path):
    path = Path(path)
    if path.parent != Path('/tmp') or path.name not in HOT_NAMES or path.is_symlink():
        raise ValueError('hot target outside explicit whitelist')
    s = path.lstat()
    if s.st_uid != os.getuid() or s.st_dev != Path('/tmp').stat().st_dev:
        raise ValueError('hot target owner or filesystem changed')
    return path


def registered_source_link(path, root, target, resolved):
    parts = path.relative_to(root).parts
    expected = SOURCE.parent / 'f40_episode_cache'
    return (root.name == BENCHMARK_HOT and len(parts) == 3
            and parts[0] in ('results-r2', 'results-r5', 'results-r6', 'results-r7', 'results-r8')
            and parts[1] in ('baseline', 'candidate') and parts[2] == 'f40_episode_cache'
            and target == str(expected) and resolved == expected and expected.is_dir()
            and expected.stat().st_uid == os.getuid())


def snapshot(roots):
    files, links, sockets, directories = [], [], [], []
    active_sockets = Path('/proc/net/unix').read_text()
    for root in roots:
        hot_root(root)
        paths = [root, *sorted(root.rglob('*'))] if root.is_dir() else [root]
        for path in paths:
            s = path.lstat()
            if s.st_uid != os.getuid() or s.st_dev != root.lstat().st_dev:
                raise ValueError('hot tree owner or filesystem changed')
            if stat.S_ISLNK(s.st_mode):
                target = os.readlink(path)
                resolved = (path.parent / target).resolve()
                if not resolved.is_relative_to(root) and not registered_source_link(path, root, target, resolved):
                    raise ValueError('hot symlink escapes root')
                links.append({'path': str(path), 'root': str(root), 'target': target,
                              'uid': s.st_uid, 'dev': s.st_dev, 'mtime_ns': s.st_mtime_ns})
            elif stat.S_ISDIR(s.st_mode):
                directories.append({'path': str(path), 'uid': s.st_uid, 'dev': s.st_dev})
            elif stat.S_ISREG(s.st_mode):
                files.append({'path': str(path), 'root': str(root), **checked_stat(path, root)})
            elif stat.S_ISSOCK(s.st_mode) and not any(line.endswith(' ' + str(path)) for line in active_sockets.splitlines()):
                sockets.append({'path': str(path), 'root': str(root), 'uid': s.st_uid, 'dev': s.st_dev,
                                'mtime_ns': s.st_mtime_ns, 'mode': s.st_mode})
            else:
                raise ValueError('unexpected special file in hot tree')
    return {'files': files, 'links': links, 'sockets': sockets, 'directories': directories}


def parquet_date(path):
    with Path(path).open('rb') as handle:
        handle.seek(-8, 2)
        tail = handle.read(8)
        length = int.from_bytes(tail[:4], 'little')
        if tail[4:] != b'PAR1' or length <= 0 or length > 4 * 1024**2:
            raise ValueError('invalid compact parquet footer')
        handle.seek(-8 - length, 2)
        matches = set(re.findall(rb'"date"\s*:\s*"(\d{4}-\d{2}-\d{2})"', handle.read(length)))
    if len(matches) != 1:
        raise ValueError('compact source date is ambiguous')
    return matches.pop().decode()


class HashReader:
    def __init__(self, handle):
        self.handle, self.hash, self.bytes = handle, hashlib.sha256(), 0

    def read(self, size=-1):
        block = self.handle.read(size)
        self.hash.update(block)
        self.bytes += len(block)
        return block


def verify_source_archive(manifest_path, manifest):
    archive = manifest_path.parent / manifest['archive']['file']
    expected = {row['file']: row for row in manifest['sources']}
    if len(expected) != len(manifest['sources']):
        raise ValueError('source members are not unique')
    checked_stat(archive, BASE / 'full-601d-20261010T1330Z')
    seen = set()
    with archive.open('rb') as handle:
        reader = HashReader(handle)
        with tarfile.open(fileobj=reader, mode='r|') as bundle:
            for member in bundle:
                if not member.isfile() or member.name not in expected or member.name in seen:
                    raise ValueError('unexpected source archive member')
                row = expected[member.name]
                if member.size != row['bytes']:
                    raise ValueError('source member size changed')
                h = hashlib.sha256()
                source = bundle.extractfile(member)
                for block in iter(lambda: source.read(8 * 1024**2), b''):
                    h.update(block)
                if h.hexdigest() != row['sha256']:
                    raise ValueError('source member content changed')
                seen.add(member.name)
        for block in iter(lambda: reader.read(8 * 1024**2), b''):
            pass
    if (seen != set(expected) or reader.bytes != manifest['archive']['bytes']
            or reader.hash.hexdigest() != manifest['archive']['sha256']):
        raise ValueError('source archive identity changed')
    return {'path': str(archive), 'sha256': reader.hash.hexdigest(), 'bytes': reader.bytes,
            'member_count': len(seen), 'manifest_path': str(manifest_path),
            'manifest_sha256': digest(manifest_path)}


def source_manifest_for_cache(directory, date):
    prepared = SOURCE.parent / 'f40_episode_cache' / ('date=' + date)
    candidates = sorted(prepared.glob('*/manifest.json')) if prepared.exists() else []
    candidates.append(SOURCE / ('date=' + date) / 'f40_sources.json')
    for path in candidates:
        manifest = json.loads(path.read_text())
        identity = json.dumps({'archive': manifest['archive'], 'sources': manifest['sources']},
                              sort_keys=True, separators=(',', ':'))
        if hashlib.sha256(identity.encode()).hexdigest() == directory.name:
            return path, manifest
    raise ValueError('compact cache key does not match persistent source')


def cache_sources(rows):
    caches = {}
    for row in rows:
        path = Path(row['path'])
        parts = path.parts
        if '/tmp/wangly-grouped-formal-full-601d-20261010T1330Z/tmp/' not in str(path):
            continue
        if 'inputs' in parts and any(part.startswith('sirui-f40-inputs-') for part in parts):
            pos = parts.index('inputs')
            if len(parts) != pos + 3 or not re.fullmatch(r'[0-9a-f]{64}', parts[pos + 1]):
                raise ValueError('unexpected compact input cache layout')
            caches.setdefault(path.parent, []).append(row)
    archives = []
    for directory, members in sorted(caches.items()):
        date = parquet_date(members[0]['path'])
        manifest_path, manifest = source_manifest_for_cache(directory, date)
        expected = {r['file']: r for r in manifest['sources']}
        if {Path(r['path']).name for r in members} != set(expected):
            raise ValueError('compact cache inventory differs from persistent source')
        proof = verify_source_archive(manifest_path, manifest)
        archives.append(proof)
        for row in members:
            source = expected[Path(row['path']).name]
            if row['bytes'] != source['bytes'] or row['sha256'] != source['sha256']:
                raise ValueError('compact cache differs from persistent member')
            row['retained_source'] = {'archive_path': proof['path'], 'archive_sha256': proof['sha256'],
                                      'member': source['file'], 'sha256': source['sha256']}
        print(json.dumps({'verified_cache_date': date, 'files': len(members)}), flush=True)
    return archives


def dispositions(rows):
    archives = cache_sources(rows)
    identities = {}
    for row in rows:
        if 'retained_source' not in row:
            row['archive_member'] = identities.setdefault(row['sha256'], str(Path(row['path']).relative_to('/tmp')))
    return archives


def plan(out):
    out = Path(out)
    if out.name != 'plan.json' or out.parent.parent != ARCHIVES or out.exists():
        raise ValueError('plan needs a fresh dated archive location')
    proof = terminal_proof()
    roots = [Path('/tmp') / name for name in HOT_NAMES if (Path('/tmp') / name).exists()]
    no_references(roots)
    record = snapshot(roots)
    def hash_row(row):
        row['sha256'] = digest(row['path'])
        return row
    with ThreadPoolExecutor(max_workers=2) as pool:
        record['files'] = list(pool.map(hash_row, record['files']))
    record['source_archives'] = dispositions(record['files'])
    record.update(roots=[str(r) for r in roots], formal_proof=proof, deleted_roots=[], complete=False)
    write_json(out, record)
    print(json.dumps(summary(record)), flush=True)


def summary(record):
    files = record['files']
    return {'roots': len(record['roots']), 'files': len(files), 'links': len(record['links']),
            'orphan_sockets': len(record['sockets']), 'logical_bytes': sum(r['bytes'] for r in files),
            'allocated_bytes': sum(r['allocated_bytes'] for r in files),
            'persistent_duplicate_files': sum('retained_source' in r for r in files),
            'persistent_duplicate_bytes': sum(r['bytes'] for r in files if 'retained_source' in r),
            'archive_members': len({r['archive_member'] for r in files if 'archive_member' in r}),
            'source_archives': len(record['source_archives']), 'complete': record['complete'],
            'deleted_roots': record['deleted_roots']}


def write_receipt(directory, record):
    write_json(directory / 'cleanup-receipt.json', {
        **summary(record), 'plan_sha256': record['plan_sha256'],
        'archive_sha256': record['archive_sha256'], 'archive_bytes': record['archive_bytes'],
        'formal_proof': record['formal_proof'], 'source_archives': record['source_archives']})


def apply(plan_path):
    plan_path = Path(plan_path)
    if plan_path.name != 'plan.json' or plan_path.parent.parent != ARCHIVES:
        raise ValueError('plan outside archive location')
    record = json.loads(plan_path.read_text())
    if terminal_proof() != record['formal_proof']:
        raise ValueError('formal identity changed')
    roots = [hot_root(p) for p in record['roots']]
    no_references(roots)
    current = snapshot(roots)
    for kind in ('links', 'sockets', 'directories'):
        if current[kind] != record[kind]:
            raise ValueError('hot tree changed')
    if current['files'] != [{k:v for k,v in r.items() if k not in ('sha256','retained_source','archive_member')} for r in record['files']]:
        raise ValueError('hot files changed')
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(verify_row, record['files']))
    classified = [{k:v for k,v in r.items() if k not in ('retained_source','archive_member')} for r in record['files']]
    if dispositions(classified) != record['source_archives'] or classified != record['files']:
        raise ValueError('recovery dispositions changed')
    archive = plan_path.parent / 'hot-files.tar.gz'
    if archive.exists():
        raise ValueError('archive already exists')
    unique = {r['archive_member']: r for r in record['files'] if 'archive_member' in r}
    with tarfile.open(archive, 'w:gz', compresslevel=1) as bundle:
        for name, row in unique.items():
            bundle.add(row['path'], arcname=name, recursive=False)
    with tarfile.open(archive, 'r:gz') as bundle:
        if {m.name for m in bundle.getmembers()} != set(unique):
            raise ValueError('archive inventory changed')
        for name, row in unique.items():
            h = hashlib.sha256()
            source = bundle.extractfile(name)
            for block in iter(lambda: source.read(8 * 1024**2), b''):
                h.update(block)
            if h.hexdigest() != row['sha256']:
                raise ValueError('archive member changed')
    record.update(archive_sha256=digest(archive), archive_bytes=archive.stat().st_size,
                  plan_sha256=digest(plan_path))
    write_receipt(plan_path.parent, record)
    (plan_path.parent / 'RESTORE.md').write_text(
        '# 计算临时材料恢复\n\n先核对 SHA256SUMS。plan.json 保存全部原路径、大小及 SHA-256。'
        '普通文件从 hot-files.tar.gz 的 archive_member 恢复；相同内容共用一个成员。'
        'retained_source 文件从对应持久 F40 归档的 member 恢复，先核对归档和成员哈希。'
        '只向新目录恢复，不覆盖运行路径。links 为原导航链接，映射到新目录后核对目标再重建。'
        'orphan sockets 是已退出进程的 IPC 端点，无数据文件可恢复。\n', encoding='utf-8')
    no_references(roots)
    if snapshot(roots) != current:
        raise ValueError('hot tree changed before deletion')
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(verify_row, record['files']))
    for root in roots:
        hot_root(root)
        no_references([root])
        if root.is_dir():
            shutil.rmtree(root)
        else:
            root.unlink()
        if root.exists() or root.is_symlink():
            raise ValueError('hot target still exists')
        record['deleted_roots'].append(str(root))
        write_receipt(plan_path.parent, record)
    record['complete'] = True
    write_receipt(plan_path.parent, record)
    write_json(plan_path.parent / 'summary.json', {**summary(record), 'archive_bytes': record['archive_bytes'],
                                                'archive_sha256': record['archive_sha256'], 'formal_proof': record['formal_proof']})
    names = ('plan.json', 'cleanup-receipt.json', 'hot-files.tar.gz', 'RESTORE.md', 'summary.json')
    (plan_path.parent / 'SHA256SUMS').write_text(''.join(digest(plan_path.parent/n) + '  ' + n + '\n' for n in names))
    print(json.dumps(summary(record)), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('plan', 'apply'))
    parser.add_argument('--plan', type=Path, required=True)
    args = parser.parse_args()
    if args.mode == 'plan':
        plan(args.plan)
    else:
        apply(args.plan)
