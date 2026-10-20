from __future__ import annotations

from io import BytesIO
import inspect

import pandas as pd
import pytest

from snapshot import io as doris_io
from snapshot.io import (
    DataTimeInterval,
    DorisQueryError,
    DorisQuerySpec,
    StreamMetrics,
    TABLE_COLUMNS,
    build_select_sql,
    iter_table_by_code,
    make_query_spec,
)


def test_peak_rss_is_unavailable_without_the_resource_api(monkeypatch):
    import sys
    from types import ModuleType
    monkeypatch.setitem(sys.modules, "resource", ModuleType("resource"))
    assert doris_io.process_peak_rss_bytes() == 0


class _InputPipe:
    def __init__(self) -> None:
        self.data = bytearray()
        self.closed = False

    def write(self, value: bytes) -> int:
        self.data.extend(value)
        return len(value)

    def close(self) -> None:
        self.closed = True


class _FakeProcess:
    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0) -> None:
        self.stdin = _InputPipe()
        self.stdout = BytesIO(stdout)
        self.stderr = BytesIO(stderr)
        self.target_returncode = returncode
        self.finished = False
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.target_returncode if self.finished else None

    def wait(self, timeout: float | None = None) -> int:
        self.finished = True
        return self.target_returncode

    def terminate(self) -> None:
        self.terminated = True
        self.target_returncode = -15
        self.finished = True

    def kill(self) -> None:
        self.killed = True
        self.target_returncode = -9
        self.finished = True


class _FakePopen:
    def __init__(self, *processes: _FakeProcess) -> None:
        self.processes = list(processes)
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def __call__(self, command: list[str], **kwargs: object) -> _FakeProcess:
        self.calls.append((command, kwargs))
        if not self.processes:
            raise AssertionError("unexpected mysql process")
        return self.processes.pop(0)


def _tsv_row(table: str, code: str, *, seq: int = 1, null_side: bool = False) -> bytes:
    values: dict[str, object] = {
        "seq": seq,
        "channel_no": 2010,
        "code": code,
        "qty": 100,
        "price": 10.01,
        "data_time": "2024-01-02 01:30:00.000000",
        "received_time": "2024-01-02 01:30:00.000001",
        "side": r"\N" if null_side else "B",
        "order_id": 1000 + seq,
        "ord_type": "L",
        "bid_id": 1000 + seq,
        "ask_id": 0,
    }
    return ("\t".join(str(values[column]) for column in TABLE_COLUMNS[table]) + "\n").encode()


def test_vendor_side_is_allow_listed_only_for_trade_and_cancel_payloads() -> None:
    assert TABLE_COLUMNS["trade"] == (
        "seq",
        "channel_no",
        "code",
        "qty",
        "price",
        "data_time",
        "received_time",
        "side",
        "bid_id",
        "ask_id",
    )
    assert TABLE_COLUMNS["cancel"] == (
        "seq",
        "channel_no",
        "code",
        "qty",
        "data_time",
        "received_time",
        "side",
        "order_id",
    )
    assert all(
        column not in TABLE_COLUMNS[table]
        for table in TABLE_COLUMNS
        for column in ("date", "source_sha256")
    )


def test_full_market_order_sql_is_one_exact_day_and_backticked() -> None:
    spec = make_query_spec("2024-01-02", "order", None)
    sql = build_select_sql(spec)

    assert "FROM `order`" in sql
    assert sql.count("date = '2024-01-02'") == 1
    assert "code =" not in sql
    assert "code IN" not in sql
    assert "SELECT *" not in sql
    assert "ORDER BY code, channel_no, seq" in sql


def test_priority_codes_generate_one_safe_ordering_expression() -> None:
    spec = make_query_spec(
        "2024-01-02",
        "trade",
        ["000001", "000002", "000003"],
        priority_codes=["000003", "000001"],
    )

    sql = build_select_sql(spec)

    assert sql.count("SELECT ") == 1
    assert sql.count(";") == 1
    assert (
        "ORDER BY CASE WHEN code IN ('000001', '000003') THEN 0 ELSE 1 END, "
        "code, channel_no, seq"
    ) in sql


