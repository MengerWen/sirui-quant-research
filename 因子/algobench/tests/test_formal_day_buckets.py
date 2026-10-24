from __future__ import annotations

import json
from pathlib import Path
import tempfile

import pandas as pd
import numpy as np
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


def _pipeline_fragments(scratch, code):
    from algobench.formal_derived_fragments import write_raw_bank_audit_fragments
    matches = pd.DataFrame(dict(episode_id=[7], source_order_id=[1], replacement_order_id=[3],
        W=[.8], episode_end_seq=[10], replacement_submit_seq=[12]))
    return write_raw_bank_audit_fragments(scratch, run_id="pipeline", date=DAY, code=code,
        tables=dict(f40_matching_edges=matches) if code == "000001" else {},
        metadata=dict(return_labels_read=False))


def test_pipeline_publishes_after_extraction_before_day_commit_and_keeps_every_stock(short_tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from algobench.formal_day_buckets import DayBucketPipeline, day_bucket_committed
    from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
    scratch, root = short_tmp_path / "hot", short_tmp_path / "output"
    first, second, empty = [_pipeline_fragments(scratch, code) for code in ("000001", "000002", "000003")]
    pipeline = DayBucketPipeline(output_root=root, scratch_root=scratch, date=DAY, bucket_count=8,
        target_bytes=1, scratch_hard_limit_bytes=1024**2)
    with ThreadPoolExecutor(max_workers=2) as shared:
        pipeline.observe(first, shared, extraction_finished=False)
        assert pipeline.futures == []
        assert not (pipeline.root / "manifest.json").exists()
        pipeline.observe((), shared, extraction_finished=True)
        for future in pipeline.futures:
            future.result()
        assert list((pipeline.root / "generations").rglob("*.parquet"))
        assert all(Path(value.path).exists() for value in first)
        assert not (pipeline.root / "manifest.json").exists()
        pipeline.observe(second, shared, extraction_finished=True)
        result = merge_day_fragments((*first, *second, *empty), output_root=root, scratch_root=scratch,
            date=DAY, bucket_count=8, publication_pipeline=pipeline, publication_workers=2)
    saved = json.loads(result.manifest_path.read_text())
    assert saved["metadata"]["bucket_assignment"] == "completed-stocks-byte-bounded-v1"
    assert saved["metadata"]["publication_executor"] == "shared_compute_pool"
    assert saved["metadata"]["occupied_buckets"] == 3
    assert day_bucket_committed(root, date=DAY, codes=["000001", "000002", "000003"],
        required_kinds=tuple(RAW_BANK_AUDIT_SCHEMAS), bucket_count=8)
    for code, expected in (("000001", [.8]), ("000002", []), ("000003", [])):
        table, entry = read_day_bucket_table(root, kind="f40_matching_edges", date=DAY, code=code)
        assert table["W"].to_pylist() == expected
        assert entry["metadata"] == dict(return_labels_read=False)
    assert not list(scratch.rglob("*.arrow"))


@pytest.mark.parametrize("failure", ["publication", "identity", "hot_limit", "bucket_limit"])
def test_pipeline_failure_preserves_original_fragments_and_has_no_committed_day(short_tmp_path, monkeypatch, failure):
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    from algobench import formal_day_buckets as buckets
    scratch, root = short_tmp_path / "hot", short_tmp_path / "output"
    first, second = [_pipeline_fragments(scratch, code) for code in ("000001", "000002")]
    pipeline = buckets.DayBucketPipeline(output_root=root, scratch_root=scratch, date=DAY,
        bucket_count=1 if failure == "bucket_limit" else 8, target_bytes=1,
        scratch_hard_limit_bytes=1 if failure == "hot_limit" else 1024**2)
    if failure == "publication":
        def fail(*args, **kwargs):
            raise RuntimeError("component publication failed")
        monkeypatch.setattr(buckets, "_publish_day_component", fail)
    with ThreadPoolExecutor(max_workers=2) as shared:
        with pytest.raises((ValueError, RuntimeError)):
            pipeline.observe(first, shared, extraction_finished=False)
            if failure == "identity":
                first = [replace(value, logical_fingerprint="changed") for value in first]
            pipeline.observe(second, shared, extraction_finished=False)
            buckets.merge_day_fragments((*first, *second), output_root=root, scratch_root=scratch,
                date=DAY, bucket_count=pipeline.bucket_count, publication_pipeline=pipeline)
    assert not (pipeline.root / "manifest.json").exists()
    assert all(Path(value.path).exists() for value in (*first, *second))


@pytest.mark.parametrize("publication_workers", [4, 8, 16])
@pytest.mark.parametrize("publication_executor", ["thread", "process"])
def test_raw_bank_order_audit_uses_daily_bucket_identity_and_keeps_empty_stocks(short_tmp_path, publication_workers, publication_executor, monkeypatch):
    from test_formal_f63_scale_audit import example as scale_example
    scale_frame, scale_audit = scale_example("U")
    from test_formal_response_audit import example as response_example
    response_frame, response_audit = response_example()
    from algobench.formal_raw_consensus_audit import maximum_audit
    from algobench.formal_derived_fragments import write_raw_bank_audit_fragments, RAW_BANK_AUDIT_SCHEMAS
    from algobench.formal_day_buckets import day_bucket_committed
    pieces = []
    audit = maximum_audit(np.array([3, 1, 2]), ["a", "b"],
        dict(a=[.5, 0., np.nan], b=[.5, 0., .7]),
        dict(a=[True]*3, b=[True]*3), [True]*3,
        dict(buy=[True, False, True], sell=[False, True, False], unknown=[False]*3), evidence_sink=pieces.append)
    consensus = pd.DataFrame(dict(mechanism_group=np.zeros(3, dtype=np.int8), **pieces[0]))
    matches = pd.DataFrame(dict(episode_id=[7], source_order_id=[1], replacement_order_id=[3],
        W=[.8], episode_end_seq=[10], replacement_submit_seq=[12]))
    scratch, root = short_tmp_path / "hot", short_tmp_path / "output"
    metadata = dict(consensus_groups=["all"], canonical_members={"all":["a", "b"]}, return_labels_read=False)
    fragments = []
    tables_available = dict(raw_consensus_orders=consensus, f40_matching_edges=matches, f63_scale_comparison=scale_frame,
        response_template_winners=response_frame)
    for code, tables in (("000001", tables_available), ("000002", {})):
        fragments.extend(write_raw_bank_audit_fragments(scratch, run_id="raw-audit", date=DAY,
            code=code, tables=tables, metadata=metadata))
    merge_day_fragments(fragments, output_root=root, scratch_root=scratch, date=DAY,
        bucket_count=1, window_token="win_0930_0935")
    assert day_bucket_committed(root, date=DAY, codes=["000001", "000002"],
        required_kinds=tuple(RAW_BANK_AUDIT_SCHEMAS), bucket_count=1, window_token="win_0930_0935")
    for kind in RAW_BANK_AUDIT_SCHEMAS:
        table, entry = read_day_bucket_table(root, kind=kind, date=DAY, code="000001", window_token="win_0930_0935")
        assert set(table["code"].to_pylist()) == {"000001"}
        assert entry["metadata"] == metadata
        empty, _ = read_day_bucket_table(root, kind=kind, date=DAY, code="000002", window_token="win_0930_0935")
        assert empty.num_rows == 0
        if kind == "raw_consensus_orders":
            assert table["order_id"].to_pylist() == [1, 2, 3]
            assert table["tied_member_bits"].to_pylist() == [3, 2, 3]
            assert table["runner_up"].to_pylist() == [0., None, .5]
    assert not list(scratch.rglob("*.parquet"))
    assert not list(scratch.rglob("*.arrow"))
    from algobench.formal_artifact_commit import resolve_artifact_components
    from algobench.formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION
    import hashlib
    second_root = short_tmp_path / "second"
    second = []
    for code, tables in (("000002", {}), ("000001", tables_available)):
        second.extend(write_raw_bank_audit_fragments(scratch, run_id="second-run", date=DAY,
            code=code, tables=tables, metadata=metadata))
    merge_day_fragments(second, output_root=second_root, scratch_root=scratch, date=DAY,
        bucket_count=1, window_token="win_0930_0935", publication_workers=publication_workers,
        publication_executor=publication_executor)
    identities = []
    for output in (root, second_root):
        components = resolve_artifact_components(formal_day_bucket_root(output, DAY, window_token="win_0930_0935"),
            expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION)
        identities.append({name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in components.items()})
    assert identities[0] == identities[1]
    for output in (root, second_root):
        saved = json.loads((formal_day_bucket_root(output, DAY, window_token="win_0930_0935") / "manifest.json").read_text())
        assert saved["metadata"]["component_file_sha256"] == identities[0]
        assert list(saved["metadata"]["entry_metadata_pool"].values()) == [metadata]
        assert all("metadata" not in entry and "metadata_ref" in entry
            for entries in saved["metadata"]["entries"].values() for entry in entries.values())
    assert not list((scratch / "day-bucket-publication").rglob("*.parquet"))
    from algobench.formal_raw_bank_diagnostics import verify_published_order_audits
    stock = dict(code="000001", mechanism_audit=dict(order_audit_group_order=["all"],
        directional_maxima={"all": audit}), f40_matching=[dict(matched_edge_count=1)], f63_scale_comparison=scale_audit,
        response_template_winners=response_audit)
    manifest = dict(date=DAY, factor_window_token="win_0930_0935", stock_proxy_bank_telemetry=[stock])
    import pickle
    import algobench.formal_raw_bank_diagnostics as diagnostics
    original_verify = diagnostics._verify_order_audit_component
    job_sizes = []
    stock["f40_matching"][0]["candidate_description"] = "x" * 2_000_000
    def measured_verify(job):
        job_sizes.append(len(pickle.dumps(job)))
        return original_verify(job)
    monkeypatch.setattr(diagnostics, "_verify_order_audit_component", measured_verify)
    verified = verify_published_order_audits(root, manifest)
    from algobench.formal_raw_bank_diagnostics import validate_order_audit_verification, order_audit_evidence_identity
    assert verified["evidence_sha256"] == order_audit_evidence_identity(manifest)
    assert validate_order_audit_verification(root, manifest, verified) is verified
    for changed in ({**verified, "date": "2024-01-03"}, {**verified, "row_counts": {}},
                    {**verified, "manifest": {**verified["manifest"], "file_sha256": "0" * 64}},
                    {**verified, "evidence_sha256": "0" * 64}):
        with pytest.raises(ValueError, match="completed order audit verification differs"):
            validate_order_audit_verification(root, manifest, changed)
    original_count = stock["f40_matching"][0]["matched_edge_count"]
    stock["f40_matching"][0]["matched_edge_count"] += 1
    with pytest.raises(ValueError, match="completed order audit verification differs"):
        validate_order_audit_verification(root, manifest, verified)
    stock["f40_matching"][0]["matched_edge_count"] = original_count
    bucket_path = formal_day_bucket_root(root, DAY, window_token="win_0930_0935") / "manifest.json"
    original_bytes = bucket_path.read_bytes()
    bucket_path.write_bytes(original_bytes + b"\n")
    with pytest.raises(ValueError, match="completed order audit verification differs"):
        validate_order_audit_verification(root, manifest, verified)
    bucket_path.write_bytes(original_bytes)
    def changing_verify(job):
        result = original_verify(job)
        bucket_path.write_bytes(original_bytes + b"\n")
        return result
    monkeypatch.setattr(diagnostics, "_verify_order_audit_component", changing_verify)
    with pytest.raises(ValueError, match="manifest changed during verification"):
        verify_published_order_audits(root, manifest)
    bucket_path.write_bytes(original_bytes)
    monkeypatch.setattr(diagnostics, "_verify_order_audit_component", measured_verify)
    assert max(job_sizes) < 50_000
    assert len(stock["f40_matching"][0]["candidate_description"]) == 2_000_000
    monkeypatch.setattr(diagnostics, "_verify_order_audit_component", original_verify)
    assert verified["row_counts"] == dict(raw_consensus_orders=3, f40_matching_edges=1, f63_scale_comparison=2,
        response_template_winners=len(response_frame))
    parallel = verify_published_order_audits(root, manifest, workers=2)
    import sys
    assert parallel["verification_start_method"] == ("forkserver" if sys.platform == "linux" else "spawn")
    assert parallel["row_counts"] == verified["row_counts"]
    assert parallel["manifest"] == verified["manifest"]
    assert len(parallel["component_timings"]) == 4
    assert all(row["bytes"] > 0 and row["verify_seconds"] >= 0 for row in parallel["component_timings"].values())
    stock["f40_matching"][0]["matched_edge_count"] = 2
    with pytest.raises(ValueError, match="one-to-one matching"):
        verify_published_order_audits(root, manifest, workers=2)
    manifest_path = formal_day_bucket_root(root, DAY, window_token="win_0930_0935") / "manifest.json"
    saved = json.loads(manifest_path.read_text())
    metadata_pool = saved["metadata"]["entry_metadata_pool"]
    next(iter(metadata_pool.values()))["return_labels_read"] = True
    manifest_path.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(ValueError, match="metadata reference/hash"):
        read_day_bucket_table(root, kind="raw_consensus_orders", date=DAY,
            code="000001", window_token="win_0930_0935")
    for entries in saved["metadata"]["entries"].values():
        for entry in entries.values():
            entry.pop("metadata_ref")
            entry["metadata"] = metadata
    saved["metadata"].pop("entry_metadata_encoding")
    saved["metadata"].pop("entry_metadata_pool")
    manifest_path.write_text(json.dumps(saved), encoding="utf-8")
    legacy, legacy_entry = read_day_bucket_table(root, kind="raw_consensus_orders", date=DAY,
        code="000001", window_token="win_0930_0935")
    assert legacy.num_rows == 3 and legacy_entry["metadata"] == metadata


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


@pytest.mark.parametrize("publication_executor", ["thread", "process"])
def test_day_merge_publishes_one_manifest_and_cleans_only_owned_fragments(
    short_tmp_path: Path,
    publication_executor,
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
        publication_executor=publication_executor,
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


@pytest.mark.parametrize("publication_executor", ["thread", "process"])
def test_bucket_failure_keeps_previous_day_visible_and_failed_fragments(
    short_tmp_path: Path,
    publication_executor,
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
            publication_executor=publication_executor,
        )

    after, _ = read_day_bucket_table(
        output, kind=CALIBRATION_KIND, date=DAY, code="000001"
    )
    assert before.equals(after)
    assert all(Path(fragment.path).is_file() for fragment in second)


def test_publication_readback_failure_preserves_committed_day_and_hot_evidence(short_tmp_path, monkeypatch):
    import algobench.prescreen_runtime as publication
    scratch, output = short_tmp_path / "s", short_tmp_path / "o"
    first = _fragments(scratch, "first", "000001")
    commit = merge_day_fragments(first, output_root=output, scratch_root=scratch, date=DAY)
    original_manifest = commit.manifest_path.read_bytes()
    second = _fragments(scratch, "second", "000002")
    copy = publication.shutil.copyfile
    def corrupt(source, target):
        copy(source, target)
        with Path(target).open("r+b") as stream:
            first_byte = stream.read(1)
            stream.seek(0)
            stream.write(bytes([first_byte[0] ^ 1]))
    monkeypatch.setattr(publication.shutil, "copyfile", corrupt)
    with pytest.raises(ValueError, match="publication readback mismatch"):
        merge_day_fragments(second, output_root=output, scratch_root=scratch, date=DAY,
            publication_workers=2)
    assert commit.manifest_path.read_bytes() == original_manifest
    assert all(Path(fragment.path).exists() for fragment in second)
    assert list((scratch / "day-bucket-publication").rglob("*.parquet"))


def test_verified_bucket_staging_is_released_before_next_component(short_tmp_path, monkeypatch):
    import algobench.formal_day_buckets as buckets
    from algobench.prescreen_runtime import publish_file as publish
    scratch, output = short_tmp_path / "s", short_tmp_path / "o"
    fragments = _fragments(scratch, "bounded", "000001")
    calls = []
    def bounded_publish(source, target, **kwargs):
        staged = list((scratch / "day-bucket-publication").rglob("*.parquet"))
        assert staged == [source]
        assert all(Path(fragment.path).is_file() for fragment in fragments)
        calls.append(str(target))
        return publish(source, target, **kwargs)
    monkeypatch.setattr(buckets, "publish_file", bounded_publish)
    merge_day_fragments(fragments, output_root=output, scratch_root=scratch, date=DAY,
                        publication_workers=1)
    assert len(calls) == len(fragments) and len(calls) > 1
    assert not list((scratch / "day-bucket-publication").rglob("*.parquet"))


def test_direct_day_publication_does_not_cache_absent_object_leaves(short_tmp_path, monkeypatch):
    from algobench.prescreen_runtime import ObjectPublication, sha256
    import shutil
    scratch, output = short_tmp_path / "s", short_tmp_path / "o"
    fragments = _fragments(scratch, "direct", "000001")
    publisher = ObjectPublication(str(output), "company/bucket")
    original_resolve = Path.resolve
    def checked_resolve(path, *args, **kwargs):
        if path.suffix == ".parquet" and "generations" in path.parts and not path.exists():
            raise AssertionError("object leaf lookup before PUT would populate the FUSE negative cache")
        return original_resolve(path, *args, **kwargs)
    def upload(self, source, target):
        self.target(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    monkeypatch.setattr(Path, "resolve", checked_resolve)
    monkeypatch.setattr(ObjectPublication, "upload", upload)
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, path: sha256(path))
    monkeypatch.setattr(ObjectPublication, "read_json", lambda self, path: json.loads(Path(path).read_text()))
    commit = merge_day_fragments(fragments, output_root=output, scratch_root=scratch,
        date=DAY, object_publication=publisher, publication_workers=4)
    assert commit.manifest_path.exists()
    table, _ = read_day_bucket_table(output, kind=CALIBRATION_KIND, date=DAY, code="000001")
    assert table.num_rows == _calibration("000001").rows.num_rows
