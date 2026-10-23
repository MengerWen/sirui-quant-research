import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "因子/algobench/tests"))
from test_formal_calibration_active_groups import corrected_runtime
from test_calibration_source_gaps import registry as synthetic_registry
from test_run_open5m_real_data_calibration import _payload
from algobench.formal_calibration_source_gaps import (
    classify_source_failure, calibration_replay_context, load_source_gap_registry, match_source_gap, IDENTITY_FIELDS)
from algobench.formal_calibration_scope import CORRECTED344_GROUPS, PARAMETER_SUPPORTS
from algobench.formal_calibration_lineage import observed_replay_lineage
from algobench.formal_runtime_corrected344 import scope_identity, validate_replay_receipts
from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY
from algobench.formal_real_data_calibration import StructuralCalibrationConsumer
from snapshot.scheduler import CodeDayInput

V7 = ReplayOptions(CUTOFF_REPLAY, True)
REGISTRY_PATH = REPO / "因子/algobench/configs/open5m_calibration_source_gaps_v1.json"
REGISTRY_SHA = "3a31a88cc7e08a9b716966e77653c4bdb8b239686aac3014b2549a7c4273bd44"


def known_registry():
    registry = load_source_gap_registry(REGISTRY_PATH, REGISTRY_SHA)
    row = registry['document']['entries'][0]
    return registry, match_source_gap(registry, **{k: row[k] for k in IDENTITY_FIELDS})


def test_failure_uses_same_canonical_source_as_kernel(tmp_path):
    registry, row, frames = synthetic_registry(tmp_path)
    item = CodeDayInput(date=row['date'], code=row['code'], order=frames[0], trade=frames[1], cancel=frames[2])
    gap = classify_source_failure(item, ValueError(row['rejection_reason']), registry)
    assert gap['source_identity'] == row['source_identity']
    with pytest.raises(ValueError, match='different failure'):
        classify_source_failure(item, ValueError('different failure'), registry)


def test_structural_gap_returns_complete_population_member_without_supports(tmp_path, monkeypatch):
    registry, row, frames = synthetic_registry(tmp_path)
    item = CodeDayInput(date=row['date'], code=row['code'], order=frames[0], trade=frames[1], cancel=frames[2])
    def reject(self, item):
        raise ValueError(row['rejection_reason'])
    monkeypatch.setattr(StructuralCalibrationConsumer, '_consume', reject)
    monkeypatch.setattr(StructuralCalibrationConsumer, '_replay_context', lambda self: (V7, registry))
    consumer = StructuralCalibrationConsumer(cfg=SimpleNamespace(), window_spec=None, metadata_by_code={}, active_groups=CORRECTED344_GROUPS)
    payload = consumer(item).payload
    assert payload['status'] == 'data_source_gap_unavailable'
    assert 'supports' not in payload and payload['f40_source'] is None
    assert payload['calibration_lineage']['status'] == 'data_source_gap'


def test_structural_reducer_counts_gap_separately_from_no_evidence():
    import run_open5m_real_data_calibration as runner
    registry, gap = known_registry()
    normal = _payload('000001', 2.)
    normal['supports'] = {name: value for name, value in normal['supports'].items()
                          if name in {s for g in CORRECTED344_GROUPS for s in PARAMETER_SUPPORTS[g]}}
    normal['grouped_supports'].pop('z12.bid_top5_depth', None)
    normal['grouped_supports'].pop('z12.ask_top5_depth', None)
    frame = pd.DataFrame()
    frame.attrs.update(replay_options=V7.metadata(), trade_price_source='execution-v1',
        cutoff_truncation_diagnostics=dict(contract=V7.cutoff_truncation, blocks=0, quantity=0))
    normal['calibration_lineage'] = dict(**observed_replay_lineage(frame, replay_options=V7),
        feature_scope_identity=scope_identity(), active_groups=list(CORRECTED344_GROUPS))
    unavailable = dict(code=gap['code'], status='data_source_gap_unavailable', source_gap=gap,
        calibration_lineage=dict(status='data_source_gap', source_gap=gap,
            scientific_code_sha256=normal['calibration_lineage']['scientific_code_sha256'],
            feature_scope_identity=scope_identity()))
    pack = runner.merge_worker_payloads([normal, unavailable], day='2026-06-30',
        identity=dict(business_revision='a'*40), expected_stock_days=3, no_evidence_codes=['000002'],
        active_groups=CORRECTED344_GROUPS, feature_scope_identity=scope_identity(),
        replay_options=V7, source_gap_registry=registry)
    assert pack['evidence_stock_day_count'] == 1
    assert pack['data_source_gap_stock_days'] == 1 and pack['no_evidence_codes'] == ['000002']
    assert pack['calibration_lineage']['worker_count'] == 2
    assert pack['calibration_lineage']['observed_worker_count'] == 1
    for run in pack['supports'].values():
        np.testing.assert_array_equal(run.values, [2.])
        np.testing.assert_array_equal(run.weights, [1.])


