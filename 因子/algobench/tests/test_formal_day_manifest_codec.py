from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from algobench.formal_day_manifest_codec import pack_day_manifest, restore_day_manifest, POOL_KEY, HEADER_REF, SCOPE_REF
from algobench.formal_exactness import EXACTNESS_IDENTITY_SCHEMA_VERSION, identities_sha256
from algobench.formal_panel import _atomic_write_json, _read_json, resolve_day_manifest


def example():
    identity = dict(schema_version=EXACTNESS_IDENTITY_SCHEMA_VERSION, rows=2,
        columns=["order_id", "score", "来源"], dtypes={"order_id": "int64", "score": "float64", "来源": "object"},
        values_sha256="a"*64, null_mask_sha256="b"*64)
    scope = dict(feature_manifest_sha256="f"*64, output_dependencies=[dict(factor_id="买方", values=[2**63+1, None])])
    return dict(date="2025-11-18", status="success", stock_day_exactness_evidence=[
        dict(code="000001", input_tables={"order": deepcopy(identity)}),
        dict(code="000002", response_winners={"winner": deepcopy(identity)})],
        stock_proxy_bank_telemetry=[dict(code=code, feature_scope=deepcopy(scope)) for code in ("000001", "000002")],
        floats=[-0., 1e-300, float("nan")])


def test_pooled_manifest_preserves_all_scientific_content_and_independent_public_dicts():
    value = example()
    before = identities_sha256(value)
    packed = pack_day_manifest(value)
    assert identities_sha256(value) == before
    assert len(packed[POOL_KEY]["exactness_headers"]) == 1
    assert len(packed[POOL_KEY]["feature_scopes"]) == 1
    restored = restore_day_manifest(json.loads(json.dumps(packed)))
    assert identities_sha256(restored) == before
    first = restored["stock_day_exactness_evidence"][0]["input_tables"]["order"]
    second = restored["stock_day_exactness_evidence"][1]["response_winners"]["winner"]
    first["columns"].clear()
    first["dtypes"].clear()
    assert second["columns"] and second["dtypes"]
    restored["stock_proxy_bank_telemetry"][0]["feature_scope"]["output_dependencies"].clear()
    assert restored["stock_proxy_bank_telemetry"][1]["feature_scope"]["output_dependencies"]
    assert identities_sha256(value) == before


@pytest.mark.parametrize("in_place", [False, True])
def test_internal_readonly_scope_sharing_preserves_complete_scientific_identity(in_place):
    value = example()
    packed = json.loads(json.dumps(pack_day_manifest(value)))
    restored = restore_day_manifest(packed, in_place=in_place, share_feature_scopes=True)
    assert identities_sha256(restored) == identities_sha256(value)
    scopes = [row["feature_scope"] for row in restored["stock_proxy_bank_telemetry"]]
    assert scopes[0] is scopes[1]
    scope_digest = next(iter(pack_day_manifest(value)[POOL_KEY]["feature_scopes"]))
    assert identities_sha256(scopes[0]) == scope_digest


@pytest.mark.parametrize("in_place", [False, True])
def test_owned_restore_preserves_full_content_and_independent_header_scope_instances(in_place):
    value = example()
    packed = json.loads(json.dumps(pack_day_manifest(value)))
    encoded_sha = identities_sha256(packed)
    restored = restore_day_manifest(packed, in_place=in_place)
    assert identities_sha256(restored) == identities_sha256(value)
    assert (restored is packed) is in_place
    if not in_place:
        assert identities_sha256(packed) == encoded_sha
    first = restored["stock_day_exactness_evidence"][0]["input_tables"]["order"]
    second = restored["stock_day_exactness_evidence"][1]["response_winners"]["winner"]
    first["columns"].clear()
    first["dtypes"].clear()
    assert second["columns"] and second["dtypes"]
    restored["stock_proxy_bank_telemetry"][0]["feature_scope"]["output_dependencies"].clear()
    assert restored["stock_proxy_bank_telemetry"][1]["feature_scope"]["output_dependencies"]


