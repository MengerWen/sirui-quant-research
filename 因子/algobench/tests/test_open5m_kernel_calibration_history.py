from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
import sys
import tarfile

import numpy as np
import pandas as pd
import pytest

from algobench.event_windows import canonicalize_event_block


def test_parquet_fitter_checks_exact_bytes_and_consumes_canonical_stock_dates(tmp_path):
    from algobench.formal_kernel_fit_native import parquet_fit_build
    from pyarrow import table, string, large_string, array
    import pyarrow.parquet as pq
    import hashlib

    build = parquet_fit_build()
    if not build:
        pytest.skip("native Parquet fitter is not installed")
    day = "2026-04-22"
    path = tmp_path / "深市摘要.parquet"
    pq.write_table(table({"date": array([day]*3, large_string()),
        "code": array(["000003","000001","000002"], string()),
        "k__median": [2.0,6.0,None], "k__positive_count": [2,3,0],
        "k__zero_count": [1,0,0], "k__missing_count": [0,0,1]}),path)
    file = dict(date=day,path=str(path),bytes=path.stat().st_size,stock_days=3,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    manifest = dict(dates=[day],scale_contract={"k":["gap","all"]},summaries=[file])
    def execute():
        return subprocess.run([str(build[0]),"--parquet-manifest","-"],input=json.dumps(manifest),
                              encoding="utf-8",capture_output=True)
    result = execute()
    assert result.returncode == 0, result.stderr
    scale = json.loads(result.stdout)["scales"]["k"]
    assert (scale["m"], scale["finite_positive_count"], scale["defined_stock_day_count"]) == (4.0,5,2)
    file["sha256"] = "0"*64
    rejected = execute()
    assert rejected.returncode != 0 and "checksum" in rejected.stderr


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load_script(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


runner = _load_script("run_open5m_kernel_calibration_szse_history")
builder = _load_script("build_open5m_kernel_calibration_result")
comparator = _load_script("compare_open5m_kernel_calibration_exact")
scales = _load_script("calibrate_kernel_scales")


CONFIG = (
    REPO_ROOT
    / "因子/algobench/configs/formal_kernel_calibration_open5m_2024_2026q2_v1.yaml"
)


def _calendar() -> tuple[str, ...]:
    parts = []
    for year, count in ((2024, 242), (2025, 243), (2026, 116)):
        start = "2024-01-02" if year == 2024 else f"{year}-01-02"
        values = pd.bdate_range(start, periods=count).strftime("%Y-%m-%d").tolist()
        parts.extend(values)
    parts[0] = "2024-01-02"
    parts[-1] = "2026-06-30"
    return tuple(parts)


def test_quarter_end_audit_dates_are_mechanical_last_trading_days():
    dates = (
        "2024-01-02",
        "2024-03-29",
        "2024-04-01",
        "2024-06-28",
        "2024-07-01",
        "2024-09-30",
        "2024-10-08",
        "2024-12-31",
        "2025-01-02",
        "2025-03-31",
    )
    assert runner.quarter_end_audit_dates(dates) == (
        "2024-03-29",
        "2024-06-28",
        "2024-09-30",
        "2024-12-31",
        "2025-03-31",
    )


def _summary(day: str, code: str) -> dict[str, object]:
    row: dict[str, object] = {
        "date": day,
        "code": code,
        "candidate_edge_count": 2,
        "sequence_cancel_first_count": 1,
        "sequence_replace_first_count": 1,
    }
    for index, name in enumerate(scales.REGISTERED_SCALE_DEFAULTS, start=1):
        row[f"{name}__median"] = float(index)
        row[f"{name}__positive_count"] = 2
        row[f"{name}__zero_count"] = 0
        row[f"{name}__missing_count"] = 0
    return row


def _fragment(day: str, code: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": [day],
            "code": [code],
            "cancel_order_id": [1],
            "cancel_seq": [10],
            "cancel_ts": [pd.Timestamp(f"{day} 09:30:10")],
            "replacement_order_id": [2],
            "replacement_submit_seq": [11],
            "replacement_submit_ts": [pd.Timestamp(f"{day} 09:30:11")],
            "sequence_mode": ["cancel_first"],
            "price_gate_lane": ["limit_tick"],
            "abs_delta_t_seconds": [1.0],
            "abs_delta_event_count": [1.0],
            "quantity_distance_fraction": [0.1],
            "ordinary_price_distance_ticks": [1.0],
            "bbo_distance_ticks": [1.0],
            "special_marketability_tick_gap": [float("nan")],
        }
    )


class _CalibrationView:
    def __init__(self, frame: pd.DataFrame) -> None:
        self.frame = frame.reset_index(drop=True)

    def array(self, column: str):
        return self.frame[column].to_numpy()

    def pandas_row_hash_bytes(self, columns) -> bytes:
        return pd.util.hash_pandas_object(
            self.frame.loc[:, list(columns)], index=False
        ).to_numpy(dtype="<u8", copy=False).tobytes()


def test_stock_cursor_six_kernel_histograms_match_projected_stream(tmp_path):
    import os
    from algobench.formal_pair_stream import produce_pair_candidate_stream
    from test_formal_pair_reducers import _store, DAY

    build = os.environ.get("PAIR_NATIVE_TEST_BUILD")
    if not build:
        pytest.skip("requires an explicitly compiled pair engine")
    lifecycle, prestate, _, _ = _store(tmp_path, replacements=9)
    config = scales.load_full_period_calibration_config(CONFIG)
    results = []
    for manifest in (None, build):
        sink = runner._StreamingCalibrationSummarySink(tmp_path, run_id="cursor", date=DAY,
                                                      code="000001", config=config)
        with runner.kernel_pair_execution(manifest):
            produce_pair_candidate_stream(lifecycle, prestate, sinks=(sink,), date=DAY, code="000001",
                                          projected_columns=runner.CALIBRATION_SUMMARY_STREAM_COLUMNS,
                                          full_enumeration_audit=False)
        results.append(sink.result)
    expected, actual = results
    assert expected.summary["candidate_edge_count"] > 0
    assert actual.logical_fingerprint == expected.logical_fingerprint
    assert actual.logical_fingerprint_kind == expected.logical_fingerprint_kind
    pd.testing.assert_series_equal(pd.Series(actual.summary), pd.Series(expected.summary), check_exact=True)


def test_streaming_stock_day_summary_is_exact_and_batch_invariant(tmp_path):
    config = scales.load_full_period_calibration_config(CONFIG)
    frame = pd.concat(
        [
            _fragment("2024-01-02", "000001"),
            _fragment("2024-01-02", "000001").assign(
                cancel_order_id=3,
                cancel_seq=12,
                replacement_order_id=4,
                replacement_submit_seq=13,
                sequence_mode="replace_first",
                price_gate_lane="special_or_marketable",
                abs_delta_t_seconds=0.0,
                abs_delta_event_count=2.0,
                quantity_distance_fraction=0.0,
                ordinary_price_distance_ticks=np.nan,
                bbo_distance_ticks=np.nan,
                special_marketability_tick_gap=3.0,
            ),
            _fragment("2024-01-02", "000001").assign(
                cancel_order_id=5,
                cancel_seq=14,
                replacement_order_id=6,
                replacement_submit_seq=15,
                abs_delta_t_seconds=3.0,
                abs_delta_event_count=0.0,
                quantity_distance_fraction=np.nan,
                ordinary_price_distance_ticks=5.0,
                bbo_distance_ticks=7.0,
            ),
        ],
        ignore_index=True,
    )
    expected = scales.summarize_open5m_calibration_stock_day(
        frame, config=config
    )

    def run(parts, *, reduce_workers=1):
        sink = runner._StreamingCalibrationSummarySink(
            tmp_path,
            run_id="calibration_streaming_test",
            date="2024-01-02",
            code="000001",
            config=config,
            reduce_workers=reduce_workers,
        )
        sink.begin(
            schema=runner.pa.schema([]),
            metadata={"date": "2024-01-02", "code": "000001"},
        )
        for part in parts:
            sink.consume_view(_CalibrationView(part))
        result = sink.finish(stats=object())
        assert not list(
            (tmp_path / "calibration_streaming_test").rglob("*.float64")
        )
        return result

    whole = run((frame,))
    split = run((frame.iloc[:1], frame.iloc[1:]))
    parallel = run(
        (frame.iloc[:1], frame.iloc[1:2], frame.iloc[2:]),
        reduce_workers=2,
    )
    assert dict(whole.summary) == expected
    assert dict(split.summary) == expected
    assert dict(parallel.summary) == expected
    assert whole.logical_fingerprint == split.logical_fingerprint
    assert whole.logical_fingerprint == parallel.logical_fingerprint
    assert len(whole.logical_fingerprint) == 64
    assert whole.logical_fingerprint_kind == "sufficient_histograms_v1"

    shard_states = []
    for part in (frame.iloc[:1], frame.iloc[1:]):
        shard = runner._StreamingCalibrationSummarySink(
            tmp_path,
            run_id="calibration_merge_shard",
            date="2024-01-02",
            code="000001",
            config=config,
        )
        shard.begin(
            schema=runner.pa.schema([]),
            metadata={"date": "2024-01-02", "code": "000001"},
        )
        shard.consume_view(_CalibrationView(part))
        shard.finish(stats=object())
        shard_states.append(shard.export_state())
    merged = runner._StreamingCalibrationSummarySink(
        tmp_path,
        run_id="calibration_merge_result",
        date="2024-01-02",
        code="000001",
        config=config,
    )
    merged.begin(
        schema=runner.pa.schema([]),
        metadata={"date": "2024-01-02", "code": "000001"},
    )
    for state in shard_states:
        merged.merge_state(state)
    merged_result = merged.finish(stats=object())
    assert dict(merged_result.summary) == expected
    assert merged_result.logical_fingerprint == whole.logical_fingerprint


def _committed_stock_day(
    root: Path,
    scratch: Path,
    *,
    day: str = "2024-01-02",
    code: str = "000001",
    revision: str = "a" * 40,
) -> tuple[Path, dict[str, object]]:
    config = scales.load_full_period_calibration_config(CONFIG)
    fragment = scratch / "run" / f"date={day}" / f"code={code}" / "fragment.parquet"
    fragment.parent.mkdir(parents=True, exist_ok=True)
    _fragment(day, code).to_parquet(fragment, index=False)
    summary = root / "stock_day_medians" / f"date={day}" / f"code={code}.parquet"
    scales.write_stock_day_median_atomic(_summary(day, code), summary)
    marker = runner.build_completion_marker(
        date=day,
        code=code,
        config_hash=config.config_hash,
        revision=revision,
        input_identity="b" * 64,
        fragment_path=fragment,
        summary_path=summary,
        metrics={"candidate_edge_count": 2},
        summary_row=_summary(day, code),
        candidate_columns=tuple(_fragment(day, code).columns),
    )
    marker_path = runner.completion_marker_path(root, day, code)
    runner.atomic_write_json(marker_path, marker)
    assert marker["summary_columns"] == list(_summary(day, code))
    return marker_path, marker


def test_history_calendar_and_cli_support_single_day_or_full_period(monkeypatch):
    dates = _calendar()
    monkeypatch.setattr(runner, "load_cancel_lag_calendar", lambda *a, **k: dates)
    assert runner.load_history_dates("reference") == dates
    assert runner.select_dates(dates, "2024-01-02", "2024-01-02") == ("2024-01-02",)
    assert runner.select_dates(dates, "2024-01-02", "2026-06-30") == dates
    args = runner.build_parser().parse_args(
        [
            "--config", str(CONFIG), "--start-date", "2024-01-02",
            "--end-date", "2024-01-02", "--output-root", "out",
            "--scratch-root", "scratch",
        ]
    )
    assert (args.start_date, args.end_date) == ("2024-01-02", "2024-01-02")
    assert args.candidate_retention == "all"
    quarterly = runner.build_parser().parse_args(
        [
            "--config", str(CONFIG), "--start-date", "2024-01-02",
            "--end-date", "2024-01-02", "--output-root", "out",
            "--scratch-root", "scratch", "--candidate-retention",
            "quarterly_audit",
        ]
    )
    assert quarterly.candidate_retention == "quarterly_audit"
    reusable = runner.build_parser().parse_args(
        [
            "--config", str(CONFIG), "--start-date", "2024-01-02",
            "--end-date", "2024-01-02", "--output-root", "out",
            "--scratch-root", "scratch", "--reuse-root", "first",
            "--reuse-root", "second", "--reuse-compatible-revision", "abc",
        ]
    )
    assert reusable.reuse_root == [Path("first"), Path("second")]


def test_query_plan_is_exactly_the_open_five_minute_interval():
    plan = runner.build_calibration_query_plan("2024-01-02", ("000001",))
    for interval in plan.data_time_intervals_by_table.values():
        assert interval == (
            runner.DataTimeInterval(
                "2024-01-02 09:30:00", "2024-01-02 09:35:00"
            ),
        )
    assert plan.data_time_upper_bound is None
    assert plan.code_range_page_size == 80 and plan.adaptive_page_size
    assert plan.table_parallelism == 1
    assert dict(plan.stream_query_shards_by_table) == {}
    assert plan.order_by_code_only is False
    assert plan.prestart_compute_pool is True


def test_query_plan_pages_szse_codes_without_in_lists_or_sorting():
    from snapshot.io import build_select_sql

    codes = tuple(f"{value:06d}" for value in range(1, 651)) + ("300001", "300002")
    plan = runner.build_calibration_query_plan("2024-01-02", codes)
    pages = plan.code_range_pages()
    assert [len(page) for page in pages] == [80] * 8 + [10, 2]
    for page in pages:
        for table in ("order", "trade", "cancel"):
            sql = build_select_sql(plan.code_range_spec(table, page))
            assert sql.count("date = '2024-01-02'") == 1
            assert f"code >= '{page[0]}' AND code <= '{page[-1]}'" in sql
            assert " IN (" not in sql and "ORDER BY" not in sql


def test_calibration_event_block_matches_general_canonicalization():
    day = "2024-01-02"
    order = pd.DataFrame(
        {
            "seq": [1, 3],
            "channel_no": [2014, 2014],
            "code": [b"000001", b"000001"],
            "qty": [100, 80],
            "price": [10.0, 10.01],
            "data_time": [
                f"{day} 09:30:00.000",
                f"{day} 09:30:00.020",
            ],
            "side": [b"b", b"s"],
            "order_id": [101, 102],
            "ord_type": [b"limit", b"limit"],
        }
    )
    trade = pd.DataFrame(
        {
            "seq": [4],
            "channel_no": [2014],
            "code": [b"000001"],
            "qty": [20],
            "price": [10.01],
            "data_time": [f"{day} 09:30:00.030"],
            "bid_id": [101],
            "ask_id": [102],
        }
    )
    cancel = pd.DataFrame(
        {
            "seq": [2],
            "channel_no": [2014],
            "code": [b"000001"],
            "qty": [10],
            "data_time": [f"{day} 09:30:00.010"],
            "order_id": [101],
        }
    )
    general = canonicalize_event_block(
        runner.build_event_stream(order, trade, cancel),
        window_spec=runner._load_open5m_window_cached(),
    )
    specialized = runner.build_calibration_event_block(
        order,
        trade,
        cancel,
        date=day,
        code="000001",
    )

    pd.testing.assert_frame_equal(
        general.frame.loc[:, specialized.frame.columns],
        specialized.frame,
        check_exact=True,
    )
    assert specialized.context_positions.size == 0
    assert specialized.future_positions.size == 0
    assert specialized.evidence_positions.tolist() == list(range(4))


def test_resume_requires_every_identity_and_artifact_hash(tmp_path):
    marker_path, marker = _committed_stock_day(tmp_path / "out", tmp_path / "scratch")
    expected = runner.completion_identity(marker)
    assert runner.load_resumable_completion(marker_path, expected)["status"] == "complete"
    with pytest.raises(ValueError, match="identity mismatch"):
        runner.load_resumable_completion(
            marker_path, {**expected, "input_identity": "c" * 64}
        )
    Path(marker["fragment_path"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="artifact hash mismatch"):
        runner.load_resumable_completion(marker_path, expected)


def test_calibration_hot_root_is_stable_local_and_disjoint(tmp_path, monkeypatch):
    output_root = tmp_path / "persistent-output"
    scratch_root = tmp_path / "persistent-scratch"
    configured = tmp_path / "local-hot"
    monkeypatch.setattr(runner, "_filesystem_type", lambda path: "ext4")
    first = runner.resolve_calibration_hot_root(
        configured=configured,
        output_root=output_root,
        scratch_root=scratch_root,
        revision="a" * 40,
        config_hash="b" * 64,
    )
    second = runner.resolve_calibration_hot_root(
        configured=configured,
        output_root=output_root,
        scratch_root=scratch_root,
        revision="a" * 40,
        config_hash="b" * 64,
    )
    assert first == second
    assert first.parent == configured.resolve()

    monkeypatch.setattr(runner, "_filesystem_type", lambda path: "fuse.s3fs")
    with pytest.raises(ValueError, match="local filesystem"):
        runner.resolve_calibration_hot_root(
            configured=configured,
            output_root=output_root,
            scratch_root=scratch_root,
            revision="a" * 40,
            config_hash="b" * 64,
        )

    monkeypatch.setattr(runner, "_filesystem_type", lambda path: "ext4")
    with pytest.raises(ValueError, match="disjoint"):
        runner.resolve_calibration_hot_root(
            configured=output_root / "hot",
            output_root=output_root,
            scratch_root=scratch_root,
            revision="a" * 40,
            config_hash="b" * 64,
        )


def test_date_publish_compacts_stock_days_and_preserves_candidate_bytes(tmp_path):
    hot_output = tmp_path / "hot" / "output"
    hot_scratch = tmp_path / "hot" / "scratch"
    output_root = tmp_path / "persistent-output"
    scratch_root = tmp_path / "persistent-scratch"
    day = "2024-01-02"
    revision = "a" * 40
    config_hash = scales.load_full_period_calibration_config(CONFIG).config_hash
    originals = {}
    for code in ("000001", "000002"):
        _, marker = _committed_stock_day(
            hot_output,
            hot_scratch,
            day=day,
            code=code,
            revision=revision,
        )
        originals[code] = Path(str(marker["fragment_path"])).read_bytes()

    universe_hash = runner.sequence_hash([f"{day}|000001", f"{day}|000002"])
    receipt = runner.publish_completed_date(
        hot_output_root=hot_output,
        hot_scratch_root=hot_scratch,
        output_root=output_root,
        scratch_root=scratch_root,
        run_id="run",
        day=day,
        expected_codes=("000001", "000002"),
        config_hash=config_hash,
        revision=revision,
        source_universe_sha256=universe_hash,
    )
    receipt_path = runner.completed_date_receipt_path(output_root, day)
    assert receipt_path.is_file()
    assert receipt["stock_day_count"] == 2
    summary_path = Path(str(receipt["summary_path"]))
    assert summary_path.is_file()
    summary = pd.read_parquet(summary_path).sort_values("code")
    assert list(summary.columns[: len(_summary(day, "000001"))]) == list(
        _summary(day, "000001")
    )
    assert summary["code"].astype(str).str.zfill(6).tolist() == ["000001", "000002"]
    assert summary["input_identity"].tolist() == ["b" * 64, "b" * 64]
    assert not list((output_root / "completed").rglob("code=*.json"))
    assert len(list(output_root.rglob("*.*"))) == 3
    assert len(list(scratch_root.rglob("*.tar"))) == 1
    assert not (hot_output / "completed" / f"date={day}").exists()
    assert not (hot_output / "stock_day_medians" / f"date={day}").exists()
    assert not (hot_scratch / "run" / f"date={day}").exists()

    with tarfile.open(str(receipt["archive_path"]), "r:") as archive:
        for code, expected_bytes in originals.items():
            member = archive.extractfile(
                f"date={day}/code={code}/open5m_kernel_calibration_candidates.parquet"
            )
            assert member is not None
            assert member.read() == expected_bytes

    expected_identity = {
        "config_hash": config_hash,
        "revision": revision,
        "date": day,
        "source_universe_sha256": universe_hash,
    }
    assert runner.load_completed_date_receipt(
        receipt_path, expected_identity
    )["status"] == "complete"
    with pytest.raises(ValueError, match="identity mismatch"):
        runner.load_completed_date_receipt(
            receipt_path,
            {**expected_identity, "revision": "c" * 40},
        )
    summary_path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="artifact hash mismatch"):
        runner.load_completed_date_receipt(receipt_path, expected_identity)


def test_date_publish_retains_sufficient_statistics_without_non_audit_archive(
    tmp_path,
):
    hot_output = tmp_path / "hot" / "output"
    hot_scratch = tmp_path / "hot" / "scratch"
    output_root = tmp_path / "persistent-output"
    scratch_root = tmp_path / "persistent-scratch"
    day = "2024-01-02"
    revision = "a" * 40
    config_hash = scales.load_full_period_calibration_config(CONFIG).config_hash
    codes = ("000001", "000002")
    for code in codes:
        _committed_stock_day(
            hot_output,
            hot_scratch,
            day=day,
            code=code,
            revision=revision,
        )

    universe_hash = runner.sequence_hash([f"{day}|{code}" for code in codes])
    receipt = runner.publish_completed_date(
        hot_output_root=hot_output,
        hot_scratch_root=hot_scratch,
        output_root=output_root,
        scratch_root=scratch_root,
        run_id="run",
        day=day,
        expected_codes=codes,
        config_hash=config_hash,
        revision=revision,
        source_universe_sha256=universe_hash,
        candidate_retention_policy="quarterly_audit",
        retain_candidate_archive=False,
    )

    assert receipt["archive_retained"] is False
    assert receipt["archive_path"] is None
    assert receipt["archive_sha256"] is None
    assert receipt["archive_bytes"] == 0
    assert receipt["candidate_fragment_bytes"] > 0
    assert len(receipt["candidate_fingerprint_manifest_sha256"]) == 64
    assert not scratch_root.exists() or not list(scratch_root.rglob("*"))
    summary = pd.read_parquet(receipt["summary_path"])
    assert summary["fragment_logical_fingerprint"].str.len().eq(64).all()
    assert summary["fragment_sha256"].str.len().eq(64).all()
    assert not (hot_scratch / "run" / f"date={day}").exists()

    expected_identity = {
        "config_hash": config_hash,
        "revision": revision,
        "date": day,
        "source_universe_sha256": universe_hash,
    }
    loaded = runner.load_completed_date_receipt(
        runner.completed_date_receipt_path(output_root, day),
        expected_identity,
        candidate_retention_policy="quarterly_audit",
        archive_required=False,
    )
    assert loaded is not None and loaded["status"] == "complete"
    reused_root = tmp_path / "reused-output"
    imported = runner.import_compatible_completed_date(
        source_root=output_root,
        output_root=reused_root,
        day=day,
        config_hash=config_hash,
        revision="c" * 40,
        source_universe_sha256=universe_hash,
        candidate_retention_policy="quarterly_audit",
        archive_required=False,
        compatible_revisions=(revision,),
    )
    assert imported is not None
    assert imported["revision"] == "c" * 40
    assert imported["reuse"]["source_revision"] == revision
    assert Path(imported["summary_path"]).parent.parent == reused_root
    assert Path(imported["date_median_path"]).parent.parent == reused_root
    assert runner.load_completed_date_receipt(
        runner.completed_date_receipt_path(reused_root, day),
        {
            "config_hash": config_hash,
            "revision": "c" * 40,
            "date": day,
            "source_universe_sha256": universe_hash,
        },
        candidate_retention_policy="quarterly_audit",
        archive_required=False,
    ) is not None
    with pytest.raises(ValueError, match="not explicitly compatible"):
        runner.import_compatible_completed_date(
            source_root=output_root,
            output_root=tmp_path / "rejected-output",
            day=day,
            config_hash=config_hash,
            revision="d" * 40,
            source_universe_sha256=universe_hash,
            candidate_retention_policy="quarterly_audit",
            archive_required=False,
            compatible_revisions=("e" * 40,),
        )
    universe = pd.DataFrame({"date": [day, day], "code": list(codes)})
    universe.to_parquet(output_root / "SOURCE_UNIVERSE.parquet", index=False)
    compacted = builder.collect_committed_stock_days(
        output_root,
        expected_universe=universe,
        config_hash=config_hash,
        revision=revision,
        candidate_retention_policy="quarterly_audit",
        audit_dates=(),
    )
    assert [item["code"] for item in compacted] == list(codes)
    comparison = comparator.compare_runs(
        output_root,
        output_root,
        date=day,
        result_path=output_root / "EXACT_COMPARISON.json",
        progress_path=output_root / "comparison_progress.json",
    )
    assert comparison["status"] == "exact_sufficient_statistics_equivalence"
    assert comparison["candidate_archive_members"] == 0
    assert comparison["candidate_rows_fingerprint_verified"] == 4
    with pytest.raises(ValueError, match="retention policy mismatch"):
        runner.load_completed_date_receipt(
            runner.completed_date_receipt_path(output_root, day),
            expected_identity,
            candidate_retention_policy="all",
            archive_required=True,
        )


def test_atomic_fragment_publish_and_progress_workload(tmp_path):
    target = tmp_path / "fragment.parquet"
    runner.atomic_publish_bytes(target, b"first")
    runner.atomic_publish_bytes(target, b"second")
    assert target.read_bytes() == b"second"
    progress = runner.build_progress_payload(
        selected_dates=("2024-01-02",),
        completed_dates=("2024-01-02",),
        markers=[
            {
                "metrics": {
                    "stage_wall_seconds": {
                        "normalization": 1.0,
                        "candidate_build": 2.0,
                        "fragment_write": 0.5,
                        "stock_day_reduce": 0.25,
                    },
                    "stage_cpu_seconds": {"normalization": 0.8},
                    "raw_event_count": 10,
                    "candidate_edge_count": 3,
                    "output_bytes": 100,
                    "peak_rss_bytes": 200,
                }
            }
        ],
        doris_telemetry=[{"elapsed_seconds": 4.0, "rows": 10}],
        date_reduce_wall_seconds=0.75,
        date_reduce_cpu_seconds=0.5,
    )
    assert progress["workload"] == {
        "stock_day_count": 1,
        "raw_event_count": 10,
        "candidate_edge_count": 3,
        "output_bytes": 100,
        "peak_rss_bytes": 200,
    }
    assert progress["stage_wall_seconds"]["doris_read"] == 4.0
    assert progress["stage_wall_seconds"]["date_reduce"] == 0.75


def test_explicit_no_data_stock_days_are_committed_with_empty_identity(tmp_path):
    consumer = runner.CalibrationStockDayConsumer(
        str(CONFIG),
        str(tmp_path / "out"),
        str(tmp_path / "scratch"),
        "calibration_test_empty",
        "a" * 40,
    )
    committed = runner.commit_no_data_stock_days(
        consumer,
        day="2024-01-02",
        expected_codes=("000001", "000002"),
        records=(
            SimpleNamespace(
                consumer="open5m_kernel_calibration",
                code="000001",
                status="skipped_no_data",
            ),
            SimpleNamespace(
                consumer="open5m_kernel_calibration",
                code="000002",
                status="done",
            ),
        ),
    )
    assert committed == ("000001",)
    marker_path = runner.completion_marker_path(
        tmp_path / "out", "2024-01-02", "000001"
    )
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["metrics"]["raw_event_count"] == 0
    assert marker["metrics"]["candidate_edge_count"] == 0
    assert pd.read_parquet(marker["fragment_path"]).empty
    assert pd.read_parquet(marker["summary_path"]).iloc[0][
        "candidate_edge_count"
    ] == 0


def test_result_builder_writes_bundle_and_rejects_incomplete_or_corrupt_inputs(tmp_path):
    root, scratch = tmp_path / "out", tmp_path / "scratch"
    marker_path, marker = _committed_stock_day(root, scratch)
    universe = pd.DataFrame({"date": ["2024-01-02"], "code": ["000001"]})
    result = builder.build_calibration_result(
        output_root=root,
        config_path=CONFIG,
        expected_dates=("2024-01-02",),
        expected_universe=universe,
        revision="a" * 40,
    )
    assert result["status"] == "complete"
    bundle_path = root / "FROZEN_KERNEL_SCALE_BUNDLE.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    builder.validate_bundle_hash(bundle)
    assert not ({"selection", "stability"} & set(bundle))

    with pytest.raises(ValueError, match="missing dates"):
        builder.build_calibration_result(
            output_root=root,
            config_path=CONFIG,
            expected_dates=("2024-01-02", "2024-01-03"),
            expected_universe=universe,
            revision="a" * 40,
        )

    duplicate = root / "completed" / "duplicate.json"
    runner.atomic_write_json(duplicate, marker)
    with pytest.raises(ValueError, match="duplicate stock-day"):
        builder.collect_committed_stock_days(
            root,
            expected_universe=universe,
            config_hash=scales.load_full_period_calibration_config(CONFIG).config_hash,
            revision="a" * 40,
        )
    duplicate.unlink()

    drifted = dict(marker)
    drifted["config_hash"] = "d" * 64
    runner.atomic_write_json(marker_path, drifted)
    with pytest.raises(ValueError, match="config drift"):
        builder.collect_committed_stock_days(
            root,
            expected_universe=universe,
            config_hash=scales.load_full_period_calibration_config(CONFIG).config_hash,
            revision="a" * 40,
        )
    runner.atomic_write_json(marker_path, marker)

    bad_fragment = _fragment("2024-01-02", "000001")
    bad_fragment["forward_return"] = 0.01
    bad_fragment.to_parquet(marker["fragment_path"], index=False)
    marker["fragment_sha256"] = runner.sha256_file(Path(marker["fragment_path"]))
    runner.atomic_write_json(marker_path, marker)
    with pytest.raises(ValueError, match="forbidden label"):
        builder.collect_committed_stock_days(
            root,
            expected_universe=universe,
            config_hash=scales.load_full_period_calibration_config(CONFIG).config_hash,
            revision="a" * 40,
        )

    bundle["scales"]["theta_wall_seconds"]["theta"] += 1.0
    with pytest.raises(ValueError, match="bundle hash mismatch"):
        builder.validate_bundle_hash(bundle)


def test_result_builder_reads_compacted_date_layout(tmp_path):
    hot_output = tmp_path / "hot" / "output"
    hot_scratch = tmp_path / "hot" / "scratch"
    output_root = tmp_path / "persistent-output"
    scratch_root = tmp_path / "persistent-scratch"
    day = "2024-01-02"
    revision = "a" * 40
    codes = ("000001", "000002")
    config_hash = scales.load_full_period_calibration_config(CONFIG).config_hash
    for code in codes:
        _committed_stock_day(
            hot_output,
            hot_scratch,
            day=day,
            code=code,
            revision=revision,
        )
    universe = pd.DataFrame({"date": [day, day], "code": list(codes)})
    runner.publish_completed_date(
        hot_output_root=hot_output,
        hot_scratch_root=hot_scratch,
        output_root=output_root,
        scratch_root=scratch_root,
        run_id="run",
        day=day,
        expected_codes=codes,
        config_hash=config_hash,
        revision=revision,
        source_universe_sha256=runner.sequence_hash(
            [f"{day}|{code}" for code in codes]
        ),
    )

    markers = builder.collect_committed_stock_days(
        output_root,
        expected_universe=universe,
        config_hash=config_hash,
        revision=revision,
    )
    assert [(item["date"], item["code"]) for item in markers] == [
        (day, "000001"),
        (day, "000002"),
    ]
    result = builder.build_calibration_result(
        output_root=output_root,
        config_path=CONFIG,
        expected_dates=(day,),
        expected_universe=universe,
        revision=revision,
    )
    assert result["status"] == "complete"
    assert result["stock_day_count"] == 2
    assert result["candidate_edge_count"] == 4

    legacy_root = tmp_path / "legacy-output"
    legacy_scratch = tmp_path / "legacy-scratch"
    for code in codes:
        _committed_stock_day(
            legacy_root,
            legacy_scratch,
            day=day,
            code=code,
            revision=revision,
        )
    legacy_result = builder.build_calibration_result(
        output_root=legacy_root,
        config_path=CONFIG,
        expected_dates=(day,),
        expected_universe=universe,
        revision=revision,
    )
    assert result["input_manifest_hash"] == legacy_result["input_manifest_hash"]
    assert json.loads(Path(str(result["bundle_path"])).read_text(encoding="utf-8")) == json.loads(
        Path(str(legacy_result["bundle_path"])).read_text(encoding="utf-8")
    )
    pd.testing.assert_frame_equal(
        pd.read_parquet(result["date_medians_path"]),
        pd.read_parquet(legacy_result["date_medians_path"]),
    )
