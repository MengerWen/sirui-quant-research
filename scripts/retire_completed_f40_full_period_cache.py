#!/usr/bin/env python3
"""在本轮完整运行包验收后，回收其已消费的episode加工归档。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from calibrate_open5m_f40_stages import _canonical, _publish_stage_record, _read_stage_record
from cleanup_calibration_storage import no_references
from cleanup_precheck_prediction_exports import VersioningObjects, read_document
from complete_open5m_f40_calibration import owned_entries
from algobench.formal_runtime_corrected344 import validate_full_dates

MOUNT = Path('/home/wangly/hdd-store')
RUN = MOUNT/'outputs/sirui/f40-full-period-20261024'
ROOT = RUN/'calibration'
CACHE = ROOT/'f40_episode_cache'
PREFIX = str(CACHE.relative_to(MOUNT))+'/'
PATTERN = re.compile(re.escape(PREFIX)+r'date=(\d{4}-\d{2}-\d{2})/([0-9a-f]{64})/episodes\.tar')


def validate_target(row):
    target = row['target']
    match = PATTERN.fullmatch(target['key'])
    if (not match or match[1] != row['date'] or target.get('uid') != '1007'
            or not stat.S_ISREG(int(target.get('mode') or '0')) or target['bytes'] <= 0
            or not re.fullmatch('[0-9a-f]{64}', row['sha256'])):
        raise ValueError('episode target path, ownership or identity differs')
    parent = target['key'].rsplit('/', 1)[0]
    if row['manifest']['key'] != parent+'/manifest.json':
        raise ValueError('episode manifest is outside its target directory')
    return match


def terminal_proof():
    from algobench.formal_runtime_v2 import validate_runtime_document
    acceptance = _read_stage_record(ROOT/'final_acceptance.json')
    correctness = _read_stage_record(ROOT/'business_correctness.json')
    summary = _read_stage_record(ROOT/'run_summary.json')
    runtime = _read_stage_record(ROOT/'runtime_parameters.json')
    if (acceptance.get('passed') is not True or acceptance.get('guard_exit_code') != 0
            or correctness.get('passed') is not True
            or correctness.get('all_daily_stages_persistent_reread') is not True
            or summary.get('completed_date_count') != 601 or summary.get('status') != 'complete'):
        raise ValueError('full-period F40 is not terminal and accepted')
    validate_runtime_document(runtime)
    return {name: hashlib.sha256(_canonical(_read_stage_record(ROOT/name))).hexdigest()
        for name in ('final_acceptance.json','business_correctness.json','run_summary.json',
                     'runtime_parameters.json','calibration_bundle.json','f40_stages.json','identity.json')}


def retained(objects, row):
    for name in ('manifest','source_manifest','source_archive'):
        if objects.head(row[name]['key']) != row[name]:
            raise ValueError('retained episode source identity changed')


def prepare(objects, *, read_workers=4):
    proof = terminal_proof()
    no_references([str(CACHE), 'sirui-wangly/wangly/'+PREFIX])
    staged = _read_stage_record(ROOT/'f40_stages.json')
    source = Path(_read_stage_record(ROOT/'identity.json')['source_root'])
    if source != MOUNT/'outputs/sirui/corrected-replay-344-recalibration-20261020/structural-601-v7-r01':
        raise ValueError('immutable structural source root differs')
    with ThreadPoolExecutor(max_workers=read_workers) as readers:
        pages = readers.map(owned_entries, [CACHE/('date='+day) for day in staged['dates']])
        keys = [key for page in pages for key in page if key.endswith('/episodes.tar')]
    if len(keys) != 601 or len({PATTERN.fullmatch(k)[1] for k in keys if PATTERN.fullmatch(k)}) != 601:
        raise ValueError('requires one episode archive per signed full-period date')
    def verify(key):
        match = PATTERN.fullmatch(key)
        if not match or match[1] not in staged['dates']:
            raise ValueError('episode archive outside the full-period date inventory')
        day = match[1]
        manifest_key = key.rsplit('/',1)[0]+'/manifest.json'
        manifest_id = objects.head(manifest_key)
        manifest, manifest_sha = read_document(objects, manifest_id)
        raw_key = str((source/'daily_supports'/('date='+day)/'f40_sources.json').relative_to(MOUNT))
        raw_id = objects.head(raw_key)
        raw, raw_sha = read_document(objects, raw_id)
        if (raw_sha != staged['source_manifest_sha256_by_date'][day]
                or manifest['identity_sha256'] != match[2] or raw['date'] != day
                or manifest['universe_hash'] != raw['universe_hash']
                or {r['code']:r['source_sha256'] for r in manifest['sources']}
                    != {r['code']:r['sha256'] for r in raw['sources']}):
            raise ValueError('prepared and raw episode source binding differs')
        target = objects.head(key)
        raw_archive = objects.head(raw_key.rsplit('/',1)[0]+'/f40_sources.tar')
        if target['bytes'] != manifest['archive']['bytes'] or raw_archive['bytes'] != raw['archive']['bytes']:
            raise ValueError('prepared or retained raw archive size differs')
        row = dict(date=day, target=target, sha256=manifest['archive']['sha256'],
            manifest=manifest_id, manifest_sha256=manifest_sha, source_manifest=raw_id,
            source_manifest_sha256=raw_sha, source_archive=raw_archive, source_archive_sha256=raw['archive']['sha256'])
        validate_target(row)
        if objects.hash(target) != row['sha256']:
            raise ValueError('prepared episode archive complete SHA-256 differs')
        retained(objects, row)
        return row
    entries = []
    with ThreadPoolExecutor(max_workers=read_workers) as readers:
        for row in readers.map(verify, sorted(keys)):
            entries.append(row)
            if len(entries) % 16 == 0:
                print(json.dumps(dict(verified_archives=len(entries))), flush=True)
    plan = dict(schema='completed-f40-full-period-cache-retirement-v1', terminal_proof=proof,
        entries=entries, max_delete_bytes=sum(r['target']['bytes'] for r in entries),
        recovery='retained raw facts and frozen gates can regenerate derived episodes; direct old archive bytes expire',
        retained_capabilities='frozen scoring, complete support and audit readback, signed daily stage reuse')
    _publish_stage_record(ROOT/'cache_retirement/plan.json', plan)
    if _read_stage_record(ROOT/'cache_retirement/plan.json') != plan:
        raise ValueError('retirement plan persistent readback differs')
    return plan


def retire(objects, expected_sha):
    plan = _read_stage_record(ROOT/'cache_retirement/plan.json')
    if (plan.get('schema') != 'completed-f40-full-period-cache-retirement-v1'
            or hashlib.sha256(_canonical(plan)).hexdigest() != expected_sha
            or terminal_proof() != plan['terminal_proof']):
        raise ValueError('retirement plan or terminal proof changed')
    entries = plan['entries']
    if (len(entries) != 601 or len({r['date'] for r in entries}) != 601
            or sum(r['target']['bytes'] for r in entries) != plan['max_delete_bytes']):
        raise ValueError('retirement date inventory or byte accounting differs')
    for row in entries: validate_target(row)
    validate_full_dates(sorted(r['date'] for r in entries))
    versions = objects.account()['details']
    if versions['versioning'] or versions['versioningSuspended']:
        raise ValueError('versioned objects require another retention contract')
    no_references([str(CACHE), 'sirui-wangly/wangly/'+PREFIX])
    path = ROOT/'cache_retirement/receipt.json'
    receipt = _read_stage_record(path, optional=True) or dict(plan_sha256=expected_sha,
        complete=False, removed=[], prepared=None)
    if receipt['plan_sha256'] != expected_sha:
        raise ValueError('retirement receipt belongs to another plan')
    removed = set(receipt['removed'])
    if not removed.issubset({r['target']['key'] for r in entries}):
        raise ValueError('retirement receipt contains an unknown target')
    for row in entries:
        key = row['target']['key']
        retained(objects, row)
        if key in removed:
            if not objects.absent(key): raise ValueError('removed episode archive reappeared')
            continue
        prepared = receipt['prepared']
        if prepared is not None and prepared != key:
            raise ValueError('interrupted retirement target differs')
        absent = objects.absent(key)
        if absent and prepared != key:
            raise ValueError('episode archive disappeared without a prepared receipt')
        receipt['prepared'] = key
        _publish_stage_record(path, receipt)
        no_references([str(MOUNT/key), 'sirui-wangly/wangly/'+key])
        if not absent: objects.delete(row['target'])
        receipt['removed'].append(key)
        receipt['prepared'] = None
        _publish_stage_record(path, receipt)
        print(json.dumps(dict(removed_archives=len(receipt['removed']))), flush=True)
    if terminal_proof() != plan['terminal_proof']:
        raise ValueError('final runtime or acceptance changed during retirement')
    for row in entries:
        if not objects.absent(row['target']['key']): raise ValueError('episode archive remains')
        retained(objects, row)
    receipt.update(complete=True, removed_bytes=plan['max_delete_bytes'], retained_sources_unchanged=True)
    _publish_stage_record(path, receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('plan','apply'))
    parser.add_argument('--plan-sha256')
    args = parser.parse_args()
    if os.getuid() != 1007:
        raise ValueError('cache retirement requires the original wangly account')
    objects = VersioningObjects(timeout=60)
    if args.mode == 'plan':
        result = prepare(objects)
        print(json.dumps(dict(archives=len(result['entries']), bytes=result['max_delete_bytes'],
            plan_sha256=hashlib.sha256(_canonical(result)).hexdigest())))
    else:
        if not args.plan_sha256: parser.error('apply requires --plan-sha256')
        result = retire(objects, args.plan_sha256)
        print(json.dumps(dict(complete=result['complete'], removed_bytes=result['removed_bytes'])))


if __name__ == '__main__':
    main()
