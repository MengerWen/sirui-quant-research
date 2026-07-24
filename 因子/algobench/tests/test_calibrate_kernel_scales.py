from __future__ import annotations

from dataclasses import asdict
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sys

import pandas as pd
import pytest
import yaml

from algobench.formal_artifact_commit import ArtifactComponent, begin_artifact_generation
from algobench.formal_calibration_sufficient import (
    CalibrationSelectionState,
    finish_calibration_selection,
    update_calibration_selection,
    write_calibration_sufficient,
)
from algobench.formal_pairing import (
    PAIR_CANDIDATE_CANONICAL_COLUMNS,
    PAIR_CANDIDATE_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PAIR_CANDIDATE_SCHEMA_VERSION_V1,
    read_pair_candidates,
    write_pair_candidates,
)
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_engine import PreregisterCatalog
from algobench.formal_preregister_loader import (
    load_preregister_document,
    select_study_registry,
)
from algobench.formal_day_buckets import (
    DAY_BUCKET_SCHEMA_VERSION,
    merge_day_fragments,
)
from algobench.formal_derived_fragments import write_calibration_fragment
from algobench.paths import formal_derived_day_bucket_window_root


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


def test_half_saturation_formula_is_exact():
    scale = calibration.half_saturation_scale(7.5)

    assert scale == pytest.approx(7.5 / math.log(2.0))
    assert 1.0 - math.exp(-7.5 / scale) == pytest.approx(0.5)


def test_stable_plateau_uses_fixed_grid_and_smallest_point_on_95pct_plateau():
    real = pd.Series([1.0] * 40 + [2.0] * 40 + [3.0] * 20)
    placebo = pd.Series([1.0] * 10 + [2.0] * 20 + [3.0] * 70)

    result = calibration.stable_plateau_half_saturation(
        real,
        placebo,
        separation_kind="cdf",
    )

    assert result.quantiles == tuple(round(value / 100, 2) for value in range(10, 91, 5))
    assert result.plateau_fraction == 0.95
    assert result.x_star == 2.0
    assert result.scale == pytest.approx(2.0 / math.log(2.0))
    assert result.fallback_default_not_calibrated is False


def test_stock_day_robust_center_does_not_weight_active_stocks_by_event_count():
    observations = pd.DataFrame(
        {
            "date": ["2026-03-23"] * 101 + ["2026-03-24"],
            "code": ["000001"] * 100 + ["000002", "000003"],
            "raw_value": [100.0] * 100 + [2.0, 4.0],
        }
    )

    result = calibration.robust_stock_day_half_saturation(
        observations,
        value_column="raw_value",
    )

    assert result.x_star == 4.0
    assert result.n_events == 102
    assert result.n_stock_days == 3
    assert result.n_distinct_dates == 2


def test_missing_positive_structural_observations_use_explicit_default_fallback():
    result = calibration.robust_stock_day_half_saturation(
        pd.DataFrame({"date": [], "code": [], "raw_value": []}),
        value_column="raw_value",
        fallback_default=1.25,
    )

    assert result.scale == 1.25
    assert result.x_star is None
    assert result.source_level == "registered_default"
    assert result.fallback_default_not_calibrated is True


