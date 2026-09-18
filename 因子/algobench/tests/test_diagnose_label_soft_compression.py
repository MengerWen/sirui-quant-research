from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import diagnose_label_soft_compression as module


CALENDAR = ["2025-06-02", "2025-06-03", "2025-06-04", "2025-06-05",
            "2025-06-06", "2025-06-09", "2025-06-10"]


def test_soft_compress_matches_piecewise_log_and_preserves_order():
    z = np.array([-30.0, -5.0, -3.0, -1.0, 0.0, 2.0, 3.0, 5.0, 10.0, 100.0])
    out = module.soft_compress(z, 3.0)
    np.testing.assert_allclose(out[[2, 3, 4, 5, 6]], z[[2, 3, 4, 5, 6]])
    assert out[7] == pytest.approx(3 + np.log(3))
    assert out[8] == pytest.approx(3 + np.log(8))
    assert out[0] == pytest.approx(-(3 + np.log(28)))
    assert np.all(np.diff(out) > 0)


def reference():
    return pd.DataFrame({
        "code": ["000001", "000002", "300001", "300002", "000003", "000004", "000005", "000006"],
        "board_type": ["MainBoard", "MainBoard", "GEM", "GEM", "MainBoard", "MainBoard",
                       "MainBoard", "MainBoard"],
        "special_type": ["Normal"] * 8,
        "listed_date": ["2010-01-04", "2010-01-04", "2025-06-04", "2025-06-06", "2010-01-04",
                        "2010-01-04", "2010-01-04", "2010-01-04"],
        "de_listed_date": ["", "", "", "", "2025-06-01", "", "", ""],
        "prev_close": ["10", "10", "20", "0", "5", "8", "10", "10"],
        "limit_up": ["11.00", "11.00", "0", "0", "5.5", "8.80", "11.00", "11.00"],
        "limit_down": ["9.00", "9.00", "0", "0", "4.5", "7.20", "9.00", "9.00"],
        "daily_volume": ["100", "100", "100", "0", "100", "100", "0", "100"],
    })


def trades():
    return pd.DataFrame({
        "code": ["000001", "000002", "300001", "000004", "000006"],
        "entry_notional": ["1000", "1100", "2000", "880", "900"],
        "entry_qty": ["100", "100", "100", "100", "100"],
        "entry_trades": ["3", "2", "1", "4", "2"],
        "entry_min": ["9.9", "11.0", "20", "8.5", "9.0"],
        "entry_max": ["10.1", "11.0", "20", "9.1", "9.0"],
        "exit_notional": ["1050", "1100", "2400", None, "900"],
        "exit_qty": ["100", "100", "100", "0", "100"],
        "exit_trades": ["2", "1", "1", "0", "1"],
        "exit_min": ["10.4", "11.0", "24", None, "9.0"],
        "exit_max": ["10.6", "11.0", "24", None, "9.0"],
        "duplicate_trade_keys": ["0", "0", "0", "1", "0"],
    })


def test_assemble_day_computes_vwap_return_and_annotations():
    frame = module.assemble_day("2025-06-05", reference(), trades(), CALENDAR)
    rows = frame.set_index("code")
    # 000003 delisted before the day; 300002 lists after it.
    assert list(rows.index) == ["000001", "000002", "000004", "000005", "000006", "300001"]
    assert rows.loc["000001", "ret"] == pytest.approx(0.05)
    assert not rows.loc["000001", list(module.ANNOTATIONS)].any()
    # A limit-up seal at entry blocks longs only, and its label stays usable.
    assert rows.loc["000002", "long_blocked_at_entry"]
    assert not rows.loc["000002", "short_blocked_at_entry"]
    assert rows.loc["000002", "exit_limit_up_sealed"] and rows.loc["000002", "ret"] == 0
    assert rows.loc["000006", "short_blocked_at_entry"]
    assert rows.loc["000006", "exit_limit_down_sealed"] and rows.loc["000006", "ret"] == 0
    assert rows.loc["000004", "no_exit_trade"] and np.isnan(rows.loc["000004", "ret"])
    assert rows.loc["000004", "duplicate_trade_keys"] == 1
    assert rows.loc["000005", "suspended"] and rows.loc["000005", "no_entry_trade"]
    assert np.isnan(rows.loc["000005", "ret"])
    assert rows.loc["300001", "listing_session"] == 2
    assert rows.loc["300001", "new_listing"] and rows.loc["300001", "limit_unknown"]
    assert not rows.loc["300001", "long_blocked_at_entry"]


def test_assemble_day_marks_codes_without_trades_as_missing():
    frame = module.assemble_day("2025-06-05", reference(), trades().iloc[:0], CALENDAR)
    assert frame["no_entry_trade"].all() and frame["ret"].isna().all()


def synthetic_panel(days=3, n=1200, seed=0):
    rng = np.random.default_rng(seed)
    parts = []
    for i in range(days):
        frame = pd.DataFrame({"date": f"2025-06-0{i + 2}", "code": [f"{k:06d}" for k in range(n)],
                              "ret": rng.standard_t(3, n) * 0.004})
        for flag in module.ANNOTATIONS:
            frame[flag] = False
        frame.loc[:9, "long_blocked_at_entry"] = True
        frame.loc[10:14, "ret"] = np.nan
        frame["suspended"] = frame["ret"].isna()
        frame["no_entry_trade"] = frame["ret"].isna()
        frame["no_exit_trade"] = frame["ret"].isna()
        frame["duplicate_trade_keys"] = 0
        parts.append(frame)
    return pd.concat(parts, ignore_index=True)


def test_standardize_keeps_every_labelled_row_and_scales_each_day():
    panel = synthetic_panel()
    kept = module.standardize(panel)
    assert len(kept) == 3 * 1195
    assert kept["long_blocked_at_entry"].sum() == 30
    day = kept[kept["date"] == "2025-06-02"]
    assert np.median(day["z"]) == pytest.approx(0.0, abs=1e-12)
    assert np.median(np.abs(day["z"])) * 1.4826 == pytest.approx(1.0, rel=1e-9)


def test_standardize_drops_days_below_size_floor():
    assert module.standardize(synthetic_panel(days=1, n=1003)).empty


def test_summarize_reports_candidate_compression_rates():
    panel = synthetic_panel()
    kept = module.standardize(panel)
    summary = module.summarize(panel, kept)
    abs_z = np.abs(kept["z"].to_numpy())
    assert summary["sample_rows"] == len(kept)
    assert summary["missing_label"]["total"] == 15
    assert summary["labelled_annotations"]["long_blocked_at_entry"] == 30
    assert summary["abs_z_quantiles"]["0.99"] == pytest.approx(np.quantile(abs_z, 0.99))
    by_c = {row["c"]: row for row in summary["c_candidates"]}
    assert by_c[3.0]["rows_compressed_rate"] == pytest.approx(np.mean(abs_z > 3))
    assert by_c[3.0]["compressed_energy_share_above_c"] < by_c[3.0]["raw_energy_share_above_c"]
    assert by_c[10.0]["rows_compressed_rate"] <= by_c[2.0]["rows_compressed_rate"]
    assert set(summary["per_year"]) == {"2025"}
    assert summary["top1pct_rows"] == int(np.sum(abs_z > np.quantile(abs_z, 0.99)))


def test_sql_uses_half_open_minute_windows():
    sql = module.sql_trades("2025-06-05")
    assert "data_time >= '2025-06-05 09:35:00' AND data_time < '2025-06-05 09:36:00'" in sql
    assert "data_time >= '2025-06-05 09:45:00' AND data_time < '2025-06-05 09:46:00'" in sql
