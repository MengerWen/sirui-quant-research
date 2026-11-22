from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest
import yaml

from test_formal_candidate_gate_calibration import candidate_fixture


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "calibrate_kernel_scales.py"
CONFIG_PATH = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_kernel_calibration_open5m_2024_2026q2_v1.yaml"
)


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


def test_full_period_config_freezes_calibration_contract():
    config = calibration.load_full_period_calibration_config(CONFIG_PATH)

    assert config.schema_version == (
        "formal_kernel_calibration_open5m_2024_2026q2_v1"
    )
    assert config.period == ("2024-01-02", "2026-06-30")
    assert config.expected_trading_days == 601
    assert config.expected_year_counts == {"2024": 242, "2025": 243, "2026": 116}
    assert config.evidence_window == ("09:30:00", "09:35:00")
    assert config.sequence == "seq_both"
    assert config.sequence_pooling == "shared"
    assert config.pair_candidate_window_nanoseconds == 3_110_000_000
    assert config.pair_candidate_window_events is None
    assert config.wall_boundary == "inclusive"
    assert config.scale_names == tuple(calibration.REGISTERED_SCALE_DEFAULTS)
    assert config.estimator_levels == ("stock_day", "date", "full_period")
    assert config.empty_positive_policy == "fail"
    assert config.input_labels_and_returns == "forbidden"
    assert config.prior_calibration_results == "forbidden"


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda raw: raw.__setitem__("return_column", "forward_return"), "forbidden"),
        (lambda raw: raw.__setitem__("label_column", "target"), "forbidden"),
        (
            lambda raw: raw.__setitem__("selection_dates", ["2024-01-02"]),
            "selection",
        ),
        (
            lambda raw: raw.__setitem__("stability_dates", ["2026-06-30"]),
            "stability",
        ),
        (
            lambda raw: raw.__setitem__("acceptance_threshold", 0.8),
            "acceptance",
        ),
        (lambda raw: raw.__setitem__("sensitivity", [3.0, 3.11]), "sensitivity"),
        (
            lambda raw: raw["candidate_policy"].__setitem__(
                "pair_candidate_window_seconds", 3.0
            ),
            "3.11",
        ),
        (
            lambda raw: raw["candidate_policy"].__setitem__(
                "pair_candidate_window_events", 10
            ),
            "event",
        ),
        (
            lambda raw: raw["candidate_policy"].__setitem__(
                "sequence_pooling", "separate"
            ),
            "shared",
        ),
        (
            lambda raw: raw["scales"]["theta_wall_seconds"].__setitem__(
                "default", 1.0
            ),
            "default",
        ),
    ],
)
def test_full_period_config_rejects_out_of_scope_contracts(
    tmp_path, mutation, message
):
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    mutation(raw)
    path = tmp_path / "invalid.yaml"
    path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    with pytest.raises(ValueError, match=message):
        calibration.load_full_period_calibration_config(path)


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


def _fixed_policy_candidates() -> pd.DataFrame:
    rows = []
    for day_index, day in enumerate(
        (
            "2026-03-23",
            "2026-03-24",
            "2026-03-25",
            "2026-03-26",
            "2026-03-27",
        )
    ):
        for lane_index, lane in enumerate(("ordinary", "special")):
            identity = day_index * 10 + lane_index + 1
            rows.append(
                {
                    "date": day,
                    "code": "000001",
                    "candidate_policy_schema_version": (
                        "fixed_candidate_policy_v1"
                    ),
                    "candidate_policy_hash": "a" * 64,
                    "quantity_gate_fraction": 0.10,
                    "price_hard_gate_applied": False,
                    "quote_tick_rule_hash": "b" * 64,
                    "cancel_order_id": identity,
                    "cancel_seq": identity * 10,
                    "replacement_order_id": identity + 100,
                    "replacement_submit_seq": identity * 10 + 2,
                    "sequence_mode": "cancel_first",
                    "quantity_distance_fraction": 0.05,
                    "quantity_selected_source": "cancelled",
                    "ordinary_price_distance_ticks": (
                        20.0 if lane == "ordinary" else np.nan
                    ),
                    "bbo_distance_ticks": (
                        3.0 if lane == "ordinary" else np.nan
                    ),
                    "special_marketability_tick_gap": (
                        2.0 if lane == "special" else np.nan
                    ),
                    "candidate_accepted_before_overlap": True,
                    "overlap_accepted": True,
                    "abs_delta_t_seconds": 0.5,
                    "abs_delta_event_count": 2.0,
                }
            )
    return pd.DataFrame(rows)


