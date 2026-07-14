from __future__ import annotations

import inspect
import json
import os
from pathlib import Path

import pandas as pd
import pytest
import yaml

from algobench.attention import ATTENTION_FACTOR_COLUMNS, TRACE_NAMES, build_attention_stock_day
from algobench.attention_panel import (
    authoritative_table_columns,
    load_attention_period,
    merge_attention_period,
    run_attention_panel,
)
from algobench.cli import _attention_cli_dates
from algobench.config import load_config
from algobench.paths import (
    attention_panel_path,
    attention_panel_shard_manifest_path,
    attention_panel_shard_path,
    attention_panel_snapshot_path,
)


DATES = ("2025-07-01", "2025-07-02")
CODES = ("000001", "000002", "002962")


@pytest.fixture()
def prepared(tmp_path: Path):
    base = load_config("configs/attention13_m202507.yaml")
    raw = yaml.safe_load(base.path.read_text(encoding="utf-8"))
    dataset_root = tmp_path / "dataset"
    output_root = tmp_path / "outputs"
    raw["paths"].update(
        {
            "dataset_root": str(dataset_root),
            "output_root": str(output_root),
            "lowlat_src": str(base.lowlat_src),
            "snapshot_src": str(base.snapshot_src),
        }
    )
    raw["runtime"]["attention_code_batch_size"] = 2
    raw["runtime"]["attention_record_batch_rows"] = 2
    raw["evaluation"]["periods"] = {"m202507": [DATES[0], DATES[1]]}
    config_path = tmp_path / "attention.yaml"
    config_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    cfg = load_config(config_path)
    _write_reference_cache(output_root)
    for day in DATES:
        _write_raw_day(dataset_root, day)
    return cfg


def test_authoritative_columns_come_only_from_snapshot_io(prepared):
    prepared_cfg = prepared
    actual = authoritative_table_columns(prepared_cfg)
    from snapshot.io import TABLE_COLUMNS

    assert actual == {
        name: tuple(columns) for name, columns in TABLE_COLUMNS.items()
    }
    source = inspect.getsource(__import__("algobench.attention_panel", fromlist=["dummy"]))
    assert "clusterlob" not in source
    assert "scanner.to_batches()" in source
    assert "dataset.to_table().to_pandas" not in source


def test_daily_shards_are_sorted_resumable_and_raw_fingerprint_aware(prepared):
    cfg = prepared
    first = run_attention_panel(cfg, dates=DATES)
    assert first.processed_dates == DATES
    assert first.skipped_dates == ()
    for day in DATES:
        shard = pd.read_parquet(attention_panel_shard_path(cfg.output_root, day))
        assert shard[["code", "date"]].values.tolist() == [[code, day] for code in CODES]
        assert not shard.duplicated(["code", "date"]).any()
        assert set(shard["factor_status"]) == {"ok"}

    resumed = run_attention_panel(cfg, dates=DATES)
    assert resumed.processed_dates == ()
    assert resumed.skipped_dates == DATES

    changed = cfg.dataset_root / "data" / "parquet_by_day" / DATES[1] / "order.parquet"
    stat = changed.stat()
    os.utime(changed, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
    rerun = run_attention_panel(cfg, dates=DATES)
    assert rerun.processed_dates == (DATES[1],)
    assert rerun.skipped_dates == (DATES[0],)


def test_one_stock_failure_is_an_error_row_and_does_not_drop_other_tasks(prepared):
    cfg = prepared

    def selective_builder(events, *, code, date, cfg):
        if code == "000002":
            raise RuntimeError("synthetic stock failure")
        return build_attention_stock_day(events, code=code, date=date, cfg=cfg)

    result = run_attention_panel(
        cfg,
        dates=[DATES[0]],
        force=True,
        stock_day_builder=selective_builder,
    )
    shard = pd.read_parquet(result.shard_paths[0]).set_index("code")
    assert len(shard) == 3
    assert shard.loc["000002", "factor_status"] == "error"
    assert "synthetic stock failure" in shard.loc["000002", "factor_error"]
    assert shard.loc["000002", list(ATTENTION_FACTOR_COLUMNS)].isna().all()
    assert (shard.loc["000002", [f"{trace}_order_count" for trace in TRACE_NAMES]] == 0).all()
    assert set(shard.drop(index="000002")["factor_status"]) == {"ok"}
    manifest = json.loads(
        attention_panel_shard_manifest_path(cfg.output_root, DATES[0]).read_text(encoding="utf-8")
    )
    assert manifest["output_rows"] == 3
    assert manifest["error_count"] == 1
    assert set(manifest["raw_files"]) == {"order", "trade", "cancel"}


def test_period_loader_reads_only_valid_day_shards_and_fails_loudly(prepared):
    cfg = prepared
    run_attention_panel(cfg, dates=DATES)
    stale_snapshot = attention_panel_snapshot_path(cfg.output_root, "m202507")
    stale_snapshot.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"code": ["999999"], "date": [DATES[0]]}).to_parquet(stale_snapshot, index=False)

    m202507 = load_attention_period(cfg, period="m202507")
    assert m202507[["code", "date"]].values.tolist() == [
        [code, day] for day in DATES for code in CODES
    ]
    assert "999999" not in set(m202507["code"])

    snapshot, period_manifest = merge_attention_period(cfg, period="m202507")
    assert snapshot == attention_panel_snapshot_path(cfg.output_root, "m202507")
    assert period_manifest.exists()
    assert snapshot != attention_panel_path(cfg.output_root)
    assert not attention_panel_path(cfg.output_root).exists()

    manifest_path = attention_panel_shard_manifest_path(cfg.output_root, DATES[1])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["config_hash"] = "tampered"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(RuntimeError, match="stale attention shard fingerprint"):
        load_attention_period(cfg, period="m202507")

    run_attention_panel(cfg, dates=[DATES[1]], force=True)
    shard_path = attention_panel_shard_path(cfg.output_root, DATES[1])
    shard_path.unlink()
    Path(f"{shard_path}.tmp").write_bytes(b"not a completed shard")
    with pytest.raises(FileNotFoundError, match="required attention shard/manifest"):
        load_attention_period(cfg, period="m202507")


