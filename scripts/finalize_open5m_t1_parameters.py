#!/usr/bin/env python3
"""Publish the eight-group T1 composite after successful full-period collection."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

import build_open5m_runtime_parameters as runtime_command
from build_open5m_selected_date_calibration_result import canonical_bytes, resolve_guard_report
from algobench.formal_calibration_scope import FULL_DATES_SHA256
from algobench.formal_runtime_corrected344 import (
    _verify_sources, read_verified_parameter_source, validate_runtime_parameters_corrected344,
)
from algobench.formal_structural_binding import structural_content_hash
from algobench.formal_t1_structural_binding import compose_t1_structural, CORE_REUSED, F40_REUSED

KERNEL_SHA = '3a34afb0fc9303580e6b1a915539552093c316925e202f90b533b0ebe508dbac'
CORE_SHA = '86af476daffd7609c89c98b6a8285b2bf012c3bff1b041dfc98ff02867f63a19'
F40_SHA = '82a5cf2d7171da74bd19d9df3a53879e6bb7c7697304399b707a92195518b4e6'
OLD_RUNTIME_SHA = '7e086abb8abf3f33a1e97228c8cc9e6ba115e9a9c5a0de2fcfa6ab604d59dd25'


def verify_collection(bundle, bundle_sha, complete, guard, revision):
    acceptance = complete.get('acceptance', {})
    positive = ('selected_date_file_hash_matches', 'selected_dates_exact_and_unique',
                'no_out_of_scope_dates', 'all_day_packs_verified',
                'daily_universe_hashes_kept_separate', 'exact_active_parameter_groups',
                'all_required_supports_nonempty', 'right_continuous_exact_merge')
    negative = ('labels_or_returns_read', 'future_information_read', 'synthetic_data_used',
                'scorer_cdf_dependence_noisy_or_generated')
    checks = acceptance.get('checks', {})
    if (complete.get('status') != 'complete' or complete.get('revision') != revision
            or complete.get('date_count') != 601 or complete.get('bundle_sha256') != bundle_sha
            or bundle.get('selected_dates_sha256') != FULL_DATES_SHA256
            or bundle.get('selected_date_count') != 601
            or bundle.get('calibration_status') != 'complete'
            or acceptance.get('passed') is not True or acceptance.get('dates_completed') != 601
            or acceptance.get('manifest_sha256') != bundle.get('daily_manifest_sha256')
            or acceptance.get('bundle_logical_sha256') != hashlib.sha256(canonical_bytes(bundle)).hexdigest()
            or any(checks.get(k) is not True for k in positive)
            or any(checks.get(k) is not False for k in negative)):
        raise ValueError('T1 collection completion or reduction acceptance differs')
    if (guard.get('exit_code') != 0 or guard.get('sentinel_exit_code') != 0
            or guard.get('git_revision') != revision or guard.get('lock_name') != 'heavy_task'
            or guard.get('memory_max') != '100G' or guard.get('cpu_quota') != '1600%'
            or guard.get('memory_swap_max') != '0' or guard.get('guard_error') is not None
            or guard.get('termination_reason') is not None or guard.get('killed_by_guard') is not False
            or guard.get('watchdog', {}).get('triggered') is not False):
        raise ValueError('T1 collection guard did not exit successfully')
    for section in ('scope', 'parent_slice'):
        if any(guard.get(section, {}).get('events_delta', {}).get(k, 0)
               for k in ('oom', 'oom_kill', 'oom_group_kill')):
            raise ValueError('T1 collection guard observed OOM')


def publish_exact(path, document, staging):
    existing = runtime_command.read_document(path, optional=True)
    if existing is not None:
        if canonical_bytes(existing[0]) != canonical_bytes(document):
            raise FileExistsError(f'Different delivery already exists: {path}')
        return
    runtime_command.publish_document(path, document, staging)
    actual, _ = runtime_command.read_document(path)
    if canonical_bytes(actual) != canonical_bytes(document):
        raise ValueError(f'Delivery readback differs: {path}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('collection-root', 'collection-guard', 'core-bundle', 'f40-bundle',
                 'kernel-bundle', 'old-runtime', 'output-root'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--collection-revision', required=True)
    args = parser.parse_args(argv)
    t1_path = args.collection_root / 'FROZEN_STRUCTURAL_CORE_BUNDLE.json'
    t1, t1_sha = runtime_command.read_document(t1_path)
    complete, complete_sha = runtime_command.read_document(args.collection_root / 'STRUCTURAL_COLLECTION_COMPLETE.json')
    guard_path, guard = resolve_guard_report(args.collection_guard)
    verify_collection(t1, t1_sha, complete, guard, args.collection_revision)
    refs = {name: dict(path=str(path), sha256=sha) for name, path, sha in (
        ('core', args.core_bundle, CORE_SHA), ('f40', args.f40_bundle, F40_SHA), ('t1', t1_path, t1_sha))}
    old_ref = dict(path=str(args.old_runtime), sha256=OLD_RUNTIME_SHA)
    old = read_verified_parameter_source(old_ref)
    read_verified_parameter_source(dict(path=str(args.kernel_bundle), sha256=KERNEL_SHA))
    composite = compose_t1_structural(refs)
    old_groups = old['structural_calibration']['parameter_groups']
    for name in (*CORE_REUSED, *F40_REUSED):
        if structural_content_hash(composite['parameter_groups'][name]) != structural_content_hash(old_groups[name]):
            raise ValueError(f'Retained parameter group differs: {name}')
    output = args.output_root / 'runtime_parameters.json'
    with tempfile.TemporaryDirectory(prefix='sirui-t1-delivery-', dir=os.environ.get('SIRUI_F40_TEMP_ROOT')) as local:
        staging = Path(local)
        publish_exact(args.output_root / 'calibration_bundle.json', composite, staging)
        if runtime_command.read_document(output, optional=True) is None:
            runtime_command.main(['--kernel-bundle', str(args.kernel_bundle),
                                  '--structural-root', str(args.output_root), '--output', str(output)])
        runtime, runtime_sha = runtime_command.read_document(output)
        _verify_sources(runtime)
        validate_runtime_parameters_corrected344(runtime)
        conformance, conformance_sha = runtime_command.read_document(args.output_root / 'parameter_conformance.json')
        if (conformance.get('passed') is not True
                or conformance.get('runtime_content_sha256') != runtime['bundle_content_sha256']):
            raise ValueError('Runtime conformance differs')
        read_verified_parameter_source(old_ref)
        result = dict(schema_version='open5m-t1-parameter-delivery-v1', passed=True,
            collection_completion_sha256=complete_sha, collection_bundle_sha256=t1_sha,
            collection_guard=str(guard_path), collection_guard_sha256=hashlib.sha256(guard_path.read_bytes()).hexdigest(),
            component_sources=refs, old_runtime=old_ref, old_runtime_preserved=True,
            six_retained_groups_equal=True, kernel_sha256=KERNEL_SHA,
            runtime_file_sha256=runtime_sha, runtime_content_sha256=runtime['bundle_content_sha256'],
            structural_file_sha256=runtime['source_files']['structural']['sha256'],
            conformance_sha256=conformance_sha, special_lane_similarity_contract=runtime['special_lane_similarity_contract'],
            feature_scope_identity=runtime['feature_scope_identity'],
            values={name: dict(old=old_groups[name]['values'], new=composite['parameter_groups'][name]['values'])
                    for name in ('f31_bottleneck_threshold', 'lambda42')})
        publish_exact(args.output_root / 'T1_PARAMETER_DELIVERY.json', result, staging)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