def test_priority_codes_must_be_inside_explicit_universe() -> None:
    with pytest.raises(ValueError, match="explicit stock universe"):
        make_query_spec(
            "2024-01-02",
            "trade",
            None,
            priority_codes=["000001"],
        )
    with pytest.raises(ValueError, match="subset"):
        make_query_spec(
            "2024-01-02",
            "trade",
            ["000001"],
            priority_codes=["000002"],
        )


def test_same_day_data_time_upper_bound_keeps_preopen_and_excludes_cutoff() -> None:
    spec = make_query_spec(
        "2024-01-02",
        "order",
        None,
        data_time_upper_bound="2024-01-02 10:30:00",
    )
    sql = build_select_sql(spec)

    assert sql.count("data_time < '2024-01-02 10:30:00'") == 1
    assert "data_time >=" not in sql
    assert "09:30" not in sql


def test_structured_trade_intervals_generate_one_allow_listed_select() -> None:
    spec = make_query_spec(
        "2024-01-02",
        "trade",
        ["000001"],
        data_time_intervals=(
            DataTimeInterval(None, "2024-01-02 09:33:00"),
            DataTimeInterval(
                "2024-01-02 09:44:00",
                "2024-01-02 09:45:00",
            ),
        ),
    )

    sql = build_select_sql(spec)

    assert sql.count("SELECT ") == 1
    assert sql.count(";") == 1
    assert "UNION" not in sql
    assert (
        "(data_time < '2024-01-02 09:33:00' OR "
        "(data_time >= '2024-01-02 09:44:00' AND "
        "data_time < '2024-01-02 09:45:00'))"
    ) in sql


@pytest.mark.parametrize(
    "intervals",
    [
        (
            DataTimeInterval(
                "2024-01-02 09:44:00",
                "2024-01-02 09:45:00",
            ),
            DataTimeInterval(None, "2024-01-02 09:33:00"),
        ),
        (
            DataTimeInterval(None, "2024-01-02 09:45:00"),
            DataTimeInterval(
                "2024-01-02 09:44:00",
                "2024-01-02 09:46:00",
            ),
        ),
        (
            DataTimeInterval(
                "2024-01-02 09:45:00",
                "2024-01-02 09:44:00",
            ),
        ),
        (DataTimeInterval(None, "2024-01-03 09:33:00"),),
    ],
)
def test_structured_intervals_reject_invalid_or_non_same_day_scope(
    intervals,
) -> None:
    with pytest.raises(ValueError):
        make_query_spec(
            "2024-01-02",
            "trade",
            None,
            data_time_intervals=intervals,
        )


@pytest.mark.parametrize(
    "upper_bound",
    [
        "2024-01-03 10:30:00",
        "2024-01-02T10:30:00",
        "2024-01-02 10:30",
        "2024-01-02 10:30:00' OR 1=1 --",
    ],
)
def test_data_time_upper_bound_is_same_day_canonical_and_injection_safe(
    upper_bound: str,
) -> None:
    with pytest.raises(ValueError):
        make_query_spec(
            "2024-01-02",
            "trade",
            None,
            data_time_upper_bound=upper_bound,
        )


def test_single_stock_and_complete_universe_have_one_query_shape() -> None:
    single = build_select_sql(make_query_spec("2024-01-02", "trade", ["000001"]))
    universe = build_select_sql(
        make_query_spec("2024-01-02", "cancel", ["000001", "000002", "300001"])
    )

    assert "code = '000001'" in single
    assert "code IN ('000001', '000002', '300001')" in universe
    assert single.count(";") == universe.count(";") == 1


def test_complete_universe_is_deduplicated_but_never_split() -> None:
    process = _FakeProcess()
    factory = _FakePopen(process)
    codes = [f"{value:06d}" for value in range(100)] + ["000001"]
    spec = make_query_spec("2024-01-02", "cancel", codes)

    assert list(iter_table_by_code(spec, popen_factory=factory)) == []
    sql = process.stdin.data.decode()
    assert len(factory.calls) == 1
    assert sql.count("code IN") == 1
    assert sql.count("'000001'") == 1


