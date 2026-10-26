import hashlib
import json
from pathlib import Path

import pytest

import finalize_open5m_t1_parameters as command
from test_formal_t1_runtime import components, corrected_runtime, save


@pytest.fixture
def delivery(components, tmp_path, monkeypatch):
    old, _, refs, sources = components
    collection = tmp_path / 'collection'
    collection.mkdir()
    t1_ref = save(collection / 'FROZEN_STRUCTURAL_CORE_BUNDLE.json', sources['t1'])
    checks = dict.fromkeys(('selected_date_file_hash_matches', 'selected_dates_exact_and_unique',
        'no_out_of_scope_dates', 'all_day_packs_verified', 'daily_universe_hashes_kept_separate',
        'exact_active_parameter_groups', 'all_required_supports_nonempty', 'right_continuous_exact_merge'), True)
    checks.update(dict.fromkeys(('labels_or_returns_read', 'future_information_read',
        'synthetic_data_used', 'scorer_cdf_dependence_noisy_or_generated'), False))
    complete = dict(status='complete', revision='r03', date_count=601, bundle_sha256=t1_ref['sha256'],
        acceptance=dict(passed=True, dates_completed=601, checks=checks,
            manifest_sha256=sources['t1'].get('daily_manifest_sha256'),
            bundle_logical_sha256=hashlib.sha256(command.canonical_bytes(sources['t1'])).hexdigest()))
    save(collection / 'STRUCTURAL_COLLECTION_COMPLETE.json', complete)
    guard = dict(exit_code=0, sentinel_exit_code=0, git_revision='r03', lock_name='heavy_task',
        memory_max='100G', cpu_quota='1600%', memory_swap_max='0', killed_by_guard=False,
        watchdog=dict(triggered=False))
    guard_path = tmp_path / 'guard.json'
    save(guard_path, guard)
    old_ref = save(tmp_path / 'old-runtime.json', old)
    for key, value in dict(CORE_SHA=refs['core']['sha256'], F40_SHA=refs['f40']['sha256'],
                           KERNEL_SHA=old['source_files']['kernel']['sha256'], OLD_RUNTIME_SHA=old_ref['sha256']).items():
        monkeypatch.setattr(command, key, value)
    output = tmp_path / 'structural-601-v8'
    args = ['--collection-root', str(collection), '--collection-guard', str(guard_path),
        '--collection-revision', 'r03', '--core-bundle', refs['core']['path'],
        '--f40-bundle', refs['f40']['path'], '--kernel-bundle', old['source_files']['kernel']['path'],
        '--old-runtime', old_ref['path'], '--output-root', str(output)]
    return args, output, collection, guard_path, old_ref


def test_complete_collection_publishes_verified_runtime_and_preserves_old_package(delivery):
    args, output, _, _, old_ref = delivery
    assert command.main(args) == 0
    result = json.loads((output / 'T1_PARAMETER_DELIVERY.json').read_text())
    assert result['passed'] and result['six_retained_groups_equal']
    assert result['values']['f31_bottleneck_threshold']['new']['tau_hc'] == .45
    assert result['values']['lambda42']['new']['lambda42'] == .35
    assert hashlib.sha256(Path(old_ref['path']).read_bytes()).hexdigest() == old_ref['sha256']
    first = {p.name: p.read_bytes() for p in output.iterdir()}
    assert command.main(args) == 0
    assert {p.name: p.read_bytes() for p in output.iterdir()} == first


@pytest.mark.parametrize('fault', ['guard_exit', 'sentinel_exit', 'oom', 'revision',
    'bundle_bytes', 'logical_sha', 'acceptance', 'required_check', 'forbidden_read', 'date_count'])
def test_unsuccessful_or_unbound_collection_cannot_publish(delivery, fault):
    args, output, collection, guard_path, _ = delivery
    complete_path = collection / 'STRUCTURAL_COLLECTION_COMPLETE.json'
    complete = json.loads(complete_path.read_text())
    guard = json.loads(guard_path.read_text())
    if fault == 'guard_exit': guard['exit_code'] = 1
    if fault == 'sentinel_exit': guard['sentinel_exit_code'] = 1
    if fault == 'oom': guard['scope'] = {'events_delta': {'oom_kill': 1}}
    if fault == 'revision': guard['git_revision'] = 'other'
    if fault == 'bundle_bytes': complete['bundle_sha256'] = '0' * 64
    if fault == 'logical_sha': complete['acceptance']['bundle_logical_sha256'] = '0' * 64
    if fault == 'acceptance': complete['acceptance']['passed'] = False
    if fault == 'required_check': complete['acceptance']['checks']['all_day_packs_verified'] = False
    if fault == 'forbidden_read': complete['acceptance']['checks']['labels_or_returns_read'] = True
    if fault == 'date_count': complete['date_count'] = 600
    save(complete_path, complete)
    save(guard_path, guard)
    with pytest.raises(ValueError):
        command.main(args)
    assert not output.exists()
