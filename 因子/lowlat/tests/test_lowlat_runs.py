from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil

import pandas as pd

from lowlat.aggregate import collect_evidence_matrix, summarize_evidence_matrix, write_aggregate_report
from lowlat.batch import CORE_OUTPUTS, discover_sz_candidates, make_batch_manifest
from lowlat.cli import run_batch_evidence
from lowlat.cases import case_event_tables, select_run_cases
from lowlat.events import standardize_events
from lowlat.hazard import response_hazard
from lowlat.lifecycle import build_lifecycle, conservation_report
from lowlat.periodicity import clock_periodicity, timestamp_resolution_diagnostics
from lowlat.plots import plot_case_timeline, plot_response_hazard
from lowlat.report import write_evidence_report
from lowlat.runs import build_runs
from lowlat.runs_metric import run_stats_table, runs_in_process, sweep_runs
from lowlat.validate import (
    cross_method_consistency,
    inject_synthetic_repost_runs,
    stability_report,
    synthetic_recovery_experiment,
)


def _event(seq, ts_ms, etype, *, order_id=0, bid_id=0, ask_id=0, side="", qty=100, price_tick=10000, ord_type="L", channel_no=1):
    return {
        "channel_no": channel_no,
        "seq": seq,
        "ts": pd.Timestamp("2024-01-02 09:30:00") + pd.to_timedelta(int(ts_ms), unit="ms"),
        "etype": etype,
        "code": "000001",
        "side": side,
        "price_tick": price_tick,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": ord_type,
    }


def _event_at(seq, ts, etype, *, order_id=0, bid_id=0, ask_id=0, side="", qty=100, price_tick=10000, ord_type="L", channel_no=1):
    row = _event(seq, 0, etype, order_id=order_id, bid_id=bid_id, ask_id=ask_id, side=side, qty=qty, price_tick=price_tick, ord_type=ord_type, channel_no=channel_no)
    row["ts"] = pd.Timestamp(ts)
    return row


def test_vendor_side_passthrough_is_explicit_and_default_off():
    events = pd.DataFrame(
        [
            {
                **_event(1, 0, "trade", bid_id=1, ask_id=2),
                "vendor_aggressor_side_raw": "b",
                "vendor_cancel_side_raw": "should_not_apply",
            },
            {
                **_event(2, 10, "cancel", order_id=1),
                "vendor_aggressor_side_raw": "should_not_apply",
                "vendor_cancel_side_raw": b"s",
            },
        ]
    )

    legacy = standardize_events(events)
    diagnostic = standardize_events(events, passthrough_vendor_side=True)

    assert "vendor_aggressor_side_raw" not in legacy.columns
    assert "vendor_cancel_side_raw" not in legacy.columns
    assert diagnostic["vendor_aggressor_side_raw"].tolist() == ["B", pd.NA]
    assert diagnostic["vendor_cancel_side_raw"].tolist() == [pd.NA, "S"]


def test_reconstructs_cancel_repost_chain():
    events = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="B", price_tick=10000),
            _event(2, 10, "cancel", order_id=1),
            _event(3, 20, "order", order_id=3, side="B", price_tick=10100),
            _event(4, 30, "cancel", order_id=3),
            _event(5, 40, "order", order_id=5, side="B", price_tick=10200),
        ]
    )
    lifecycle = build_lifecycle(events)
    runs, links = build_runs(events, lifecycle, link_window_ms=100)
    assert len(links) == 2
    assert len(runs) == 1
    run = runs.iloc[0]
    assert run["order_ids"] == [1, 3, 5]
    assert run["cancel_seqs"] == [2, 4]
    assert run["message_count"] == 5
    assert run["price_trend"] == "chasing"
    assert {"d_qty", "d_price_ticks", "same_channel"}.issubset(links.columns)


def test_default_run_link_params_preserve_legacy_matching():
    events = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="B", qty=100, price_tick=10000, channel_no=1),
            _event(2, 10, "cancel", order_id=1, qty=100, channel_no=1),
            _event(3, 20, "order", order_id=3, side="B", qty=101, price_tick=10000, channel_no=1),
            _event(4, 30, "order", order_id=4, side="B", qty=100, price_tick=15000, channel_no=2),
        ]
    )
    lifecycle = build_lifecycle(events)
    runs, links = build_runs(events, lifecycle, link_window_ms=100)
    assert len(links) == 1
    assert runs.iloc[0]["order_ids"] == [1, 4]
    assert links.iloc[0]["d_price_ticks"] == 5000
    assert not bool(links.iloc[0]["same_channel"])
    assert int(links.iloc[0]["window_offset_ms"]) == 0


