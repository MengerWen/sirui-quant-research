from __future__ import annotations

import json
import threading
import time

import pandas as pd
import pytest

from snapshot import query_plan as query_plan_module
from snapshot.io import DataTimeInterval, StreamMetrics, TABLE_COLUMNS
from snapshot.query_plan import (
    QueryPlan,
    QueryTelemetry,
    append_query_telemetry,
    iter_raw_day_by_code,
    load_raw_day,
)


def test_query_plan_is_one_day_and_never_contains_physical_batches() -> None:
    plan = QueryPlan.create("2024-01-02", ["000001", "000002", "000001"])

    assert plan.codes == ("000001", "000002")
    assert [spec.table for spec in plan.specs()] == ["order", "trade", "cancel"]
    assert all(spec.date == "2024-01-02" for spec in plan.specs())
    assert all(spec.codes == plan.codes for spec in plan.specs())


def test_query_plan_propagates_cutoff_and_bounded_table_parallelism() -> None:
    plan = QueryPlan.create(
        "2024-01-02",
        ["000001"],
        data_time_upper_bound="2024-01-02 10:30:00",
        table_parallelism=3,
    )

    assert plan.table_parallelism == 3
    assert all(
        spec.data_time_upper_bound == "2024-01-02 10:30:00"
        for spec in plan.specs()
    )


def test_query_plan_projects_explicit_allowlisted_columns() -> None:
    plan = QueryPlan.create(
        "2024-01-02",
        ["000001"],
        tables=("order", "trade"),
        columns_by_table={
            "order": ("seq", "code", "data_time"),
            "trade": ("seq", "code", "data_time", "price"),
        },
    )

    specs = plan.specs()
    assert specs[0].columns == ("seq", "code", "data_time")
    assert specs[1].columns == (
        "seq",
        "code",
        "data_time",
        "price",
    )


def test_query_plan_rejects_projection_without_code() -> None:
    with pytest.raises(ValueError, match="must include code"):
        QueryPlan.create(
            "2024-01-02",
            ["000001"],
            tables=("trade",),
            columns_by_table={"trade": ("seq", "data_time")},
        )


def test_query_plan_propagates_distinct_structured_intervals_per_table() -> None:
    factor = (DataTimeInterval(None, "2024-01-02 09:33:00"),)
    trade = (
        *factor,
        DataTimeInterval(
            "2024-01-02 09:44:00",
            "2024-01-02 09:45:00",
        ),
    )
    plan = QueryPlan.create(
        "2024-01-02",
        ["000001"],
        data_time_intervals_by_table={
            "order": factor,
            "trade": trade,
            "cancel": factor,
        },
    )
    by_table = {spec.table: spec for spec in plan.specs()}

    assert by_table["order"].data_time_intervals == factor
    assert by_table["cancel"].data_time_intervals == factor
    assert by_table["trade"].data_time_intervals == trade
    assert all(spec.data_time_upper_bound is None for spec in plan.specs())


@pytest.mark.parametrize("parallelism", [0, 4, True, 1.5])
def test_query_plan_rejects_invalid_table_parallelism(parallelism) -> None:
    with pytest.raises((TypeError, ValueError)):
        QueryPlan.create(
            "2024-01-02",
            ["000001"],
            table_parallelism=parallelism,
        )


def test_full_market_plan_has_three_specs_without_code_predicates() -> None:
    plan = QueryPlan.create("2024-01-02", None)

    assert len(plan.specs()) == 3
    assert all(spec.codes is None for spec in plan.specs())


def test_trade_only_plan_queries_trade_and_preserves_empty_table_contract(
    monkeypatch,
) -> None:
    calls: list[str] = []

    def fake_iter(spec, **kwargs):
        calls.append(spec.table)
        metrics: StreamMetrics = kwargs["metrics"]
        metrics.rows = 1
        frame = pd.DataFrame({column: [0] for column in TABLE_COLUMNS[spec.table]})
        frame["code"] = "000001"
        yield "000001", frame

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", fake_iter)
    telemetry: list[QueryTelemetry] = []
    plan = QueryPlan.create(
        "2024-01-02",
        ["000001"],
        tables=("trade",),
    )
    raw = load_raw_day(plan, telemetry_sink=telemetry.append)
    order, trade, cancel = raw.for_code("000001")

    assert plan.tables == ("trade",)
    assert calls == ["trade"]
    assert order.empty and list(order.columns) == list(TABLE_COLUMNS["order"])
    assert len(trade) == 1
    assert cancel.empty and list(cancel.columns) == list(TABLE_COLUMNS["cancel"])
    assert [item.table for item in telemetry] == ["trade"]
    assert telemetry[0].planned_tables == ("trade",)


