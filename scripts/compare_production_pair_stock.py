"""Compare every stock output bit, missing state, candidate count and scientific identity."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd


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
            equal = np.ones(len(a), dtype=bool)
            equal[valid] = x[valid].view(unsigned) == y[valid].view(unsigned)
        else:
            equal = np.ones(len(a), dtype=bool)
            equal[valid] = a.to_numpy()[valid] == b.to_numpy()[valid]
        if not (missing & equal).all():
            differences.append(dict(column=column, missing_mismatch=int((~missing).sum()),
                value_mismatch=int((~equal).sum()), rows=np.flatnonzero(~(missing & equal)).tolist()[:20]))
    return dict(passed=not differences, rows=len(left), columns=len(left.columns), differences=differences)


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
    scientific['factor_statuses'] = a['old']['factor_telemetry'] == b['old']['factor_telemetry']
    scientific['reduction_inventory'] = a['old']['pair_reduction_counts'] == b['old']['pair_reduction_counts']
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
        outputs=comparisons, scientific=scientific, counts=counts,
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
