from __future__ import annotations

from pathlib import Path
import importlib.util
import sys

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


def test_side_audit_reports_distributions_cancel_backfill_and_daily_formal_agreement(
    tmp_path: Path,
):
    events = pd.DataFrame(
        [
            {**_event("order", 1, "09:20:00", order_id=1, qty=100), "side": "B"},
            {**_event("order", 2, "09:20:01", order_id=2, qty=100), "side": "S"},
            {
                **_event("trade", 3, "09:24:00", bid_id=1, ask_id=2),
                "side": "",
                "vendor_aggressor_side_raw": "B",
            },
            {
                **_event("trade", 4, "09:24:01", bid_id=1, ask_id=2),
                "side": "",
                "vendor_aggressor_side_raw": "S",
            },
            {
                **_event("trade", 5, "09:25:00", bid_id=1, ask_id=2),
                "side": "",
                "vendor_aggressor_side_raw": "N",
            },
            {
                **_event("trade", 6, "14:57:00", bid_id=1, ask_id=2),
                "side": "",
                "vendor_aggressor_side_raw": "N",
            },
            {
                **_event("trade", 7, "14:58:00", bid_id=1, ask_id=2),
                "side": "",
                "vendor_aggressor_side_raw": pd.NA,
            },
            {
                **_event("cancel", 8, "14:59:00", order_id=1),
                "side": "",
                "vendor_cancel_side_raw": "B",
            },
            {
                **_event("cancel", 9, "14:59:01", order_id=2),
                "side": "",
                "vendor_cancel_side_raw": "B",
            },
        ]
    )
    lifecycle = pd.DataFrame(
        {
            "trade_events": [
                [
                    {"seq": 3, "vendor_agrees_formal": "agree"},
                    {"seq": 4, "vendor_agrees_formal": "disagree"},
                    {"seq": 5, "vendor_agrees_formal": "vendor_n"},
                ],
                [
                    {"seq": 3, "vendor_agrees_formal": "agree"},
                    {"seq": 6, "vendor_agrees_formal": "formal_undetermined"},
                    {"seq": 7, "vendor_agrees_formal": "vendor_missing"},
                ],
            ]
        }
    )

    result = analyze_stock_day_events(events, formal_lifecycle=lifecycle)
    row = result.summary

    assert row["trade_vendor_side_status"] == "available"
    assert (
        row["trade_vendor_side_b"],
        row["trade_vendor_side_s"],
        row["trade_vendor_side_n"],
        row["trade_vendor_side_missing"],
    ) == (1, 1, 2, 1)
    assert row["trade_vendor_n_time_distribution"] == "09:25=1; 14:57=1"
    assert row["cancel_vendor_side_status"] == "available"
    assert row["cancel_vendor_side_comparable"] == 2
    assert row["cancel_vendor_side_agree"] == 1
    assert row["cancel_vendor_side_mismatch"] == 1
    assert row["cancel_vendor_side_agreement_rate"] == 0.5
    assert row["vendor_formal_status"] == "available"
    assert row["vendor_formal_agree"] == 1
    assert row["vendor_formal_disagree"] == 1
    assert row["vendor_formal_vendor_n"] == 1
    assert row["vendor_formal_formal_undetermined"] == 1
    assert row["vendor_formal_vendor_missing"] == 1
    assert row["vendor_formal_agreement_rate"] == 0.5
    report = render_markdown_report(
        pd.DataFrame([row]),
        result.millisecond_histogram,
        sample_root=tmp_path,
    )
    assert "09:25=1; 14:57=1" in report
    assert "50.000000%" in report


def test_side_audit_truthfully_marks_legacy_samples_without_vendor_columns():
    row = analyze_stock_day_events(_events()).summary

    assert row["trade_vendor_side_status"] == "字段不可用"
    assert row["cancel_vendor_side_status"] == "字段不可用"
    assert row["vendor_formal_status"] == "字段不可用"


def test_preflight_preserves_optional_schema_detection_for_legacy_parquet(tmp_path: Path):
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "data_quality_preflight.py"
    spec = importlib.util.spec_from_file_location("data_quality_preflight_test", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {script_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    sample = tmp_path / "code=000001" / "date=2024-01-02" / "events_full.parquet"
    sample.parent.mkdir(parents=True)
    _events().to_parquet(sample, index=False)

    summaries, _, files = module.analyze_existing_samples(tmp_path)

    assert files == (sample,)
    assert summaries.loc[0, "trade_vendor_side_status"] == "字段不可用"
    assert summaries.loc[0, "cancel_vendor_side_status"] == "字段不可用"
    assert summaries.loc[0, "vendor_formal_status"] == "字段不可用"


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
    assert "trade side B/S/N" in report
    assert "vendor/formal 主动方逐日一致率" in report
    assert "字段不可用" in report
