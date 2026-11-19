import pytest
import numpy as np
import pandas as pd
from datetime import time

from probe_intraday_r06_rolling_factors import CPH01, columns, scope
from intraday_r06_rolling_math import (
    CostDistribution, prepare_szse_lifecycle, rolling_window, score_cph, select_prefix,
)
from intraday_r06_rolling_run import validate_checkpoint, write_checkpoint, BASES
from intraday_r06_refresh import analyze_refresh, assert_refresh_equivalent
from intraday_r06_rolling_cost import paired_measurement, summarize_points
from intraday_r06_rolling_run import Timings
from algobench.depth_match_factors import score_depth_match, aggregate_depth_match
from algobench.algorithm_purpose_factors import maker_refresh_contribution
from algobench.formal_contexts import _validate_evidence_timestamps


@pytest.mark.parametrize(("batch", "subset", "cells", "points"), [
    ("A", None, 3136, 448),
    ("B", None, 48, 16),
    ("B", "ordinary", 30, 10),
    ("B", "heavy-sh", 9, 3),
    ("B", "heavy-sz", 9, 3),
])
def test_registered_scope(batch, subset, cells, points):
    registered = scope(batch, subset)
    assert registered["cells_per_basis"] == cells
    assert sum(len(day["cutoffs"]) for day in registered["stock_days"]) == points
    for day in registered["stock_days"]:
        assert day["cutoffs"][0] == "09:35"
        assert sorted(set(day["cutoffs"])) == list(day["cutoffs"])


def test_formal_ids_include_market_specific_storage_prefixes():
    registered = scope("A")["columns"]
    assert registered["XSHG"][0]["formal_column"] == CPH01 + "__side_sell"
    assert registered["XSHE"][0]["formal_column"] == "cancel_sell__" + CPH01
    assert {col["original_column"] for col in registered["XSHE"] if col["group"] == "dm"} == {
        "dm01_exact_sell", "dm04_price_cap_sell", "dm07_fresh_match_sell", "dm11_recent_sell",
    }
    assert {col["group"] for col in registered["XSHG"]} == {"cph", "gainmass"}


def test_wrong_direction_fails_exact_registry_lookup():
    with pytest.raises(ValueError, match="0 exact matches"):
        columns("A", "XSHG", {"features": [
            dict(original_column=CPH01, direction="buy", source="cancel_sell"),
        ]})


def test_prefix_timestamp_and_retransmission_are_cutoff_local():
    cutoff = pd.Timestamp("2024-07-02 09:36")
    before = cutoff - pd.Timedelta(milliseconds=1)
    after = cutoff + pd.Timedelta(milliseconds=1)
    events = pd.DataFrame([
        (3, 2, before, before, 20, "trade"),
        (3, 1, before, before, 10, "order"),
        (3, 1, before, after, 10, "order"),
        (3, 3, before, after, 30, "cancel"),
        (3, 4, cutoff, cutoff, 40, "trade"),
    ], columns=["channel_no", "seq", "ts", "received_ts", "qty", "evtype"])
    assert select_prefix(events, cutoff, "E").seq.tolist() == [1, 2, 3]
    result = select_prefix(events, cutoff, "R")
    assert result.seq.tolist() == [1, 2]
    perturbed = events.sample(frac=1, random_state=7)
    perturbed.loc[perturbed.seq.eq(4), "qty"] = 999
    pd.testing.assert_frame_equal(result, select_prefix(perturbed, cutoff, "R"))
    assert select_prefix(perturbed, cutoff + pd.Timedelta(minutes=1), "R").seq.tolist() == [1, 2, 3, 4]
    perturbed.loc[perturbed.seq.eq(1) & perturbed.received_ts.eq(after), "qty"] = 9
    pd.testing.assert_frame_equal(result, select_prefix(perturbed, cutoff, "R"))
    with pytest.raises(ValueError, match="conflicting payload"):
        select_prefix(perturbed, cutoff + pd.Timedelta(minutes=1), "R")


def test_cph_rolling_start_and_side_specific_order_denominator():
    cutoff = pd.Timestamp("2024-07-02 09:36")
    start = cutoff - pd.Timedelta(minutes=5)
    rows = []
    entries = [(1, "S", -1000, 10), (2, "S", 0, 1000), (3, "S", 0, 2000),
               (4, "S", 0, None), (5, "B", 0, 1000), (6, "B", 0, 2000)]
    for order_id, side, ms, cancel_ms in entries:
        common = dict(code="000001", channel_no=2014, order_id=order_id, side=side,
                      qty=100, bid_id=0, ask_id=0)
        rows.append(dict(common, etype="order", price_tick=10000, ord_type="L",
                         ts=start + pd.Timedelta(milliseconds=ms)))
        if cancel_ms is not None:
            rows.append(dict(common, etype="cancel", price_tick=0, ord_type="",
                             ts=start + pd.Timedelta(milliseconds=cancel_ms)))
    events = pd.DataFrame(rows).sort_values("ts", kind="stable").reset_index(drop=True)
    events["seq"] = np.arange(1, len(events) + 1)
    lifecycle, canonical = prepare_szse_lifecycle(events, cutoff)
    defs = [c for c in scope("A")["columns"]["XSHE"] if c["group"] == "cph"]
    values, diagnostics = score_cph(lifecycle, canonical, lifecycle, canonical, cutoff, defs, rolling_window(cutoff))
    assert diagnostics["sell"]["eligible_orders"] == 3
    assert diagnostics["sell"]["cancel_events"] == 2
    assert values[defs[0]["formal_column"]][0] == pytest.approx(1)
    assert values[defs[1]["formal_column"]][0] == pytest.approx(2/9)
    assert values[defs[2]["formal_column"]][0] == pytest.approx(1)