def v7_bundle(corrected_runtime):
    bundle = deepcopy(corrected_runtime[0]['kernel_calibration'])
    registry, gap = known_registry()
    bundle['replay_options'] = V7.metadata()
    for row in bundle['daily_replay_receipts'].values():
        row.update(replay_options=V7.metadata(), resolved_replay_options=V7.metadata(),
            cutoff_truncated_blocks=0, cutoff_unpublished_quantity=0)
    bundle['daily_replay_receipts']['2025-09-02'].update(cutoff_truncated_blocks=1, cutoff_unpublished_quantity=3400)
    bundle['daily_replay_receipts']['2026-06-30'].update(expected_stock_days=2,
        data_source_gap_stock_days=1, data_source_gaps=[gap], source_gap_registry_sha256=registry['sha256'])
    bundle.update(cutoff_truncated_blocks=1, cutoff_unpublished_quantity=3400,
        data_source_gap_stock_days=1, source_gap_registry_sha256=registry['sha256'])
    return bundle


def test_full_bundle_preserves_v7_gap_and_cutoff_coverage(corrected_runtime):
    bundle = v7_bundle(corrected_runtime)
    validate_replay_receipts(bundle)
    bundle['daily_replay_receipts']['2026-06-30']['data_source_gaps'][0]['source_identity'] = 'f'*64
    with pytest.raises(ValueError, match='source gap'):
        validate_replay_receipts(bundle)


def test_full_bundle_requires_exact_identity_declaration(corrected_runtime, monkeypatch):
    from algobench.replay_options import DEFAULT_REPLAY_OPTIONS
    import algobench.formal_calibration_compatibility as module
    bundle = v7_bundle(corrected_runtime)
    source = 'b'*64
    target = bundle['scientific_code']['content_sha256']
    day = bundle['dates'][0]
    row = bundle['daily_replay_receipts'][day]
    row.update(scientific_code_sha256=source, target_scientific_code_sha256=target,
        compatibility_declaration_sha256='d'*64, replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
        resolved_replay_options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata())
    with pytest.raises(ValueError, match='undeclared'):
        validate_replay_receipts(bundle)
    bundle['compatibility_declaration_sha256'] = 'd'*64
    declaration = dict(sha256='d'*64, document=dict(pairs=[dict(source_scientific_code_sha256=source,
        target_scientific_code_sha256=target, feature_scope_identity=scope_identity())]))
    monkeypatch.setattr(module, 'load_compatibility_declaration', lambda *args: declaration)
    validate_replay_receipts(bundle)
    row['target_scientific_code_sha256'] = 'c'*64
    with pytest.raises(ValueError, match='undeclared'):
        validate_replay_receipts(bundle)


