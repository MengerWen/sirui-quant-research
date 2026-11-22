"""Full-period corrected-replay parameters for the 344 candidate scope."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
import re
from collections import OrderedDict
from threading import RLock

from .formal_calibration_scope import CORRECTED344_GROUPS, FULL_DATES_SHA256
from .formal_corrected344_manifest import load_corrected344_manifest
from .formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT
from .formal_structural_binding import (
    _validate_structural_group_values, structural_content_hash, validate_kernel_bundle,
)
from .replay_options import (
    DEFAULT_REPLAY_OPTIONS, ReplayOptions, CUTOFF_REPLAY,
    NATIVE_REPLAY, NATIVE_SSE_REPLAY, OBSERVABLE_REPLAY,
)

RUNTIME_SCHEMA = "formal_open5m_runtime_parameters_corrected_344_v1"
STRUCTURAL_SCHEMA = "open5m-structural-calibration-corrected-344-bundle-v1"
T1_RUNTIME_SCHEMA = "formal_open5m_runtime_parameters_corrected_344_v2"
T1_STRUCTURAL_SCHEMA = "open5m-structural-calibration-corrected-344-bundle-v2"
RUNTIME_SCHEMAS = (RUNTIME_SCHEMA, T1_RUNTIME_SCHEMA)
BOUNDED_KERNEL_SCHEMA = "open5m-xshe-bounded-kernel-v1"
BOUNDED_STRUCTURAL_SCHEMA = "open5m-xshe-bounded-structural-v1"
BOUNDED_RUNTIME_SCHEMA = "open5m-xshe-bounded-runtime-v1"
BOUNDED_EVALUATION = "bounded_interval_observational"
_VALIDATED_RUNTIME = OrderedDict()
_VALIDATION_LOCK = RLock()
_SOURCE_TRACE = ContextVar('corrected344_validation_source_trace', default=None)


def scope_identity(*, method_version=1):
    from .formal_corrected344_manifest import CURRENT_METHOD_SCOPE
    if method_version not in (1, 3):
        raise ValueError('unsupported corrected 344 runtime scope')
    scope = load_corrected344_manifest(CURRENT_METHOD_SCOPE) if method_version == 3 else load_corrected344_manifest()
    return {key: scope[key] for key in ("content_sha256", "feature_manifest_sha256", "dependency_inventory_sha256")}


def validate_full_dates(dates):
    if (not isinstance(dates, list) or len(dates) != 601 or dates != sorted(set(dates))
            or hashlib.sha256(("\n".join(dates) + "\n").encode()).hexdigest() != FULL_DATES_SHA256):
        raise ValueError("corrected 344 requires the exact full 601-date inventory")


def validate_trial_dates(dates, calendar):
    validate_full_dates(calendar)
    if not isinstance(dates, list) or not 1 <= len(dates) <= 5 or dates[0] not in calendar:
        raise ValueError("bounded kernel fit requires one to five consecutive formal dates")
    index = calendar.index(dates[0])
    if dates != calendar[index:index + len(dates)]:
        raise ValueError("bounded kernel fit requires consecutive formal dates")


def validate_bounded_kernel(bundle):
    from .formal_structural_binding import kernel_scale_values
    if (bundle.get("schema_version") != BOUNDED_KERNEL_SCHEMA or bundle.get("timing_only") is not True
            or bundle.get("bundle_sha256") != structural_content_hash({k:v for k,v in bundle.items() if k != "bundle_sha256"})):
        raise ValueError("invalid bounded kernel identity")
    dates = bundle.get("dates")
    validate_trial_dates(dates, bundle.get("full_calendar"))
    _validate_replay_receipts(bundle, dates, None, BOUNDED_EVALUATION)
    return kernel_scale_values(bundle)


def validate_trial_cohort(kernel, dates, date_file_sha256):
    validate_bounded_kernel(kernel)
    expected = hashlib.sha256(("\n".join(dates) + "\n").encode()).hexdigest()
    if kernel["dates"] != list(dates) or date_file_sha256 != expected:
        raise ValueError("structural interval must match the exact dates of its frozen kernel")


def validate_replay_receipts(bundle, *, expected_scope=None):
    dates = bundle.get("dates")
    validate_full_dates(dates)
    _validate_replay_receipts(bundle, dates, expected_scope, "full_period_observational")


def _validate_replay_receipts(bundle, dates, expected_scope, evaluation_kind):
    receipts = bundle.get("daily_replay_receipts", {})
    science = bundle.get("scientific_code", {})
    if (science.get("schema_version") != "open5m-calibration-scientific-code-v1"
            or not science.get("files") or science.get("content_sha256") != structural_content_hash(
                {k: v for k, v in science.items() if k != "content_sha256"})):
        raise ValueError("corrected 344 scientific code identity is missing or invalid")
    options = ReplayOptions(bundle.get('replay_options', {}).get('version', DEFAULT_REPLAY_OPTIONS.version), True)
    if options.version not in (DEFAULT_REPLAY_OPTIONS.version, CUTOFF_REPLAY):
        raise ValueError('corrected 344 replay version is not admitted')
    frozen_scope = scope_identity() if expected_scope is None else expected_scope
    from .formal_calibration_source_gaps import bundle_source_registry, match_source_gap, IDENTITY_FIELDS
    registry = bundle_source_registry(bundle)
    trace = _SOURCE_TRACE.get()
    if trace is not None and registry is not None:
        trace['compatibility'][registry['path']] = registry['sha256']
    declaration = None
    if bundle.get('compatibility_declaration_sha256'):
        from .formal_calibration_lineage import REPO
        from .formal_calibration_compatibility import load_compatibility_declaration
        reference = bundle.get('compatibility_declaration')
        if reference and reference.get('sha256') != bundle['compatibility_declaration_sha256']:
            raise ValueError('corrected 344 compatibility reference SHA-256 differs')
        path = (reference['path'] if reference else
            REPO / '因子/algobench/configs/open5m_calibration_compatibility_s1_v7_20261022.json')
        declaration = load_compatibility_declaration(path,
            bundle['compatibility_declaration_sha256'])
        trace = _SOURCE_TRACE.get()
        if trace is not None:
            trace['compatibility'][declaration['path']] = declaration['sha256']
            for pair in declaration['document']['pairs']:
                for evidence in pair['proofs'].values():
                    location = Path(evidence['path'])
                    trace['compatibility'][str(location if location.is_absolute() else REPO / location)] = evidence['sha256']
    if (bundle.get("replay_options") != options.metadata()
            or bundle.get("feature_scope_identity") != frozen_scope
            or bundle.get("input_policy", {}).get("labels_or_returns_read") is not False
            or bundle.get("evaluation_kind") != evaluation_kind
            or set(receipts) != set(dates)):
        raise ValueError("corrected 344 requires current replay worker provenance and feature scope")
    for day, receipt in receipts.items():
        source_science = receipt.get('scientific_code_sha256')
        source_options = options
        source_metadata = source_options.metadata()
        if source_science != science['content_sha256']:
            pairs = [] if declaration is None else [row for row in declaration['document']['pairs']
                if row['source_scientific_code_sha256'] == source_science
                and row['target_scientific_code_sha256'] == science['content_sha256']
                and row['feature_scope_identity'] == frozen_scope]
            if (len(pairs) != 1 or receipt.get('target_scientific_code_sha256') != science['content_sha256']
                    or receipt.get('compatibility_declaration_sha256') != declaration['sha256']):
                raise ValueError(f'corrected 344 scientific identity transition is undeclared: {day}')
            pair = pairs[0]
            source_metadata = pair.get('source_replay_options', DEFAULT_REPLAY_OPTIONS.metadata())
            source_options = ReplayOptions(source_metadata.get('version'), True)
            expected_source_metadata = source_options.metadata()
            historical_markets = dict(XSHE=OBSERVABLE_REPLAY, XSHG=NATIVE_SSE_REPLAY)
            if (source_options.version == NATIVE_REPLAY
                    and source_metadata.get('market_contracts') == historical_markets):
                # 历史声明绑定当时的沪市默认值；本批来源仍按深市解析核对。
                expected_source_metadata['market_contracts'] = historical_markets
            if (expected_source_metadata != source_metadata
                    or pair.get('target_replay_options', options.metadata()) != options.metadata()):
                raise ValueError(f'corrected 344 declared replay options differ: {day}')
            if 'source_calculation_contract_hash' in pair:
                from .formal_calibration_compatibility import require_declared_compatibility
                require_declared_compatibility(declaration, source_science, science['content_sha256'],
                    config_hash=bundle.get('config_hash'), feature_scope_identity=frozen_scope,
                    source_calculation_contract_hash=receipt.get('source_calculation_contract_hash'),
                    target_calculation_contract_hash=bundle.get('calculation_contract_hash'))
                if (receipt.get('config_hash') != bundle.get('config_hash')
                        or receipt.get('target_calculation_contract_hash') != bundle.get('calculation_contract_hash')):
                    raise ValueError(f'corrected 344 structural calculation contract differs: {day}')
        gaps = receipt.get('data_source_gaps', [])
        if (len(gaps) != receipt.get('data_source_gap_stock_days', 0)
                or (gaps and (registry is None or receipt.get('source_gap_registry_sha256') != registry['sha256']))
                or any(row.get('date') != day or match_source_gap(registry,
                    **{key: row.get(key) for key in IDENTITY_FIELDS}) != row for row in gaps)):
            raise ValueError(f'corrected 344 source gap coverage differs: {day}')
        if (receipt.get("replay_options") != source_metadata
                or receipt.get("resolved_replay_options") != source_options.resolve(is_sse=False).metadata()
                or not re.fullmatch(r"[0-9a-f]{64}", receipt.get("worker_lineage_sha256", ""))
                or receipt.get("evidence_stock_days", 0) <= 0
                or receipt.get("expected_stock_days") != receipt["evidence_stock_days"] + len(receipt.get("no_evidence_codes", [])) + len(gaps)
                or receipt.get("rejected_stock_days", 0) != 0):
            raise ValueError(f"corrected 344 worker coverage or replay provenance differs: {day}")
        if options.cutoff_truncation is not None:
            blocks, quantity = receipt.get('cutoff_truncated_blocks', 0), receipt.get('cutoff_unpublished_quantity', 0)
            if (type(blocks) is not int or type(quantity) is not int or blocks < 0 or quantity < 0
                    or ((blocks or quantity) and (day != '2025-09-02' or blocks != 1 or quantity != 3400))):
                raise ValueError(f'corrected 344 cutoff accounting differs: {day}')
    if options.cutoff_truncation is not None:
        for name in ('cutoff_truncated_blocks', 'cutoff_unpublished_quantity', 'data_source_gap_stock_days'):
            if bundle.get(name, 0) != sum(row.get(name, 0) for row in receipts.values()):
                raise ValueError(f'corrected 344 full-period accounting differs: {name}')
    if bundle.get("unresolved_data_rejections"):
        raise ValueError("corrected 344 calibration has unresolved data rejections")


def corrected344_structural_binding(bundle):
    if bundle.get('schema_version') == T1_STRUCTURAL_SCHEMA:
        from .formal_t1_structural_binding import validate_t1_composite
        validate_t1_composite(bundle)
        return dict(bundle=deepcopy(bundle), content_sha256=structural_content_hash(bundle), benchmark_only=False)
    if bundle.get("schema_version") != STRUCTURAL_SCHEMA:
        raise ValueError("corrected 344 requires exactly eight active structural groups")
    validate_replay_receipts(bundle)
    return _eight_group_binding(bundle, 601, FULL_DATES_SHA256, "full_period_observational",
                               "corrected_replay_full_period_estimate")


# Signed 601-day inputs for the Shenzhen corrected-344 v7 fixed-stage timing contract.
FIXED_V7_KERNEL_SHA = "3a34afb0fc9303580e6b1a915539552093c316925e202f90b533b0ebe508dbac"
FIXED_V7_STAGES_SHA = "554196d6adb0ca63ea75ec69aaa73d391ae2a71cb8c77b24d692200985b6c26f"
FIXED_V7_STAGE_CONTENT = "69c8d4fb76e8e45f1a82adb697f933a40346366a7a6ab87713b7067eb1193e98"


def fixed_v7_stage_sources(root):
    root = Path(root).resolve()
    return {"kernel": {"path": str(root / "FROZEN_KERNEL_SCALE_BUNDLE.json"), "sha256": FIXED_V7_KERNEL_SHA},
            "stages": {"path": str(root / "f40_stages.json"), "sha256": FIXED_V7_STAGES_SHA}}


def read_fixed_v7_stages(sources, dates):
    if (len(dates) != 1 or set(sources) != {"kernel", "stages"}
            or sources["kernel"].get("sha256") != FIXED_V7_KERNEL_SHA
            or sources["stages"].get("sha256") != FIXED_V7_STAGES_SHA):
        raise ValueError("fixed-stage timing requires one day and the signed v7 inputs")
    kernel = read_verified_parameter_source(sources["kernel"])
    stages = read_verified_parameter_source(sources["stages"])
    validate_kernel_bundle(kernel)
    if (stages.get("content_sha256") != FIXED_V7_STAGE_CONTENT or stages["dates"] != kernel["dates"]
            or len(stages["dates"]) != 601 or dates[0] not in stages["dates"]):
        raise ValueError("fixed-stage upstream dates or F40 identity differ")
    return stages


def bounded_structural_binding(bundle, kernel):
    if bundle.get("schema_version") != BOUNDED_STRUCTURAL_SCHEMA or bundle.get("timing_only") is not True:
        raise ValueError("bounded structural calibration requires its trial schema")
    dates, digest = bundle.get("dates"), bundle.get("selected_dates_sha256")
    if dates != kernel.get("dates"):
        raise ValueError("bounded structural and kernel dates differ")
    validate_trial_cohort(kernel, dates, digest)
    _validate_replay_receipts(bundle, dates, None, BOUNDED_EVALUATION)
    source = bundle.get("kernel_source") or {}
    fixed = bundle.get("fixed_stage_sources")
    if fixed is not None:
        read_fixed_v7_stages(fixed, dates)
        if source != fixed["kernel"] or bundle.get("fixed_stage_inputs_sha256") != FIXED_V7_STAGE_CONTENT:
            raise ValueError("structural calibration fixed-stage inputs differ")
    elif source.get("timing_only") is not True or read_verified_parameter_source(source) != kernel:
        raise ValueError("structural calibration used a different bounded kernel")
    return _eight_group_binding(bundle, len(dates), digest, BOUNDED_EVALUATION, "corrected_replay_interval_estimate")


def _eight_group_binding(bundle, count, digest, evaluation, group_source):
    groups = bundle.get("parameter_groups", {})
    if (set(groups) != set(CORRECTED344_GROUPS)
            or bundle.get("active_parameter_groups") != list(CORRECTED344_GROUPS)):
        raise ValueError("corrected 344 requires exactly eight active structural groups")
    if (bundle.get("selected_date_count") != count or bundle.get("selected_dates_sha256") != digest
            or bundle.get("calibration_status") != "complete" or not bundle.get("f40_staged_content_sha256")
            or bundle.get("factor_bank_parameter_conformance") is not True or not bundle.get("kernel_source")
            or bundle.get("input_policy", {}).get("labels_or_returns_read") is not False
            or groups["f40_matching_gates"]["values"].get("merge_rounds") != 1
            or bundle.get("evaluation_kind") != evaluation):
        raise ValueError("corrected 344 structural calibration is incomplete")
    if (bundle.get("parameter_contracts") != {name: PARAMETER_CONTRACTS[name] for name in CORRECTED344_GROUPS}
            or bundle.get("execution_contract") != PARAMETER_EXECUTION_CONTRACT):
        raise ValueError("corrected 344 structural mathematical contract differs")
    sources = bundle.get("group_sources", {})
    if set(sources) != set(CORRECTED344_GROUPS):
        raise ValueError("corrected 344 active group sources are incomplete")
    for name, source in sources.items():
        if (source.get("source") != group_source
                or source.get("dates") != bundle["dates"] or source.get("dates_sha256") != digest
                or not groups[name].get("sample_quality")):
            raise ValueError(f"corrected 344 active group source or support is invalid: {name}")
    _validate_structural_group_values(groups)
    return dict(bundle=deepcopy(bundle), content_sha256=structural_content_hash(bundle), benchmark_only=evaluation == BOUNDED_EVALUATION)


_LOCAL_PARAMETER_SOURCES = ContextVar('corrected344_local_parameter_sources',default=None)


@contextmanager
def local_parameter_sources(paths):
    """Read byte-identical parameter sources locally while retaining the original runtime identity."""
    resolved = {str(sha):Path(path).resolve() for sha,path in paths.items()}
    token = _LOCAL_PARAMETER_SOURCES.set(resolved)
    try:
        yield
    finally:
        _LOCAL_PARAMETER_SOURCES.reset(token)


def read_verified_parameter_source(source):
    from .artifact_io import ObjectPublication
    local = _LOCAL_PARAMETER_SOURCES.get() or {}
    path = Path(local.get(source['sha256'], source['path']))
    trace = _SOURCE_TRACE.get()
    if trace is not None:
        trace['sources'][(source['path'], source['sha256'])] = dict(source)
    publication = ObjectPublication.for_path(path)
    if publication is not None:
        document, digest = publication.read_json(path, with_sha256=True)
        if digest != source.get('sha256'):
            raise ValueError('corrected 344 source file content differs')
        return document
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != source.get('sha256'):
        raise ValueError('corrected 344 source file content differs')
    return json.loads(raw)


def _verify_sources(document):
    sources = document.get("source_files", {})
    if set(sources) != {"kernel", "structural"}:
        raise ValueError("corrected 344 requires both exact source files")
    for name, component in (("kernel", "kernel_calibration"), ("structural", "structural_calibration")):
        source = sources[name]
        if read_verified_parameter_source(source) != document.get(component):
            raise ValueError(f"corrected 344 source file content differs: {name}")


def validate_runtime_parameters_corrected344(document, *, window_spec=None):
    """Reuse a validated immutable content identity after rechecking its file sources."""
    digest = structural_content_hash(document)
    scope = structural_content_hash((scope_identity(), scope_identity(method_version=3)))
    window = None if window_spec is None else (
        window_spec.window_id, window_spec.output_token, window_spec.spec_hash)
    key = digest, scope, window
    with _VALIDATION_LOCK:
        cached = _VALIDATED_RUNTIME.get(key)
    if cached is not None:
        gate, dependencies, compatibility = cached
        for source in dependencies:
            read_verified_parameter_source(source)
        for path, expected in compatibility:
            if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
                raise ValueError('corrected 344 compatibility source file content differs')
        with _VALIDATION_LOCK:
            if key in _VALIDATED_RUNTIME:
                _VALIDATED_RUNTIME.move_to_end(key)
        return gate
    trace = dict(sources={}, compatibility={})
    token = _SOURCE_TRACE.set(trace)
    try:
        gate = _validate_runtime_parameters_corrected344(document, window_spec=window_spec)
    finally:
        _SOURCE_TRACE.reset(token)
    entry = gate, tuple(trace['sources'].values()), tuple(trace['compatibility'].items())
    with _VALIDATION_LOCK:
        _VALIDATED_RUNTIME[key] = entry
        while len(_VALIDATED_RUNTIME) > 8:
            _VALIDATED_RUNTIME.popitem(last=False)
    return gate


def validate_bounded_runtime(document, *, window_spec=None):
    return _validate_runtime_parameters_corrected344(document, window_spec=window_spec, bounded=True)


def _validate_runtime_parameters_corrected344(document, *, window_spec=None, bounded=False):
    from .formal_candidate_gates import CandidateGateConfig
    t1 = document.get('schema_version') == T1_RUNTIME_SCHEMA
    admitted_schemas = (BOUNDED_RUNTIME_SCHEMA,) if bounded else RUNTIME_SCHEMAS
    if bounded and document.get("timing_only") is not True:
        raise ValueError("bounded runtime requires its trial identity")
    if (document.get("schema_version") not in admitted_schemas
            or document.get("bundle_content_sha256") != structural_content_hash({k: v for k, v in document.items() if k != "bundle_content_sha256"})):
        raise ValueError("corrected 344 runtime schema or content hash differs")
    if "kernel_parameter_table" in document or document.get("feature_scope_identity") != scope_identity(method_version=3 if t1 else 1):
        raise ValueError("corrected 344 requires global shared kernels and the frozen feature scope")
    _verify_sources(document)
    kernel = document["kernel_calibration"]
    policy = dict(sequence="seq_both", sequence_pooling="shared", pair_candidate_window_nanoseconds=3_110_000_000,
                  pair_candidate_window_events=None, wall_boundary="inclusive", quantity_gate_fraction=.1,
                  ordinary_price_hard_gate=False)
    estimator = dict(levels=["stock_day", "date", "full_period"], positive_distance_only=True,
                     kernel="exp(-d/theta)", p=1, anchor_weight=.5)
    if (kernel.get("candidate_policy") != policy or kernel.get("estimator") != estimator
            or any(key in kernel for key in ("kernel_parameter_table", "parameter_table", "stock_day_kernel_table"))):
        raise ValueError("corrected 344 global kernel scientific contract differs")
    if bounded:
        parameters = validate_bounded_kernel(kernel)
    else:
        parameters = validate_kernel_bundle(kernel)
        validate_replay_receipts(kernel)
    if parameters != document.get("parameters"):
        raise ValueError("corrected 344 global kernels differ from their source")
    structural = document["structural_calibration"]
    if bounded:
        binding = bounded_structural_binding(structural, kernel)
        expected_schema = BOUNDED_STRUCTURAL_SCHEMA
    else:
        binding = corrected344_structural_binding(structural)
        expected_schema = T1_STRUCTURAL_SCHEMA if t1 else STRUCTURAL_SCHEMA
    if binding['bundle'].get('schema_version') != expected_schema:
        raise ValueError('corrected 344 runtime and structural schemas differ')
    if t1:
        from .formal_pairing import SPECIAL_LANE_SIMILARITY_CONTRACT
        if document.get('special_lane_similarity_contract') != SPECIAL_LANE_SIMILARITY_CONTRACT:
            raise ValueError('corrected 344 runtime T1 contract differs')
    if binding['bundle']['replay_options'] != kernel['replay_options']:
        raise ValueError('corrected 344 kernel and structural replay versions differ')
    observed_kernel_sha = (FIXED_V7_KERNEL_SHA if bounded and "fixed_stage_sources" in structural
                           else document["source_files"]["kernel"]["sha256"])
    if (binding["content_sha256"] != document.get("structural_calibration_content_sha256")
            or binding["bundle"]["kernel_source"].get("sha256") != observed_kernel_sha):
        raise ValueError("corrected 344 structural or upstream kernel identity differs")
    calibration = document.get("calibration", {})
    count = len(kernel["dates"]) if bounded else 601
    evaluation = BOUNDED_EVALUATION if bounded else "full_period_observational"
    if (calibration.get("return_labels_read") is not False or calibration.get("kernel_date_count") != count
            or calibration.get("structural_date_count") != count
            or calibration.get("evaluation_kind") != evaluation
            or document.get("execution_policy") != "score_only_frozen_parameters_no_calibration"):
        raise ValueError("corrected 344 runtime calibration scope differs")
    if window_spec is not None:
        expected = dict(factor_window_id=window_spec.window_id, factor_window_token=window_spec.output_token,
                        factor_window_spec_hash=window_spec.spec_hash)
        if window_spec.window_id != "open5m_v1" or any(calibration.get(k) != v for k, v in expected.items()):
            raise ValueError("corrected 344 runtime window differs")
    gate = CandidateGateConfig(pair_horizon_seconds=3.11, quantity_gate_fraction=.1, response_lookback_seconds=3.11)
    if document.get("candidate_gate_config_hash") != gate.config_hash:
        raise ValueError("corrected 344 candidate gate differs")
    return gate


def build_runtime_parameters_corrected344(kernel, structural, *, window_spec, source_files, bounded=False):
    from .formal_candidate_gates import CandidateGateConfig
    gate = CandidateGateConfig(pair_horizon_seconds=3.11, quantity_gate_fraction=.1, response_lookback_seconds=3.11)
    t1 = structural.get('schema_version') == T1_STRUCTURAL_SCHEMA
    schema = BOUNDED_RUNTIME_SCHEMA if bounded else (T1_RUNTIME_SCHEMA if t1 else RUNTIME_SCHEMA)
    parameters = validate_bounded_kernel(kernel) if bounded else validate_kernel_bundle(kernel)
    result = dict(schema_version=schema, parameters=parameters,
        kernel_calibration=deepcopy(kernel), structural_calibration=deepcopy(structural),
        structural_calibration_content_sha256=structural_content_hash(structural),
        feature_scope_identity=scope_identity(method_version=3 if t1 else 1), source_files=deepcopy(source_files),
        candidate_gate_config_hash=gate.config_hash, execution_policy="score_only_frozen_parameters_no_calibration",
        calibration=dict(factor_window_id=window_spec.window_id, factor_window_token=window_spec.output_token,
            factor_window_spec_hash=window_spec.spec_hash, return_labels_read=False, kernel_date_count=len(kernel["dates"]),
            structural_date_count=len(structural["dates"]), evaluation_kind=BOUNDED_EVALUATION if bounded else "full_period_observational"))
    if bounded:
        result["timing_only"] = True
    if t1:
        from .formal_pairing import SPECIAL_LANE_SIMILARITY_CONTRACT
        result['special_lane_similarity_contract'] = SPECIAL_LANE_SIMILARITY_CONTRACT
    result["bundle_content_sha256"] = structural_content_hash(result)
    validate = validate_bounded_runtime if bounded else validate_runtime_parameters_corrected344
    validate(result, window_spec=window_spec)
    return result