def test_cli_requires_an_explicit_complete_scope(prepared):
    cfg = prepared
    with pytest.raises(ValueError, match="exactly one"):
        _attention_cli_dates(cfg, date="", start_date="", end_date="", period="")
    with pytest.raises(ValueError, match="both"):
        _attention_cli_dates(cfg, date="", start_date=DATES[0], end_date="", period="")
    assert _attention_cli_dates(cfg, date=DATES[0], start_date="", end_date="", period="") == [DATES[0]]
    assert _attention_cli_dates(cfg, date="", start_date="", end_date="", period="m202507") == list(DATES)


def _write_reference_cache(output_root: Path) -> None:
    root = output_root / "anchors" / "raw" / "rqdata"
    instruments = pd.DataFrame(
        {
            "code": list(CODES),
            "exchange": ["XSHE"] * 3,
            "security_type": ["CS"] * 3,
            "board_type": ["MainBoard", "MainBoard", "MainBoard"],
            "listed_date": ["2000-01-01"] * 3,
            "de_listed_date": [""] * 3,
        }
    )
    path = root / "instruments" / "instruments.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    instruments.to_parquet(path, index=False)
    calendar = root / "trading_calendar" / "calendar.parquet"
    calendar.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": list(DATES)}).to_parquet(calendar, index=False)
    for day in DATES:
        availability = root / "local_l2_availability" / f"date={day}" / "availability.parquet"
        availability.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"code": list(CODES), "date": [day] * 3}).to_parquet(availability, index=False)


def _write_raw_day(dataset_root: Path, day: str) -> None:
    root = dataset_root / "data" / "parquet_by_day" / day
    root.mkdir(parents=True, exist_ok=True)
    base_utc = pd.Timestamp(f"{day} 01:30:00", tz="UTC")
    orders = []
    trades = []
    cancels = []
    for index, code in enumerate(CODES, start=1):
        order_id = 10_000 + index
        orders.append(
            {
                "seq": 1,
                "channel_no": index,
                "code": code,
                "qty": 100,
                "price": 10.0 + index / 100,
                "data_time": base_utc,
                "received_time": base_utc,
                "side": "B" if index % 2 else "S",
                "order_id": order_id,
                "ord_type": "L",
            }
        )
        trades.append(
            {
                "seq": 2,
                "channel_no": index,
                "code": code,
                "qty": 1,
                "price": 10.0 + index / 100,
                "data_time": base_utc + pd.Timedelta(seconds=1),
                "received_time": base_utc + pd.Timedelta(seconds=1),
                "bid_id": order_id if index % 2 else 0,
                "ask_id": 0 if index % 2 else order_id,
            }
        )
        cancels.append(
            {
                "seq": 3,
                "channel_no": index,
                "code": code,
                "qty": 99,
                "data_time": base_utc + pd.Timedelta(seconds=2),
                "received_time": base_utc + pd.Timedelta(seconds=2),
                "order_id": order_id,
            }
        )
    pd.DataFrame(orders).to_parquet(root / "order.parquet", index=False)
    pd.DataFrame(trades).to_parquet(root / "trade.parquet", index=False)
    pd.DataFrame(cancels).to_parquet(root / "cancel.parquet", index=False)
