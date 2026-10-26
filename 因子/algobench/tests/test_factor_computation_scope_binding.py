from copy import deepcopy
from pathlib import Path
import sys

import pytest

from algobench.formal_corrected344_manifest import (
    DEFAULT_SCOPE, CURRENT_METHOD_SCOPE, load_corrected344_manifest,
)
from algobench.formal_model328_manifest import load_feature_registry, load_feature_manifest, source_columns
from algobench.formal_runtime_corrected344 import scope_identity

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from benchmark_corrected344_factors import Z3_OLD_RUNTIME_SHA, validate_scope_binding, manifest_for_identity
from test_formal_calibration_active_groups import corrected_runtime


@pytest.mark.parametrize("path,version,count", [
    (DEFAULT_SCOPE.with_name("szse_model328_feature_manifest_v1.json"), 5, 256),
    (DEFAULT_SCOPE, 5, 272), (CURRENT_METHOD_SCOPE, 7, 272),
])
def test_registered_scope_selects_exact_source_registration(path, version, count):
    registry = load_feature_registry(path)
    manifest = load_feature_manifest(path)
    assert registry.path.name == f"factor_preregister_intraday_open5m_raw_bank_v{version}.yaml"
    assert tuple(registry.factor_ids) == source_columns(manifest, "old")
    assert len(registry.factor_ids) == count
    clusters = [row for row in registry.manifest if row["logical_factor_id"] in ("f26", "f27")]
    assert len(clusters) == 4
    assert all(("__score_v2__" in row["factor_id"]) == (version == 7) for row in clusters)


def binding(version):
    return dict(schema_version="frozen-replay-parameter-binding-corrected-344-v1",
                feature_scope_identity=scope_identity(method_version=version))


@pytest.mark.parametrize("path,version", [(DEFAULT_SCOPE, 1), (CURRENT_METHOD_SCOPE, 3)])
def test_matched_scope_runtime_and_acceptance_use_exact_identity(path, version):
    scope = load_corrected344_manifest(path)
    assert validate_scope_binding(scope, binding(version), runtime_sha256="verified") == "matched"
    assert manifest_for_identity(dict(scientific_identity=dict(
        feature_manifest_sha256=scope["content_sha256"]))) == scope
    with pytest.raises(ValueError, match="scope differs"):
        validate_scope_binding(scope, binding(3 if version == 1 else 1), runtime_sha256="verified")


def test_z3_c_requires_explicit_frozen_old_runtime_and_new_scope():
    scope = load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    assert validate_scope_binding(scope, binding(1), runtime_sha256=Z3_OLD_RUNTIME_SHA,
                                  comparison_old_runtime=True) == "z3_c_old_runtime"
    for candidate, bound, sha in [
        (load_corrected344_manifest(), binding(1), Z3_OLD_RUNTIME_SHA),
        (scope, binding(3), Z3_OLD_RUNTIME_SHA), (scope, binding(1), "other"),
    ]:
        with pytest.raises(ValueError, match="Z3-C"):
            validate_scope_binding(candidate, bound, runtime_sha256=sha, comparison_old_runtime=True)
    with pytest.raises(ValueError, match="registered 344"):
        manifest_for_identity(dict(scientific_identity=dict(feature_manifest_sha256="other")))


def test_scope_registration_cannot_be_changed_by_resigning_the_manifest(tmp_path):
    import json
    from algobench.formal_model328_manifest import content_hash
    scope = deepcopy(load_corrected344_manifest(CURRENT_METHOD_SCOPE))
    scope["registry_hashes"]["old"] = load_corrected344_manifest()["registry_hashes"]["old"]
    scope["content_sha256"] = content_hash({k: v for k, v in scope.items() if k != "content_sha256"})
    path = tmp_path / "scope.json"
    path.write_text(json.dumps(scope), encoding="utf-8")
    with pytest.raises(ValueError, match="frozen 344"):
        load_feature_registry(path)


def test_explicit_contrast_reaches_catalog_and_rejects_other_dates(corrected_runtime, tmp_path, monkeypatch):
    import hashlib
    import json
    import pandas as pd
    import algobench.formal_scope_runtime as contracts
    from algobench.formal_engine import PreregisterCatalog, FormalFactorEngine, EngineConfig
    from algobench.formal_scorers import build_formal_scorer_registry
    from algobench.formal_corrected344_manifest import CURRENT_METHOD_REGISTRY
    runtime, window = corrected_runtime
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(runtime), encoding="utf-8")
    arguments = dict(frozen_parameters_path=path, window_spec=window, feature_manifest_path=CURRENT_METHOD_SCOPE)
    with pytest.raises(ValueError, match="exact feature manifest"):
        PreregisterCatalog.from_path(CURRENT_METHOD_REGISTRY, **arguments)
    with pytest.raises(ValueError, match="Z3-C requires"):
        PreregisterCatalog.from_path(CURRENT_METHOD_REGISTRY, scope_runtime_contrast=contracts.Z3_CONTRAST, **arguments)
    monkeypatch.setattr(contracts, "Z3_OLD_RUNTIME_SHA", hashlib.sha256(path.read_bytes()).hexdigest())
    catalog = PreregisterCatalog.from_path(CURRENT_METHOD_REGISTRY,
        scope_runtime_contrast=contracts.Z3_CONTRAST, **arguments)
    assert catalog._document["scope_runtime_contrast"] == contracts.Z3_CONTRAST
    assert "f26_adjacent_v2" in {s.specification_id for s in catalog.specifications}
    engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
                                config=EngineConfig(window_spec=window))
    assert "f27_adjacent_v2" in {s.specification_id for s in engine.specifications}
    assert engine.pair_execution_plan(pair_scoring_mode="stream").is_valid
    with pytest.raises(ValueError, match="restricted"):
        engine.run_stock_day(pd.DataFrame(), code="000001", date="2026-03-20")
    contracts.validate_contrast_dates(contracts.Z3_CONTRAST, [contracts.Z3_DATE])
    with pytest.raises(ValueError, match="restricted"):
        contracts.validate_contrast_dates(contracts.Z3_CONTRAST, [contracts.Z3_DATE, "2026-03-20"])


def test_contrast_is_an_explicit_serializable_worker_and_runner_option(monkeypatch, tmp_path):
    import pickle
    from algobench.formal import panel
    from algobench.formal_scope_runtime import Z3_CONTRAST, Z3_DATE
    captured = []
    monkeypatch.setattr(panel, "run_windows", lambda spec: captured.append(spec))
    panel.run_formal_windows(object(), dates=[Z3_DATE], scope_runtime_contrast=Z3_CONTRAST)
    assert captured[0].scope_runtime_contrast == Z3_CONTRAST
    consumer = panel.FormalPanelConsumer(cfg=object(), output_root=tmp_path / "output",
        derived_scratch_root=tmp_path / "scratch", derived_run_id="z3-c",
        scope_runtime_contrast=Z3_CONTRAST)
    assert pickle.loads(pickle.dumps(consumer)).scope_runtime_contrast == Z3_CONTRAST
