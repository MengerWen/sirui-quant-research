"""Release the two archived IDE installations authorized for H0."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess

from prepare_factor_computation_h0 import (
    ROOT, SERVER, CURRENT, TARGETS, portable_snapshot, content_identity, digest, no_references,
    canonical, ObjectPublication, durable_json, observe_scope_resources,
)
from cleanup_wenjie_ide_storage import snapshot, remove_target
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES

CONTROL = Path('/home/wenjie/.local/state/sirui/factor-computation-h0-20261026')
OUTPUT = Path('/home/wenjie/hdd-store/outputs/sirui/system-disk-archive/2026-10-26/h0-ide-rollback-r01')
MANIFEST_SHA = '4758dd0af4b2737995875b0e5560b2adb1366004fe432720f9ae1f952b80fd0d'
REQUIRED_FREE = SYSTEM_FREE_RESERVE_BYTES + 900 * 1024**2
HOT = Path('/tmp/wenjie-factor-computation-h0-20261026')


def verify_manifest(publication):
    local = CONTROL / 'manifest.json'
    if digest(local) != MANIFEST_SHA or publication.readback_sha256(OUTPUT / 'manifest.json') != MANIFEST_SHA:
        raise ValueError('H0 archive manifest identity differs')
    doc = json.loads(local.read_text(encoding='utf-8'))
    if (doc.get('status') != 'archive_verified' or doc.get('current_server') != str(CURRENT)
            or [row.get('source') for row in doc['sources']] != [str(p) for p in TARGETS]):
        raise ValueError('H0 archive source whitelist differs')
    for row in doc['sources']:
        if (row.get('archive') != str(OUTPUT / (Path(row['source']).name + '.tar'))
                or row.get('restored_content_equal') is not True or row.get('restored_node_version') != 'v24.21.0'):
            raise ValueError('H0 archive recovery proof differs')
    return doc


def verify_retained(publication, row):
    if publication.readback_sha256(Path(row['archive'])) != row['archive_sha256']:
        raise ValueError('H0 retained installation archive differs')


def quota():
    raw = subprocess.check_output(['quota', '-w'], text=True, stderr=subprocess.PIPE)
    line = next((line.split() for line in raw.splitlines() if re.match(r'\s*/dev/', line)), None)
    if line is None:
        raise ValueError('H0 personal quota is unavailable')
    return dict(raw=raw, available_bytes=(int(line[3]) - int(line[1])) * 1024)


def protected_identity():
    canonical(CURRENT, device=Path.home().stat().st_dev)
    if json.loads((SERVER / 'lru.json').read_text(encoding='utf-8'))[0] != CURRENT.name:
        raise ValueError('H0 current IDE changed')
    return {str(path): digest(path) for path in (
        CURRENT / 'server/node', CURRENT / 'server/product.json',
        CURRENT / 'server/package.json', SERVER / 'lru.json')}


def persist(publication, receipt):
    local = CONTROL / 'release-receipt.json'
    durable_json(local, receipt)
    publication.upload(local, OUTPUT / local.name)
    if publication.read_json(OUTPUT / local.name) != receipt:
        raise ValueError('H0 release receipt readback differs')


def release_one(publication, row, receipt):
    source = Path(row['source'])
    if source not in TARGETS:
        raise ValueError('H0 release target is outside the whitelist')
    verify_retained(publication, row)
    previous = receipt['targets'].get(str(source))
    if previous and previous.get('archive_sha256') != row['archive_sha256']:
        raise ValueError('H0 prepared receipt archive identity differs')
    if not source.exists() and not source.is_symlink():
        if not previous or previous.get('status') not in ('prepared', 'removed'):
            raise ValueError('H0 source is missing without a prepared receipt')
    else:
        canonical(source, device=Path.home().stat().st_dev)
        no_references([source], login_user='wenjie')
        if portable_snapshot(source) != row['manifest']:
            raise ValueError('H0 source no longer matches the archived manifest')
        expected = snapshot(source, hashes=True)
        # Both snapshots must bind the same bytes before the native remover rechecks them.
        content = {r['path'] or '.': r.get('sha256') for r in row['manifest'] if r['kind'] == 'f'}
        if {r['path']: r.get('sha256') for r in expected if r['kind'] == 'f'} != content:
            raise ValueError('H0 source changed between snapshots')
        receipt['targets'][str(source)] = dict(status='prepared', archive_sha256=row['archive_sha256'],
            allocated_bytes=row['allocated_bytes'])
        persist(publication, receipt)
        remove_target(source, expected)
    if source.exists() or source.is_symlink():
        raise ValueError('H0 released source still exists')
    verify_retained(publication, row)
    receipt['targets'][str(source)]['status'] = 'removed'
    receipt['targets'][str(source)]['archive_readback_after'] = True
    persist(publication, receipt)


def clean_hot(publication, manifest):
    release = json.loads((CONTROL / 'release-receipt.json').read_text(encoding='utf-8'))
    if (release.get('manifest_sha256') != MANIFEST_SHA or release.get('complete') is not True
            or publication.read_json(OUTPUT / 'release-receipt.json') != release):
        raise ValueError('H0 release is not signed for temporary-copy cleanup')
    canonical(HOT, device=Path('/tmp').stat().st_dev)
    allowed = {'RESTORE.md'}
    for row in manifest['sources']:
        name = Path(row['source']).name
        allowed.update((name + '.tar', name + '.download.tar', name + '-restore'))
        verify_retained(publication, row)
        for suffix in ('.tar', '.download.tar'):
            if digest(HOT / (name + suffix)) != row['archive_sha256']:
                raise ValueError('H0 temporary archive identity differs')
        restored = HOT / (name + '-restore') / name
        if content_identity(portable_snapshot(restored)) != content_identity(row['manifest']):
            raise ValueError('H0 temporary restored installation differs')
    if {p.name for p in HOT.iterdir()} != allowed:
        raise ValueError('H0 temporary root contains unregistered material')
    if digest(HOT / 'RESTORE.md') != publication.readback_sha256(OUTPUT / 'RESTORE.md'):
        raise ValueError('H0 retained restore instructions differ')
    rows = snapshot(HOT, hashes=True)
    no_references([HOT], login_user='wenjie')
    receipt = dict(schema_version='factor-computation-h0-hot-cleanup-v1', manifest_sha256=MANIFEST_SHA,
        path=str(HOT), allocated_bytes=sum(r['allocated_bytes'] for r in rows),
        file_bytes=sum(r['bytes'] for r in rows if r['kind']=='f'), complete=False,
        time=datetime.now(timezone.utc).isoformat())
    local = CONTROL / 'hot-cleanup-receipt.json'
    def save():
        durable_json(local, receipt)
        publication.upload(local, OUTPUT / local.name)
        if publication.read_json(OUTPUT / local.name) != receipt:
            raise ValueError('H0 hot cleanup receipt readback differs')
    save()
    if snapshot(HOT, hashes=True) != rows:
        raise ValueError('H0 temporary inventory changed')
    no_references([HOT], login_user='wenjie')
    subprocess.run(['rm', '-r', '--one-file-system', '--preserve-root=all', '--', str(HOT)],
        check=True, capture_output=True, text=True, timeout=60)
    if HOT.exists() or HOT.is_symlink():
        raise ValueError('H0 temporary root remains')
    for row in manifest['sources']:
        verify_retained(publication, row)
    receipt.update(complete=True, retained_archives_readback_after=True, quota_after=quota())
    save()
    print(json.dumps(receipt), flush=True)


def run(expected_revision, *, cleanup_hot=False):
    if os.name != 'posix' or os.getuid() != 1005 or Path.home() != Path('/home/wenjie'):
        raise ValueError('H0 release requires wenjie')
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    resources = observe_scope_resources()
    if (revision != expected_revision or resources['cpu_cores'] != 16
            or resources['memory_max_bytes'] != 100 * 1024**3):
        raise ValueError('H0 release execution identity or guard differs')
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    manifest = verify_manifest(publication)
    if cleanup_hot:
        return clean_hot(publication, manifest)
    protected = protected_identity()
    path = CONTROL / 'release-receipt.json'
    receipt = json.loads(path.read_text(encoding='utf-8')) if path.exists() else dict(
        schema_version='factor-computation-h0-release-v1', manifest_sha256=MANIFEST_SHA,
        revision=revision, started_at=datetime.now(timezone.utc).isoformat(), targets={},
        authorization='2026-10-26: remove both old installations and retain complete archives',
        protected_identity=protected, quota_before=quota(), complete=False)
    if (receipt.get('schema_version') != 'factor-computation-h0-release-v1'
            or receipt.get('manifest_sha256') != MANIFEST_SHA or receipt.get('protected_identity') != protected
            or set(receipt.get('targets', {})) - {str(p) for p in TARGETS}):
        raise ValueError('H0 release receipt differs')
    persist(publication, receipt)
    for row in manifest['sources']:
        if protected_identity() != protected:
            raise ValueError('H0 protected installation changed')
        release_one(publication, row, receipt)
    receipt.update(complete=True, finished_at=datetime.now(timezone.utc).isoformat(),
        quota_after=quota(), protected_unchanged=protected_identity() == protected,
        removed_allocated_bytes=sum(r['allocated_bytes'] for r in receipt['targets'].values()))
    receipt['h0_system_admitted'] = receipt['quota_after']['available_bytes'] >= REQUIRED_FREE
    persist(publication, receipt)
    if not receipt['protected_unchanged'] or not receipt['h0_system_admitted']:
        raise ValueError('H0 post-release protection or capacity gate failed')
    print(json.dumps(receipt), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--clean-hot', action='store_true')
    args = parser.parse_args()
    run(args.expected_revision, cleanup_hot=args.clean_hot)
