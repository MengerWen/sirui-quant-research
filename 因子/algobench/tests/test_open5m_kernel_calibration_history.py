from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pandas as pd
import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load_script(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


runner = _load_script("run_open5m_kernel_calibration_szse_history")
builder = _load_script("build_open5m_kernel_calibration_result")
scales = _load_script("calibrate_kernel_scales")


CONFIG = (
    REPO_ROOT
    / "因子/algobench/configs/formal_kernel_calibration_open5m_2024_2026q2_v1.yaml"
)


def _calendar() -> tuple[str, ...]:
    parts = []
    for year, count in ((2024, 242), (2025, 243), (2026, 116)):
        start = "2024-01-02" if year == 2024 else f"{year}-01-02"
        values = pd.bdate_range(start, periods=count).strftime("%Y-%m-%d").tolist()
        parts.extend(values)
    parts[0] = "2024-01-02"
    parts[-1] = "2026-06-30"
    return tuple(parts)


def _summary(day: str, code: str) -> dict[str, object]:
    row: dict[str, object] = {
        "date": day,
        "code": code,
        "candidate_edge_count": 2,
        "sequence_cancel_first_count": 1,
        "sequence_replace_first_count": 1,
    }
    for index, name in enumerate(scales.REGISTERED_SCALE_DEFAULTS, start=1):
        row[f"{name}__median"] = float(index)
        row[f"{name}__positive_count"] = 2
        row[f"{name}__zero_count"] = 0
        row[f"{name}__missing_count"] = 0
    return row


def _fragment(day: str, code: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": [day],
            "code": [code],
            "cancel_order_id": [1],
            "cancel_seq": [10],
            "cancel_ts": [pd.Timestamp(f"{day} 09:30:10")],
            "replacement_order_id": [2],
            "replacement_submit_seq": [11],
            "replacement_submit_ts": [pd.Timestamp(f"{day} 09:30:11")],
            "sequence_mode": ["cancel_first"],
            "price_gate_lane": ["limit_tick"],
            "abs_delta_t_seconds": [1.0],
            "abs_delta_event_count": [1.0],
            "quantity_distance_fraction": [0.1],
            "ordinary_price_distance_ticks": [1.0],
            "bbo_distance_ticks": [1.0],
            "special_marketability_tick_gap": [float("nan")],
        }
    )


def _committed_stock_day(
    root: Path,
    scratch: Path,
    *,
    day: str = "2024-01-02",
    code: str = "000001",
    revision: str = "a" * 40,
) -> tuple[Path, dict[str, object]]:
    config = scales.load_full_period_calibration_config(CONFIG)
    fragment = scratch / "run" / f"date={day}" / f"code={code}" / "fragment.parquet"
    fragment.parent.mkdir(parents=True, exist_ok=True)
    _fragment(day, code).to_parquet(fragment, index=False)
    summary = root / "stock_day_medians" / f"date={day}" / f"code={code}.parquet"
    scales.write_stock_day_median_atomic(_summary(day, code), summary)
    marker = runner.build_completion_marker(
        date=day,
        code=code,
        config_hash=config.config_hash,
        revision=revision,
        input_identity="b" * 64,
        fragment_path=fragment,
        summary_path=summary,
        metrics={"candidate_edge_count": 1},
    )
    marker_path = runner.completion_marker_path(root, day, code)
    runner.atomic_write_json(marker_path, marker)
    return marker_path, marker


def test_history_calendar_and_cli_support_single_day_or_full_period(monkeypatch):
    dates = _calendar()
    monkeypatch.setattr(runner, "load_cancel_lag_calendar", lambda *a, **k: dates)
    assert runner.load_history_dates("reference") == dates
    assert runner.select_dates(dates, "2024-01-02", "2024-01-02") == ("2024-01-02",)
    assert runner.select_dates(dates, "2024-01-02", "2026-06-30") == dates
    args = runner.build_parser().parse_args(
        [
            "--config", str(CONFIG), "--start-date", "2024-01-02",
            "--end-date", "2024-01-02", "--output-root", "out",
            "--scratch-root", "scratch",
        ]
    )
    assert (args.start_date, args.end_date) == ("2024-01-02", "2024-01-02")


def test_query_plan_is_exactly_the_open_five_minute_interval():
    plan = runner.build_calibration_query_plan("2024-01-02", ("000001",))
    for interval in plan.data_time_intervals_by_table.values():
        assert interval == (
            runner.DataTimeInterval(
                "2024-01-02 09:30:00", "2024-01-02 09:35:00"
            ),
        )
    assert plan.data_time_upper_bound is None


