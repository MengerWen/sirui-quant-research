from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

from test_formal_candidate_gate_calibration import candidate_fixture


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "calibrate_kernel_scales.py"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "calibrate_kernel_scales_test", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


calibration = _load_module()


def gated_candidates() -> pd.DataFrame:
    frame = candidate_fixture()
    frame["qty_log_distance_best"] = np.log1p(
        frame["qty_gate_distance_fraction"].astype(float)
    )
    frame["replacement_marketability"] = np.where(
        frame["price_gate_lane"].eq("special_or_marketable"),
        np.where(frame["cancel_order_id"].eq(3), 0.25, 0.75),
        0.0,
    )
    return frame


def test_half_saturation_formula_is_exact():
    scale = calibration.half_saturation_scale(7.5)

    assert scale == pytest.approx(7.5 / math.log(2.0))
    assert 1.0 - math.exp(-7.5 / scale) == pytest.approx(0.5)


def test_observed_positive_median_uses_registered_default_only_when_all_zero():
    observed = calibration.observed_positive_half_saturation(
        [0.0, np.nan, 0.2, 0.4, np.inf],
        source_column="distance",
        lane_filter="all",
        fallback_default=1.0,
    )
    fallback = calibration.observed_positive_half_saturation(
        [0.0, np.nan],
        source_column="distance",
        lane_filter="all",
        fallback_default=1.25,
    )

    assert observed.positive_median == pytest.approx(0.3)
    assert observed.value == pytest.approx(0.3 / math.log(2.0))
    assert observed.positive_sample_count == 2
    assert observed.fallback_default_not_calibrated is False
    assert fallback.value == 1.25
    assert fallback.fallback_default_not_calibrated is True


def test_gated_scales_use_best_quantity_distance_and_ordinary_tick_distance():
    frame = gated_candidates()
    result = calibration.calibrate_gated_kernel_scales(
        [frame],
        quantity_gate_fraction=0.50,
        limit_price_gate_ticks=2,
        calibration_dates=tuple(sorted(frame["date"].unique())),
    )
    accepted = frame.loc[
        frame["qty_gate_distance_fraction"].le(0.50)
        & (
            frame["price_gate_lane"].eq("special_or_marketable")
            | frame["price_gate_distance_ticks"].le(2)
        )
    ]
    expected_qty = accepted.loc[
        accepted["qty_log_distance_best"].gt(0), "qty_log_distance_best"
    ].median()
    ordinary_price = accepted.loc[
        accepted["price_gate_lane"].eq("limit_tick")
        & accepted["price_gate_distance_ticks"].gt(0),
        "price_gate_distance_ticks",
    ]

    assert result.scales["theta_qty"].source_column == (
        "log1p(qty_gate_distance_fraction)"
    )
    assert result.scales["theta_qty"].positive_median == pytest.approx(expected_qty)
    assert result.scales["theta_qty"].value == pytest.approx(
        expected_qty / math.log(2.0)
    )
    assert result.scales["theta_price_ticks"].positive_median == pytest.approx(
        ordinary_price.median()
    )
    assert result.scales["theta_price_ticks"].lane_filter == "ordinary_limit_only"


def test_special_lane_cannot_pollute_ordinary_price_tick_scale():
    frame = gated_candidates()
    frame.loc[
        frame["price_gate_lane"].eq("special_or_marketable"),
        "price_gate_distance_ticks",
    ] = 1_000_000.0
    first = calibration.calibrate_gated_kernel_scales(
        [frame],
        quantity_gate_fraction=0.50,
        limit_price_gate_ticks=2,
        calibration_dates=tuple(sorted(frame["date"].unique())),
    )
    frame.loc[
        frame["price_gate_lane"].eq("special_or_marketable"),
        "price_gate_distance_ticks",
    ] = 9_000_000.0
    second = calibration.calibrate_gated_kernel_scales(
        [frame],
        quantity_gate_fraction=0.50,
        limit_price_gate_ticks=2,
        calibration_dates=tuple(sorted(frame["date"].unique())),
    )

    assert first.scales["theta_price_ticks"] == second.scales["theta_price_ticks"]
    assert first.scales["theta_marketability_ticks"].positive_sample_count > 0