@pytest.mark.parametrize("compressed", [False, True])
def test_committed_public_readers_restore_pooled_and_legacy_content(tmp_path, compressed):
    value = example()
    path = tmp_path / ("day.json.gz" if compressed else "day.json")
    digest = _atomic_write_json(value, path)
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    record = dict(date=value["date"], manifest_reference=dict(path=str(path), sha256=digest,
        **({"compression": "gzip"} if compressed else {})))
    assert identities_sha256(resolve_day_manifest(record)) == identities_sha256(value)
    assert identities_sha256(_read_json(path)) == identities_sha256(value)
    assert restore_day_manifest(value) is value
    assert pack_day_manifest({"status": "success"}) == {"status": "success"}


@pytest.mark.parametrize("fault", ["version", "header_hash", "scope_hash", "header_ref", "scope_ref", "missing_pool"])
@pytest.mark.parametrize("in_place", [False, True])
def test_pooled_manifest_rejects_changed_or_missing_content_references(fault, in_place):
    packed = json.loads(json.dumps(pack_day_manifest(example())))
    pool = packed[POOL_KEY]
    if fault == "version": pool["schema_version"] = "unknown"
    elif fault == "header_hash": next(iter(pool["exactness_headers"].values()))["columns"].reverse()
    elif fault == "scope_hash": next(iter(pool["feature_scopes"].values()))["output_dependencies"].clear()
    elif fault == "header_ref": packed["stock_day_exactness_evidence"][0]["input_tables"]["order"][HEADER_REF] = "0"*64
    elif fault == "scope_ref": packed["stock_proxy_bank_telemetry"][0]["feature_scope"][SCOPE_REF] = "0"*64
    else: del pool["exactness_headers"]
    with pytest.raises(ValueError, match="day manifest"):
        restore_day_manifest(packed, in_place=in_place)


def test_changed_feature_scope_is_bound_separately_to_its_full_content():
    value = example()
    value["stock_proxy_bank_telemetry"][1]["feature_scope"]["output_dependencies"].append(dict(factor_id="sell"))
    packed = pack_day_manifest(value)
    assert len(packed[POOL_KEY]["feature_scopes"]) == 2
    assert identities_sha256(restore_day_manifest(packed)) == identities_sha256(value)
    with pytest.raises(ValueError, match="already contains"):
        pack_day_manifest(packed)


def test_feature_scope_pool_preserves_signed_zero_in_equal_python_dicts():
    value = example()
    value["stock_proxy_bank_telemetry"][0]["feature_scope"]["scale"] = 0.
    value["stock_proxy_bank_telemetry"][1]["feature_scope"]["scale"] = -0.
    packed = pack_day_manifest(value)
    assert len(packed[POOL_KEY]["feature_scopes"]) == 2
    assert identities_sha256(restore_day_manifest(packed)) == identities_sha256(value)


@pytest.mark.parametrize("in_place", [False, True])
def test_numeric_summaries_preserve_full_values_and_independent_quantile_dicts(in_place):
    from algobench.formal_day_manifest_codec import SUMMARY_VALUES
    from algobench.formal_raw_consensus_audit import _SUMMARY_QUANTILE_NAMES
    value = example()
    summary = dict(count=2**64 + 1, total=-0., quantiles=dict(zip(
        _SUMMARY_QUANTILE_NAMES, [-0., 0., 1e-300, 1e300, float("inf"), float("-inf"), float("nan")])))
    value["summaries"] = [deepcopy(summary), deepcopy(summary), dict(count=0, total=0., quantiles={})]
    before = identities_sha256(value)
    packed = pack_day_manifest(value)
    assert packed["summaries"][0][SUMMARY_VALUES][0] == 2**64 + 1
    parsed = json.loads(json.dumps(packed))
    encoded_sha = identities_sha256(parsed)
    restored = restore_day_manifest(parsed, in_place=in_place)
    assert identities_sha256(restored) == before
    assert identities_sha256(value) == before
    if not in_place:
        assert identities_sha256(parsed) == encoded_sha
    restored["summaries"][0]["quantiles"].clear()
    assert len(restored["summaries"][1]["quantiles"]) == 7
    assert value["summaries"][0]["quantiles"]


