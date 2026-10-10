import os,json,shutil,hashlib,subprocess
from pathlib import Path
from datetime import datetime,timezone
base=Path('/home/wenjie/hdd-store/outputs/sirui/sse-reconstructed-seq-20261010')
assert subprocess.check_output(['id','-un'],text=True).strip()=='wenjie'
paths=[Path('/tmp')/name for name in ['wenjie-sse-diagnostic-test-20261010','wenjie-sse-gap-audit-test-20261010','wenjie-sse-opening-gap-final-test-20261010','wenjie-sse-r10-native-stack-extract-20261010.py','wenjie-sse-r10-native-io-20261010.trace']]
def sha(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
references=[];exceptions=[]
anc=set();pid=os.getpid()
while pid>1:
 anc.add(pid)
 try:pid=int((Path('/proc')/str(pid)/'stat').read_text().split(') ',1)[1].split()[1])
 except (OSError,ValueError):break
for proc in Path('/proc').iterdir():
 if not proc.name.isdigit():continue
 try:
  if proc.stat().st_uid!=os.getuid() or int(proc.name) in anc:continue
  comm=(proc/'comm').read_text().strip()
  system=comm in {'systemd','(sd-pam)'} and (proc/'cgroup').read_text().strip().endswith('/user@1005.service/init.scope')
  values=[(proc/'cmdline').read_bytes().replace(b'\0',b' ').decode(errors='replace')]
  for field in ['cwd','exe']:
   try:values.append(os.readlink(proc/field))
   except PermissionError:
    if not system:raise
    exceptions.append([proc.name,field,comm])
  try:
   for fd in (proc/'fd').iterdir():
    try:values.append(os.readlink(fd))
    except FileNotFoundError:pass
   values.append((proc/'maps').read_text())
  except PermissionError:
   if not system:raise
   exceptions.append([proc.name,'fd/maps',comm])
  for root in paths:
   if any(str(root) in value for value in values):references.append([proc.name,str(root)])
 except FileNotFoundError:pass
assert not references,references
removed=[];archive=base/'debug-scratch-archive';archive.mkdir(exist_ok=True)
for p in paths:
 assert p.parent==Path('/tmp') and p.resolve()==p and not p.is_symlink()
 if not p.exists():continue
 st=p.stat();assert st.st_uid==os.getuid()
 children=[f for f in p.rglob('*') if not f.is_symlink()] if p.is_dir() else [p]
 assert all(f.stat().st_dev==st.st_dev and f.stat().st_uid==os.getuid() for f in children)
 size=sum(f.stat().st_size for f in children if f.is_file())
 saved=None
 if p.is_file():
  saved=archive/p.name;shutil.copyfile(p,saved);assert sha(saved)==sha(p)
 assert p.stat().st_ino==st.st_ino and p.stat().st_mtime_ns==st.st_mtime_ns
 if p.is_dir():shutil.rmtree(p)
 else:p.unlink()
 assert not p.exists()
 removed.append(dict(path=str(p),bytes=size,owner_uid=st.st_uid,st_dev=st.st_dev,
  preserved_as=str(saved) if saved else 'synthetic fixtures reproducible from published tests'))
truth=Path('/home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008/orig-2026-06-30/panel_win0930_0935/shards/date=2026-06-30.parquet')
sealed=Path('/home/wenjie/hdd-store/outputs/sirui/sse-clock-v2-seal-20261010/clock-only/sse-clock/2026-06-30/clock.json')
assert sha(truth)=='ede059d87e4c6411fd76df2a6fa655d0547dce2cadd5531e1c25b3c1d180e4fc'
assert sha(sealed)=='dd754f532fba25e7474c783479c75b7ac12c08a5b71700ab5c8ae79ebbcd6f75'
validations=[]
for day in ['2024-01-02','2026-06-30']:
 old=base/f'sse-diagnostic-{day}';new=base/f'sse-diagnostic-final-{day}'
 a=json.loads((old/'diagnostic.json').read_text());b=json.loads((new/'diagnostic.json').read_text())
 assert a['channels']==b['channels'] and a['segments']==b['segments']
 for ch in range(1,7):assert sha(old/f'channel-{ch}.npz')==sha(new/f'channel-{ch}.npz')
 validations.append(dict(day=day,channel_counts_equal=True,birth_bins_equal=True,index_payloads_equal=True,
  diagnostic_sha256=sha(new/'diagnostic.json')))
receipt=dict(account='wenjie',utc=datetime.now(timezone.utc).isoformat(),removed=removed,
 process_references=references,permission_exceptions=exceptions,validations=validations,
 formal_szse_panel_sha256=sha(truth),sealed_v2_sha256=sha(sealed),wangly_accessed=False,
 raw_inputs_and_persistent_results_preserved=True)
(base/'sse-closeout.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps(receipt))
