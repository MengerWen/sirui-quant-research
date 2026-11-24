from __future__ import annotations

from dataclasses import replace
import io
import re
import os
import subprocess
import sys
import threading
import time

import pandas as pd
import pytest

from snapshot import io as gateway
from snapshot.bounded_page_io import (
    PageBudgetExceeded, load_bounded_code_range, query_slot, seconds_until_page_allowed,
)


DATA = b"2\t1\t000002\t20\n1\t1\t000001\t10\n3\t1\t000002\t30\n4\t1\t000001\t40\n"


@pytest.mark.parametrize("payload,limit,rows,exceeds", [
    (b"", 1, 1, False), (b"a\nb", 3, 2, False), (b"a\nb\n", 4, 2, False),
    (b"a\nb", 3, 1, True), (b"abcd", 3, 1, True), (b"a\nb\n", 4, 1, True),
])
def test_native_pipe_tracks_budget_including_partial_last_line(payload, limit, rows, exceeds):
    from snapshot.bounded_page_io import _BudgetRaw
    from snapshot.native_page_groups import page_group_build, read_pipe_page
    build = page_group_build()
    if build is None:
        pytest.skip("compiled page library required")
    source, target = os.pipe()
    with os.fdopen(source, "rb", buffering=0) as stream:
        with os.fdopen(target, "wb", buffering=0) as writer:
            writer.write(payload)
        raw = _BudgetRaw(stream, started=time.perf_counter(), max_bytes=limit, max_rows=rows)
        if exceeds:
            with pytest.raises(PageBudgetExceeded):
                read_pipe_page(build[0], stream.fileno(), limit, rows, raw)
        else:
            packet = read_pipe_page(build[0], stream.fileno(), limit, rows, raw)
            assert packet.data.tobytes() == payload
            assert packet.rows == len(payload.splitlines())
        assert 0 <= raw.first_byte_seconds <= raw.last_byte_seconds
        assert raw.bytes_read == min(len(payload), limit + 1)


def spec():
    return gateway.make_query_spec(
        "2026-06-30", "order", ("000001", "000002"),
        columns=("seq", "channel_no", "code", "qty"), code_range=("000001", "000002"),
    )


class Process:
    def __init__(self, data=DATA):
        self.stdin, self.stdout, self.stderr = io.BytesIO(), io.BytesIO(data), io.BytesIO()

    def poll(self):
        return 0

    def wait(self):
        return 0


def test_prepared_arrow_pages_split_on_logical_rows_and_preserve_stock_order():
    import pyarrow as pa
    import pyarrow.compute as pc

    table = pa.table(dict(seq=[2, 1, 3, 4], channel_no=pa.array([1, 1, 1, 1], type=pa.int32()),
                          code=["000002", "000001", "000002", "000001"], qty=[20, 10, 30, 40]))

    class Input(io.BytesIO):
        def __init__(self, stream):
            super().__init__()
            self.stream = stream

        def close(self):
            if self.closed:
                return
            lo, hi = re.findall(r"code (?:>=|<=) '([0-9]{6})'", self.getvalue().decode())
            page = table.filter(pc.and_(pc.greater_equal(table["code"], lo), pc.less_equal(table["code"], hi)))
            with pa.ipc.new_stream(self.stream, table.schema) as writer:
                writer.write_table(page, max_chunksize=2)
            self.stream.seek(0)
            super().close()

    def factory(*args, arrow_max_rows, **kwargs):
        assert arrow_max_rows == 3
        process = Process(b"")
        process.stdin = Input(process.stdout)
        return process

    factory.arrow_ipc = True
    metrics = gateway.StreamMetrics()
    stocks = load_bounded_code_range(spec(), popen_factory=factory, max_rows=3,
                                     arrow_frames=True, metrics=metrics)
    assert {code: page["seq"].to_pylist() for code, page in stocks.items()} == {"000001": [1, 4], "000002": [2, 3]}
    assert all(page.schema == table.schema for page in stocks.values())
    assert (metrics.query_count, metrics.read_rows, metrics.retained_rows, metrics.max_completed_query_rows) == (3, 8, 4, 2)


