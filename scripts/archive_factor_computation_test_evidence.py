"""Archive the identified synthetic H1 test evidence before releasing its originals."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import tarfile

from prepare_factor_computation_h0 import (
    ROOT, portable_snapshot, verify_archive, digest, no_references, canonical,
    ObjectPublication, durable_json, observe_scope_resources,
)
from cleanup_wenjie_ide_storage import snapshot, remove_target
from cleanup_s3_retired_trials import client
from release_factor_computation_h0 import quota, REQUIRED_FREE

INVENTORY = ROOT / 'reports/2026-10/2026-10-26-factor-computation-evidence/h1-new-test-files.json'
INVENTORY_SHA = 'a4b96b0d5599b32063eb1b3868e807055fc604f3c1eb796eeb9d717b15a4fcae'
SOURCE = Path('/home/wenjie/src/sirui-quant-research/.pytest_tmp/a')
CONTROL = Path('/home/wenjie/.local/state/sirui/sse-public340-calibration-20261026/test-evidence')
OUTPUT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261026/test-evidence')
HOT = Path('/tmp/wenjie-factor-computation-test-evidence-20261026')
PREFIX = 'test-evidence'
BUDGET = 16 * 1024**2


def select_sources(inventory, root=SOURCE):
    selected = []
    for row in inventory['new_files']:
        if not row['relative'].startswith('.pytest_tmp/a/') or row['symlink']:
            continue
        path = Path(row['path'])
        relative = Path(row['relative']).relative_to('.pytest_tmp/a')
        if (path != root / relative or '..' in relative.parts or path.suffix not in ('.json', '.arrow')
                or len(relative.parts) != 2 or not relative.parts[0].startswith('test_')):
            raise ValueError('Test evidence path is outside the identified fixtures')
        canonical(path, device=root.stat().st_dev)
        actual = portable_snapshot(path)
        if len(actual) != 1 or actual[0]['kind'] != 'f':
            raise ValueError('Test evidence is not one regular file')
        current = actual[0]
        for field in ('bytes', 'allocated_bytes', 'mtime_ns', 'uid', 'device', 'inode'):
            if current[field] != row[field]:
                raise ValueError('Test evidence changed after inventory')
        selected.append(dict(source=str(path), row={**current, 'path':relative.as_posix()},
                             expected=snapshot(path, hashes=True)))
    if len({r['source'] for r in selected}) != len(selected) or not selected:
        raise ValueError('Test evidence inventory is empty or duplicated')
    return selected


def verify_retained(publication, manifest, phase):
    target = HOT / (phase+'-readback.tar.gz')
    publication.stage_verified(OUTPUT/'test-evidence.tar.gz', target,
        expected_sha256=manifest['archive_sha256'], maximum_bytes=BUDGET)
    verify_archive(target, PREFIX, [r['row'] for r in manifest['sources']])


def save(publication, name, document):
    local = CONTROL/name
    durable_json(local, document)
    if sum(p.stat().st_size for p in CONTROL.iterdir() if p.is_file()) > 1024**2:
        raise ValueError('Test evidence control budget exceeded')
    publication.upload(local, OUTPUT/name)
    if publication.readback_sha256(OUTPUT/name) != digest(local):
        raise ValueError('Test evidence receipt readback differs')


def run(mode, revision, manifest_sha=None):
    if os.name != 'posix' or os.getuid() != 1005 or Path.home() != Path('/home/wenjie'):
        raise ValueError('Test evidence archive requires wenjie')
    actual = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    resources = observe_scope_resources()
    if (actual != revision or resources['cpu_cores'] != 16
            or resources['memory_max_bytes'] != 100*1024**3 or digest(INVENTORY) != INVENTORY_SHA):
        raise ValueError('Test evidence execution or inventory identity differs')
    publication = ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    if mode == 'prepare':
        account = client('wenjie').account()
        # The H0 archive may not yet be reflected in the account summary.
        if account['size'] + 2_000_000_000 + BUDGET + 8_000_000_000 + 64_000_000_000 > account['details']['quota']['quota']:
            raise ValueError('Test evidence archive S3 admission failed')
        sources = select_sources(json.loads(INVENTORY.read_text(encoding='utf-8-sig')))
        if len(sources) != 103 or sum(r['row']['allocated_bytes'] for r in sources) != 88_768_512:
            raise ValueError('Test evidence source whitelist differs')
        no_references([Path(r['source']) for r in sources], login_user='wenjie')
        if os.statvfs('/tmp').f_bavail * os.statvfs('/tmp').f_frsize < 4*BUDGET:
            raise ValueError('Test evidence hot capacity is insufficient')
        CONTROL.mkdir(parents=True, exist_ok=False)
        HOT.mkdir(exist_ok=False)
        package = HOT/'test-evidence.tar.gz'
        with tarfile.open(package, 'x:gz', dereference=False) as archive:
            for item in sources:
                archive.add(item['source'], arcname=PREFIX+'/'+item['row']['path'], recursive=False)
        verify_archive(package, PREFIX, [r['row'] for r in sources])
        if package.stat().st_size > BUDGET-1024**2:
            raise ValueError('Test evidence compressed archive exceeds the persistent budget')
        publication.upload(package, OUTPUT/package.name)
        manifest = dict(schema_version='factor-computation-test-evidence-v1', revision=actual,
            inventory_sha256=INVENTORY_SHA, time=datetime.now(timezone.utc).isoformat(), sources=sources,
            archive_sha256=digest(package), archive_bytes=package.stat().st_size,
            original_bytes=sum(r['row']['bytes'] for r in sources),
            original_allocated_bytes=sum(r['row']['allocated_bytes'] for r in sources),
            purpose='synthetic inputs and outputs of the 38 accepted T1 runtime tests',
            scientific_identity_changed=False, account=account, quota_before=quota(), resources=resources)
        verify_retained(publication, manifest, 'prepare')
        for item in sources:
            if snapshot(Path(item['source']), hashes=True) != item['expected']:
                raise ValueError('Test evidence changed during archive verification')
        save(publication, 'manifest.json', manifest)
        restore = CONTROL/'RESTORE.md'
        restore.write_text('先核对 manifest.json 和 test-evidence.tar.gz 的完整 SHA。解压至新的独立目录；'
            '按清单核对各文件原字节 SHA、大小、模式和属主。成员路径相对于原 .pytest_tmp/a。'
            '这是合成测试输入输出，仅供复查测试，不可作为真实定参来源。\n',encoding='utf-8')
        publication.upload(restore, OUTPUT/restore.name)
        if publication.readback_sha256(OUTPUT/restore.name) != digest(restore):
            raise ValueError('Test evidence restore instructions differ')
        print(json.dumps(dict(status='archive_verified',manifest_sha256=digest(CONTROL/'manifest.json'),
            archive_bytes=manifest['archive_bytes'], originals_retained=True)),flush=True)
        return
    if not manifest_sha or digest(CONTROL/'manifest.json') != manifest_sha:
        raise ValueError('Test evidence manifest SHA differs')
    if publication.readback_sha256(OUTPUT/'manifest.json') != manifest_sha:
        raise ValueError('Test evidence retained manifest differs')
    manifest = json.loads((CONTROL/'manifest.json').read_text())
    if manifest['revision'] != actual or manifest['inventory_sha256'] != INVENTORY_SHA:
        raise ValueError('Test evidence manifest execution identity differs')
    verify_retained(publication, manifest, 'before-release')
    receipt = dict(schema_version='factor-computation-test-evidence-release-v1', manifest_sha256=manifest_sha,
        revision=actual, time=datetime.now(timezone.utc).isoformat(), removed=[], complete=False)
    save(publication, 'release.json', receipt)
    for item in manifest['sources']:
        path = Path(item['source'])
        if path != SOURCE/item['row']['path'] or path.suffix not in ('.json','.arrow'):
            raise ValueError('Test evidence release path differs')
        receipt['prepared_source'] = str(path)
        save(publication, 'release.json', receipt)
        remove_target(path, item['expected'])
        receipt['removed'].append(str(path))
        save(publication, 'release.json', receipt)
    verify_retained(publication, manifest, 'after-release')
    receipt.update(complete=True, archive_readback_after=True, quota_after=quota(),
        released_allocated_bytes=manifest['original_allocated_bytes'])
    receipt['h1_system_admitted'] = receipt['quota_after']['available_bytes'] >= REQUIRED_FREE+8*1024**2
    save(publication, 'release.json', receipt)
    print(json.dumps(receipt),flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('prepare','apply'))
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--manifest-sha256')
    args=parser.parse_args()
    run(args.mode,args.expected_revision,args.manifest_sha256)