@pytest.mark.parametrize(
    "spec_args",
    [
        ("2024-01-02' OR 1=1 --", "order", ("000001",), TABLE_COLUMNS["order"]),
        ("2024-01-32", "order", ("000001",), TABLE_COLUMNS["order"]),
        ("20240102", "order", ("000001",), TABLE_COLUMNS["order"]),
        ("2024-01-02", "order", ("000001' OR 1=1 --",), TABLE_COLUMNS["order"]),
        ("2024-01-02", "secret", ("000001",), ("seq",)),
        ("2024-01-02", "order", (), TABLE_COLUMNS["order"]),
        ("2024-01-02", "order", ("000001",), ("secret",)),
        ("2024-01-02", "order", ("000001",), ("seq", "seq")),
    ],
)
def test_invalid_query_spec_is_rejected_before_execution(spec_args: tuple[object, ...]) -> None:
    with pytest.raises((TypeError, ValueError)):
        DorisQuerySpec(*spec_args)  # type: ignore[arg-type]


def test_gateway_does_not_accept_arbitrary_sql_text() -> None:
    with pytest.raises(TypeError, match="DorisQuerySpec"):
        build_select_sql("SELECT * FROM order")  # type: ignore[arg-type]


@pytest.mark.parametrize("backend", ["pyarrow", "pandas"])
def test_stream_parser_handles_empty_result(backend: str) -> None:
    spec = make_query_spec("2024-01-02", "cancel", None)
    process = _FakeProcess()

    assert list(
        iter_table_by_code(
            spec,
            backend=backend,  # type: ignore[arg-type]
            popen_factory=_FakePopen(process),
        )
    ) == []
    assert process.stdin.closed


@pytest.mark.parametrize('short_reads', [False, True])
def test_pyarrow_stream_preserves_code_boundary_across_parser_blocks_and_nulls(short_reads) -> None:
    stdout = b"".join(
        [
            _tsv_row("order", "000001", seq=1),
            _tsv_row("order", "000001", seq=2, null_side=True),
            _tsv_row("order", "000002", seq=3),
        ]
    )
    process = _FakeProcess(stdout=stdout, stderr=b"diagnostic that must be drained")
    if short_reads:
        class ShortPipe(BytesIO):
            def readinto(self, target):
                return super().readinto(memoryview(target)[:7])
        process.stdout = ShortPipe(stdout)
    metrics = StreamMetrics()
    spec = make_query_spec("2024-01-02", "order", ["000001", "000002"])

    chunks = list(
        iter_table_by_code(
            spec,
            popen_factory=_FakePopen(process),
            parser_block_size=180,
            metrics=metrics,
            peak_rss_reader=lambda: 1234,
        )
    )

    assert [code for code, _ in chunks] == ["000001", "000002"]
    assert [len(frame) for _, frame in chunks] == [2, 1]
    assert pd.isna(chunks[0][1].loc[1, "side"])
    assert metrics.rows == 3
    assert metrics.bytes_read == len(stdout)
    assert metrics.peak_rss_bytes == 1234


def test_stream_parser_accepts_the_declared_priority_group_order() -> None:
    stdout = b"".join(
        _tsv_row("trade", code, seq=seq)
        for seq, code in enumerate(
            ("000002", "000003", "000001"),
            start=1,
        )
    )
    spec = make_query_spec(
        "2024-01-02",
        "trade",
        ["000001", "000002", "000003"],
        priority_codes=["000003", "000002"],
    )

    chunks = list(
        iter_table_by_code(
            spec,
            popen_factory=_FakePopen(_FakeProcess(stdout=stdout)),
            parser_block_size=120,
        )
    )

    assert [code for code, _ in chunks] == ["000002", "000003", "000001"]


