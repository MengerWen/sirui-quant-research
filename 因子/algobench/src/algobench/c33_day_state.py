"""Validated daily commit and resume; benchmark execution always uses fresh roots."""
from datetime import date
import json
import math
from pathlib import Path
import re
import pyarrow.parquet as pq

from .new_factor_prescreen_history import DayShardValidationError, commit_day_shard, reusable_day_shard
from .prescreen_runtime import sha256 as _sha256


def reusable_relation_block(root, *, identity, start, stop):
    """Return a completely committed derived block only for the exact input contract."""
    import numpy as np
    root = Path(root)
    metadata, data = root / f'{start}-{stop}.json', root / f'{start}-{stop}.npz'
    if not metadata.exists():
        return None
    receipt = json.loads(metadata.read_text(encoding='utf-8'))
    if receipt.get('identity') != identity or receipt.get('start') != start or receipt.get('stop') != stop or receipt.get('complete') is not True:
        raise ValueError('incompatible relation checkpoint')
    if not data.is_file() or _sha256(data) != receipt.get('sha256'):
        raise ValueError('relation checkpoint data hash differs')
    with np.load(data, allow_pickle=False) as arrays:
        result = tuple(arrays[name] for name in ('counts', 'statistics', 'eligible'))
    if any(len(array) != stop - start for array in result):
        raise ValueError('relation checkpoint shape differs')
    return result


def commit_relation_block(root, *, identity, start, stop, arrays):
    import numpy as np
    from .prescreen_runtime import write_json
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if any(len(array) != stop - start for array in arrays):
        raise ValueError('relation block shape differs')
    data = root / f'{start}-{stop}.npz'
    temporary = root / f'.{start}-{stop}.npz'
    np.savez(temporary, counts=arrays[0], statistics=arrays[1], eligible=arrays[2])
    temporary.replace(data)
    write_json(root / f'{start}-{stop}.json', dict(identity=identity, start=start, stop=stop,
               complete=True, sha256=_sha256(data)), allow_nan=False)


DAY_ARTIFACTS = ('run_manifest.json', 'business_result.json', 'RESULT.json', 'evidence/business-sha256.json')
REQUIRED_TABLES = frozenset(('quality_daily', 'qty_pairs_exact', 'stock_pair_incidence', 'pair_lag_bins',
    'pair_minutes', 'pair_recurrence', 'recurrence_gaps', 'recurrence_state_stratification', 'recurrence_state_changes',
    'liquidity_response', 'scale_pair_distances', 'repeated_scale_ratios', 'state_stratification', 'performance_daily',
    'order_frequency', 'amount_support', 'wave_sets', 'wave_aggregates', 'wave_state_stratification', 'state_coverage',
    'quantity_inventory', 'quantity_count_reference', 'order_pair_degree'))
SUMMARY_REQUIRED_TABLES = frozenset(('input_quality', 'quantity_summary', 'stock_coverage',
    'continuous_summary', 'liquidity_frequency', 'liquidity_frequency_summary', 'relation_universe',
    'recurrence_summary', 'wave_summary', 'ratio_summary', 'state_summary', 'cross_section_summary',
    'relation_coverage', 'state_validity', 'amount_distribution'))


def day_identity(*, revision, contract_hash, day, universe_hash, input_hash=None):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError('day must use canonical ISO format')
    for value, length in ((revision, 40), (contract_hash, 64), (universe_hash, 64)):
        if not re.fullmatch(f'[0-9a-f]{{{length}}}', value):
            raise ValueError('day identity requires exact revision and SHA-256 hashes')
    identity = dict(schema='c33-day-identity-v1', date=day, revision=revision,
                    contract_hash=contract_hash, universe_hash=universe_hash)
    if input_hash is not None:
        if not re.fullmatch('[0-9a-f]{64}', input_hash):
            raise ValueError('v2 day identity requires an exact input hash')
        identity.update(schema='c33-day-identity-v2', input_hash=input_hash)
    return identity


