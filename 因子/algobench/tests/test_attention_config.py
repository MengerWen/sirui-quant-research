from __future__ import annotations

from pathlib import Path

import pytest

from algobench.config import load_config
from algobench.paths import (
    ALGOBENCH_ROOT,
    attention_eval_path,
    attention_label_manifest_path,
    attention_label_path,
    attention_panel_path,
    attention_panel_period_manifest_path,
    attention_panel_shard_path,
    attention_panel_snapshot_path,
    attention_price_root,
    attention_report_path,
    attention_root,
)


def test_attention_config_freezes_orientation_and_horizons():
    cfg = load_config(ALGOBENCH_ROOT / "configs" / "attention_ic_1d3d.yaml")

    assert cfg.raw["attention"]["orientation"] == "higher_is_more_attention"
    assert cfg.raw["labels"]["horizons_trading_days"] == [1, 2, 3]
    assert cfg.raw["attention"]["use_trade_direction"] is False
    assert cfg.raw["evaluation"]["neutralize"] is False
    assert cfg.raw["evaluation"]["primary_ic"] == "rank_ic"
    assert cfg.raw["evaluation"]["group_count"] == 40
    assert cfg.raw["universe"]["require_forward_label_for_inclusion"] is False


def test_attention_config_freezes_labels_evaluation_and_periods():
    cfg = load_config(ALGOBENCH_ROOT / "configs" / "attention_ic_1d3d.yaml")

    assert cfg.raw["attention"]["weights"] == ["count", "qty", "amount"]
    assert cfg.raw["attention"]["factor_sets"] == ["ee", "fast_cancel_1s", "sruns", "core_union"]
    assert cfg.raw["labels"]["adjusted_price_required"] is True
    assert cfg.raw["labels"]["forward_fill_suspended"] is False
    assert cfg.raw["labels"]["fetch_skip_suspended"] is False
    assert cfg.raw["labels"]["suspension_source"] == "rqdata_is_suspended"
    assert cfg.raw["evaluation"]["group_ties_policy"] == "same_group_average_rank"
    assert cfg.raw["evaluation"]["equal_width_bins"] == 100
    assert cfg.raw["evaluation"]["annualize_icir"] is False
    assert cfg.raw["evaluation"]["newey_west_lags"] == {1: 1, 2: 2, 3: 4}
    assert cfg.raw["evaluation"]["periods"] == {
        "development": ["2024-01-02", "2024-12-31"],
        "validation": ["2025-01-01", "2025-12-31"],
        "holdout": ["2026-01-01", "2026-06-22"],
    }


def test_attention_paths_accept_only_the_m202507_period():
    output_root = Path("virtual-output-root")
    final_panel = attention_panel_path(output_root)

    assert attention_root(output_root) == output_root / "attention"
    assert attention_price_root(output_root) == output_root / "attention" / "prices"
    assert attention_panel_shard_path(output_root, "2024-01-02") == (
        output_root / "attention" / "panel" / "shards" / "date=2024-01-02.parquet"
    )
    assert attention_report_path(output_root) == output_root / "attention" / "ATTENTION_FACTOR_IC_1D3D_REPORT.md"

    period = "m202507"
    snapshot = attention_panel_snapshot_path(output_root, period)
    label = attention_label_path(output_root, period)
    manifest = attention_label_manifest_path(output_root, period)
    evaluation = attention_eval_path(output_root, period, "daily_ic.parquet")
    assert attention_panel_period_manifest_path(output_root, period) == (
        output_root / "attention" / "panel" / "manifests" / "panel_m202507.json"
    )
    assert final_panel not in {snapshot, label, manifest, evaluation}


@pytest.mark.parametrize(
    "path_func",
    [
        attention_panel_snapshot_path,
        attention_panel_period_manifest_path,
        attention_label_path,
        attention_label_manifest_path,
    ],
)
def test_attention_period_paths_fail_loudly(path_func):
    for invalid in ("development", "validation", "holdout", "training"):
        with pytest.raises(ValueError, match="m202507"):
            path_func(Path("virtual-output-root"), invalid)


def test_attention_eval_path_fails_loudly_for_invalid_period():
    for invalid in ("development", "validation", "holdout", "training"):
        with pytest.raises(ValueError, match="m202507"):
            attention_eval_path(Path("virtual-output-root"), invalid, "daily_ic.parquet")