def test_window_offset_moves_candidate_search_window_without_reordering_events():
    events = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="B", qty=100, price_tick=10000),
            _event(2, 10, "cancel", order_id=1, qty=100),
            _event(3, 20, "order", order_id=3, side="B", qty=100, price_tick=10000),
            _event(4, 70, "order", order_id=4, side="B", qty=100, price_tick=10000),
        ]
    )
    lifecycle = build_lifecycle(events)
    _real_runs, real_links = build_runs(events, lifecycle, link_window_ms=30)
    _offset_runs, offset_links = build_runs(events, lifecycle, link_window_ms=30, window_offset_ms=50)
    assert int(real_links.iloc[0]["target_order_id"]) == 3
    assert int(offset_links.iloc[0]["target_order_id"]) == 4
    assert int(offset_links.iloc[0]["window_offset_ms"]) == 50
    assert offset_links.iloc[0]["from_cancel_ts"] == events.loc[1, "ts"]


def test_window_offset_mapping_can_search_before_cancel_on_same_lifecycle():
    events = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="S", qty=100, price_tick=10000),
            _event(2, 50, "order", order_id=2, side="S", qty=100, price_tick=10000),
            _event(3, 100, "cancel", order_id=1, qty=100),
        ]
    )
    lifecycle = build_lifecycle(events)
    cancel_pos = int(events.loc[2, "event_pos"]) if "event_pos" in events.columns else 2
    _runs, links = build_runs(events, lifecycle, link_window_ms=20, window_offset_ms={cancel_pos: -60})
    assert len(links) == 1
    assert int(links.iloc[0]["target_order_id"]) == 2
    assert int(links.iloc[0]["window_offset_ms"]) == -60
    assert round(float(links.iloc[0]["lag_ms"]), 6) == -50.0


def test_run_link_price_band_and_channel_constraints_filter_candidates():
    events = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="B", qty=100, price_tick=10000, channel_no=1),
            _event(2, 10, "cancel", order_id=1, qty=100, channel_no=1),
            _event(3, 20, "order", order_id=3, side="B", qty=100, price_tick=10100, channel_no=2),
            _event(4, 30, "order", order_id=4, side="B", qty=100, price_tick=10005, channel_no=1),
        ]
    )
    lifecycle = build_lifecycle(events)
    _runs, links = build_runs(
        events,
        lifecycle,
        link_window_ms=100,
        price_band_ticks=10,
        require_same_channel=True,
    )
    assert len(links) == 1
    assert int(links.iloc[0]["target_order_id"]) == 4
    assert int(links.iloc[0]["d_price_ticks"]) == 5
    assert bool(links.iloc[0]["same_channel"])


def test_run_link_abs_qty_tolerance_uses_max_with_relative_tolerance():
    events = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="B", qty=100, price_tick=10000),
            _event(2, 10, "cancel", order_id=1, qty=100),
            _event(3, 20, "order", order_id=3, side="B", qty=190, price_tick=10000),
            _event(4, 200, "order", order_id=4, side="B", qty=101, price_tick=10000),
        ]
    )
    lifecycle = build_lifecycle(events)
    strict_runs, strict_links = build_runs(events, lifecycle, link_window_ms=100, qty_tol=0.1)
    loose_runs, loose_links = build_runs(events, lifecycle, link_window_ms=100, qty_tol=0.1, abs_qty_tol_lots=1)
    guarded_runs, guarded_links = build_runs(events, lifecycle, link_window_ms=100, qty_tol=0.1, abs_qty_tol_lots=1, abs_qty_tol_min_lots=2)
    assert strict_links.empty
    assert strict_runs.empty
    assert guarded_links.empty
    assert guarded_runs.empty
    assert len(loose_links) == 1
    assert loose_runs.iloc[0]["order_ids"] == [1, 3]
    assert int(loose_links.iloc[0]["d_qty"]) == 90


