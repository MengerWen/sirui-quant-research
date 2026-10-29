"""Frozen v1 identities for full numeric arrays and object blocks."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
from algobench.formal_exactness import frame_exactness_identities, frame_input_identities


def inputs(size):
    axis = np.arange(size)
    floating = np.resize(np.array([0., -0., np.nan, np.inf, -np.inf, 1. / 3]), size)
    frame = pd.DataFrame(dict(i8=axis.astype(np.int8), i64=axis.astype(np.int64) + 2**54,
        u64=axis.astype(np.uint64) + np.uint64(2**63), f64=floating,
        f32=floating.astype(np.float32), boolean=axis % 2 == 0,
        complex=floating.astype(np.complex128) + 2j,
        time=pd.Timestamp("2026-03-19") + pd.to_timedelta(axis, unit="ns"),
        duration=pd.to_timedelta(axis, unit="ns"),
        nullable=pd.array(np.where(axis % 5, axis, np.nan), dtype="Int64"),
        timezone=pd.date_range("2026-03-19", periods=size, freq="ns", tz="Asia/Shanghai"),
        category=pd.Categorical(np.resize([1, 2, 3], size)),
        text=np.resize(np.array(["B", "S", None, ""], object), size)))
    return frame


def identities(frame):
    projections = dict(full=tuple(frame.columns), numeric=tuple(frame.columns[:7]),
        sparse=tuple(frame.columns[::3]))
    positions = dict(sparse=np.arange(0, len(frame), 3, dtype=np.int64))
    return dict(projections=frame_exactness_identities(frame, projections, row_positions=positions),
        inputs=frame_input_identities(frame))


@pytest.mark.parametrize("size", [0, 7, 32775])
@pytest.mark.parametrize("layout", ["full", "strided"])
def test_whole_column_arrays_preserve_frozen_v1_identities(size, layout):
    fixture = json.loads(Path(__file__).with_name("fixtures").joinpath("exactness_whole_column_v1.json").read_text())
    frame = inputs(size)
    if layout == "strided":
        frame = frame.iloc[::2]
    assert identities(frame) == fixture["identities"][str(size) + ":" + layout]
