"""Frozen model input order and source contracts for the SZSE factor bank."""
from __future__ import annotations

import base64
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .cancel_phase_registry import cancel_phase_columns, cancel_phase_registry_hash
from .depth_match_registry import depth_match_columns, depth_match_registry_hash, depth_match_contract, parse_depth_match_column
from .formal_preregister_loader import COUNT_PROXY_RAW_BANK_SCHEMA_VERSION, load_count_proxy_registry

SCHEMA = "szse-model328-feature-manifest-v1"
MAPPING_SHA256 = "111a94be44c49ef21da889581a8e2cc4adbdc0af1fdb233e7577d18285bb5137"
MODEL_SHA256 = "8be36ae9667bd3ea4080da5e8b1e22c47b55cd8120c8f65f25aafc841f616372"
SOURCE_COUNTS = {"old": 256, "cancel_buy": 24, "cancel_sell": 24, "depth": 24}
REPO = Path(__file__).resolve().parents[4]
OLD_REGISTRY = REPO / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
EXCLUDED_BOTH = {87, 88, 89, 90, 93, 94, 95, 97, 129, 130, 135}
EXCLUDED_SIDES = {(110, "sell"), (111, "buy"), (112, "sell"),
                  (113, "buy"), (114, "sell"), (115, "buy")}


def content_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_source_column(item, registry, *, excluded=()):
    """Check a namespaced column against its exact source registry."""
    source, column = item["source"], item["original_column"]
    if item["model_column"] != source + "__" + column:
        raise ValueError("model namespace or original column differs")
    if source == "old":
        matches = [row for row in registry.manifest if row["factor_id"] == column]
        if len(matches) != 1 or column in excluded:
            raise ValueError("unknown or excluded old column")
        side = matches[0]["projection"]
    elif source in ("cancel_buy", "cancel_sell"):
        if column not in cancel_phase_columns():
            raise ValueError("unknown cancel phase column")
        side = source.removeprefix("cancel_")
    elif source == "depth":
        if column not in depth_match_columns():
            raise ValueError("unknown depth column")
        _, side = parse_depth_match_column(column)
    else:
        raise ValueError("unknown factor source")
    if side not in ("buy", "sell") or item.get("direction", side) != side:
        raise ValueError("model input direction differs")
    return side


def excluded_old_columns(registry):
    result = []
    for item in registry.manifest:
        number = int(item["logical_factor_id"].split("_", 1)[0][1:])
        if (number in EXCLUDED_BOTH or (number, item["projection"]) in EXCLUDED_SIDES
                or item["factor_id"] in registry.diagnostic_factor_ids):
            result.append(item["factor_id"])
    if len(result) != 32:
        raise ValueError("old registry exclusion contract must contain 32 columns")
    return result


def build_feature_manifest(observation, *, registry=None):
    if observation.get("schema_version") != "szse-model328-authority-observation-v1" or observation.get("account") != "wenjie":
        raise ValueError("model authority observation is missing or invalid")
    mapping_source, model_source = observation["mapping"], observation["model"]
    raw = base64.b64decode(mapping_source["bytes_base64"], validate=True)
    if (hashlib.sha256(raw).hexdigest() != MAPPING_SHA256 or mapping_source.get("sha256") != MAPPING_SHA256
            or model_source.get("sha256") != MODEL_SHA256):
        raise ValueError("frozen mapping/model hash differs")
    mapping = json.loads(raw)
    entries = [item for item in mapping if "index" in item]
    declarations = [item for item in mapping if "index" not in item]
    if len(entries) != 328 or [item["index"] for item in entries] != list(range(328)):
        raise ValueError("model mapping must have exactly 328 ordered input indices")
    names = [item["model_column"] for item in entries]
    if len(set(names)) != 328 or names != model_source.get("feature_names") or model_source.get("tree_count") != 718:
        raise ValueError("model input names/order or tree count differs")
    used = model_source.get("used_feature_indices")
    if not isinstance(used, list) or len(used) != 325 or used != sorted(set(used)) or not set(used) <= set(range(328)):
        raise ValueError("tree usage observation differs; all 328 inputs remain required")
    registry = registry or load_count_proxy_registry(OLD_REGISTRY, historical_registration=True)
    if registry.schema_version != COUNT_PROXY_RAW_BANK_SCHEMA_VERSION:
        raise ValueError("old source requires the v5 registry")
    old = {item["factor_id"]: item for item in registry.manifest}
    if len(old) != len(registry.manifest):
        raise ValueError("old registry column match is ambiguous")
    excluded = excluded_old_columns(registry)
    if len(declarations) != 1 or set(declarations[0].get("excluded_old_columns", ())) != set(excluded):
        raise ValueError("mapping exclusion declaration differs from the old registry")
    if Counter(item["source"] for item in entries) != SOURCE_COUNTS:
        raise ValueError("model source counts differ from 256/24/24/24")
    features = []
    for item in entries:
        side = validate_source_column(item, registry, excluded=excluded)
        features.append({**item, "direction": side})
    if {x["original_column"] for x in features if x["source"] == "old"} != set(old) - set(excluded):
        raise ValueError("old source does not cover its retained registry")
    result = dict(schema_version=SCHEMA, features=features, source_counts=dict(SOURCE_COUNTS),
        excluded_old_columns=excluded,
        authorities={"mapping": {k: v for k, v in mapping_source.items() if k != "bytes_base64"},
                     "model": {k: v for k, v in model_source.items() if k != "feature_names"}},
        registry_hashes={"old": registry.registry_hash, "cancel": cancel_phase_registry_hash(),
                         "depth": depth_match_registry_hash(depth_match_contract(historical=True))},
        window={"start": "09:30:00", "end_exclusive": "09:35:00", "timezone": "Asia/Shanghai"})
    result["content_sha256"] = content_hash(result)
    return result


def validate_feature_manifest(document, *, registry=None):
    if document.get("schema_version") in ("open5m-corrected-344-scope-v1", "open5m-corrected-344-scope-v2", "open5m-corrected-344-scope-v3"):
        from .formal_corrected344_manifest import validate_corrected344_manifest
        return validate_corrected344_manifest(document, registry=registry)
    registry = registry or load_count_proxy_registry(OLD_REGISTRY, historical_registration=True)
    # Reconstruct the immutable mapping and cross-check every field against authority.
    authority_path = REPO / "因子/algobench/configs/szse_model328_authority_observation_v1.json"
    reference = build_feature_manifest(json.loads(authority_path.read_text(encoding="utf-8")), registry=registry)
    if document != reference:
        raise ValueError("feature manifest differs from frozen authority/registry contract")
    return deepcopy(document)


def load_feature_manifest(path):
    return validate_feature_manifest(json.loads(Path(path).read_text(encoding="utf-8")))


def load_feature_registry(path):
    """Bind scoring and acceptance to the same validated scope and registration."""
    from .formal_corrected344_manifest import CURRENT_METHOD_REGISTRY
    from .formal_feature_scope import scoped_registry
    manifest = load_feature_manifest(path)
    current = manifest["schema_version"] == "open5m-corrected-344-scope-v3"
    # The validated scope pins the complete manifest, including definition versions.
    registry = load_count_proxy_registry(CURRENT_METHOD_REGISTRY if current else OLD_REGISTRY,
                                        historical_registration=True)
    if registry.registry_hash != manifest["registry_hashes"]["old"]:
        raise ValueError("feature scope and source registration differ")
    return scoped_registry(registry, manifest)


def source_columns(document, source):
    if source not in SOURCE_COUNTS:
        raise ValueError("unknown factor source")
    return tuple(item["original_column"] for item in document["features"] if item["source"] == source)
