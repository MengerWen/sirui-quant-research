"""Prepare recoverable IDE archives for the factor-computation storage gate."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / '因子/algobench/src')]
from cleanup_calibration_storage import digest, no_references
from cleanup_wenjie_ide_storage import snapshot, canonical
from cleanup_s3_retired_trials import client
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.formal_factor_resources import observe_scope_resources

SERVER = Path('/home/wenjie/.vscode-server/cli/servers')
TARGETS = (SERVER / 'Stable-2d0b7506a36c1d6db9a466440131a8e01eab2289',
           SERVER / 'Stable-6d62b1d5dace93a33b3a6d3eca1317bd5e15bcb1')
CURRENT = SERVER / 'Stable-e646868227c3e3a9e3f24277c8c7220be42c0be7'


def portable_snapshot(root):
    rows = snapshot(root, hashes=False)
    def complete(row):
        row = dict(row)
        if row['path'] == '.':
            row['path'] = ''
        path = root / row['path']
        before = path.lstat()
        if (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_uid) != (
                row['device'], row['inode'], row['mtime_ns'], row['uid']):
            raise ValueError('IDE source changed before hashing')
        row.update(mode=stat.S_IMODE(before.st_mode), gid=before.st_gid)
        if row['kind'] == 'f':
            row['sha256'] = digest(path)
        after = path.lstat()
        if any(getattr(after, name) != getattr(before, name) for name in
               ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_uid', 'st_gid', 'st_mode', 'st_nlink')):
            raise ValueError('IDE source changed while hashing')
        return row
    with ThreadPoolExecutor(max_workers=16) as workers:
        return list(workers.map(complete, rows))


def content_identity(rows):
    return [{key: row[key] for key in ('path', 'kind', 'mode', 'gid', 'uid', 'target', 'sha256', 'bytes')
             if key in row and (key != 'bytes' or row['kind'] == 'f')} for row in rows]


def create_archive(source, rows, target):
    with tarfile.open(target, 'x', dereference=False) as archive:
        for row in rows:
            path = source / row['path']
            archive.add(path, arcname=source.name + ('/' + row['path'] if row['path'] else ''), recursive=False)
    verify_archive(target, source.name, rows)


def verify_archive(path, prefix, rows):
    expected = {prefix + ('/' + row['path'] if row['path'] else ''): row for row in rows}
    with tarfile.open(path, 'r:*') as archive:
        seen = set()
        for member in archive:
            if member.name not in expected or member.name in seen:
                raise ValueError('IDE archive member inventory differs')
            seen.add(member.name)
            row = expected[member.name]
            kind = 'd' if member.isdir() else 'f' if member.isfile() else 'l' if member.issym() else 'o'
            if kind != row['kind'] or member.mode != row['mode'] or member.uid != row['uid'] or member.gid != row['gid']:
                raise ValueError('IDE archive member type or permissions differ')
            if kind == 'l' and member.linkname != row['target']:
                raise ValueError('IDE archive link differs')
            if kind == 'f':
                with archive.extractfile(member) as stream:
                    if member.size != row['bytes'] or hashlib.file_digest(stream, 'sha256').hexdigest() != row['sha256']:
                        raise ValueError('IDE archive file content differs')
        if seen != set(expected):
            raise ValueError('IDE archive is incomplete')


def restore_archive(path, prefix, rows, destination):
    verify_archive(path, prefix, rows)
    destination.mkdir(exist_ok=False)
    with tarfile.open(path, 'r:') as archive:
        archive.extractall(destination, filter='data')
    restored = destination / prefix
    for row in rows:
        if row['kind'] != 'l':
            (restored / row['path']).chmod(row['mode'])
    if content_identity(portable_snapshot(restored)) != content_identity(rows):
        raise ValueError('IDE restored installation differs from source')
    return restored


def run(args):
    if os.name != 'posix' or os.getuid() != 1005 or Path.home() != Path('/home/wenjie'):
        raise ValueError('H0 archive requires the wenjie account')
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('H0 archive execution revision differs')
    if (args.output_root != Path('/home/wenjie/hdd-store/outputs/sirui/system-disk-archive/2026-10-26/h0-ide-rollback-r01')
            or args.hot_root != Path('/tmp/wenjie-factor-computation-h0-20261026')
            or args.control_root != Path('/home/wenjie/.local/state/sirui/factor-computation-h0-20261026')):
        raise ValueError('H0 archive roots differ from the owned boundaries')
    resources = observe_scope_resources()
    if resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100 * 1024**3:
        raise ValueError('H0 archive requires the planned guard')
    objects = client('wenjie')
    account = objects.account()
    if account['size'] + 2_000_000_000 + 8_000_000_000 + 64_000_000_000 > account['details']['quota']['quota']:
        raise ValueError('H0 archive S3 capacity admission failed')
    if json.loads((SERVER / 'lru.json').read_text())[:3] != [CURRENT.name, *[p.name for p in TARGETS]]:
        raise ValueError('Current and rollback server identities changed')
    no_references(TARGETS, login_user='wenjie')
    for root in [CURRENT, *TARGETS]:
        canonical(root, device=Path.home().stat().st_dev)
    temporary = os.statvfs('/tmp')
    if temporary.f_bavail * temporary.f_frsize < 4 * 1024**3:
        raise ValueError('H0 archive temporary filesystem lacks its reserved capacity')
    args.hot_root.mkdir(exist_ok=False)
    args.control_root.mkdir(parents=True, exist_ok=True)
    args.output_root.mkdir(parents=True, exist_ok=False)
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    record = dict(schema_version='factor-computation-h0-ide-archive-v1', status='preparing',
        revision=revision, time=datetime.now(timezone.utc).isoformat(), account=account, resources=resources,
        sources=[], current_server=str(CURRENT), deletion_performed=False,
        budgets=dict(persistent_bytes=2_000_000_000, control_bytes=8*1024**2, hot_bytes=4*1024**3))
    for source in TARGETS:
        rows = portable_snapshot(source)
        package = args.hot_root / (source.name + '.tar')
        create_archive(source, rows, package)
        target = args.output_root / package.name
        if not objects.absent(publication.target(target).removeprefix('quota/wenjie/')):
            raise ValueError('H0 archive object already exists')
        publication.upload(package, target)
        sha = digest(package)
        if publication.readback_sha256(target) != sha:
            raise ValueError('H0 archive complete S3 readback differs')
        downloaded = args.hot_root / (source.name + '.download.tar')
        with downloaded.open('xb') as output:
            result = subprocess.run(['mc', 'cat', publication.target(target)], stdout=output, stderr=subprocess.DEVNULL)
        if result.returncode or digest(downloaded) != sha:
            raise ValueError('H0 restore download differs')
        restored = restore_archive(downloaded, source.name, rows, args.hot_root / (source.name + '-restore'))
        node = subprocess.check_output([str(restored / 'server/node'), '--version'], text=True).strip()
        if portable_snapshot(source) != rows:
            raise ValueError('H0 original installation changed during verification')
        entry = dict(source=str(source), archive=str(target), archive_sha256=sha, archive_bytes=package.stat().st_size,
            allocated_bytes=sum(r['allocated_bytes'] for r in rows), manifest=rows,
            restored_path=str(restored), restored_node_version=node, restored_content_equal=True)
        record['sources'].append(entry)
        durable_json(args.control_root / 'archive-progress.json', {**record,
            'sources': [{key: value for key, value in item.items() if key != 'manifest'}
                        for item in record['sources']]})
        if sum(r['archive_bytes'] for r in record['sources']) > 2_000_000_000:
            raise ValueError('H0 archive persistent budget exceeded')
        if sum(p.stat().st_size for p in args.hot_root.rglob('*') if p.is_file()) > 4*1024**3:
            raise ValueError('H0 archive hot budget exceeded')
    no_references(TARGETS, login_user='wenjie')
    record.update(status='archive_verified', system_quota=subprocess.check_output(['quota','-w'],text=True,stderr=subprocess.PIPE),
        source_allocated_bytes=sum(row['allocated_bytes'] for row in record['sources']))
    local = args.control_root / 'manifest.json'
    durable_json(local, record)
    if sum(p.stat().st_size for p in args.control_root.rglob('*') if p.is_file()) > 8*1024**2:
        raise ValueError('H0 archive control budget exceeded')
    publication.upload(local, args.output_root / 'manifest.json')
    if publication.read_json(args.output_root / 'manifest.json') != record:
        raise ValueError('H0 archive manifest persistent readback differs')
    restore = args.hot_root / 'RESTORE.md'
    restore.write_text('先核对 manifest.json 与两份 tar 的完整 SHA-256。恢复至新的独立目录，使用 tar 的 data 安全过滤；'
        '按 manifest 逐项核对文件 SHA、模式、属主、符号链接和 server/node --version，再恢复安装位置。'
        '当前安装、LRU 和用户状态未改动。归档不含用户数据目录。\n', encoding='utf-8')
    publication.upload(restore, args.output_root / 'RESTORE.md')
    if publication.readback_sha256(args.output_root / 'RESTORE.md') != digest(restore):
        raise ValueError('H0 restore instructions readback differs')
    print(json.dumps(dict(status=record['status'], revision=revision, manifest_path=str(args.output_root/'manifest.json'),
        manifest_sha256=digest(local), source_allocated_bytes=record['source_allocated_bytes'], deletion_performed=False)), flush=True)
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('output-root','hot-root','control-root'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    return run(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
