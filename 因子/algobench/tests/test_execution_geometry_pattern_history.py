from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from algobench.execution_geometry_pattern import (
    build_exact_quantity_frequencies,
    build_joint_relation_execution,
    build_order_type_price_reach_table,
)
from algobench.execution_geometry_pattern_history import (
    commit_day_shard,
    day_identity,
    reduce_daily_shards,
    reusable_day_shard,
    validate_history_dates,
)


def _geometry(day: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": [day, day],
            "submit_ts": pd.to_datetime([f"{day} 09:30:00", f"{day} 09:31:00"]),
            "side": ["B", "S"], "ord_type": ["L", "M"],
            "price_reach": ["best_only", "second_or_deeper"],
            "submit_qty": [100, 201], "opponent_best_qty_pre": [100, 200],
            "geometry_status": ["exact_best_depletion", "blocked_by_best"],
            "trade_message_count": [1, 1],
        }
    )


def _build(root: Path, day: str) -> None:
    geometry = _geometry(day)
    build_joint_relation_execution(geometry).to_parquet(root / "joint_counts.parquet", index=False)
    build_exact_quantity_frequencies(geometry).to_parquet(root / "qty_frequency_exact.parquet", index=False)
    pd.DataFrame(
        {"offset_ms": [0], "is_future_descriptive": [False],
         "eligible_orders": [2], "observable_orders": [2],
         "exact_qty_match_orders": [1], "q_lt_d_orders": [0],
         "q_eq_d_orders": [1], "q_gt_d_orders": [1]}
    ).to_parquet(root / "lagged_match_counts.parquet", index=False)
    build_order_type_price_reach_table(geometry).to_parquet(
        root / "order_type_price_reach.parquet", index=False
    )


def test_history_requires_exact_601_day_calendar() -> None:
    with pytest.raises(ValueError, match="601"):
        validate_history_dates(["2024-01-02"])


def test_daily_shard_is_atomic_and_hash_addressed(tmp_path: Path) -> None:
    identity = day_identity(
        revision="a" * 40, config_sha256="b" * 64,
        date="2024-01-02", universe_codes=["000001"],
    )
    shard = commit_day_shard(
        output_root=tmp_path, identity=identity,
        build=lambda root: _build(root, "2024-01-02"),
    )
    assert shard.is_dir() and (shard / "SHA256SUMS").is_file()
    assert reusable_day_shard(shard, expected_identity=identity)
    changed = dict(identity, revision="c" * 40)
    assert not reusable_day_shard(shard, expected_identity=changed)


def test_resume_requires_same_revision_config_dates_and_universe(tmp_path: Path) -> None:
    identity = day_identity(
        revision="a" * 40, config_sha256="b" * 64,
        date="2024-01-02", universe_codes=["000001"],
    )
    commit_day_shard(output_root=tmp_path, identity=identity, build=lambda root: _build(root, "2024-01-02"))
    with pytest.raises(ValueError, match="does not match"):
        commit_day_shard(
            output_root=tmp_path,
            identity=dict(identity, universe_sha256="d" * 64),
            build=lambda root: _build(root, "2024-01-02"),
        )


def test_history_reduction_conserves_daily_joint_and_qty_counts(tmp_path: Path) -> None:
    dates = ["2024-01-02", "2025-01-02"]
    for day in dates:
        identity = day_identity(
            revision="a" * 40, config_sha256="b" * 64,
            date=day, universe_codes=["000001"],
        )
        commit_day_shard(output_root=tmp_path, identity=identity, build=lambda root, d=day: _build(root, d))
    outputs = reduce_daily_shards(output_root=tmp_path, dates=dates)
    all_joint = outputs["joint_relation_execution"].query("scope_type == 'all'")
    assert all_joint["order_count"].sum() == 4
    all_qty = outputs["qty_frequency_exact"].query(
        "scope_type == 'all' and event_subset == 'all_joint_orders_submit_qty'"
    )
    assert all_qty["order_count"].sum() == 4
