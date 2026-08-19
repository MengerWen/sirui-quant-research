from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.ml.posthoc_final import (
    REQUIRED_ALL14_FAMILIES, annualized_return_statistics,
    build_all14_posthoc_spec, evaluate_all14_predictions,
    validate_posthoc_result,
)


def _selection() -> dict:
    exact = {}
    for index, family in enumerate(REQUIRED_ALL14_FAMILIES):
        exact[family] = {
            "base_config": {"id": f"B{index}"},
            "base_id": f"B{index}",
            "candidate_id": f"{family}__candidate{index}",
            "candidate_order": index,
            "checkpoint": None,
            "half_life_H": 40,
            "hyperparameters": {},
        }
    return {
        "exact_family_selections": exact,
        "selection_logical_sha256": "2" * 64,
        "primary_family": "regression_tree",
    }


def test_posthoc_spec_includes_all14_without_modifying_original_freeze() -> None:
    freeze = {
        "freeze_sha256": "af019500dde9663e639d62a8a3e22a6cb3b59d5cde1aae4acafa29da847ba31b",
        "single_factor_order": ["f"], "single_factor_signs": {"f": 1},
    }
    spec = build_all14_posthoc_spec(_selection(), freeze)
    assert tuple(spec["families"]) == REQUIRED_ALL14_FAMILIES
    assert len(spec["final_pipelines"]) == 14
    assert spec["formal_design_freeze_modified"] is False
    assert spec["labels_previously_opened"] is True
    assert spec["original_freeze_sha256"] == freeze["freeze_sha256"]


def test_annualized_return_statistics_is_return_sharpe_not_icir() -> None:
    daily = np.asarray([0.01, -0.005, 0.02, 0.0])
    result = annualized_return_statistics(daily)
    assert result["annualized_mean_return"] == pytest.approx(daily.mean() * 252)
    assert result["annualized_volatility"] == pytest.approx(daily.std(ddof=1) * np.sqrt(252))
    assert result["annualized_sharpe"] == pytest.approx(
        daily.mean() / daily.std(ddof=1) * np.sqrt(252)
    )


def test_posthoc_validator_requires_14_by_55_complete_daily_rows() -> None:
    rows = [
        {
            "date": f"d{day:02d}", "family": family,
            "daily_rankic": 0.01, "n_evaluation": 2000,
            "long_top20_return": 0.001,
            "short_bottom20_return": 0.002,
            "long_short_top10_bottom10_return": 0.003,
        }
        for family in REQUIRED_ALL14_FAMILIES for day in range(55)
    ]
    daily = pd.DataFrame(rows)
    result = {
        "status": "complete", "families": list(REQUIRED_ALL14_FAMILIES),
        "models": {family: {} for family in REQUIRED_ALL14_FAMILIES},
        "formal_design_freeze_modified": False,
        "formal_final_evaluation_count_unchanged": 1,
    }
    spec = {
        "original_freeze_sha256": "af019500dde9663e639d62a8a3e22a6cb3b59d5cde1aae4acafa29da847ba31b",
    }
    validation = validate_posthoc_result(spec, result, daily)
    assert validation["validator_passed"] is True


def test_all14_evaluation_builds_requested_return_portfolios(
    tmp_path, monkeypatch,
) -> None:
    import algobench.ml.posthoc_final as module

    monkeypatch.setattr(module, "minimum_cross_section_count", lambda _: 2)
    monkeypatch.setattr(
        module, "daily_rankic",
        lambda score, raw_return: float(np.corrcoef(score, raw_return)[0, 1]),
    )
    label_root = tmp_path / "labels"
    label_root.mkdir()
    dates = [f"2026-04-{day + 1:02d}" for day in range(55)]
    codes = [f"c{index:02d}" for index in range(20)]
    score = np.arange(20, dtype=np.float64)
    base_return = np.linspace(-0.01, 0.02, 20)
    for index, value in enumerate(dates):
        scale = 1.0 + 0.01 * index
        pd.DataFrame({
            "date": value, "code": codes, "raw_return": base_return * scale,
        }).to_parquet(label_root / f"date={value}.parquet", index=False)
    paths = {}
    family_by_pipeline = {}
    for family in REQUIRED_ALL14_FAMILIES:
        pipeline = f"{family}__posthoc"
        family_by_pipeline[pipeline] = family
        frame = pd.concat([
            pd.DataFrame({
                "date": value, "code": codes, "continuous_score": score,
                "prediction_valid": True,
            }) for value in dates
        ], ignore_index=True)
        path = tmp_path / f"{family}.parquet"
        frame.to_parquet(path, index=False)
        paths[family] = path
    spec = {
        "families": list(REQUIRED_ALL14_FAMILIES),
        "family_by_pipeline": family_by_pipeline,
    }
    result, daily = evaluate_all14_predictions(
        spec, paths, final_label_root=label_root,
    )
    assert result["family_count"] == 14
    assert len(daily) == 14 * 55
    first = daily.iloc[0]
    assert first["long_top20_return"] > 0
    assert first["short_bottom20_return"] > 0
    assert first["long_short_top10_bottom10_return"] > 0