def test_nonzero_exit_raises_redacted_error_after_stderr_is_drained() -> None:
    process = _FakeProcess(
        stderr=b"failure --login-path=private --database=secret " + b"x" * 70_000,
        returncode=2,
    )
    spec = make_query_spec("2024-01-02", "cancel", None)

    with pytest.raises(DorisQueryError) as exc_info:
        list(iter_table_by_code(spec, popen_factory=_FakePopen(process)))

    message = str(exc_info.value)
    assert "private" not in message
    assert "secret" not in message
    assert len(message) <= 1000


def test_consumer_cancellation_terminates_mysql_process() -> None:
    process = _FakeProcess(
        stdout=_tsv_row("cancel", "000001") + _tsv_row("cancel", "000002")
    )
    stream = iter_table_by_code(
        make_query_spec("2024-01-02", "cancel", None),
        popen_factory=_FakePopen(process),
        parser_block_size=120,
    )

    assert next(stream)[0] == "000001"
    stream.close()

    assert process.terminated


def test_mysql_command_uses_stdin_pipes_and_never_capture_output() -> None:
    process = _FakeProcess()
    factory = _FakePopen(process)
    list(
        iter_table_by_code(
            make_query_spec("2024-01-02", "cancel", None),
            popen_factory=factory,
        )
    )

    command, kwargs = factory.calls[0]
    assert "--quick" in command
    assert "--skip-column-names" in command
    assert kwargs["stdin"] is not None
    assert kwargs["stdout"] is not None
    assert kwargs["stderr"] is not None
    source = inspect.getsource(doris_io)
    assert "capture_output=True" not in source
    assert "subprocess.run" not in source


def test_build_select_sql_can_group_codes_without_global_event_sort() -> None:
    spec = make_query_spec(
        "2024-01-02",
        "cancel",
        ["000001", "600000"],
        order_by_code_only=True,
    )

    sql = build_select_sql(spec)

    assert sql.endswith("ORDER BY code;")
    assert "ORDER BY code, channel_no, seq" not in sql


def _code_range_spec(table: str, codes: list[str], **kwargs: object) -> DorisQuerySpec:
    return make_query_spec(
        "2024-01-02",
        table,
        codes,
        code_range=(codes[0], codes[-1]),
        data_time_intervals=(
            DataTimeInterval("2024-01-02 09:30:00", "2024-01-02 09:35:00"),
        ),
        **kwargs,
    )


def test_code_range_sql_has_one_date_a_range_and_no_in_list_or_sort() -> None:
    sql = build_select_sql(_code_range_spec("order", ["000001", "000002", "000005"]))

    assert sql == (
        "SELECT seq, channel_no, code, qty, price, data_time, received_time, side, order_id, ord_type\n"
        "FROM `order`\n"
        "WHERE date = '2024-01-02' AND "
        "((data_time >= '2024-01-02 09:30:00' AND data_time < '2024-01-02 09:35:00')) AND "
        "code >= '000001' AND code <= '000005';"
    )


@pytest.mark.parametrize(
    "kwargs, error",
    [
        (dict(codes=None, code_range=("000001", "000002")), ValueError),
        (dict(codes=["000001", "000009"], code_range=("000001", "000005")), ValueError),
        (dict(codes=["000001"], code_range=("000005", "000001")), ValueError),
        (dict(codes=["000001"], code_range=("1", "000001")), ValueError),
        (dict(codes=["000001"], code_range="000001"), TypeError),
        (dict(codes=["000001"], code_range=("000001", "000001"), priority_codes=["000001"]), ValueError),
    ],
)
def test_code_range_spec_rejects_inconsistent_scope(kwargs, error) -> None:
    with pytest.raises(error):
        make_query_spec("2024-01-02", "trade", **kwargs)


def test_ordered_stream_rejects_unordered_code_range_specs() -> None:
    with pytest.raises(ValueError, match="load_table_code_range"):
        list(iter_table_by_code(_code_range_spec("cancel", ["000001", "000002"]), popen_factory=_FakePopen()))