@pytest.mark.parametrize("parser", ["incremental", "buffered"])
def test_bounded_reader_preserves_values_types_and_stock_row_order(parser):
    expected = gateway._load_table_code_range_sorted(spec(), popen_factory=lambda *a, **k: Process())
    metrics = gateway.StreamMetrics()
    actual = load_bounded_code_range(
        spec(), popen_factory=lambda *a, **k: Process(), page_parser=parser,
        metrics=metrics, peak_rss_reader=lambda: 100,
    )
    for code in expected:
        pd.testing.assert_frame_equal(actual[code], expected[code], check_exact=True)
    assert metrics.query_count == 1 and metrics.retained_rows == metrics.read_rows == 4
    assert metrics.bytes_read == len(DATA) and metrics.peak_rss_bytes == 100
    assert metrics.elapsed_seconds >= metrics.drain_seconds + metrics.grouping_seconds


@pytest.mark.parametrize("parser", ["incremental", "buffered"])
@pytest.mark.parametrize("cutoff", [None, "2026-06-30 09:35:00"])
def test_page_budget_splits_disjoint_codes_and_never_returns_partial_data(parser, cutoff):
    page = replace(spec(), data_time_upper_bound=cutoff)
    class Input(io.BytesIO):
        def __init__(self, process):
            super().__init__()
            self.output = process.stdout

        def close(self):
            if self.closed:
                return
            sql = self.getvalue().decode()
            if cutoff:
                assert f"data_time < '{cutoff}'" in sql
            lo, hi = re.findall(r"code (?:>=|<=) '([0-9]{6})'", sql)
            data = b"".join(
                line + b"\n" for line in DATA.splitlines() if lo <= line.split(b"\t")[2].decode() <= hi
            )
            # The reader already holds the pipe; replace its contents in place.
            self.output.seek(0)
            self.output.truncate()
            self.output.write(data)
            self.output.seek(0)
            super().close()

    def factory(*args, **kwargs):
        owner = Process(b"")
        owner.stdin = Input(owner)
        return owner

    metrics = gateway.StreamMetrics()
    actual = load_bounded_code_range(page, popen_factory=factory, max_rows=3,
                                     page_parser=parser, metrics=metrics)
    assert list(actual) == ["000001", "000002"]
    assert list(actual["000001"].seq) == [1, 4]
    assert list(actual["000002"].seq) == [2, 3]
    assert metrics.query_count == 3 and metrics.retained_rows == 4
    assert metrics.read_rows == 8 and metrics.discarded_rows == 4


def test_single_stock_budget_requires_an_explicit_shorter_window():
    one = replace(spec(), codes=("000001",), code_range=("000001", "000001"))
    with pytest.raises(PageBudgetExceeded, match="shorter explicit data_time"):
        load_bounded_code_range(one, popen_factory=lambda *a, **k: Process(), max_bytes=10)


@pytest.mark.parametrize('parser',['buffered','incremental'])
def test_single_stock_time_partition_preserves_every_row_and_half_open_boundaries(parser):
    page=replace(spec(),codes=('000001',),code_range=('000001','000001'),
        data_time_upper_bound='2026-06-30 09:35:00')
    rows=[('2026-06-29 23:59:59',b'0\t1\t000001\t5\n'),
        ('2026-06-30 09:30:00',b'1\t1\t000001\t10\n'),
        ('2026-06-30 09:30:01',b'2\t1\t000001\t20\n'),
        ('2026-06-30 09:30:02',b'3\t1\t000001\t30\n'),
        ('2026-06-30 09:30:04',b'4\t1\t000001\t40\n'),
        ('2026-06-30 09:35:00',b'5\t1\t000001\t50\n')]
    class Input(io.BytesIO):
        def __init__(self,owner):super().__init__();self.owner=owner
        def close(self):
            if self.closed:return
            sql=self.getvalue().decode();lower=re.findall(r"data_time >= '([^']+)'",sql)
            upper=re.findall(r"data_time < '([^']+)'",sql)[0]
            data=b''.join(raw for stamp,raw in rows if (not lower or stamp>=lower[0]) and stamp<upper)
            self.owner.stdout.write(data);self.owner.stdout.seek(0);super().close()
    def factory(*args,**kwargs):
        owner=Process(b'');owner.stdin=Input(owner);return owner
    expected=gateway._load_table_code_range_sorted(page,popen_factory=factory)
    metrics=gateway.StreamMetrics()
    actual=load_bounded_code_range(page,popen_factory=factory,max_rows=2,page_parser=parser,metrics=metrics)
    pd.testing.assert_frame_equal(actual['000001'],expected['000001'],check_exact=True)
    assert actual['000001'].seq.tolist()==[0,1,2,3,4]
    assert metrics.retained_rows==5 and metrics.discarded_rows>0
    assert metrics.max_completed_query_rows<=2


