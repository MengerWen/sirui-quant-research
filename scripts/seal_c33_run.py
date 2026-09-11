#!/usr/bin/env python3
"""Validate guard termination and seal a correct single-day performance pass."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

import psutil

from run_c33_prescreen import revision, sha256, write_json


def validate_terminal(result, business, guard, manifest, scope_termination=None):
    expected = manifest['revision']
    if not (result.get('business_revision') == business.get('revision') == guard.get('git_revision') == expected):
        raise ValueError('business and guard revision mismatch')
    if not all(result.get(key) is True for key in ('complete_business_run', 'correctness_passed', 'performance_passed')):
        raise ValueError('single-day correctness and performance must pass')
    if not all(business.get(key) is True for key in ('complete_business_run', 'correctness_passed')):
        raise ValueError('business correctness is unverified')
    target = manifest.get('performance_target_seconds', 30)
    if not isinstance(target, (int, float)) or target <= 0 or not 0 < result['business_wall_seconds'] <= target:
        raise ValueError('business timing is outside the performance contract')
    if manifest.get('schema') == 'c33-full-market-summary-v2':
        if target != 60 or manifest.get('scope') != 'full_market':
            raise ValueError('v2 performance or scope contract differs')
        if (business.get('relation_coverage_passed') is not True or result.get('resource_limits_passed') is not True
                or result.get('timing_complete') is not True):
            raise ValueError('v2 relation or resource verification missing')
        requested = manifest.get('runtime_config', {}).get('cpu_limit')
        if requested is None or guard.get('cpu_quota') != f'{int(requested * 100)}%':
            raise ValueError('v2 child CPU quota differs from requested boundary')
    if not guard.get('end_ts') or guard.get('exit_code') != 0 or guard.get('killed_by_guard'):
        raise ValueError('guard did not finish successfully')
    if guard.get('memory_max') != '100G' or guard.get('lock_name') != 'heavy_task':
        raise ValueError('guard resource or lock contract mismatch')
    verified_scope = (scope_termination is not None and scope_termination.get('empty') is True
                      and scope_termination.get('unit') == guard.get('scope_unit'))
    if guard.get('scope_empty_after_cleanup') is not True and not verified_scope:
        raise ValueError('guard scope termination is unverified')
    if guard.get('watchdog', {}).get('triggered'):
        raise ValueError('watchdog failure prevents acceptance')
    if guard['parent_slice'].get('high') != 120 * 1024**3:
        raise ValueError('account memory.high baseline differs from 120 GiB')
    if guard.get('scope_memory_peak_bytes', 0) > 100 * 1024**3:
        raise ValueError('memory peak exceeds contract')
    for section in ('scope', 'parent_slice'):
        events = guard[section]['events_delta']
        if any(events.get(key, 0) for key in ('oom', 'oom_kill')):
            raise ValueError('OOM evidence prevents acceptance')
    if set(business.get('modules', [])) != set('Q T L A W R'.split()):
        raise ValueError('incomplete module inventory')
    if business.get('contract_hash') != manifest.get('contract_hash'):
        raise ValueError('business contract mismatch')


def inspect_scope(unit):
    if not unit or not unit.startswith('guard-c33-') or not unit.endswith('.scope'):
        raise ValueError('invalid C3.3 scope identity')
    completed = subprocess.run(['systemctl', '--user', 'show', unit, '--property=LoadState,ActiveState,ControlGroup'],
                               check=False, capture_output=True, text=True, timeout=10)
    properties = dict(line.split('=', 1) for line in completed.stdout.splitlines() if '=' in line)
    group = properties.get('ControlGroup')
    empty = properties.get('LoadState') == 'not-found' and properties.get('ActiveState') == 'inactive' and group == ''
    if group and group.startswith('/') and properties.get('ActiveState') in ('inactive', 'failed'):
        path = Path('/sys/fs/cgroup') / group.lstrip('/')
        events = dict(line.split() for line in (path / 'cgroup.events').read_text().splitlines()) if path.exists() else {}
        empty = not path.exists() or events.get('populated') == '0'
    return {'unit': unit, 'empty': bool(empty), 'properties': properties,
            'systemctl_returncode': completed.returncode, 'checked_at': datetime.now(timezone.utc).isoformat()}


def seal(root):
    root = root.resolve()
    if (root / 'SEALED.json').exists():
        raise FileExistsError('sealed result directory is immutable')
    read = lambda name: json.loads((root / name).read_text(encoding='utf-8'))
    result, business, manifest = [read(name) for name in ('RESULT.json', 'business_result.json', 'run_manifest.json')]
    guard_path = Path((root / 'guard_manifest.json').read_text(encoding='utf-8').strip())
    guard = json.loads(guard_path.read_text(encoding='utf-8'))
    # Keep the guard's canonical evidence and include its immutable bytes in this seal.
    write_json(root / 'evidence/guard-terminal.json', guard)
    scope_termination = inspect_scope(guard.get('scope_unit'))
    write_json(root / 'evidence/scope-termination.json', scope_termination)
    validate_terminal(result, business, guard, manifest, scope_termination)
    pid = int((root / 'launcher.pid').read_text().strip())
    if psutil.pid_exists(pid):
        raise ValueError('launcher/guard PID still exists')
    if revision() != manifest['revision']:
        raise ValueError('server checkout differs from business revision')
    if subprocess.check_output(['git', 'status', '--porcelain=v1'], text=True).strip():
        raise ValueError('server checkout must remain clean')
    for name, digest in read('evidence/business-sha256.json').items():
        if sha256(root / name) != digest:
            raise ValueError(f'business hash mismatch: {name}')
    scratch = Path(manifest['scratch'])
    if manifest.get('hot_root'):
        cleanup = read('hot_cleanup.json')
        if cleanup.get('hot_root') != manifest['hot_root'] or not cleanup.get('removed') or Path(manifest['hot_root']).exists():
            raise ValueError('local working files must be released before sealing')
    inventory = [p for p in scratch.rglob('*') if p.is_file()]
    unknown = [str(p.relative_to(scratch)) for p in inventory
               if p.relative_to(scratch).parts[0] != 'numba-cache' or p.suffix not in ('.nbi', '.nbc')]
    if unknown:
        raise ValueError(f'unregistered scratch files: {unknown}')
    write_json(root / 'scratch_inventory.json', {'root': str(scratch),
        'retained': [{'path': str(p.relative_to(scratch)), 'kind': 'run-local JIT compilation cache', 'sha256': sha256(p)} for p in inventory],
        'unknown_orphans': []})
    result.update(sealed=True, awaiting_human_approval=True, full_history_authorized=False)
    write_json(root / 'RESULT.json', result)
    files = [p for p in root.rglob('*') if p.is_file() and p.name not in ('SHA256SUMS', 'SEALED.json')]
    evidence = root / 'evidence/SHA256SUMS'
    evidence.write_text(''.join(f'{sha256(p)}  {p.relative_to(root).as_posix()}\n' for p in sorted(files)), encoding='utf-8')
    for line in evidence.read_text(encoding='utf-8').splitlines():
        digest, name = line.split('  ', 1)
        if sha256(root / name) != digest:
            raise ValueError('final evidence hash readback failed')
    write_json(root / 'SEALED.json', {'sealed': True, 'revision': manifest['revision'],
        'contract_hash': manifest['contract_hash'], 'sealed_at': datetime.now(timezone.utc).isoformat(),
        'evidence_sha256': sha256(evidence), 'full_history_authorized': False})


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-root', type=Path, required=True)
    seal(parser.parse_args().run_root)
