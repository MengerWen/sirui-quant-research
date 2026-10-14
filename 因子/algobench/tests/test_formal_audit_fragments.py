from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.formal_day_buckets import merge_day_fragments, read_day_bucket_table
from algobench.formal_derived_fragments import (
    RAW_BANK_AUDIT_SCHEMAS, read_derived_fragment, write_derived_fragment,
)
from algobench.formal_exactness import frame_exactness_identity, identities_sha256


DAY = "2026-01-13"


def audit_table(kind, code="000001"):
    schema = RAW_BANK_AUDIT_SCHEMAS[kind]
    columns = {}
    for field in schema:
        dtype = field.type
        if field.name == "date":
            values = [DAY] * 5
        elif field.name == "code":
            values = [code] * 5
        elif pa.types.is_floating(dtype):
            values = [0., -0., np.nextafter(.5, 1.), np.inf, None]
        elif pa.types.is_unsigned_integer(dtype):
            values = [0, 1, 2, 2**64 - 1, None]
        elif pa.types.is_integer(dtype):
            values = [0, 1, -1, 7, None]
        elif pa.types.is_boolean(dtype):
            values = [True, False, None, True, False]
        elif pa.types.is_list(dtype):
            values = [[], [1, 2**60], None, [7], [7, 7]]
        elif pa.types.is_string(dtype):
            values = ["B", "S", None, "", "响应"]
        else:
            raise AssertionError(dtype)
        columns[field.name] = pa.array(values, type=dtype)
    return pa.Table.from_pydict(columns, schema=schema)


def fragment(root, kind, table, run_id="audit"):
    return write_derived_fragment(root, run_id=run_id, kind=kind, date=DAY,
        code="000001", table=table, schema_version=f"{kind}_v1",
        logical_fingerprint=identities_sha256(frame_exactness_identity(table.to_pandas())))


@pytest.mark.parametrize("kind", list(RAW_BANK_AUDIT_SCHEMAS))
def test_daily_audit_keeps_logical_strings_across_distinct_ipc_dictionaries_and_legacy(tmp_path, kind):
    table = audit_table(kind)
    first = pa.concat_tables([table, table.slice(0, 0), table.take(pa.array([4, 3, 2, 1, 0]))])
    source = fragment(tmp_path / "hot", kind, first, "dictionary")
    native = read_derived_fragment(source.path, dictionary_strings=True)
    strings = [field.name for field in first.schema if pa.types.is_string(field.type)]
    assert strings and all(pa.types.is_dictionary(native[name].type) for name in strings)
    assert native.num_rows == first.num_rows
    second = audit_table(kind, "000002")
    legacy_source = write_derived_fragment(tmp_path / "hot", run_id="legacy", kind=kind, date=DAY,
        code="000002", table=second, schema_version=f"{kind}_v1", logical_fingerprint="legacy")
    legacy_path = Path(legacy_source.path).with_suffix(".parquet")
    pq.write_table(second, legacy_path)
    merge_day_fragments([source, replace(legacy_source, path=str(legacy_path))], output_root=tmp_path / "out",
        scratch_root=tmp_path / "hot", date=DAY, bucket_count=1)
    for code, expected in (("000001", first), ("000002", second)):
        recovered, _ = read_day_bucket_table(tmp_path / "out", kind=kind, date=DAY, code=code)
        assert recovered.schema.remove_metadata().equals(expected.schema.remove_metadata())
        assert recovered.equals(expected, check_metadata=False)
        assert frame_exactness_identity(recovered.to_pandas()) == frame_exactness_identity(expected.to_pandas())


@pytest.mark.parametrize("kind", list(RAW_BANK_AUDIT_SCHEMAS))
@pytest.mark.parametrize("empty", [False, True])
def test_complete_audit_ipc_and_parquet_fragments_publish_identical_values(tmp_path, kind, empty):
    table = audit_table(kind)
    if empty:
        table = table.slice(0, 0)
    source = fragment(tmp_path / "hot", kind, table)
    assert Path(source.path).suffix == ".arrow"
    recovered = read_derived_fragment(source.path)
    assert recovered.equals(table, check_metadata=False)
    assert b"sirui_derived_fragment" in recovered.schema.metadata
    for field in table.schema:
        if pa.types.is_floating(field.type):
            np.testing.assert_array_equal(recovered[field.name].to_numpy().view(np.uint64),
                table[field.name].to_numpy().view(np.uint64))
    legacy_path = Path(source.path).with_suffix(".parquet")
    pq.write_table(recovered, legacy_path, compression="snappy")
    legacy = replace(source, path=str(legacy_path))
    for item, name in [(source, "ipc"), (legacy, "parquet")]:
        merge_day_fragments([item], output_root=tmp_path / name, scratch_root=tmp_path / "hot",
            date=DAY, bucket_count=1)
        result, entry = read_day_bucket_table(tmp_path / name, kind=kind, date=DAY, code="000001")
        assert result.equals(table, check_metadata=False)
        assert entry["logical_fingerprint"] == source.logical_fingerprint
        assert not Path(item.path).exists()