@pytest.mark.parametrize("tables", [(), ("unknown",)])
def test_query_plan_rejects_empty_or_unknown_tables(tables) -> None:
    with pytest.raises(ValueError):
        QueryPlan.create("2024-01-02", ["000001"], tables=tables)


@pytest.mark.parametrize(
    ("date", "codes"),
    [("2024-01-32", None), ("2024-01-02", []), ("2024-01-02", ["bad"])],
)
def test_query_plan_rejects_invalid_scope(date, codes) -> None:
    with pytest.raises(ValueError):
        QueryPlan.create(date, codes)


def test_load_raw_day_calls_each_table_once_and_partitions_in_memory(monkeypatch) -> None:
    calls: list[str] = []

    def fake_iter(spec, **kwargs):
        calls.append(spec.table)
        metrics: StreamMetrics = kwargs["metrics"]
        metrics.rows = 1
        metrics.bytes_read = 10
        metrics.first_row_seconds = 0.1
        metrics.elapsed_seconds = 0.2
        metrics.peak_rss_bytes = 30
        frame = pd.DataFrame({column: [0] for column in TABLE_COLUMNS[spec.table]})
        frame["code"] = "000001"
        yield "000001", frame

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", fake_iter)
    telemetry: list[QueryTelemetry] = []
    raw = load_raw_day(
        QueryPlan.create("2024-01-02", ["000001"]),
        telemetry_sink=telemetry.append,
    )

    assert calls == ["order", "trade", "cancel"]
    assert raw.codes == ("000001",)
    assert raw.input_rows("000001") == 3
    assert [item.rows for item in telemetry] == [1, 1, 1]


def test_raw_day_take_code_transfers_parent_frame_ownership() -> None:
    plan = QueryPlan.create("2024-01-02", ["000001", "000002"])
    raw = query_plan_module.RawDaySlice(
        plan=plan,
        table_frames={
            table: {
                code: pd.DataFrame(
                    {
                        column: [code if column == "code" else 1]
                        for column in columns
                    }
                )
                for code in plan.codes or ()
            }
            for table, columns in TABLE_COLUMNS.items()
        },
    )
    before = raw.parent_retained_bytes()

    frames = raw.take_code("000001")

    assert sum(len(frame) for frame in frames) == 3
    assert all(
        "000001" not in table_frames
        for table_frames in raw.table_frames.values()
    )
    assert raw.parent_retained_bytes() < before
    with pytest.raises(RuntimeError, match="already taken"):
        raw.take_code("000001")


def test_raw_day_retained_bytes_are_measured_once_and_remain_exact(
    monkeypatch,
) -> None:
    plan = QueryPlan.create(
        "2024-01-02",
        ["000001", "000002", "000003"],
    )
    tables = {
        table: {
            "000001": pd.DataFrame(
                {
                    column: ["000001", "000001"]
                    if column == "code"
                    else [1, 2]
                    for column in columns
                }
            ),
            "000002": pd.DataFrame(columns=columns),
        }
        for table, columns in TABLE_COLUMNS.items()
    }
    measured: list[int] = []
    original = pd.DataFrame.memory_usage

    def recording_memory_usage(frame, *args, **kwargs):
        measured.append(id(frame))
        return original(frame, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "memory_usage", recording_memory_usage)
    raw = query_plan_module.RawDaySlice(plan=plan, table_frames=tables)

    assert raw.retained_accounting_measured_frame_count == 6
    assert len(measured) == 6
    assert len(set(measured)) == 6
    assert raw.parent_retained_bytes() == raw.debug_recompute_parent_retained_bytes()
    debug_measurements = len(measured)

    for code in ("000002", "000003", "000001"):
        raw.take_code(code)
        cached = raw.parent_retained_bytes()
        assert cached == raw.debug_recompute_parent_retained_bytes()
        assert len(measured) >= debug_measurements
        debug_measurements = len(measured)

    assert raw.parent_retained_bytes() == 0
    assert raw.retained_accounting_measured_frame_count == 6
    calls_before_o1_reads = len(measured)
    for _ in range(100):
        assert raw.parent_retained_bytes() == 0
    assert len(measured) == calls_before_o1_reads
    assert raw.retained_accounting_seconds >= 0.0
    with pytest.raises(RuntimeError, match="already taken"):
        raw.take_code("000003")


