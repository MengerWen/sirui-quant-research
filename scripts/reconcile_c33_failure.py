#!/usr/bin/env python3
"""Record terminal failure when guard cleanup also terminates the timing parent."""
from __future__ import annotations
import argparse
import json
import time
from pathlib import Path
from run_c33_prescreen import write_json
from c33_run_storage import finish_hot_run, validate_hot_root


def complete_v2_timing(root, guard, manifest, result):
    if result.get('timing_complete') or not result.get('complete_business_run'):
        return result
    cleanup_path = root / 'hot_cleanup.json'
    if not cleanup_path.exists() or not json.loads(cleanup_path.read_text()).get('removed'):
        raise ValueError('complete business timing requires local cleanup evidence')
    start = result.get('business_start_monotonic_ns')
    if not isinstance(start, int) or start <= 0:
        raise ValueError('missing complete-business monotonic clock')
    elapsed = (time.monotonic_ns() - start) / 1e9
    if elapsed < result['compute_publish_wall_seconds']:
        raise ValueError('business clock predates compute completion')
    expected_quota = f"{int(manifest['runtime_config']['cpu_limit'] * 100)}%"
    resources_passed = (
        guard.get('exit_code') == 0 and not guard.get('killed_by_guard')
        and not guard.get('watchdog', {}).get('triggered')
        and guard.get('memory_max') == '100G' and guard.get('cpu_quota') == expected_quota
        and guard.get('parent_slice', {}).get('high') == 120 * 1024**3
        and isinstance(guard.get('scope_memory_peak_bytes'), int)
        and guard['scope_memory_peak_bytes'] <= 100 * 1024**3
        and all(section in guard and 'events_delta' in guard[section]
                and not any(guard[section]['events_delta'].get(key, 0) for key in ('oom', 'oom_kill'))
                for section in ('scope', 'parent_slice'))
    )
    result.update(business_wall_seconds=elapsed, timing_complete=True,
        timing_scope='business child startup through computation, publication, guard drain and local cleanup',
        resource_limits_passed=bool(resources_passed),
        performance_passed=bool(resources_passed and result.get('correctness_passed')
            and result.get('relation_coverage_passed') and elapsed <= result['performance_target_seconds']))
    write_json(root / 'RESULT.json', result)
    return result


def reconcile(root, hot_root=None):
    root = Path(root).resolve()
    if (root / 'SEALED.json').exists():
        raise ValueError('sealed evidence cannot be changed')
    pointer = (root / 'guard_manifest.json').read_text().strip()
    guard = json.loads(Path(pointer).read_text())
    if not guard.get('end_ts'):
        raise ValueError('local cleanup requires a terminal guard')
    if hot_root is not None and Path(hot_root).exists():
        from seal_c33_run import inspect_scope
        if str(Path(hot_root).resolve()) not in guard.get('argv', []) or str(root) not in guard.get('argv', []):
            raise ValueError('guard identity differs from local cleanup paths')
        if not inspect_scope(guard.get('scope_unit')).get('empty'):
            raise ValueError('local cleanup requires an empty guard scope')
        from prescreen_runtime import publish_file
        hot = validate_hot_root(hot_root)
        for name in ('formal.log', 'launcher.log'):
            log = hot / name
            if log.is_symlink():
                raise ValueError('run log must remain in the owned hot directory')
            if log.is_file():
                publish_file(log, root / name)
        result = json.loads((root / 'RESULT.json').read_text()) if (root / 'RESULT.json').exists() else {}
        work_manifest = Path(hot_root) / 'work/run_manifest.json'
        local_manifest = json.loads(work_manifest.read_text()) if work_manifest.exists() else {}
        if local_manifest.get('schema') == 'c33-full-market-summary-v2' and not result.get('complete_business_run'):
            from c33_run_storage import publish_work_files
            publish_work_files(Path(hot_root) / 'work', root)
            write_json(root / 'PRESERVE_PROGRESS.json', dict(hot_root=str(hot_root),
                reason='incomplete v2 business; retain local checkpoints and unpublished source parts'))
        if not (root / 'PRESERVE_PROGRESS.json').exists():
            finish_hot_run(hot_root, root, recover=not result.get('complete_business_run', False))
    if (root / 'RESULT.json').exists():
        manifest_path = root / 'run_manifest.json'
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
        if manifest.get('schema') == 'c33-full-market-summary-v2':
            complete_v2_timing(root, guard, manifest, json.loads((root / 'RESULT.json').read_text()))
        return
    if not guard.get('end_ts') or guard.get('exit_code') == 0:
        raise ValueError('a successful business must supply its own timed result')
    manifest = json.loads((root / 'run_manifest.json').read_text()) if (root / 'run_manifest.json').exists() else {}
    write_json(root / 'RESULT.json', dict(business_revision=guard['git_revision'], date=manifest.get('date'),
        business_wall_seconds=None, business_exit_code=None, guard_exit_code=guard['exit_code'],
        guard_wall_seconds=guard.get('resource_usage', {}).get('wall_seconds'),
        termination_reason=guard.get('termination_reason'), timing_evidence='business timer did not survive guard termination',
        contract_hash=manifest.get('contract_hash'), universe_hash=manifest.get('universe_hash'),
        complete_business_run=False, correctness_passed=False, performance_passed=False,
        awaiting_human_approval=False, full_history_authorized=False, sealed=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-root', type=Path, required=True)
    parser.add_argument('--hot-root', type=Path)
    args = parser.parse_args()
    reconcile(args.run_root, args.hot_root)
