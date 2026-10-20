from copy import deepcopy
import json

import pytest

from algobench.formal_corrected344_manifest import (
    DEFAULT_SCOPE, RESTORED_FACTORS, build_corrected344_manifest, load_corrected344_manifest,
)
from algobench.formal_feature_scope import dependency_inventory, scoped_registry
from algobench.formal_model328_manifest import (
    OLD_REGISTRY, content_hash, load_feature_manifest, source_columns, validate_feature_manifest,
)
from algobench.formal_preregister_loader import load_count_proxy_registry


def test_exact_candidate_order_and_preserved_model_authority():
    path = DEFAULT_SCOPE.with_name("szse_model328_feature_manifest_v1.json")
    original = path.read_bytes()
    old = load_feature_manifest(path)
    scope = load_corrected344_manifest()
    assert scope == build_corrected344_manifest()
    assert scope["features"][:328] == old["features"]
    assert [row["index"] for row in scope["features"]] == list(range(344))
    assert scope["source_counts"] == dict(old=272, cancel_buy=24, cancel_sell=24, depth=24)
    assert scope["model_association"] is None
    assert path.read_bytes() == original
    assert old["content_sha256"] == "3e494ee7c86c6e252dec25b696901ca71ebc98ad62360f77c7d7a47b70532cc7"
    registry = load_count_proxy_registry(OLD_REGISTRY)
    for number in RESTORED_FACTORS:
        rows = [row for row in registry.manifest if int(row["logical_factor_id"].split("_", 1)[0][1:]) == number]
        assert [row["projection"] for row in rows] == ["buy", "sell"]
        assert all(row["factor_id"] in source_columns(scope, "old") for row in rows)
    for row in registry.manifest:
        if int(row["logical_factor_id"].split("_", 1)[0][1:]) in {97, 129, 130}:
            assert row["factor_id"] not in source_columns(scope, "old")
    assert scope["content_sha256"] == content_hash({k: v for k, v in scope.items() if k != "content_sha256"})
    assert scope["feature_manifest_sha256"] == content_hash(scope["features"])


@pytest.mark.parametrize("fault", ["duplicate", "unknown", "direction", "namespace", "diagnostic", "excluded", "order", "groups", "model"])
def test_candidate_contract_rejects_resigned_tampering(fault):
    scope = build_corrected344_manifest()
    if fault == "duplicate": scope["features"][1] = deepcopy(scope["features"][0])
    elif fault == "unknown": scope["features"][0]["original_column"] = "f9"
    elif fault == "direction": scope["features"][0]["direction"] = "sell"
    elif fault == "namespace": scope["features"][0]["model_column"] = "invalid"
    elif fault == "diagnostic": scope["features"][0]["original_column"] = load_count_proxy_registry(OLD_REGISTRY).diagnostic_factor_ids[0]
    elif fault == "excluded": scope["features"][0]["original_column"] = scope["excluded_old_columns"][0]
    elif fault == "order": scope["features"].reverse()
    elif fault == "groups": scope["active_parameter_groups"].append("z12_depth_scales")
    else: scope["model_association"] = "718-tree-model"
    scope["content_sha256"] = content_hash({k: v for k, v in scope.items() if k != "content_sha256"})
    with pytest.raises(ValueError, match="frozen 344"):
        validate_feature_manifest(scope)


def test_dependency_closure_retains_rv_and_exactly_eight_groups():
    registry = load_count_proxy_registry(OLD_REGISTRY)
    scope = load_corrected344_manifest()
    dependency = dependency_inventory(registry, scope)
    assert dependency == scope["dependency_inventory"]
    assert content_hash(dependency) == scope["dependency_inventory_sha256"]
    selected = scoped_registry(registry, scope)
    assert len(selected.factor_ids) == 272
    assert selected.scorers == registry.scorers
    assert selected.diagnostics == registry.diagnostics
    assert len(dependency["active_parameter_groups"]) == 8
    assert "z12_time_weighted_two_sided_depth_thinness" not in selected.window_states
    assert "z03_realized_semivariance_balance" in selected.window_states
    assert "z09_detected_jump_path_share" in selected.window_states
    assert dependency["skipped_purposes"] == ["p32_high_algo_illiquid", "p33_low_algo_illiquid"]
    rv = [row for row in dependency["parameter_consumers"] if "lambda_RV" in row["parameter_groups"]]
    assert len(rv) == 4
    assert all(row["supports"][-1] == "lambda_RV.v32" for row in rv)


def test_candidate_scope_does_not_read_model_split_counts(monkeypatch):
    from algobench import formal_model328_manifest as model
    expected = build_corrected344_manifest()
    original = model.build_feature_manifest
    def changed_usage(observation, **kwargs):
        result = original(observation, **kwargs)
        result["authorities"]["model"]["used_feature_indices"] = list(range(328))
        return result
    # The candidate scope takes only the frozen input order and registry identities.
    monkeypatch.setattr("algobench.formal_corrected344_manifest.load_feature_manifest",
                        lambda path: changed_usage(json.loads(DEFAULT_SCOPE.with_name("szse_model328_authority_observation_v1.json").read_text(encoding="utf-8"))))
    assert build_corrected344_manifest() == expected
