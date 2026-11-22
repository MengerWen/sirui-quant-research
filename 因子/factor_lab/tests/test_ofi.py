from __future__ import annotations

import numpy as np
import pandas as pd

from factor_lab.factors.ofi import _with_ofi_increment


def test_ofi_increment_formula_and_sign() -> None:
    df = pd.DataFrame(
        {
            "code": ["000001"] * 4,
            "date": ["2024-01-02"] * 4,
            "dt": pd.to_datetime(
                [
                    "2024-01-02 09:30:00.000",
                    "2024-01-02 09:30:00.100",
                    "2024-01-02 09:30:00.200",
                    "2024-01-02 09:30:00.300",
                ]
            ),
            "b1": [10000, 10100, 10100, 10000],
            "b1_v": [100, 120, 150, 90],
            "a1": [10200, 10200, 10100, 10200],
            "a1_v": [80, 70, 60, 50],
            "mid_price": [1.01, 1.015, 1.01, 1.01],
            "micro_price": [1.01, 1.015, 1.01, 1.01],
        }
    )
    out = _with_ofi_increment(df)
    assert np.isnan(out["ofi_e"].iloc[0])
    assert out["ofi_e"].iloc[1] == 130
    assert out["ofi_e"].iloc[2] == -30
    assert out["ofi_e"].iloc[3] == -90


def test_ofi_resets_on_gap() -> None:
    df = pd.DataFrame(
        {
            "code": ["000001"] * 2,
            "date": ["2024-01-02"] * 2,
            "dt": pd.to_datetime(["2024-01-02 09:30:00", "2024-01-02 09:30:01"]),
            "b1": [10000, 10100],
            "b1_v": [100, 120],
            "a1": [10200, 10200],
            "a1_v": [80, 70],
            "mid_price": [1.01, 1.015],
            "micro_price": [1.01, 1.015],
        }
    )
    out = _with_ofi_increment(df)
    assert out["segment_id"].tolist() == [1, 2]
    assert np.isnan(out["ofi_e"].iloc[1])


def test_compiled_windows_match_independent_pandas_for_gaps_missingness_and_rounding():
    import pytest
    from factor_lab.native_ofi import compute_group, native_kernel
    from factor_lab.factors.ofi import _rolling_same_segment_sum
    kernel = native_kernel()
    if kernel is None:
        pytest.skip("requires the compiled factor_lab_ofi_l1 library")
    rng = np.random.default_rng(523876)
    n = 7000
    gaps = rng.choice([50_000_000, 100_000_000, 150_000_000, 150_000_001, 0],
                      size=n, p=[.05, .84, .05, .03, .03])
    frame = pd.DataFrame({"dt": pd.to_datetime(np.cumsum(gaps), unit="ns")})
    for col in ("b1", "a1"):
        frame[col] = rng.integers(100, 104, n)
    for col in ("b1_v", "a1_v"):
        frame[col] = np.ldexp(rng.normal(size=n), rng.integers(-37, 37, n))
    frame.loc[::41, "b1_v"] = np.nan
    frame = frame.sample(frac=1., random_state=7).reset_index(drop=True)
    frozen = _with_ofi_increment(frame)
    for window in (0, 1, 3, 1000):
        native = compute_group(frame, window, kernel)
        expected = _rolling_same_segment_sum(frozen, W_s=window).reindex(frozen.index)
        for actual, reference in ((native.ofi_e, frozen.ofi_e), (native.raw_factor, expected)):
            keep = reference.notna()
            np.testing.assert_array_equal(actual.isna(), ~keep)
            np.testing.assert_array_equal(actual[keep].to_numpy().view(np.uint64),
                                          reference[keep].to_numpy().view(np.uint64))
        np.testing.assert_array_equal(native.segment_id, frozen.segment_id)