def test_parallel_table_load_is_bounded_and_emits_deterministic_telemetry(
    monkeypatch,
) -> None:
    barrier = threading.Barrier(3)
    lock = threading.Lock()
    active = 0
    maximum = 0

    def fake_load(spec, **kwargs):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        barrier.wait(timeout=2)
        time.sleep(0.01)
        with lock:
            active -= 1
        return {}, QueryTelemetry(
            date=spec.date,
            table=spec.table,
            code_count=0,
            rows=0,
            bytes_read=0,
            first_row_seconds=0.0,
            elapsed_seconds=0.01,
            peak_rss_bytes=0,
            planned_tables=kwargs["planned_tables"],
            data_time_upper_bound=spec.data_time_upper_bound,
            table_parallelism=kwargs["table_parallelism"],
        )

    monkeypatch.setattr(query_plan_module, "_load_table", fake_load)
    telemetry: list[QueryTelemetry] = []
    plan = QueryPlan.create(
        "2024-01-02",
        ["000001"],
        data_time_upper_bound="2024-01-02 10:30:00",
        table_parallelism=3,
    )
    load_raw_day(plan, telemetry_sink=telemetry.append)

    assert maximum == 3
    assert [row.table for row in telemetry] == ["order", "trade", "cancel"]
    assert all(row.table_parallelism == 3 for row in telemetry)
    assert all(
        row.data_time_upper_bound == "2024-01-02 10:30:00"
        for row in telemetry
    )


def test_parallel_table_failure_is_fail_closed_without_telemetry(
    monkeypatch,
) -> None:
    def fake_load(spec, **kwargs):
        del kwargs
        if spec.table == "trade":
            raise RuntimeError("synthetic parallel query failure")
        time.sleep(0.02)
        return {}, QueryTelemetry(
            date=spec.date,
            table=spec.table,
            code_count=0,
            rows=0,
            bytes_read=0,
            first_row_seconds=0.0,
            elapsed_seconds=0.0,
            peak_rss_bytes=0,
        )

    monkeypatch.setattr(query_plan_module, "_load_table", fake_load)
    telemetry: list[QueryTelemetry] = []
    with pytest.raises(RuntimeError, match="synthetic parallel query failure"):
        load_raw_day(
            QueryPlan.create(
                "2024-01-02",
                ["000001"],
                table_parallelism=3,
            ),
            telemetry_sink=telemetry.append,
        )
    assert telemetry == []


def test_streaming_daily_load_releases_codes_before_queries_finish(
    monkeypatch,
) -> None:
    release_queries = threading.Event()
    query_calls: list[str] = []

    def fake_iter(spec, **kwargs):
        query_calls.append(spec.table)
        metrics: StreamMetrics = kwargs["metrics"]
        for code in ("000001", "000002"):
            metrics.rows += 1
            frame = pd.DataFrame(
                {
                    column: [code if column == "code" else 1]
                    for column in spec.columns
                }
            )
            yield code, frame
            if code == "000001":
                assert release_queries.wait(timeout=2.0)

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", fake_iter)
    telemetry: list[QueryTelemetry] = []
    plan = QueryPlan.create(
        "2024-01-02",
        ["000001", "000002"],
        table_parallelism=3,
    )
    stream = iter_raw_day_by_code(plan, telemetry_sink=telemetry.append)

    first = next(stream)

    assert first.code == "000001"
    assert first.input_rows == 3
    assert telemetry == []
    release_queries.set()
    remaining = list(stream)
    assert [item.code for item in remaining] == ["000002"]
    assert sorted(query_calls) == ["cancel", "order", "trade"]
    assert [item.table for item in telemetry] == ["order", "trade", "cancel"]
    assert [item.rows for item in telemetry] == [2, 2, 2]


def test_streaming_daily_load_proves_missing_table_legs(monkeypatch) -> None:
    table_codes = {
        "order": ("000001", "000003"),
        "trade": ("000002", "000003"),
        "cancel": ("000001", "000002"),
    }

    def fake_iter(spec, **kwargs):
        for code in table_codes[spec.table]:
            kwargs["metrics"].rows += 1
            yield code, pd.DataFrame(
                {
                    column: [code if column == "code" else 1]
                    for column in spec.columns
                }
            )

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", fake_iter)
    rows = list(
        iter_raw_day_by_code(
            QueryPlan.create(
                "2024-01-02",
                ["000001", "000002", "000003"],
                table_parallelism=3,
            )
        )
    )

    assert [row.code for row in rows] == ["000001", "000002", "000003"]
    assert [(len(row.order), len(row.trade), len(row.cancel)) for row in rows] == [
        (1, 0, 1),
        (0, 1, 1),
        (1, 1, 0),
    ]


