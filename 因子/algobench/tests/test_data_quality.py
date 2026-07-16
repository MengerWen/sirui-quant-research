from __future__ import annotations

from pathlib import Path

import pandas as pd

from algobench.data_quality import (
    analyze_stock_day_events,
    render_markdown_report,
)


def _events() -> pd.DataFrame:
    return pd.DataFrame(
        [
            _event("order", 1, "09:30:00.000000001", order_id=1, qty=100),
            _event("order", 3, "09:30:00.010", order_id=2, qty=50),
            _event("trade", 2, "09:30:00.020", bid_id=1, ask_id=2, qty=60),
            _event("cancel", 2, "09:30:00.030", order_id=1, qty=50),
            _event("trade", 4, "09:30:00.040", bid_id=1, ask_id=999, qty=1),
            _event("cancel", 5, "09:30:00.050", channel_no=2, order_id=888, qty=1),
        ]
    )


def _event(
    etype: str,
    seq: int,
    time: str,
    *,
    channel_no: int = 1,
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    qty: int = 1,
) -> dict[str, object]:
    return {
        "etype": etype,
        "seq": seq,
        "channel_no": channel_no,
        "code": "000001",
        "ts": pd.Timestamp(f"2024-01-02 {time}"),
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
    }


def test_analyze_stock_day_events_detects_all_requested_quality_failures():
    result = analyze_stock_day_events(_events(), code="000001", date="2024-01-02")
    row = result.summary

    assert row["channel_count"] == 2
    assert not row["channel_constant"]
    assert row["seq_duplicate_keys"] == 1
    assert row["seq_duplicate_extra_events"] == 1
    assert row["seq_backsteps"] == 1
    assert row["sub_ms_nonzero_events"] == 1
    assert row["trade_refs_total"] == 4
    assert row["trade_ref_hits"] == 3
    assert row["trade_ref_hit_rate"] == 0.75
    assert row["cancel_refs_total"] == 2
    assert row["cancel_ref_hits"] == 1
    assert row["cancel_ref_hit_rate"] == 0.5
    assert row["conservation_eligible_orders"] == 2
    assert row["conservation_failures"] == 2
    assert row["conservation_failure_rate"] == 1.0
    assert int(result.millisecond_histogram["count"].sum()) == len(_events())


def test_analyze_stock_day_events_reports_a_clean_integer_conservation_case():
    events = pd.DataFrame(
        [
            _event("order", 1, "09:30:00.000", order_id=1, qty=100),
            _event("order", 2, "09:30:00.010", order_id=2, qty=100),
            _event("trade", 3, "09:30:00.020", bid_id=1, ask_id=2, qty=40),
            _event("cancel", 4, "09:30:00.030", order_id=1, qty=60),
        ]
    )

    row = analyze_stock_day_events(events).summary

    assert row["channel_constant"]
    assert row["seq_duplicate_keys"] == 0
    assert row["seq_backsteps"] == 0
    assert row["trade_ref_hit_rate"] == 1.0
    assert row["cancel_ref_hit_rate"] == 1.0
    assert row["conservation_failures"] == 0
    assert row["conservation_failure_rate"] == 0.0
    assert row["live_qty_total"] == 60
    assert row["inferred_resolution_ms"] == 10.0


def test_markdown_report_records_scope_numbers_and_evidence_limits(tmp_path: Path):
    result = analyze_stock_day_events(_events())
    summaries = pd.DataFrame([result.summary])
    report = render_markdown_report(
        summaries,
        result.millisecond_histogram,
        sample_root=tmp_path / "legacy-lowlat-output",
    )

    assert "数据质量预核查" in report
    assert "1 个股票—日" in report
    assert "trade bid/ask 引用" in report
    assert "整数股守恒" in report
    assert "subhuman_latency" in report
    assert "已按 `(channel_no, seq)` 排序" in report