def test_partial_fill_links_on_canceled_remainder():
    events = pd.DataFrame(
        [
            _event(10, 0, "order", order_id=10, side="S", qty=200, price_tick=10000),
            _event(11, 5, "trade", bid_id=99, ask_id=10, qty=50, price_tick=10000),
            _event(12, 10, "cancel", order_id=10, qty=150),
            _event(13, 20, "order", order_id=13, side="S", qty=150, price_tick=9900),
        ]
    )
    lifecycle = build_lifecycle(events)
    report = conservation_report(lifecycle, events)
    runs, links = build_runs(events, lifecycle, link_window_ms=100)
    assert int(report["conservation_failures"].iloc[0]) == 0
    assert len(links) == 1
    assert runs.iloc[0]["order_ids"] == [10, 13]
    assert runs.iloc[0]["passive_executed"]
    assert runs.iloc[0]["price_trend"] == "chasing"


def test_active_execution_terminal_link():
    events = pd.DataFrame(
        [
            _event(20, 0, "order", order_id=20, side="B", qty=100, price_tick=10000),
            _event(21, 10, "cancel", order_id=20, qty=100),
            _event(22, 20, "order", order_id=22, side="B", qty=100, price_tick=0, ord_type="M"),
            _event(23, 21, "trade", bid_id=22, ask_id=88, qty=100, price_tick=10100),
        ]
    )
    lifecycle = build_lifecycle(events)
    runs, links = build_runs(events, lifecycle, link_window_ms=100)
    assert len(links) == 1
    assert links.iloc[0]["target_kind"] == "active_execution"
    assert runs.iloc[0]["terminal_type"] == "active_execution"
    assert runs.iloc[0]["message_count"] == 3


def test_runs_in_process_and_stats():
    runs = pd.DataFrame(
        [
            {
                "code": "000001",
                "start_ts": pd.Timestamp("2024-01-02 09:30:00"),
                "end_ts": pd.Timestamp("2024-01-02 09:35:00"),
                "message_count": 10,
                "active_executed": True,
                "passive_executed": False,
            },
            {
                "code": "000001",
                "start_ts": pd.Timestamp("2024-01-02 09:34:00"),
                "end_ts": pd.Timestamp("2024-01-02 09:36:00"),
                "message_count": 4,
                "active_executed": False,
                "passive_executed": True,
            },
        ]
    )
    rip = runs_in_process(runs, interval_minutes=10, min_msgs=10)
    stats = run_stats_table(runs)
    assert round(float(rip.iloc[0]["runs_in_process"]), 3) == 0.5
    assert round(float(rip.iloc[0]["runs_in_process_all"]), 3) == 0.7
    assert int(stats.loc[stats["length_bucket"] == "10-14", "runs"].iloc[0]) == 1


def test_timestamp_diagnostics_and_hs1_histogram():
    events = pd.DataFrame(
        [
            _event(1, 10, "order", order_id=1, side="B"),
            _event(2, 20, "cancel", order_id=1),
            _event(3, 1010, "order", order_id=3, side="S"),
            _event(4, 1020, "trade", bid_id=1, ask_id=3),
        ]
    )
    subsecond, _delta = timestamp_resolution_diagnostics(events)
    summary = subsecond.attrs["summary"]
    hist = clock_periodicity(events, resolution_ms=10)
    assert int(summary["inferred_resolution_ms"].iloc[0]) == 10
    assert set(hist["group"]) >= {"all", "order", "cancel", "trade"}


def test_case_event_table_and_timeline_plot():
    events = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="B", price_tick=10000),
            _event(2, 10, "cancel", order_id=1),
            _event(3, 20, "order", order_id=3, side="B", price_tick=10100),
            _event(4, 30, "cancel", order_id=3),
            _event(5, 40, "order", order_id=5, side="B", price_tick=10200),
        ]
    )
    lifecycle = build_lifecycle(events)
    runs, _links = build_runs(events, lifecycle, link_window_ms=100)
    cases = select_run_cases(runs, limit=1)
    quotes = pd.DataFrame(
        {
            "event_pos": [0, 1, 2, 3, 4],
            "best_bid_after": [10000, 0, 10100, 0, 10200],
            "best_ask_after": [10300, 10300, 10300, 10300, 10300],
        }
    )
    case_events = case_event_tables(events, cases, quotes=quotes)
    assert list(case_events["seq"]) == [1, 2, 3, 4, 5]
    assert set(case_events["message"]) == {"买限价提交", "撤单"}
    assert case_events["event_idx"].tolist() == [0, 1, 2, 3, 4]
    assert case_events["rel_ms"].tolist() == [0.0, 10.0, 20.0, 30.0, 40.0]
    assert case_events["best_ask"].iloc[0] == 1.03
    out = Path(__file__).with_name("_tmp_case_timeline.png")
    try:
        fig = plot_case_timeline(case_events, path=out)
        assert out.exists()
        fig.clf()
    finally:
        out.unlink(missing_ok=True)