def test_resume_requires_every_identity_and_artifact_hash(tmp_path):
    marker_path, marker = _committed_stock_day(tmp_path / "out", tmp_path / "scratch")
    expected = runner.completion_identity(marker)
    assert runner.load_resumable_completion(marker_path, expected)["status"] == "complete"
    with pytest.raises(ValueError, match="identity mismatch"):
        runner.load_resumable_completion(
            marker_path, {**expected, "input_identity": "c" * 64}
        )
    Path(marker["fragment_path"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="artifact hash mismatch"):
        runner.load_resumable_completion(marker_path, expected)


def test_atomic_fragment_publish_and_progress_workload(tmp_path):
    target = tmp_path / "fragment.parquet"
    runner.atomic_publish_bytes(target, b"first")
    runner.atomic_publish_bytes(target, b"second")
    assert target.read_bytes() == b"second"
    progress = runner.build_progress_payload(
        selected_dates=("2024-01-02",),
        completed_dates=("2024-01-02",),
        markers=[
            {
                "metrics": {
                    "stage_wall_seconds": {
                        "normalization": 1.0,
                        "candidate_build": 2.0,
                        "fragment_write": 0.5,
                        "stock_day_reduce": 0.25,
                    },
                    "stage_cpu_seconds": {"normalization": 0.8},
                    "raw_event_count": 10,
                    "candidate_edge_count": 3,
                    "output_bytes": 100,
                    "peak_rss_bytes": 200,
                }
            }
        ],
        doris_telemetry=[{"elapsed_seconds": 4.0, "rows": 10}],
        date_reduce_wall_seconds=0.75,
        date_reduce_cpu_seconds=0.5,
    )
    assert progress["workload"] == {
        "stock_day_count": 1,
        "raw_event_count": 10,
        "candidate_edge_count": 3,
        "output_bytes": 100,
        "peak_rss_bytes": 200,
    }
    assert progress["stage_wall_seconds"]["doris_read"] == 4.0
    assert progress["stage_wall_seconds"]["date_reduce"] == 0.75


def test_explicit_no_data_stock_days_are_committed_with_empty_identity(tmp_path):
    consumer = runner.CalibrationStockDayConsumer(
        str(CONFIG),
        str(tmp_path / "out"),
        str(tmp_path / "scratch"),
        "calibration_test_empty",
        "a" * 40,
    )
    committed = runner.commit_no_data_stock_days(
        consumer,
        day="2024-01-02",
        expected_codes=("000001", "000002"),
        records=(
            SimpleNamespace(
                consumer="open5m_kernel_calibration",
                code="000001",
                status="skipped_no_data",
            ),
            SimpleNamespace(
                consumer="open5m_kernel_calibration",
                code="000002",
                status="done",
            ),
        ),
    )
    assert committed == ("000001",)
    marker_path = runner.completion_marker_path(
        tmp_path / "out", "2024-01-02", "000001"
    )
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["metrics"]["raw_event_count"] == 0
    assert marker["metrics"]["candidate_edge_count"] == 0
    assert pd.read_parquet(marker["fragment_path"]).empty
    assert pd.read_parquet(marker["summary_path"]).iloc[0][
        "candidate_edge_count"
    ] == 0


def test_result_builder_writes_bundle_and_rejects_incomplete_or_corrupt_inputs(tmp_path):
    root, scratch = tmp_path / "out", tmp_path / "scratch"
    marker_path, marker = _committed_stock_day(root, scratch)
    universe = pd.DataFrame({"date": ["2024-01-02"], "code": ["000001"]})
    result = builder.build_calibration_result(
        output_root=root,
        config_path=CONFIG,
        expected_dates=("2024-01-02",),
        expected_universe=universe,
        revision="a" * 40,
    )
    assert result["status"] == "complete"
    bundle_path = root / "FROZEN_KERNEL_SCALE_BUNDLE.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    builder.validate_bundle_hash(bundle)
    assert not ({"selection", "stability"} & set(bundle))

    with pytest.raises(ValueError, match="missing dates"):
        builder.build_calibration_result(
            output_root=root,
            config_path=CONFIG,
            expected_dates=("2024-01-02", "2024-01-03"),
            expected_universe=universe,
            revision="a" * 40,
        )

    duplicate = root / "completed" / "duplicate.json"
    runner.atomic_write_json(duplicate, marker)
    with pytest.raises(ValueError, match="duplicate stock-day"):
        builder.collect_committed_stock_days(
            root,
            expected_universe=universe,
            config_hash=scales.load_full_period_calibration_config(CONFIG).config_hash,
            revision="a" * 40,
        )
    duplicate.unlink()

    drifted = dict(marker)
    drifted["config_hash"] = "d" * 64
    runner.atomic_write_json(marker_path, drifted)
    with pytest.raises(ValueError, match="config drift"):
        builder.collect_committed_stock_days(
            root,
            expected_universe=universe,
            config_hash=scales.load_full_period_calibration_config(CONFIG).config_hash,
            revision="a" * 40,
        )
    runner.atomic_write_json(marker_path, marker)

    bad_fragment = _fragment("2024-01-02", "000001")
    bad_fragment["forward_return"] = 0.01
    bad_fragment.to_parquet(marker["fragment_path"], index=False)
    marker["fragment_sha256"] = runner.sha256_file(Path(marker["fragment_path"]))
    runner.atomic_write_json(marker_path, marker)
    with pytest.raises(ValueError, match="forbidden label"):
        builder.collect_committed_stock_days(
            root,
            expected_universe=universe,
            config_hash=scales.load_full_period_calibration_config(CONFIG).config_hash,
            revision="a" * 40,
        )

    bundle["scales"]["theta_wall_seconds"]["theta"] += 1.0
    with pytest.raises(ValueError, match="bundle hash mismatch"):
        builder.validate_bundle_hash(bundle)
