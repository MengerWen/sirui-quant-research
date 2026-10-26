"""Verify and publish the next completed local T1 date after interrupted signing."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time

import _bootstrap  # noqa: F401
from _open5m_t1_storage import T1StorageBudget, local_bytes
from algobench.artifact_io import publish_file, ObjectPublication
from algobench.durable_control import durable_json
from algobench.formal_calibration_compatibility import load_compatibility_declaration, structural_compatibility
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_calibration_scope import FULL_DATES_SHA256
from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY
from benchmark_open5m_calibration_v7 import pinned_revision
import run_open5m_selected_date_calibration as selected
import run_open5m_real_data_calibration as daily

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / '因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml'


def source_identity(receipt, target, declaration, source_revision, target_science):
    source = dict(target, business_revision=source_revision,
                  calculation_contract_hash=receipt['calculation_contract_hash'])
    if any(receipt.get(key) != value for key, value in source.items()):
        raise ValueError('staged T1 source identity differs')
    structural_compatibility(declaration, receipt,
        target_scientific_code_sha256=target_science,
        target_calculation_contract_hash=target['calculation_contract_hash'],
        feature_scope_identity=receipt['calibration_lineage']['feature_scope_identity'],
        target_replay_options=ReplayOptions(CUTOFF_REPLAY, True).metadata())
    return source


def next_staged_date(manifest, dates, day):
    rows = manifest['files']
    if (manifest.get('selected_dates_sha256') != FULL_DATES_SHA256 or not rows
            or [row['date'] for row in rows] != list(dates[:len(rows)])
            or len(rows) >= len(dates) or day != dates[len(rows)]):
        raise ValueError('staged T1 date is not the next canonical date')
    return {row['date']: row for row in rows}


def run(args):
    pinned_revision(args.expected_revision)
    if args.result.exists():
        raise FileExistsError('T1 recovery result already exists')
    budget = T1StorageBudget(output_root=args.output_root, scratch_root=args.scratch_root,
                            progress_path=args.result.parent / 'progress.json')
    budget.collection_day_concurrency = 2
    local_bytes(args.scratch_root)
    declaration = load_compatibility_declaration(args.compatibility_declaration,
                                               args.expected_compatibility_sha256)
    dates = selected.read_selected_dates(ROOT / '因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt',
        expected_sha256=FULL_DATES_SHA256, expected_count=601)
    manifest_path = args.output_root / 'daily_supports/manifest.json'
    before_sha = daily._sha256_file(manifest_path)
    rows = next_staged_date(daily.read_artifact_json(manifest_path), dates, args.date)
    cfg, _ = selected._load_context(CONFIG, dates)
    def identity(day):
        value, metadata = selected._expected_day_identity(cfg=cfg, config_path=CONFIG, day=day,
                                                        revision=args.expected_revision)
        daily.bind_calibration_dependencies(value, args.kernel_bundle, None)
        return value, metadata
    last = dates[len(rows)-1]
    prior = selected._validate_completed_day(output_root=args.output_root, day=last,
        expected_identity=identity(last)[0], selected_dates_sha256=FULL_DATES_SHA256,
        compatibility_declaration=declaration)
    if prior is None or any(prior[key] != rows[last][key] for key in ('sha256', 'receipt_sha256', 'input_receipt_sha256')):
        raise ValueError('last published T1 date differs from the manifest')
    child = args.scratch_root / '.day_runs' / ('date=' + args.date)
    scratch_day = args.scratch_root / ('date=' + args.date)
    receipt_path = child / 'daily_supports' / ('date=' + args.date) / 'receipt.json'
    receipt = daily.read_artifact_json(receipt_path)
    target, metadata = identity(args.date)
    source = source_identity(receipt, target, declaration, args.source_revision,
                             scientific_code_identity()['content_sha256'])
    summary = daily.read_artifact_json(child / 'run_summary.json')
    if (summary.get('business_revision') != args.source_revision
            or summary.get('calibration_lineage') != receipt['calibration_lineage']):
        raise ValueError('staged T1 summary and source receipt differ')
    logs = list(child.glob('date=' + args.date + '-attempt=*.log'))
    if len(logs) != 1:
        raise ValueError('staged T1 execution log is ambiguous')
    before = dict(manifest_sha256=before_sha, staged_receipt_sha256=daily._sha256_file(receipt_path),
                  source_revision=args.source_revision, target_revision=args.expected_revision)
    prior_timing = daily.read_artifact_json(args.output_root / 'daily_evidence' / ('date=' + last) / 'collection_timing.json')
    prior_capacity = budget.checkpoint(rows, day=last,
        day_seconds=prior_timing['collection_and_publication_wall_seconds'])
    if daily._sha256_file(manifest_path) != before_sha:
        raise ValueError('T1 manifest changed during recovery')
    started = time.perf_counter()
    log_target = args.output_root / 'daily_logs' / logs[0].name
    publish_file(logs[0], log_target, object_publication=ObjectPublication.for_path(log_target))
    rows[args.date] = selected._publish_child_day(output_root=args.output_root,
        scratch_root=args.scratch_root, child_root=child, scratch_day=scratch_day, day=args.date,
        expected_identity=source, expected_metadata=metadata,
        selected_dates_sha256=FULL_DATES_SHA256, compress_progress=True)
    verified = selected._validate_completed_day(output_root=args.output_root, day=args.date,
        expected_identity=target, selected_dates_sha256=FULL_DATES_SHA256,
        compatibility_declaration=declaration)
    if verified is None:
        raise ValueError('recovered T1 date failed target compatibility verification')
    rows[args.date] = verified
    selected._write_manifest(output_root=args.output_root, dates=dates,
        selected_dates_sha256=FULL_DATES_SHA256, rows_by_date=rows)
    publication_seconds = time.perf_counter()-started
    child_seconds = float(summary['business_command_wall_seconds'])
    timing = dict(date=args.date, child_command_wall_seconds=child_seconds,
        collection_and_publication_wall_seconds=child_seconds+publication_seconds,
        recovery_publication_wall_seconds=publication_seconds, collection_day_concurrency=2,
        boundary='completed child business time plus recovery publication; interruption and queue wait excluded',
        recovered_from_staged_day=True)
    daily.atomic_write_json(args.output_root / 'daily_evidence' / ('date=' + args.date) / 'collection_timing.json', timing)
    capacity = budget.checkpoint(rows, day=args.date,
        day_seconds=timing['collection_and_publication_wall_seconds'])
    result = dict(status='passed', time=datetime.now(timezone.utc).isoformat(), date=args.date,
        before=before, completed_dates=len(rows), prior_capacity=prior_capacity, capacity=capacity,
        manifest_sha256=daily._sha256_file(manifest_path), recovered_row=verified, timing=timing,
        local_child_removed=not child.exists(), local_scratch_removed=not scratch_day.exists())
    durable_json(args.result, result)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('output-root', 'scratch-root', 'kernel-bundle', 'compatibility-declaration', 'result'):
        parser.add_argument('--' + name, type=Path, required=True)
    for name in ('date', 'expected-revision', 'source-revision', 'expected-compatibility-sha256'):
        parser.add_argument('--' + name, required=True)
    raise SystemExit(run(parser.parse_args()))
