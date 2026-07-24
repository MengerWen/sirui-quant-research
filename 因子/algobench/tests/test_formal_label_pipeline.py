from __future__ import annotations

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from algobench.formal_label_pipeline import (
    FormalLabelPriceConsumer,
    FormalLabelConfig,
    finalize_formal_label_day,
    load_rqdata_price_batch,
    run_formal_label_build,
    write_rqdata_vwap_audit,
)
from algobench.formal_labels import FORMAL_RETURN_COLUMNS, PriceBatch, prepare_rqdata_price_frame
from algobench.anchors.rqdata_fetch import ATTENTION_PRICE_END, ATTENTION_PRICE_START
from snapshot.io import TABLE_COLUMNS
from snapshot.query_plan import RawDaySlice


@pytest.fixture
def formal_tmp():
    path = Path(__file__).with_name("_tmp_formal_labels")
    if path.exists():
        shutil.rmtree(path)
    path.mkdir()
    try:
        yield path
    finally:
        if path.exists():
            shutil.rmtree(path)


def _price_batch(fingerprint: str = "batch-v1") -> PriceBatch:
    calendar = pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"])
    adjusted: list[dict[str, object]] = []
    raw: list[dict[str, object]] = []
    for code in ("000001", "000002"):
        for offset, day in enumerate(calendar):
            price = 10.0 + offset
            adjusted.append(
                {
                    "code": code,
                    "date": day,
                    "open_adj": price,
                    "close_adj": price,
                    "is_suspended": False,
                }
            )
            raw.append(
                {
                    "code": code,
                    "date": day,
                    "close": price,
                    "low": price - 1.0,
                    "high": price + 1.0,
                    "total_turnover": price * 100.0,
                    "volume": 100.0,
                }
            )
    return PriceBatch(
        frame=prepare_rqdata_price_frame(pd.DataFrame(adjusted), pd.DataFrame(raw)),
        calendar=tuple(calendar),
        fingerprint=fingerprint,
        anchor_date=pd.Timestamp("2024-01-05"),
    )


class SyntheticDayLoader:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.telemetry_sinks: list[object] = []
        self.planned_tables: list[tuple[str, ...]] = []

    def __call__(self, plan, **kwargs) -> RawDaySlice:
        self.calls.append(plan.date)
        self.telemetry_sinks.append(kwargs.get("telemetry_sink"))
        self.planned_tables.append(plan.tables)
        tables = {name: {} for name in TABLE_COLUMNS}
        for code in plan.codes or ():
            if code == "000002" and plan.date == "2024-01-02":
                continue
            day_number = pd.Timestamp(plan.date).day
            price = 8.0 + day_number
            local_times = pd.to_datetime(
                [f"{plan.date} 10:29:59.000", f"{plan.date} 14:59:59.000"]
            ).tz_localize("Asia/Shanghai").tz_convert("UTC")
            tables["trade"][code] = pd.DataFrame(
                {
                    "seq": [1, 2],
                    "channel_no": [1, 1],
                    "code": [code, code],
                    "qty": [100, 300],
                    "price": [price, price + 2.0],
                    "data_time": local_times,
                    "received_time": local_times,
                    "bid_id": [1, 2],
                    "ask_id": [3, 4],
                }
            )
        return RawDaySlice(plan=plan, table_frames=tables)


def _run(tmp_path: Path, *, loader: SyntheticDayLoader, batch: PriceBatch, source: str):
    audit = (
        {"passed": True, "price_batch_fingerprint": batch.fingerprint}
        if source == "rqdata"
        else None
    )
    return run_formal_label_build(
        price_batch=batch,
        output_root=tmp_path,
        start="2024-01-02",
        end="2024-01-02",
        vwap_source=source,
        config_hash="config-v1",
        audit_report=audit,
        loader=loader,
        extract_workers=1,
        compute_workers=1,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )


def test_reusable_formal9_finalizer_uses_locked_daily_cache(formal_tmp: Path) -> None:
    batch = _price_batch()
    consumer = FormalLabelPriceConsumer(include_full_day_vwap=False)
    trades = pd.DataFrame(
        {
            "data_time": pd.to_datetime(
                ["2024-01-02 10:29:59", "2024-01-02 14:59:59"]
            ),
            "price": [10.0, 99.0],
            "qty": [100.0, 100.0],
        }
    )
    payload = consumer(
        SimpleNamespace(date="2024-01-02", code="000001", trade=trades)
    ).payload
    assert "price_vwap_raw" not in payload

    labels, manifest = finalize_formal_label_day(
        output_root=formal_tmp,
        date="2024-01-02",
        expected_codes=("000001",),
        payloads={"000001": payload},
        price_batch=batch,
        vwap_source="rqdata",
        config_hash="config-v1",
    )

    assert labels.loc[0, "price_d1_1030_close"] == 10.0
    assert labels.loc[0, "price_d2_vwap"] == 11.0
    assert manifest["vwap_source"] == "rqdata"


def test_rqdata_source_builds_one_daily_plan_and_resumes_by_fingerprint(formal_tmp: Path) -> None:
    batch = _price_batch()
    first_loader = SyntheticDayLoader()
    first = _run(formal_tmp, loader=first_loader, batch=batch, source="rqdata")
    assert first.processed_dates == ("2024-01-02",)
    assert first.skipped_dates == ()
    assert first_loader.calls == ["2024-01-02"]
    assert all(callable(value) for value in first_loader.telemetry_sinks)
    assert first_loader.planned_tables == [("trade",)]
    scheduler_files = (
        formal_tmp / "labels_d1_1030" / "scheduler"
    ).glob("*.jsonl")
    scheduler_manifest = next(
        path
        for path in scheduler_files
        if path.read_text(encoding="utf-8").startswith(
            '{"completed_stock_frames_released"'
        )
    )
    scheduler_header = json.loads(
        scheduler_manifest.read_text(encoding="utf-8").splitlines()[0]
    )
    assert scheduler_header["parser_threads_per_stream"] == 8

    shard = pd.read_parquet(first.shard_paths[0])
    assert list(shard.columns[:21]) == [
        "code",
        "date",
        "price_d1_1030_close",
        "price_d2_open",
        "price_d2_close",
        "price_d2_vwap",
        "price_d3_open",
        "price_d3_close",
        "price_d3_vwap",
        "price_d4_open",
        "price_d4_close",
        "price_d4_vwap",
        *FORMAL_RETURN_COLUMNS,
    ]
    assert shard.loc[shard["code"].eq("000001"), "price_d1_1030_close"].iloc[0] == 10.0
    assert shard.loc[shard["code"].eq("000002"), list(FORMAL_RETURN_COLUMNS)].isna().all(axis=None)
    assert shard["config_hash"].unique().tolist() == ["config-v1"]
    assert shard["price_batch_fingerprint"].unique().tolist() == ["batch-v1"]

    resumed_loader = SyntheticDayLoader()
    resumed = _run(formal_tmp, loader=resumed_loader, batch=batch, source="rqdata")
    assert resumed.processed_dates == ()
    assert resumed.skipped_dates == ("2024-01-02",)
    assert resumed_loader.calls == []

    replaced_loader = SyntheticDayLoader()
    replaced = _run(
        formal_tmp,
        loader=replaced_loader,
        batch=_price_batch("batch-v2"),
        source="rqdata",
    )
    assert replaced.processed_dates == ("2024-01-02",)
    assert replaced_loader.calls == ["2024-01-02"]


