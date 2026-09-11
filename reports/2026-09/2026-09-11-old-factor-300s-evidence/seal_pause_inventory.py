"""Archive pause evidence and inventory superseded payloads on the company server."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys

REPO = Path('/home/wenjie/src/sirui-quant-research')
BASE = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank')
HOT = Path('/home/wenjie/.cache/sirui-f40')
SEAL = BASE / 'optimization-audit-20260911/pause-d3950ebf'
sys.path[:0] = [str(REPO/'因子/algobench/src')]


def read(path):
    return json.loads(path.read_text())


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def owned_file(path, boundary):
    assert not path.is_symlink()
    path.resolve().relative_to(boundary.resolve())
    info = path.stat()
    assert info.st_uid == os.getuid()
    return dict(path=str(path), bytes=info.st_size, uid=info.st_uid)


SEAL.mkdir(parents=True, exist_ok=False)
baselines = {}
for date in ('2026-04-22', '2026-01-13'):
    root = BASE/f'full-6482b8a2-{date.replace("-", "")}-e8c16q24p1-m80k30-pub16-direct-gzip-r01'
    assert read(root/'FACTOR_BANK_RESULT.json')['passed']
    assert read(root/'factor_exact_comparison.json')['passed']
    baselines[date] = root
save(SEAL/'retained_baselines.json', {date: dict(root=str(root), receipts={
    name: dict(sha256=digest(root/name), content=read(root/name)) for name in (
        'FACTOR_BANK_RESULT.json', 'factor_exact_comparison.json', 'run_identity.json')})
    for date, root in baselines.items()})

# Diagnostic runs omit all-null auxiliary columns created by other stocks.
# Keep the failed whole-frame comparison; this is a separate scoped receipt.
import pandas as pd
import pyarrow.parquet as pq
from algobench.formal_panel import resolve_day_manifest
from algobench.formal_day_buckets import formal_day_bucket_root
from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
diagnostic = BASE/'diagnostic-6c18a83a-20260113-002202-e8c1q1-m80k30-pub4-r01'
reference = baselines['2026-01-13']
results = [read(root/'result.json') for root in (diagnostic, reference)]
frames = [pq.ParquetFile(r['output_files'][0]['path']).read().to_pandas() for r in results]
left = frames[0]
right = frames[1].loc[frames[1].code.eq('002202')].reset_index(drop=True)
assert left.code.tolist() == ['002202']
extra = sorted(set(right)-set(left))
assert extra and all(name.startswith('diag__') and right[name].isna().all() for name in extra)
pd.testing.assert_frame_equal(left, right.loc[:,left.columns], check_exact=True)
manifests = [resolve_day_manifest(r['factor_manifests'][0]) for r in results]
exact = []
audits = []
telemetry = []
for root, manifest in zip((diagnostic, reference), manifests):
    row = next(r for r in manifest['stock_day_exactness_evidence'] if r['code']=='002202')
    exact.append({k:row[k] for k in ('input_tables','factor_events','shared_artifacts','response_winners')})
    bucket = formal_day_bucket_root(root,'2026-01-13',window_token=manifest['factor_window_token'])
    entries = read(bucket/'manifest.json')['metadata']['entries']
    audits.append({kind:{k:entries[kind]['002202'][k] for k in ('row_count','logical_fingerprint','schema_version')}
        for kind in RAW_BANK_AUDIT_SCHEMAS})
assert exact[0] == exact[1]
assert audits[0] == audits[1]
receipt = dict(passed=True, scope='one-stock diagnostic; not full-day performance acceptance',
    diagnostic=str(diagnostic), reference=str(reference), common_columns=len(left.columns),
    auxiliary_columns_absent_from_diagnostic=extra, absent_auxiliary_values_all_null=True,
    exact_panel_values=True, exact_input_artifact_response_identity=True, exact_order_audits=audits[0],
    original_comparison_retained=str(diagnostic/'factor_exact_comparison.json'))
save(SEAL/'diagnostic_scoped_comparison.json', receipt)
del frames, manifests, exact, audits

files, trees, skipped, retired = [], [], [], []
keys = ('runtime_content_sha256','registry_sha256','config_sha256','labels_built','l1_manifest','resolved_base_config','window_config')
for root in sorted(BASE.glob('full-*')):
    if root in baselines.values() or not (root/'run_identity.json').exists():
        continue
    identity = read(root/'run_identity.json')
    dates = identity.get('dates',[])
    if len(dates)!=1 or dates[0] not in baselines:
        skipped.append(dict(root=str(root), reason='outside retained date coverage'))
        continue
    replacement = baselines[dates[0]]
    target_identity = read(replacement/'run_identity.json')
    differences = [k for k in keys if identity.get(k)!=target_identity.get(k)]
    if differences:
        skipped.append(dict(root=str(root), reason='identity requires separate review', differences=differences))
        continue
    payload = root/'derived_day_buckets'
    selected = [owned_file(p,payload) for p in payload.rglob('*.parquet')] if payload.exists() else []
    for row in selected:
        row.update(kind='superseded_order_audit',run_root=str(root),replacement=str(replacement))
    files.extend(selected)
    retired.append(dict(root=str(root),replacement=str(replacement),payload_files=len(selected),
        payload_bytes=sum(row['bytes'] for row in selected),identity_sha256=digest(root/'run_identity.json')))

for root in sorted(HOT.iterdir()):
    target=root/'numba'
    if root.name.startswith(('full-','diagnostic-','linux-tests-')) and target.is_dir():
        selected=[owned_file(p,target) for p in target.rglob('*') if p.is_file()]
        files.extend({**row,'kind':'regenerable_jit'} for row in selected)
        trees.append(str(target))
for root in sorted(Path('/tmp').glob('sirui-raw-bank-*')):
    assert not root.is_symlink() and root.stat().st_uid==os.getuid()
    selected=[owned_file(p,root) for p in root.rglob('*') if p.is_file()]
    if selected:
        run=BASE/root.name.removeprefix('sirui-raw-bank-')
        if not any(row['root']==str(run) for row in retired):
            skipped.append(dict(root=str(root),reason='nonempty temporary tree requires separate provenance review'))
            continue
    files.extend({**row,'kind':'retired_temporary_spool'} for row in selected)
    trees.append(str(root))

record=dict(revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip(),
    purpose='pause; retain two complete same-revision baselines and all matching caches, panels, profiles and manifests',
    retained_baselines=list(map(str,baselines.values())),retired_runs=retired,files=files,trees=trees,skipped=skipped,
    totals={kind:dict(files=sum(r['kind']==kind for r in files),bytes=sum(r['bytes'] for r in files if r['kind']==kind))
        for kind in sorted({r['kind'] for r in files})})
save(SEAL/'cleanup_plan.json',record)
print(json.dumps({k:v for k,v in record.items() if k not in ('files','trees','retired_runs')},ensure_ascii=False))