def test_response_hazard_classifies_three_response_types():
    events = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="S", price_tick=10100),
            _event(2, 10, "order", order_id=2, side="B", price_tick=10000),
            _event(3, 20, "order", order_id=3, side="B", price_tick=10050),
            _event(4, 30, "order", order_id=4, side="B", price_tick=10060),
            _event(5, 40, "order", order_id=5, side="B", price_tick=10070),
            _event(6, 50, "cancel", order_id=5),
            _event(7, 60, "order", order_id=7, side="B", price_tick=10080),
            _event(8, 65, "order", order_id=99, side="S", qty=100, price_tick=10080),
            _event(9, 70, "trade", bid_id=7, ask_id=99, qty=100, price_tick=10080),
        ]
    )
    lifecycle = build_lifecycle(events)
    hazard = response_hazard(events, lifecycle, max_lag_ms=100, bin_ms=10)
    by_kind = hazard.groupby("response_kind")["hits"].sum()
    assert by_kind["same_side_order"] >= 1
    assert by_kind["same_side_cancel"] >= 1
    assert by_kind["trade_against_improved_quote"] >= 1
    first_bins = hazard.sort_values("lag_ms").groupby("response_kind").first()
    assert (first_bins["at_risk"] == first_bins["events"]).all()
    out = Path(__file__).with_name("_tmp_response_hazard.png")
    try:
        fig = plot_response_hazard(hazard, path=out)
        assert out.exists()
        fig.clf()
    finally:
        out.unlink(missing_ok=True)


def test_cross_method_consistency_summarizes_cluster_concentration():
    runs = pd.DataFrame(
        [
            {"run_id": 1, "message_count": 10, "order_ids": [1, 2, 3]},
            {"run_id": 2, "message_count": 4, "order_ids": [4, 5]},
        ]
    )
    clustered = pd.DataFrame(
        [
            {"order_id": 1, "cluster_id": 0},
            {"order_id": 2, "cluster_id": 0},
            {"order_id": 3, "cluster_id": 1},
            {"order_id": 4, "cluster_id": 2},
            {"order_id": 5, "cluster_id": 2},
        ]
    )
    detail, summary = cross_method_consistency(runs, clustered)
    assert detail.loc[detail["run_id"] == 1, "dominant_share"].iloc[0] == 2 / 3
    assert detail.loc[detail["run_id"] == 2, "dominant_share"].iloc[0] == 1.0
    assert int(summary["runs_compared"].iloc[0]) == 2
    assert int(summary["long_runs_compared"].iloc[0]) == 1
    assert "shuffled_mean_dominant_share" in summary.columns
    assert "cluster_distribution" in summary.columns
    assert float(summary["cluster_label_coverage"].iloc[0]) == 1.0


def test_runs_sensitivity_cancel_link_rate_is_monotone():
    events = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="B", qty=100, price_tick=10000),
            _event(2, 10, "cancel", order_id=1, qty=100),
            _event(3, 70, "order", order_id=3, side="B", qty=105, price_tick=10100),
            _event(4, 80, "cancel", order_id=3, qty=105),
            _event(5, 260, "order", order_id=5, side="B", qty=105, price_tick=10200),
        ]
    )
    lifecycle = build_lifecycle(events)
    sweep = sweep_runs(events, lifecycle, qty_tols=(0.0, 0.1), link_windows_ms=(50, 100, 300))
    rates = sweep.pivot(index="qty_tol", columns="link_window_ms", values="cancel_link_rate")
    assert rates.loc[0.1, 100] >= rates.loc[0.0, 100]
    assert rates.loc[0.1, 300] >= rates.loc[0.1, 100]
    assert len(sweep) == 6