def _golden_candidates() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    dates = ("2026-03-20", "2026-03-24", "2026-03-26")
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
                if code == "000002" and date == "2026-03-24" and row_index == 5:
                    cancel_qty = 0.0
                replacement_qty = float(
                    (100 * code_index + 25 * (row_index + 1))
                    * (0.8 + 0.2 * (row_index % 3))
                )
                spread = float(1 + (row_index % 3))
                price_change = float((row_index % 5) - 2)
                rows.append(
                    {
                        "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION_V1,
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


def _write_candidate_file(
    root: Path,
    frame: pd.DataFrame,
    *,
    code: str,
    date: str,
) -> Path:
    path = root / f"code={code}" / f"date={date}" / "components.parquet"
    return write_pair_candidates(frame.reset_index(drop=True), path)


def _write_candidate_root(root: Path, frame: pd.DataFrame) -> Path:
    for (code, date), part in frame.groupby(["code", "date"], sort=True):
        _write_candidate_file(root, part, code=str(code), date=str(date))
    return root


def _write_v2_candidate_root(root: Path, frame: pd.DataFrame) -> Path:
    for (code, date), part in frame.groupby(["code", "date"], sort=True):
        compact = part.copy()
        compact["schema_version"] = PAIR_CANDIDATE_SCHEMA_VERSION
        compact["sequence_mode"] = "cancel_first"
        compact["replacement_submit_seq"] = (
            compact["cancel_seq"].astype("int64")
            + compact["abs_delta_event_count"].astype("int64")
            + 1
        )
        path = (
            root
            / f"code={code}"
            / f"date={date}"
            / "components.parquet"
        )
        write_pair_candidates(
            compact.loc[:, list(PAIR_CANDIDATE_CANONICAL_COLUMNS)].reset_index(
                drop=True
            ),
            path,
        )
    return root


def _write_windowed_v2_candidate_root(
    root: Path,
    frame: pd.DataFrame,
    window_spec,
) -> Path:
    for (code, date), part in frame.groupby(["code", "date"], sort=True):
        compact = part.copy()
        compact["schema_version"] = PAIR_CANDIDATE_SCHEMA_VERSION
        compact["sequence_mode"] = "cancel_first"
        compact["replacement_submit_seq"] = (
            compact["cancel_seq"].astype("int64")
            + compact["abs_delta_event_count"].astype("int64")
            + 1
        )
        artifact_root = root / f"code={code}" / f"date={date}"
        generation = begin_artifact_generation(artifact_root)
        component_path = generation.component_path("components.parquet")
        write_pair_candidates(
            compact.loc[:, list(PAIR_CANDIDATE_CANONICAL_COLUMNS)].reset_index(
                drop=True
            ),
            component_path,
            artifact_metadata={
                "factor_window_id": window_spec.window_id,
                "factor_window_token": window_spec.output_token,
                "factor_window_spec_hash": window_spec.spec_hash,
                "return_labels_read": False,
            },
        )
        generation.commit(
            artifact_schema_version=PAIR_CANDIDATE_SCHEMA_VERSION,
            components=[
                ArtifactComponent(
                    name="components",
                    relative_path="components.parquet",
                    row_count=len(compact),
                    byte_size=component_path.stat().st_size,
                    logical_fingerprint="test-windowed-pair",
                )
            ],
            metadata={
                "factor_window_id": window_spec.window_id,
                "factor_window_token": window_spec.output_token,
                "factor_window_spec_hash": window_spec.spec_hash,
                "return_labels_read": False,
                "date": str(date),
                "code": str(code),
            },
        )
    return root


def _candidates() -> pd.DataFrame:
    rows = []
    quantities = [100.0, 200.0, 300.0, 400.0]
    for index, (distance, qty) in enumerate(zip([1.0, 2.0, 3.0, 4.0], quantities), start=1):
        cancel_ts = pd.Timestamp(f"2026-03-24 09:3{index}:00")
        rows.append(
            {
                "date": "2026-03-24",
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
            "date": "2026-04-02",
            "cancel_ts": pd.Timestamp("2026-04-02 09:31:00"),
            "replacement_submit_ts": pd.Timestamp("2026-04-02 09:31:01"),
            "cancel_order_id": 999,
            "cancel_seq": 9990,
            "replacement_order_id": 9991,
            "replacement_submit_seq": 9991,
        }
    )
    return pd.DataFrame(rows)


def test_calibration_golden_oracle(tmp_path):
    expected = {
        "training_rows": 41,
        "dropped_nontraining_rows": 21,
        "real_pair_rows": 35,
        "scale_short_seconds": 3.3,
        "scale_mid_seconds": 6.2,
        "scale_long_seconds": 9.75,
        "scale_short_events": 33.0,
        "scale_mid_events": 62.0,
        "scale_long_events": 97.5,
        "theta_qty": 0.3219280948873613,
        "theta_qty_fallback_default_not_calibrated": False,
        "quantity_separation": 0.48880105401844526,
        "quantity_cutoff": 0.22314355131420902,
        "theta_price": 1.0,
        "theta_bbo_ticks": 2.0,
        "seed": 20260716,
        "candidate_hash": (
            "d43c7ca33244f8f718e9cdd3149112c94e2bdf1a7b212d552e90bfdfe13004c3"
        ),
    }
    dataframe_result = calibration.calibrate_from_candidates(
        _golden_candidates(), seed=20260716
    )
    root = _write_candidate_root(tmp_path / "candidates", _golden_candidates())
    streaming_result = calibration.calibrate_from_candidate_root(
        root, seed=20260716
    )

    assert asdict(dataframe_result) == expected
    assert asdict(streaming_result) == expected


def test_v2_multibatch_calibration_matches_v1_except_versioned_hash(
    tmp_path,
    monkeypatch,
):
    candidates = _golden_candidates()
    v1_root = _write_candidate_root(tmp_path / "v1", candidates)
    v2_root = _write_v2_candidate_root(tmp_path / "v2", candidates)
    monkeypatch.setattr(calibration, "PAIR_CANDIDATE_BATCH_SIZE", 2)

    v1 = asdict(calibration.calibrate_from_candidate_root(v1_root, seed=19))
    v2 = asdict(calibration.calibrate_from_candidate_root(v2_root, seed=19))

    v1_hash = v1.pop("candidate_hash")
    v2_hash = v2.pop("candidate_hash")
    assert v2 == v1
    assert len(v1_hash) == 64
    assert v2_hash.startswith("pair_candidate_fingerprint_v2:")
    assert v2_hash != v1_hash

    written = calibration.write_calibration_outputs_from_root(
        v2_root,
        yaml_path=tmp_path / "params.yaml",
        report_path=tmp_path / "report.md",
        plot_path=tmp_path / "plot.png",
        seed=19,
    )
    assert asdict(written) == {
        **v2,
        "candidate_hash": v2_hash,
    }
    assert (tmp_path / "params.yaml").is_file()
    assert (tmp_path / "report.md").is_file()
    assert (tmp_path / "plot.png").is_file()


@pytest.mark.parametrize("other_kind", ["empty", "outside_training", "invalid_qty"])
def test_streaming_mixed_empty_file_results_match_concat(tmp_path, other_kind):
    fixture = _golden_candidates()
    valid = fixture.loc[
        fixture["code"].eq("000001") & fixture["date"].eq("2026-03-24")
    ]
    _write_candidate_file(
        tmp_path, valid, code="000001", date="2026-03-24"
    )
    if other_kind == "empty":
        other = fixture.iloc[0:0]
        other_code, other_date = "000002", "2026-03-26"
    elif other_kind == "outside_training":
        other = fixture.loc[
            fixture["code"].eq("000002") & fixture["date"].eq("2026-03-20")
        ]
        other_code, other_date = "000002", "2026-03-20"
    else:
        other = fixture.loc[
            fixture["code"].eq("000002") & fixture["date"].eq("2026-03-26")
        ].copy()
        other["cancel_event_qty"] = 0.0
        other_code, other_date = "000002", "2026-03-26"
    _write_candidate_file(
        tmp_path, other, code=other_code, date=other_date
    )
    paths = sorted(tmp_path.rglob("components.parquet"))
    concatenated = pd.concat(
        [read_pair_candidates(path) for path in paths], ignore_index=True
    )

    expected = calibration.calibrate_from_candidates(concatenated, seed=17)
    actual = calibration.calibrate_from_candidate_root(tmp_path, seed=17)

    assert asdict(actual) == asdict(expected)


def test_streaming_global_empty_error_priority(tmp_path):
    fixture = _golden_candidates()
    outside = fixture.loc[fixture["date"].eq("2026-03-20")]
    outside_root = _write_candidate_root(tmp_path / "outside", outside)
    with pytest.raises(
        ValueError, match="candidate table has no rows in the fixed training period"
    ):
        calibration.calibrate_from_candidate_root(outside_root)

    invalid = fixture.loc[fixture["date"].eq("2026-03-24")].copy()
    invalid["cancel_event_qty"] = 0.0
    invalid_root = _write_candidate_root(tmp_path / "invalid", invalid)
    with pytest.raises(
        ValueError, match="training candidates have no positive pair quantities"
    ):
        calibration.calibrate_from_candidate_root(invalid_root)


def test_streaming_rejects_invalid_date_and_partition_identity(tmp_path):
    fixture = _golden_candidates()
    valid = fixture.loc[
        fixture["code"].eq("000001") & fixture["date"].eq("2026-03-24")
    ].copy()
    invalid_date = valid.copy()
    invalid_date["date"] = "not-a-date"
    invalid_date_path = _write_candidate_file(
        tmp_path / "invalid-date",
        invalid_date,
        code="000001",
        date="not-a-date",
    )
    with pytest.raises(ValueError, match="candidate table contains invalid dates"):
        calibration.calibrate_from_candidate_root(invalid_date_path.parents[2])

    mismatch_path = _write_candidate_file(
        tmp_path / "mismatch",
        valid,
        code="999999",
        date="2026-03-24",
    )
    with pytest.raises(ValueError, match="identity does not match partition path"):
        calibration.calibrate_from_candidate_root(mismatch_path.parents[2])


def test_streaming_rejects_cross_file_schema_difference(tmp_path):
    fixture = _golden_candidates()
    first = fixture.loc[
        fixture["code"].eq("000001") & fixture["date"].eq("2026-03-24")
    ]
    second = fixture.loc[
        fixture["code"].eq("000002") & fixture["date"].eq("2026-03-24")
    ]
    _write_candidate_file(tmp_path, first, code="000001", date="2026-03-24")
    malformed = (
        tmp_path
        / "code=000002"
        / "date=2026-03-24"
        / "components.parquet"
    )
    malformed.parent.mkdir(parents=True)
    second.drop(columns=["cancel_ts"]).to_parquet(malformed, index=False)

    with pytest.raises(ValueError, match="pair candidate columns mismatch"):
        calibration.calibrate_from_candidate_root(tmp_path)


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


def test_windowed_calibration_rejects_cross_window_root_and_freezes_identity(
    tmp_path,
):
    specs = load_formal_evaluation_specs()
    open1h = specs.factor_windows["open1h_v1"]
    open3m = specs.factor_windows["open3m_v1"]
    root = _write_windowed_v2_candidate_root(
        tmp_path / "pair_candidates" / open1h.output_token,
        _golden_candidates(),
        open1h,
    )

    with pytest.raises(ValueError, match="window token mismatch"):
        calibration.calibrate_from_candidate_root(root, window_spec=open3m)

    yaml_path = tmp_path / "params.yaml"
    calibration.write_calibration_outputs_from_root(
        root,
        yaml_path=yaml_path,
        report_path=tmp_path / "report.md",
        plot_path=tmp_path / "plot.png",
        window_spec=open1h,
    )
    metadata = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))["calibration"]
    assert metadata == {
        **metadata,
        "factor_window_id": open1h.window_id,
        "factor_window_token": open1h.output_token,
        "factor_window_spec_hash": open1h.spec_hash,
        "return_labels_read": False,
    }


