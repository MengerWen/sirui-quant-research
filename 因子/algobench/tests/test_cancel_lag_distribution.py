from __future__ import annotations

from dataclasses import replace
import importlib.util
import json
import pickle
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from algobench.cancel_lag_distribution import (
    CancelLagConsumer,
    aggregate_cancel_lag_days,
    completed_cancel_lag_dates,
    finalize_cancel_lag_day,
    load_cancel_lag_universe,
    load_cancel_lag_study_config,
    reduce_cancel_lags_from_lifecycle,
)
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_lifecycle import begin_formal_lifecycle_replay
from snapshot.events import build_event_stream
from snapshot.io import DataTimeInterval
from snapshot.scheduler import CodeDayInput, TaskRecord


CONFIG = (
    Path(__file__).resolve().parents[1]
    / "configs"
    / "open5m_cancel_lag_2026h1_v1.yaml"
)
DAY = "2026-01-05"


def _load_script(name: str):
    path = Path(__file__).resolve().parents[3] / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.removesuffix(".py"), path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_config(tmp_path: Path, **updates: object) -> Path:
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    raw.update(updates)
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def test_study_config_freezes_dates_markets_window_and_native_grid() -> None:
    config = load_cancel_lag_study_config(CONFIG)

    assert config.start.isoformat() == "2026-01-05"
    assert config.end.isoformat() == "2026-06-30"
    assert config.evidence_start.isoformat() == "09:30:00"
    assert config.evidence_end_exclusive.isoformat() == "09:35:00"
    assert config.bin_width_ms == 10
    assert config.bin_count == 30_000
    assert config.markets == ("szse", "sse", "combined")
    assert config.include_calibration_dates
    assert config.predefined_peak_times == ()


@pytest.mark.parametrize(
    "updates",
    [
        {"evidence_end_exclusive": "09:35:01"},
        {"bin_width_ms": 1},
        {"markets": ["szse", "combined"]},
        {"predefined_peak_times": [1000]},
        {"include_calibration_dates": False},
        {"end": "2026-07-01"},
    ],
)
def test_study_config_rejects_contract_drift(
    tmp_path: Path, updates: dict[str, object]
) -> None:
    with pytest.raises(ValueError):
        load_cancel_lag_study_config(_write_config(tmp_path, **updates))


def _standard_event(
    channel: int,
    seq: int,
    clock: str,
    etype: str,
    *,
    code: str = "000001",
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    qty: int = 10,
    side: str = "",
) -> dict[str, object]:
    return {
        "channel_no": channel,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} {clock}"),
        "etype": etype,
        "code": code,
        "side": side,
        "price_tick": 100_000,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": "L" if etype == "order" else "",
    }


def _replay_lifecycles(events: pd.DataFrame) -> list[pd.DataFrame]:
    spec = load_cancel_lag_study_config(CONFIG).window_spec
    outputs: list[pd.DataFrame] = []
    for _, channel in events.groupby("channel_no", sort=True):
        block = canonicalize_event_block(channel, window_spec=spec)
        windows = split_event_windows(block)
        replay = begin_formal_lifecycle_replay(windows)
        for row in block.frame.iloc[block.replay_positions].itertuples(index=False):
            replay.consume(row)
        outputs.append(replay.finish())
    return outputs


