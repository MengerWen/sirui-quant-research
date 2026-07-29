from __future__ import annotations

import json
from pathlib import Path
import tempfile

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.formal_calibration_sufficient import (
    FIXED_POLICY_KERNEL_ARROW_SCHEMA,
    FIXED_POLICY_KERNEL_PERSISTED_COLUMNS,
    FIXED_POLICY_KERNEL_SUFFICIENT_SCHEMA_VERSION,
    REAL_COLUMNS,
    CalibrationSufficientResult,
    read_calibration_sufficient,
)
from algobench.formal_day_buckets import (
    DEFAULT_DERIVED_BUCKET_COUNT,
    artifact_bucket,
    formal_day_bucket_root,
    merge_day_fragments,
    projected_day_component_count,
    read_day_bucket_table,
)
from algobench.formal_derived_fragments import (
    CALIBRATION_KIND,
    DERIVED_FRAGMENT_KINDS,
    GATE_CALIBRATION_KIND,
    _gate_projected_array,
    write_calibration_fragment,
    write_derived_fragment,
    validate_derived_scratch_root,
)
from algobench.paths import (
    formal_calibration_pair_sufficient_root,
)


DAY = "2024-01-02"


@pytest.fixture
def short_tmp_path() -> Path:
    # PyArrow on Windows still applies MAX_PATH to path strings.
    with tempfile.TemporaryDirectory(prefix="sirui-day-") as value:
        yield Path(value)


def _calibration(code: str) -> CalibrationSufficientResult:
    values = {
        column: (
            DAY
            if column == "date"
            else code
            if column == "code"
            else "B"
            if column == "side"
            else pd.Timestamp(f"{DAY} 09:31:00")
            if column == "cancel_ts"
            else 1.0
        )
        for column in REAL_COLUMNS
    }
    return CalibrationSufficientResult(
        rows=pa.Table.from_pandas(pd.DataFrame([values]), preserve_index=False),
        candidate_hash=f"pair_candidate_fingerprint_v5:{code}",
        training_rows_before_qty=1,
        training_rows_after_qty=1,
        dropped_nontraining_rows=0,
        source_metadata={
            "price_unit_semantics": "normalized_quote_tick_v1",
            "quote_metadata_schema_version": "formal_quote_tick_metadata_v1",
            "quote_metadata_hash": "a" * 64,
            "quote_rule_sha256": "b" * 64,
            "raw_units_per_tick": 100,
            "pair_candidate_fingerprint_version": (
                "pair_candidate_fingerprint_v5"
            ),
            "candidate_policy_schema_version": "fixed_candidate_policy_v1",
            "candidate_policy_hash": "c" * 64,
            "price_semantics_version": "continuous_price_no_hard_gate_v1",
        },
    )


def _fragments(scratch: Path, run_id: str, code: str):
    calibration = write_calibration_fragment(
        scratch,
        run_id=run_id,
        date=DAY,
        code=code,
        result=_calibration(code),
    )
    gate_values = {
        column: (
            DAY
            if column == "date"
            else code
            if column == "code"
            else "cancel_first"
            if column == "sequence_mode"
            else "cancelled"
            if column == "quantity_selected_source"
            else "fixed_candidate_policy_v1"
            if column == "candidate_policy_schema_version"
            else "a" * 64
            if column in {"candidate_policy_hash", "quote_tick_rule_hash"}
            else "B"
            if column == "side"
            else pd.Timestamp(f"{DAY} 09:31:00")
            if column in {"cancel_ts", "replacement_submit_ts"}
            else 1
            if pa.types.is_integer(
                FIXED_POLICY_KERNEL_ARROW_SCHEMA.field(column).type
            )
            else False
            if pa.types.is_boolean(
                FIXED_POLICY_KERNEL_ARROW_SCHEMA.field(column).type
            )
            else 1.0
        )
        for column in FIXED_POLICY_KERNEL_PERSISTED_COLUMNS
    }
    gate = write_derived_fragment(
        scratch,
        run_id=run_id,
        kind=GATE_CALIBRATION_KIND,
        date=DAY,
        code=code,
        table=pa.Table.from_pylist(
            [gate_values],
            schema=FIXED_POLICY_KERNEL_ARROW_SCHEMA,
        ),
        schema_version=FIXED_POLICY_KERNEL_SUFFICIENT_SCHEMA_VERSION,
        logical_fingerprint=f"gate:{code}",
    )
    return calibration, gate


