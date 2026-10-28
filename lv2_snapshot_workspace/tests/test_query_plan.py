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
        "drain_seconds": 0.0,
        "sql_lock_wait_seconds": 0.0,
        "trading_window_wait_seconds": 0.0,
        "sql_first_byte_seconds": 0.0,
        "transfer_after_first_byte_seconds": 0.0,
        "sql_timing_boundary": "unmeasured legacy path",
        "parse_seconds": 0.0,
        "grouping_seconds": 0.0,
        "max_completed_query_rows": 0,
        "max_completed_query_bytes": 0,
    }
    assert "raw" not in payload


def _paged_plan(codes, *, page_size=2, table_parallelism=1):
    return QueryPlan.create(
        "2024-01-02",
        codes,
        data_time_intervals_by_table={
            table: (DataTimeInterval("2024-01-02 09:30:00", "2024-01-02 09:35:00"),)
            for table in TABLE_COLUMNS
        },
        code_range_page_size=page_size,
        table_parallelism=table_parallelism,
    )


def test_code_range_pages_are_contiguous_bounded_and_split_at_code_gaps() -> None:
    plan = _paged_plan(
        ["300002", "000001", "000002", "000004", "003816", "300001", "300003"],
        page_size=2,
    )

    assert plan.code_range_pages() == (
        ("000001", "000002"),
        ("000004",),
        ("003816",),
        ("300001", "300002"),
        ("300003",),
    )
    spec = plan.code_range_spec("trade", ("300001", "300002"))
    assert spec.code_range == ("300001", "300002")
    assert spec.codes == ("300001", "300002")
    assert spec.data_time_intervals == plan.data_time_intervals_by_table["trade"]


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(codes=None),
        dict(stream_query_shards_by_table={"order": 2}),
        dict(priority_codes=["000001"]),
        dict(order_by_code_only=True),
        dict(code_range_page_size=0),
    ],
)
def test_code_range_paging_rejects_conflicting_options(kwargs) -> None:
    values = dict(codes=["000001", "000002"], code_range_page_size=2)
    values.update(kwargs)
    codes = values.pop("codes")
    with pytest.raises(ValueError):
        QueryPlan.create("2024-01-02", codes, **values)


def test_code_range_plan_has_no_whole_day_or_sharded_specs() -> None:
    plan = _paged_plan(["000001", "000002"])
    with pytest.raises(ValueError, match="one spec per page"):
        plan.specs()
    with pytest.raises(ValueError, match="one spec per page"):
        plan.streaming_specs()


def _fake_page_loader(table_codes, calls, *, active=None, delay=0.0):
    def load(spec, **kwargs):
        if active is not None:
            with active["lock"]:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
        try:
            if delay:
                time.sleep(delay)
            calls.append((spec.table, spec.code_range))
            metrics = kwargs["metrics"]
            frames = {}
            for code in spec.codes:
                if code in table_codes[spec.table]:
                    frames[code] = pd.DataFrame(
                        {column: [code if column == "code" else 1] for column in spec.columns}
                    )
            metrics.rows = metrics.retained_rows = len(frames)
            metrics.read_rows = len(frames) + 1
            metrics.discarded_rows = 1
            metrics.bytes_read = 10 * len(frames)
            metrics.first_row_seconds = 0.5
            metrics.elapsed_seconds = 1.0
            return frames
        finally:
            if active is not None:
                with active["lock"]:
                    active["now"] -= 1

    return load


