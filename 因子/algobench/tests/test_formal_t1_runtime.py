from copy import deepcopy
import hashlib
import json

import pytest

from test_formal_calibration_active_groups import corrected_runtime
from algobench.formal_calibration_scope import CORRECTED344_GROUPS, T1_STRUCTURAL_GROUPS
from algobench.formal_pairing import SPECIAL_LANE_SIMILARITY_CONTRACT
from algobench.formal_runtime_corrected344 import (
    build_runtime_parameters_corrected344, scope_identity, T1_RUNTIME_SCHEMA,
    validate_runtime_parameters_corrected344,
)
from algobench.formal_structural_binding import structural_content_hash
from algobench.formal_t1_structural_binding import compose_t1_structural, CORE_GROUPS


def save(path, document):
    path.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


@pytest.fixture
def components(corrected_runtime, tmp_path):
    old, window = corrected_runtime
    core = deepcopy(old['structural_calibration'])
    core.update(schema_version='open5m-structural-calibration-corrected-344-core-bundle-v1',
        parameter_groups={n: core['parameter_groups'][n] for n in CORE_GROUPS})
    refs = dict(core=save(tmp_path/'core.json', core))
    f40 = deepcopy(old['structural_calibration'])
    f40['frozen_core_source'] = deepcopy(refs['core'])
    refs['f40'] = save(tmp_path/'f40.json', f40)
    t1 = deepcopy(old['structural_calibration'])
    t1.update(schema_version='open5m-structural-calibration-t1-bundle-v1',
        parameter_validation_scope='two_t1_structural_groups',
        active_parameter_groups=list(T1_STRUCTURAL_GROUPS), feature_scope_identity=scope_identity(method_version=3),
        parameter_groups={n: t1['parameter_groups'][n] for n in T1_STRUCTURAL_GROUPS},
        parameter_contracts={n: t1['parameter_contracts'][n] for n in T1_STRUCTURAL_GROUPS},
        group_sources={n: t1['group_sources'][n] for n in T1_STRUCTURAL_GROUPS},
        special_lane_similarity_contract=SPECIAL_LANE_SIMILARITY_CONTRACT,
        weighting_contract='equal_event_then_stock_day_then_selected_date',
        quantile_contract='right_continuous_exact_generalized_inverse_ties_merged',
        input_receipt_sha256_by_date={day:'b'*64 for day in t1['dates']},
        daily_universe_hashes={day:'c'*64 for day in t1['dates']})
    t1['parameter_groups']['f31_bottleneck_threshold']['values']['tau_hc'] = .45
    t1['parameter_groups']['lambda42']['values']['lambda42'] = .35
    refs['t1'] = save(tmp_path/'t1.json', t1)
    return old, window, refs, dict(core=core, f40=f40, t1=t1)


def build(components, tmp_path):
    old, window, refs, sources = components
    structural = compose_t1_structural(refs)
    structural_ref = save(tmp_path/'composite.json', structural)
    runtime = build_runtime_parameters_corrected344(old['kernel_calibration'], structural,
        window_spec=window, source_files=dict(kernel=old['source_files']['kernel'], structural=structural_ref))
    return runtime, window


