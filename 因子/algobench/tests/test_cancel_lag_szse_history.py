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
    return _load_script("run_open5m_cancel_lag_szse_history.py")


def _load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.removesuffix(".py"), path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _task(
    code: str, histogram: np.ndarray, config_hash: str, *, day: str = DAY
) -> TaskRecord:
    market = "szse" if code[0] in {"0", "3"} else "sse"
    quality = {
        "date": day,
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
        date=day,
        code=code,
        status="done",
        input_rows=0,
        elapsed_seconds=0.0,
        peak_rss_bytes=0,
        artifact_paths=(),
        payload={
            "schema_version": "open5m-cancel-lag-study-v1",
            "config_hash": config_hash,
            "date": day,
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


def test_history_analysis_conserves_periods_and_exposes_raw_frequency(
    tmp_path: Path,
) -> None:
    config_hash = load_cancel_lag_study_config(CONFIG).config_hash
    dates = ("2024-01-02", "2025-01-02", "2026-01-05")
    for offset, day in enumerate(dates, start=1):
        histogram = np.zeros(30_000, dtype=np.int64)
        histogram[100 * offset] = offset
        finalize_cancel_lag_day(
            day,
            [_task("000001", histogram, config_hash, day=day)],
            output_root=tmp_path,
            config_hash=config_hash,
            markets=("szse",),
            provenance={"mode": "computed"},
        )
    aggregate_cancel_lag_days(
        tmp_path, expected_dates=dates, markets=("szse",)
    )
    (tmp_path / "RESEARCH_MANIFEST.json").write_text(
        json.dumps(
            {
                "start": dates[0],
                "end": dates[-1],
                "accepted_dates": list(dates),
                "computed_dates": list(dates[:2]),
                "reused_dates": [dates[-1]],
                "stock_day_counts": {"szse": 3},
                "accepted_dates_sha256": "d" * 64,
                "config_sha256": config_hash,
            }
        ),
        encoding="utf-8",
    )
    module = _load_script("render_open5m_cancel_lag_szse_history_report.py")

    analysis = module.build_analysis(tmp_path)

    assert analysis["overall"]["cancel_count"] == 6
    assert sum(
        row["cancel_count"] for row in analysis["periods"].values()
    ) == 6
    assert len(analysis["heatmap"]["counts"]) == 3
    assert analysis["heatmap"]["lag_bins_ms"] == list(range(0, 10_001, 50))
    assert all(len(row) == 201 for row in analysis["heatmap"]["counts"])
    assert analysis["heatmap"]["counts"][0][20] == 1
    assert len(
        analysis["periods"]["2024"]["average_daily_frequency_0_10s"]
    ) == 1001


def test_history_result_builder_enforces_single_market_provenance(
    tmp_path: Path, monkeypatch
) -> None:
    config_hash = load_cancel_lag_study_config(CONFIG).config_hash
    histogram = np.zeros(30_000, dtype=np.int64)
    histogram[100] = 2
    finalize_cancel_lag_day(
        DAY,
        [_task("000001", histogram, config_hash)],
        output_root=tmp_path,
        config_hash=config_hash,
        markets=("szse",),
        provenance={"mode": "computed"},
    )
    aggregate_cancel_lag_days(
        tmp_path, expected_dates=[DAY], markets=("szse",)
    )
    (tmp_path / "RESEARCH_MANIFEST.json").write_text(
        json.dumps(
            {
                "study_id": "open5m_cancel_lag_szse_2024_2026q2_v1",
                "markets": ["szse"],
                "start": DAY,
                "end": DAY,
                "accepted_dates": [DAY],
                "computed_dates": [DAY],
                "reused_dates": [],
                "stock_day_counts": {"szse": 1},
                "config_sha256": config_hash,
                "accepted_dates_sha256": "d" * 64,
                "universe_sha256": "u" * 64,
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "BUSINESS_RUN_COMPLETE.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "completed_date_count": 1,
                "computed_date_count": 1,
                "reused_date_count": 0,
                "wall_seconds": 1.0,
            }
        ),
        encoding="utf-8",
    )
    performance = tmp_path / "performance/query_telemetry.jsonl"
    performance.parent.mkdir(parents=True)
    performance.write_text(
        "\n".join(
            json.dumps({"date": DAY, "table": table, "query_count": 1})
            for table in ("order", "trade", "cancel")
        )
        + "\n",
        encoding="utf-8",
    )
    report = tmp_path / "report/report.md"
    report.parent.mkdir(parents=True)
    report.write_text("# report\n", encoding="utf-8")
    guard = tmp_path / "guard.json"
    guard.write_text(
        json.dumps(
            {
                "exit_code": 0,
                "resource_usage": {
                    "cpu_usage_seconds": 1.0,
                    "memory_peak_bytes": 1,
                },
                "scope": {"events_delta": {"oom_kill": 0}},
            }
        ),
        encoding="utf-8",
    )
    module = _load_script("build_open5m_cancel_lag_szse_history_result.py")
    monkeypatch.setattr(module, "EXPECTED_DATE_COUNT", 1)
    monkeypatch.setattr(module, "EXPECTED_COMPUTED_DATE_COUNT", 1)
    monkeypatch.setattr(module, "EXPECTED_REUSED_DATE_COUNT", 0)

    result = module.build_result(
        tmp_path,
        business_revision="b" * 40,
        run_id="test",
        guard_manifest=guard,
        report_path=report,
    )

    assert result["status"] == "complete"
    assert result["histogram_sum"] == 2
    assert result["provenance_counts"] == {"computed": 1}


def test_history_summary_peak_evidence_is_limited_to_visible_ten_seconds() -> None:
    module = _load_script("render_open5m_cancel_lag_szse_history_report.py")
    histogram = np.zeros(30_000, dtype=np.int64)
    histogram[100] = 10
    histogram[2_000] = 100

    summary = module._summary(histogram)

    assert summary["mode_ms"] == 1_000
    assert max(row["lag_ms"] for row in summary["top_bins"]) <= 10_000