def test_fixed_policy_calibrates_all_scales_and_keeps_over_ten_tick_prices():
    frame = _fixed_policy_candidates()
    result = calibration.calibrate_fixed_policy_kernel_scales(
        [frame.iloc[:4], frame.iloc[4:]],
        selection_dates=("2026-03-23", "2026-03-24", "2026-03-25"),
        stability_dates=("2026-03-26", "2026-03-27"),
    )

    assert result.schema_version == (
        "formal_kernel_scales_intraday_fixed_policy_v1"
    )
    assert result.quantity_gate_fraction == 0.10
    assert result.ordinary_price_hard_gate is False
    assert result.ordinary_lane_edge_count == 5
    assert result.scales["theta_price_ticks"].positive_median == 20.0
    assert result.stability_status == "passed"
    assert set(result.scales) == set(calibration.REGISTERED_SCALE_DEFAULTS)


def test_fixed_policy_streaming_is_exact_order_invariant_and_cleans_scratch(
    tmp_path,
):
    frame = _fixed_policy_candidates()
    normalized = calibration._normalize_fixed_policy_frame(frame)
    expected_selection, _, _, _ = calibration._estimate_fixed_period(
        normalized.loc[
            normalized["date"].isin(("2026-03-23", "2026-03-24", "2026-03-25"))
        ]
    )
    expected_stability, _, _, _ = calibration._estimate_fixed_period(
        normalized.loc[
            normalized["date"].isin(("2026-03-26", "2026-03-27"))
        ]
    )
    expected_all, _, _, _ = calibration._estimate_fixed_period(normalized)
    expected_hash = calibration._fixed_policy_candidate_hash(normalized)

    first = calibration.calibrate_fixed_policy_kernel_scales(
        (frame.iloc[index : index + 1] for index in range(len(frame))),
        selection_dates=("2026-03-23", "2026-03-24", "2026-03-25"),
        stability_dates=("2026-03-26", "2026-03-27"),
        scratch_parent=tmp_path,
    )
    shuffled = frame.sample(frac=1.0, random_state=20260729)
    second = calibration.calibrate_fixed_policy_kernel_scales(
        [shuffled.iloc[:3], shuffled.iloc[3:]],
        selection_dates=("2026-03-23", "2026-03-24", "2026-03-25"),
        stability_dates=("2026-03-26", "2026-03-27"),
        scratch_parent=tmp_path,
    )

    assert first == second
    assert first.candidate_hash == expected_hash
    assert first.selection_scales == expected_selection
    assert first.stability_scales == expected_stability
    assert first.scales == expected_all
    assert list(tmp_path.iterdir()) == []


def test_fixed_policy_empty_positive_scale_fails_closed():
    frame = _fixed_policy_candidates()
    frame["bbo_distance_ticks"] = np.where(
        frame["ordinary_price_distance_ticks"].notna(),
        0.0,
        np.nan,
    )

    with pytest.raises(ValueError, match="theta_bbo_ticks has no positive"):
        calibration.calibrate_fixed_policy_kernel_scales(
            [frame],
            selection_dates=("2026-03-23", "2026-03-24", "2026-03-25"),
            stability_dates=("2026-03-26", "2026-03-27"),
        )


def test_fixed_policy_rejects_legacy_or_price_gated_rows():
    frame = _fixed_policy_candidates()
    frame.loc[0, "price_hard_gate_applied"] = True

    with pytest.raises(ValueError, match="price hard gate"):
        calibration.calibrate_fixed_policy_kernel_scales(
            [frame],
            selection_dates=("2026-03-23", "2026-03-24", "2026-03-25"),
            stability_dates=("2026-03-26", "2026-03-27"),
        )


