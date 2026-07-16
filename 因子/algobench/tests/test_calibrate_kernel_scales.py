from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pandas as pd
import pytest
import yaml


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
