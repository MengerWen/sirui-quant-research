"""Compare cache payload accounting with the public pandas contract."""
import numpy as np
import pandas as pd
import pytest
from algobench.formal_scoring_workspace import ScoringWorkspace, _retained_payload_bytes


def frame_of(kind):
    data = {
        "numeric": dict(i=np.arange(12, dtype=np.int64), f=np.linspace(-0., 1., 12),
            c=np.arange(12, dtype=np.complex128), b=np.arange(12) % 2 == 0),
        "object": dict(s=["B", "longer", None, float("nan")] * 3,
            cells=[[1, 2], {"a": 1}, (), pd.NA] * 3),
        "nullable": {str(dtype): pd.array([1, None, 0] * 4, dtype=dtype)
            for dtype in ("Int64", "UInt32", "Float64", "boolean")},
        "string": dict(s=pd.array(["a", "", None] * 4, dtype="string[python]")),
        "category": dict(s=pd.Categorical(["a", "b", None] * 4),
            n=pd.Categorical([1, 2, None] * 4)),
        "temporal": dict(t=pd.date_range("2026-03-19", periods=12, freq="ms"),
            z=pd.date_range("2026-03-19", periods=12, freq="h", tz="Asia/Shanghai"),
            d=pd.to_timedelta(np.arange(12), unit="ms"),
            p=pd.period_range("2026-01", periods=12, freq="M")),
        "sparse": dict(s=pd.arrays.SparseArray([0, 1, 0] * 4)),
        "empty_columns": {},
    }
    return pd.DataFrame(data[kind], index=pd.RangeIndex(12))


@pytest.mark.parametrize("kind", ["numeric", "object", "nullable", "string", "category", "temporal", "sparse", "empty_columns"])
@pytest.mark.parametrize("layout", ["full", "strided", "empty"])
@pytest.mark.parametrize("index_kind", ["range", "strings", "multi"])
def test_payload_arrays_match_pandas_deep_total(kind, layout, index_kind):
    frame = frame_of(kind)
    if index_kind == "strings":
        frame.index = pd.Index([str(i % 5) for i in range(len(frame))])
    elif index_kind == "multi":
        frame.index = pd.MultiIndex.from_arrays([np.arange(len(frame)) % 3, np.arange(len(frame))])
    if layout == "strided":
        frame = frame.iloc[::2]
    elif layout == "empty":
        frame = frame.iloc[:0]
    reference = int(frame.memory_usage(index=True, deep=True).sum())
    assert _retained_payload_bytes(frame) == reference
    workspace = ScoringWorkspace()
    workspace.store("matching", "stock", frame)
    assert workspace.retained_bytes_by_cache()["matching"] == reference


@pytest.mark.parametrize("duplicate", [False, True])
def test_payload_arrays_support_column_axes_and_preserve_metadata(duplicate):
    frame = frame_of("numeric")
    frame.columns = ["same"] * 4 if duplicate else pd.MultiIndex.from_tuples([(c, 1) for c in frame.columns])
    reference = int(frame.memory_usage(index=True, deep=True).sum())
    class Metadata:
        def __deepcopy__(self, memo):
            raise AssertionError("cache measurement copied metadata")
    payload = Metadata()
    frame.attrs["source"] = payload
    assert _retained_payload_bytes(frame) == reference
    assert frame.attrs["source"] is payload


def test_payload_arrays_remeasure_mutated_frame_and_count_shared_leaves_once():
    frame = frame_of("numeric")
    for value in ("tiny", "a longer string value"):
        frame["label"] = value
        assert _retained_payload_bytes(frame) == int(frame.memory_usage(index=True, deep=True).sum())
    payload = [frame, frame]
    assert _retained_payload_bytes(payload) == __import__("sys").getsizeof(payload) + int(frame.memory_usage(index=True, deep=True).sum())


def test_payload_arrays_preserve_dataframe_subclass_contract():
    class AccountedFrame(pd.DataFrame):
        def memory_usage(self, index=True, deep=False):
            return pd.Series([1729], dtype="int64")
    assert _retained_payload_bytes(AccountedFrame({"value": [1]})) == 1729


def test_payload_arrays_match_arrow_extensions():
    pa = pytest.importorskip("pyarrow")
    frame = pd.DataFrame({"str": pd.array(["a", None], dtype="string[pyarrow]"),
        "int": pd.arrays.ArrowExtensionArray(pa.array([1, None], type=pa.int64())),
        "list": pd.arrays.ArrowExtensionArray(pa.array([[1, 2], None], type=pa.list_(pa.int64())))})
    for selected in (frame, frame.iloc[1:], frame.iloc[:0]):
        assert _retained_payload_bytes(selected) == int(selected.memory_usage(index=True, deep=True).sum())
