"""Verify retained committed components and the absence of active factor work."""
from pathlib import Path
import hashlib
import json
import subprocess
import sys
import time

REPO=Path('/home/wenjie/src/sirui-quant-research')
BASE=Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank')
SEAL=BASE/'optimization-audit-20260911/pause-d3950ebf'
sys.path.insert(0,str(REPO/'因子/algobench/src'))
from algobench.formal_artifact_commit import resolve_artifact_components

active=[]
needles=('run_open5m_raw_bank.py','benchmark_launcher','diagnostic-6c18a83a-20260113-002202-r01.sh',
    'publication-after-diagnostic-6c18a83a.sh','apply_pause_cleanup.py','seal_pause_inventory.py')
for proc in Path('/proc').iterdir():
    if not proc.name.isdigit():
        continue
    try:
        if proc.stat().st_uid!=1005:
            continue
        command=(proc/'cmdline').read_bytes().replace(b'\0',b' ').decode()
        if any(name in command for name in needles) and 'base64' not in command:
            active.append(dict(pid=int(proc.name),argv=command[:500]))
    except (FileNotFoundError,PermissionError,UnicodeDecodeError):
        pass
assert not active,active
verified=[]
for date in ('20260422','20260113'):
    root=BASE/f'full-6482b8a2-{date}-e8c16q24p1-m80k30-pub16-direct-gzip-r01'
    assert not (root/'payload_retirement.json').exists()
    result=json.loads((root/'result.json').read_text())
    checks=[]
    for manifest in (root/'derived_day_buckets').rglob('manifest.json'):
        components=resolve_artifact_components(manifest.parent,
            expected_artifact_schema='formal_derived_day_buckets_v1')
        checks.extend(map(str,components.values()))
    assert len(checks)==256
    outputs=[]
    for row in result['output_files']:
        path=Path(row['path'])
        outputs.append(dict(path=str(path),bytes=path.stat().st_size,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    verified.append(dict(root=str(root),audit_components_present=len(checks),outputs=outputs))
local=SEAL/'local-validation'
local_files={path.name:dict(bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    for path in local.iterdir() if path.is_file()}
(SEAL/'local-validation-sha256.json').write_text(json.dumps(local_files,indent=2))
record=dict(status='paused',captured_unix=time.time(),
    business_revision='d3950ebf3e5d12f20ffbc1f9b1326ba91c359f0c',
    server_head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip(),
    server_dirty=subprocess.check_output(['git','status','--porcelain'],cwd=REPO,text=True),
    active_task_processes=active,retained_full_baselines=verified,
    production_601_started=False,final_300s_gate_passed=False,new_work_scheduled=False,
    filesystem=subprocess.run(['df','-B1','/tmp','/home/wenjie/.cache/sirui-f40'],capture_output=True,text=True).stdout,
    quota=subprocess.run(['quota','-vs'],capture_output=True,text=True).stdout)
(SEAL/'pause_snapshot.json').write_text(json.dumps(record,indent=2))
print(json.dumps(record))
