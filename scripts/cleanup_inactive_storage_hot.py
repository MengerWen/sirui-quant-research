"""归档核验后释放固定旧试验及独立临时环境的普通文件。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys

import local_artifact_archive as archive
from cleanup_calibration_storage import checked_stat
from retire_large_s3_artifacts import BoundedReads, checked_references, client, put, raw_json
from algobench.durable_control import durable_json
from algobench.formal_large_artifact_retention import PRODUCTION_CERTIFICATE

ROOTS = {
    'wenjie': (
        '/tmp/wenjie-sse-factor-production-20261031-01a18fa1',
        '/tmp/wenjie-sse-h2-h3-speed-20261027'),
    'wangly': (
        '/tmp/wangly-szse-z3-speed-20261027',
        '/tmp/wangly-szse-v6-incremental-inputs-20261101/business-runtime-r01',
        '/tmp/wangly-szse-v6-incremental-inputs-20261101/quote-runtime-r01',
        '/tmp/wangly-szse-v6-incremental-inputs-20261101/pycache',
        '/tmp/wangly-szse-incremental-completion-20261101/pycache'),
}
TASK = 'storage-cleanup-20261103-01a19d05'
CHUNK = 128*1024**2
MAX_FILE = 192*1024**2


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def inventory(root):
    root = Path(root)
    if not root.is_absolute() or root.resolve() != root or root.is_symlink():
        raise ValueError('hot root must be the resolved exact nonlinked directory')
    rows=[];kept=[]
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in list(dirs):
            path=Path(parent)/name
            if path.is_symlink() or name=='.git':
                kept.append(dict(path=str(path),reason='link or Git metadata'))
                dirs.remove(name)
        for name in files:
            path=Path(parent)/name;info=path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                    or info.st_nlink!=1 or info.st_dev!=root.stat().st_dev or name=='.git'):
                kept.append(dict(path=str(path),reason='nonregular, linked, foreign owner or device'))
                continue
            row=archive.snapshot(root,path.relative_to(root).as_posix())
            checked_stat(path,root)
            row.update(mode=info.st_mode,uid=info.st_uid,nlink=info.st_nlink,
                allocated_bytes=getattr(info,'st_blocks',0)*512)
            if row['bytes']>MAX_FILE:raise ValueError('single hot file exceeds bounded archive chunk')
            rows.append(row)
    return dict(root=str(root),files=sorted(rows,key=lambda r:r['path']),kept=kept)


def groups(rows):
    result=[];current=[];size=0
    for row in rows:
        if current and size+row['bytes']>CHUNK:
            result.append(current);current=[];size=0
        current.append(row);size+=row['bytes']
    if current:result.append(current)
    return result


def source_matches(root,row):
    path=Path(root)/row['path'];info=checked_stat(path,root)
    actual=archive.snapshot(root,row['path'])
    if (actual != {k:row[k] for k in actual} or path.stat().st_mode!=row['mode']
            or path.stat().st_nlink!=row['nlink'] or info['uid']!=row['uid']):
        raise ValueError('hot source changed since durable archive preparation')


def prepare_chunk(objects, account, root, rows, control, hot, number):
    directory=control/f'chunk-{number:04d}';directory.mkdir(exist_ok=True)
    checkpoint=directory/'prepared.json'
    if checkpoint.exists():return json.loads(checkpoint.read_bytes())
    for row in rows:source_matches(root,row)
    spec=directory/'spec.json';durable_json(spec,dict(root=str(root),files=[r['path'] for r in rows],
        purpose='inactive historical trial/environment; exact content and modes retained; review 2026-11-10'))
    package=hot/'archive.zip';manifest=hot/'manifest.json';restored=hot/'restored'
    if any(p.exists() for p in (package,manifest,restored)):
        raise ValueError('unfinished local archive needs explicit review')
    record=archive.prepare(spec,package,manifest)
    prefix=PRODUCTION_CERTIFICATE+'hot/'+account+'/'+digest(str(root).encode())+f'/chunk-{number:04d}/'
    package_ref=put(objects,account,prefix+'archive.zip',package.read_bytes())
    # Verify the persistent bytes, then actually restore that persistent copy.
    package.unlink()
    with objects.request('GET','/'+account+'/'+package_ref['identity']['key']) as stream,package.open('xb') as output:
        shutil.copyfileobj(stream,output,8*1024**2)
    if archive.digest(package)!=package_ref['sha256']:raise ValueError('persistent archive SHA differs')
    archive.restore(manifest,restored)
    for row in rows:
        target=restored/row['path'];target.chmod(stat.S_IMODE(row['mode']))
        if (archive.digest(target)!=row['sha256'] or target.stat().st_size!=row['bytes']
                or stat.S_IMODE(target.stat().st_mode)!=stat.S_IMODE(row['mode'])):
            raise ValueError('actual restored content or executable mode differs')
    value=dict(root=str(root),files=rows,archive=record,package=package_ref,actual_restore_verified=True)
    proof=put(objects,account,prefix+'prepared.json',raw_json(value))
    durable_json(checkpoint,dict(**value,persistent_prepared=proof))
    shutil.rmtree(restored);package.unlink();manifest.unlink()
    return json.loads(checkpoint.read_bytes())


def apply_chunk(objects,account,value,directory):
    root=Path(value['root'])
    for ref in (value['package'],value['persistent_prepared']):
        if objects.head(ref['identity']['key'])!=ref['identity'] or objects.hash(ref['identity'])!=ref['sha256']:
            raise ValueError('persistent archive or preparation proof differs')
    checked_references([str(root)],account=account)
    removed=directory/'removed.json'
    if removed.exists():
        if any((root/r['path']).exists() for r in value['files']):raise ValueError('completed hot file reappeared')
        return json.loads(removed.read_bytes())
    for row in value['files']:
        if (root/row['path']).exists():source_matches(root,row)
    durable_json(directory/'pending.json',dict(prepared_sha256=value['persistent_prepared']['sha256']))
    for row in value['files']:
        path=root/row['path']
        if path.exists():source_matches(root,row);path.unlink()
        if path.exists() or path.is_symlink():raise ValueError('hot file still exists')
    result=dict(root=str(root),files=len(value['files']),logical_bytes=sum(r['bytes'] for r in value['files']),
        allocated_bytes=sum(r['allocated_bytes'] for r in value['files']),prepared=value['persistent_prepared'])
    ref=put(objects,account,value['persistent_prepared']['identity']['key'].replace('prepared.json','removed.json'),raw_json(result))
    durable_json(removed,dict(**result,receipt=ref))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--account',choices=ROOTS,required=True)
    p.add_argument('--phase',choices=['prepare','apply'],required=True)
    args=p.parse_args();account=args.account
    if Path.home()!=Path('/home')/account or os.getuid()!=({'wenjie':1005,'wangly':1007}[account]):
        raise ValueError('wrong account')
    base=Path.home()/'.local/state/sirui'/TASK;base.mkdir(parents=True,exist_ok=True)
    os.environ['SIRUI_CLEANUP_ADDITIONS']=str(base/'additions.jsonl')
    hot=Path('/tmp')/(account+'-'+TASK)/'hot-archive';hot.mkdir(parents=True,exist_ok=True)
    objects=BoundedReads(client(account));results=[]
    for name in ROOTS[account]:
        root=Path(name);control=base/'hot'/digest(name.encode());control.mkdir(parents=True,exist_ok=True)
        plan_path=control/'plan.json'
        if not plan_path.exists():
            if not root.exists():results.append(dict(root=name,already_absent=True));continue
            checked_references([name],account=account)
            plan=inventory(root);durable_json(plan_path,plan)
            put(objects,account,PRODUCTION_CERTIFICATE+'hot/'+account+'/'+digest(name.encode())+'/plan.json',plan_path.read_bytes())
        plan=json.loads(plan_path.read_bytes())
        if plan['root']!=name:raise ValueError('hot plan outside approved root')
        for number,rows in enumerate(groups(plan['files'])):
            directory=control/f'chunk-{number:04d}'
            if args.phase=='prepare':
                value=prepare_chunk(objects,account,root,rows,control,hot,number)
                results.append(dict(root=name,chunk=number,prepared_files=len(rows)))
            else:
                value=json.loads((directory/'prepared.json').read_bytes())
                if value['files']!=rows or value['root']!=name:raise ValueError('prepared hot scope differs')
                results.append(apply_chunk(objects,account,value,directory))
            print(json.dumps(results[-1]),flush=True)
    durable_json(base/('hot-'+args.phase+'.json'),dict(account=account,results=results))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