def test_calibration_is_row_order_and_batch_boundary_invariant():
    frame = gated_candidates()
    dates = tuple(sorted(frame["date"].unique()))
    first = calibration.calibrate_gated_kernel_scales(
        [frame.iloc[:40], frame.iloc[40:]],
        quantity_gate_fraction=0.50,
        limit_price_gate_ticks=2,
        calibration_dates=dates,
    )
    second = calibration.calibrate_gated_kernel_scales(
        [frame.sample(frac=1.0, random_state=20260727)],
        quantity_gate_fraction=0.50,
        limit_price_gate_ticks=2,
        calibration_dates=dates,
    )

    assert first.candidate_hash == second.candidate_hash
    assert first.scales == second.scales
    assert first.accepted_edge_count == second.accepted_edge_count


def test_source_contains_no_old_quantity_shuffle_or_separation_contract():
    text = SCRIPT_PATH.read_text(encoding="utf-8")

    assert "permuted_abs_log_qty" not in text
    assert "_quantity_separation_scale" not in text
    assert "stable_plateau_half_saturation" not in text
    assert "rng." not in text


def test_cli_reads_candidate_parquet_and_writes_observed_scale_outputs(
    tmp_path, capsys
):
    candidate_root = tmp_path / "candidates"
    candidate_root.mkdir()
    frame = gated_candidates()
    frame.to_parquet(candidate_root / "components.parquet", index=False)
    json_output = tmp_path / "scales.json"
    report_output = tmp_path / "scales.md"

    assert calibration.main(
        [
            "--candidate-root",
            str(candidate_root),
            "--quantity-gate-fraction",
            "0.50",
            "--limit-price-gate-ticks",
            "2",
            "--calibration-dates",
            ",".join(sorted(frame["date"].unique())),
            "--json-output",
            str(json_output),
            "--report-output",
            str(report_output),
        ]
    ) == 0

    stdout = json.loads(capsys.readouterr().out)
    payload = json.loads(json_output.read_text(encoding="utf-8"))
    assert stdout["schema_version"] == "formal_kernel_scales_intraday_gate_v2"
    assert payload["scales"]["theta_qty"]["source_column"] == (
        "log1p(qty_gate_distance_fraction)"
    )
    assert "Randomness or synthetic samples used: **no**" in report_output.read_text(
        encoding="utf-8"
    )


def test_label_bearing_candidates_are_rejected():
    frame = gated_candidates()
    frame["forward_return"] = 0.01

    with pytest.raises(ValueError, match="forbidden label"):
        calibration.calibrate_gated_kernel_scales(
            [frame],
            quantity_gate_fraction=0.50,
            limit_price_gate_ticks=2,
            calibration_dates=tuple(sorted(frame["date"].unique())),
        )


def test_compact_gate_bucket_derives_exact_quantity_log_distance(tmp_path):
    canonical = gated_candidates()
    compact = canonical.drop(columns=["qty_log_distance_best"])
    dates = tuple(sorted(canonical["date"].unique()))

    expected = calibration.calibrate_gated_kernel_scales(
        [canonical],
        quantity_gate_fraction=0.50,
        limit_price_gate_ticks=2,
        calibration_dates=dates,
    )
    actual = calibration.calibrate_gated_kernel_scales(
        [compact],
        quantity_gate_fraction=0.50,
        limit_price_gate_ticks=2,
        calibration_dates=dates,
    )

    assert actual == expected
    candidate_root = tmp_path / "compact"
    candidate_root.mkdir()
    compact.to_parquet(candidate_root / "bucket=000.parquet", index=False)
    from_root = calibration.calibrate_gated_kernel_scales_from_root(
        candidate_root,
        quantity_gate_fraction=0.50,
        limit_price_gate_ticks=2,
        calibration_dates=dates,
    )
    assert from_root == expected


def test_inconsistent_explicit_quantity_log_distance_fails_closed():
    frame = gated_candidates()
    frame.loc[frame.index[0], "qty_log_distance_best"] += 0.01

    with pytest.raises(ValueError, match="quantity log distance disagrees"):
        calibration.calibrate_gated_kernel_scales(
            [frame],
            quantity_gate_fraction=0.50,
            limit_price_gate_ticks=2,
            calibration_dates=tuple(sorted(frame["date"].unique())),
        )
