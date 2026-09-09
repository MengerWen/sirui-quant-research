#!/usr/bin/env python3
"""Record terminal failure when guard cleanup also terminates the timing parent."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from run_c33_prescreen import write_json


def reconcile(root):
    root = Path(root).resolve()
    if (root / 'SEALED.json').exists():
        raise ValueError('sealed evidence cannot be changed')
    if (root / 'RESULT.json').exists():
        return
    pointer = (root / 'guard_manifest.json').read_text().strip()
    guard = json.loads(Path(pointer).read_text())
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
    reconcile(parser.parse_args().run_root)