def test_fixed_policy_accepts_only_machine_precision_quantity_boundary():
    frame = _fixed_policy_candidates()
    frame["quantity_distance_fraction"] = 0.10000000000000009

    result = calibration.calibrate_fixed_policy_kernel_scales(
        [frame],
        selection_dates=("2026-03-23", "2026-03-24", "2026-03-25"),
        stability_dates=("2026-03-26", "2026-03-27"),
    )

    assert result.accepted_edge_count == len(frame)

    frame.loc[0, "quantity_distance_fraction"] = 0.100001
    with pytest.raises(ValueError, match="bypasses the 10% quantity gate"):
        calibration.calibrate_fixed_policy_kernel_scales(
            [frame],
            selection_dates=("2026-03-23", "2026-03-24", "2026-03-25"),
            stability_dates=("2026-03-26", "2026-03-27"),
        )


def _open5m_stock_day(
    date: str,
    code: str,
    wall_values: tuple[float, ...],
) -> pd.DataFrame:
    rows = []
    for index, wall in enumerate(wall_values):
        ordinary = index % 2 == 0
        rows.append(
            {
                "date": date,
                "code": code,
                "cancel_order_id": index + 1,
                "cancel_seq": 100 + index * 2,
                "cancel_ts": pd.Timestamp(f"{date} 09:31:00"),
                "replacement_order_id": 10_000 + index,
                "replacement_submit_seq": 101 + index * 2,
                "replacement_submit_ts": pd.Timestamp(f"{date} 09:31:00.100"),
                "sequence_mode": "cancel_first" if ordinary else "replace_first",
                "price_gate_lane": (
                    "limit_tick" if ordinary else "special_or_marketable"
                ),
                "abs_delta_t_seconds": wall,
                "abs_delta_event_count": float(index + 1),
                "quantity_distance_fraction": 0.01 * (index + 1),
                "ordinary_price_distance_ticks": 2.0 if ordinary else np.nan,
                "bbo_distance_ticks": 3.0 if ordinary else np.nan,
                "special_marketability_tick_gap": 4.0 if not ordinary else np.nan,
            }
        )
    return pd.DataFrame(rows)


def test_hierarchical_medians_do_not_weight_edges_or_stock_counts():
    config = calibration.load_full_period_calibration_config(CONFIG_PATH)
    frames = [
        _open5m_stock_day("2024-01-02", "000001", (100.0,) * 20),
        _open5m_stock_day("2024-01-02", "000002", (2.0, 2.0)),
        *[
            _open5m_stock_day("2024-01-03", f"000{code:03d}", (10.0, 10.0))
            for code in range(1, 11)
        ],
        _open5m_stock_day("2024-01-04", "000001", (20.0, 20.0)),
    ]
    summaries = [
        calibration.summarize_open5m_calibration_stock_day(frame, config=config)
        for frame in frames
    ]

    result = calibration.calibrate_hierarchical_kernel_scales(
        summaries,
        config=config,
        expected_dates=("2024-01-02", "2024-01-03", "2024-01-04"),
    )

    wall = result.scales["theta_wall_seconds"]
    assert wall.full_period_median == pytest.approx(20.0)
    assert wall.theta == pytest.approx(20.0 / math.log(2.0))
    assert wall.defined_stock_day_count == 13
    assert wall.defined_date_count == 3


def test_stock_day_pooling_combines_sequences_and_excludes_zero_from_median():
    config = calibration.load_full_period_calibration_config(CONFIG_PATH)
    frame = _open5m_stock_day("2024-01-02", "000001", (0.0, 4.0, np.nan))

    summary = calibration.summarize_open5m_calibration_stock_day(
        frame.sample(frac=1.0, random_state=7), config=config
    )

    assert summary["theta_wall_seconds__median"] == pytest.approx(4.0)
    assert summary["theta_wall_seconds__positive_count"] == 1
    assert summary["theta_wall_seconds__zero_count"] == 1
    assert summary["theta_wall_seconds__missing_count"] == 1
    assert summary["sequence_cancel_first_count"] == 2
    assert summary["sequence_replace_first_count"] == 1


def test_stock_day_summary_is_atomically_recoverable_parquet(tmp_path):
    config = calibration.load_full_period_calibration_config(CONFIG_PATH)
    summary = calibration.summarize_open5m_calibration_stock_day(
        _open5m_stock_day("2024-01-02", "000001", (1.0, 2.0)),
        config=config,
    )
    target = tmp_path / "date=2024-01-02" / "code=000001.parquet"

    written = calibration.write_stock_day_median_atomic(summary, target)

    assert written == target.resolve()
    assert pd.read_parquet(written).iloc[0].to_dict() == summary
    assert not list(target.parent.glob("*.tmp"))