def test_bucket_is_stable_and_2196_stock_layout_is_bounded() -> None:
    codes = [f"{value:06d}" for value in range(1, 2_197)]

    assert artifact_bucket("000001") == artifact_bucket("1")
    assert projected_day_component_count(codes) <= (
        len(DERIVED_FRAGMENT_KINDS) * DEFAULT_DERIVED_BUCKET_COUNT
    )


def test_gate_projection_combines_chunked_arrays_before_record_batch_write() -> None:
    projected = _gate_projected_array(
        pa.chunked_array([[1.0], [2.0]]),
        pa.float64(),
    )

    assert isinstance(projected, pa.Array)
    assert projected.to_pylist() == [1.0, 2.0]
    batch = pa.RecordBatch.from_arrays([projected], names=["value"])
    assert batch.num_rows == 2


def test_day_bucket_root_is_window_isolated(tmp_path: Path) -> None:
    assert formal_day_bucket_root(tmp_path, DAY) == (
        tmp_path
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / "win_0930_1030"
        / f"date={DAY}"
    )
    assert formal_day_bucket_root(
        tmp_path,
        DAY,
        window_token="win_0930_0933",
    ) == (
        tmp_path
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / "win_0930_0933"
        / f"date={DAY}"
    )


def test_scratch_root_is_explicit_separate_and_never_raw_l2(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="explicitly configured"):
        validate_derived_scratch_root("")
    with pytest.raises(ValueError, match="differ from output"):
        validate_derived_scratch_root(tmp_path, output_root=tmp_path)

    fragment = _fragments(tmp_path / "scratch", "run-a", "000001")[0]
    metadata = pq.read_metadata(fragment.path).metadata
    descriptor = json.loads(metadata[b"sirui_derived_fragment"])
    assert descriptor["contains_raw_l2_rows"] is False
    assert descriptor["kind"] == CALIBRATION_KIND


def test_day_merge_publishes_one_manifest_and_cleans_only_owned_fragments(
    short_tmp_path: Path,
) -> None:
    short_root = short_tmp_path
    scratch = short_root / "s"
    output = short_root / "o"
    fragments = (
        *_fragments(scratch, "run-a", "000001"),
        *_fragments(scratch, "run-a", "000002"),
    )
    foreign = scratch / "foreign" / "keep.txt"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("keep", encoding="utf-8")

    committed = merge_day_fragments(
        fragments,
        output_root=output,
        scratch_root=scratch,
        date=DAY,
        bucket_count=4,
    )

    assert committed.component_count <= len(DERIVED_FRAGMENT_KINDS) * 4
    assert committed.manifest_path == formal_day_bucket_root(output, DAY) / (
        "manifest.json"
    )
    assert foreign.read_text(encoding="utf-8") == "keep"
    assert not any(Path(fragment.path).exists() for fragment in fragments)
    table, entry = read_day_bucket_table(
        output,
        kind=CALIBRATION_KIND,
        date=DAY,
        code="000002",
    )
    assert table.num_rows == 1
    assert int(entry["row_count"]) == 1
    gate_table, gate_entry = read_day_bucket_table(
        output,
        kind=GATE_CALIBRATION_KIND,
        date=DAY,
        code="000002",
    )
    assert gate_table.num_rows == 1
    assert int(gate_entry["row_count"]) == 1
    restored_calibration, metadata = read_calibration_sufficient(
        formal_calibration_pair_sufficient_root(output, "000002", DAY)
    )
    assert restored_calibration.rows.num_rows == 1
    assert metadata["code"] == "000002"


def test_bucket_failure_keeps_previous_day_visible_and_failed_fragments(
    short_tmp_path: Path,
) -> None:
    short_root = short_tmp_path
    scratch = short_root / "s"
    output = short_root / "o"
    first = _fragments(scratch, "run-a", "000001")
    merge_day_fragments(
        first,
        output_root=output,
        scratch_root=scratch,
        date=DAY,
        bucket_count=4,
    )
    before, _ = read_day_bucket_table(
        output, kind=CALIBRATION_KIND, date=DAY, code="000001"
    )
    second = _fragments(scratch, "run-b", "000002")

    with pytest.raises(RuntimeError, match="synthetic day bucket"):
        merge_day_fragments(
            second,
            output_root=output,
            scratch_root=scratch,
            date=DAY,
            bucket_count=4,
            fail_after_components=0,
        )

    after, _ = read_day_bucket_table(
        output, kind=CALIBRATION_KIND, date=DAY, code="000001"
    )
    assert before.equals(after)
    assert all(Path(fragment.path).is_file() for fragment in second)