def validate_day_package(root, *, identity, required_artifacts=DAY_ARTIFACTS):
    root = Path(root).resolve()
    def read(name):
        return json.loads((root / name).read_text(encoding='utf-8'))
    if tuple(required_artifacts) != DAY_ARTIFACTS or any(not (root / name).is_file() for name in DAY_ARTIFACTS):
        raise DayShardValidationError('C3.3 daily commit inventory is incomplete')
    if identity != day_identity(revision=identity['revision'], contract_hash=identity['contract_hash'],
                               day=identity['date'], universe_hash=identity['universe_hash'], input_hash=identity.get('input_hash')):
        raise DayShardValidationError('C3.3 daily identity schema mismatch')
    manifest, business, result = (read(name) for name in DAY_ARTIFACTS[:3])
    summary = identity['schema'] == 'c33-day-identity-v2'
    if summary != (manifest.get('schema') == 'c33-full-market-summary-v2'):
        raise DayShardValidationError('C3.3 daily research schema differs')
    for key in ('date', 'revision', 'contract_hash', 'universe_hash', *(('input_hash',) if summary else ())):
        result_key = 'business_revision' if key == 'revision' else key
        if any(value != identity[key] for value in (manifest.get(key), business.get(key), result.get(result_key))):
            raise DayShardValidationError(f'C3.3 daily {key} identity mismatch')
    if any(record.get(key) is not True for record in (business, result)
           for key in ('complete_business_run', 'correctness_passed')):
        raise DayShardValidationError('C3.3 daily business did not complete correctly')
    wall = result.get('business_wall_seconds')
    if result.get('business_exit_code') != 0 or not isinstance(wall, (int, float)) or not math.isfinite(wall) or wall <= 0:
        raise DayShardValidationError('C3.3 daily terminal timing is invalid')
    if set(business.get('modules', [])) != set('QTLAWR') or manifest.get('labels_accessed') is not False or manifest.get('l2_raw_disk_cache') is not False:
        raise DayShardValidationError('C3.3 daily module or storage contract mismatch')
    hashes = read('evidence/business-sha256.json')
    files = [p for directory in ('tables', 'quality', 'report', 'performance') for p in (root / directory).rglob('*')]
    if any(p.is_symlink() or not p.resolve().is_relative_to(root) for p in files):
        raise DayShardValidationError('C3.3 daily evidence contains a link or escaped path')
    files = [p for p in files if p.is_file()] + [root / 'run_manifest.json', root / 'business_result.json']
    if set(hashes) != {p.relative_to(root).as_posix() for p in files}:
        raise DayShardValidationError('C3.3 daily business hash inventory mismatch')
    if any(_sha256(p) != hashes[p.relative_to(root).as_posix()] for p in files):
        raise DayShardValidationError('C3.3 daily business hash mismatch')
    tables = business.get('tables', {})
    if not (SUMMARY_REQUIRED_TABLES if summary else REQUIRED_TABLES).issubset(tables):
        raise DayShardValidationError('C3.3 daily machine tables are incomplete')
    if summary:
        if result.get('timing_complete') is not True or result.get('resource_limits_passed') is not True:
            raise DayShardValidationError('C3.3 v2 timing or resource verification incomplete')
        from .c33_prepared import RelationUniverse
        universe_table = pq.read_table(root / 'tables/relation_universe.parquet').to_pandas()
        universe = RelationUniverse(tuple(universe_table.code))
        coverage = read('quality/relation-coverage.json')
        expected = {('T', name) for name in ('qty', 'q_volume_10s', 'q_opposite_depth5', 'amount_limit', 'amount_mid')} | {('W', 'all_three')}
        if (universe.fingerprint != identity['universe_hash'] or len(coverage) != 6
                or {(row.get('module'), row.get('coordinate')) for row in coverage} != expected
                or any(row.get('complete') is not True or row.get('covered_pair_count') != universe.pair_count
                       or row.get('theoretical_pair_count') != universe.pair_count
                       or row.get('input_hash') != identity['input_hash'] for row in coverage)):
            raise DayShardValidationError('C3.3 v2 complete relation coverage differs')
    receipts, contracts = read('quality/table-readback.json'), read('quality/table_contracts.json')
    if set(receipts) != set(contracts) or set(receipts) != set(tables) - {'performance_daily'}:
        raise DayShardValidationError('C3.3 daily table evidence inventory mismatch')
    for name, count in tables.items():
        path = root / 'tables' / f'{name}.parquet'
        parts = list(path.glob('*.parquet')) if path.is_dir() else [path]
        if not parts or sum(pq.read_metadata(part).num_rows for part in parts) != count:
            raise DayShardValidationError(f'C3.3 daily table row count mismatch: {name}')
        if name != 'performance_daily' and (receipts[name]['rows'] != count or
                sum(group['rows'] for group in receipts[name]['row_groups']) != count or
                contracts[name].get('date') != identity['date'] or contracts[name].get('config_hash' if summary else 'contract_hash') != identity['contract_hash']):
            raise DayShardValidationError(f'C3.3 daily table receipt mismatch: {name}')


def reusable_day(root, *, identity):
    return reusable_day_shard(root, expected_identity=identity, required_artifacts=DAY_ARTIFACTS,
                              package_validator=validate_day_package)


def commit_day(*, output_root, identity, build):
    """Commit a completed day atomically; this function neither schedules nor authorizes history."""
    return commit_day_shard(output_root=output_root, identity=identity, required_artifacts=DAY_ARTIFACTS,
                            build=build, package_validator=validate_day_package)
