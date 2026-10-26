"""Compare every stock output bit, missing state, candidate count and scientific identity."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd


PAIR_SCIENCE_FIELDS = (
    'pair_candidate_logical_fingerprint', 'pair_candidate_replacement_order_id_count',
    'pair_candidate_replacement_order_ids_hash', 'pair_candidate_schema_version',
    'candidate_policy_schema_version', 'candidate_policy_hash', 'quantity_gate_fraction',
    'ordinary_price_hard_gate', 'price_semantics_version', 'pair_no_event_cap',
)


def frame_bit_comparison(left, right):
    if list(left.columns) != list(right.columns) or left.shape != right.shape:
        return dict(passed=False, reason='columns_or_shape', left_shape=list(left.shape), right_shape=list(right.shape))
    differences = []
    for column in left:
        a, b = left[column], right[column]
        if a.dtype != b.dtype:
            differences.append(dict(column=column, reason='dtype', left=str(a.dtype), right=str(b.dtype)))
            continue
        missing = a.isna().to_numpy() == b.isna().to_numpy()
        valid = ~a.isna().to_numpy() & ~b.isna().to_numpy()
        if pd.api.types.is_float_dtype(a.dtype) and pd.api.types.is_float_dtype(b.dtype):
            x, y = a.to_numpy(), b.to_numpy()
            unsigned = np.dtype('u' + str(x.dtype.itemsize))
            equal = x.view(unsigned) == y.view(unsigned)
        else:
            equal = np.ones(len(a), dtype=bool)
            equal[valid] = a.to_numpy()[valid] == b.to_numpy()[valid]
        if not (missing & equal).all():
            differences.append(dict(column=column, missing_mismatch=int((~missing).sum()),
                value_mismatch=int((~equal).sum()), rows=np.flatnonzero(~(missing & equal)).tolist()[:20]))
    return dict(passed=not differences, rows=len(left), columns=len(left.columns), differences=differences)


def table_bit_comparison(left, right):
    """Compare owned Arrow evidence, including nullable integers and ID lists."""
    import pyarrow as pa
    if not left.schema.equals(right.schema, check_metadata=False) or left.num_rows != right.num_rows:
        return dict(passed=False, reason='schema_or_shape')
    differences = []
    for field, a, b in zip(left.schema, left.columns, right.columns):
        a, b = a.combine_chunks(), b.combine_chunks()
        null_a, null_b = (value.is_null().to_numpy(zero_copy_only=False) for value in (a, b))
        if not np.array_equal(null_a, null_b):
            differences.append(dict(column=field.name, reason='null_mask'))
            continue
        if pa.types.is_floating(field.type):
            x, y = (value.to_numpy(zero_copy_only=False) for value in (a, b))
            missing_a, missing_b = np.isnan(x), np.isnan(y)
            unsigned = np.dtype('u'+str(x.dtype.itemsize))
            valid = ~null_a
            if (not np.array_equal(missing_a, missing_b)
                    or not np.array_equal(x[valid].view(unsigned), y[valid].view(unsigned))):
                differences.append(dict(column=field.name, reason='float_bits_or_missing'))
        elif not a.equals(b):
            differences.append(dict(column=field.name, reason='values'))
    return dict(passed=not differences, rows=left.num_rows, columns=left.num_columns, differences=differences)


def derived_comparisons(roots, payloads):
    from algobench.artifact_io import sha256
    from algobench.formal_derived_fragments import read_derived_fragment
    inventories = []
    for payload in payloads:
        inventory = {}
        for fragment in payload['old'].get('derived_fragments', ()):
            key = (fragment['kind'], fragment['date'], fragment['code'])
            if key[1:] != (payload['date'], payload['code']):
                return False, {'derived_inventory':dict(passed=False, reason='stock_day_partition')}
            if key in inventory:
                return False, {'derived_inventory':dict(passed=False, reason='duplicate_partition')}
            inventory[key] = fragment
        inventories.append(inventory)
    canonical = [{key:{name:value for name, value in fragment.items() if name not in ('path', 'run_id')}
        for key, fragment in inventory.items()} for inventory in inventories]
    receipts_equal = canonical[0] == canonical[1]
    if inventories[0].keys() != inventories[1].keys():
        return False, {'derived_inventory':dict(passed=False, reason='partitions')}
    results = {}
    retained = [json.loads((root/'retained.json').read_bytes()) if inventory else []
        for root, inventory in zip(roots, inventories)]
    for key in sorted(inventories[0]):
        tables = []
        for inventory, files in zip(inventories, retained):
            fragment = inventory[key]
            path = Path(fragment['path'])
            record = next((row for row in files if row['local_path'] == str(path)), None)
            if (record is None or not path.is_file() or path.stat().st_size != record['bytes']
                    or sha256(path) != record['sha256']):
                results['derived:'+key[0]] = dict(passed=False, reason='retained_byte_identity')
                break
            table = read_derived_fragment(path)
            if table.num_rows != fragment['row_count']:
                results['derived:'+key[0]] = dict(passed=False, reason='declared_row_count')
                break
            tables.append(table)
        else:
            results['derived:'+key[0]] = table_bit_comparison(*tables)
    return receipts_equal, results


def compare_stock(left_root, right_root):
    left_root, right_root = Path(left_root), Path(right_root)
    a, b = [json.loads((root/'result.json').read_bytes()) for root in (left_root, right_root)]
    comparisons = {name:frame_bit_comparison(pd.read_parquet(left_root/name), pd.read_parquet(right_root/name))
        for name in ('factors.parquet', 'old-output.parquet')}
    for side in ('buy', 'sell'):
        comparisons[f'cancel_{side}_audit'] = frame_bit_comparison(
            pd.DataFrame([a['cancel']['results'][side][1]]),
            pd.DataFrame([b['cancel']['results'][side][1]]))
    comparisons['depth_audit'] = frame_bit_comparison(pd.DataFrame([a['depth'][1]]), pd.DataFrame([b['depth'][1]]))
    scientific = {name:a[name] == b[name] for name in ('date', 'code', 'scientific_identity')}
    scientific['cancel_input'] = all(a['cancel'][name] == b['cancel'][name] for name in ('input_hash', 'input_rows'))
    scientific['old_exactness_evidence'] = a['old']['exactness_evidence'] == b['old']['exactness_evidence']
    pair_science = {name:dict(baseline=a['old'].get(name), candidate=b['old'].get(name),
        equal=name in a['old'] and name in b['old']
            and type(a['old'][name]) is type(b['old'][name]) and a['old'][name] == b['old'][name])
        for name in PAIR_SCIENCE_FIELDS}
    scientific['pair_science_receipts'] = all(row['equal'] for row in pair_science.values())
    scientific['factor_statuses'] = a['old']['factor_telemetry'] == b['old']['factor_telemetry']
    scientific['reduction_inventory'] = a['old']['pair_reduction_counts'] == b['old']['pair_reduction_counts']
    scientific['derived_receipts'], derived = derived_comparisons((left_root, right_root), (a, b))
    comparisons.update(derived)
    counts = {key:dict(baseline=value, candidate=b['old'].get(key), equal=value == b['old'].get(key))
        for key, value in a['old'].items() if key.startswith('pair_') and isinstance(value, int)
        and (key.endswith('_count') or key.endswith('_rows') or key.endswith('_pairs'))}
    for key in ('special_gap_audited_rows', 'special_positive_gap_edges'):
        x, y = a['old']['pair_reduction_telemetry'].get(key), b['old']['pair_reduction_telemetry'].get(key)
        counts[key] = dict(baseline=x, candidate=y, equal=x == y)
    reference = a.get('burst_evidence')
    if reference is None and a['old']['pair_reduction_counts'].get('pair_reduction_burst_count') == 0:
        reference = {'lifecycle':a['old']['exactness_evidence']['shared_artifacts']['artifacts']['lifecycle']}
    scientific['burst_evidence'] = reference is not None and reference == b.get('burst_evidence')
    return dict(schema_version='production-pair-stock-comparison-v1', date=a['date'], code=a['code'],
        passed=all(row['passed'] for row in comparisons.values()) and all(scientific.values())
            and all(row['equal'] for row in counts.values()),
        outputs=comparisons, scientific=scientific, counts=counts, pair_science=pair_science,
        baseline=dict(root=str(left_root), revision=a['revision'], measurements=a['measurements']),
        candidate=dict(root=str(right_root), revision=b['revision'], measurements=b['measurements']),
        result_sha256={name:hashlib.sha256((root/'result.json').read_bytes()).hexdigest()
            for name, root in (('baseline',left_root), ('candidate',right_root))})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = compare_stock(args.baseline, args.candidate)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
