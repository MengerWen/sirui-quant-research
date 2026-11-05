"""Retire this round's accepted primitive payloads after final native readback."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path

import run_factor_candidates_batch2 as batch2
from cleanup_calibration_storage import no_references
from cleanup_s3_retired_trials import client, filesystem_check
from algobench.durable_control import durable_json

BASE = Path('/home/wangly/hdd-store/outputs/sirui/factor-candidates')


def allowed_root(root):
    root=Path(root)
    relative=root.relative_to(BASE)
    parts=relative.parts
    if (len(parts)!=4 or parts[0] not in ('batch2','batch3a') or parts[2]!='runs'
            or not (parts[1]=='fc-batch2-tplusone-20261104-r01' if parts[0]=='batch2' else parts[1]=='fc-batch3a-20261105-r01')
            or not parts[3].startswith(('round15-','full-r15-'))):
        raise ValueError('retirement is restricted to the round15 session-one run')
    return root


def retained(root, expected):
    if not batch2.reuse_complete(root,expected):
        raise ValueError('complete final acceptance is required before primitive retirement')
    complete=json.loads((root/'COMPLETE.json').read_text())
    return complete['files']+[dict(path=str(root/'COMPLETE.json'),sha256=batch2._sha256_file(root/'COMPLETE.json'))]


def targets(root, attempts):
    selected=[root/'primitives']
    for name in attempts:
        if Path(name).name!=name or not name.startswith(('round15-','full-r15-','gate-r15-')):
            raise ValueError('primitive attempt is outside this round')
        selected.append(root.parent/name/'primitives')
    return sorted(set(selected))


def prepare(args):
    root=allowed_root(args.root)
    batch2.guard.identity(args.revision)
    if os.getuid()!=1007:raise ValueError('wangly owner required')
    keep=retained(root,args.preregister_sha256)
    selected=targets(root,getattr(args,'primitive_attempt',[]))
    prefixes=[target.relative_to('/home/wangly/hdd-store').as_posix()+'/' for target in selected]
    no_references([str(p) for p in selected],command_paths=prefixes)
    objects=client('wangly')
    entries=[]
    for prefix in prefixes:
        token=None
        while True:
            page=objects.page(prefix,token=token,limit=16)
            for r in page['rows']:
                if r['key'].endswith('/'):continue
                identity=objects.head(r['key'])
                check=filesystem_check('wangly',identity,objects)
                entries.append(dict(identity=identity,sha256=objects.hash(identity),path_check=check))
                if len(entries)>5000 or sum(x['identity']['bytes'] for x in entries)>1<<30:
                    raise ValueError('primitive retirement exceeds the registered file/byte envelope')
            if page['complete']:break
            if not page['next_token'] or page['next_token']==token:raise ValueError('primitive listing did not advance')
            token=page['next_token']
    proof=dict(revision=args.revision,preregister_sha256=args.preregister_sha256,root=str(root),prefixes=prefixes,
        primitive_attempts=getattr(args,'primitive_attempt',[]),
        retained=keep,entries=entries,objects=len(entries),bytes=sum(x['identity']['bytes'] for x in entries),
        reason='final columns, independent prefixes and native readback accepted; primitive recovery has no remaining consumer',
        retained_capability='read accepted panels, acceptance and signed original input identities through COMPLETE',
        lost_capability='original primitive file bytes and direct primitive-stage recovery are retired; source extraction remains reproducible')
    path=root/'retirement-plan-round15.json'
    if path.exists():raise ValueError('retirement plan already exists; apply the existing immutable plan')
    durable_json(path,proof)
    batch2.native_readback(root,[dict(path=str(path),sha256=batch2._sha256_file(path))])
    print(json.dumps(dict(stage='prepared',objects=proof['objects'],bytes=proof['bytes'])),flush=True)


def remove_entries(plan,objects):
    root=allowed_root(plan['root'])
    prefixes=[p.relative_to('/home/wangly/hdd-store').as_posix()+'/' for p in targets(root,plan['primitive_attempts'])]
    if prefixes!=plan['prefixes']:raise ValueError('primitive prefixes differ from the accepted task root')
    for row in plan['entries']:
        identity=row['identity']
        if (not any(identity['key'].startswith(p) for p in prefixes) or identity['uid']!='1007' or len(row['sha256'])!=64):
            raise ValueError('retirement target is outside its verified owner/prefix')
    def remove(row):
        identity=row['identity']
        if not objects.absent(identity['key']):
            filesystem_check('wangly',identity,objects)
            if objects.hash(identity)!=row['sha256']:raise ValueError('primitive bytes changed after retirement preparation')
            objects.delete(identity)
        absent=objects.absent(identity['key'])
        if not absent:raise ValueError('primitive deletion was not confirmed')
        return dict(key=identity['key'],bytes=identity['bytes'],absent=True)
    with ThreadPoolExecutor(max_workers=4) as executor:
        return list(executor.map(remove,plan['entries']))


def verified_plan(args):
    root=allowed_root(args.root)
    batch2.guard.identity(args.revision)
    path=root/'retirement-plan-round15.json'
    plan=json.loads(path.read_text())
    if plan['root']!=str(root) or plan['preregister_sha256']!=args.preregister_sha256:
        raise ValueError('retirement plan identity differs')
    if retained(root,args.preregister_sha256)!=plan['retained']:
        raise ValueError('retained acceptance set changed')
    batch2.native_readback(root,[dict(path=str(path),sha256=batch2._sha256_file(path))])
    return root,path,plan


def delete(args):
    root,path,plan=verified_plan(args)
    selected=targets(root,plan['primitive_attempts'])
    no_references([str(p) for p in selected],command_paths=plan['prefixes'])
    rows=remove_entries(plan,client('wangly'))
    print(json.dumps(dict(stage='deleted',objects=len(rows),logical_bytes=sum(r['bytes'] for r in rows),
        all_absent=all(r['absent'] for r in rows))),flush=True)


def verify(args):
    root,path,plan=verified_plan(args)
    objects=client('wangly');rows=[]
    for item in plan['entries']:
        identity=item['identity']
        if not objects.absent(identity['key']):raise ValueError('primitive deletion was not confirmed')
        rows.append(dict(key=identity['key'],bytes=identity['bytes'],absent=True))
    retained(root,args.preregister_sha256)
    receipt=dict(complete=True,revision=args.revision,plan_sha256=batch2._sha256_file(path),
        removed=rows,removed_objects=len(rows),removed_logical_bytes=sum(r['bytes'] for r in rows),
        final_native_readback=True,normal_complete_recovery=True)
    output=root/'retirement-receipt-round15.json'
    if output.exists():raise ValueError('final retirement receipt already exists')
    durable_json(output,receipt)
    batch2.native_readback(root,[dict(path=str(output),sha256=batch2._sha256_file(output))])
    print(json.dumps(receipt),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['prepare','delete','verify'])
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--revision',required=True)
    p.add_argument('--preregister-sha256',required=True)
    p.add_argument('--primitive-attempt',action='append',default=[])
    a=p.parse_args()
    {'prepare':prepare,'delete':delete,'verify':verify}[a.stage](a)
