"""Prune terminal SSE v2 hot copies after persistent hash and archive readback."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import tarfile
import time

from cleanup_calibration_storage import checked_stat, digest, no_references, verify_row, write_json

ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013')
BASE = Path('/tmp/wenjie-sse-original-v2-20261013')
PERFORMANCE = Path('/tmp/wenjie-sse-v2-performance-20261014')
OUT = Path('/tmp/wenjie-sse-v2-cleanup-20261014')
REPO = Path('/home/wenjie/src/sirui-quant-research')
HOT = (BASE, PERFORMANCE)
ORDER_OUT = Path('/tmp/wenjie-sse-v2-source-audit-20261014')
DIAGNOSTIC_SUFFIXES = {'.json', '.jsonl', '.log', '.pointer', '.txt', '.py', '.pstats'}


def idle():
    for root in HOT:
        if root.is_symlink() or root.resolve() != root or root.stat().st_uid != os.getuid():
            raise ValueError('hot root identity changed')
        if root.stat().st_dev != Path('/tmp').stat().st_dev:
            raise ValueError('hot root is not on the expected temporary filesystem')
    no_references(HOT, login_user='wenjie')


def proof():
    status = PERFORMANCE / 'final-resume-status.json'
    record = json.loads(status.read_text())
    if record['current_stage'] != 'complete' or any(s['exit_code'] != 0 for s in record['stages']):
        raise ValueError('research is not terminal')
    aggregate = json.loads((BASE / 'evidence/aggregate.json').read_text())
    if len(aggregate['contracts']) != 25 or len(aggregate['forward']['days']) != 3:
        raise ValueError('final contracts or forward dates are incomplete')
    return dict(status_sha256=digest(status), aggregate_sha256=digest(BASE/'evidence/aggregate.json'),
                research_revision='5753f48b81388cb1feae71a4b62c2a57f364c254')


def source_index():
    rows = list(json.loads((ROOT/'storage.json').read_text())['files'])
    for day in json.loads((ROOT/'inputs.json').read_text())['days']:
        for table in ('order', 'trade', 'cancel'):
            rows.extend(json.loads((Path(day['root'])/(table+'-complete.json')).read_text())['files'])
    unique = {}
    for row in rows:
        p = Path(row['path'])
        if not p.is_absolute() or not p.is_relative_to(Path('/home/wenjie/hdd-store/outputs/sirui')):
            raise ValueError('persistent source is outside the approved results tree')
        entry = dict(path=str(p), bytes=row['bytes'], sha256=row['sha256'])
        if p in unique and unique[p] != entry:
            raise ValueError('persistent source records disagree')
        unique[p] = entry
    return list(unique.values())


def source_for(row, sources):
    return next((s for s in sources if s['bytes'] == row['bytes'] and s['sha256'] == row['sha256']), None)


def verify_source(row):
    p = Path(row['path'])
    checked_stat(p, Path('/home/wenjie/hdd-store/outputs/sirui'))
    if p.stat().st_size != row['bytes'] or digest(p) != row['sha256']:
        raise ValueError('persistent counterpart changed')


def available_sources(rows):
    available, unavailable = [], []
    for row in rows:
        try:
            checked_stat(row['path'],Path('/home/wenjie/hdd-store/outputs/sirui'))
        except (PermissionError,FileNotFoundError,ValueError) as error:
            unavailable.append(dict(row,error=type(error).__name__))
        else:
            available.append(row)
    return available,unavailable


def pool_map(function, rows):
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(function, rows))


def source_link(path, target):
    """Only the recorded local input aliases may be preserved without traversal."""
    path, target = Path(path), Path(target)
    relative = path.relative_to(BASE).parts
    if len(relative)==3 and relative[0]=='snapshot-publication-audit' and relative[2]=='input':
        return target==BASE/'snapshot-audit'/relative[1]/'input'
    if (len(relative)==4 and relative[:2]==('replay','XSHE') and relative[3]=='input'
            and relative[2] in ('2024-01-02','2024-04-01','2024-07-01','2024-10-08','2025-01-02')):
        return target==BASE/'replay-76c107-counterexample'/'XSHE'/relative[2]/'input'
    return False


def archive(rows, plan):
    members = {str(Path(r['path']).relative_to('/tmp')): r for r in rows}
    archive_path = OUT/'recovery.tar.gz'
    manifest = json.dumps(dict(schema='sse-v2-hot-cleanup-v1', files=rows, plan=plan), ensure_ascii=False).encode()
    restore = ('Verify SHA-256 and every manifest member before extracting into a new directory.\n'
               'Exact duplicates restore from retained_source.path with its recorded SHA-256.\n'
               'Arrow derivatives restore with sse_original_v2_forward_arrow.prepare_page using the archived\n'
               'receipt source_sha256, input_columns, selected_codes and the recorded code revision.\n'
               'Python bytecode is regenerated by the retained interpreter and source.\n'
               'Raw data, fitted models, final contracts, stock receipts and guard records remain protected.\n').encode()
    with tarfile.open(archive_path, 'w:gz', compresslevel=1) as bundle:
        for name, row in members.items():
            verify_row(row)
            bundle.add(row['path'], arcname=name, recursive=False)
        for name, payload in [('manifest.json',manifest), ('RESTORE.md',restore)]:
            info = tarfile.TarInfo(name); info.size = len(payload)
            bundle.addfile(info, io.BytesIO(payload))
    import sys
    sys.path.insert(0, str(BASE/'site'))
    from sse_original_v2_inputs import save_payload
    target = ROOT/'evidence/hot-cleanup-20261014'/('recovery-'+digest(archive_path)+'.tar.gz')
    receipt = save_payload(archive_path, target, ROOT)
    if digest(target) != receipt['sha256']:
        raise ValueError('archive readback changed')
    with tarfile.open(target, 'r:gz') as bundle:
        actual = bundle.getmembers()
        if {m.name for m in actual} != set(members)|{'manifest.json','RESTORE.md'} or len(actual) != len(members)+2:
            raise ValueError('archive member inventory changed')
        for member in actual:
            if not member.isfile():
                raise ValueError('archive contains a special file')
            data = bundle.extractfile(member)
            h = hashlib.sha256()
            for block in iter(lambda: data.read(8*1024**2), b''):
                h.update(block)
            expected = members[member.name]['sha256'] if member.name in members else hashlib.sha256(
                manifest if member.name == 'manifest.json' else restore).hexdigest()
            if h.hexdigest() != expected:
                raise ValueError('archive member readback changed')
    return receipt


def plan():
    if OUT.exists():
        raise ValueError('cleanup requires a fresh output directory')
    idle()
    terminal = proof()
    sources,unavailable = available_sources(source_index())
    print(json.dumps(dict(available_sources=len(sources),preserved_unreadable_sources=len(unavailable))),flush=True)
    sizes = {r['bytes'] for r in sources}
    candidates, diagnostics, kept, links = [], [], Counter(), []
    for root in HOT:
        for directory, subdirs, filenames in os.walk(root, followlinks=False):
            here = Path(directory)
            subdirs[:] = [s for s in subdirs if not (root == BASE and here == BASE and s in ('site','guard'))]
            for subdir in list(subdirs):
                p = here/subdir
                s=p.lstat()
                if p.is_symlink():
                    target=os.readlink(p)
                    if (root!=BASE or s.st_uid!=os.getuid() or s.st_dev!=root.stat().st_dev
                            or not source_link(p,target) or Path(target).is_symlink()):
                        raise ValueError('unregistered hot input alias')
                    links.append(dict(path=str(p),target=target,uid=s.st_uid,dev=s.st_dev))
                    subdirs.remove(subdir)
                    continue
                if s.st_uid != os.getuid() or s.st_dev != root.stat().st_dev:
                    raise ValueError('unexpected link, owner or filesystem in hot tree')
            for name in filenames:
                p = here/name
                row = dict(path=str(p), root=str(root), **checked_stat(p,root))
                if p.suffix == '.parquet' and row['bytes'] in sizes:
                    row['kind']='exact_duplicate'; candidates.append(row)
                elif p.suffix == '.arrow' and p.parent.name == 'shared-arrow':
                    metadata = p.with_suffix('.json')
                    if not metadata.exists():
                        kept['arrow_without_receipt'] += row['bytes']; continue
                    receipt = json.loads(metadata.read_text())
                    source = next((s for s in sources if s['sha256'] == receipt.get('source_sha256')),None)
                    if (source is None or receipt.get('schema') != 'sse-forward-shared-arrow-input-v1'
                            or receipt.get('path') != str(p) or receipt.get('bytes') != row['bytes']):
                        kept['arrow_without_durable_recipe'] += row['bytes']; continue
                    row.update(kind='rebuildable_arrow', retained_source=source, recipe=receipt,
                               recipe_path=str(metadata), recipe_sha256=digest(metadata))
                    candidates.append(row)
                elif root == BASE and p.is_relative_to(BASE/'pycache') and p.suffix == '.pyc':
                    row['kind']='bytecode'; candidates.append(row)
                elif root == PERFORMANCE and p.suffix in DIAGNOSTIC_SUFFIXES:
                    diagnostics.append(row)
                else:
                    kept['unique_or_protected'] += row['bytes']
    def hash_row(row):
        row['sha256']=digest(row['path'])
        if row.get('kind') == 'exact_duplicate':
            source = source_for(row,sources)
            if source is None:
                return None
            row['retained_source']=source
        if row.get('kind') == 'rebuildable_arrow' and row['sha256'] != row['recipe']['sha256']:
            raise ValueError('Arrow derivative does not match its receipt')
        return row
    hashed = pool_map(hash_row,candidates)
    print(json.dumps(dict(hashed_hot_files=len(candidates))),flush=True)
    rejected = [r for r,h in zip(candidates,hashed,strict=True) if h is None]
    targets = [r for r in hashed if r is not None]
    retained = {r['retained_source']['path']:r['retained_source'] for r in targets if 'retained_source' in r}
    pool_map(verify_source,retained.values())
    print(json.dumps(dict(verified_persistent_sources=len(retained))),flush=True)
    diagnostics = pool_map(hash_row, diagnostics)
    recipe_files = {r['recipe_path'] for r in targets if r['kind']=='rebuildable_arrow'}
    for p in sorted(recipe_files):
        p=Path(p); root=next(r for r in HOT if p.is_relative_to(r))
        if not any(r['path']==str(p) for r in diagnostics):
            diagnostics.append(dict(path=str(p),root=str(root),**checked_stat(p,root),sha256=digest(p)))
    OUT.mkdir()
    record = dict(schema='sse-v2-hot-cleanup-v1',created_utc=datetime.now(timezone.utc).isoformat(),
                  terminal=terminal,cleanup_revision=subprocess.check_output(['git','-C',str(REPO),'rev-parse','HEAD'],text=True).strip(),
                  targets=targets,diagnostics=diagnostics,retained_sources=list(retained.values()),
                  preserved_input_aliases=links,
                  preserved_unreadable_sources=unavailable,
                  kept_bytes=dict(kept),unique_parquet_files=len(rejected),unique_parquet_bytes=sum(r['bytes'] for r in rejected),
                  before={str(r):sum(p.stat().st_size for p in r.rglob('*') if p.is_file()) for r in HOT})
    write_json(OUT/'plan.json',record)
    record['archive']=archive(diagnostics,record)
    write_json(OUT/'plan.json',record)
    print(json.dumps(dict(planned_files=len(targets),logical_bytes=sum(r['bytes'] for r in targets),
                         allocated_bytes=sum(r['allocated_bytes'] for r in targets),archive=record['archive'],
                         kinds=dict(Counter(r['kind'] for r in targets))),ensure_ascii=False),flush=True)


def apply():
    record=json.loads((OUT/'plan.json').read_text())
    idle()
    if proof()!=record['terminal'] or digest(record['archive']['path'])!=record['archive']['sha256']:
        raise ValueError('terminal proof or recovery archive changed')
    pool_map(verify_source,record['retained_sources'])
    pool_map(verify_row,record['targets'])
    removed=[]
    result=dict(schema=record['schema'],started_utc=datetime.now(timezone.utc).isoformat(),plan_sha256=digest(OUT/'plan.json'),
                archive=record['archive'],removed=removed,complete=False)
    write_json(OUT/'receipt.json',result)
    try:
        for n,row in enumerate(record['targets']):
            if n%128==0:
                idle()
            if Path(row['root']) not in HOT:
                raise ValueError('target outside explicit hot whitelist')
            # Hashes were rechecked before this idle-only deletion phase; metadata is checked immediately again.
            current=checked_stat(row['path'],row['root'])
            if current!= {k:row[k] for k in current}:
                raise ValueError('target changed during cleanup')
            Path(row['path']).unlink()
            if Path(row['path']).exists():
                raise ValueError('target is still present')
            removed.append(dict(path=row['path'],kind=row['kind'],bytes=row['bytes'],allocated_bytes=row['allocated_bytes']))
            if n%512==0:
                write_json(OUT/'receipt.json',result)
        # Diagnostics remain in the verified private archive and are small; retain local receipts for discovery.
        pool_map(verify_source,record['retained_sources'])
        idle()
        result['complete']=all(not Path(r['path']).exists() for r in record['targets'])
        result['after']={str(r):sum(p.stat().st_size for p in r.rglob('*') if p.is_file()) for r in HOT}
        result['protected']={str(BASE/n):(BASE/n).exists() for n in ('site','models','evidence','guard')}
    finally:
        result.update(removed_files=len(removed),removed_logical_bytes=sum(r['bytes'] for r in removed),
                      removed_allocated_bytes=sum(r['allocated_bytes'] for r in removed),
                      finished_utc=datetime.now(timezone.utc).isoformat())
        write_json(OUT/'receipt.json',result)
    import sys
    sys.path.insert(0,str(BASE/'site'))
    from sse_original_v2_inputs import save_payload
    public={k:v for k,v in result.items() if k!='removed'}
    public['kinds']=dict(Counter(r['kind'] for r in removed))
    public['plan']=save_payload(OUT/'plan.json',ROOT/'evidence/hot-cleanup-20261014'/('plan-'+digest(OUT/'plan.json')+'.json'),ROOT)
    public['receipt']=save_payload(OUT/'receipt.json',ROOT/'evidence/hot-cleanup-20261014'/('receipt-'+digest(OUT/'receipt.json')+'.json'),ROOT)
    public['registered_payload_bytes']=sum(r['bytes'] for r in json.loads((ROOT/'storage.json').read_text())['files'])
    write_json(OUT/'summary.json',public)
    print(json.dumps(public,ensure_ascii=False),flush=True)


def metadata_target(row):
    p,root=Path(row['path']),Path(row['root'])
    if not p.is_relative_to(root):
        return False
    if root==BASE:
        return p.parent.name=='shared-arrow' and p.suffix=='.json'
    if root==PERFORMANCE:
        return not (p.parent==root and (p.name=='final-resume-status.json' or p.suffix=='.pointer'))
    return False


def prune_metadata():
    record=json.loads((OUT/'plan.json').read_text())
    summary=json.loads((OUT/'summary.json').read_text())
    if not summary['complete'] or digest(OUT/'plan.json')!=summary['plan']['sha256']:
        raise ValueError('primary cleanup is incomplete or its plan changed')
    idle()
    if digest(record['archive']['path'])!=record['archive']['sha256']:
        raise ValueError('recovery archive changed')
    rows=[r for r in record['diagnostics'] if metadata_target(r)]
    pool_map(verify_row,rows)
    removed=[]
    result=dict(complete=False,archive=record['archive'],removed=removed)
    try:
        for n,row in enumerate(rows):
            if n%128==0:
                idle()
            verify_row(row)
            Path(row['path']).unlink()
            removed.append(dict(path=row['path'],bytes=row['bytes'],allocated_bytes=row['allocated_bytes']))
        result['complete']=all(not Path(r['path']).exists() for r in rows)
        if proof()!=record['terminal']:
            raise ValueError('retained terminal proof changed')
    finally:
        result.update(removed_files=len(removed),removed_logical_bytes=sum(r['bytes'] for r in removed),
                      removed_allocated_bytes=sum(r['allocated_bytes'] for r in removed))
        write_json(OUT/'metadata-receipt.json',result)
    import sys
    sys.path.insert(0,str(BASE/'site'))
    from sse_original_v2_inputs import save_payload
    receipt=save_payload(OUT/'metadata-receipt.json',ROOT/'evidence/hot-cleanup-20261014'/
                         ('metadata-'+digest(OUT/'metadata-receipt.json')+'.json'),ROOT)
    public={k:v for k,v in result.items() if k!='removed'}
    public['receipt']=receipt
    write_json(OUT/'metadata-summary.json',public)
    print(json.dumps(public),flush=True)


def order_object_key(path):
    p=PurePosixPath(Path(path).as_posix())
    scope=PurePosixPath(ROOT.as_posix())/'order-ids'
    if not p.is_absolute() or '..' in p.parts or not p.is_relative_to(scope):
        raise ValueError('object outside registered order identity scope')
    relative=p.relative_to(scope).parts
    names={'channel-gaps.parquet','channel-summary.json','channel_security-gaps.parquet',
           'channel_security-summary.json','first-appearance.parquet','security-gaps.parquet',
           'security-summary.json','summary.json'}
    if relative!=('receipt.json',) and not (len(relative)==2 and
            relative[0] in ('2024-01-02','2026-06-30') and relative[1] in names):
        raise ValueError('object outside registered order identity scope')
    return 'quota/wenjie/'+p.relative_to('/home/wenjie/hdd-store').as_posix()


def registered_order_sources():
    evidence=REPO/'reports/2026-10/2026-10-14-sse-v2-cleanup-evidence/server-summary.json'
    rows=json.loads(evidence.read_text())['preserved_unreadable_sources']
    registry={r['path']:r for r in source_index()}
    if len(rows)!=16 or len({r['path'] for r in rows})!=16:
        raise ValueError('preserved source inventory changed')
    sources=[]
    for row in rows:
        order_object_key(row['path'])
        source={k:row[k] for k in ('path','bytes','sha256')}
        if registry.get(source['path'])!=source:
            raise ValueError('registered order evidence changed')
        sources.append(source)
    return sources


def order_object_stat(source):
    result=subprocess.run(['mc','stat','--json',order_object_key(source['path'])],
                          capture_output=True,text=True,check=True,timeout=30)
    rows=[json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    if len(rows)!=1 or rows[0].get('status')!='success' or rows[0].get('type')!='file' \
            or rows[0].get('size')!=source['bytes'] or not rows[0].get('etag'):
        raise ValueError('object stat does not match registered evidence')
    return {k:rows[0][k] for k in ('size','etag','lastModified','type','metadata')}


def verify_order_batch(rows):
    from sse_original_v2_cancel_ids import verified_first_stage
    started=time.monotonic()
    if (ORDER_OUT/'absent-cache').exists():
        raise ValueError('object verification requires a fresh cache identity')
    def verify(row):
        source=row['retained_source'];before=order_object_stat(source)
        if 'source_stat' in row and row['source_stat']!=before:
            raise ValueError('retained object identity changed')
        restore=ORDER_OUT/'verified'/Path(source['path']).relative_to(ROOT)
        path,method=verified_first_stage(source['path'],source,ORDER_OUT/'absent-cache',restore)
        after=order_object_stat(source)
        if before!=after:
            raise ValueError('retained object changed during readback')
        return dict(path=source['path'],bytes=source['bytes'],sha256=source['sha256'],
                    method=method,read_path=str(path),source_stat=after)
    with ThreadPoolExecutor(max_workers=2) as pool:
        checked=list(pool.map(verify,rows))
    return dict(files=checked,seconds=time.monotonic()-started,
                bytes=sum(r['bytes'] for r in checked))


def plan_order_copies():
    idle();terminal=proof()
    if ORDER_OUT.exists():
        raise ValueError('order audit requires a fresh temporary directory')
    targets=[]
    for source in registered_order_sources():
        p=BASE/Path(source['path']).relative_to(ROOT)
        row=dict(path=str(p),root=str(BASE),retained_source=source,
                 sha256=source['sha256'],**checked_stat(p,BASE))
        if p.lstat().st_nlink!=1 or row['bytes']!=source['bytes']:
            raise ValueError('local order evidence identity changed')
        verify_row(row);targets.append(row)
    ORDER_OUT.mkdir()
    checked=verify_order_batch(targets)
    for row,source in zip(targets,checked['files'],strict=True):
        row['source_stat']=source['source_stat']
    record=dict(schema='sse-v2-order-evidence-duplicate-cleanup-v1',terminal=terminal,
                created_utc=datetime.now(timezone.utc).isoformat(),targets=targets,
                plan_readback=checked,cleanup_revision=subprocess.check_output(
                    ['git','-C',str(REPO),'rev-parse','HEAD'],text=True).strip())
    write_json(ORDER_OUT/'plan.json',record)
    from sse_original_v2_inputs import save_payload
    publication=save_payload(ORDER_OUT/'plan.json',ROOT/'evidence/hot-cleanup-20261014'/
                              ('order-plan-'+digest(ORDER_OUT/'plan.json')+'.json'),ROOT)
    write_json(ORDER_OUT/'plan-publication.json',publication)
    print(json.dumps(dict(files=len(targets),logical_bytes=sum(r['bytes'] for r in targets),
                          allocated_bytes=sum(r['allocated_bytes'] for r in targets),
                          readback_seconds=checked['seconds'],plan=publication)),flush=True)


def prune_order_copies(record):
    idle()
    if proof()!=record['terminal']:
        raise ValueError('terminal proof changed')
    pool_map(verify_row,record['targets'])
    before=verify_order_batch(record['targets'])
    idle()
    removed=[]
    result=dict(schema=record['schema'],complete=False,removed=removed,
                cleanup_revision=record['cleanup_revision'],predelete_readback=before,
                started_utc=datetime.now(timezone.utc).isoformat())
    try:
        for row in record['targets']:
            p=Path(row['path'])
            source=Path(row['retained_source']['path'])
            if p!=BASE/source.relative_to(ROOT) or row['root']!=str(BASE):
                raise ValueError('local target does not match retained order source')
            order_object_key(source);verify_row(row)
            if p.lstat().st_nlink!=1:
                raise ValueError('local target has multiple links')
            p.unlink()
            removed.append({k:row[k] for k in ('path','bytes','sha256','allocated_bytes','retained_source')})
        result['postdelete_readback']=verify_order_batch(record['targets'])
        idle()
        if proof()!=record['terminal'] or any(Path(r['path']).exists() for r in removed):
            raise ValueError('terminal proof or deletion state changed')
        result['complete']=True
    finally:
        result.update(removed_files=len(removed),removed_logical_bytes=sum(r['bytes'] for r in removed),
                      removed_allocated_bytes=sum(r['allocated_bytes'] for r in removed),
                      finished_utc=datetime.now(timezone.utc).isoformat())
        write_json(ORDER_OUT/'receipt.json',result)
    return result


def apply_order_copies():
    publication=json.loads((ORDER_OUT/'plan-publication.json').read_text())
    if digest(ORDER_OUT/'plan.json')!=publication['sha256'] or digest(publication['path'])!=publication['sha256']:
        raise ValueError('published order plan changed')
    record=json.loads((ORDER_OUT/'plan.json').read_text())
    registered={r['path']:r for r in registered_order_sources()}
    if len(record['targets'])!=16 or len({r['path'] for r in record['targets']})!=16 \
            or any(registered.get(r['retained_source']['path'])!=r['retained_source'] for r in record['targets']):
        raise ValueError('order plan differs from registered source inventory')
    result=prune_order_copies(record)
    restored=[]
    for source in registered.values():
        p=ORDER_OUT/'verified'/Path(source['path']).relative_to(ROOT)
        if p.exists():
            row=dict(path=str(p),root=str(ORDER_OUT),sha256=source['sha256'],**checked_stat(p,ORDER_OUT))
            verify_row(row)
            if row['bytes']!=source['bytes'] or p.lstat().st_nlink!=1:
                raise ValueError('verification copy changed')
            p.unlink();restored.append(str(p))
    result['verification_copies_removed']=restored
    result['plan']=publication
    write_json(ORDER_OUT/'receipt.json',result)
    from sse_original_v2_inputs import save_payload
    receipt=save_payload(ORDER_OUT/'receipt.json',ROOT/'evidence/hot-cleanup-20261014'/
                          ('order-receipt-'+digest(ORDER_OUT/'receipt.json')+'.json'),ROOT)
    summary={k:v for k,v in result.items() if k not in ('removed','verification_copies_removed')}
    summary.update(receipt=receipt,verification_copies_removed=len(restored),
                   registered_payload_bytes=sum(r['bytes'] for r in json.loads((ROOT/'storage.json').read_text())['files']))
    write_json(ORDER_OUT/'summary.json',summary)
    for root in HOT:
        pointer=root/'HOT-CACHE-CLEANUP-20261014.json'
        value=json.loads(pointer.read_text());value['order_identity_duplicate_cleanup']=summary
        write_json(pointer,value)
    print(json.dumps(summary),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['plan','apply','metadata','order-id-plan','order-id-apply'])
    args=parser.parse_args()
    {'plan':plan,'apply':apply,'metadata':prune_metadata,
     'order-id-plan':plan_order_copies,'order-id-apply':apply_order_copies}[args.operation]()
