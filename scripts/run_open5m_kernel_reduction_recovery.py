"""Reduce signed kernel dates without retaining replay work in the reduction process."""
from __future__ import annotations

import argparse
from collections import Counter
import gc
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

ROOT = Path(os.environ.get('SIRUI_REPO_ROOT', Path(__file__).resolve().parents[1])).resolve()
sys.path.insert(0, str(ROOT/'scripts'))
import _bootstrap  # noqa: E402,F401
import run_open5m_kernel_calibration_szse_history as kernel  # noqa: E402
from run_open5m_kernel_campaign import Campaign, validate_v7_date_exceptions  # noqa: E402
from algobench.formal_calibration_lineage import scientific_code_identity  # noqa: E402
from algobench.formal_structural_binding import validate_kernel_bundle  # noqa: E402

SOURCE_SCIENCE = '67468d675043760b1bb41da09c72fd6e43a5f4937f9f055959d1fcf35653805d'


def validate_completion(bundle, result, manifest, expected_science):
    dates = manifest['full_period_dates']
    from algobench.formal_calibration_scope import FULL_DATES_SHA256
    if (len(dates) != 601 or dates != sorted(set(dates)) or kernel.sequence_hash(dates) != FULL_DATES_SHA256
            or result.get('status') != 'complete' or result.get('expected_date_count') != 601
            or result.get('completed_date_count') != 601 or bundle.get('dates') != dates
            or result.get('stock_day_count') != sum(int(row['expected_stock_days'])
                for row in bundle['daily_replay_receipts'].values())):
        raise ValueError('full-period kernel date or stock-day coverage is incomplete')
    if (bundle['scientific_code']['content_sha256'] != expected_science
            or Counter(row['scientific_code_sha256'] for row in bundle['daily_replay_receipts'].values())
                != Counter({SOURCE_SCIENCE: 598, expected_science: 3})
            or Counter(row['resolved_replay_options']['version'] for row in bundle['daily_replay_receipts'].values())
                != Counter({'szse-matching-episodes-v6': 598, 'szse-matching-episodes-v7': 3})
            or bundle.get('cutoff_truncated_blocks') != 1 or bundle.get('cutoff_unpublished_quantity') != 3400
            or bundle.get('data_source_gap_stock_days') != 1):
        raise ValueError('full-period kernel replay identity or exception accounting differs')
    for day, row in bundle['daily_replay_receipts'].items():
        if ((row['scientific_code_sha256'] == expected_science)
                != (row['resolved_replay_options']['version'] == kernel.CUTOFF_REPLAY)
                or row['expected_stock_days'] != row['evidence_stock_days'] + len(row.get('no_evidence_codes', [])) + row.get('data_source_gap_stock_days', 0)
                or (day != '2025-09-02' and (row.get('cutoff_truncated_blocks', 0) or row.get('cutoff_unpublished_quantity', 0)))
                or (day != '2026-06-30' and row.get('data_source_gap_stock_days', 0))):
            raise ValueError('full-period kernel daily exception or identity association differs')
    for name in ('cutoff_truncated_blocks', 'cutoff_unpublished_quantity', 'data_source_gap_stock_days'):
        if bundle[name] != sum(row.get(name, 0) for row in bundle['daily_replay_receipts'].values()):
            raise ValueError('full-period kernel exception totals differ from daily receipts')
    validate_kernel_bundle(bundle)
    return dates


def procedure_identity(args):
    revision = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
    digest = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    if revision != args.revision or digest != args.procedure_sha256:
        raise ValueError('kernel runtime or administrative procedure identity differs')
    if scientific_code_identity()['content_sha256'] != args.scientific_code_sha256:
        raise ValueError('kernel scientific code identity differs')
    return dict(runtime_revision=revision, scientific_code_sha256=args.scientific_code_sha256,
        administrative_revision=args.procedure_revision, administrative_sha256=digest,
        numerical_entry='scripts/build_open5m_kernel_calibration_result.py')