def test_windowed_calibration_rejects_manifest_hash_mismatch(tmp_path):
    specs = load_formal_evaluation_specs()
    open1h = specs.factor_windows["open1h_v1"]
    root = _write_windowed_v2_candidate_root(
        tmp_path / "pair_candidates" / open1h.output_token,
        _golden_candidates(),
        open1h,
    )
    manifest_path = next(root.rglob("manifest.json"))
    manifest = __import__("json").loads(manifest_path.read_text(encoding="utf-8"))
    manifest["metadata"]["factor_window_spec_hash"] = "wrong"
    manifest_path.write_text(__import__("json").dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="window identity mismatch"):
        calibration.calibrate_from_candidate_root(root, window_spec=open1h)


def test_window_parameter_directories_are_hashed_readonly_and_cross_rejected(
    tmp_path,
):
    specs = load_formal_evaluation_specs()
    registry = REPO_ROOT / "PLAN" / "factor_preregister_2026q2_logic.yaml"
    parameter_paths = {}
    for window_id in ("open1h_v1", "open3m_v1"):
        window = specs.factor_windows[window_id]
        candidate_root = _write_windowed_v2_candidate_root(
            tmp_path / "inputs" / window.output_token,
            _golden_candidates(),
            window,
        )
        parameter_root = tmp_path / "calibration" / window_id / "parameters"
        result = calibration.write_calibration_outputs_from_root(
            candidate_root,
            yaml_path=parameter_root / "params_frozen.yaml",
            report_path=parameter_root / "PARAMETER_CALIBRATION.md",
            plot_path=parameter_root / "parameter_distributions.png",
            window_spec=window,
        )
        manifest_path = calibration.freeze_window_parameter_directory(
            parameter_root,
            window_spec=window,
            preregister_path=registry,
            result=result,
            revision="test-revision",
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        parameter_path = parameter_root / "params_frozen.yaml"
        assert manifest["status"] == "complete"
        assert manifest["factor_window_id"] == window_id
        assert manifest["return_labels_read"] is False
        assert manifest["files"]["params_frozen.yaml"]["sha256"] == hashlib.sha256(
            parameter_path.read_bytes()
        ).hexdigest()
        assert parameter_path.stat().st_mode & 0o222 == 0
        frozen_document = yaml.safe_load(
            parameter_path.read_text(encoding="utf-8")
        )
        selection = select_study_registry(
            load_preregister_document(registry)
        )
        assert set(frozen_document["parameter_sets"]) == set(
            selection.active_parameter_set_ids
        )
        PreregisterCatalog.from_path(
            registry,
            frozen_parameters_path=parameter_path,
            window_spec=window,
        )
        parameter_paths[window_id] = parameter_path

    with pytest.raises(ValueError, match="window"):
        PreregisterCatalog.from_path(
            registry,
            frozen_parameters_path=parameter_paths["open1h_v1"],
            window_spec=specs.factor_windows["open3m_v1"],
        )
    with pytest.raises(ValueError, match="window"):
        PreregisterCatalog.from_path(
            registry,
            frozen_parameters_path=parameter_paths["open3m_v1"],
            window_spec=specs.factor_windows["open1h_v1"],
        )


def test_calibrator_reads_committed_sufficient_artifact_without_rehashing_rows(tmp_path):
    candidates = _candidates()
    expected = calibration.calibrate_from_candidates(candidates, seed=7)
    state = CalibrationSelectionState.create()
    update_calibration_selection(candidates, state)
    sufficient = finish_calibration_selection(state)
    root = tmp_path / "sufficient"
    write_calibration_sufficient(
        begin_artifact_generation(root),
        sufficient,
        date="2026-03-24",
        code="000001",
        source_pair_schema_version=PAIR_CANDIDATE_SCHEMA_VERSION_V1,
    )

    actual = calibration.calibrate_from_candidate_root(root, seed=7)

    assert actual == expected
    assert actual.candidate_hash == sufficient.candidate_hash


def test_windowed_calibrator_reads_committed_day_bucket_sufficient(tmp_path):
    open3m = load_formal_evaluation_specs().factor_windows["open3m_v1"]
    expected = calibration.calibrate_from_candidates(_candidates(), seed=7)
    state = CalibrationSelectionState.create()
    update_calibration_selection(_candidates(), state)
    sufficient = finish_calibration_selection(state)
    scratch = tmp_path / "scratch"
    output = tmp_path / "output"
    fragment = write_calibration_fragment(
        scratch,
        run_id="windowed-calibration-test",
        date="2026-03-24",
        code="000001",
        result=sufficient,
        artifact_metadata={
            "factor_window_id": open3m.window_id,
            "factor_window_token": open3m.output_token,
            "factor_window_spec_hash": open3m.spec_hash,
            "return_labels_read": False,
        },
    )
    merge_day_fragments(
        [fragment],
        output_root=output,
        scratch_root=scratch,
        date="2026-03-24",
        window_token=open3m.output_token,
        window_id=open3m.window_id,
        window_spec_hash=open3m.spec_hash,
    )
    root = formal_derived_day_bucket_window_root(
        output, window_token=open3m.output_token
    )

    actual = calibration.calibrate_from_candidate_root(
        root,
        seed=7,
        window_spec=open3m,
    )

    assert actual == expected


def test_window_cli_reads_explicit_candidate_source_and_writes_target_only(
    tmp_path,
    monkeypatch,
):
    specs = load_formal_evaluation_specs()
    window = specs.factor_windows["open3m_v1"]
    source = tmp_path / window.output_token
    expected_dates = tuple(
        day.date().isoformat()
        for day in pd.date_range("2026-03-23", "2026-03-27", freq="D")
    )
    for day in expected_dates:
        manifest = source / f"date={day}" / "manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            json.dumps(
                {
                    "artifact_schema_version": DAY_BUCKET_SCHEMA_VERSION,
                    "metadata": {
                        "date": day,
                        "factor_window_id": window.window_id,
                        "factor_window_token": window.output_token,
                        "factor_window_spec_hash": window.spec_hash,
                        "return_labels_read": False,
                    },
                }
            ),
            encoding="utf-8",
        )
    source_inventory_before = {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    }
    target = tmp_path / "target"
    captured = {}
    result = calibration.calibrate_from_candidates(_candidates(), seed=7)

    def fake_write(candidate_root, **kwargs):
        captured["candidate_root"] = Path(candidate_root)
        captured.update(kwargs)
        return result

    monkeypatch.setattr(
        calibration,
        "write_calibration_outputs_from_root",
        fake_write,
    )
    monkeypatch.setattr(
        calibration,
        "freeze_window_parameter_directory",
        lambda parameter_root, **kwargs: captured.setdefault(
            "parameter_root",
            Path(parameter_root),
        ),
    )

    assert calibration.main(
        [
            "--window-id",
            window.window_id,
            "--candidate-root",
            str(source),
            "--output-root",
            str(target),
            "--registry",
            str(REPO_ROOT / "PLAN" / "factor_preregister_2026q2_intraday.yaml"),
        ]
    ) == 0

    assert captured["candidate_root"] == source
    assert captured["yaml_path"] == (
        target
        / "calibration"
        / window.window_id
        / "parameters"
        / "params_frozen.yaml"
    )
    assert captured["parameter_root"] == (
        target / "calibration" / window.window_id / "parameters"
    )
    assert {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    } == source_inventory_before
    assert not (target / "derived_day_buckets").exists()


