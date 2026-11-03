"""Retire accepted batch 2 pilot and primitive payloads with native receipts."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path

import run_factor_candidates_batch2 as runner
from cleanup_calibration_storage import no_references
from cleanup_s3_retired_trials import client, filesystem_check
from algobench.durable_control import durable_json
from algobench.anchors.rqdata_fetch import _sha256_file


def retire(root, revision):
    runner.guard.identity(revision)
    expected = Path('/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch2/fc-batch2-20261103-r01')
    if root != expected or os.getuid() != 1007:
        raise ValueError('retirement account or task root differs')
    pre_sha = _sha256_file(runner.PRE)
    if not runner.reuse_complete(root, pre_sha):
        raise ValueError('complete acceptance is required before retirement')
    complete = json.loads((root/'COMPLETE.json').read_text())
    acceptance_file = next(r for r in complete['files'] if Path(r['path']).name.startswith('acceptance'))
    acceptance = json.loads(Path(acceptance_file['path']).read_text())
    if (len(acceptance['pilot_overlap']) != len(acceptance['accepted'])
            or not all(r['passed'] for r in acceptance['pilot_overlap'])):
        raise ValueError('pilot to full-period comparison did not pass')
    pilot = Path(acceptance['pilot_manifest']['path']).parent
    if pilot.parent != root or not pilot.name.startswith('pilot'):
        raise ValueError('pilot path is outside the accepted batch')
    pilot_roots = [pilot]
    original_pilot = root/'pilot'
    if original_pilot != pilot and (original_pilot/'manifest.json').exists():
        pilot_roots.append(original_pilot)
    roots = [*[str(p) for p in pilot_roots], str(root/'primitives')]
    no_references(roots, command_paths=[p.removeprefix('/home/wangly/hdd-store/') for p in roots])
    objects = client('wangly')
    plan_path, receipt_path = root/'retirement-plan.json', root/'retirement-receipt.json'
    retained = complete['files'] + [dict(path=str(root/'COMPLETE.json'), sha256=_sha256_file(root/'COMPLETE.json'))]
    if plan_path.exists():
        plan = json.loads(plan_path.read_text())
        if plan['preregister_sha256'] != pre_sha or plan['retained'] != retained:
            raise ValueError('retirement recovery contract differs')
    else:
        if _sha256_file(pilot/'manifest.json') != acceptance['pilot_manifest']['sha256']:
            raise ValueError('accepted pilot manifest differs')
        final_manifest = next(r for r in complete['files'] if Path(r['path']).name == 'manifest.json')
        final = json.loads(Path(final_manifest['path']).read_text())
        subset_checks = []
        for previous in pilot_roots:
            manifest = json.loads((previous/'manifest.json').read_text())
            for record in manifest['files']:
                old = runner.base.read_checked(record)
                current = next(r for r in final['files'] if Path(r['path']).name == Path(record['path']).name)
                full = runner.base.read_checked(current)
                keys = ['date', 'code'] if 'code' in old else ['date']
                joined = old[keys].merge(full, on=keys, how='left', validate='one_to_one')
                runner.pd.testing.assert_frame_equal(old.reset_index(drop=True), joined[old.columns].reset_index(drop=True),
                    check_exact=False, rtol=1e-6, atol=1e-8)
                subset_checks.append(dict(path=record['path'], sha256=record['sha256'], rows=len(old),
                                          retained=current['path'], passed=True))
        entries = []
        for path in roots:
            prefix = path.removeprefix('/home/wangly/hdd-store/')+'/'
            token = None
            while True:
                page = objects.page(prefix, token=token, limit=1000)
                for row in page['rows']:
                    if row['key'].endswith('/'):
                        continue
                    identity = objects.head(row['key'])
                    check = filesystem_check('wangly', identity, objects)
                    entries.append(dict(identity=identity, sha256=objects.hash(identity), path_check=check))
                    if len(entries) > 200:
                        raise ValueError('retirement target count exceeds the task envelope')
                if page['complete']:
                    break
                if not page['next_token'] or page['next_token'] == token or len(entries) > 200:
                    raise ValueError('retirement inventory exceeds its bounded task prefix')
                token = page['next_token']
        plan = dict(revision=revision, preregister_sha256=pre_sha, retained=retained, entries=entries,
            classification='obsolete', reason='full-period payloads accepted; pilot slice comparison passed; bounded primitive recovery no longer needed',
            lost_capability='original pilot and primitive file bytes are retired; accepted full results and source identities remain; old runner reads COMPLETE without recomputation',
            pilot_overlap=acceptance['pilot_overlap'], pilot_subset_checks=subset_checks)
        durable_json(plan_path, plan)
        runner.native_readback(root, [dict(path=str(plan_path), sha256=_sha256_file(plan_path))])
    allowed = [p.removeprefix('/home/wangly/hdd-store/')+'/' for p in roots]
    for row in plan['entries']:
        identity = row['identity']
        if (not any(identity['key'].startswith(p) for p in allowed)
                or identity['uid'] != '1007' or len(row['sha256']) != 64):
            raise ValueError('retirement target identity differs')
    runner.native_readback(root, retained)
    no_references(roots, command_paths=allowed)
    def remove(row):
        identity = row['identity']
        if not objects.absent(identity['key']):
            filesystem_check('wangly', identity, objects)
            if objects.hash(identity) != row['sha256']:
                raise ValueError('retirement bytes changed')
            objects.delete(identity)
        return dict(key=identity['key'], bytes=identity['bytes'], absent=objects.absent(identity['key']))
    with ThreadPoolExecutor(max_workers=4) as executor:
        removed = list(executor.map(remove, plan['entries']))
    if not all(r['absent'] for r in removed):
        raise ValueError('retirement deletion incomplete')
    if not runner.reuse_complete(root, pre_sha):
        raise ValueError('normal completed-run recovery failed after retirement')
    receipt = dict(complete=True, revision=revision, plan_sha256=_sha256_file(plan_path),
        objects=len(removed), removed_bytes=sum(r['bytes'] for r in removed), removed=removed,
        retained_readback=True, old_runner_complete_recovery=True)
    durable_json(receipt_path, receipt)
    runner.native_readback(root, [dict(path=str(receipt_path), sha256=_sha256_file(receipt_path))])
    print(json.dumps(receipt), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    retire(args.root, args.revision)