def test_code_range_stream_queries_pages_serially_and_yields_every_code(monkeypatch) -> None:
    monkeypatch.setattr(query_plan_module, 'account_sql_limit', lambda:1)
    table_codes = {
        "order": {"000001", "000003"},
        "trade": {"000002", "000003"},
        "cancel": {"000001", "000002"},
    }
    calls: list[tuple[str, tuple[str, str]]] = []
    active = {"lock": threading.Lock(), "now": 0, "max": 0}
    monkeypatch.setattr(
        query_plan_module,
        "load_table_code_range",
        _fake_page_loader(table_codes, calls, active=active, delay=0.01),
    )
    telemetry: list[QueryTelemetry] = []

    rows = list(
        iter_raw_day_by_code(
            _paged_plan(["000003", "000001", "000002"], page_size=2),
            arrow_threads=8,
            telemetry_sink=telemetry.append,
        )
    )

    assert [row.code for row in rows] == ["000001", "000002", "000003"]
    assert [(len(row.order), len(row.trade), len(row.cancel)) for row in rows] == [
        (1, 0, 1),
        (0, 1, 1),
        (1, 1, 0),
    ]
    assert list(rows[0].trade.columns) == list(TABLE_COLUMNS["trade"])
    assert calls == [
        ("order", ("000001", "000002")),
        ("trade", ("000001", "000002")),
        ("cancel", ("000001", "000002")),
        ("order", ("000003", "000003")),
        ("trade", ("000003", "000003")),
        ("cancel", ("000003", "000003")),
    ]
    assert active["max"] == 1
    assert [item.table for item in telemetry] == ["order", "trade", "cancel"]
    assert [item.query_count for item in telemetry] == [2, 2, 2]
    assert [item.rows for item in telemetry] == [2, 2, 2]
    assert [item.discarded_rows for item in telemetry] == [2, 2, 2]
    assert [item.elapsed_seconds for item in telemetry] == [2.0, 2.0, 2.0]
    assert {item.parser_threads_per_query for item in telemetry} == {8}
    assert {item.table_parallelism for item in telemetry} == {1}


def test_code_range_plans_require_one_query_at_a_time() -> None:
    with pytest.raises(ValueError, match="table_parallelism=1"):
        _paged_plan(["000001"], table_parallelism=3)


def test_research_entry_streams_only_the_requested_table(monkeypatch) -> None:
    calls = []
    plan = QueryPlan.for_research("2024-01-02", ["000001", "000002"], tables=("trade",))
    assert plan.code_range_page_size == 80 and plan.prestart_compute_pool
    monkeypatch.setattr(query_plan_module, "load_table_code_range",
                        _fake_page_loader({"trade": {"000001"}}, calls))
    rows = list(iter_raw_day_by_code(plan))
    assert calls == [("trade", ("000001", "000002"))]
    assert [(len(r.order), len(r.trade), len(r.cancel)) for r in rows] == [(0, 1, 0), (0, 0, 0)]
    assert list(rows[0].order.columns) == list(TABLE_COLUMNS["order"])


@pytest.mark.parametrize("adaptive", [False, True])
def test_measured_range_priority_reads_every_disjoint_stock_once_with_serial_complete_pages(monkeypatch, adaptive):
    monkeypatch.setattr(query_plan_module, 'account_sql_limit', lambda:1)
    calls, complete_pages = [], []
    codes = tuple(f"{n:06d}" for n in range(1, 11)) + ("300001", "300002")
    plan = QueryPlan.for_research("2024-01-02", codes, tables=("order", "trade", "cancel"),
        code_range_page_size=2, adaptive_page_size=adaptive, range_priority_codes=("000007", "300001"))
    assert plan.priority_codes == () and plan.table_parallelism == 1
    assert plan.code_range_blocks()[:2] == (("000007",), ("300001",))
    loader = _fake_page_loader({table: set(codes) for table in TABLE_COLUMNS}, calls)
    def load(spec, **kwargs):
        complete_pages.append((spec.table, spec.codes))
        return loader(spec, **kwargs)
    monkeypatch.setattr(query_plan_module, "load_table_code_range", load)
    rows = list(iter_raw_day_by_code(plan))
    assert [row.code for row in rows[:2]] == ["000007", "300001"]
    assert sorted(row.code for row in rows) == list(codes)
    assert all(len(row.order) == len(row.trade) == len(row.cancel) == 1 for row in rows)
    pages = [page for table, page in complete_pages if table == "order"]
    assert sorted(code for page in pages for code in page) == list(codes)
    assert all(page == tuple(sorted(page)) for page in pages)
    assert all(not any(page[0] < hot < page[-1] for hot in plan.range_priority_codes) for page in pages)
    assert [table for table, _ in calls] == list(TABLE_COLUMNS) * len(pages)


def test_range_priority_requires_existing_codes_and_bounded_research_pages():
    with pytest.raises(ValueError, match="range priority"):
        QueryPlan.for_research("2024-01-02", ["000001"], tables=("trade",), range_priority_codes=("000002",))
    with pytest.raises(ValueError, match="range priority"):
        QueryPlan("2024-01-02", ("000001",), range_priority_codes=("000001",))