def test_hierarchical_result_is_stock_day_order_and_input_batch_invariant():
    config = calibration.load_full_period_calibration_config(CONFIG_PATH)
    frames = [
        _open5m_stock_day("2024-01-02", "000001", (1.0, 3.0)),
        _open5m_stock_day("2024-01-02", "000002", (5.0, 7.0)),
        _open5m_stock_day("2024-01-03", "000001", (9.0, 11.0)),
    ]
    first = [
        calibration.summarize_open5m_calibration_stock_day(frame, config=config)
        for frame in frames
    ]
    second = [
        calibration.summarize_open5m_calibration_stock_day(
            frame.sample(frac=1.0, random_state=index), config=config
        )
        for index, frame in enumerate(reversed(frames), start=1)
    ]
    dates = ("2024-01-02", "2024-01-03")

    left = calibration.calibrate_hierarchical_kernel_scales(
        first, config=config, expected_dates=dates
    )
    right = calibration.calibrate_hierarchical_kernel_scales(
        second, config=config, expected_dates=dates
    )

    assert left == right


def test_hierarchical_calibration_fails_when_any_scale_has_no_positive_distance():
    config = calibration.load_full_period_calibration_config(CONFIG_PATH)
    frame = _open5m_stock_day("2024-01-02", "000001", (1.0, 2.0))
    frame["bbo_distance_ticks"] = np.where(
        frame["price_gate_lane"].eq("limit_tick"), 0.0, np.nan
    )
    summary = calibration.summarize_open5m_calibration_stock_day(frame, config=config)

    with pytest.raises(ValueError, match="theta_bbo_ticks has no positive"):
        calibration.calibrate_hierarchical_kernel_scales(
            [summary], config=config, expected_dates=("2024-01-02",)
        )


def test_full_period_bundle_contains_one_shared_scale_set_and_content_hash():
    config = calibration.load_full_period_calibration_config(CONFIG_PATH)
    summary = calibration.summarize_open5m_calibration_stock_day(
        _open5m_stock_day("2024-01-02", "000001", (1.0, 2.0)),
        config=config,
    )
    result = calibration.calibrate_hierarchical_kernel_scales(
        [summary], config=config, expected_dates=("2024-01-02",)
    )

    bundle = result.as_bundle(
        config=config,
        input_manifest_hash="a" * 64,
        run_revision="b" * 40,
    )

    assert set(bundle["scales"]) == set(calibration.REGISTERED_SCALE_DEFAULTS)
    assert "selection" not in json.dumps(bundle).lower()
    assert "stability" not in json.dumps(bundle).lower()
    assert bundle["candidate_policy"]["sequence_pooling"] == "shared"
    assert bundle["bundle_sha256"] == calibration.bundle_content_sha256(bundle)


@pytest.mark.parametrize("path", [CONFIG_PATH, CONFIG_PATH.with_name("formal_kernel_calibration_sse_public_entry_340_v2.yaml")])
def test_native_kernel_fit_matches_both_markets_frozen_bundle(path, monkeypatch):
    from algobench import formal_kernel_fit_native as native
    build = native.kernel_fit_build()
    if build is None:
        pytest.skip("requires the compiled standalone kernel fitter")
    config = calibration.load_full_period_calibration_config(path)
    dates = ["2024-01-02", "2024-01-03", "2024-01-04"]
    rows = []
    for i,day in enumerate(dates):
        for code in range(2+i):
            row = dict(date=pd.Timestamp(day),code=code)
            for j,name in enumerate(config.scale_names):
                value = math.nan if i==1 and j==0 else (code+1.5)*(j+.5)
                row.update({name+"__median":value, name+"__zero_count":7,
                            name+"__positive_count":10+code, name+"__missing_count":1})
            rows.append(row)
    candidate = calibration.calibrate_hierarchical_kernel_scales(reversed(rows),config=config,expected_dates=dates)
    monkeypatch.setattr(native,"kernel_fit_build",lambda:None)
    frozen = calibration.calibrate_hierarchical_kernel_scales(rows,config=config,expected_dates=dates)
    options=dict(config=config,input_manifest_hash="a"*64,run_revision="b"*40)
    assert candidate.as_bundle(**options)==frozen.as_bundle(**options)
    pd.testing.assert_frame_equal(candidate.date_medians_frame(), frozen.date_medians_frame(),check_exact=True)
