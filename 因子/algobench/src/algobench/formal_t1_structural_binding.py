"""Bind six retained groups and two T1 estimates to their exact source files."""
from copy import deepcopy
import re

from .formal_calibration_scope import CORRECTED344_GROUPS, T1_STRUCTURAL_GROUPS, FULL_DATES_SHA256
from .formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT
from .formal_pairing import SPECIAL_LANE_SIMILARITY_CONTRACT
from .formal_runtime_corrected344 import (
    STRUCTURAL_SCHEMA, T1_STRUCTURAL_SCHEMA, corrected344_structural_binding, read_verified_parameter_source,
    scope_identity, validate_replay_receipts,
)
from .formal_structural_binding import _validate_structural_group_values, structural_content_hash

CORE_REUSED = ('f16_priority_scales', 'f85_depth_scale', 'lambda_RV', 'p03_depletion_scale')
F40_REUSED = ('f40_matching_gates', 'lambda40')
CORE_GROUPS = tuple(n for n in CORRECTED344_GROUPS if n not in F40_REUSED)


def _components(source_files):
    if set(source_files) != {'core', 'f40', 't1'}:
        raise ValueError('T1 composite requires exactly three structural sources')
    sources = {name: read_verified_parameter_source(row) for name, row in source_files.items()}
    core, f40, t1 = (sources[name] for name in ('core', 'f40', 't1'))
    if f40.get('schema_version') != STRUCTURAL_SCHEMA:
        raise ValueError('T1 retained F40 requires its original complete schema')
    validate_replay_receipts(core)
    corrected344_structural_binding(f40)
    if (core.get('schema_version') != 'open5m-structural-calibration-corrected-344-core-bundle-v1'
            or set(core.get('parameter_groups', {})) != set(CORE_GROUPS)
            or core.get('calibration_status') != 'complete'
            or f40.get('frozen_core_source', {}).get('sha256') != source_files['core']['sha256']
            or any(structural_content_hash(core['parameter_groups'][n]) != structural_content_hash(f40['parameter_groups'][n])
                   for n in CORE_GROUPS)):
        raise ValueError('T1 retained core and F40 provenance differ')
    validate_replay_receipts(t1, expected_scope=scope_identity(method_version=3))
    if (t1.get('schema_version') != 'open5m-structural-calibration-t1-bundle-v1'
            or t1.get('parameter_validation_scope') != 'two_t1_structural_groups'
            or t1.get('active_parameter_groups') != list(T1_STRUCTURAL_GROUPS)
            or set(t1.get('parameter_groups', {})) != set(T1_STRUCTURAL_GROUPS)
            or t1.get('selected_date_count') != 601 or t1.get('selected_dates_sha256') != FULL_DATES_SHA256
            or t1.get('calibration_status') != 'complete'
            or t1.get('special_lane_similarity_contract') != SPECIAL_LANE_SIMILARITY_CONTRACT
            or t1.get('parameter_contracts') != {n: PARAMETER_CONTRACTS[n] for n in T1_STRUCTURAL_GROUPS}
            or t1.get('execution_contract') != PARAMETER_EXECUTION_CONTRACT
            or t1.get('weighting_contract') != 'equal_event_then_stock_day_then_selected_date'
            or t1.get('quantile_contract') != 'right_continuous_exact_generalized_inverse_ties_merged'
            or set(t1.get('input_receipt_sha256_by_date', {})) != set(t1['dates'])
            or set(t1.get('daily_universe_hashes', {})) != set(t1['dates'])
            or set(t1.get('group_sources', {})) != set(T1_STRUCTURAL_GROUPS)):
        raise ValueError('T1 full-period two-group calibration contract differs')
    for field in ('input_receipt_sha256_by_date', 'daily_universe_hashes'):
        if any(not re.fullmatch('[0-9a-f]{64}', value) for value in t1[field].values()):
            raise ValueError('T1 input or universe content identity differs')
    for name in T1_STRUCTURAL_GROUPS:
        origin = t1['group_sources'][name]
        if (origin.get('source') != 'corrected_replay_full_period_estimate'
                or origin.get('dates') != t1['dates'] or origin.get('dates_sha256') != FULL_DATES_SHA256
                or not t1['parameter_groups'][name].get('sample_quality')):
            raise ValueError('T1 two-group source coverage differs')
    if (any(doc['dates'] != t1['dates'] or doc['replay_options'] != t1['replay_options'] for doc in (core, f40))
            or len({doc.get('kernel_source', {}).get('sha256') for doc in sources.values()}) != 1
            or not t1.get('kernel_source', {}).get('sha256')):
        raise ValueError('T1 component dates, replay or six-kernel dependencies differ')
    return sources


def compose_t1_structural(source_files):
    sources = _components(source_files)
    result = deepcopy(sources['t1'])
    selection = {n: 'core' if n in CORE_REUSED else 'f40' if n in F40_REUSED else 't1' for n in CORRECTED344_GROUPS}
    groups = {name: deepcopy(sources[component]['parameter_groups'][name]) for name, component in selection.items()}
    _validate_structural_group_values(groups)
    result.update(schema_version=T1_STRUCTURAL_SCHEMA, parameter_groups=groups,
        active_parameter_groups=list(CORRECTED344_GROUPS), component_sources=deepcopy(source_files),
        parameter_contracts={n: PARAMETER_CONTRACTS[n] for n in CORRECTED344_GROUPS},
        parameter_validation_scope='six_retained_groups_and_two_t1_full_period_groups',
        factor_bank_parameter_conformance=True,
        f40_staged_content_sha256=sources['f40']['f40_staged_content_sha256'],
        group_sources={name: dict(source='retained_full_period_estimate' if component != 't1' else 't1_full_period_estimate',
            dates=deepcopy(sources[component]['dates']), dates_sha256=FULL_DATES_SHA256,
            source_file=deepcopy(source_files[component]), source_group=name,
            parameter_group_sha256=structural_content_hash(groups[name])) for name, component in selection.items()})
    return result


def validate_t1_composite(bundle):
    expected = compose_t1_structural(bundle.get('component_sources', {}))
    if structural_content_hash(bundle) != structural_content_hash(expected):
        raise ValueError('T1 composite differs from its exact group sources')