def test_slow_consumer_keeps_at_most_two_parent_pages(monkeypatch) -> None:
    calls, second_loaded = [], threading.Event()
    loader = _fake_page_loader({"trade": {"000001", "000002", "000003"}}, calls)

    def load(spec, **kwargs):
        result = loader(spec, **kwargs)
        if spec.codes == ("000002",):
            second_loaded.set()
        return result

    monkeypatch.setattr(query_plan_module, "load_table_code_range", load)
    plan = QueryPlan.for_research("2024-01-02", ["000001", "000002", "000003"],
                                  tables=("trade",), code_range_page_size=1,
                                  adaptive_page_size=False)
    stream = iter_raw_day_by_code(plan)
    assert next(stream).code == "000001"
    assert second_loaded.wait(timeout=2)
    time.sleep(0.03)
    assert len(calls) == 2
    assert [row.code for row in stream] == ["000002", "000003"]


def test_adaptive_pages_use_observed_density_and_preserve_complete_code_coverage(monkeypatch):
    monkeypatch.setattr(query_plan_module, 'account_sql_limit', lambda:1)
    calls = []

    def load(spec, **kwargs):
        calls.append(spec.codes)
        kwargs["metrics"].bytes_read = len(spec.codes) * (12 << 20)
        kwargs["metrics"].read_rows = len(spec.codes) * 100_000
        return {}

    monkeypatch.setattr(query_plan_module, "load_table_code_range", load)
    codes = tuple(f"{n:06d}" for n in range(1, 11))
    plan = QueryPlan.for_research("2024-01-02", codes, tables=("trade",), code_range_page_size=2)
    assert [row.code for row in iter_raw_day_by_code(plan)] == list(codes)
    assert [len(page) for page in calls] == [2, 4, 4]


def test_completed_density_seeds_next_day_and_sparse_pages_exceed_512_codes(tmp_path,monkeypatch):
    monkeypatch.setattr(query_plan_module,'account_sql_limit',lambda:1)
    calls=[]
    fail=[False]
    def load(spec,**kwargs):
        if fail[0]:
            raise RuntimeError('failed day')
        calls.append((spec.date,spec.codes))
        kwargs['metrics'].bytes_read=len(spec.codes)*100
        kwargs['metrics'].read_rows=len(spec.codes)*2
        return {}
    monkeypatch.setattr(query_plan_module,'load_table_code_range',load)
    codes=tuple(f'{i:06d}' for i in range(1,2001))
    history=tmp_path/'density.json'
    telemetry=[]
    def read(day):
        plan=QueryPlan.for_research(day,codes,tables=('trade',),page_density_history_path=history)
        return [row.code for row in iter_raw_day_by_code(plan,telemetry_sink=telemetry.append)]
    assert read('2024-01-02')==list(codes)
    assert [len(page) for _,page in calls]==[80,1920]
    assert read('2024-01-03')==list(codes)
    assert [len(page) for day,page in calls if day=='2024-01-03']==[2000]
    assert telemetry[-1].density_seed_date=='2024-01-02'
    before=history.read_bytes()
    fail[0]=True
    with pytest.raises(RuntimeError,match='failed day'):
        read('2024-01-04')
    assert history.read_bytes()==before


def test_adaptive_page_shapes_preserve_szse_multiset_dtypes_and_group_order(monkeypatch):
    import numpy as np
    monkeypatch.setattr(query_plan_module,'account_sql_limit',lambda:1)
    codes=tuple(f'{i:06d}' for i in range(1,1201))
    def load(spec,**kwargs):
        kwargs['metrics'].bytes_read=len(spec.codes)*64
        kwargs['metrics'].read_rows=len(spec.codes)*2
        return {code:pd.DataFrame(dict(code=pd.Series([code]*2,dtype='string'),
            seq=np.array([2**54+1,2**54+3],dtype='int64'),
            price=np.array([1.,np.nan],dtype='float64'))) for code in spec.codes}
    monkeypatch.setattr(query_plan_module,'load_table_code_range',load)
    def run(adaptive):
        return list(iter_raw_day_by_code(QueryPlan.for_research('2024-01-02',codes,tables=('trade',),
            adaptive_page_size=adaptive)))
    fixed,adaptive=run(False),run(True)
    assert [row.code for row in fixed]==[row.code for row in adaptive]==list(codes)
    for a,b in zip(fixed,adaptive):
        pd.testing.assert_frame_equal(a.trade,b.trade,check_exact=True)