def run(args, identity):
    admission = Campaign(SimpleNamespace(control_hot=args.hot_root, output_root=args.output_root, control_root=args.control_root,
        expected_revision=args.revision, config=args.config, reference_root=args.reference_root,
        performance_admission=args.performance_admission, replay_version=kernel.CUTOFF_REPLAY)).check_performance_admission(
            args.scientific_code_sha256)
    manifest = kernel.read_committed_json(args.output_root/'RESEARCH_MANIFEST.json')
    config = kernel.load_full_period_calibration_config(args.config)
    from algobench.formal_calibration_source_gaps import load_source_gap_registry
    from algobench.formal_calibration_compatibility import load_compatibility_declaration
    registry_ref = manifest['source_gap_registry']
    registry = load_source_gap_registry(registry_ref['path'], registry_ref['sha256'])
    reference = manifest['compatibility_declaration']
    declaration = load_compatibility_declaration(reference['path'], reference['sha256'])
    source_receipt = kernel.read_committed_json(args.date_source/'completed_dates/date=2026-06-30.json')
    validate_v7_date_exceptions('2026-06-30', source_receipt['calibration_lineage'])
    universe = kernel.read_committed_parquet(args.output_root/'SOURCE_UNIVERSE.parquet')
    codes = sorted(universe.loc[universe['date'].astype(str).eq('2026-06-30'), 'code'].astype(str))
    expected = kernel.sequence_hash(['2026-06-30|'+code for code in codes])
    receipt = kernel.import_compatible_completed_date(source_root=args.date_source,
        output_root=args.output_root, day='2026-06-30', config_hash=config.config_hash,
        revision=args.revision, source_universe_sha256=expected, candidate_retention_policy='none',
        archive_required=False, compatible_revisions=(args.revision,), calibration_provenance=config.provenance,
        replay_options=kernel.ReplayOptions(kernel.CUTOFF_REPLAY, True), source_gap_registry=registry,
        compatibility_declaration=declaration)
    if receipt is None or receipt['stock_day_count'] != len(codes):
        raise ValueError('isolated date did not import into its expected full-period population')
    recovery = dict(**identity, date='2026-06-30', date_source=str(args.date_source),
        performance_admission=admission,
        source_receipt_sha256=kernel.sha256_file(args.date_source/'completed_dates/date=2026-06-30.json'),
        target_receipt_sha256=kernel.sha256_file(args.output_root/'completed_dates/date=2026-06-30.json'),
        execution_contract='signed daily replay and pure full-period reduction in separate processes')
    manifest['resource_recovery'] = recovery
    kernel.atomic_write_json(args.output_root/'RESEARCH_MANIFEST.json', manifest)
    kernel.atomic_write_json(args.control_root/'imported-date.json', recovery)
    del universe, source_receipt, receipt, codes
    gc.collect()
    subprocess.run([sys.executable, str(ROOT/'scripts/build_open5m_kernel_calibration_result.py'),
        '--output-root', str(args.output_root), '--config', str(args.config), '--revision', args.revision], check=True)
    bundle_path = args.output_root/'FROZEN_KERNEL_SCALE_BUNDLE.json'
    bundle = kernel.read_committed_json(bundle_path)
    result = kernel.read_committed_json(args.output_root/'OPEN5M_KERNEL_CALIBRATION_RESULT.json')
    dates = validate_completion(bundle, result, manifest, args.scientific_code_sha256)
    for day in ('2025-09-02', '2026-06-30'):
        receipt = kernel.read_committed_json(args.output_root/('completed_dates/date='+day+'.json'))
        validate_v7_date_exceptions(day, receipt['calibration_lineage'])
    progress = kernel.terminal_progress_payload(dict(
        schema_version='open5m-kernel-calibration-progress-v1', revision=args.revision,
        scientific_code_sha256=args.scientific_code_sha256, selected_date_count=601,
        completed_date_count=601, completed_dates=dates, stock_day_count=result['stock_day_count'],
        candidate_edge_count=result['candidate_edge_count'], phase='full_period_reduction_complete',
        cutoff_truncated_blocks=bundle['cutoff_truncated_blocks'],
        cutoff_unpublished_quantity=bundle['cutoff_unpublished_quantity'],
        data_source_gap_stock_days=bundle['data_source_gap_stock_days'],
        source_gap_registry_sha256=bundle['source_gap_registry_sha256'],
        compatibility_declaration_sha256=bundle['compatibility_declaration_sha256'],
        scientific_code_sha256s=bundle['scientific_code_sha256s']),
        exit_code=0, status='six-kernel-stage-complete')
    kernel.atomic_write_json(args.output_root/'progress.json', progress)
    selected = dict(schema_version='open5m-kernel-calibration-selected-run-v1', status='complete',
        revision=args.revision, config_hash=result['config_hash'], selected_dates=dates,
        candidate_retention_policy='none', candidate_archive_dates=[], stock_day_count=result['stock_day_count'],
        progress_sha256=kernel.sha256_file(args.output_root/'progress.json'), resource_recovery=recovery)
    kernel.atomic_write_json(args.output_root/'SELECTED_RUN_COMPLETE.json', selected)
    kernel.atomic_write_json(args.control_root/'business-complete.json', dict(**progress,
        bundle_file_sha256=kernel.sha256_file(bundle_path),
        result_sha256=kernel.sha256_file(args.output_root/'OPEN5M_KERNEL_CALIBRATION_RESULT.json'),
        selected_run_complete_sha256=kernel.sha256_file(args.output_root/'SELECTED_RUN_COMPLETE.json'),
        procedure=identity))
    print(json.dumps(dict(status='six-kernel-stage-complete', stock_day_count=result['stock_day_count'],
        scales=validate_kernel_bundle(bundle)), sort_keys=True), flush=True)


