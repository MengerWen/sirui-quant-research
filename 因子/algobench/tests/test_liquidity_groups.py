from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from algobench.liquidity_groups import (
    CALIBRATION_DATES,
    build_liquidity_groups,
    write_liquidity_group_artifacts,
)


def _fixture() -> tuple[pd.DataFrame, pd.DataFrame]:
    rows: list[dict[str, object]] = []
    universe: list[dict[str, object]] = []
    for number in range(91):
        code = f"{number:06d}"
        for day_index, day in enumerate(CALIBRATION_DATES):
            universe.append(
                {
                    "date": day,
                    "code": code,
                    "is_tradable": True,
                    "is_st": False,
                }
            )
            if number < 90 or day_index < 2:
                rows.append(
                    {
                        "date": day,
                        "code": code,
                        "turnover_rate": float(number),
                    }
                )
    return pd.DataFrame(rows), pd.DataFrame(universe)


def test_five_day_median_three_day_gate_and_equal_boundary_assignment():
    turnover, universe = _fixture()
    # Exactly three finite eligible days remain observable and use their median.
    turnover = turnover.loc[
        ~(
            turnover["code"].eq("000010")
            & turnover["date"].isin(CALIBRATION_DATES[3:])
        )
    ].copy()
    result = build_liquidity_groups(
        turnover,
        universe,
        evaluation_dates=("2026-04-01", "2026-04-02"),
        min_group_size=29,
    )

    membership = result.membership.set_index("code")
    assert membership.at["000010", "n_valid_dates"] == 3
    assert membership.at["000010", "turnover_rate_median"] == 10.0
    assert membership.at["000090", "liquidity_group"] == "unobservable"
    assert membership.at["000090", "unobservable_reason"] == (
        "insufficient_valid_calibration_dates"
    )
    assert set(membership["liquidity_group"]) == {
        "low",
        "mid",
        "high",
        "unobservable",
    }
    assert (membership.loc[membership["turnover_rate_median"].le(result.q1), "liquidity_group"] == "low").all()
    middle = membership["turnover_rate_median"].gt(result.q1) & membership[
        "turnover_rate_median"
    ].le(result.q2)
    assert (membership.loc[middle, "liquidity_group"] == "mid").all()
    assert (membership.loc[membership["turnover_rate_median"].gt(result.q2), "liquidity_group"] == "high").all()
    assert len(result.evaluation_mapping) == 91 * 2
    assert not result.evaluation_mapping.duplicated(["date", "code"]).any()


def test_groups_smaller_than_thirty_fail_closed():
    turnover, universe = _fixture()

    with pytest.raises(ValueError, match="at least 30"):
        build_liquidity_groups(
            turnover.loc[turnover["code"].lt("000060")],
            universe.loc[universe["code"].lt("000060")],
            evaluation_dates=("2026-04-01",),
        )


def test_q2_turnover_cannot_enter_calibration():
    turnover, universe = _fixture()
    turnover.loc[len(turnover)] = {
        "date": "2026-04-01",
        "code": "000001",
        "turnover_rate": 999.0,
    }

    with pytest.raises(ValueError, match="outside the frozen calibration dates"):
        build_liquidity_groups(
            turnover,
            universe,
            evaluation_dates=("2026-04-01",),
            min_group_size=29,
        )


def test_same_inputs_write_bitwise_stable_artifacts(tmp_path: Path):
    turnover, universe = _fixture()
    first = build_liquidity_groups(
        turnover,
        universe,
        evaluation_dates=("2026-04-01", "2026-04-02"),
        min_group_size=29,
    )
    first_paths = write_liquidity_group_artifacts(first, tmp_path / "first")
    second = build_liquidity_groups(
        turnover.sample(frac=1.0, random_state=7),
        universe.sample(frac=1.0, random_state=11),
        evaluation_dates=("2026-04-02", "2026-04-01"),
        min_group_size=29,
    )
    second_paths = write_liquidity_group_artifacts(second, tmp_path / "second")

    assert first.membership_hash == second.membership_hash
    assert first.input_hash == second.input_hash
    assert first_paths.membership.read_bytes() == second_paths.membership.read_bytes()
    assert first_paths.evaluation_mapping.read_bytes() == second_paths.evaluation_mapping.read_bytes()
    assert first_paths.manifest.read_bytes() == second_paths.manifest.read_bytes()