def test_streaming_daily_load_merges_interleaved_query_shards(monkeypatch) -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_iter(spec, **kwargs):
        calls.append((spec.table, spec.codes))
        for code in spec.codes:
            kwargs["metrics"].rows += 1
            yield code, pd.DataFrame(
                {
                    column: [code if column == "code" else 1]
                    for column in spec.columns
                }
            )

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", fake_iter)
    telemetry: list[QueryTelemetry] = []
    rows = list(
        iter_raw_day_by_code(
            QueryPlan.create(
                "2024-01-02",
                ["000001", "000002", "000003", "000004"],
                table_parallelism=3,
                stream_query_shards_by_table={"order": 2},
            ),
            telemetry_sink=telemetry.append,
        )
    )

    assert [row.code for row in rows] == [
        "000001",
        "000002",
        "000003",
        "000004",
    ]
    assert sorted(code_set for table, code_set in calls if table == "order") == [
        ("000001", "000003"),
        ("000002", "000004"),
    ]
    assert [item.query_count for item in telemetry] == [2, 1, 1]
    assert [item.rows for item in telemetry] == [4, 4, 4]


def test_streaming_daily_load_respects_priority_order_with_missing_legs(
    monkeypatch,
) -> None:
    table_codes = {
        "order": ("000002", "000003", "000001"),
        "trade": ("000002", "000003", "000001"),
        "cancel": ("000002", "000001"),
    }

    def fake_iter(spec, **kwargs):
        assert spec.priority_codes == ("000002", "000003")
        for code in table_codes[spec.table]:
            kwargs["metrics"].rows += 1
            yield code, pd.DataFrame(
                {
                    column: [code if column == "code" else 1]
                    for column in spec.columns
                }
            )

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", fake_iter)
    rows = list(
        iter_raw_day_by_code(
            QueryPlan.create(
                "2024-01-02",
                ["000001", "000002", "000003"],
                priority_codes=["000003", "000002"],
                table_parallelism=3,
            )
        )
    )

    assert [row.code for row in rows] == ["000002", "000003", "000001"]
    assert [(len(row.order), len(row.trade), len(row.cancel)) for row in rows] == [
        (1, 1, 1),
        (1, 1, 0),
        (1, 1, 1),
    ]


def test_streaming_daily_failure_emits_no_partial_telemetry(monkeypatch) -> None:
    def fake_iter(spec, **kwargs):
        del kwargs
        if spec.table == "trade":
            raise RuntimeError("synthetic streaming query failure")
        if False:
            yield None

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", fake_iter)
    telemetry: list[QueryTelemetry] = []

    with pytest.raises(RuntimeError, match="synthetic streaming query failure"):
        list(
            iter_raw_day_by_code(
                QueryPlan.create(
                    "2024-01-02",
                    ["000001"],
                    table_parallelism=3,
                ),
                telemetry_sink=telemetry.append,
            )
        )

    assert telemetry == []


def test_retry_discards_partial_table_and_reuses_identical_spec(monkeypatch) -> None:
    calls: list[tuple[str, str, tuple[str, ...] | None]] = []
    attempts = {"order": 0}

    def fake_iter(spec, **kwargs):
        calls.append((spec.date, spec.table, spec.codes))
        if spec.table == "order" and attempts["order"] == 0:
            attempts["order"] += 1
            yield "999999", pd.DataFrame({"code": ["999999"]})
            raise RuntimeError("synthetic failure")
        metrics: StreamMetrics = kwargs["metrics"]
        metrics.rows = 0
        if False:
            yield None

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", fake_iter)
    raw = load_raw_day(QueryPlan.create("2024-01-02", ["000001"]), retries=1)

    assert raw.codes == ()
    assert calls[:2] == [
        ("2024-01-02", "order", ("000001",)),
        ("2024-01-02", "order", ("000001",)),
    ]


def test_empty_non_trading_day_is_graceful(monkeypatch) -> None:
    def empty_iter(spec, **kwargs):
        if False:
            yield None

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", empty_iter)
    raw = load_raw_day(QueryPlan.create("2024-01-06", None))

    assert raw.codes == ()
    assert all(not frames for frames in raw.table_frames.values())


def test_telemetry_append_contains_only_performance_metadata(tmp_path) -> None:
    telemetry = QueryTelemetry(
        date="2024-01-02",
        table="order",
        code_count=5812,
        rows=123,
        bytes_read=456,
        first_row_seconds=0.1,
        elapsed_seconds=1.2,
        peak_rss_bytes=789,
    )
    path = append_query_telemetry(telemetry, output_root=tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload == {
        "bytes_read": 456,
        "code_count": 5812,
        "data_time_intervals": [],
        "data_time_intervals_fingerprint": "",
        "date": "2024-01-02",
        "discarded_rows": 0,
        "elapsed_seconds": 1.2,
        "first_row_seconds": 0.1,
        "peak_rss_bytes": 789,
        "parser_threads_per_query": 1,
        "planned_tables": [],
        "query_pushdown_fallback": False,
        "query_count": 1,
        "read_rows": 0,
        "retained_rows": 0,
        "data_time_upper_bound": None,
        "table_parallelism": 1,
        "rows": 123,
        "table": "order",
    }
    assert "raw" not in payload