def test_t1_runtime_preserves_six_groups_and_enters_formal_consumers(components, tmp_path):
    from algobench.formal_runtime_v2 import current_replay_parameter_binding, validate_runtime_document
    from algobench.formal_structural_binding import validate_structural_binding, resolve_stock_structural_scales
    from algobench.formal_engine import PreregisterCatalog, load_frozen_gate_bundle
    from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE, CURRENT_METHOD_REGISTRY
    runtime, window = build(components, tmp_path)
    old = components[0]
    assert runtime['schema_version'] == T1_RUNTIME_SCHEMA
    assert runtime['parameters'] == old['parameters']
    groups = runtime['structural_calibration']['parameter_groups']
    for name in set(CORRECTED344_GROUPS) - set(T1_STRUCTURAL_GROUPS):
        assert structural_content_hash(groups[name]) == structural_content_hash(old['structural_calibration']['parameter_groups'][name])
    assert groups['f31_bottleneck_threshold']['values']['tau_hc'] == .45
    assert groups['lambda42']['values']['lambda42'] == .35
    assert validate_runtime_document(runtime, window_spec=window).pair_horizon_seconds == 3.11
    binding = validate_structural_binding(runtime['structural_calibration'])
    assert resolve_stock_structural_scales(binding, '300999')['lambda_rv'] == .1
    assert current_replay_parameter_binding(runtime)['feature_scope_identity'] == scope_identity(method_version=3)
    path = tmp_path/'runtime.json'; save(path, runtime)
    catalog = PreregisterCatalog.from_path(CURRENT_METHOD_REGISTRY, frozen_parameters_path=path,
        feature_manifest_path=CURRENT_METHOD_SCOPE, window_spec=window)
    assert len(catalog.count_proxy_registry.factor_ids) == 272
    assert load_frozen_gate_bundle(path, window_spec=window).gate.pair_horizon_seconds == 3.11


@pytest.mark.parametrize('fault', ['scope', 'group', 'contract', 'dates', 'kernel', 'input', 'core'])
def test_source_contract_changes_are_rejected(components, tmp_path, fault):
    _, _, refs, sources = components
    doc = sources['t1']
    if fault == 'scope': doc['feature_scope_identity'] = scope_identity()
    if fault == 'group': doc['active_parameter_groups'] = list(CORRECTED344_GROUPS)
    if fault == 'contract': doc['special_lane_similarity_contract'] = 'other'
    if fault == 'dates': doc['daily_replay_receipts'].pop(doc['dates'][0])
    if fault == 'kernel': doc['kernel_source']['sha256'] = 'd'*64
    if fault == 'input': doc['input_receipt_sha256_by_date'].pop(doc['dates'][0])
    if fault == 'core':
        sources['core']['parameter_groups']['lambda_RV']['values']['lambda_RV'] = .9
        refs['core'] = save(tmp_path/'core-changed.json', sources['core'])
    refs['t1'] = save(tmp_path/'t1-changed.json', doc)
    with pytest.raises(ValueError): compose_t1_structural(refs)


def test_source_bytes_are_verified_and_copied_groups_cannot_be_overridden(components, tmp_path):
    runtime, window = build(components, tmp_path)
    runtime['structural_calibration']['parameter_groups']['lambda_RV']['values']['lambda_RV'] = .2
    runtime['source_files']['structural'] = save(tmp_path/'changed.json', runtime['structural_calibration'])
    runtime['structural_calibration_content_sha256'] = structural_content_hash(runtime['structural_calibration'])
    runtime['bundle_content_sha256'] = structural_content_hash({k:v for k,v in runtime.items() if k!='bundle_content_sha256'})
    with pytest.raises(ValueError, match='exact group sources'):
        validate_runtime_parameters_corrected344(runtime, window_spec=window)
    path = tmp_path/'t1.json'; path.write_bytes(path.read_bytes()+b' ')
    with pytest.raises(ValueError, match='source file content'):
        compose_t1_structural(components[2])


def test_existing_runtime_command_publishes_v3_conformance(components, tmp_path):
    import build_open5m_runtime_parameters as command
    structural = compose_t1_structural(components[2])
    root = tmp_path/'delivery'; root.mkdir()
    save(root/'calibration_bundle.json', structural)
    output = root/'runtime_parameters.json'
    assert command.main(['--kernel-bundle', components[0]['source_files']['kernel']['path'],
        '--structural-root', str(root), '--output', str(output)]) == 0
    runtime = json.loads(output.read_text(encoding='utf-8'))
    conformance = json.loads((root/'parameter_conformance.json').read_text(encoding='utf-8'))
    assert runtime['schema_version'] == T1_RUNTIME_SCHEMA
    assert conformance['passed']
    assert conformance['runtime_content_sha256'] == runtime['bundle_content_sha256']
