from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from algobench.formal import preregister as registration
from algobench import formal_corrected344_manifest as scope


def test_registry_cache_keeps_identity_and_fresh_nested_results(monkeypatch):
    path = scope.CURRENT_METHOD_REGISTRY
    registration._validated_count_proxy_registry.cache_clear()
    original = registration._expand_count_proxy_registry
    calls = []

    def expand(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(registration, '_expand_count_proxy_registry', expand)
    first = registration.load_count_proxy_registry(path)
    second = registration.load_count_proxy_registry(path)
    expected = original(path)
    assert first == second == expected
    assert first is not second
    assert first.manifest[0] is not second.manifest[0]
    assert first.source_projections is not second.source_projections
    assert len(calls) == 1


def test_registry_dependency_edit_with_same_size_and_timestamp_invalidates(tmp_path):
    source = tmp_path / 'registry.yaml'
    source.write_bytes(scope.CURRENT_METHOD_REGISTRY.read_bytes())
    overlay = tmp_path / 'overlay.yaml'
    overlay.write_text('base_registry: registry.yaml\n', encoding='utf-8')
    first = registration.load_count_proxy_registry(overlay)
    before = source.stat()
    content = source.read_bytes()
    old = b'evaluation_id: intraday_open5m_vwap0944_0945_v1'
    assert old in content
    source.write_bytes(content.replace(old, old.replace(b'0945', b'0946'), 1))
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert source.stat().st_size == before.st_size
    second = registration.load_count_proxy_registry(overlay)
    assert second.evaluation_id != first.evaluation_id
    assert second.registry_hash != first.registry_hash


def test_dependency_identity_rejects_overlay_cycle(tmp_path):
    path = tmp_path / 'cycle.yaml'
    path.write_text('base_registry: cycle.yaml\n', encoding='utf-8')
    with pytest.raises(ValueError, match='overlay cycle'):
        registration.load_count_proxy_registry(path)


def test_historical_permission_is_not_shared_by_cache():
    path = scope.REPO / 'PLAN/factor_preregister_intraday_open5m_raw_bank_v6.yaml'
    registration.load_count_proxy_registry(path, historical_registration=True)
    with pytest.raises(ValueError, match='G3'):
        registration.load_count_proxy_registry(path)


def test_scope_cache_does_not_trust_caller_content_or_return_mutations(monkeypatch):
    scope._validated_manifest.cache_clear()
    document = json.loads(scope.CURRENT_METHOD_SCOPE.read_text(encoding='utf-8'))
    build = scope.build_corrected344_manifest
    calls = []

    def counted(**kwargs):
        calls.append(kwargs.get('method_version', 1))
        return build(**kwargs)

    monkeypatch.setattr(scope, 'build_corrected344_manifest', counted)
    first = scope.validate_corrected344_manifest(document)
    first['features'][0]['model_column'] = 'changed'
    assert scope.validate_corrected344_manifest(document) == document
    modified = deepcopy(document)
    modified['features'][0]['model_column'] = 'changed'
    with pytest.raises(ValueError, match='frozen 344'):
        scope.validate_corrected344_manifest(modified)
    assert calls.count(3) == 1


def test_scope_cache_rechecks_authority_file_sha(monkeypatch):
    document = json.loads(scope.CURRENT_METHOD_SCOPE.read_text(encoding='utf-8'))
    scope.validate_corrected344_manifest(document)
    misses = scope._validated_manifest.cache_info().misses
    actual = scope.REPO / '因子/algobench/configs/szse_model328_authority_observation_v1.json'
    read_bytes = Path.read_bytes

    def changed(path):
        data = read_bytes(path)
        return data + b' ' if path == actual else data

    monkeypatch.setattr(Path, 'read_bytes', changed)
    identity = scope._manifest_validation_identity(3)
    assert (str(actual), registration.hashlib.sha256(read_bytes(actual)).hexdigest()) not in identity
    # A content-equivalent authority edit still causes a complete new validation.
    scope.validate_corrected344_manifest(document)
    assert scope._validated_manifest.cache_info().misses == misses + 1
