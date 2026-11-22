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


def test_snapshot_executable_reads_normalizes_samples_and_publishes(tmp_path, monkeypatch):
    import os
    import subprocess
    from pathlib import Path

    import pytest
    import pyarrow as pa
    import pyarrow.parquet as pq

    from factor_lab.factors.ofi import OFIBestLevel
    from factor_lab.io_snap import normalize_snapshot

    executable = os.environ.get("SIRUI_TEST_OFI_CLI")
    if not executable:
        candidate = Path(__file__).resolve().parents[3] / ".local-output/native/bin/factor_lab_ofi"
        if not candidate.is_file():
            pytest.skip("requires the factor_lab_ofi Parquet executable")
        executable = str(candidate)
    monkeypatch.setattr("factor_lab.native_ofi.native_kernel", lambda: None)
    day = "2024-01-03"
    times = ["13:00:00", "13:00:00", "13:00:00.100", "12:59:59", "14:57:00",
             "11:30:59", "09:30:00", "09:29:59", "13:00:01", "13:00:01", "13:00:02"]
    stamp = pd.DatetimeIndex(pd.to_datetime([f"{day} {t}" for t in times], format="mixed"))
    for unit, timezone in [("ns", None), ("us", None), ("ns", "Asia/Shanghai")]:
        schema_clock = pa.timestamp(unit, tz=timezone)
        dt = stamp if timezone is None else stamp.tz_localize(timezone)
        source = pa.table({
            "code": [1] * 10 + [2], "dt": pa.array(dt, type=schema_clock),
            "phase": ["cont"] * 9 + ["call", "cont"],
            "b1": [101, 99, 102, 102, 102, 103, 104, 104, 105, 106, 107],
            "a1": [110] * 11, "a1_v": [10] * 11, "b1_v": [11, 12, 13, 14, 15, 16, 17, 18, None, 19, 20],
        })
        tag = f"{unit}-{'zoned' if timezone else 'local'}"
        input_path, output_path = tmp_path / f"行情-{tag}.parquet", tmp_path / f"因子-{tag}.parquet"
        pq.write_table(source, input_path)
        cli = [executable, "000001", "1", "3", str(output_path), "--price-scale", "100",
               "--session", "09:30", "11:30", "13:00", "14:57", str(input_path)]
        subprocess.run(cli, check=True)
        actual = pq.ParquetFile(output_path).read().to_pandas()
        snap = normalize_snapshot(source.to_pandas(), code="000001", date=day, price_scale=100, session={})
        expected = OFIBestLevel().compute(snap, delta_s=1, W_s=3, ctx=None)
        pd.testing.assert_frame_equal(actual, expected, check_dtype=False, check_exact=True)
        original = output_path.read_bytes()
        assert subprocess.run(cli, capture_output=True).returncode != 0
        assert output_path.read_bytes() == original
        assert not list(tmp_path.glob(".factor-lab-ofi-*"))