def test_workload_pages_keep_heavy_stock_zero_weight_gaps_and_exact_stock_frames(monkeypatch):
    import numpy as np
    monkeypatch.setattr(query_plan_module,'account_sql_limit',lambda:1)
    codes=tuple(f'{i:06d}' for i in range(1,7))
    weights=dict(zip(codes,[1.2,.1,0.,.9,0.,.5]))
    calls=[]
    def load(spec,**kwargs):
        calls.append(spec.codes)
        load=sum(weights[code] for code in spec.codes)
        kwargs['metrics'].read_rows=int(load*800_000)
        kwargs['metrics'].bytes_read=int(load*(48<<20))
        return {code:pd.DataFrame(dict(code=pd.Series([code]*2,dtype='string'),
            seq=np.array([2**54+3,2**54+1],dtype='int64'))) for code in spec.codes}
    monkeypatch.setattr(query_plan_module,'load_table_code_range',load)
    plan=QueryPlan.for_research('2024-01-02',codes,tables=('trade',),workload_by_code=weights)
    result=list(iter_raw_day_by_code(plan))
    assert calls==[codes[:1],codes[1:5],codes[5:]]
    assert [row.code for row in result]==list(codes)
    assert all(row.trade.seq.tolist()==[2**54+3,2**54+1] for row in result)


@pytest.mark.parametrize('weights,target',[({'000002':1.},1.),({'000001':-1.},1.),
    ({'000001':float('nan')},1.),({'000001':1.},0.)])
def test_workload_pages_reject_unknown_codes_or_nonfinite_and_negative_budgets(weights,target):
    with pytest.raises(ValueError,match='workload'):
        QueryPlan.for_research('2024-01-02',('000001',),tables=('trade',),
            workload_by_code=weights,workload_target=target)


def test_code_range_stream_failure_emits_no_partial_telemetry(monkeypatch) -> None:
    def failing(spec, **kwargs):
        if spec.code_range == ("000003", "000003"):
            raise RuntimeError("synthetic page failure")
        return {}

    monkeypatch.setattr(query_plan_module, "load_table_code_range", failing)
    telemetry: list[QueryTelemetry] = []
    stream = iter_raw_day_by_code(
        _paged_plan(["000001", "000002", "000003"], page_size=2),
        telemetry_sink=telemetry.append,
    )

    assert [next(stream).code, next(stream).code] == ["000001", "000002"]
    with pytest.raises(RuntimeError, match="synthetic page failure"):
        next(stream)
    assert telemetry == []


def test_code_range_stream_rejects_codes_outside_the_page(monkeypatch) -> None:
    def leaking(spec, **kwargs):
        return {"000009": pd.DataFrame({"code": ["000009"]})}

    monkeypatch.setattr(query_plan_module, "load_table_code_range", leaking)
    with pytest.raises(RuntimeError, match="outside the page"):
        list(iter_raw_day_by_code(_paged_plan(["000001"], page_size=1)))


def test_load_raw_day_pages_code_range_plans(monkeypatch) -> None:
    calls: list[tuple[str, tuple[str, str]]] = []
    table_codes = {"order": {"000001"}, "trade": {"000002"}, "cancel": set()}
    monkeypatch.setattr(
        query_plan_module,
        "load_table_code_range",
        _fake_page_loader(table_codes, calls),
    )
    telemetry: list[QueryTelemetry] = []

    raw = load_raw_day(_paged_plan(["000001", "000002"], page_size=1), telemetry_sink=telemetry.append)

    assert raw.codes == ("000001", "000002")
    assert [len(frame) for frame in raw.for_code("000001")] == [1, 0, 0]
    assert [len(frame) for frame in raw.for_code("000002")] == [0, 1, 0]
    assert [item.query_count for item in telemetry] == [2, 2, 2]
    with pytest.raises(ValueError, match="retry"):
        load_raw_day(_paged_plan(["000001"], page_size=1), retries=1)


@pytest.mark.parametrize('limit', [2, 3, 4, 6])
def test_parallel_range_pages_preserve_stock_order_and_two_page_bound(monkeypatch, limit):
    calls = []
    codes = [f'{n:06}' for n in range(1, 7)]
    loader = _fake_page_loader({table:set(codes) for table in TABLE_COLUMNS}, calls)
    lock = threading.Lock()
    active = maximum = 0
    def load(spec, **kwargs):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(.02)
        result = loader(spec, **kwargs)
        with lock:
            active -= 1
        return result
    monkeypatch.setattr(query_plan_module, 'account_sql_limit', lambda:limit)
    monkeypatch.setattr(query_plan_module, 'load_table_code_range', load)
    plan = QueryPlan.for_research('2024-01-02', codes, tables=tuple(TABLE_COLUMNS),
        code_range_page_size=1, adaptive_page_size=False)
    stream = iter_raw_day_by_code(plan)
    first = next(stream)
    time.sleep(.15)
    assert len(calls) == 6  # consumed and prefetched pages, each with three tables
    rows = [first, *stream]
    assert [row.code for row in rows] == codes
    assert all(len(row.order) == len(row.trade) == len(row.cancel) == 1 for row in rows)
    assert maximum == limit


