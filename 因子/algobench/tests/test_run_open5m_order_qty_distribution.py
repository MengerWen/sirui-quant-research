from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

from algobench.order_qty_distribution import OrderQtyDay


REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER_PATH = REPO_ROOT / "scripts/run_open5m_order_qty_distribution.py"
CONFIG = (
    REPO_ROOT
    / "因子/algobench/configs/open5m_order_qty_distribution_szse_2024_2026q2_v1.yaml"
)


def _load_runner():
    spec = importlib.util.spec_from_file_location("order_qty_distribution_runner", RUNNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _frozen_dates() -> tuple[str, ...]:
    parts = (
        pd.bdate_range("2024-01-01", periods=242),
        pd.bdate_range("2025-01-01", periods=243),
        pd.bdate_range("2026-01-01", periods=116),
    )
    return tuple(day.strftime("%Y-%m-%d") for part in parts for day in part)


def _day_result(day: str = "2024-01-02") -> OrderQtyDay:
    counts = pd.DataFrame(
        {
            "date": [day, day],
            "qty": pd.Series([100, 200], dtype="int64"),
            "side": ["B", "S"],
            "ord_type": ["L", "M"],
            "board": ["main", "main"],
            "order_count": pd.Series([3, 2], dtype="int64"),
        }
    )
    metrics = {
        "total_row_count": 5,
        "valid_qty_count": 5,
        "invalid_qty_count": 0,
        "stock_count": 1,
        "unknown_side_count": 0,
        "unknown_ord_type_count": 0,
        "duplicate_order_key_count": 0,
        "duplicate_extra_row_count": 0,
    }
    quality = pd.DataFrame(
        {"date": day, "metric": list(metrics), "value": list(metrics.values())}
    )
    quality["value"] = quality["value"].astype("int64")
    return OrderQtyDay(day, counts, quality, 1.25, 512)


def test_runner_requires_exact_601_date_calendar() -> None:
    runner = _load_runner()
    dates = _frozen_dates()

    assert runner.validate_study_dates(dates) == dates
    with pytest.raises(ValueError, match="601"):
        runner.validate_study_dates(dates[:-1])
    bad_periods = tuple(sorted((*dates[1:], "2025-12-31")))
    with pytest.raises(ValueError, match="period"):
        runner.validate_study_dates(bad_periods)


def test_runner_loads_point_in_time_szse_ordinary_a_share_universe() -> None:
    runner = _load_runner()
    dates = _frozen_dates()
    loaded_paths: list[Path] = []

    def config_loader(path: Path):
        loaded_paths.append(Path(path))
        return object()

    def dates_loader(_config, *, start_date: str, end_date: str):
        assert (start_date, end_date) == ("2024-01-01", "2026-06-30")
        return dates

    def universe_loader(_config, selected_dates):
        assert tuple(selected_dates) == dates
        return pd.DataFrame(
            [
                {
                    "date": day,
                    "code": code,
                    "exchange": "XSHE",
                    "security_type": "CS",
                }
                for day in dates
                for code in ("000001", "300001")
            ]
        )

    actual_dates, universe = runner.load_study_inventory(
        CONFIG,
        config_loader=config_loader,
        dates_loader=dates_loader,
        universe_loader=universe_loader,
    )

    assert actual_dates == dates
    assert set(universe["code"]) == {"000001", "300001"}
    assert universe.groupby("date").size().eq(2).all()
    assert loaded_paths == [CONFIG.with_name("open5m_count_proxy_factor_matrix_v2.yaml")]

    invalid = universe.copy()
    invalid.loc[0, "code"] = "600000"
    with pytest.raises(ValueError, match="SZSE"):
        runner.validate_point_in_time_universe(invalid, dates)


def test_completed_daily_shard_is_reused_only_when_identity_matches(tmp_path: Path) -> None:
    runner = _load_runner()
    output = tmp_path / "output"
    scratch = tmp_path / "scratch"
    identity = runner.build_day_identity(
        revision="a" * 40,
        config_hash="b" * 64,
        day="2024-01-02",
        codes=["000001"],
    )

    first = runner.commit_day_shard(
        output_root=output,
        scratch_root=scratch,
        identity=identity,
        result=_day_result(),
    )
    second = runner.commit_day_shard(
        output_root=output,
        scratch_root=scratch,
        identity=identity,
        result=_day_result(),
    )

    assert first["resume_used"] is False
    assert second["resume_used"] is True
    assert runner.reusable_day_shard(
        output / "daily/date=2024-01-02", identity
    )
    assert sorted(
        path.name for path in (output / "daily/date=2024-01-02").iterdir()
    ) == ["day_commit.json", "day_identity.json", "qty_counts.parquet", "quality.json"]


def test_mismatched_revision_or_config_hash_refuses_resume(tmp_path: Path) -> None:
    runner = _load_runner()
    output = tmp_path / "output"
    scratch = tmp_path / "scratch"
    original = runner.build_day_identity(
        revision="a" * 40,
        config_hash="b" * 64,
        day="2024-01-02",
        codes=["000001"],
    )
    runner.commit_day_shard(
        output_root=output,
        scratch_root=scratch,
        identity=original,
        result=_day_result(),
    )

    for revision, config_hash in (("c" * 40, "b" * 64), ("a" * 40, "d" * 64)):
        mismatch = runner.build_day_identity(
            revision=revision,
            config_hash=config_hash,
            day="2024-01-02",
            codes=["000001"],
        )
        with pytest.raises(RuntimeError, match="identity"):
            runner.commit_day_shard(
                output_root=output,
                scratch_root=scratch,
                identity=mismatch,
                result=_day_result(),
            )


def test_progress_is_updated_after_every_committed_day(tmp_path: Path) -> None:
    runner = _load_runner()
    dates = ("2024-01-02", "2024-01-03")
    universe = pd.DataFrame(
        {"date": dates, "code": ["000001", "300001"]}
    )
    updates: list[dict[str, object]] = []

    def reducer(day: str, codes):
        assert codes == (["000001"] if day == dates[0] else ["300001"])
        return _day_result(day)

    result = runner.execute_daily_reduction(
        dates=dates,
        universe=universe,
        output_root=tmp_path / "output",
        scratch_root=tmp_path / "scratch",
        progress_path=tmp_path / "output/progress.json",
        revision="a" * 40,
        config_hash="b" * 64,
        reducer=reducer,
        progress_writer=lambda _path, payload: updates.append(dict(payload)),
    )

    assert [update["current_date"] for update in updates] == list(dates)
    assert [update["completed_date_count"] for update in updates] == [1, 2]
    assert updates[-1]["cumulative_valid_order_count"] == 10
    assert updates[-1]["cumulative_sql_seconds"] == pytest.approx(2.5)
    assert result["failed_date_count"] == 0


def test_final_reduce_reconciles_daily_period_and_overall_counts(tmp_path: Path) -> None:
    runner = _load_runner()
    output = tmp_path / "output"
    scratch = tmp_path / "scratch"
    dates = ("2024-01-02", "2025-01-02", "2026-04-01")
    for day in dates:
        identity = runner.build_day_identity(
            revision="a" * 40,
            config_hash="b" * 64,
            day=day,
            codes=["000001"],
        )
        runner.commit_day_shard(
            output_root=output,
            scratch_root=scratch,
            identity=identity,
            result=_day_result(day),
        )

    result = runner.reduce_final_tables(
        output_root=output,
        dates=dates,
        distribution_config={
            "log10_bin_width": 0.05,
            "min_supported_qty": 1,
            "max_supported_qty": 1_000_000_000,
        },
    )

    exact = pd.read_parquet(output / "tables/qty_distribution_exact.parquet")
    overall = exact.loc[exact["scope_type"].eq("all"), "order_count"].sum()
    periods = exact.loc[exact["scope_type"].eq("period"), "order_count"].sum()
    assert overall == periods == 15
    assert result["overall_order_count"] == 15
    assert result["period_order_count"] == 15
    assert result["period_date_counts"] == {"2024": 1, "2025": 1, "2026H1": 1}
    assert (output / "quality/daily_quality.parquet").is_file()
    assert (output / "tables/qty_summary.parquet").is_file()


def test_runner_never_writes_raw_order_rows(tmp_path: Path) -> None:
    runner = _load_runner()
    identity = runner.build_day_identity(
        revision="a" * 40,
        config_hash="b" * 64,
        day="2024-01-02",
        codes=["000001"],
    )
    runner.commit_day_shard(
        output_root=tmp_path / "output",
        scratch_root=tmp_path / "scratch",
        identity=identity,
        result=_day_result(),
    )

    files = [path.name.casefold() for path in tmp_path.rglob("*") if path.is_file()]
    assert not any("raw" in name or "order_rows" in name for name in files)
    stored = pd.read_parquet(
        tmp_path / "output/daily/date=2024-01-02/qty_counts.parquet"
    )
    assert tuple(stored.columns) == (
        "date", "qty", "side", "ord_type", "board", "order_count"
    )
