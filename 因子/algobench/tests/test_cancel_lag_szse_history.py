from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd

from algobench.cancel_lag_distribution import (
    aggregate_cancel_lag_days,
    finalize_cancel_lag_day,
    load_cancel_lag_study_config,
)
from snapshot.scheduler import TaskRecord


ROOT = Path(__file__).resolve().parents[3]
CONFIG = (
    Path(__file__).resolve().parents[1]
    / "configs"
    / "open5m_cancel_lag_szse_2024_2026q2_v1.yaml"
)
DAY = "2026-01-05"


def _load_runner():
    path = ROOT / "scripts" / "run_open5m_cancel_lag_szse_history.py"
    spec = importlib.util.spec_from_file_location("cancel_lag_szse_history", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _task(code: str, histogram: np.ndarray, config_hash: str) -> TaskRecord:
    market = "szse" if code[0] in {"0", "3"} else "sse"
    quality = {
        "date": DAY,
        "market": market,
        "stock_count": 1,
        "channel_count": 1,
        "order_messages_in_window": int(histogram.sum()),
        "cancel_messages_in_window": int(histogram.sum()),
        "target_orders_in_window": int(histogram.sum()),
        "matched_cancel_messages": int(histogram.sum()),
        "zero_lag_count": int(histogram[0]),
        "negative_lag_count": 0,
        "off_10ms_grid_count": 0,
        "lag_ge_300s_count": 0,
        "duplicate_order_id_count": 0,
        "orphan_cancel_count": 0,
        "multi_cancel_order_count": 0,
        "trade_missing_ref_count": 0,
        "cancel_histogram_sum": int(histogram.sum()),
        "status": "complete",
    }
    return TaskRecord(
        consumer="cancel_lag",
        date=DAY,
        code=code,
        status="done",
        input_rows=0,
        elapsed_seconds=0.0,
        peak_rss_bytes=0,
        artifact_paths=(),
        payload={
            "schema_version": "open5m-cancel-lag-study-v1",
            "config_hash": config_hash,
            "date": DAY,
            "code": code,
            "market": market,
            "histogram": histogram,
            "quality": quality,
        },
    )


def test_szse_history_config_freezes_601_day_market_contract() -> None:
    config = load_cancel_lag_study_config(CONFIG)

    assert config.study_id == "open5m_cancel_lag_szse_2024_2026q2_v1"
    assert config.start.isoformat() == "2024-01-02"
    assert config.end.isoformat() == "2026-06-30"
    assert config.markets == ("szse",)
    assert config.window_spec.market == "mkt_szse"


def test_single_market_day_commit_and_aggregate_are_resumable(tmp_path: Path) -> None:
    config_hash = load_cancel_lag_study_config(CONFIG).config_hash
    histogram = np.zeros(30_000, dtype=np.int64)
    histogram[[100, 600]] = [3, 7]

    first = finalize_cancel_lag_day(
        DAY,
        [_task("000001", histogram, config_hash)],
        output_root=tmp_path,
        config_hash=config_hash,
        markets=("szse",),
        provenance={"mode": "computed"},
    )
    second = finalize_cancel_lag_day(
        DAY,
        [_task("000001", histogram, config_hash)],
        output_root=tmp_path,
        config_hash=config_hash,
        markets=("szse",),
    )

    assert first == second
    manifest = json.loads(
        (tmp_path / f"daily/manifests/date={DAY}.json").read_text(encoding="utf-8")
    )
    assert manifest["markets"] == ["szse"]
    assert manifest["provenance"] == {"mode": "computed"}
    assert len(manifest["components"]) == 2
    assert not (tmp_path / "daily/market=sse").exists()

    aggregate_cancel_lag_days(
        tmp_path, expected_dates=[DAY], markets=("szse",)
    )
    aggregate = pd.read_parquet(
        tmp_path / "aggregate/delta_t_szse_10ms.parquet"
    )
    assert len(aggregate) == 30_000
    assert int(aggregate["cancel_message_count"].sum()) == 10


def test_history_calendar_contract_requires_242_243_116_dates(monkeypatch) -> None:
    module = _load_runner()
    dates = (
        [f"2024-{index:03d}" for index in range(242)]
        + [f"2025-{index:03d}" for index in range(243)]
        + [f"2026-{index:03d}" for index in range(116)]
    )
    dates[0] = "2024-01-02"
    dates[-1] = "2026-06-30"
    monkeypatch.setattr(module, "load_cancel_lag_calendar", lambda *args, **kwargs: tuple(dates))

    loaded = module.load_history_dates("reference")

    assert len(loaded) == 601


def test_reused_szse_day_is_republished_with_target_hash_and_provenance(
    tmp_path: Path,
) -> None:
    module = _load_runner()
    source = tmp_path / "source"
    target = tmp_path / "target"
    source_hash = "s" * 64
    target_hash = load_cancel_lag_study_config(CONFIG).config_hash
    histogram = np.zeros(30_000, dtype=np.int64)
    histogram[600] = 5
    finalize_cancel_lag_day(
        DAY,
        [_task("000001", histogram, source_hash)],
        output_root=source,
        config_hash=source_hash,
    )
    universe = pd.DataFrame(
        [{"date": DAY, "code": "000001", "market": "szse", "exchange": "XSHE"}]
    )

    imported = module.import_reused_dates(
        source,
        target,
        dates=[DAY],
        universe=universe,
        target_config_hash=target_hash,
        reuse_evidence={"source_run_id": "accepted-2026h1"},
    )

    assert imported == (DAY,)
    manifest = json.loads(
        (target / f"daily/manifests/date={DAY}.json").read_text(encoding="utf-8")
    )
    assert manifest["config_hash"] == target_hash
    assert manifest["markets"] == ["szse"]
    assert manifest["provenance"]["mode"] == "reused"
    quality = pd.read_parquet(target / f"quality/daily/date={DAY}.parquet")
    assert int(quality["matched_cancel_messages"].iloc[0]) == 5