def test_numeric_summary_encoding_keeps_unknown_shapes_and_legacy_pools():
    value = example()
    value["summaries"] = [dict(count=1, total=1., quantiles={"other": 1.}),
        dict(count=True, total=1., quantiles={}), dict(count=1, total=1, quantiles={}),
        dict(count=1, total=1., quantiles={}, extra="retain")]
    packed = pack_day_manifest(value)
    assert "numeric_summary_encoding" not in packed[POOL_KEY]
    assert packed["summaries"] == value["summaries"]
    assert identities_sha256(restore_day_manifest(packed)) == identities_sha256(value)
    simple = dict(stock_proxy_bank_telemetry=[], summary=dict(count=0, total=0., quantiles={}))
    assert identities_sha256(restore_day_manifest(pack_day_manifest(simple))) == identities_sha256(simple)


@pytest.mark.parametrize("in_place", [False, True])
@pytest.mark.parametrize("fault", ["version", "missing_encoding", "length", "count_type", "negative_count", "value_type", "extra_field"])
def test_numeric_summary_encoding_rejects_invalid_schema(fault, in_place):
    from algobench.formal_day_manifest_codec import SUMMARY_VALUES
    value = example()
    value["summary"] = dict(count=0, total=0., quantiles={})
    packed = json.loads(json.dumps(pack_day_manifest(value)))
    row = packed["summary"][SUMMARY_VALUES]
    if fault == "version": packed[POOL_KEY]["numeric_summary_encoding"] = "unknown"
    elif fault == "missing_encoding": del packed[POOL_KEY]["numeric_summary_encoding"]
    elif fault == "length": row.append(0.)
    elif fault == "count_type": row[0] = True
    elif fault == "negative_count": row[0] = -1
    elif fault == "value_type": row[1] = 0
    else: packed["summary"]["extra"] = "reject"
    with pytest.raises(ValueError, match="day manifest"):
        restore_day_manifest(packed, in_place=in_place)


def test_numeric_summary_reserved_marker_is_rejected_before_publication():
    from algobench.formal_day_manifest_codec import SUMMARY_VALUES
    value = example()
    value["summary"] = {SUMMARY_VALUES: [0, 0.]}
    with pytest.raises(ValueError, match="reserved content reference"):
        pack_day_manifest(value)


@pytest.mark.parametrize("in_place", [False, True])
def test_legacy_v1_pool_restores_ordinary_summary_values_keys(in_place):
    value = example()
    packed = json.loads(json.dumps(pack_day_manifest(value)))
    packed["details"] = {"summary_values": [1, 2]}
    value["details"] = {"summary_values": [1, 2]}
    assert identities_sha256(restore_day_manifest(packed, in_place=in_place)) == identities_sha256(value)


@pytest.mark.parametrize("in_place", [False, True])
def test_mixed_lists_preserve_summaries_and_validate_nested_markers(in_place):
    from algobench.formal_day_manifest_codec import SUMMARY_VALUES
    value = example()
    value["mixed"] = [None, dict(count=0, total=-0., quantiles={}), ["scalar", dict(count=0, total=0., quantiles={})]]
    packed = json.loads(json.dumps(pack_day_manifest(value)))
    assert SUMMARY_VALUES in packed["mixed"][1]
    assert identities_sha256(restore_day_manifest(deepcopy(packed), in_place=in_place)) == identities_sha256(value)
    packed["mixed"][1][SUMMARY_VALUES][0] = -1
    with pytest.raises(ValueError, match="day manifest"):
        restore_day_manifest(packed, in_place=in_place)
    value["mixed"][1] = {SUMMARY_VALUES: [-1, 0.]}
    with pytest.raises(ValueError, match="reserved content reference"):
        pack_day_manifest(value)


@pytest.mark.parametrize("compressed", [False, True])
def test_committed_numeric_summaries_restore_through_both_public_readers(tmp_path, compressed):
    from algobench.formal_raw_consensus_audit import value_summary
    value = example()
    value["summary"] = value_summary([-0., 0., .125, 1., float("nan")])
    path = tmp_path / ("numeric-day.json.gz" if compressed else "numeric-day.json")
    digest = _atomic_write_json(value, path)
    record = dict(date=value["date"], manifest_reference=dict(path=str(path), sha256=digest,
        **({"compression": "gzip"} if compressed else {})))
    assert identities_sha256(resolve_day_manifest(record)) == identities_sha256(value)
    assert identities_sha256(_read_json(path)) == identities_sha256(value)