@pytest.mark.parametrize('fail',[False,True])
def test_independent_table_pages_keep_complete_stock_rows_and_publish_only_complete_telemetry(monkeypatch,fail):
    codes=tuple(f'{n:06}' for n in range(1,7))
    calls=[]
    def load(spec,**kwargs):
        if fail and spec.table=='cancel':raise RuntimeError('table failed')
        calls.append((spec.table,spec.codes))
        kwargs['metrics'].read_rows=kwargs['metrics'].retained_rows=len(spec.codes)*2
        kwargs['metrics'].query_count=1
        return {code:pd.DataFrame(dict(code=[code,code],seq=[2**54+3,2**54+1])) for code in spec.codes}
    monkeypatch.setattr(query_plan_module,'load_table_code_range',load)
    weights={table:{code:weight for code in codes} for table,weight in
        (('order',.6),('trade',.1),('cancel',.2))}
    plan=QueryPlan.for_research('2024-01-02',codes,tables=('order','trade','cancel'),
        columns_by_table={table:('code','seq') for table in ('order','trade','cancel')},workload_by_table=weights)
    weights['order'][codes[0]]=10.
    assert plan.workload_by_table['order'][codes[0]]==.6
    telemetry=[]
    if fail:
        with pytest.raises(RuntimeError,match='table failed'):load_raw_day(plan,telemetry_sink=telemetry.append)
        assert telemetry==[]
        return
    raw=load_raw_day(plan,telemetry_sink=telemetry.append)
    assert raw.codes==codes and [row.table for row in telemetry]==['order','trade','cancel']
    assert raw.parent_retained_bytes()==raw.debug_recompute_parent_retained_bytes()
    assert raw.retained_accounting_measured_frame_count==len(codes)*len(plan.tables)
    for table in plan.tables:
        covered=[code for name,page in calls if name==table for code in page]
        assert covered==list(codes)
        for code in codes:assert raw.table_frames[table][code].seq.tolist()==[2**54+3,2**54+1]
    assert sum(name=='order' for name,_ in calls)>sum(name=='trade' for name,_ in calls)
    raw.take_code(codes[0])
    assert raw.parent_retained_bytes()==raw.debug_recompute_parent_retained_bytes()
    with pytest.raises(ValueError,match='in-memory'):list(iter_raw_day_by_code(plan))


@pytest.mark.parametrize('weights',[{'other':{'000001':1.}}, {'trade':{'000002':1.}},
    {'trade':{'000001':float('inf')}}, {'trade':{'000001':-1.}}])
def test_table_workload_hints_reject_unselected_tables_and_invalid_code_weights(weights):
    with pytest.raises(ValueError,match='workload'):
        QueryPlan.for_research('2024-01-02',('000001',),tables=('trade',),workload_by_table=weights)


def test_three_page_single_table_pipeline_fills_admitted_sql_routes(monkeypatch):
    from dataclasses import replace
    codes=tuple(f'{n:06}' for n in range(1,7))
    barrier=threading.Barrier(3)
    lock=threading.Lock()
    active=maximum=0
    def load(spec,**kwargs):
        nonlocal active,maximum
        with lock:active+=1;maximum=max(maximum,active)
        barrier.wait(timeout=10)
        result={code:pd.DataFrame(dict(code=[code],seq=[2**54+1])) for code in spec.codes}
        with lock:active-=1
        return result
    monkeypatch.setattr(query_plan_module,'account_sql_limit',lambda:3)
    monkeypatch.setattr(query_plan_module,'load_table_code_range',load)
    plan=QueryPlan.for_research('2024-01-02',codes,tables=('trade',),code_range_page_size=1,adaptive_page_size=False)
    raw=load_raw_day(replace(plan,range_prefetch_pages=3))
    assert raw.codes==codes and maximum==3