def test_full_day_lifecycle_allows_auction_order_with_continuous_cancel():
    events = pd.DataFrame(
        [
            _event_at(1, "2024-01-02 09:25:00", "order", order_id=1, side="B", qty=100, price_tick=10000),
            _event_at(2, "2024-01-02 09:30:00", "cancel", order_id=1, qty=100),
            _event_at(3, "2024-01-02 09:30:00.050", "order", order_id=3, side="B", qty=100, price_tick=10100),
        ]
    )
    lifecycle = build_lifecycle(events)
    report = conservation_report(lifecycle, events)
    runs, links = build_runs(events, lifecycle, link_window_ms=100, seed_phase="cont")
    assert int(report["cancel_ref_hit_rate"].iloc[0]) == 1
    assert int(lifecycle.loc[lifecycle["order_id"] == 1, "submit_seq"].iloc[0]) == 1
    assert len(links) == 1
    assert runs.iloc[0]["order_ids"] == [1, 3]


def test_stability_report_reads_saved_lowlat_outputs():
    root = Path(__file__).with_name("_tmp_lowlat_outputs")
    try:
        for date, peak in [("2024-01-02", 150), ("2024-01-03", 160)]:
            day = root / "code=000001" / f"date={date}"
            day.mkdir(parents=True, exist_ok=True)
            pd.DataFrame(
                [
                    {
                        "events": 100,
                        "distinct_rem_ms": 100,
                        "inferred_resolution_ms": 10,
                    }
                ]
            ).to_parquet(day / "timestamp_resolution_summary.parquet", index=False)
            pd.DataFrame(
                [
                    {
                        "group": "all",
                        "peak_ms": peak,
                        "peak_share": 0.02,
                        "kl_divergence": 0.1,
                    },
                    {
                        "group": "order",
                        "peak_ms": peak,
                        "peak_share": 0.03,
                        "kl_divergence": 0.2,
                    },
                ]
            ).to_parquet(day / "periodicity.parquet", index=False)
            pd.DataFrame(
                [
                    {"run_id": 1, "message_count": 12},
                    {"run_id": 2, "message_count": 4},
                ]
            ).to_parquet(day / "runs.parquet", index=False)
            pd.DataFrame(
                [
                    {"length_bucket": "3-4", "message_share": 0.4},
                    {"length_bucket": "10-14", "message_share": 0.6},
                ]
            ).to_parquet(day / "run_stats_table.parquet", index=False)
            pd.DataFrame(
                [
                    {"runs_in_process": 0.5, "runs_in_process_all": 1.5},
                    {"runs_in_process": 1.0, "runs_in_process_all": 2.0},
                ]
            ).to_parquet(day / "runs_in_process.parquet", index=False)
        daily, summary = stability_report(output_root=root, code="000001", dates=["2024-01-02", "2024-01-03"])
        assert len(daily) == 2
        assert set(daily["all_peak_ms"]) == {150, 160}
        assert daily["long_message_share"].tolist() == [0.6, 0.6]
        assert "all_peak_ms" in set(summary["metric"])
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_synthetic_injection_recovery_hits_truth_runs():
    base = pd.DataFrame(
        [
            _event(1, 0, "order", order_id=1, side="B", price_tick=10000),
            _event(2, 10, "cancel", order_id=1),
        ]
    )
    injected, truth = inject_synthetic_repost_runs(
        base,
        n_runs=2,
        n_orders_per_run=4,
        side="B",
        qty=100,
        link_lag_ms=10,
    )
    assert len(truth) == 2
    assert len(injected) == len(base) + 2 * 7
    result = synthetic_recovery_experiment(
        base,
        n_runs=2,
        n_orders_per_run=4,
        side="B",
        qty=100,
        link_lag_ms=10,
    )
    summary = result["summary"]
    detail = result["detail"]
    assert int(summary["truth_runs"].iloc[0]) == 2
    assert int(summary["recovered_truth_runs"].iloc[0]) == 2
    assert float(summary["recovery_rate"].iloc[0]) == 1.0
    assert detail["recovered"].all()


def test_synthetic_recovery_ignores_phase_filter_for_injected_truth():
    base = pd.DataFrame(
        [
            _event_at(1, "2024-01-02 14:56:59.500", "order", order_id=1, side="B", price_tick=10000),
            _event_at(2, "2024-01-02 14:56:59.600", "cancel", order_id=1),
        ]
    )
    result = synthetic_recovery_experiment(
        base,
        n_runs=1,
        n_orders_per_run=3,
        side="B",
        qty=100,
        link_lag_ms=10,
    )
    assert float(result["summary"]["recovery_rate"].iloc[0]) == 1.0


