#!/usr/bin/env python3
"""Validate guard termination and seal a correct single-day performance pass."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess

from run_c33_prescreen import revision, sha256, write_json


def validate_terminal(result, business, guard, manifest):
    expected = manifest['revision']
    if not (result.get('business_revision') == business.get('revision') == guard.get('git_revision') == expected):
        raise ValueError('business and guard revision mismatch')
    if not all(result.get(key) is True for key in ('complete_business_run', 'correctness_passed', 'performance_passed')):
        raise ValueError('single-day correctness and performance must pass')
    if not all(business.get(key) is True for key in ('complete_business_run', 'correctness_passed')):
        raise ValueError('business correctness is unverified')
    if not 0 < result['business_wall_seconds'] <= 30:
        raise ValueError('business timing is outside the performance contract')
    if not guard.get('end_ts') or guard.get('exit_code') != 0 or guard.get('killed_by_guard'):
        raise ValueError('guard did not finish successfully')
    if guard.get('memory_max') != '100G' or guard.get('lock_name') != 'heavy_task':
        raise ValueError('guard resource or lock contract mismatch')
    if guard.get('scope_empty_after_cleanup') is not True:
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


def seal(root):
    root = root.resolve()
    if (root / 'SEALED.json').exists():
        raise FileExistsError('sealed result directory is immutable')
    read = lambda name: json.loads((root / name).read_text(encoding='utf-8'))
    result, business, guard, manifest = [read(name) for name in ('RESULT.json', 'business_result.json', 'guard_manifest.json', 'run_manifest.json')]
    validate_terminal(result, business, guard, manifest)
    pid = int((root / 'launcher.pid').read_text().strip())
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        pass
    else:
        raise ValueError('launcher/guard PID still exists')
    if revision() != manifest['revision']:
        raise ValueError('server checkout differs from business revision')
    if subprocess.check_output(['git', 'status', '--porcelain=v1'], text=True).strip():
        raise ValueError('server checkout must remain clean')
    for name, digest in read('evidence/business-sha256.json').items():
        if sha256(root / name) != digest:
            raise ValueError(f'business hash mismatch: {name}')
    scratch = Path(manifest['scratch'])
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