def finalize(args, identity):
    guard_path = Path(args.guard_pointer.read_text().strip())
    guard = kernel.read_committed_json(guard_path)
    if (guard.get('exit_code') != 0 or guard.get('guard_error') is not None
            or guard.get('git_revision') != args.revision
            or guard.get('cpu_quota') != '1600%' or guard.get('memory_max') != '100G'
            or guard.get('resource_usage', {}).get('swap_peak_bytes') != 0
            or any(guard.get('scope', {}).get('events_delta', {}).get(name, -1) != 0
                for name in ('oom', 'oom_kill', 'max'))):
        raise ValueError('kernel reduction guard did not complete within the authorized resources')
    command = guard.get('argv', [])
    for name, value in (('--mode', 'run'), ('--output-root', str(args.output_root)),
                        ('--control-root', str(args.control_root)), ('--procedure-sha256', args.procedure_sha256)):
        if command.count(name) != 1 or command[command.index(name)+1] != value:
            raise ValueError('kernel reduction guard command identity differs')
    complete = kernel.read_committed_json(args.control_root/'business-complete.json')
    if complete.get('procedure') != identity:
        raise ValueError('kernel business completion procedure identity differs')
    for name, field in (('FROZEN_KERNEL_SCALE_BUNDLE.json', 'bundle_file_sha256'),
                        ('OPEN5M_KERNEL_CALIBRATION_RESULT.json', 'result_sha256'),
                        ('SELECTED_RUN_COMPLETE.json', 'selected_run_complete_sha256')):
        if kernel.sha256_file(args.output_root/name) != complete[field]:
            raise ValueError('completed kernel artifact SHA-256 differs')
    complete.update(guard_exit_code=0, guard_manifest_path=str(guard_path),
        guard_manifest_sha256=kernel.sha256_file(guard_path), guard_resource_usage=guard['resource_usage'],
        procedure=identity)
    kernel._atomic_copy_verified(guard_path, args.control_root/'guard_manifest.json', kernel.sha256_file(guard_path))
    kernel.atomic_write_json(args.control_root/'terminal-receipt.json', complete)
    print(json.dumps(dict(status=complete['status'], terminal=True,
        completed_date_count=complete['completed_date_count'], guard_exit_code=0)), flush=True)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('run', 'finalize'), required=True)
    for name in ('config', 'output-root', 'control-root', 'date-source', 'hot-root', 'reference-root', 'performance-admission'):
        parser.add_argument('--'+name, type=Path, required=True)
    for name in ('revision', 'scientific-code-sha256', 'procedure-revision', 'procedure-sha256'):
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--guard-pointer', type=Path)
    return parser.parse_args()


if __name__ == '__main__':
    arguments = parse_args()
    identity = procedure_identity(arguments)
    run(arguments, identity) if arguments.mode == 'run' else finalize(arguments, identity)
