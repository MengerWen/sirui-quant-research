from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from lowlat.events import classify_phase


@pytest.mark.parametrize("timezone", [None, "Asia/Shanghai", "America/New_York"])
def test_phase_matches_local_microsecond_clock(timezone):
    rng = np.random.default_rng(380)
    ns = rng.integers(0, 86_400_000_000_000, 10000)
    endpoints = np.array([34_200, 41_400, 46_800, 53_820], dtype=np.int64) * 10**9
    ns = np.concatenate([ns, (endpoints[:, None] + np.array([-1000, -1, 0, 1, 999, 1000])).ravel()])
    values = pd.Series(pd.Timestamp("2026-04-22") + pd.to_timedelta(ns, unit="ns"))
    values.loc[len(values)] = pd.NaT
    if timezone:
        values = values.dt.tz_localize(timezone)
    tod = values.dt.strftime("%H:%M:%S.%f")
    cont = ((tod >= "09:30:00.000000") & (tod <= "11:30:00.000000")) | ((tod >= "13:00:00.000000") & (tod < "14:57:00.000000"))
    expected = pd.Series(pd.NA, index=values.index, dtype="object").mask(cont, "cont")
    pd.testing.assert_series_equal(classify_phase(values), expected)


def test_prepared_replay_accepts_strides_and_readonly_without_recompilation():
    pytest.importorskip("numba")
    from algobench.event_prestate_accel import _compiled_replay, prepare_event_prestate_kernel

    prepare_event_prestate_kernel()
    signatures = tuple(_compiled_replay.signatures)
    for readonly in [False, True]:
        arrays = [np.zeros(4, dtype=t)[::2] for t in [np.int8, bool, bool] + [np.int64] * 8 + [np.int8] * 2 + [np.int64] * 2]
        arrays[0][:] = 0
        arrays[1][:] = True
        arrays[2][:] = True
        arrays[6][:] = 1
        arrays[7][:] = 100
        arrays[11][:] = 1
        arrays[13][:] = 1
        arrays[14][:] = 100
        episode_arrays = [
            np.zeros(4, dtype=bool)[::2],
            np.full(4, -1, dtype=np.int64)[::2],
            np.zeros(4, dtype=np.int64)[::2],
        ]
        if readonly:
            for a in [*arrays, *episode_arrays]:
                a.flags.writeable = False
        args = (*arrays, 0, 1000000, 1, 0, False, *episode_arrays, False)
        actual = _compiled_replay(*args)
        expected = _compiled_replay.py_func(*args)
        for a, b in zip(actual, expected):
            np.testing.assert_array_equal(a, b)
        assert tuple(_compiled_replay.signatures) == signatures
