import json

from algobench.formal_model328_manifest import REPO, OLD_REGISTRY, load_feature_manifest
from algobench.formal_corrected344_manifest import load_corrected344_manifest
from algobench.formal_preregister_loader import load_count_proxy_registry


def test_frozen_model_and_calibration_scope_keep_their_published_identity():
    root = REPO / '因子/algobench/configs'
    model = root / 'szse_model328_feature_manifest_v1.json'
    scope = root / 'open5m_corrected_344_scope_v1.json'
    assert load_feature_manifest(model) == json.loads(model.read_text(encoding='utf-8'))
    assert load_corrected344_manifest(scope) == json.loads(scope.read_text(encoding='utf-8'))


def test_current_registration_retains_explicit_definition_identities():
    current = load_count_proxy_registry(OLD_REGISTRY)
    historical = load_count_proxy_registry(OLD_REGISTRY, historical_registration=True)
    assert current.formal_factor_ids == historical.formal_factor_ids
    assert current.registry_hash != historical.registry_hash
    assert any('definition_version' in row for row in current.manifest)
    assert not any('definition_version' in row for row in historical.manifest)
