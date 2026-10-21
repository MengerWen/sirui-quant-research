"""Export aggregate acceptance evidence and update existing per-column CSV metadata."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from unittest.mock import patch

import numpy as np
import pandas as pd

import run_sse_visible_substitution_acceptance as previous
from algobench.audits.server_inputs import ROOT, write, sha
from algobench.sse_visible_v3 import registration_rows
from summarize_sse_substitution_acceptance_r2 import metrics, exact_equal


def manifest_from_pointer(path):
    text = path.read_text().strip()
    return json.loads(text) if text.startswith('{') else json.loads(Path(text).read_text())


def clock_index(root):
    """Keep task offsets within their original execution clock on resume."""
    receipt = previous.read_acceptance_receipt(root/'market/full.json.gz')
    rows = []
    for record in receipt['records']:
        for variant,timing in record['timing'].items():
            rows.append(dict(code=record['code'],variant=variant,
                execution_revision=record['execution_revisions'][variant],
                task_start=timing['engine_started'],task_finish=timing['engine_finished']))
    if len(rows)!=8664:
        raise ValueError('execution clock inventory is incomplete')
    pd.DataFrame(rows).sort_values(['execution_revision','task_start']).to_csv(root/'execution-clock-index.csv',index=False)
    revisions = sorted({row['execution_revision'] for row in rows})
    result = dict(clock_rule='task offsets are comparable only within one execution_revision',
        first_16_by_revision={revision:sorted([r for r in rows if r['execution_revision']==revision],
            key=lambda row:row['task_start'])[:16] for revision in revisions},
        stock_000725=[row for row in rows if row['code']=='000725'])
    write(root/'dispatch-order.json',result)
    print(json.dumps(result))


def runtime_references(directory):
    """Check task-file references without requiring unrelated mounted stores."""
    result = subprocess.run(['lsof','-F','pn','-a','-u','wenjie','+D',str(directory)],
        capture_output=True,text=True,timeout=30)
    unrelated = []
    for line in result.stderr.splitlines():
        match = re.fullmatch(r"lsof: WARNING: can't stat\(\) .+ file system (/.+)",line)
        if match:
            mount = Path(match.group(1))
            if mount==directory or mount in directory.parents or directory in mount.parents:
                raise ValueError('reference check cannot inspect task filesystem: '+line)
            unrelated.append(str(mount))
        elif line.strip()!='Output information may be incomplete.':
            raise ValueError('reference check has an unclassified diagnostic: '+line)
    if result.returncode not in (0,1):
        raise ValueError('reference check failed: '+str(result.returncode))
    return dict(method='same_uid_lsof_exact_task_subtree',references=result.stdout.splitlines(),
        unrelated_mount_stat_warnings=unrelated,returncode=result.returncode)


def precleanup(root,hot):
    """Verify retained sources and exact hot-directory ownership without deleting."""
    root,hot = root.resolve(),hot.resolve()
    expected = Path('/tmp/wenjie-open5m-queue-20261021')
    if hot!=expected or expected.is_symlink() or hot.stat().st_uid!=os.getuid():
        raise ValueError('hot cleanup boundary or owner differs')
    summary = json.loads((root/'market/summary.json').read_text())
    if summary['available']!=2888 or summary['reference_mismatches']:
        raise ValueError('vector acceptance is incomplete')
    delivery = root/'delivery'
    manifest = json.loads((delivery/'manifest.json').read_text())
    header = previous.read_receipt(root/'market/full.json.gz')
    jobs = [(delivery/row['path'],row['sha256']) for row in manifest['files']]
    jobs += [(root/'market'/row['path'],row['sha256']) for row in header['record_shards']]
    source_pages = []
    for name,source in header['identity']['sources'].items():
        path = Path(source['path'])
        jobs.append((path,source['sha256']))
        pages = json.loads(path.read_text())['files']
        source_pages.extend(pages)
        jobs.extend((Path(row['path']),row['sha256']) for row in pages)
    jobs.append((Path(header['identity']['parameter_path']),header['identity']['parameter_sha256']))
    def verify(item):
        path,expected_hash = item
        if sha(path)!=expected_hash:
            raise ValueError('retained source hash mismatch: '+str(path))
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(verify,jobs))
    paths = list(hot.rglob('*'))
    if any(path.is_symlink() or path.lstat().st_uid!=os.getuid() for path in paths):
        raise ValueError('hot inventory contains a link or foreign owner')
    references = runtime_references(hot)
    if references['references']:
        raise ValueError('hot directory retains runtime references: '+json.dumps(references))
    files = [path for path in paths if path.is_file()]
    regular = [path for path in root.rglob('*') if path.is_file()]
    receipt = dict(hot_root=str(hot),owner_uid=os.getuid(),device=hot.stat().st_dev,
        hot_files=len(files),hot_logical_bytes=sum(path.stat().st_size for path in files),
        source_pages_verified=len(source_pages),source_page_bytes=sum(row['bytes'] for row in source_pages),
        canonical_shards_verified=len(header['record_shards']),delivery_files_verified=len(manifest['files']),
        parameter_sha256=header['identity']['parameter_sha256'],runtime_references=[],
        runtime_reference_check=references,
        canonical_receipt_sha256=sha(root/'market/full.json.gz'),
        result_logical_bytes_before_receipt=sum(path.stat().st_size for path in regular),
        source_cache_unchanged=True,review_by='2026-11-21',
        retained='certified source cache, frozen parameters, canonical three-view vectors and aggregate evidence',
        retired='task hot input views, public-input mutants, union comparisons and duplicate receipt copies')
    write(root/'closeout-prepared.json',receipt)
    if json.loads((root/'closeout-prepared.json').read_text())!=receipt:
        raise ValueError('closeout preparation readback failed')
    print(json.dumps(receipt,ensure_ascii=False))


def export(root):
    market = root/'market'
    receipt = previous.read_acceptance_receipt(market/'full.json.gz')
    summary = json.loads((market/'summary.json').read_text())
    if summary['reference_mismatches']:
        raise ValueError('unresolved reference mismatches')
    records = receipt['records']
    if not (market/'resources.json').exists():
        write(market/'resources.json',dict(wall_seconds=receipt['wall_seconds'],
            compute_seconds=receipt['compute_seconds'],cpu_samples=receipt['cpu_samples'],
            task_unit='stock_one_engine',engine_runs=receipt['engine_runs'],prepared=receipt['prepared']))
    delivery = root/'delivery'
    delivery.mkdir(exist_ok=True)
    cached_reference = Path('/tmp/wenjie-open5m-queue-20261021/r2-reference')
    old_header = previous.read_receipt(cached_reference/'full.json.gz')
    old = {}
    for item in old_header['record_shards']:
        path = cached_reference/item['path']
        if sha(path)!=item['sha256']:
            raise ValueError('reference shard hash mismatch during export')
        for row in previous.read_receipt(path)['records']:
            if row['status']=='completed':
                old[row['code']] = row['values']
    columns = receipt['identity']['columns']
    codes = [row['code'] for row in records]
    native_changes = [dict(column=column,**metrics(
        [old[row['code']]['native'][pos] for row in records],
        [row['values']['native'][pos] for row in records],codes)) for pos,column in enumerate(columns)]
    pd.DataFrame(native_changes).to_csv(delivery/'native-reference-comparisons.csv',index=False)
    stable_f16 = []
    for pos,column in enumerate(columns):
        if column.startswith(('f16_priorityworse_','f16_priceprio_')):
            for variant in ('px','act'):
                equal = exact_equal([old[row['code']][variant][pos] for row in records],
                    [row['values'][variant][pos] for row in records])
                stable_f16.append(dict(column=column,variant=variant,compared=len(equal),changed=int((~equal).sum())))
    write(delivery/'f16-stable-components.json',dict(checks=stable_f16,passed=all(row['changed']==0 for row in stable_f16)))
    if not all(row['changed']==0 for row in stable_f16):
        raise ValueError('f16 unchanged component differs from saved r2 output')
    for name in ('source-comparisons.csv','szse-definition-identities.csv','mismatches.csv',
                 'f16-attribution.csv','native-immediate-contributions.csv','p03.json','summary.json','resources.json'):
        shutil.copyfile(market/name,delivery/name)
    comparisons = pd.read_csv(market/'source-comparisons.csv',dtype={'maximum_code':str}).set_index(['column','variant'])
    inventory = pd.read_csv(ROOT/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    registrations = pd.DataFrame(registration_rows(inventory)).set_index('column')
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.depth_match_registry import depth_match_contract, depth_match_registry_hash
    from algobench import formal_definition_versions as versions
    registry_path = ROOT/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'
    native_registry = load_count_proxy_registry(registry_path)
    with patch.object(versions,'version_manifest',lambda rows:rows):
        historical_registry = load_count_proxy_registry(registry_path)
    identities = pd.read_csv(market/'szse-definition-identities.csv')
    native_change_lookup = pd.DataFrame(native_changes).set_index('column')
    identities['actual_changed_stock_days'] = identities.column.map(native_change_lookup.bitwise_changed_stock_days)
    identities['historical_registry_hash'] = [depth_match_registry_hash(depth_match_contract(historical=True))
        if c.startswith('dm') else historical_registry.registry_hash for c in identities.column]
    identities['current_registry_hash'] = [depth_match_registry_hash()
        if c.startswith('dm') else native_registry.registry_hash for c in identities.column]
    identities['historical_registered_column_identity'] = identities.historical_registry_hash+':'+identities.column
    identities['current_registered_column_identity'] = identities.current_registry_hash+':'+identities.column
    identities.to_csv(delivery/'szse-definition-identities.csv',index=False)
    write(delivery/'registry.json',dict(native_historical=historical_registry.registry_hash,
        native_default=native_registry.registry_hash,dm_historical=depth_match_registry_hash(depth_match_contract(historical=True)),
        dm_default=depth_match_registry_hash(),changed_native_manifest_rows=[dict(r) for r in native_registry.manifest
            if r.get('definition_version')],disabled_dm_columns=['dm03_price_room_buy','dm03_price_room_sell',
                'dm04_price_cap_buy','dm04_price_cap_sell']))
    column_path = ROOT/'reports/2026-10/2026-10-21-sse-visible-v3-columns.csv'
    names = pd.read_csv(column_path,nrows=0).columns
    current = pd.read_csv(column_path,dtype={name:str for name in names if name.endswith('_code')})
    if set(current.column)!=set(registrations.index):
        raise ValueError('registered column set differs')
    for field in ('registration_identity','definition_sha256','definition_json'):
        current[field] = current.column.map(registrations[field])
    selected = [comparisons.loc[(r.source_column,r.version if r.version in ('px','act') else 'px')]
                for r in current.itertuples(index=False)]
    for field,target in (('p99','original_p99'),('maximum','original_maximum'),('maximum_code','original_maximum_code'),
        ('bitwise_changed_share','original_affected_share'),('rank_correlation','cross_section_rank_correlation'),
        ('missing_changes','original_missing_changes')):
        current[target] = [r[field] for r in selected]
    current['tested_stock_days'] = len(records)
    current['candidate_code_revision'] = receipt['identity']['code_revision']
    current['acceptance_report'] = '2026-10-21-open5m-queue-f16-dm-decisions-r2.md'
    current['original_class12_all_equal'] = True
    current['full_market_acceptance'] = True
    current['W5_status'] = 'native_v6_economic_domain_86_columns_bitwise_equal'
    current['native_definition'] = [r['affected_definition'] for r in selected]
    current['native_definition_changed_stock_days'] = current.source_column.map(native_change_lookup.bitwise_changed_stock_days)
    current['native_definition_changed_share'] = current.source_column.map(native_change_lookup.bitwise_changed_share)
    current['native_default_cross_sha_check'] = 'full_market_saved_r2_vectors_residual_queue_and_economic_dm'
    current['native_default_definition_commit'] = '442d132265af2e4d2cf642b6b5123f87f9b0ca35'
    current['current_hidden_field_validation'] = 'three_stocks_two_encodings_A_impacts_and_B_real_candidate_primitives'
    current['production_parameter_admission'] = 'new_p03_structural_contract_required_R19_definition_acceptance_only'
    current['bounded_error_annotation'] = np.where(current.category.isin((1,2)),
        '与深市新默认在全市场逐位一致；DM使用v6经济订单域','独立公开定义；差异按源列及候选证据披露')
    current.to_csv(delivery/'columns.csv',index=False)
    rules = pd.read_csv(ROOT/'reports/2026-10/2026-10-21-sse-visible-v3-substitution-rules.csv')
    rules['validation_state'] = np.where(rules.logical_factor.isin(('dm03','dm04')),
        'disabled_by_contract','queue_residual_f16_immediate_and_economic_dm_accepted')
    rules['tested_stock_days'] = len(records)
    rules['candidate_code_revision'] = receipt['identity']['code_revision']
    rules.to_csv(delivery/'substitution-rules.csv',index=False)
    tasks = []
    for row in records:
        for variant,data in row['timing'].items():
            tasks.append(dict(code=row['code'],variant=variant,task_start=data['engine_started'],
                task_finish=data['engine_finished'],task_cpu_seconds=data['cpu_seconds'],
                task_wall_seconds=data['wall_seconds'],engine_cpu_seconds=data['timing']['cpu_seconds'],
                engine_wall_seconds=data['timing']['wall_seconds']))
    pd.DataFrame(tasks).sort_values('task_start').to_csv(delivery/'engine-timing.csv',index=False)
    pd.DataFrame(receipt['prepared']).to_csv(delivery/'input-preparation.csv',index=False)
    samples = receipt['cpu_samples']
    end = samples[-1]['wall']
    first = max(samples[0]['wall'],end-300.)
    cpu_start = np.interp(first,[r['wall'] for r in samples],[r['cpu_seconds'] for r in samples])
    tail_cores = (samples[-1]['cpu_seconds']-cpu_start)/(end-first)
    attempts = []
    for path in sorted(root.glob('market*-guard-pointer.txt')):
        document = manifest_from_pointer(path)
        attempts.append(dict(pointer=path.name,exit_code=document.get('exit_code'),
            start_ts=document.get('start_ts'),end_ts=document.get('end_ts'),git_revision=document.get('git_revision'),
            termination_reason=document.get('termination_reason'),resource_usage=document.get('resource_usage'),scope=document.get('scope')))
    reconciliation = manifest_from_pointer(root/'reconcile-guard-pointer.txt')
    if reconciliation.get('exit_code')!=0:
        raise ValueError('successful saved-vector reconciliation is required')
    write(delivery/'performance.json',dict(
        script_wall_seconds=receipt['wall_seconds'],pool_wall_seconds=receipt['compute_seconds'],
        pool_cpu_seconds=samples[-1]['cpu_seconds']-samples[0]['cpu_seconds'],
        pool_average_cores=(samples[-1]['cpu_seconds']-samples[0]['cpu_seconds'])/(end-samples[0]['wall']),
        total_engine_cpu_seconds=sum(r['engine_cpu_seconds'] for r in tasks),
        total_task_cpu_seconds=sum(r['task_cpu_seconds'] for r in tasks),
        total_preparation_cpu_seconds=sum(r['cpu_seconds'] for r in receipt['prepared']),
        tail_window_seconds=end-first,tail_average_cores=tail_cores,tail_cpu_utilization=tail_cores/16,
        tail_samples=[r for r in samples if r['wall']>=first],
        first_16_engine_tasks=sorted(tasks,key=lambda r:r['task_start'])[:16],
        stock_000725=[r for r in tasks if r['code']=='000725'],
        computation_guard=manifest_from_pointer(root/'market-resume-guard-pointer.txt'),
        reconciliation_guard=reconciliation,attempts=attempts,
        measured_market_scope_cpu_seconds=sum(row['resource_usage']['cpu_usage_seconds'] for row in attempts
            if row['resource_usage'] and row['resource_usage'].get('cpu_usage_seconds') is not None),
        measured_market_scope_wall_seconds=sum(row['resource_usage']['wall_seconds'] for row in attempts
            if row['resource_usage'] and row['resource_usage'].get('wall_seconds') is not None),
        attempts_without_measured_scope=[row['pointer'] for row in attempts
            if not row['resource_usage'] or row['resource_usage'].get('cpu_usage_seconds') is None]))
    write(delivery/'execution.json',dict(identity=receipt['identity'],engine_runs=receipt['engine_runs'],
        execution_revisions={revision:sum(r.get('execution_revisions',{}).get(variant)==revision
            for r in records for variant in ('native','px','act')) for revision in
            sorted({revision for r in records for revision in r.get('execution_revisions',{}).values()})},
        source_receipt=str(market/'full.json.gz'),source_sha256=sha(market/'full.json.gz'),
        new_doris_queries=0,parameters_refitted=False,production_started=False,raw_rows_exported=0,
        original_replay_files_modified=False,event_prestate_files_modified=False))
    files = [dict(path=p.name,bytes=p.stat().st_size,sha256=sha(p)) for p in sorted(delivery.iterdir()) if p.is_file()]
    write(delivery/'manifest.json',dict(files=files,bytes=sum(r['bytes'] for r in files)))
    for row in files:
        if sha(delivery/row['path'])!=row['sha256']:
            raise ValueError('delivery readback failed')
    print(json.dumps(dict(files=len(files),bytes=sum(r['bytes'] for r in files),summary=summary),ensure_ascii=False))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--precleanup-hot',type=Path)
    parser.add_argument('--clock-index',action='store_true')
    args = parser.parse_args()
    if args.clock_index:
        clock_index(args.root)
    elif args.precleanup_hot:
        precleanup(args.root,args.precleanup_hot)
    else:
        export(args.root)