def test_evidence_report_writes_markdown_from_artifacts():
    root = Path(__file__).with_name("_tmp_report_outputs")
    day = root / "code=000001" / "date=2024-01-02"
    try:
        day.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([{"events": 10, "distinct_rem_ms": 10, "inferred_resolution_ms": 10}]).to_parquet(day / "timestamp_resolution_summary.parquet", index=False)
        pd.DataFrame([{"group": "all", "peak_ms": 150, "peak_share": 0.02, "kl_divergence": 0.1, "chi_square": 5.0, "uniform_p_value": 0.01}]).to_parquet(day / "periodicity.parquet", index=False)
        pd.DataFrame([{"orders": 5, "conservation_failures": 0, "cancel_ref_hit_rate": 1.0, "trade_ref_hit_rate": 1.0}]).to_parquet(day / "lifecycle_conservation.parquet", index=False)
        pd.DataFrame([{"length_bucket": "10-14", "runs": 1, "run_share": 1.0, "messages": 10, "message_share": 1.0, "total_execution_rate": 0.0}]).to_parquet(day / "run_stats_table.parquet", index=False)
        pd.DataFrame([{"qty_tol": 0.0, "link_window_ms": 100, "cancel_link_rate": 0.5, "long_message_share": 0.2, "mean_runs_in_process": 0.1}]).to_parquet(day / "runs_sensitivity.parquet", index=False)
        pd.DataFrame([{"runs_in_process": 0.5, "runs_in_process_all": 1.0}]).to_parquet(day / "runs_in_process.parquet", index=False)
        pd.DataFrame([{"case_rank": 1, "seq": 1, "order_id": 1}]).to_parquet(day / "case_events.parquet", index=False)
        out = write_evidence_report(day, code="000001", date="2024-01-02")
        text = out.read_text(encoding="utf-8")
        assert "H&S 低延迟算法痕迹证据报告" in text
        assert "HS1 时钟周期性" in text
        assert "不做 IC" in text
        assert "p_uniform" in text
        assert "主口径为 `message_count >= 10`" in text
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_aggregate_evidence_matrix_and_report_from_saved_outputs():
    root = Path(__file__).with_name("_tmp_aggregate_outputs")
    try:
        for code, date, peak, runs_count in [
            ("000001", "2024-01-02", 150, 2),
            ("000002", "2024-01-02", 150, 1),
            ("000001", "2024-01-03", 160, 1),
        ]:
            day = root / f"code={code}" / f"date={date}"
            day.mkdir(parents=True, exist_ok=True)
            pd.DataFrame([{"events": 100, "distinct_rem_ms": 100, "inferred_resolution_ms": 10}]).to_parquet(day / "timestamp_resolution_summary.parquet", index=False)
            pd.DataFrame(
                [
                    {"group": "all", "peak_ms": peak, "peak_share": 0.02, "kl_divergence": 0.1},
                    {"group": "order", "peak_ms": peak, "peak_share": 0.03, "kl_divergence": 0.2},
                ]
            ).to_parquet(day / "periodicity.parquet", index=False)
            pd.DataFrame([{"orders": 10, "conservation_failures": 0, "cancel_ref_hit_rate": 0.9, "trade_ref_hit_rate": 0.95}]).to_parquet(day / "lifecycle_conservation.parquet", index=False)
            pd.DataFrame([{"run_id": i + 1, "message_count": 10 + i} for i in range(runs_count)]).to_parquet(day / "runs.parquet", index=False)
            pd.DataFrame(
                [
                    {"length_bucket": "3-4", "message_share": 0.4},
                    {"length_bucket": "10-14", "message_share": 0.6},
                ]
            ).to_parquet(day / "run_stats_table.parquet", index=False)
            pd.DataFrame([{"runs_in_process": 0.5, "runs_in_process_all": 1.0}]).to_parquet(day / "runs_in_process.parquet", index=False)
            pd.DataFrame([{"case_rank": 1, "seq": 1, "order_id": 1}]).to_parquet(day / "case_events.parquet", index=False)
        cross_dir = root / "code=000001" / "date=2024-01-02" / "cross_method"
        cross_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([{"runs_compared": 2, "mean_dominant_share": 0.8, "median_dominant_share": 1.0, "long_run_mean_dominant_share": 0.7}]).to_parquet(
            cross_dir / "clusterlob_run_consistency_summary.parquet",
            index=False,
        )
        synth_dir = root / "code=000001" / "date=2024-01-02" / "synthetic_recovery"
        synth_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([{"truth_runs": 3, "recovered_truth_runs": 3, "recovery_rate": 1.0}]).to_parquet(
            synth_dir / "synthetic_recovery_summary.parquet",
            index=False,
        )

        matrix = collect_evidence_matrix(root)
        summary = summarize_evidence_matrix(matrix)
        report = write_aggregate_report(root, matrix, summary)

        assert len(matrix) == 3
        assert int(summary["observations"].iloc[0]) == 3
        assert int(summary["codes"].iloc[0]) == 2
        assert int(summary["hs1_modal_peak_ms"].iloc[0]) == 150
        assert float(summary["hs1_modal_peak_share"].iloc[0]) == 2 / 3
        assert int(summary["cross_method_observations"].iloc[0]) == 1
        assert report.exists()
        assert "IC" in report.read_text(encoding="utf-8")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_batch_candidate_discovery_and_manifest_skip_existing():
    out_root = Path(__file__).with_name("_tmp_batch_outputs")
    try:
        order_frames = {
            "000001": pd.DataFrame({"code": ["000001", "000001"]}),
            "300001": pd.DataFrame({"code": ["300001"]}),
            "600000": pd.DataFrame({"code": ["600000"] * 99}),
            "000002": pd.DataFrame({"code": ["000002"]}),
        }
        candidates = discover_sz_candidates(
            "2024-01-02",
            codes=["000001", "300001", "600000", "000002"],
            order_frames=order_frames,
            max_codes=2,
        )
        assert candidates["code"].tolist() == ["000001", "000002"]
        assert candidates["order_events"].tolist() == [2, 1]

        complete_day = out_root / "code=000001" / "date=2024-01-02"
        complete_day.mkdir(parents=True, exist_ok=True)
        for item in CORE_OUTPUTS:
            pd.DataFrame([{"ok": 1}]).to_parquet(complete_day / item, index=False)
        manifest = make_batch_manifest(
            dates=["2024-01-02"],
            codes=["000001", "000002"],
            output_root=out_root,
            skip_existing=True,
        )
        row1 = manifest[manifest["code"] == "000001"].iloc[0]
        row2 = manifest[manifest["code"] == "000002"].iloc[0]
        assert bool(row1["already_complete"])
        assert not bool(row1["run"])
        assert not bool(row2["already_complete"])
        assert bool(row2["run"])
    finally:
        shutil.rmtree(out_root, ignore_errors=True)