@pytest.mark.parametrize('change', [None, 'XSHE', 'XSHG', 'fix_c', 'receipt'])
def test_declared_historical_native_market_metadata_is_preserved(corrected_runtime, monkeypatch, change):
    from algobench.replay_options import DEFAULT_REPLAY_OPTIONS
    import algobench.formal_calibration_compatibility as module
    bundle = v7_bundle(corrected_runtime)
    source, target = 'b'*64, bundle['scientific_code']['content_sha256']
    metadata = deepcopy(DEFAULT_REPLAY_OPTIONS.metadata())
    metadata['market_contracts']['XSHG'] = 'sse-native-resting-v1'
    day = bundle['dates'][0]
    row = bundle['daily_replay_receipts'][day]
    row.update(scientific_code_sha256=source, target_scientific_code_sha256=target,
        compatibility_declaration_sha256='d'*64, replay_options=deepcopy(metadata),
        resolved_replay_options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata())
    pair = dict(source_scientific_code_sha256=source, target_scientific_code_sha256=target,
        feature_scope_identity=scope_identity(), source_replay_options=metadata,
        target_replay_options=V7.metadata())
    bundle['compatibility_declaration_sha256'] = 'd'*64
    declaration = dict(sha256='d'*64, document=dict(pairs=[pair]))
    monkeypatch.setattr(module, 'load_compatibility_declaration', lambda *args: declaration)
    if change in ('XSHE', 'XSHG'):
        metadata['market_contracts'][change] = 'unknown-market-version'
    elif change == 'fix_c':
        metadata['fix_c'] = False
    elif change == 'receipt':
        row['replay_options']['market_contracts']['XSHG'] = 'sse-native-resting-v2'
    if change is None:
        validate_replay_receipts(bundle)
        assert row['replay_options']['market_contracts']['XSHG'] == 'sse-native-resting-v1'
    else:
        with pytest.raises(ValueError, match='replay'):
            validate_replay_receipts(bundle)


