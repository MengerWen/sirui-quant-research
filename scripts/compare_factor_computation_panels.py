"""Apply the frozen Z3 and Z5 gates using bounded registered-column statistics."""
from __future__ import annotations

from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '因子/algobench/src'))
from algobench.formal_corrected344_manifest import load_corrected344_manifest, REPO
from algobench.formal_consensus import FORMAL_FAMILY_GROUPS
from compare_open5m_registered_panels import compare_registered

T1_GROUP_VALUES = {'f31_bottleneck_threshold': 'tau_hc', 'lambda42': 'lambda42'}
CLUSTER_SCORERS = {'f26_aggburst_c', 'f27_childseq_c'}
SHARED_KINDS = {
    'continuous_consensus': 'L/P/C/R',
    'order_context_interaction': 'algo_union',
    'window_state_interaction': 'algo_union',
    'algorithm_purpose': 'algo_union_and_mechanism_families',
}


def frozen_contract():
    root = REPO / '因子/algobench/configs'
    old = load_corrected344_manifest(root / 'open5m_corrected_344_scope_v1.json', historical=True)
    current = load_corrected344_manifest(root / 'open5m_corrected_344_scope_v3.json')
    return comparison_contract(old, current)


def comparison_contract(old, current):
    inventories = [scope['dependency_inventory'] for scope in (old, current)]
    dependencies = [{row['factor_id']: row for row in inventory['output_dependencies']} for inventory in inventories]
    for inventory, indexed in zip(inventories, dependencies):
        if len(indexed) != len(inventory['output_dependencies']):
            raise ValueError('duplicate frozen output dependency')
    family = {member for group in FORMAL_FAMILY_GROUPS['C'] for member in group.members}
    if not CLUSTER_SCORERS.issubset(family):
        raise ValueError('frozen C family no longer contains the registered cluster scorers')
    mapping, cluster_columns, t1_columns = {}, [], []
    consumers = {r['output']: r for r in inventories[1]['parameter_consumers']}
    if set(consumers) != set(dependencies[1]) or len(consumers) != len(inventories[1]['parameter_consumers']):
        raise ValueError('frozen parameter-consumer inventory differs')
    if len(old['features']) != 344 or len(current['features']) != 344:
        raise ValueError('comparison requires both complete 344-column scopes')
    for index, (left, right) in enumerate(zip(old['features'], current['features'], strict=True)):
        if (left['index'] != index or right['index'] != index or
                left['source'] != right['source'] or left['direction'] != right['direction']):
            raise ValueError('feature order, source or direction differs')
        if left['source'] == 'old':
            before, after = dependencies[0][left['original_column']], dependencies[1][right['original_column']]
            if any(before[k] != after[k] for k in ('logical_factor_id', 'kind', 'projection', 'source_scorer')):
                raise ValueError('logical factor identity differs at an aligned position')
            marker = after['source_scorer']
            if after['kind'] == 'base_scorer_projection':
                cluster = marker in CLUSTER_SCORERS
            elif SHARED_KINDS.get(after['kind']) == marker:
                cluster = True
            else:
                raise ValueError('unrecognized frozen output dependency')
            if cluster:
                cluster_columns.append(right['model_column'])
            if set(consumers[right['original_column']]['parameter_groups']).intersection(T1_GROUP_VALUES):
                t1_columns.append(right['model_column'])
            if before['logical_factor_id'] not in {'f26', 'f27'} and left['original_column'] != right['original_column']:
                raise ValueError('unregistered column rename')
        elif left['original_column'] != right['original_column']:
            raise ValueError('non-scorer source column identity differs')
        if left['model_column'] in mapping or right['model_column'] in mapping.values():
            raise ValueError('duplicate aligned feature')
        mapping[left['model_column']] = right['model_column']
    return dict(old_scope_sha256=old['content_sha256'], scope_sha256=current['content_sha256'],
        rename=mapping, columns=list(mapping.values()), cluster_columns=cluster_columns, t1_columns=t1_columns)


def t1_values_equal(old_structural, new_structural):
    values = []
    for bundle in (old_structural, new_structural):
        selected = []
        for group, name in T1_GROUP_VALUES.items():
            value = bundle['parameter_groups'][group]['values'][name]
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not np.isfinite(value):
                raise ValueError('T1 comparison requires finite frozen numeric values')
            selected.append(value)
        values.append(np.asarray(selected, dtype=np.float64).view(np.uint64))
    return bool(np.array_equal(*values))


def _panel(frame, columns):
    if frame.columns.duplicated().any() or set(['date', 'code', *columns]).difference(frame.columns):
        raise ValueError('panel columns are missing or repeated')
    result = frame.loc[:, ['date', 'code', *columns]].copy()
    result['date'] = result.date.astype(str)
    result['code'] = result.code.astype(str).str.zfill(6)
    if result.empty or result.duplicated(['date', 'code']).any():
        raise ValueError('empty or repeated stock-day keys')
    return result.set_index(['date', 'code']).sort_index()