def test_single_stock_one_second_page_stops_without_unbounded_recursion():
    page=replace(spec(),codes=('000001',),code_range=('000001','000001'),
        data_time_intervals=(gateway.DataTimeInterval('2026-06-30 09:30:00','2026-06-30 09:30:01'),))
    metrics=gateway.StreamMetrics()
    with pytest.raises(PageBudgetExceeded,match='one-second'):
        load_bounded_code_range(page,popen_factory=lambda *a,**k:Process(),max_rows=1,metrics=metrics)
    assert metrics.query_count==1


def test_full_day_stock_retry_splits_the_session_instead_of_peeling_the_close(monkeypatch):
    from snapshot import bounded_page_io

    day = "2026-06-30"
    page = replace(spec(), codes=("000001",), code_range=("000001", "000001"),
                   data_time_upper_bound=f"{day} 15:00:15")
    clocks = [f"{day} 09:40:00", f"{day} 10:00:00",
              f"{day} 13:05:00", f"{day} 13:10:00"]
    attempts = []

    def read_one(query, **kwargs):
        interval, = query.data_time_intervals
        attempts.append(interval)
        rows = [stamp for stamp in clocks if
                (interval.start_inclusive is None or interval.start_inclusive <= stamp)
                and stamp < interval.end_exclusive]
        if len(rows) > 2:
            raise PageBudgetExceeded("two-row test budget")
        return {"000001": pd.DataFrame({"data_time": rows})}

    monkeypatch.setattr(bounded_page_io, "_read_one", read_one)
    result = load_bounded_code_range(page, max_rows=2)
    assert result["000001"].data_time.tolist() == clocks
    assert len(attempts) == 3


def test_buffered_page_uses_bounded_large_reads_and_preserves_complete_rows():
    requests = []
    class ReadyPage(io.BytesIO):
        def readinto(self, buffer):
            requests.append(len(buffer))
            return super().readinto(buffer)
    owner = Process()
    owner.stdout = ReadyPage(DATA * 2000)
    metrics = gateway.StreamMetrics()
    frames = load_bounded_code_range(spec(), popen_factory=lambda *a, **k:owner,
        page_parser='buffered', metrics=metrics)
    assert metrics.bytes_read == len(DATA) * 2000
    assert sum(len(frame) for frame in frames.values()) == 8000
    assert len(requests) <= 3 and max(requests) <= 1 << 20


