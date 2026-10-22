"""Candidate production scope independent of model feature usage."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path

from .formal_model328_manifest import (
    OLD_REGISTRY, REPO, content_hash, load_feature_manifest, validate_source_column,
)
from .formal_preregister_loader import load_count_proxy_registry
from .formal_calibration_scope import CORRECTED344_GROUPS

SCHEMA = "open5m-corrected-344-scope-v1"
RESTORED_FACTORS = (87, 88, 89, 90, 93, 94, 95, 135)
SOURCE_COUNTS = dict(old=272, cancel_buy=24, cancel_sell=24, depth=24)
DEFAULT_SCOPE = REPO / "因子/algobench/configs/open5m_corrected_344_scope_v1.json"


def build_corrected344_manifest(*, registry=None):
    registry = registry or load_count_proxy_registry(OLD_REGISTRY, historical_registration=True)
    base = load_feature_manifest(REPO / "因子/algobench/configs/szse_model328_feature_manifest_v1.json")
    features = deepcopy(base["features"])
    for number in RESTORED_FACTORS:
        for side in ("buy", "sell"):
            matches = [row for row in registry.manifest
                       if int(row["logical_factor_id"].split("_", 1)[0][1:]) == number
                       and row["projection"] == side]
            if len(matches) != 1:
                raise ValueError(f"restored registry column is ambiguous: f{number}/{side}")
            column = matches[0]["factor_id"]
            features.append(dict(index=len(features), source="old", original_column=column,
                                 model_column="old__" + column, direction=side))
    names = [row["model_column"] for row in features]
    if len(names) != 344 or len(set(names)) != 344 or Counter(row["source"] for row in features) != SOURCE_COUNTS:
        raise ValueError("candidate scope requires exactly 272/24/24/24 unique columns")
    selected = {row["original_column"] for row in features if row["source"] == "old"}
    excluded = [row["factor_id"] for row in registry.manifest if row["factor_id"] not in selected]
    for row in features:
        validate_source_column(row, registry, excluded=excluded)
    result = dict(schema_version=SCHEMA, intended_use="candidate_production_definition",
                  model_association=None, features=features, source_counts=SOURCE_COUNTS,
                  excluded_old_columns=excluded, registry_hashes=base["registry_hashes"],
                  window=base["window"], active_parameter_groups=list(CORRECTED344_GROUPS),
                  excluded_parameter_groups={"z12_depth_scales": "excluded/no_active_consumer"},
                  excluded_computation={"historical_baselines": ["f08", "f09", "f48", "f49", "f50", "f53"],
                                        "extra_stage2": "no_active_consumer"},
                  base_feature_order_sha256=content_hash(base["features"]))
    result["feature_manifest_sha256"] = content_hash(features)
    from .formal_feature_scope import dependency_inventory
    result["dependency_inventory"] = dependency_inventory(registry, {**result, "content_sha256": result["feature_manifest_sha256"]})
    result["dependency_inventory_sha256"] = content_hash(result["dependency_inventory"])
    result["content_sha256"] = content_hash(result)
    return result


def validate_corrected344_manifest(document, *, registry=None):
    if document != build_corrected344_manifest(registry=registry):
        raise ValueError("candidate scope differs from frozen 344 registry contract")
    return deepcopy(document)


def load_corrected344_manifest(path=DEFAULT_SCOPE):
    return validate_corrected344_manifest(json.loads(Path(path).read_text(encoding="utf-8")))
