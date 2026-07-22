from __future__ import annotations

from dataclasses import replace

import pytest

from algobench.formal_naming import (
    FORMAL_CLOCKS,
    FORMAL_NAME_DIMENSIONS,
    FormalColumnSpec,
    make_formal_column_name,
    parse_formal_column_name,
    render_formal_column_for_window,
)


def test_activity_clock_is_registered_without_replacing_existing_clock_values():
    assert FORMAL_CLOCKS == (
        "clock_na",
        "clock_wall",
        "clock_event",
        "clock_hybrid",
        "clock_activity",
    )


def _plan_example() -> FormalColumnSpec:
    return FormalColumnSpec(
        logic="soft_repost",
        market="mkt_szse",
        window="win_0930_1030",
        clock="clock_hybrid",
        scale="scale_mid",
        sequence="seq_both",
        matching="match_global1to1",
        calibration="calib_histmed_stock",
        decomposition="decomp_raw",
        params="params_p1_wt1_wq1_wp1",
        score_version="score_v1",
        aggregation="count",
    )


def test_formal_name_has_exact_plan_order_and_twelve_dimensions():
    name = make_formal_column_name(_plan_example())

    assert FORMAL_NAME_DIMENSIONS == (
        "logic",
        "market",
        "window",
        "clock",
        "scale",
        "sequence",
        "matching",
        "calibration",
        "decomposition",
        "params",
        "score_version",
        "aggregation",
    )
    assert name == (
        "soft_repost__mkt_szse__win_0930_1030__clock_hybrid__scale_mid__"
        "seq_both__match_global1to1__calib_histmed_stock__decomp_raw__"
        "params_p1_wt1_wq1_wp1__score_v1__count"
    )
    assert len(name.split("__")) == 12


def test_not_applicable_dimensions_are_explicit_and_never_omitted():
    spec = FormalColumnSpec(
        logic="cancel_presence",
        market="mkt_szse",
        window="win_0930_1030",
        clock="clock_na",
        scale="scale_na",
        sequence="seq_na",
        matching="match_na",
        calibration="calib_na",
        decomposition="decomp_raw",
        params="params_set01",
        score_version="score_v1",
        aggregation="amount",
    )

    name = make_formal_column_name(spec)
    assert len(name.split("__")) == 12
    assert "__clock_na__scale_na__seq_na__match_na__calib_na__decomp_raw__" in name


@pytest.mark.parametrize("aggregation", ["count", "qty", "amount"])
def test_generator_accepts_only_formal_aggregation_dimensions(aggregation: str):
    name = make_formal_column_name(replace(_plan_example(), aggregation=aggregation))

    assert name.endswith(f"__{aggregation}")


@pytest.mark.parametrize("aggregation", ["coverage_amount", "activity_qty", "share", "Count"])
def test_generator_rejects_nonformal_aggregation_dimensions(aggregation: str):
    with pytest.raises(ValueError, match="aggregation must be one of count, qty, amount"):
        make_formal_column_name(replace(_plan_example(), aggregation=aggregation))


def test_generator_rejects_legacy_score_versions_bad_prefixes_and_empty_tokens():
    with pytest.raises(ValueError, match="score_v1"):
        make_formal_column_name(replace(_plan_example(), score_version="score_v0_binary"))
    with pytest.raises(ValueError, match="clock_"):
        make_formal_column_name(replace(_plan_example(), clock="na"))
    with pytest.raises(ValueError, match="matching"):
        make_formal_column_name(replace(_plan_example(), matching=""))
    with pytest.raises(ValueError, match="separator"):
        make_formal_column_name(replace(_plan_example(), params="params_bad__hidden"))


def test_parser_round_trips_and_window_renderer_changes_only_one_dimension():
    original_spec = _plan_example()
    original = make_formal_column_name(original_spec)

    assert parse_formal_column_name(original) == original_spec
    rendered = render_formal_column_for_window(original, "win_0930_0933")
    rendered_spec = parse_formal_column_name(rendered)

    assert rendered_spec == replace(original_spec, window="win_0930_0933")
    for dimension in FORMAL_NAME_DIMENSIONS:
        if dimension != "window":
            assert getattr(rendered_spec, dimension) == getattr(original_spec, dimension)


def test_parser_rejects_unvalidated_arbitrary_strings():
    with pytest.raises(ValueError, match="exactly 12"):
        parse_formal_column_name("soft_repost__win_0930_1030")
    with pytest.raises(ValueError, match="window"):
        render_formal_column_for_window(make_formal_column_name(_plan_example()), "bad/window")
