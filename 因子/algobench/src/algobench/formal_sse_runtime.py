"""Source-verified XSHG public-340 calibration and runtime binding."""
from copy import deepcopy
import hashlib
import math

from .formal_calibration_scope import CORRECTED344_GROUPS, FULL_DATES_SHA256
from .formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT
from .formal_structural_binding import (
    KERNEL_FIELDS, _validate_structural_group_values, resolve_stock_metadata,
    resolve_stock_structural_scales, structural_content_hash, validate_kernel_bundle,
)
from .formal_sse_calibration import scope_manifest

RUNTIME_SCHEMA = 'sse-public340-runtime-v1'
STRUCTURAL_SCHEMA = 'sse-public340-structural-bundle-v1'


def validate_sse_sources(document):
    from .formal_runtime_corrected344 import _verify_sources
    _verify_sources(document)


def validate_sse_runtime(document, *, timing_only=False, verify_sources=True):
    if (document.get('schema_version') != RUNTIME_SCHEMA
            or document.get('content_sha256') != structural_content_hash(
                {k: v for k, v in document.items() if k != 'content_sha256'})
            or document.get('timing_only') is not timing_only
            or document.get('scope_sha256') != scope_manifest(method_version=3)['content_sha256']):
        raise ValueError('SSE runtime identity or intended use differs')
    kernel, structural = document['kernel_calibration'], document['structural_calibration']
    dates = structural['dates']
    digest = hashlib.sha256(('\n'.join(dates)+'\n').encode()).hexdigest()
    if not timing_only:
        if len(dates) != 601 or digest != FULL_DATES_SHA256:
            raise ValueError('SSE runtime requires the exact 601 dates')
        parameters = validate_kernel_bundle(kernel)
    else:
        parameters = structural['kernel_values_used']
        if structural.get('kernel_estimation_scope') == 'selected_dates':
            scales = kernel.get('scales', {})
            if (structural.get('engineering_kernel_source_sha256') is not None
                    or not 1 <= len(dates) <= 5 or kernel.get('timing_only') is not True
                    or kernel.get('bundle_sha256') != structural_content_hash(
                        {k: v for k, v in kernel.items() if k != 'bundle_sha256'})
                    or structural.get('kernel_source') != document['source_files']['kernel']
                    or set(scales) != set(KERNEL_FIELDS)
                    or set(parameters) != set(KERNEL_FIELDS)
                    or any(not math.isfinite(parameters[k]) or parameters[k] <= 0
                           or parameters[k] != scales[k]['theta'] for k in KERNEL_FIELDS)):
                raise ValueError('bounded two-pass calibration differs from its frozen interval kernel')
        elif not structural.get('engineering_kernel_source_sha256'):
            raise ValueError('timing runtime requires its engineering kernel identity')
    if (not dates or dates != sorted(set(dates)) or kernel['dates'] != dates
            or structural.get('schema_version') != STRUCTURAL_SCHEMA
            or structural.get('scope_sha256') != document['scope_sha256']
            or structural.get('parameter_contracts') != {name: PARAMETER_CONTRACTS[name] for name in CORRECTED344_GROUPS}
            or structural.get('execution_contract') != PARAMETER_EXECUTION_CONTRACT
            or structural.get('labels_or_returns_read') is not False
            or structural.get('calibration_status') != 'complete'
            or structural.get('selected_dates_sha256') != digest
            or parameters != document['parameters']
            or set(structural['parameter_groups']) != set(CORRECTED344_GROUPS)
            or [row['stage'] for row in structural['f40_stages']['stages']] != ['episode','anchor','cost','match_1']):
        raise ValueError('SSE structural provenance or stage coverage differs')
    groups = structural['parameter_groups']
    if any(group.get('calibrated_exchanges') != ['XSHG'] for group in groups.values()):
        raise ValueError('SSE runtime requires eight XSHG calibrated groups')
    _validate_structural_group_values(groups)
    if verify_sources:
        validate_sse_sources(document)
    return dict(bundle=structural, content_sha256=structural_content_hash(structural), timing_only=timing_only)


def build_sse_runtime(kernel, structural, *, source_files, timing_only=False):
    result = dict(schema_version=RUNTIME_SCHEMA, scope_sha256=scope_manifest(method_version=3)['content_sha256'],
        timing_only=timing_only, execution_policy='score_only_frozen_parameters_no_calibration',
        parameters=(deepcopy(structural['kernel_values_used']) if timing_only else
            {name: kernel['scales'][name]['theta'] for name in KERNEL_FIELDS}),
        kernel_calibration=deepcopy(kernel), structural_calibration=deepcopy(structural),
        source_files=deepcopy(source_files))
    result['content_sha256'] = structural_content_hash(result)
    validate_sse_runtime(result, timing_only=timing_only)
    return result


def verify_sse_resolvers(document, members, *, timing_only=False, additional_stock_metadata=None):
    binding = validate_sse_runtime(document, timing_only=timing_only)
    if additional_stock_metadata:
        from .formal_sse_incremental import scoring_binding
        binding = scoring_binding(binding, additional_stock_metadata)
    metadata = binding['bundle']['parameter_groups']['f85_depth_scale']['values']
    checked = 0
    for day, codes in sorted(members.items()):
        for code in sorted(codes):
            if code not in metadata['stock_metadata_history'] and code not in binding.get('additional_stock_metadata', {}):
                raise ValueError('SSE stock metadata history missing: '+code)
            resolve_stock_metadata(binding, code, date=day)
            resolve_stock_structural_scales(binding, code, date=day)
            checked += 1
    return dict(passed=True, stock_days=checked, dates=len(members))