def test_dm_recency_and_persistence_use_the_rolling_clock():
    start, cutoff = time(9, 59), time(10, 4)
    frame = pd.DataFrame([
        dict(submit_ns=stamp.value, side=-1, Q=200, D1=200, D2=300, p1=101, p2=102,
             channel_no=1, A=1, R2=0, B1=1, E=1, excess_cancel=0,
             lag_observable=True, lag_D1=100, lag_p1=101, state_reason="observed")
        for stamp in pd.date_range("2024-07-02 09:59", periods=5, freq="min")
    ])
    options = dict(window_start=start, cutoff=cutoff)
    scores, _ = score_depth_match(frame, **options)
    assert scores[:, 10].tolist() == [1/32, 1/16, 1/8, 1/4, 1/2]
    values, diag = aggregate_depth_match(frame, **options)
    assert values["dm12_persistent_sell"] == pytest.approx(1)
    assert values["dm11_recent_sell"] == pytest.approx(sum(scores[:, 10])/5)
    assert diag["N"] == 5


def test_gainmass_endpoint_and_strict_winning_price_are_causal():
    yesterday = "2024-07-01"
    stamps = pd.date_range(yesterday+" 09:31", periods=120, freq="min").append(
        pd.date_range(yesterday+" 13:01", periods=120, freq="min"))
    prior = pd.DataFrame(dict(rq_code="000001.XSHE", timestamp=stamps, volume=100., total_turnover=1000.))
    prior.loc[:119, "total_turnover"] = 800.
    distribution = CostDistribution(prior, yesterday, .5)
    cutoff = pd.Timestamp("2024-07-02 09:36")
    current = pd.DataFrame(dict(timestamp=[cutoff, cutoff+pd.Timedelta(minutes=1)], close=[5., 9.], volume=100.))
    assert distribution.score(current, cutoff)[0] == pytest.approx((.125, .5))
    current.loc[1, "close"] = 1e6
    assert distribution.score(current, cutoff)[0] == pytest.approx((.125, .5))
    current.loc[0, "volume"] = 0
    assert np.isnan(distribution.score(current, cutoff)[0]).all()


def test_checkpoint_binds_identity_and_checks_output_and_sidecars(tmp_path):
    stock = dict(date="2024-07-02", market="XSHE", code="000001", cutoffs=["09:35"])
    definitions = [{"formal_column": "cph"}]
    rows = [dict(date=stock["date"], market=stock["market"], code=stock["code"],
                 cutoff="09:35", formal_column="cph", basis=basis, value=None) for basis in BASES]
    identity = {"input": "frozen"}
    frame, report = write_checkpoint(tmp_path, identity, stock, definitions, rows, [], [])
    assert len(frame) == 3
    assert validate_checkpoint(tmp_path, identity, stock, definitions)[1] == report
    with pytest.raises(ValueError, match="identity differs"):
        validate_checkpoint(tmp_path, {"input": "other"}, stock, definitions)
    (tmp_path / "timing.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="sidecar differs"):
        validate_checkpoint(tmp_path, identity, stock, definitions)


def test_maker_refresh_retains_order_axis_and_new_cutoff_is_exclusive():
    f13 = np.array([.6, .1, .6])
    f40 = np.array([0., .8, .1])
    passive = np.array([0., .5, 1.])
    result = maker_refresh_contribution(np.maximum(f13, f40), passive)
    np.testing.assert_array_equal(result, [0., .4, .6])
    assert result.sum() / 3 == pytest.approx(1/3)
    cutoff = pd.Timestamp("2024-07-02 09:36")
    window = rolling_window(cutoff)
    f = pd.DataFrame({"ts": [cutoff - pd.Timedelta(milliseconds=1)]})
    _validate_evidence_timestamps(f, "ts", "fixture", window_spec=window)
    f.loc[0, "ts"] = cutoff
    with pytest.raises(ValueError, match="strictly before 09:36:00"):
        _validate_evidence_timestamps(f, "ts", "fixture", window_spec=window)


def test_refresh_reference_rejects_changed_match_even_if_value_is_equal():
    result = dict(denominator=2., observable=[1, 2, 1], order_axis={"hash": "order"},
                  masks={"hash": "mask"}, f13_edges=[1, 2], f40_edges=[1, 3], values=[.1, .2, .1])
    assert_refresh_equivalent(result, result)
    with pytest.raises(ValueError, match="f40_edges"):
        assert_refresh_equivalent(result, {**result, "f40_edges": [2, 3]})


def test_heavy_refresh_preserves_all_registered_positions_when_admission_is_missing():
    s = scope("B", "heavy-sz")
    stock, = s["stock_days"]
    rows, audit = analyze_refresh(stock, s["columns"]["XSHE"], None, None, {}, Timings())
    assert len(rows) == 27
    assert {row["status"] for row in rows} == {"blocked"}
    assert {row["reason"] for row in rows if row["basis"] == "P"} == {
        "historical_parameter_bundle_unverified",
    }
    assert audit["first_failures"]["E"] == "heavy_candidate_and_matching_workset_unverified"


def test_cost_comparison_warms_once_and_records_three_paired_rounds():
    calls = []
    result = paired_measurement({"S": lambda: calls.append("S"), "S+CPH": lambda: calls.append("S+CPH")})
    assert calls == ["S", "S+CPH", "S", "S+CPH", "S+CPH", "S", "S", "S+CPH"]
    assert all(len(rounds) == 3 and all(r["wall_ns"] >= 0 for r in rounds) for rounds in result.values())
    totals = summarize_points([{"timing": result}, {"timing": result}])
    assert totals["S"]["round_wall_ns"] == [2*row["wall_ns"] for row in result["S"]]
