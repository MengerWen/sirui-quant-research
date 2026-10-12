from copy import deepcopy
import json
from pathlib import Path

import pytest

from algobench.formal_model328_manifest import (
    build_feature_manifest, load_feature_manifest, source_columns, validate_feature_manifest,
    content_hash, OLD_REGISTRY,
)

CONFIGS = OLD_REGISTRY.parent.parent / "因子/algobench/configs"


@pytest.fixture
def observation():
    return json.loads((CONFIGS / "szse_model328_authority_observation_v1.json").read_text(encoding="utf-8"))


def test_exact_order_and_all_model_inputs(observation):
    manifest = build_feature_manifest(observation)
    assert [x["model_column"] for x in manifest["features"]] == observation["model"]["feature_names"]
    assert manifest["source_counts"] == dict(old=256, cancel_buy=24, cancel_sell=24, depth=24)
    assert len(manifest["excluded_old_columns"]) == 32
    assert len(source_columns(manifest, "old")) == 256
    for column in ("f12_residrep_c__side_buy", "f12_residrep_c__side_sell", "f96_algo_time_weighted_spread_wide__side_sell"):
        assert any(x.startswith(column + "__") for x in source_columns(manifest, "old"))
    assert load_feature_manifest(CONFIGS / "szse_model328_feature_manifest_v1.json") == manifest


@pytest.mark.parametrize("kind", ["hash", "model_hash", "order", "split_inputs", "missing_authority"])
def test_reject_invalid_authority(observation, kind):
    if kind == "hash":
        observation["mapping"]["bytes_base64"] = "e30="
    elif kind == "model_hash":
        observation["model"]["sha256"] = "0" * 64
    elif kind == "order":
        observation["model"]["feature_names"].reverse()
    elif kind == "split_inputs":
        observation["model"]["feature_names"] = observation["model"]["feature_names"][:325]
    else:
        observation.pop("account")
    with pytest.raises(ValueError):
        build_feature_manifest(observation)


@pytest.mark.parametrize("kind", ["duplicate", "unknown", "direction", "excluded", "order", "registry_hash", "missing_source"])
def test_reject_manifest_tampering_even_after_rehash(observation, kind):
    manifest = build_feature_manifest(observation)
    if kind == "duplicate":
        manifest["features"][1] = deepcopy(manifest["features"][0])
    elif kind == "unknown":
        manifest["features"][0]["original_column"] = "unknown"
    elif kind == "direction":
        manifest["features"][0]["direction"] = "sell"
    elif kind == "excluded":
        manifest["features"][0]["original_column"] = manifest["excluded_old_columns"][0]
    elif kind == "order":
        manifest["features"][0], manifest["features"][1] = manifest["features"][1], manifest["features"][0]
    elif kind == "registry_hash":
        manifest["registry_hashes"]["depth"] = "0" * 64
    else:
        manifest["features"] = [x for x in manifest["features"] if x["source"] != "depth"]
    manifest["content_sha256"] = content_hash({k: v for k, v in manifest.items() if k != "content_sha256"})
    with pytest.raises(ValueError, match="frozen authority"):
        validate_feature_manifest(manifest)


def test_input_preflight_requires_fixed_runtime_before_any_gateway(tmp_path, monkeypatch):
    from algobench import formal_model328_inputs as inputs
    from types import SimpleNamespace
    monkeypatch.setattr(inputs, "load_config", lambda path: SimpleNamespace())
    monkeypatch.setattr(inputs, "load_feature_manifest", lambda path: {})
    calls = []
    monkeypatch.setattr(inputs, "load_formal_universe", lambda *args: calls.append(args))
    with pytest.raises(FileNotFoundError):
        inputs.build_input_preflight(config="unused", feature_manifest="unused",
            dates_file=tmp_path / "missing", runtime_parameters=tmp_path / "runtime",
            quote_tick_validation_root=tmp_path / "quotes", revision="test")
    assert calls == []


def test_input_preflight_rejects_hash_drift_before_universe(tmp_path, monkeypatch):
    from algobench import formal_model328_inputs as inputs
    monkeypatch.setattr(inputs, "load_config", lambda path: object())
    monkeypatch.setattr(inputs, "load_feature_manifest", lambda path: {})
    day, runtime = tmp_path / "dates", tmp_path / "runtime"
    day.write_text("2026-04-22\n", encoding="utf-8")
    runtime.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="fixed input hash"):
        inputs.build_input_preflight(config="unused", feature_manifest="unused",
            dates_file=day, runtime_parameters=runtime, quote_tick_validation_root=tmp_path, revision="test")