def test_code_range_page_groups_unordered_rows_like_the_ordered_stream() -> None:
    rows = {
        "000001": [_tsv_row("order", "000001", seq=1), _tsv_row("order", "000001", seq=4, null_side=True)],
        "000002": [_tsv_row("order", "000002", seq=2)],
        "000005": [_tsv_row("order", "000005", seq=3), _tsv_row("order", "000005", seq=5)],
    }
    ordered = b"".join(rows["000001"] + rows["000002"] + rows["000005"])
    expected = dict(
        iter_table_by_code(
            make_query_spec("2024-01-02", "order", ["000001", "000002", "000005"]),
            popen_factory=_FakePopen(_FakeProcess(stdout=ordered)),
            parser_block_size=180,
        )
    )
    unordered = b"".join(
        [
            rows["000005"][0],
            rows["000001"][0],
            _tsv_row("order", "000003", seq=9),
            rows["000002"][0],
            rows["000005"][1],
            rows["000001"][1],
        ]
    )
    metrics = StreamMetrics()
    factory = _FakePopen(_FakeProcess(stdout=unordered))

    actual = doris_io.load_table_code_range(
        _code_range_spec("order", ["000001", "000002", "000005"]),
        popen_factory=factory,
        parser_block_size=180,
        metrics=metrics,
        peak_rss_reader=lambda: 77,
    )

    assert list(actual) == ["000001", "000002", "000005"]
    for code, frame in expected.items():
        pd.testing.assert_frame_equal(actual[code], frame)
    assert (metrics.read_rows, metrics.retained_rows, metrics.discarded_rows, metrics.rows) == (6, 5, 1, 5)
    assert metrics.bytes_read == len(unordered)
    assert metrics.peak_rss_bytes == 77
    assert len(factory.calls) == 1


def test_code_range_page_sends_range_sql_and_handles_empty_and_failed_queries() -> None:
    empty = _FakeProcess()
    factory = _FakePopen(empty)
    assert doris_io.load_table_code_range(_code_range_spec("cancel", ["000001", "000002"]), popen_factory=factory) == {}
    sent = bytes(empty.stdin.data).decode()
    assert "code >= '000001' AND code <= '000002'" in sent and " IN (" not in sent and "ORDER BY" not in sent

    failed = _FakeProcess(stderr=b"boom --login-path=private", returncode=1)
    with pytest.raises(DorisQueryError) as exc_info:
        doris_io.load_table_code_range(_code_range_spec("cancel", ["000001"]), popen_factory=_FakePopen(failed))
    assert "private" not in str(exc_info.value)


@pytest.mark.parametrize(
    "clock, expected",
    [((8, 49, 59), 0.0), ((8, 50, 0), 45 * 60.0), ((9, 0, 0), 35 * 60.0), ((9, 34, 30), 30.0), ((9, 35, 0), 0.0)],
)
def test_doris_quiet_window_covers_the_live_trading_start(clock, expected) -> None:
    moment = doris_io.datetime(2026, 10, 9, *clock, tzinfo=doris_io.BEIJING)

    assert doris_io.seconds_until_doris_allowed(moment) == expected


def test_doris_quiet_window_uses_beijing_time_for_other_zones() -> None:
    utc = doris_io.timezone.utc
    assert doris_io.seconds_until_doris_allowed(doris_io.datetime(2026, 10, 9, 1, 0, tzinfo=utc)) == 35 * 60.0


def test_queries_wait_for_the_quiet_window_before_starting_mysql(monkeypatch) -> None:
    clock = [doris_io.datetime(2026, 10, 9, 9, 33, 30, tzinfo=doris_io.BEIJING)]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += doris_io.timedelta(seconds=seconds)

    monkeypatch.setattr(doris_io, "_beijing_now", lambda: clock[0])
    monkeypatch.setattr(doris_io.time, "sleep", sleep)
    factory = _FakePopen(_FakeProcess())

    list(iter_table_by_code(make_query_spec("2024-01-02", "cancel", None), popen_factory=factory))

    assert sleeps == [60.0, 30.0]
    assert len(factory.calls) == 1
