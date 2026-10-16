"""日清单的内容寻址结构池；公开读取恢复完整科学内容。"""
from __future__ import annotations

import json

from .formal_exactness import EXACTNESS_IDENTITY_SCHEMA_VERSION, identities_sha256
from .formal_raw_consensus_audit import _SUMMARY_QUANTILE_NAMES

POOL_KEY = "day_manifest_content_pool"
POOL_SCHEMA = "formal-day-manifest-content-pool-v1"
NUMERIC_POOL_SCHEMA = "formal-day-manifest-content-pool-v2"
HEADER_REF = "exactness_schema_ref"
SCOPE_REF = "feature_scope_ref"
HEADER_KEYS = ("schema_version", "columns", "dtypes")
SUMMARY_VALUES = "summary_values"
SUMMARY_ENCODING = "count-total-quantiles-v1"
_SUMMARY_KEYS = frozenset(("count", "total", "quantiles"))
_QUANTILE_KEYS = frozenset(_SUMMARY_QUANTILE_NAMES)


def pack_day_manifest(value):
    if "stock_day_exactness_evidence" not in value and "stock_proxy_bank_telemetry" not in value:
        return value
    if POOL_KEY in value:
        raise ValueError("day manifest already contains an encoded content pool")
    headers, scopes, header_cache, scope_cache = {}, {}, {}, {}
    summary_encoding_used = False

    def pack(node):
        nonlocal summary_encoding_used
        if isinstance(node, dict):
            if HEADER_REF in node or SCOPE_REF in node or SUMMARY_VALUES in node:
                raise ValueError("day manifest contains a reserved content reference")
            if node.keys() == _SUMMARY_KEYS:
                quantiles = node["quantiles"]
                if (type(node["count"]) is int and node["count"] >= 0
                        and type(node["total"]) is float and isinstance(quantiles, dict)
                        and (not quantiles or quantiles.keys() == _QUANTILE_KEYS)
                        and all(type(item) is float for item in quantiles.values())):
                    summary_encoding_used = True
                    return {SUMMARY_VALUES: [node["count"], node["total"],
                        *(quantiles[name] for name in _SUMMARY_QUANTILE_NAMES if name in quantiles)]}
            if node.get("schema_version") == EXACTNESS_IDENTITY_SCHEMA_VERSION:
                key = (tuple(node["columns"]), tuple(node["dtypes"].items()))
                digest = header_cache.get(key)
                if digest is None:
                    header = {name: node[name] for name in HEADER_KEYS}
                    digest = identities_sha256(header)
                    headers[digest] = header
                    header_cache[key] = digest
                return {**{name: item for name, item in node.items() if name not in HEADER_KEYS}, HEADER_REF: digest}
            result = {}
            for name, item in node.items():
                if name == "feature_scope" and isinstance(item, dict):
                    key = id(item)
                    digest = scope_cache.get(key)
                    if digest is None:
                        digest = identities_sha256(item)
                        scopes.setdefault(digest, item)
                        scope_cache[key] = digest
                    result[name] = {SCOPE_REF: digest}
                else:
                    result[name] = pack(item) if isinstance(item, (dict, list)) else item
            return result
        if isinstance(node, list):
            return [pack(item) if isinstance(item, (dict, list)) else item for item in node]
        return node

    packed = pack(value)
    if headers or scopes or summary_encoding_used:
        packed[POOL_KEY] = dict(schema_version=POOL_SCHEMA, exactness_headers=headers, feature_scopes=scopes)
        if summary_encoding_used:
            packed[POOL_KEY]["schema_version"] = NUMERIC_POOL_SCHEMA
            packed[POOL_KEY]["numeric_summary_encoding"] = SUMMARY_ENCODING
    return packed


def restore_day_manifest(value, *, in_place=False, share_feature_scopes=False):
    """Restore full content; internal read-only consumers may share scope definitions."""
    if not isinstance(value, dict):
        return value
    pool = value.get(POOL_KEY)
    if pool is None:
        return value
    if not isinstance(pool, dict) or pool.get("schema_version") not in (POOL_SCHEMA, NUMERIC_POOL_SCHEMA):
        raise ValueError("unsupported day manifest content pool")
    headers, scopes = pool.get("exactness_headers"), pool.get("feature_scopes")
    if not isinstance(headers, dict) or not isinstance(scopes, dict):
        raise ValueError("day manifest content pools are missing")
    summary_encoding = pool.get("numeric_summary_encoding")
    numeric_summaries = pool["schema_version"] == NUMERIC_POOL_SCHEMA
    if (numeric_summaries and summary_encoding != SUMMARY_ENCODING
            or not numeric_summaries and summary_encoding is not None):
        raise ValueError("unsupported day manifest numeric summary encoding")
    for digest, header in headers.items():
        if (not isinstance(header, dict) or set(header) != set(HEADER_KEYS)
                or header.get("schema_version") != EXACTNESS_IDENTITY_SCHEMA_VERSION
                or identities_sha256(header) != digest):
            raise ValueError("day manifest exactness schema hash differs")
    scope_bytes = {}
    for digest, scope in scopes.items():
        if not isinstance(scope, dict) or identities_sha256(scope) != digest:
            raise ValueError("day manifest feature scope hash differs")
        scope_bytes[digest] = json.dumps(scope, ensure_ascii=False, separators=(",", ":"))

    def restore(node):
        if isinstance(node, dict):
            if numeric_summaries and SUMMARY_VALUES in node:
                row = node[SUMMARY_VALUES]
                if (summary_encoding != SUMMARY_ENCODING or set(node) != {SUMMARY_VALUES}
                        or not isinstance(row, list) or len(row) not in (2, 2 + len(_SUMMARY_QUANTILE_NAMES))
                        or type(row[0]) is not int or row[0] < 0
                        or any(type(item) is not float for item in row[1:])):
                    raise ValueError("day manifest numeric summary values differ")
                return dict(count=row[0], total=row[1], quantiles=dict(zip(_SUMMARY_QUANTILE_NAMES, row[2:])))
            if HEADER_REF in node:
                digest = node[HEADER_REF]
                if digest not in headers or any(name in node for name in HEADER_KEYS):
                    raise ValueError("day manifest exactness schema reference differs")
                header = headers[digest]
                if in_place:
                    del node[HEADER_REF]
                    node.update(schema_version=header["schema_version"], columns=list(header["columns"]), dtypes=dict(header["dtypes"]))
                    return node
                return {**{name: item for name, item in node.items() if name != HEADER_REF},
                    "schema_version": header["schema_version"], "columns": list(header["columns"]),
                    "dtypes": dict(header["dtypes"])}
            if SCOPE_REF in node:
                digest = node[SCOPE_REF]
                if set(node) != {SCOPE_REF} or digest not in scope_bytes:
                    raise ValueError("day manifest feature scope reference differs")
                if share_feature_scopes:
                    return scopes[digest]
                return json.loads(scope_bytes[digest])
            if in_place:
                for name, item in node.items():
                    if isinstance(item, (dict, list)):
                        node[name] = restore(item)
                return node
            return {name: restore(item) if isinstance(item, (dict, list)) else item for name, item in node.items()}
        if isinstance(node, list):
            if in_place:
                for position, item in enumerate(node):
                    if isinstance(item, (dict, list)):
                        node[position] = restore(item)
                return node
            return [restore(item) if isinstance(item, (dict, list)) else item for item in node]
        return node

    if in_place:
        del value[POOL_KEY]
        return restore(value)
    return restore({name: item for name, item in value.items() if name != POOL_KEY})