def test_rqdata_source_refuses_missing_or_stale_unit_audit(formal_tmp: Path) -> None:
    batch = _price_batch()
    with pytest.raises(RuntimeError, match="audit"):
        run_formal_label_build(
            price_batch=batch,
            output_root=formal_tmp,
            start="2024-01-02",
            end="2024-01-02",
            vwap_source="rqdata",
            config_hash="config-v1",
            audit_report=None,
        )
    with pytest.raises(RuntimeError, match="fingerprint"):
        run_formal_label_build(
            price_batch=batch,
            output_root=formal_tmp,
            start="2024-01-02",
            end="2024-01-02",
            vwap_source="rqdata",
            config_hash="config-v1",
            audit_report={"passed": True, "price_batch_fingerprint": "old"},
        )


def test_doris_source_explicitly_uses_four_unique_daily_plans(formal_tmp: Path) -> None:
    loader = SyntheticDayLoader()
    run = _run(formal_tmp, loader=loader, batch=_price_batch(), source="doris")
    assert loader.calls == ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    assert len(loader.calls) == len(set(loader.calls))
    assert loader.planned_tables == [("trade",)] * 4
    shard = pd.read_parquet(run.shard_paths[0])
    # Jan-03 Doris VWAP = (11*100 + 13*300)/400 = 12.5.
    assert shard.loc[shard["code"].eq("000001"), "price_d2_vwap"].iloc[0] == 12.5
    assert shard["vwap_source"].unique().tolist() == ["doris"]


def test_cache_loader_and_audit_bind_to_same_content_fingerprint(formal_tmp: Path) -> None:
    output_root = formal_tmp / "algobench"
    adjusted_root = output_root / "attention" / "prices" / "adjusted_daily"
    raw_root = output_root / "anchors" / "raw" / "reference" / "daily_price"
    calendar_root = output_root / "anchors" / "raw" / "reference" / "trading_calendar"
    for root in (adjusted_root, raw_root, calendar_root):
        root.mkdir(parents=True)
    batch = _price_batch()
    adjusted = batch.frame[
        ["code", "date", "open_adj", "close_adj", "is_suspended"]
    ].assign(fetched_at="2024-01-05T08:00:00+00:00")
    raw = batch.frame[
        ["code", "date", "close_raw", "low_raw", "high_raw", "total_turnover", "volume"]
    ].rename(columns={"close_raw": "close", "low_raw": "low", "high_raw": "high"})
    adjusted.to_parquet(adjusted_root / "part.parquet", index=False)
    raw.to_parquet(raw_root / "part.parquet", index=False)
    pd.DataFrame({"date": batch.calendar}).to_parquet(calendar_root / "calendar.parquet", index=False)

    cfg = FormalLabelConfig(
        output_root=output_root,
        adjusted_daily_relative="attention/prices/adjusted_daily",
        raw_daily_relative="anchors/raw/reference/daily_price",
        trading_calendar_relative="anchors/raw/reference/trading_calendar",
        vwap_source="rqdata",
        audit_sample_size=5,
        audit_min_coverage=0.95,
        config_hash="config-v1",
    )
    loaded = load_rqdata_price_batch(cfg)
    assert loaded.anchor_date == pd.Timestamp("2024-01-05")
    assert len(loaded.fingerprint) == 64

    audit_path, report = write_rqdata_vwap_audit(cfg, loaded)
    assert audit_path.exists()
    assert report["passed"] is True
    assert report["price_batch_fingerprint"] == loaded.fingerprint
    assert json.loads(audit_path.read_text(encoding="utf-8"))["config_hash"] == "config-v1"

    mixed = adjusted.copy()
    mixed.loc[mixed.index[0], "fetched_at"] = "2024-01-05T08:00:01+00:00"
    mixed.to_parquet(adjusted_root / "part.parquet", index=False)
    with pytest.raises(ValueError, match="mixes multiple exact generations"):
        load_rqdata_price_batch(cfg)


def test_shared_rqdata_price_cache_covers_research_window_and_target_tail() -> None:
    assert ATTENTION_PRICE_START == "2020-01-01"
    assert ATTENTION_PRICE_END > "2026-07-01"