def test_f40_manifest_keeps_registered_gap_in_expected_population(tmp_path):
    from calibrate_open5m_f40_stages import _load_sources
    registry, gap = known_registry()
    day = '2026-06-30'
    root = tmp_path/'daily_supports'/('date='+day)
    root.mkdir(parents=True)
    manifest = dict(business_revision='a'*40, date=day, universe_hash='b'*64,
        expected_stock_days=3, sources=[dict(code='000001')], no_evidence_codes=['000002'],
        data_source_gaps=[gap], source_gap_registry=dict(path=str(REGISTRY_PATH), sha256=registry['sha256']))
    path = root/'f40_sources.json'
    path.write_text(json.dumps(manifest))
    receipt = dict(business_revision='a'*40, universe_hash='b'*64,
        f40_sources_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    (root/'receipt.json').write_text(json.dumps(receipt))
    assert _load_sources(tmp_path, [day], 'a'*40)[day][1]['expected_stock_days'] == 3
    manifest['no_evidence_codes'].append('302132')
    path.write_text(json.dumps(manifest))
    receipt['f40_sources_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    (root/'receipt.json').write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match='universe'):
        _load_sources(tmp_path, [day], 'a'*40)


def test_structural_bundle_accepts_declared_v7_source_and_rejects_contract_changes(corrected_runtime, monkeypatch):
    import algobench.formal_calibration_compatibility as module
    bundle = v7_bundle(corrected_runtime)
    source, target = 'b'*64, bundle['scientific_code']['content_sha256']
    day = bundle['dates'][0]
    pair = dict(source_scientific_code_sha256=source, target_scientific_code_sha256=target,
        source_calculation_contract_hash='1'*64, target_calculation_contract_hash='2'*64,
        config_hash='3'*64, feature_scope_identity=scope_identity(),
        source_replay_options=V7.metadata(), target_replay_options=V7.metadata())
    declaration = dict(sha256='d'*64, document=dict(pairs=[pair]))
    bundle.update(compatibility_declaration=dict(path='evidence/declaration.json', sha256='d'*64),
        compatibility_declaration_sha256='d'*64, config_hash='3'*64, calculation_contract_hash='2'*64)
    row = bundle['daily_replay_receipts'][day]
    row.update(scientific_code_sha256=source, target_scientific_code_sha256=target,
        compatibility_declaration_sha256='d'*64, config_hash='3'*64,
        source_calculation_contract_hash='1'*64, target_calculation_contract_hash='2'*64)
    def load(path, sha):
        assert str(path) == 'evidence/declaration.json' and sha == 'd'*64
        return declaration
    monkeypatch.setattr(module, 'load_compatibility_declaration', load)
    validate_replay_receipts(bundle)
    row['source_calculation_contract_hash'] = '4'*64
    with pytest.raises(ValueError, match='calculation contracts'):
        validate_replay_receipts(bundle)


def test_f40_stage_admission_failure_precedes_formal_work(tmp_path, monkeypatch):
    import calibrate_open5m_f40_stages as module
    monkeypatch.setattr(module, '_load_sources', lambda *args: {})
    def no_pool(*args, **kwargs):
        raise AssertionError('formal pool started before admission')
    monkeypatch.setattr(module, '_matching_pool', no_pool)
    calls = []
    def reject(stage, parameters, theta_length, manifests):
        calls.append(stage)
        raise ValueError('admission mismatch')
    with pytest.raises(ValueError, match='admission mismatch'):
        module._calibrate_f40_stages(output_root=tmp_path/'out', dates=['2025-04-02'],
            revision='a'*40, dates_sha256='b'*64, workers=16, stage_admission=reject)
    assert calls == ['episode']


def test_registry_reference_does_not_change_structural_scientific_config(tmp_path):
    import run_open5m_real_data_calibration as runner
    import yaml
    original=runner._load_raw_config(REPO/'因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v7.yaml')
    first=tmp_path/'first.yaml'
    second=tmp_path/'second.yaml'
    first.write_text(yaml.safe_dump(original,allow_unicode=True),encoding='utf-8')
    changed=deepcopy(original)
    changed['structural_calibration']['source_gap_registry']={'path':'different.json','sha256':'f'*64}
    second.write_text(yaml.safe_dump(changed,allow_unicode=True),encoding='utf-8')
    assert runner.calibration_config_identity(first)==runner.calibration_config_identity(second)
    changed['runtime']['price_scale']=100
    second.write_text(yaml.safe_dump(changed,allow_unicode=True),encoding='utf-8')
    assert runner.calibration_config_identity(first)!=runner.calibration_config_identity(second)


def test_zero_gap_lineage_remains_independent_of_registry_bytes():
    from algobench.formal_calibration_lineage import reduce_worker_replay_lineages
    frame=pd.DataFrame()
    frame.attrs.update(replay_options=V7.metadata(),trade_price_source='execution-v1',
        cutoff_truncation_diagnostics=dict(contract=V7.cutoff_truncation,blocks=0,quantity=0))
    row=dict(code='000001',feature_scope_identity=scope_identity(),**observed_replay_lineage(frame,replay_options=V7))
    first=dict(document=dict(entries=[]),sha256='a'*64)
    second=dict(document=dict(entries=[]),sha256='b'*64)
    kwargs=dict(feature_scope_identity=scope_identity(),replay_options=V7)
    assert reduce_worker_replay_lineages([row],source_gap_registry=first,**kwargs)==reduce_worker_replay_lineages([row],source_gap_registry=second,**kwargs)


def test_collection_scheduler_uses_public_post_extraction_worker_option():
    import run_open5m_real_data_calibration as runner
    raw=runner._load_raw_config(REPO/'因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v7.yaml')
    settings=runner.collection_scheduler_settings(raw['structural_calibration']['resource'])
    assert settings.compute_workers==12
    assert settings.streaming_compute_workers_after_extraction==16
    assert settings.parser_threads_per_stream==4
    assert settings.worker_internal_threads==1


def test_structural_consumer_executes_native_v7_terminal_projection(tmp_path):
    pytest.importorskip('numba')
    from test_szse_cutoff_truncation import terminal_source
    from test_szse_visible_tables import DAY
    from algobench.config import load_config
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_structural_calibration import StockMetadata
    cfg=load_config(REPO/'因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v7.yaml')
    window=load_formal_evaluation_specs(REPO/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    frames=terminal_source('M')
    item=CodeDayInput(date=DAY,code='000001',order=frames[0],trade=frames[1],cancel=frames[2])
    consumer=StructuralCalibrationConsumer(cfg=cfg,window_spec=window,metadata_by_code={'000001':StockMetadata('XSHE','Main','global')},
        active_groups=CORRECTED344_GROUPS,f40_source_root=tmp_path/'facts',bbo_whole_day_actions=True)
    result=consumer(item).payload
    counts=result['calibration_lineage']['cutoff_truncation_diagnostics']
    assert counts['blocks']==1 and counts['quantity']==100
    assert result['f40_source']['code']=='000001'
    assert result['calibration_lineage']['replay_options']==V7.metadata()
