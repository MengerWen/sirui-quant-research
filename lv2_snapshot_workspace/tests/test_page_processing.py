from __future__ import annotations

import io

import pandas as pd
import pyarrow as pa
import pytest

from snapshot import io as doris_io
from snapshot.page_processing import group_code_page, process_code_range_payload, stock_page_to_pandas


def spec():
    return doris_io.make_query_spec(
        "2026-06-30", "order", ("000001", "000002"),
        columns=("seq", "channel_no", "code", "qty", "price", "data_time", "side"),
        code_range=("000001", "000003"),
    )


DATA = (
    b"3\t1\t000002\t10\t2.2500\t2026-06-30 09:30:00.003\tB\n"
    b"4\t1\t000001\t20\t3.0000\t2026-06-30 09:30:00.003\t\\N\n"
    b"2\t2\t000002\t30\t2.5000\t2026-06-30 09:30:00.001\tS\n"
    b"4\t1\t000001\t20\t3.0000\t2026-06-30 09:30:00.003\t\\N\n"
    b"9\t1\t000003\t40\t4.0000\t2026-06-30 09:30:00.004\tB\n"
)


class MemoryProcess:
    def __init__(self, *args, **kwargs):
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(DATA)
        self.stderr = io.BytesIO()

    def poll(self):
        return 0

    def wait(self):
        return 0


@pytest.mark.parametrize('threads',[1,2,4])
def test_query_parser_threads_preserve_large_identifiers_duplicates_and_nulls(threads):
    class IntegerProcess(MemoryProcess):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs)
            self.stdout=io.BytesIO(DATA.replace(b'3\t1\t000002',b'9007199254740993\t1\t000002',1))
    expected=doris_io._load_table_code_range_sorted(spec(),popen_factory=IntegerProcess,arrow_threads=1)
    actual=doris_io._load_table_code_range_sorted(spec(),popen_factory=IntegerProcess,arrow_threads=threads)
    assert set(actual)==set(expected)
    for code in expected:
        pd.testing.assert_frame_equal(actual[code],expected[code],check_exact=True)
    assert actual['000002'].seq.max()==9007199254740993


@pytest.mark.parametrize("parser,threads", [("incremental", 1), ("buffered", 1), ("buffered", 4)])
def test_unordered_page_matches_production_values_row_order_and_types(parser, threads):
    baseline = doris_io._load_table_code_range_sorted(spec(), popen_factory=MemoryProcess, arrow_threads=1)
    result = process_code_range_payload(DATA, spec(), parser=parser, threads=threads)
    assert list(result.frames) == ["000001", "000002"]
    assert result.read_rows == 5 and result.retained_rows == 4
    for code in baseline:
        pd.testing.assert_frame_equal(result.frames[code], baseline[code], check_exact=True)
    assert list(result.frames["000002"]["seq"]) == [3, 2]
    assert list(result.frames["000001"]["seq"]) == [4, 4]


@pytest.mark.parametrize("parser", ["incremental", "buffered"])
def test_empty_page(parser):
    result = process_code_range_payload(b"", spec(), parser=parser)
    assert result.frames == {} and result.read_rows == 0


def test_null_code_is_rejected():
    with pytest.raises(doris_io.DorisQueryError, match="NULL"):
        process_code_range_payload(DATA.replace(b"000002", b"\\N", 1), spec())


@pytest.mark.parametrize("kwargs", [{"max_bytes": 10}, {"max_rows": 4}])
def test_page_budget_is_checked_before_processing(kwargs):
    with pytest.raises(doris_io.DorisQueryError, match="budget"):
        process_code_range_payload(DATA, spec(), **kwargs)


def test_hash_grouping_normalizes_codes_and_retains_sparse_pool():
    frames, retained = group_code_page(
        pd.DataFrame({"code": ["2", "1", "3", "2"], "qty": [7, 8, 9, 10]}),
        ("000002",),
    )
    assert list(frames) == ["000002"] and retained == 2
    assert list(frames["000002"]["qty"]) == [7, 10]
    assert list(frames["000002"]["code"]) == ["000002", "000002"]


def test_large_integer_identifier_is_preserved_exactly():
    data = DATA.replace(b"3\t1\t000002", b"9007199254740993\t1\t000002", 1)
    result = process_code_range_payload(data, spec(), threads=4)
    assert int(result.frames["000002"]["seq"].iloc[0]) == 9007199254740993
    assert str(result.frames["000002"]["seq"].dtype) == "int64"


def test_arrow_stock_pages_preserve_canonical_types_order_and_duplicate_rows():
    data = DATA.replace(b"3\t1\t000002", b"9007199254740993\t1\t2", 1)
    expected = process_code_range_payload(data, spec())
    actual = process_code_range_payload(data, spec(), arrow_frames=True)
    assert list(actual.frames) == list(expected.frames)
    assert actual.retained_rows == expected.retained_rows
    for code, page in actual.frames.items():
        assert isinstance(page, pa.Table)
        pd.testing.assert_frame_equal(stock_page_to_pandas(page), expected.frames[code], check_exact=True)
    assert actual.frames["000002"]["seq"][0].as_py() == 9007199254740993


@pytest.mark.parametrize("old,new", [(b"3\t1", b"\\N\t1"), (b"2.2500", b"NaN")])
def test_arrow_stock_pages_keep_legacy_null_normalization(old, new):
    data = DATA.replace(old, new, 1)
    expected = process_code_range_payload(data, spec())
    actual = process_code_range_payload(data, spec(), arrow_frames=True)
    for code, page in actual.frames.items():
        assert isinstance(page, pd.DataFrame)
        pd.testing.assert_frame_equal(page, expected.frames[code], check_exact=True)


def test_canonical_single_stock_page_keeps_existing_arrow_buffers():
    from snapshot.page_processing import _group_arrow_page

    page = pa.table({"code": ["000001", "000001"], "seq": [2**54 + 1, 1]})
    frames, retained = _group_arrow_page(page, ("000001",))
    assert retained == 2
    assert frames["000001"] is page

    mixed_page = page.set_column(0, "code", pa.array(["1", "000002"]))
    frames, retained = _group_arrow_page(mixed_page, ("000001",))
    assert retained == 1
    assert frames["000001"].to_pydict() == {"code": ["000001"], "seq": [2**54 + 1]}


@pytest.mark.parametrize('dtype', ['object', 'string', 'string[pyarrow]'])
@pytest.mark.parametrize('pool', [('000001', '000002'), ('000002',), ('999999',)])
def test_code_dictionary_normalization_keeps_collisions_types_order_and_input(dtype, pool):
    page = pd.DataFrame(dict(code=pd.Series(['2', '000001', '000002', '1', '3', '2'], dtype=dtype),
        seq=[2**54+1, 6, 5, 4, 3, 2], side=pd.Series(['B', None, 'S', 'B', 'S', None], dtype='string')))
    page.index = [8, 8, 3, 2, 2, 8]
    original = page.copy(deep=True)
    expected_page = page.copy()
    expected_page['code'] = expected_page.code.astype('string').str.zfill(6)
    expected_page = expected_page.loc[expected_page.code.isin(pool)]
    expected = {str(code):frame.reset_index(drop=True)
        for code, frame in expected_page.groupby('code', sort=False, observed=True)}
    frames, retained = group_code_page(page, pool)
    assert list(frames) == sorted(expected) and retained == len(expected_page)
    for code in frames:
        pd.testing.assert_frame_equal(frames[code], expected[code], check_exact=True)
    pd.testing.assert_frame_equal(page, original, check_exact=True)