def test_sql_slot_serializes_query_threads_at_limit_one(tmp_path, monkeypatch):
    from snapshot import account_sql
    monkeypatch.setattr(account_sql, '_account_path', lambda suffix:tmp_path/('sql'+suffix))
    if os.name == 'posix':
        account_sql.configure_account_sql(1)
    active = maximum = 0

    def task():
        nonlocal active, maximum
        with query_slot():
            active += 1
            maximum = max(maximum, active)
            time.sleep(0.01)
            active -= 1

    threads = [threading.Thread(target=task) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert maximum == 1


def test_pipe_page_fills_bounded_buffers_without_per_chunk_budget_callbacks(monkeypatch):
    from snapshot import bounded_page_io as bounded
    data = DATA * 8000
    read_fd, write_fd = os.pipe()
    owner = Process()
    owner.stdout = os.fdopen(read_fd, 'rb', buffering=0)
    calls = []
    original = bounded._BudgetRaw.readinto
    def counted(self, buffer):
        calls.append(len(buffer))
        return original(self, buffer)
    monkeypatch.setattr(bounded._BudgetRaw, 'readinto', counted)
    def write():
        with os.fdopen(write_fd, 'wb', buffering=0) as stream:
            for offset in range(0, len(data), 4096):
                stream.write(data[offset:offset+4096])
    writer = threading.Thread(target=write)
    writer.start()
    try:
        metrics = gateway.StreamMetrics()
        actual = load_bounded_code_range(spec(), popen_factory=lambda *a, **k: owner, metrics=metrics)
        assert metrics.bytes_read == len(data)
        assert sum(len(frame) for frame in actual.values()) == 32000
        assert len(calls) <= 4
    finally:
        writer.join(timeout=5)
    assert not writer.is_alive()


def test_query_timing_separates_lock_first_chunk_transfer_and_parse(monkeypatch):
    from contextlib import contextmanager
    from snapshot import bounded_page_io as bounded
    @contextmanager
    def delayed_slot():
        time.sleep(.01)
        yield
    class Delayed(io.BytesIO):
        def readinto(self, buffer):
            time.sleep(.01)
            return super().readinto(memoryview(buffer)[:16])
    process = Process()
    process.stdout = Delayed(DATA)
    metrics = gateway.StreamMetrics()
    monkeypatch.setattr(bounded, "query_slot", delayed_slot)
    actual = load_bounded_code_range(spec(), popen_factory=lambda *a, **k: process, metrics=metrics)
    assert sum(len(frame) for frame in actual.values()) == 4
    assert metrics.sql_lock_wait_seconds >= .009
    assert metrics.sql_first_byte_seconds >= .009
    assert metrics.transfer_after_first_byte_seconds >= .009
    assert metrics.elapsed_seconds >= metrics.sql_lock_wait_seconds + metrics.drain_seconds
    assert metrics.parse_seconds > 0 and metrics.grouping_seconds >= 0


def test_query_timeout_reaps_mysql_and_reports_time_budget():
    released = threading.Event()

    class Slow(io.BytesIO):
        def readinto(self, buffer):
            released.wait(timeout=1)
            return 0

    class Blocked(Process):
        def __init__(self):
            super().__init__(b"")
            self.stdout = Slow()
            self.killed = False

        def poll(self):
            return 0 if self.killed else None

        def kill(self):
            self.killed = True
            released.set()

    process = Blocked()
    with pytest.raises(gateway.DorisQueryError, match="time budget"):
        load_bounded_code_range(spec(), popen_factory=lambda *a, **k: process,
                                 query_timeout_seconds=0.02, page_parser="buffered")
    assert process.killed


def test_query_budget_cannot_overlap_the_quiet_window():
    now = gateway.datetime(2026, 10, 9, 8, 49, tzinfo=gateway.BEIJING)
    assert seconds_until_page_allowed(120, now) == 46 * 60
    assert seconds_until_page_allowed(30, now) == 0


@pytest.mark.parametrize("kwargs", [{"max_rows": 1_000_001}, {"max_bytes": (64 << 20) + 1},
                                   {"query_timeout_seconds": 121}])
def test_query_budget_cannot_exceed_shared_policy(kwargs):
    with pytest.raises(ValueError, match="shared page"):
        load_bounded_code_range(spec(), **kwargs)


@pytest.mark.skipif(os.name != "posix", reason="company server uses Linux account locks")
def test_sql_slot_serializes_separate_account_processes_at_limit_one(tmp_path, monkeypatch):
    from snapshot import account_sql
    monkeypatch.setattr(account_sql, '_account_path', lambda suffix:tmp_path/('sql'+suffix))
    account_sql.configure_account_sql(1)
    source = (
        "from pathlib import Path\nfrom snapshot import account_sql\n"
        f"account_sql._account_path=lambda suffix:Path({str(tmp_path)!r})/('sql'+suffix)\n"
        "from snapshot.bounded_page_io import query_slot\n"
        "print('waiting', flush=True)\n"
        "with query_slot(): print('acquired', flush=True)\n"
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    with query_slot():
        child = subprocess.Popen([sys.executable, "-c", source], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert child.stdout.readline().strip() == "waiting"
        time.sleep(0.03)
        assert child.poll() is None
    stdout, stderr = child.communicate(timeout=10)
    assert child.returncode == 0 and stdout.strip() == "acquired", stderr


def test_prepared_mysql_factory_uses_only_masked_login_metadata(tmp_path, monkeypatch):
    from snapshot import native_doris_prepared as prepared

    driver = tmp_path / 'doris_prepared_mysql'
    driver.touch()
    identity = prepared.prepared_mysql_identity(driver)
    with pytest.raises(ValueError, match='recorded build'):
        prepared.prepared_mysql_factory(driver, login_path='profile', expected_sha256='0' * 64)

    def metadata(command, **kwargs):
        assert command == ['mysql_config_editor', 'print', '--login-path=profile']
        return '[profile]\nuser = reader\npassword = *****\nhost = "market-data"\nport = 9030\n'

    monkeypatch.setattr(prepared.subprocess, 'check_output', metadata)
    monkeypatch.setattr(prepared.subprocess, 'Popen', lambda argv, **kwargs: (argv, kwargs))
    launch = prepared.prepared_mysql_factory(identity['path'], login_path='profile', expected_sha256=identity['sha256'])
    argv, binding = launch(['mysql', '--login-path=profile', '--batch'], stdin=-1)
    assert argv == [str(driver.resolve()), '--login-path=profile', '--batch']
    assert binding['stdin'] == -1 and binding['env']['SIRUI_DORIS_PREPARED_PORT'] == '9030'
    assert binding['env']['SIRUI_DORIS_PREPARED_HOST'] == 'market-data'
    assert '*****' not in binding['env'].values()
