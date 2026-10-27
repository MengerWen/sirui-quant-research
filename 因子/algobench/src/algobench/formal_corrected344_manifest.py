"""Candidate production scope independent of model feature usage."""
from collections import Counter
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from .formal_model328_manifest import (
    OLD_REGISTRY, REPO, content_hash, load_feature_manifest, validate_source_column,
)
from .formal_preregister_loader import load_count_proxy_registry, preregister_file_identity
from .formal_calibration_scope import CORRECTED344_GROUPS

SCHEMA = "open5m-corrected-344-scope-v1"
RESTORED_FACTORS = (87, 88, 89, 90, 93, 94, 95, 135)
SOURCE_COUNTS = dict(old=272, cancel_buy=24, cancel_sell=24, depth=24)
DEFAULT_SCOPE = REPO / "因子/algobench/configs/open5m_corrected_344_scope_v1.json"
CURRENT_METHOD_SCOPE = REPO / "因子/algobench/configs/open5m_corrected_344_scope_v3.json"
CURRENT_METHOD_REGISTRY = REPO / "PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml"


def build_corrected344_manifest(*, registry=None, method_version=1):
    if method_version in (2, 3):
        return _build_method_v2_manifest(registry=registry, method_version=method_version)
    if method_version != 1:
        raise ValueError('unsupported corrected344 method version')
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


def validate_corrected344_manifest(document, *, registry=None, historical=False):
    version = {f'open5m-corrected-344-scope-v{v}':v for v in (1, 2, 3)}.get(document.get('schema_version'))
    if not historical and (version == 2 or registry is not None and registry.path.name.endswith('_v6.yaml')):
        raise ValueError('已否决：2026-10-26 G3；v6 登记与 v2 范围仅供显式历史复现')
    if registry is None and version in (1, 2, 3):
        reference = _validated_manifest(version, _manifest_validation_identity(version))
    else:
        reference = build_corrected344_manifest(registry=registry, method_version=version)
    if document != reference:
        raise ValueError("candidate scope differs from frozen 344 registry contract")
    return deepcopy(document)


def _manifest_validation_identity(version):
    sources = [OLD_REGISTRY]
    if version in (2, 3):
        sources.append(REPO / f'PLAN/factor_preregister_intraday_open5m_raw_bank_v{6 if version == 2 else 7}.yaml')
    identity = {item for source in sources for item in preregister_file_identity(source)}
    for name in ('szse_model328_feature_manifest_v1.json', 'szse_model328_authority_observation_v1.json'):
        path = REPO / '因子/algobench/configs' / name
        identity.add((str(path), hashlib.sha256(path.read_bytes()).hexdigest()))
    return tuple(sorted(identity))


@lru_cache(maxsize=12)
def _validated_manifest(version, identity):
    result = build_corrected344_manifest(method_version=version)
    if _manifest_validation_identity(version) != identity:
        raise ValueError('candidate scope dependencies changed during validation')
    return result


def load_corrected344_manifest(path=DEFAULT_SCOPE, *, historical=False):
    return validate_corrected344_manifest(json.loads(Path(path).read_text(encoding="utf-8")), historical=historical)


def _build_method_v2_manifest(*, registry=None, method_version=2):
    registry = registry or load_count_proxy_registry(
        REPO / f'PLAN/factor_preregister_intraday_open5m_raw_bank_v{6 if method_version == 2 else 7}.yaml',
        historical_registration=True)
    result = build_corrected344_manifest()
    for feature in result['features']:
        if feature['source']=='old' and feature['original_column'].startswith(('f26_','f27_')):
            factor = feature['original_column'].split('_',1)[0]
            matches = [dict(row) for row in registry.manifest
                       if row['logical_factor_id']==factor and row['projection']==feature['direction']]
            if len(matches)!=1 or '__score_v2__' not in matches[0]['factor_id']:
                raise ValueError('v2 scope requires unique score_v2 cluster registrations')
            feature['original_column']=matches[0]['factor_id']
            feature['model_column']='old__'+feature['original_column']
    result.update(schema_version=f'open5m-corrected-344-scope-v{method_version}',
        parent_content_sha256=result.pop('content_sha256'),method_contract='pre_factor_method_v2_strict_3110ms',
        registry_hashes={**result['registry_hashes'],'old':registry.registry_hash})
    if method_version == 3:
        result['method_contract'] = 'pre_factor_adjacent_v2_strict_3110ms'
        result['aggressive_cluster_schema'] = 'aggressive_cluster_v2_adjacent'
        result['observation'] = 'strict_lt_fixed_3.11_seconds'
    selected={row['original_column'] for row in result['features'] if row['source']=='old'}
    result['excluded_old_columns']=[row['factor_id'] for row in registry.manifest if row['factor_id'] not in selected]
    for feature in result['features']:
        validate_source_column(feature,registry,excluded=result['excluded_old_columns'])
    result['feature_manifest_sha256']=content_hash(result['features'])
    from .formal_feature_scope import dependency_inventory
    result['dependency_inventory']=dependency_inventory(registry,{**result,'content_sha256':result['feature_manifest_sha256']})
    result['dependency_inventory_sha256']=content_hash(result['dependency_inventory'])
    result['content_sha256']=content_hash(result)
    return result
