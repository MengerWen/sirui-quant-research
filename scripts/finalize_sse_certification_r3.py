"""Validate r3 storage, close task-owned hot inputs, and package bounded evidence."""
import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import tarfile

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.audits.server_inputs import sha,write
from audit_sse_native_certification_inputs import hot_references
from scan_sse_matching_timestamps_r3 import ROOT,HOT

def cleanup():
    required=['summary.json','known-phases.json','v1/verification.json','power/2024-01-02.jsonl.gz',
        'power/2026-06-30.jsonl.gz','speed/summary.json','layered-analysis.json']
    if any(not (ROOT/name).exists() for name in required):raise ValueError('a hot-data consumer has no completion receipt')
    if not HOT.exists():
        if not (ROOT/'hot-deletion.json').exists():raise ValueError('missing hot root without deletion receipt')
        return
    if HOT.is_symlink() or HOT.resolve()!=HOT or HOT.stat().st_uid!=os.getuid():raise ValueError('hot root identity differs')
    references=hot_references(HOT)
    catalog=json.loads((ROOT/'q2/catalog.json').read_text())
    allowed={p['path']:p for p in catalog['pages']}
    files=[];directories=[]
    device=HOT.stat().st_dev
    for base,dirs,names in os.walk(HOT,followlinks=False):
        for name in dirs+names:
            p=Path(base)/name;s=p.lstat()
            if p.is_symlink() or not p.resolve().is_relative_to(HOT) or s.st_uid!=os.getuid() or s.st_dev!=device:
                raise ValueError('hot member owner/device/boundary differs: '+str(p))
            if p.is_dir():directories.append(p);continue
            if not p.is_file() or s.st_nlink!=1 or str(p) not in allowed:raise ValueError('unregistered hot member: '+str(p))
            digest=sha(p)
            if digest!=allowed[str(p)]['sha256']:raise ValueError('queue hot identity differs: '+str(p))
            files.append(dict(path=str(p),inode=s.st_ino,bytes=s.st_size,sha256=digest))
    write(ROOT/'hot-deletion-plan.json',dict(root=str(HOT),references=references,files=files,
        consumers_complete=['main','queue semantic witness','power','opening-zero','known-phases','speed'],
        retention='Q1 retained; Q2 raw bytes expired after comparison; source tables and r2 caches retained'))
    for row in files:
        p=Path(row['path'])
        if p.stat().st_ino!=row['inode'] or sha(p)!=row['sha256']:raise ValueError('hot member changed before deletion')
        p.unlink()
    for p in sorted(directories,key=lambda p:len(p.parts),reverse=True):p.rmdir()
    HOT.rmdir()
    write(ROOT/'hot-deletion.json',dict(root=str(HOT),root_absent=not HOT.exists(),removed_files=len(files),
        logical_bytes=sum(r['bytes'] for r in files),q2_catalog_sha256=sha(ROOT/'q2/catalog.json'),
        lost_capability='Q2 original bytes require a new source query; derived comparisons and bounded samples retained'))

def package():
    target=ROOT/'delivery/evidence'
    target.mkdir(parents=True,exist_ok=True)
    fixed=['identity.json','summary.json','layered-analysis.json','time-policy.json','q1-alignment-and-phases.json',
        'queue-semantics.json','known-phases.json','known-phase-flags.jsonl.gz','hot-deletion-plan.json','hot-deletion.json',
        'opening-rule-audit.json','auction-rule-source.json','report-metrics.json','cancellation-samples.json']
    selected=[ROOT/p for p in fixed if (ROOT/p).exists()]
    selected.extend(ROOT/name for name in ('evidence-tests.txt','post-tests.txt','post-final-tests.txt') if (ROOT/name).exists())
    for name in ('closure','days','receipts','v1','power','speed','opening-zero','queue-semantics','q1','q2','cleanup','phases','projection-inputs','report-tables'):
        directory=ROOT/name
        if directory.exists():
            selected.extend(p for p in directory.rglob('*') if p.is_file() and p.suffix in ('.json','.jsonl','.gz','.txt','.csv') and p.name!='evidence.tar.gz')
    resources=[]
    for pointer in ROOT.glob('*guard.json'):
        raw=pointer.read_text().strip()
        source=Path(raw) if not raw.startswith('{') else pointer
        value=json.loads(source.read_text())
        copy=target/'resources'/pointer.name
        write(copy,value)
        resources.append(dict(pointer=str(pointer),manifest=str(source),sha256=sha(source),name=value['name'],
            revision=value['git_revision'],exit_code=value['exit_code'],resource_usage=value.get('resource_usage'),
            business_command_timing=value.get('business_command_timing'),resource_evidence=value.get('resource_evidence'),
            scope_memory_peak_bytes=value.get('scope_memory_peak_bytes'),trading_window=value.get('trading_window')))
    write(target/'resources.json',resources)
    for source in selected:
        destination=target/source.relative_to(ROOT)
        destination.parent.mkdir(parents=True,exist_ok=True)
        if not destination.exists() or sha(source)!=sha(destination):shutil.copyfile(source,destination)
        if sha(source)!=sha(destination):raise ValueError('delivery copy identity differs')
    members=[p for p in target.rglob('*') if p.is_file()]
    write(target/'manifest.json',dict(files=[dict(path=str(p.relative_to(target)),bytes=p.stat().st_size,sha256=sha(p)) for p in sorted(members)],
        raw_queue_exported=False,raw_event_exported=False,full_order_tables_exported=False))
    archive=ROOT/'delivery/evidence.tar.gz'
    with tarfile.open(archive,'w:gz') as stream:stream.add(target,arcname='evidence')
    q1=sum(p.stat().st_size for p in (ROOT/'q1').rglob('*') if p.is_file())
    total=sum(p.stat().st_size for p in ROOT.rglob('*') if p.is_file())
    storage=dict(root=str(ROOT),total_bytes=total,q1_bytes=q1,certification_bytes=total-q1,
        certification_limit_bytes=256*2**20,q1_limit_bytes=512*2**20,hot_absent=not HOT.exists(),
        archive_sha256=sha(archive),archive_bytes=archive.stat().st_size)
    if total-q1>256*2**20 or q1>512*2**20:raise ValueError('r3 storage admission exceeded')
    write(ROOT/'storage-final.json',storage)
    print(json.dumps(storage),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cleanup-hot',action='store_true');parser.add_argument('--package',action='store_true')
    args=parser.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('r3 finalization requires wenjie')
    if args.cleanup_hot:cleanup()
    if args.package:package()