def _zero_gap_keys(gaps, expected):
    required = ['date', 'code', 'special_positive_gap_edges']
    if set(required).difference(gaps.columns):
        raise ValueError('missing per-stock special-gap evidence')
    rows = gaps.loc[:, required + (['availability_reason'] if 'availability_reason' in gaps else [])].copy()
    rows['date'] = rows.date.astype(str)
    rows['code'] = rows.code.astype(str).str.zfill(6)
    if rows.duplicated(['date', 'code']).any():
        raise ValueError('repeated special-gap stock-day keys')
    rows = rows.set_index(['date', 'code']).sort_index()
    if not rows.index.equals(expected):
        raise ValueError('special-gap population differs from the panel')
    values = rows.special_positive_gap_edges
    reasons = rows.availability_reason.tolist() if 'availability_reason' in rows else ['available']*len(rows)
    for value, reason in zip(values, reasons, strict=True):
        if value is None and reason in ('no_evidence', 'registered_source_gap'):
            continue
        if reason != 'available' or isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)) or value < 0:
            raise ValueError('special-gap evidence requires exact observed counts or an audited unavailable reason')
    return rows.index[values.eq(0)]


def _transition(left, right, contract, *, allowed=(), keys=None):
    columns = contract['columns']
    if not left.index.equals(right.index):
        raise ValueError('comparison stock-day keys differ')
    all_rows = compare_registered(left.reset_index(), right.reset_index(), columns,
        relative_tolerance=0, bitwise=True)
    required = [column for column in columns if column not in set(allowed)]
    if keys is None:
        keys = left.index
    gated = (compare_registered(left.loc[keys].reset_index(), right.loc[keys].reset_index(), required,
        relative_tolerance=0, bitwise=True) if len(keys) and required else [])
    violations = [row for row in gated if row['outside_tolerance_cells']]
    return dict(stock_days=len(left), dates=sorted(set(left.index.get_level_values('date'))), column_statistics=all_rows,
        gate_stock_days=len(keys), gate_columns=required, gate_violations=violations, passed=not violations)


def compare_abcd(panels, gaps_b, old_structural, new_structural, *, contract=None):
    contract = frozen_contract() if contract is None else contract
    if set(panels) != set('ABCD'):
        raise ValueError('Z3 requires exactly A, B, C and D')
    aligned = {name: _panel(frame.rename(columns=contract['rename']) if name in 'AB' else frame,
        contract['columns']) for name, frame in panels.items()}
    zero = _zero_gap_keys(gaps_b, aligned['B'].index)
    equal = t1_values_equal(old_structural, new_structural)
    result = dict(schema_version='factor-computation-z3-comparison-v1', contract=contract,
        t1_values_bitwise_equal=equal,
        AB=_transition(aligned['A'], aligned['B'], contract, keys=zero),
        BC=_transition(aligned['B'], aligned['C'], contract, allowed=contract['cluster_columns']),
        CD=_transition(aligned['C'], aligned['D'], contract, allowed=() if equal else contract['t1_columns']))
    result['passed'] = all(result[name]['passed'] for name in ('AB', 'BC', 'CD'))
    return result


def compare_overlap(reference, actual, gaps, old_structural, new_structural, *, contract=None):
    contract = frozen_contract() if contract is None else contract
    left = _panel(reference.rename(columns=contract['rename']), contract['columns'])
    right = _panel(actual, contract['columns'])
    zero = _zero_gap_keys(gaps, right.index)
    equal = t1_values_equal(old_structural, new_structural)
    allowed = set(contract['cluster_columns']) | (set() if equal else set(contract['t1_columns']))
    return dict(schema_version='factor-computation-z5-comparison-v1',
        t1_values_bitwise_equal=equal, **_transition(left, right, contract, allowed=allowed, keys=zero))


def aggregate_column_statistics(day_results):
    """Keep one bounded row per column for the complete overlap, without cell dumps."""
    totals = {}
    expected = None
    dates = set()
    for result in day_results:
        if not result['dates'] or dates.intersection(result['dates']):
            raise ValueError('overlap comparison dates are missing or repeated')
        dates.update(result['dates'])
        rows = result['column_statistics']
        names = [row['column'] for row in rows]
        if expected is None:
            expected = names
        if names != expected or len(set(names)) != len(names):
            raise ValueError('overlap comparison column inventory differs')
        for row in rows:
            total = totals.setdefault(row['column'], dict(column=row['column'], stock_days=0,
                changed_stock_days=0, nan_mismatches=0, max_absolute_change=None))
            total['stock_days'] += row['stock_days']
            total['changed_stock_days'] += row['stock_days'] - row['exact_cells']
            total['nan_mismatches'] += row['nan_mismatches']
            maximum = row['max_absolute_change']
            if maximum is not None:
                total['max_absolute_change'] = max(total['max_absolute_change'] or 0., maximum)
    return list(totals.values())
