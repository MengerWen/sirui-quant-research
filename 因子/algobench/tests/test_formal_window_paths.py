from __future__ import annotations

from pathlib import Path

import pytest

from algobench.paths import (
    formal_calibration_pair_sufficient_root,
    formal_derived_day_bucket_root,
    formal_l2_availability_path,
    formal_lifecycle_path,
    formal_pair_candidate_path,
    formal_pair_candidate_staging_root,
    formal_panel_root,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
    formal_placebo_sufficient_root,
    formal_stage2_root,
    formal_stage2_shard_path,
    hist_baseline_root,
)


def test_default_formal_paths_remain_byte_for_byte_compatible(tmp_path: Path) -> None:
    assert formal_panel_root(tmp_path) == tmp_path / "panel_win0930_1030"
    assert formal_panel_shard_path(tmp_path, "2024-01-02") == (
        tmp_path / "panel_win0930_1030" / "shards" / "date=2024-01-02.parquet"
    )
    assert formal_panel_telemetry_path(tmp_path, "2024-01-02") == (
        tmp_path / "panel_win0930_1030" / "shards" / "date=2024-01-02.telemetry.json"
    )
    assert formal_lifecycle_path(tmp_path, "000001", "2024-01-02") == (
        tmp_path / "lifecycle" / "win_0930_1030" / "code=000001" / "date=2024-01-02" / "lifecycle.parquet"
    )
    assert formal_stage2_root(tmp_path, "nonrandom_placebo_v1") == (
        tmp_path / "stage2" / "nonrandom_placebo_v1"
    )
    assert hist_baseline_root(tmp_path) == tmp_path / "hist_baselines" / "hist_baseline_v1"
    assert formal_pair_candidate_staging_root(tmp_path) == tmp_path / ".pair-candidate-staging"


def test_open3m_formal_paths_are_isolated_by_window(tmp_path: Path) -> None:
    token = "win_0930_0933"
    assert formal_panel_root(tmp_path, window_token=token) == tmp_path / "panel_win0930_0933"
    assert token in formal_lifecycle_path(
        tmp_path, "000001", "2024-01-02", window_token=token
    ).parts
    assert token in formal_pair_candidate_path(
        tmp_path, "000001", "2024-01-02", window_token=token
    ).parts
    assert token in formal_placebo_sufficient_root(
        tmp_path, "000001", "2024-01-02", window_token=token
    ).parts
    assert token in formal_calibration_pair_sufficient_root(
        tmp_path, "000001", "2024-01-02", window_token=token
    ).parts
    assert token in formal_derived_day_bucket_root(
        tmp_path, "2024-01-02", window_token=token
    ).parts
    assert token in formal_stage2_root(
        tmp_path, "nonrandom_placebo_v1", window_token=token
    ).parts
    assert token in formal_stage2_shard_path(
        tmp_path, "nonrandom_placebo_v1", "2024-01-02", window_token=token
    ).parts
    assert token in hist_baseline_root(tmp_path, window_token=token).parts
    assert token in formal_pair_candidate_staging_root(
        tmp_path, window_token=token
    ).parts
    assert "panel_win0930_0933" in formal_l2_availability_path(
        tmp_path, "2024-01-02", window_token=token
    ).parts


@pytest.mark.parametrize(
    "token",
    ["../win_0930_0933", "win/0930_0933", "C:\\win_0930_0933", "WIN_0930_0933", "bad"],
)
def test_formal_paths_reject_unsafe_window_tokens(tmp_path: Path, token: str) -> None:
    with pytest.raises(ValueError, match="window_token"):
        formal_panel_root(tmp_path, window_token=token)
