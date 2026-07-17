from __future__ import annotations

from dataclasses import asdict
import importlib.util
import math
from pathlib import Path
import sys

import pandas as pd
import pytest
import yaml

from algobench.formal_pairing import (
    PAIR_CANDIDATE_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
)


ALGOBENCH_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ALGOBENCH_ROOT.parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "calibrate_kernel_scales.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("calibrate_kernel_scales", SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


calibration = _load_module()


def _golden_candidates() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    dates = ("2019-12-31", "2021-06-01", "2022-07-15")
    codes = ("000001", "000002", "000003")
    for code_index, code in enumerate(codes, start=1):
        for date_index, date in enumerate(dates, start=1):
            for row_index in range(6):
                cancel_order_id = code_index * 100_000 + date_index * 100 + row_index
                cancel_seq = cancel_order_id * 10
                cancel_ts = pd.Timestamp(date) + pd.Timedelta(
                    hours=9, minutes=31 + row_index
                )
                distance = float(code_index * (row_index + 1)) + date_index / 10.0
                cancel_qty = float(100 * code_index + 25 * (row_index + 1))
                if code == "000002" and date == "2021-06-01" and row_index == 5:
                    cancel_qty = 0.0
                replacement_qty = float(
                    (100 * code_index + 25 * (row_index + 1))
                    * (0.8 + 0.2 * (row_index % 3))
                )
                spread = float(1 + (row_index % 3))
                price_change = float((row_index % 5) - 2)
                rows.append(
                    {
                        "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
                        "date": date,
                        "code": code,
                        "channel_no": code_index,
                        "cancel_order_id": cancel_order_id,
                        "cancel_seq": cancel_seq,
                        "cancel_ts": cancel_ts,
                        "replacement_order_id": cancel_order_id + 50_000,
                        "replacement_submit_seq": cancel_seq + 1,
                        "replacement_submit_ts": cancel_ts
                        + pd.Timedelta(seconds=distance),
                        "side": "B",
                        "sequence_mode": "channel_seq",
                        "cancel_segment_id": "continuous_0930_1030",
                        "replacement_segment_id": "continuous_0930_1030",
                        "delta_t_seconds": distance,
                        "delta_event_count": distance * 10.0,
                        "abs_delta_t_seconds": distance,
                        "abs_delta_event_count": distance * 10.0,
                        "cancel_event_qty": cancel_qty,
                        "cancel_remaining_before": cancel_qty,
                        "cancel_remaining_after": 0.0,
                        "replacement_submit_qty": replacement_qty,
                        "abs_log_qty_ratio_cancelled": abs(
                            math.log((replacement_qty + 1e-12) / (cancel_qty + 1e-12))
                        ),
                        "abs_log_qty_ratio_residual": 0.0,
                        "old_price_tick": 10_000.0,
                        "new_price_tick": 10_000.0 + price_change,
                        "price_change_ticks": price_change,
                        "directed_price_change_ticks": price_change,
                        "abs_price_diff_ticks": abs(price_change),
                        "cancel_spread_ticks_pre": spread,
                        "price_distance_spread_units": abs(price_change) / spread,
                        "replace_live_at_cancel": False,
                        "replace_traded_before_cancel": False,
                    }
                )
            # All structural sort keys tie; stable sorting must keep the row above.
            tied = dict(rows[-6])
            tied["replacement_submit_qty"] = float(tied["replacement_submit_qty"]) * 1.5
            tied["abs_log_qty_ratio_cancelled"] = abs(
                math.log(
                    (float(tied["replacement_submit_qty"]) + 1e-12)
                    / (float(tied["cancel_event_qty"]) + 1e-12)
                )
            )
            rows.append(tied)
    return pd.DataFrame(rows, columns=PAIR_CANDIDATE_COLUMNS)


