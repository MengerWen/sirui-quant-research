#!/usr/bin/env python3
"""从已冻结的六组结构参数接续601日F40定参并发布八组运行参数。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import calibrate_open5m_f40_stages as stages
from benchmark_open5m_calibration_v7 import scope_path
from benchmark_open5m_f40_daily import verify_day_output, persistent_output_bytes, STAGES
from build_open5m_selected_date_calibration_result import _group_result
from algobench.artifact_io import ObjectPublication
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_calibration_scope import CORRECTED344_GROUPS, FULL_DATES_SHA256
from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS
from algobench.formal_runtime_corrected344 import (
    corrected344_structural_binding, validate_full_dates, validate_replay_receipts,
)
from run_guarded import _read_cgroup_resource_snapshot, _resource_usage_delta
from run_open5m_real_data_calibration import load_calibration_kernels

CORE_GROUPS = tuple(n for n in CORRECTED344_GROUPS if n not in ('f40_matching_gates', 'lambda40'))


def complete_bundle(core, staged, *, revision, core_path, core_sha256, staged_path, science):
    """保留已签收核心参数及其回放来源，绑定独立F40执行身份。"""
    dates = core['dates']
    validate_full_dates(dates)
    payload = {k: v for k, v in staged.items() if k != 'content_sha256'}
    if (staged.get('content_sha256') != hashlib.sha256(stages._canonical(payload)).hexdigest()
            or staged.get('business_revision') != revision or staged.get('dates') != dates
            or staged.get('selected_dates_sha256') != FULL_DATES_SHA256
            or [row['stage'] for row in staged.get('stages', [])] != list(STAGES)
            or len(staged.get('rounds', [])) != 1
            or staged['rounds'][0].get('round') != 1
            or staged['rounds'][0].get('theta40_L_output') != staged.get('theta40_L')):
        raise ValueError('F40 full-period stage identity or matching round differs')
    for row in staged['stages']:
        if set(row['daily_receipt_hashes']) != set(dates):
            raise ValueError('F40 daily stage coverage differs')
    if (core.get('schema_version') != 'open5m-structural-calibration-corrected-344-core-bundle-v1'
            or set(core['parameter_groups']) != set(CORE_GROUPS)
            or core.get('calibration_status') != 'complete'):
        raise ValueError('six-group frozen core is incomplete')
    result = deepcopy(core)
    p = staged['parameters']
    groups = result['parameter_groups']
    groups['f40_matching_gates'] = _group_result('f40_matching_gates',
        'positive_weighted_p99_p999_single_match_path_v2',
        dict(episode_wall_seconds=p['f40_episode_wall_seconds'], episode_event_gate=p['f40_episode_event_gap'],
             search_wall_seconds=p['f40_search_wall_seconds'], search_event_gate=p['f40_search_event_gap'],
             price_upper_ticks=p['f40_price_upper_ticks'], theta40_L=staged['theta40_L'], merge_rounds=1),
        dict(stages=staged['stages'], rounds=staged['rounds']))
    groups['f40_matching_gates']['stage_evidence'] = str(staged_path)
    groups['lambda40'] = _group_result('lambda40', 'candidate_episode_positive_weighted_p05_v1',
        dict(lambda40=p['lambda40']), dict(stages=[r for r in staged['stages'] if r['stage'] == 'cost']))
    result.update(schema_version='open5m-structural-calibration-corrected-344-bundle-v1',
        business_revision=revision, numerical_kernel_revision=revision,
        parameter_groups={n: groups[n] for n in CORRECTED344_GROUPS},
        active_parameter_groups=list(CORRECTED344_GROUPS),
        parameter_contracts={n: PARAMETER_CONTRACTS[n] for n in CORRECTED344_GROUPS},
        f40_staged_content_sha256=staged['content_sha256'], factor_bank_parameter_conformance=True,
        parameter_validation_scope='structural_support_and_stage_contracts',
        frozen_core_source=dict(path=str(core_path), sha256=core_sha256,
            business_revision=core['business_revision'], parameter_groups=list(CORE_GROUPS)),
        f40_execution_scientific_code=science)
    result['group_sources'] = {n: dict(source='corrected_replay_full_period_estimate',
        dates=list(dates), dates_sha256=FULL_DATES_SHA256) for n in CORRECTED344_GROUPS}
    return result


def owned_entries(root):
    publication = ObjectPublication.for_path(root / '__inventory__.json')
    if publication is None or not publication.native_control_reads:
        return {str(p): p.stat().st_size for p in root.rglob('*') if p.is_file()}
    reader = publication._native_reader()
    prefix = reader.key(root / '__inventory__.json').rsplit('/', 1)[0] + '/'
    result, seen, token = {}, set(), None
    while True:
        page = reader.objects.page(prefix, token=token, limit=1000)
        for row in page['rows']:
            if not row['key'].startswith(prefix):
                raise ValueError('F40 inventory escaped its owned prefix')
            result[row['key']] = row['bytes']
        if page['complete']:
            return result
        token = page['next_token']
        if not token or token in seen:
            raise ValueError('F40 inventory did not advance')
        seen.add(token)


def run(args):
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('F40 checkout revision differs')
    source, root = args.source_root.resolve(strict=True), args.output_root.resolve()
    if root == source or root in source.parents or source in root.parents:
        raise ValueError('F40 output must be outside the immutable structural source')
    core_path = source / 'FROZEN_STRUCTURAL_CORE_BUNDLE.json'
    if stages.file_sha256(core_path) != args.core_sha256:
        raise ValueError('frozen core SHA-256 differs')
    core = json.loads(core_path.read_text())
    validate_replay_receipts(core)
    dates = core['dates']
    complete = json.loads((source / 'STRUCTURAL_COLLECTION_COMPLETE.json').read_text())
    manifest_path = source / 'daily_supports/manifest.json'
    manifest_sha = stages.file_sha256(manifest_path)
    if (complete.get('status') != 'complete' or complete.get('bundle_sha256') != args.core_sha256
            or complete.get('acceptance', {}).get('passed') is not True
            or manifest_sha != complete['acceptance']['manifest_sha256']
            or manifest_sha != core['daily_manifest_sha256']):
        raise ValueError('601-day structural collection binding differs')
    manifest = json.loads(manifest_path.read_text())
    rows = {r['date']: r for r in manifest['files']}
    if set(rows) != set(dates) or len(manifest['files']) != 601:
        raise ValueError('signed structural date coverage differs')
    def control(day):
        path = source / 'daily_supports' / ('date=' + day) / 'receipt.json'
        if stages.file_sha256(path) != rows[day]['receipt_sha256']:
            raise ValueError('signed structural day receipt differs: ' + day)
        return str(path), rows[day]['receipt_sha256']
    with ThreadPoolExecutor(max_workers=16) as readers:
        immutable = dict(readers.map(control, dates))
    immutable.update({str(p): stages.file_sha256(p) for p in (
        core_path, manifest_path, source/'STRUCTURAL_COLLECTION_COMPLETE.json', source/'PAUSED_BEFORE_F40.json')})
    parameters, kernel = load_calibration_kernels(args.kernel_bundle)
    if kernel['sha256'] != core['kernel_source']['sha256']:
        raise ValueError('frozen six-kernel source differs')
    root.mkdir(parents=True, exist_ok=True)
    science = scientific_code_identity()
    stages._publish_stage_record(root/'identity.json', dict(business_revision=revision,
        source_root=str(source), frozen_core_sha256=args.core_sha256, selected_dates_sha256=FULL_DATES_SHA256,
        python=sys.executable, workers=16, component_workers=1, day_concurrency=1,
        max_output_bytes=args.max_output_bytes, source_scientific_code_sha256=core['scientific_code']['content_sha256'],
        f40_execution_scientific_code_sha256=science['content_sha256'],
        immutable_sha256s=immutable, scope='full_period_f40_and_parameter_publication'))
    scope, original = scope_path(), stages._day_stage
    sizes = owned_entries(root)
    started, before = time.perf_counter(), _read_cgroup_resource_snapshot(scope)
    def observed(**kwargs):
        stage, day = kwargs['stage'], kwargs['day']
        tick = _read_cgroup_resource_snapshot(scope)
        supports, receipt = original(**kwargs)
        slowest = verify_day_output(root, stage, day, supports, receipt)
        usage = _resource_usage_delta(tick, _read_cgroup_resource_snapshot(scope))
        sizes.update(owned_entries(root/'f40_stages'/stage/('date='+day)))
        if stage == 'anchor':
            sizes.update(owned_entries(root/'f40_episode_cache'/('date='+day)))
        total = sum(sizes.values()) + 256*1024**2
        row = dict(stage=stage, date=day, **usage, completed_stocks=receipt['completed_stocks'],
            stocks_per_second=receipt['completed_stocks']/max(usage['wall_seconds'], 1e-9),
            counts=receipt['counts'], eligible=receipt['eligible'], slowest_stocks=slowest,
            output_bytes_with_control_reserve=total, persistent_reread_passed=True)
        stages._publish_stage_record(root/'daily_measurements'/stage/(day+'.json'), row)
        print(json.dumps({k: row[k] for k in ('stage','date','wall_seconds','average_effective_cores',
            'memory_current_end_bytes','output_bytes_with_control_reserve')}, sort_keys=True), flush=True)
        if total > args.max_output_bytes:
            raise ValueError('F40 full-period output budget exceeded')
        return supports, receipt
    with patch.object(stages, '_day_stage', observed):
        staged = stages.calibrate_f40_stages(output_root=root, source_root=source,
            source_revision=core['business_revision'], dates=dates, revision=revision,
            dates_sha256=FULL_DATES_SHA256, workers=16, day_concurrency=1, component_workers=1,
            progress_path=args.progress_path, initial_parameters=parameters)
    for path, expected in immutable.items():
        if stages.file_sha256(Path(path)) != expected:
            raise ValueError('immutable structural source changed: '+path)
    bundle = complete_bundle(core, staged, revision=revision, core_path=core_path,
        core_sha256=args.core_sha256, staged_path=root/'f40_stages.json', science=science)
    corrected344_structural_binding(bundle)
    if any(bundle['parameter_groups'][n] != core['parameter_groups'][n] for n in CORE_GROUPS):
        raise ValueError('frozen core parameter group changed')
    stages._publish_stage_record(root/'calibration_bundle.json', bundle)
    from build_open5m_runtime_parameters import main as publish_runtime
    runtime = root/'runtime_parameters.json'
    if not runtime.exists():
        publish_runtime(['--kernel-bundle', str(args.kernel_bundle), '--structural-root', str(root), '--output', str(runtime)])
    from algobench.formal_runtime_v2 import validate_runtime_document
    validate_runtime_document(json.loads(runtime.read_text()))
    usage = _resource_usage_delta(before, _read_cgroup_resource_snapshot(scope))
    total = persistent_output_bytes(root)
    if total > args.max_output_bytes:
        raise ValueError('final F40 output budget exceeded')
    acceptance = dict(passed=True, dates_completed=601, manifest_sha256=manifest_sha,
        frozen_core_groups_preserved_exactly=True, immutable_sources_unchanged=True,
        all_daily_stages_persistent_reread=True, exact_active_parameter_groups=True,
        bundle_logical_sha256=hashlib.sha256(stages._canonical(bundle)).hexdigest())
    stages._publish_stage_record(root/'business_correctness.json', acceptance)
    stages._publish_stage_record(root/'determinism_check.json', dict(passed=True,
        frozen_core_groups_preserved_exactly=True, matching_rounds=1,
        verification_scope='existing exact kernels and complete persistent daily readback'))
    stages._publish_stage_record(root/'run_summary.json', dict(status='complete', business_exit_code=0,
        business_revision=revision, calibration_scope='full_period_601_dates', completed_date_count=601,
        selected_dates_sha256=FULL_DATES_SHA256, immutable_source_root=str(source),
        stock_days=complete['acceptance']['stock_days'], evidence_stock_days=complete['acceptance']['evidence_stock_days'],
        no_evidence_stock_days=complete['acceptance']['no_evidence_stock_days'],
        data_source_gap_stock_days=core.get('data_source_gap_stock_days', 0),
        cutoff_truncated_blocks=core.get('cutoff_truncated_blocks', 0),
        cutoff_unpublished_quantity=core.get('cutoff_unpublished_quantity', 0),
        business_command_wall_seconds=time.perf_counter()-started, resources=usage,
        persistent_output_bytes=total, frozen_core_parameter_groups=list(CORE_GROUPS)))
    print(json.dumps(dict(status='complete', date_count=601, runtime=str(runtime), output_bytes=total)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--core-sha256', required=True)
    parser.add_argument('--kernel-bundle', type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--output-root', type=Path, required=True)
    parser.add_argument('--progress-path', type=Path, required=True)
    parser.add_argument('--max-output-bytes', type=int, default=140*1024**3)
    args = parser.parse_args()
    if args.max_output_bytes <= 256*1024**2:
        parser.error('output budget must exceed the control reserve')
    run(args)


if __name__ == '__main__':
    main()
