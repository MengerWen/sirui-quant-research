"""沪市正式参数、公开输入和公共因子引擎的生产绑定。"""
from collections import Counter
from copy import deepcopy
from datetime import time
from functools import lru_cache
from pathlib import Path

from .formal_model328_manifest import content_hash
from .formal_sse_calibration import scope_manifest

ROOT = Path(__file__).resolve().parents[4]
PREREGISTER = ROOT / 'PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml'


@lru_cache(maxsize=1)
def production_window():
    from .formal_evaluation_specs import FactorWindowSpec
    contract = dict(market='XSHG', start='09:30:00', end_exclusive='09:35:00',
        preopen_context='all', message_axis='Q_equity', public_definition='v5',
        scope_sha256=scope_manifest(method_version=3)['content_sha256'])
    return FactorWindowSpec('open5m_v1', 'XSHG', 'win_0930_0935', time(9,30), time(9,35),
        'all', content_hash(contract))


@lru_cache(maxsize=1)
def _manifest():
    from .formal_corrected344_manifest import load_corrected344_manifest, CURRENT_METHOD_SCOPE
    scope = scope_manifest(method_version=3)
    reference = load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    by_name = {}
    for feature in reference['features']:
        name = feature['original_column']
        if feature['source'] in ('cancel_buy', 'cancel_sell'):
            name += '__side_' + feature['direction']
        by_name[name] = feature
    features = [dict(by_name[name], index=index, model_column=name)
        for index, name in enumerate(scope['columns'])]
    counts = dict(Counter(row['source'] for row in features))
    if counts != dict(old=272, cancel_buy=24, cancel_sell=24, depth=20):
        raise ValueError('沪市生产来源与冻结的 340 列不一致')
    result = dict(schema_version='sse-public340-production-manifest-v1', exchange='XSHG',
        scope_sha256=scope['content_sha256'], features=features, source_counts=counts,
        window=reference['window'], registry_hashes=reference['registry_hashes'],
        shared_old_scope_sha256=reference['content_sha256'])
    result['content_sha256'] = content_hash(result)
    return result


def production_manifest():
    return deepcopy(_manifest())


def build_production_engine(runtime, output_root, *, scoring_mode='matrix', capture_scores=False):
    from .formal_sse_runtime import validate_sse_runtime
    from .formal_corrected344_manifest import load_corrected344_manifest, CURRENT_METHOD_SCOPE
    from .formal_feature_scope import dependency_inventory, scoped_registry
    from .formal_preregister_loader import load_preregister_document, load_count_proxy_registry, apply_study_exclusions
    from .formal_engine import FormalFactorEngine, PreregisterCatalog, EngineConfig, _merge_intraday_gate_parameters
    from .formal_scorers import build_formal_scorer_registry
    from .formal_structural_binding import overlay_structural_scales
    from .replay_options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY
    binding = validate_sse_runtime(runtime)
    if runtime.get('execution_policy') != 'score_only_frozen_parameters_no_calibration':
        raise ValueError('沪市生产只能消费已冻结参数')
    manifest = load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    registry = load_count_proxy_registry(PREREGISTER, historical_registration=True)
    document = load_preregister_document(PREREGISTER)
    if document.get('study_exclusions'):
        document = apply_study_exclusions(document)
    document['feature_scope'] = dependency_inventory(registry, manifest)
    registry = scoped_registry(registry, manifest)
    template = {key:value for key,value in runtime.items() if key != 'structural_calibration'}
    document = overlay_structural_scales(_merge_intraday_gate_parameters(document, template), binding)
    document['sse_production_scope_sha256'] = production_manifest()['scope_sha256']
    catalog = PreregisterCatalog.from_document(document, count_proxy_registry=registry)
    engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(output_root=Path(output_root), phase='score', train_artifact_mode='sufficient',
            pair_scoring_mode='stream', event_replay_mode='fused', response_execution_mode='optimized',
            stock_scoring_mode=scoring_mode, order_audit_storage='summary',
            capture_order_scores=capture_scores, capture_exactness_evidence=True, prestate_top_n=5,
            replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True),
            pair_candidate_window_seconds=3.11, pair_candidate_window_events=None,
            quantity_gate_fraction=.1, limit_price_gate_ticks=None, response_lookback_seconds=3.11,
            frozen_gate_bundle_hash=runtime['content_sha256'], window_spec=production_window()))
    expected = {row['original_column'] for row in production_manifest()['features'] if row['source']=='old'}
    if set(engine.formal_columns) != expected or engine.historical_baseline_kinds:
        raise ValueError('沪市公共引擎输出或历史依赖与正式范围不一致')
    return engine