def test_batch_evidence_queries_each_date_table_once(monkeypatch, tmp_path):
    from lowlat.paths import ensure_snapshot_on_path

    ensure_snapshot_on_path()
    import snapshot.query_plan as query_plan

    calls: list[tuple[str, str, tuple[str, ...] | None]] = []

    def fake_iter(spec, **kwargs):
        calls.append((spec.date, spec.table, spec.codes))
        metrics = kwargs["metrics"]
        for code in spec.codes or ():
            metrics.rows += 1
            yield code, pd.DataFrame({"code": [code]})

    monkeypatch.setattr(query_plan, "iter_table_by_code", fake_iter)
    monkeypatch.setattr(
        "lowlat.cli.events_from_tables",
        lambda *_frames, **_kwargs: pd.DataFrame({"phase": ["cont"]}),
    )
    computed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "lowlat.cli.run_evidence_from_events",
        lambda args, _events, **_kwargs: computed.append((args.date, args.code)) or 0,
    )

    args = argparse.Namespace(
        dates="2024-01-02,2024-01-03",
        codes="000001,000002",
        output_root=str(tmp_path / "outputs"),
        no_skip_existing=False,
        universe_config=None,
        execute=True,
        slim=False,
        no_slim=False,
        with_hazard=False,
        skip_cases=True,
        no_refresh_aggregate=True,
    )
    assert (
        run_batch_evidence(
            args,
            extraction_executor_factory=ThreadPoolExecutor,
            compute_executor_factory=ThreadPoolExecutor,
        )
        == 0
    )
    assert sorted(calls) == sorted([
        (day, table, ("000001", "000002"))
        for day in ("2024-01-02", "2024-01-03")
        for table in ("order", "trade", "cancel")
    ])
    assert sorted(computed) == sorted([
        (day, code)
        for day in ("2024-01-02", "2024-01-03")
        for code in ("000001", "000002")
    ])
