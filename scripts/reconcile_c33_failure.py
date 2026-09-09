#!/usr/bin/env python3
"""Record terminal failure when guard cleanup also terminates the timing parent."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from run_c33_prescreen import write_json
from c33_run_storage import finish_hot_run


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
        result = json.loads((root / 'RESULT.json').read_text()) if (root / 'RESULT.json').exists() else {}
        if not (root / 'PRESERVE_PROGRESS.json').exists():
            finish_hot_run(hot_root, root, recover=not result.get('complete_business_run', False))
    if (root / 'RESULT.json').exists():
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