def test_reducer_counts_each_cancel_message_and_respects_open5m_boundary() -> None:
    events = pd.DataFrame(
        [
            _standard_event(1, 1, "09:29:59.990", "order", order_id=900, side="B"),
            _standard_event(1, 2, "09:30:00.010", "cancel", order_id=900),
            _standard_event(1, 10, "09:30:00.000", "order", order_id=10, side="B"),
            _standard_event(1, 11, "09:30:00.000", "cancel", order_id=10),
            _standard_event(1, 20, "09:30:00.010", "order", order_id=20, qty=20, side="S"),
            _standard_event(1, 21, "09:30:00.020", "cancel", order_id=20),
            _standard_event(1, 22, "09:30:00.030", "cancel", order_id=20),
            _standard_event(1, 30, "09:34:59.990", "order", order_id=30, side="B"),
            _standard_event(1, 31, "09:34:59.990", "cancel", order_id=30),
            _standard_event(1, 40, "09:34:59.990", "order", order_id=40, side="S"),
            _standard_event(1, 41, "09:35:00.000", "cancel", order_id=40),
            _standard_event(2, 1, "09:30:01.000", "order", order_id=1, side="B"),
            _standard_event(2, 2, "09:30:01.010", "cancel", order_id=1),
        ]
    )

    histogram = np.zeros(30_000, dtype=np.int64)
    matched = 0
    for lifecycle in _replay_lifecycles(events):
        reduced = reduce_cancel_lags_from_lifecycle(
            lifecycle, date=DAY, market="szse"
        )
        histogram += reduced.histogram
        matched += int(reduced.quality["matched_cancel_messages"])

    assert histogram.sum() == matched == 5
    assert histogram[0] == 2
    assert histogram[1] == 2
    assert histogram[2] == 1