def test_audit_publication_failure_retains_complete_ipc_and_committed_generation(tmp_path):
    kind = "raw_consensus_orders"
    table = audit_table(kind)
    hot, output = tmp_path / "hot", tmp_path / "out"
    first = fragment(hot, kind, table, "first")
    committed = merge_day_fragments([first], output_root=output, scratch_root=hot, date=DAY)
    before = committed.manifest_path.read_bytes()
    second = fragment(hot, kind, table, "second")
    with pytest.raises(RuntimeError, match="synthetic day bucket"):
        merge_day_fragments([second], output_root=output, scratch_root=hot, date=DAY,
            fail_after_components=0)
    assert committed.manifest_path.read_bytes() == before
    assert read_derived_fragment(second.path).equals(table, check_metadata=False)


def test_scratch_limit_is_checked_before_publication_and_source_cleanup(tmp_path):
    kind = "raw_consensus_orders"
    table = audit_table(kind)
    hot, output = tmp_path / "hot", tmp_path / "out"
    first = fragment(hot, kind, table, "committed")
    committed = merge_day_fragments([first], output_root=output, scratch_root=hot, date=DAY)
    before = committed.manifest_path.read_bytes()
    second = fragment(hot, kind, table, "pending")
    size = Path(second.path).stat().st_size
    with pytest.raises(ValueError, match="scratch peak"):
        merge_day_fragments([second], output_root=output, scratch_root=hot,
            date=DAY, scratch_hard_limit_bytes=size - 1)
    assert committed.manifest_path.read_bytes() == before
    assert read_derived_fragment(second.path).equals(table, check_metadata=False)
    actual = merge_day_fragments([second], output_root=output, scratch_root=hot,
        date=DAY, scratch_hard_limit_bytes=size)
    assert actual.scratch_fragment_bytes == size
    assert not Path(second.path).exists()


def test_corrupt_ipc_fragment_fails_without_publication_or_cleanup(tmp_path):
    kind = "f40_matching_edges"
    source = fragment(tmp_path / "hot", kind, audit_table(kind))
    Path(source.path).write_bytes(b"invalid IPC")
    with pytest.raises(pa.ArrowInvalid):
        merge_day_fragments([source], output_root=tmp_path / "out", scratch_root=tmp_path / "hot", date=DAY)
    assert Path(source.path).exists()
    assert not list((tmp_path / "out").rglob("manifest.json"))


@pytest.mark.parametrize("kind", list(RAW_BANK_AUDIT_SCHEMAS))
def test_partition_column_hashes_preserve_complete_audit_identity(tmp_path, kind):
    from algobench.formal_derived_fragments import write_raw_bank_audit_fragments, prepare_raw_bank_audit
    for size in (0, 5):
        table = audit_table(kind).slice(0, size)
        frame = table.drop(["date", "code"]).to_pandas()
        if "tied_member_bits" in frame:
            frame["tied_member_bits"] = pd.array(table["tied_member_bits"].to_pylist(), dtype="UInt64")
        prepared, _, _ = prepare_raw_bank_audit(kind, frame, date=DAY, code="1")
        legacy = pa.Table.from_pandas(frame.assign(date=DAY, code="000001").loc[:, table.column_names],
            schema=RAW_BANK_AUDIT_SCHEMAS[kind], preserve_index=False)
        expected = identities_sha256(frame_exactness_identity(legacy.to_pandas()))
        assert prepared.logical_fingerprint == expected
        for variant, source in (("frame", frame), ("prepared", prepared)):
            fragments = write_raw_bank_audit_fragments(tmp_path, run_id=f"{kind}-{size}-{variant}",
                date=DAY, code="1", tables={kind: source}, metadata={})
            found = next(value for value in fragments if value.kind == kind)
            assert found.logical_fingerprint == expected
