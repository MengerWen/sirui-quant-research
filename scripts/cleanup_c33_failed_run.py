#!/usr/bin/env python3
"""Remove nonreusable cache and incomplete files from a terminated C3.3 run."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import pyarrow as pa
import pyarrow.parquet as pq
from run_c33_prescreen import sha256, write_json
from seal_c33_run import inspect_scope


def disposable_tables(root):
    table_root = (Path(root) / 'tables').resolve()
    detail_tables = {'pair_recurrence.parquet', 'recurrence_gaps.parquet', 'wave_aggregates.parquet', 'repeated_scale_ratios.parquet'}
    selected = []
    for p in table_root.rglob('*.parquet'):
        if p.is_symlink() or not p.resolve().is_relative_to(table_root):
            raise ValueError('unexpected table link')
        if not p.is_file():
            continue
        if p.relative_to(table_root).parts[0] in detail_tables:
            selected.append((p, 'derived detail from failed run; excluded from resume; counts and terminal evidence retained'))
            continue
        try:
            pq.read_metadata(p)
        except pa.ArrowInvalid:
            selected.append((p, 'incomplete Parquet file without valid terminal metadata'))
    return selected


def cleanup(root):
    root = Path(root).resolve()
    output_base = Path('/home/wangly/hdd-store/outputs/sirui/published/c33-cross-stock-prescreen').resolve()
    scratch_base = Path('/home/wangly/hdd-store/scratch/sirui/c33-cross-stock-prescreen').resolve()
    if root.parent != output_base or not root.name.startswith('c33-') or (root / 'SEALED.json').exists():
        raise ValueError('cleanup requires one unsealed C3.3 run')
    if (root / 'PRESERVE_PROGRESS.json').is_file():
        print(json.dumps({'run_root': str(root), 'preserved': True, 'reason': 'explicit progress preservation marker'}))
        return
    result = json.loads((root / 'RESULT.json').read_text())
    guard = json.loads(Path((root / 'guard_manifest.json').read_text().strip()).read_text())
    if guard.get('name') != root.name or str(root) not in guard.get('argv', []):
        raise ValueError('guard identity does not match the cleanup directory')
    if result.get('complete_business_run') is not False or not guard.get('end_ts'):
        raise ValueError('only terminated failed runs may be cleaned')
    if not inspect_scope(guard.get('scope_unit')).get('empty'):
        raise ValueError('scope still active or unverified')
    scratch = (scratch_base / root.name).resolve()
    if scratch.parent != scratch_base:
        raise ValueError('scratch escaped task directory')
    selected = []
    for p in scratch.rglob('*'):
        if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(scratch):
            relative = p.relative_to(scratch)
            if relative.parts[0] == 'numba-cache' and p.suffix in ('.nbi', '.nbc'):
                selected.append((p, 'nonreusable JIT cache from failed fresh-process run'))
    selected.extend(disposable_tables(root))
    def inspect(item):
        p, why = item
        return {'path': str(p), 'bytes': p.stat().st_size, 'sha256': sha256(p), 'reason': why, 'removed': False}
    with ThreadPoolExecutor(max_workers=4) as pool:
        inventory = list(pool.map(inspect, selected))
    record = {'utc': datetime.now(timezone.utc).isoformat(), 'run_root': str(root), 'complete': False, 'deleted': inventory}
    record['logical_bytes'] = sum(item['bytes'] for item in record['deleted'])
    path = root / 'evidence' / ('cleanup-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.json')
    write_json(path, record)
    def remove(item):
        p = Path(item['path'])
        if p.is_symlink() or not any(p.resolve().is_relative_to(base) for base in (root / 'tables', scratch)):
            raise ValueError('cleanup target changed or escaped its validated directory')
        p.unlink()
        item['removed'] = True
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(remove, inventory))
    finally:
        record['complete'] = all(item['removed'] for item in inventory)
        record['removed_logical_bytes'] = sum(item['bytes'] for item in inventory if item['removed'])
        write_json(path, record)
    print(json.dumps(record))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-root', type=Path, required=True)
    cleanup(parser.parse_args().run_root)