def test_reducer_matches_direct_formal_lifecycle_cancel_event_bincount() -> None:
    events = pd.DataFrame(
        [
            _standard_event(1, 1, "09:30:00.000", "order", order_id=1, qty=20, side="B"),
            _standard_event(1, 2, "09:30:00.010", "cancel", order_id=1),
            _standard_event(1, 3, "09:30:00.020", "cancel", order_id=1),
        ]
    )
    lifecycle = _replay_lifecycles(events)[0]
    reference_lags = [
        int((pd.Timestamp(cancel["ts"]) - pd.Timestamp(row.submit_ts)).value // 1_000_000)
        for row in lifecycle.itertuples(index=False)
        for cancel in row.cancel_events
    ]
    reference = np.bincount(
        np.asarray(reference_lags, dtype=np.int64) // 10, minlength=30_000
    )

    reduced = reduce_cancel_lags_from_lifecycle(
        lifecycle, date=DAY, market="szse"
    )

    np.testing.assert_array_equal(reduced.histogram, reference)
    assert reduced.quality["negative_lag_count"] == 0
    assert reduced.quality["off_10ms_grid_count"] == 0


def _raw_frames(
    code: str, rows: list[dict[str, object]]
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    common = ["seq", "channel_no", "code", "data_time", "qty"]
    order_rows: list[dict[str, object]] = []
    trade_rows: list[dict[str, object]] = []
    cancel_rows: list[dict[str, object]] = []
    for row in rows:
        base = {
            "seq": row["seq"],
            "channel_no": row.get("channel_no", 1),
            "code": code,
            "data_time": pd.Timestamp(f"{DAY} {row['time']}"),
            "qty": row.get("qty", 10),
        }
        if row["etype"] == "order":
            order_rows.append(
                {
                    **base,
                    "price": 10.0,
                    "side": row.get("side", "B"),
                    "order_id": row["order_id"],
                    "ord_type": "L",
                }
            )
        elif row["etype"] == "trade":
            trade_rows.append(
                {
                    **base,
                    "price": 10.0,
                    "bid_id": row["bid_id"],
                    "ask_id": row["ask_id"],
                }
            )
        else:
            cancel_rows.append({**base, "order_id": row["order_id"]})
    order = pd.DataFrame(
        order_rows,
        columns=common + ["price", "side", "order_id", "ord_type"],
    )
    trade = pd.DataFrame(
        trade_rows, columns=common + ["price", "bid_id", "ask_id"]
    )
    cancel = pd.DataFrame(cancel_rows, columns=common + ["order_id"])
    return order, trade, cancel


def test_consumer_handles_szse_and_sse_identity_and_trade_missing_refs(
    tmp_path: Path,
) -> None:
    sz_rows = [
        {"etype": "order", "seq": 10, "time": "09:30:00.000", "order_id": 10},
        {"etype": "cancel", "seq": 11, "time": "09:30:00.010", "order_id": 10},
    ]
    sse_rows = [
        {"etype": "order", "seq": 10, "time": "09:30:00.000", "order_id": 7001, "side": "S"},
        {"etype": "trade", "seq": 11, "time": "09:30:00.010", "bid_id": 9999, "ask_id": 7001, "qty": 2},
        {"etype": "cancel", "seq": 12, "time": "09:30:00.020", "order_id": 7001, "qty": 8},
    ]
    consumer = CancelLagConsumer(str(CONFIG), str(tmp_path))

    sz = consumer(CodeDayInput(DAY, "000001", *_raw_frames("000001", sz_rows))).payload
    sse = consumer(CodeDayInput(DAY, "600000", *_raw_frames("600000", sse_rows))).payload

    assert sz["market"] == "szse"
    assert dict(
        zip(
            sz["histogram_nonzero_bins"],
            sz["histogram_nonzero_counts"],
            strict=True,
        )
    )[1] == 1
    assert sse["market"] == "sse"
    assert dict(
        zip(
            sse["histogram_nonzero_bins"],
            sse["histogram_nonzero_counts"],
            strict=True,
        )
    )[2] == 1
    assert sse["quality"]["trade_missing_ref_count"] > 0
    assert sse["quality"]["matched_cancel_messages"] == 1
    assert sse["quality"]["status"] == "complete"
    # The scheduler returns ConsumerOutput through a multiprocessing queue.
    pickle.dumps(sz)
    pickle.dumps(sse)


def test_consumer_fails_closed_on_orphan_cancel(tmp_path: Path) -> None:
    rows = [
        {"etype": "order", "seq": 1, "time": "09:30:00.000", "order_id": 10},
        {"etype": "cancel", "seq": 2, "time": "09:30:00.010", "order_id": 999},
    ]
    item = CodeDayInput(DAY, "000001", *_raw_frames("000001", rows))

    with pytest.raises(ValueError, match="orphan cancel"):
        CancelLagConsumer(str(CONFIG), str(tmp_path))(item)


def _task(code: str, histogram: np.ndarray) -> TaskRecord:
    config = load_cancel_lag_study_config(CONFIG)
    market = "szse" if code.startswith(("0", "3")) else "sse"
    quality = {
        "date": DAY,
        "market": market,
        "stock_count": 1,
        "channel_count": 1,
        "order_messages_in_window": int(histogram.sum()),
        "cancel_messages_in_window": int(histogram.sum()),
        "target_orders_in_window": int(histogram.sum()),
        "matched_cancel_messages": int(histogram.sum()),
        "zero_lag_count": int(histogram[0]),
        "negative_lag_count": 0,
        "off_10ms_grid_count": 0,
        "lag_ge_300s_count": 0,
        "duplicate_order_id_count": 0,
        "orphan_cancel_count": 0,
        "multi_cancel_order_count": 0,
        "trade_missing_ref_count": 0,
        "cancel_histogram_sum": int(histogram.sum()),
        "status": "complete",
    }
    return TaskRecord(
        consumer="cancel_lag",
        date=DAY,
        code=code,
        status="done",
        input_rows=2,
        elapsed_seconds=0.1,
        peak_rss_bytes=1,
        artifact_paths=(),
        payload={
            "schema_version": "open5m-cancel-lag-study-v1",
            "config_hash": config.config_hash,
            "date": DAY,
            "code": code,
            "market": market,
            "histogram": histogram,
            "quality": quality,
        },
    )


def test_day_finalizer_is_additive_atomic_resumable_and_contains_no_raw_rows(
    tmp_path: Path,
) -> None:
    sz1 = np.zeros(30_000, dtype=np.int64)
    sz2 = np.zeros(30_000, dtype=np.int64)
    sh1 = np.zeros(30_000, dtype=np.int64)
    sh2 = np.zeros(30_000, dtype=np.int64)
    sz1[0], sz2[1], sh1[1], sh2[2] = 1, 2, 3, 4
    records = [
        _task("000001", sz1),
        _task("300001", sz2),
        _task("600000", sh1),
        _task("688001", sh2),
    ]
    config_hash = load_cancel_lag_study_config(CONFIG).config_hash

    first = finalize_cancel_lag_day(
        DAY, records, output_root=tmp_path, config_hash=config_hash
    )
    second = finalize_cancel_lag_day(
        DAY, records, output_root=tmp_path, config_hash=config_hash
    )

    assert first == second
    assert completed_cancel_lag_dates(tmp_path, config_hash=config_hash) == (DAY,)
    sz = pd.read_parquet(tmp_path / "daily/market=szse" / f"date={DAY}.parquet")
    sse = pd.read_parquet(tmp_path / "daily/market=sse" / f"date={DAY}.parquet")
    combined = pd.read_parquet(
        tmp_path / "daily/market=combined" / f"date={DAY}.parquet"
    )
    dense = lambda frame: np.bincount(
        frame["lag_bin_ms"].to_numpy(dtype=np.int64) // 10,
        weights=frame["cancel_message_count"].to_numpy(dtype=np.int64),
        minlength=30_000,
    ).astype(np.int64)
    np.testing.assert_array_equal(dense(combined), dense(sz) + dense(sse))
    assert set(combined.columns) == {
        "date",
        "market",
        "lag_bin_ms",
        "cancel_message_count",
    }
    assert not {"order_id", "seq", "submit_ts", "cancel_events"}.intersection(
        combined.columns
    )

    aggregate_cancel_lag_days(tmp_path, expected_dates=[DAY])
    aggregate = pd.read_parquet(
        tmp_path / "aggregate/delta_t_combined_10ms.parquet"
    )
    assert len(aggregate) == 30_000
    assert aggregate["cancel_message_count"].sum() == 10


def test_resume_rejects_missing_or_manifest_mismatched_components(
    tmp_path: Path,
) -> None:
    histogram = np.zeros(30_000, dtype=np.int64)
    histogram[1] = 1
    config_hash = load_cancel_lag_study_config(CONFIG).config_hash
    finalize_cancel_lag_day(
        DAY, [_task("000001", histogram)], output_root=tmp_path, config_hash=config_hash
    )
    target = tmp_path / "daily/market=szse" / f"date={DAY}.parquet"
    target.unlink()

    with pytest.raises(ValueError, match="component is missing"):
        completed_cancel_lag_dates(tmp_path, config_hash=config_hash)


def test_day_finalizer_does_not_commit_failed_stock_task(tmp_path: Path) -> None:
    failed = replace(_task("000001", np.zeros(30_000, dtype=np.int64)), status="failed")
    config_hash = load_cancel_lag_study_config(CONFIG).config_hash

    with pytest.raises(ValueError, match="failed stock tasks"):
        finalize_cancel_lag_day(
            DAY, [failed], output_root=tmp_path, config_hash=config_hash
        )
    assert not (tmp_path / "daily/manifests" / f"date={DAY}.json").exists()


def test_cli_contract_requires_explicit_runtime_arguments_and_defaults_to_plan_only() -> None:
    module = _load_script("run_open5m_cancel_lag.py")
    parser = module.build_parser()
    args = parser.parse_args(
        [
            "--config", str(CONFIG),
            "--output-root", "out",
            "--scratch-root", "scratch",
            "--start", "2026-01-05",
            "--end", "2026-06-30",
            "--extract-workers", "2",
            "--compute-workers", "16",
            "--parser-threads", "4",
            "--progress-path", "progress.json",
        ]
    )

    assert not args.execute
    assert args.sse_instruments_cache.name == "xshg_instruments_20260630.parquet"
    assert args.progress_hot_root == Path("/tmp/sirui-open5m-cancel-lag-progress")
    with pytest.raises(SystemExit):
        parser.parse_args([])


def test_cli_query_plan_uses_exact_open5m_interval_and_fast_projection() -> None:
    module = _load_script("run_open5m_cancel_lag.py")

    plan = module.build_cancel_lag_query_plan(DAY, ["000001", "600000"])

    assert plan.data_time_upper_bound is None
    assert plan.tables == ("order", "trade", "cancel")
    expected_interval = (
        DataTimeInterval(f"{DAY} 09:30:00", f"{DAY} 09:35:00"),
    )
    assert all(
        plan.data_time_intervals_by_table[table] == expected_interval
        for table in plan.tables
    )
    assert "received_time" not in {
        column
        for columns in plan.columns_by_table.values()
        for column in columns
    }
    assert plan.table_parallelism == 3
    assert plan.order_by_code_only


def test_universe_merges_frozen_xshg_cache_point_in_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from algobench import formal_reference

    accepted = pd.DataFrame(
        {
            "code": ["000001"],
            "exchange": ["XSHE"],
            "security_type": ["CS"],
            "listed_date": ["1991-04-03"],
            "de_listed_date": [""],
        }
    )
    monkeypatch.setattr(
        formal_reference,
        "load_formal_dates",
        lambda _cfg, *, start_date, end_date: [DAY],
    )
    monkeypatch.setattr(
        formal_reference,
        "_read_l1_dataset",
        lambda _cfg, _dataset, *, required_columns: accepted.copy(),
    )
    extra = tmp_path / "xshg.parquet"
    pd.DataFrame(
        {
            "code": ["600000", "688001"],
            "exchange": ["XSHG", "XSHG"],
            "security_type": ["CS", "CS"],
            "listed_date": ["1999-11-10", "2026-01-06"],
            "de_listed_date": ["", ""],
        }
    ).to_parquet(extra, index=False)

    universe = load_cancel_lag_universe(
        tmp_path / "reference", [DAY], extra_instruments_path=extra
    )

    assert universe.to_dict("records") == [
        {"date": DAY, "code": "600000", "market": "sse", "exchange": "XSHG"},
        {"date": DAY, "code": "000001", "market": "szse", "exchange": "XSHE"},
    ]


def _accepted_full_calendar() -> tuple[list[str], list[str]]:
    before_h1 = [
        stamp.date().isoformat()
        for stamp in pd.date_range("2025-01-02", periods=243)
    ]
    h1 = [
        stamp.date().isoformat()
        for stamp in pd.date_range("2026-01-05", periods=115)
    ]
    h1.append("2026-06-30")
    return before_h1 + h1, h1


def test_date_contract_selects_116_day_2026h1_from_accepted_evidence(
    tmp_path: Path,
) -> None:
    module = _load_script("run_open5m_cancel_lag.py")
    full_dates, h1_dates = _accepted_full_calendar()
    source = tmp_path / "data_completeness.json"
    source.write_text(
        json.dumps({"accepted_trading_dates": full_dates}), encoding="utf-8"
    )

    loaded, selected_source, digest = module.load_accepted_study_dates(source)

    assert loaded == tuple(h1_dates)
    assert len(loaded) == 116
    assert selected_source == source.resolve()
    assert len(digest) == 64


def test_date_contract_rebuilds_omitted_list_from_l1_and_verifies_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load_script("run_open5m_cancel_lag.py")
    full_dates, h1_dates = _accepted_full_calendar()
    digest = module._sequence_hash(full_dates)
    source = tmp_path / "data_completeness.json"
    source.write_text(
        json.dumps(
            {
                "accepted_trading_date_count": 359,
                "accepted_trading_dates_sha256": digest,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        module,
        "load_cancel_lag_calendar",
        lambda _root, *, start, end: tuple(full_dates),
    )

    loaded, selected_source, source_digest = module.load_accepted_study_dates(
        source, reference_root=tmp_path / "reference"
    )

    assert loaded == tuple(h1_dates)
    assert selected_source == source.resolve()
    assert len(source_digest) == 64


def test_fact_first_report_contract_has_all_sections_without_prefilled_peaks(
    tmp_path: Path,
) -> None:
    histogram = np.zeros(30_000, dtype=np.int64)
    histogram[1] = 1
    config_hash = load_cancel_lag_study_config(CONFIG).config_hash
    finalize_cancel_lag_day(
        DAY,
        [_task("000001", histogram), _task("600000", histogram)],
        output_root=tmp_path,
        config_hash=config_hash,
    )
    aggregate_cancel_lag_days(tmp_path, expected_dates=[DAY])
    (tmp_path / "RESEARCH_MANIFEST.json").write_text(
        json.dumps(
            {
                "selected_date_count": 1,
                "start": DAY,
                "end": DAY,
                "accepted_dates_sha256": "d" * 64,
                "config_sha256": config_hash,
                "universe_sha256": "u" * 64,
                "date_source_path": "accepted-calendar.json",
            }
        ),
        encoding="utf-8",
    )
    module = _load_script("render_open5m_cancel_lag_report.py")

    path = module.render_report(tmp_path, make_figures=False)
    text = path.read_text(encoding="utf-8")

    for section in (
        "数据和信息边界",
        "116 日覆盖情况",
        "深市数据质量",
        "沪市数据质量及成交引用说明",
        "深市完整 10ms 分布",
        "沪市完整 10ms 分布",
        "沪深合计完整 10ms 分布",
        "原始分布检查点状态",
        "运行身份与证据",
    ):
        assert section in text
    for forbidden in ("1秒算法撤单", "3秒整数倍", "5秒算法撤单", "±20ms"):
        assert forbidden not in text


def test_result_builder_resolves_guard_pointer_and_enforces_complete_gates(
    tmp_path: Path,
) -> None:
    histogram = np.zeros(30_000, dtype=np.int64)
    histogram[1] = 1
    config_hash = load_cancel_lag_study_config(CONFIG).config_hash
    finalize_cancel_lag_day(
        DAY,
        [_task("000001", histogram), _task("600000", histogram)],
        output_root=tmp_path,
        config_hash=config_hash,
    )
    aggregate_cancel_lag_days(tmp_path, expected_dates=[DAY])
    manifest = {
        "accepted_dates": [DAY],
        "selected_date_count": 1,
        "start": DAY,
        "end": DAY,
        "stock_day_counts": {"szse": 1, "sse": 1, "combined": 2},
        "config_sha256": config_hash,
        "accepted_dates_sha256": "d" * 64,
        "universe_sha256": "u" * 64,
    }
    (tmp_path / "RESEARCH_MANIFEST.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (tmp_path / "BUSINESS_RUN_COMPLETE.json").write_text(
        json.dumps({"status": "complete", "wall_seconds": 1.5}),
        encoding="utf-8",
    )
    telemetry = tmp_path / "performance/query_telemetry.jsonl"
    telemetry.parent.mkdir(parents=True)
    telemetry.write_text(
        "\n".join(
            json.dumps({"table": table, "date": DAY})
            for table in ("order", "trade", "cancel")
        )
        + "\n",
        encoding="utf-8",
    )
    report = tmp_path / "report/open5m_cancel_lag_2026h1.md"
    report.parent.mkdir(parents=True)
    report.write_text("# factual report\n", encoding="utf-8")
    actual_guard = tmp_path / "actual-guard.json"
    actual_guard.write_text(
        json.dumps(
            {
                "exit_code": 0,
                "resource_usage": {
                    "cpu_usage_seconds": 2.0,
                    "memory_peak_bytes": 1024,
                },
                "scope": {"events_delta": {"oom_kill": 0}},
                "parent_slice": {"events_delta": {"oom_kill": 0}},
            }
        ),
        encoding="utf-8",
    )
    pointer = tmp_path / "guard_manifest.json"
    pointer.write_text(str(actual_guard) + "\n", encoding="utf-8")
    module = _load_script("build_open5m_cancel_lag_result.py")

    result = module.build_result(
        tmp_path,
        business_revision="abc123",
        run_id="test-run",
        guard_manifest=pointer,
        report_path=report,
    )

    assert result["status"] == "complete"
    assert result["guard_manifest_path"] == str(actual_guard.resolve())
    assert result["query_counts_by_table"] == {
        "order": 1,
        "trade": 1,
        "cancel": 1,
    }