def _candidates() -> pd.DataFrame:
    rows = []
    quantities = [100.0, 200.0, 300.0, 400.0]
    for index, (distance, qty) in enumerate(zip([1.0, 2.0, 3.0, 4.0], quantities), start=1):
        cancel_ts = pd.Timestamp(f"2021-06-01 09:3{index}:00")
        rows.append(
            {
                "date": "2021-06-01",
                "code": "000001",
                "side": "B",
                "cancel_order_id": index,
                "cancel_seq": index * 100,
                "cancel_ts": cancel_ts,
                "replacement_order_id": 100 + index,
                "replacement_submit_seq": index * 100 + 1,
                "replacement_submit_ts": cancel_ts + pd.Timedelta(seconds=distance),
                "abs_delta_t_seconds": distance,
                "abs_delta_event_count": distance * 10.0,
                "cancel_event_qty": qty,
                "replacement_submit_qty": qty,
                "abs_log_qty_ratio_cancelled": 0.0,
                "abs_price_diff_ticks": float(index % 2),
                "price_distance_spread_units": float(index % 2),
                "cancel_spread_ticks_pre": 1.0 + float(index % 2),
            }
        )
        # A wider same-cancel candidate verifies deterministic structural local selection.
        rows.append(
            {
                **rows[-1],
                "replacement_order_id": 200 + index,
                "replacement_submit_seq": index * 100 + 2,
                "replacement_submit_ts": cancel_ts + pd.Timedelta(seconds=distance + 10),
                "abs_delta_t_seconds": distance + 10.0,
                "abs_delta_event_count": distance * 10.0 + 5.0,
                "replacement_submit_qty": quantities[-index],
                "abs_log_qty_ratio_cancelled": abs(
                    __import__("math").log(quantities[-index] / qty)
                ),
            }
        )
    rows.append(
        {
            **rows[0],
            "date": "2024-01-02",
            "cancel_ts": pd.Timestamp("2024-01-02 09:31:00"),
            "replacement_submit_ts": pd.Timestamp("2024-01-02 09:31:01"),
            "cancel_order_id": 999,
            "cancel_seq": 9990,
            "replacement_order_id": 9991,
            "replacement_submit_seq": 9991,
        }
    )
    return pd.DataFrame(rows)


def test_calibration_golden_oracle():
    result = calibration.calibrate_from_candidates(_golden_candidates(), seed=20260716)

    assert asdict(result) == {
        "training_rows": 41,
        "dropped_nontraining_rows": 21,
        "real_pair_rows": 35,
        "scale_short_seconds": 3.3,
        "scale_mid_seconds": 6.2,
        "scale_long_seconds": 9.75,
        "scale_short_events": 33.0,
        "scale_mid_events": 62.0,
        "scale_long_events": 97.5,
        "theta_qty": 0.3219280948873615,
        "quantity_separation": 0.5428571428571429,
        "quantity_cutoff": 0.22314355131420915,
        "theta_price": 1.0,
        "theta_bbo_ticks": 2.0,
        "seed": 20260716,
        "candidate_hash": (
            "6cd476f4727fa83a00b85a031d0feb0790de0ed5589ad9d87d1b346aabd43377"
        ),
    }


def test_calibration_is_training_only_deterministic_and_freezes_mid_scale():
    first = calibration.calibrate_from_candidates(_candidates(), seed=7)
    second = calibration.calibrate_from_candidates(_candidates(), seed=7)

    assert first == second
    assert first.training_rows == 8
    assert first.dropped_nontraining_rows == 1
    assert first.real_pair_rows == 4
    assert first.scale_short_seconds == pytest.approx(1.75)
    assert first.scale_mid_seconds == pytest.approx(2.5)
    assert first.scale_long_seconds == pytest.approx(3.25)
    assert first.theta_qty > 0
    assert first.theta_price > 0
    assert first.theta_bbo_ticks >= 1.0


def test_calibration_rejects_any_label_return_or_ic_column():
    candidates = _candidates()
    candidates["future_return_d1"] = 0.01

    with pytest.raises(ValueError, match="forbidden label/return"):
        calibration.calibrate_from_candidates(candidates)


def test_writes_frozen_overlay_markdown_and_distribution_plot(tmp_path):
    yaml_path = tmp_path / "configs" / "params_set01_frozen.yaml"
    report_path = tmp_path / "reports" / "PARAMS_SET01_CALIBRATION.md"
    plot_path = tmp_path / "reports" / "calibration" / "distributions.png"

    result = calibration.write_calibration_outputs(
        _candidates(),
        yaml_path=yaml_path,
        report_path=report_path,
        plot_path=plot_path,
        seed=11,
    )

    document = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    assert result.real_pair_rows == 4
    assert document["calibration"]["train_start"] == "2020-01-02"
    assert document["calibration"]["train_end"] == "2022-12-31"
    assert document["calibration"]["return_labels_read"] is False
    assert "params_set10" in document["parameter_sets"]
    assert "params_set58_pairing" in document["parameter_sets"]
    assert "pending_calibration" not in yaml_path.read_text(encoding="utf-8")
    report = report_path.read_text(encoding="utf-8")
    assert "2020-01-02 ~ 2022-12-31" in report
    assert "未读取任何收益标签" in report
    assert plot_path.exists() and plot_path.stat().st_size > 0