def test_window_cli_rejects_incomplete_explicit_candidate_date_coverage(
    tmp_path,
    monkeypatch,
):
    specs = load_formal_evaluation_specs()
    window = specs.factor_windows["open3m_v1"]
    source = tmp_path / window.output_token
    for day in ("2026-03-23", "2026-03-24", "2026-03-25", "2026-03-26"):
        manifest = source / f"date={day}" / "manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            json.dumps(
                {
                    "artifact_schema_version": DAY_BUCKET_SCHEMA_VERSION,
                    "metadata": {
                        "date": day,
                        "factor_window_id": window.window_id,
                        "factor_window_token": window.output_token,
                        "factor_window_spec_hash": window.spec_hash,
                        "return_labels_read": False,
                    },
                }
            ),
            encoding="utf-8",
        )
    monkeypatch.setattr(
        calibration,
        "write_calibration_outputs_from_root",
        lambda *_args, **_kwargs: pytest.fail(
            "calibration must not start with incomplete source coverage"
        ),
    )

    assert calibration.main(
        [
            "--window-id",
            window.window_id,
            "--candidate-root",
            str(source),
            "--output-root",
            str(tmp_path / "target"),
            "--registry",
            str(REPO_ROOT / "PLAN" / "factor_preregister_2026q2_intraday.yaml"),
        ]
    ) == 1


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
    assert document["calibration"]["train_start"] == "2026-03-23"
    assert document["calibration"]["train_end"] == "2026-03-27"
    assert document["calibration"]["return_labels_read"] is False
    assert "params_set10" in document["parameter_sets"]
    assert "params_set58_pairing" in document["parameter_sets"]
    assert len(document["parameter_sets"]) == 58
    required_independent_scales = {
        "c_depth_consumption",
        "c_quantity_reduction",
        "c_queue_improvement",
        "c_level_span",
        "theta_incident_strength",
        "theta_chain_length",
        "c_marketability_gain",
        "c_state_response_ratio",
        "c_z",
    }
    assert all(
        required_independent_scales.issubset(values)
        for values in document["parameter_sets"].values()
    )
    assert all(
        {"c_x", "c_group", "c_depth", "c_queue", "c_levels", "theta_other"}.isdisjoint(
            values
        )
        for values in document["parameter_sets"].values()
    )
    assert "pending_calibration" not in yaml_path.read_text(encoding="utf-8")
    report = report_path.read_text(encoding="utf-8")
    assert "2026-03-23 ~ 2026-03-27" in report
    assert "未读取任何收益标签" in report
    assert plot_path.exists() and plot_path.stat().st_size > 0
