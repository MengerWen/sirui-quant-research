from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
import pyarrow as pa
import pyarrow.ipc as pa_ipc


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/estimate_open5m_real_data_calibration_eta.py"


def _load():
    spec = importlib.util.spec_from_file_location("structural_eta", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_calendar_uses_actual_dates_and_preserves_hash_input(tmp_path: Path) -> None:
    eta = _load()
    path = tmp_path / "calendar.json"
    path.write_text(
        json.dumps({"dates": ["2024-01-02", "2024-01-03", "2026-06-30"]}),
        encoding="utf-8",
    )
    assert eta.load_trading_dates(path) == ("2024-01-02", "2024-01-03", "2026-06-30")


def test_eta_is_mechanical_with_exact_multiplier_one() -> None:
    eta = _load()
    run = {
        "business_command_wall_seconds": 20.0,
        "single_day_wall_pass": True,
        "stage_telemetry": {"read": 7.0, "replay": 8.0, "write": 1.0},
    }
    result = eta.estimate_eta(
        run,
        trading_dates=("2024-01-02", "2024-01-03", "2024-01-04"),
        calendar_hash="a" * 64,
        measured_merge_seconds=0.25,
        measured_pack_bytes=100,
    )
    assert result["safety_multiplier"] == 1.0
    assert result["per_day_projection_seconds"] == 60.0
    assert result["merge_measurement"]["projected_pack_bytes"] == 300
    assert result["merge_measurement"]["projected_seconds"] == 0.75
    assert result["projected_total_seconds"] == pytest.approx(60.75)
    assert result["is_schedule_commitment"] is False


def test_eta_rejects_nonpassing_day() -> None:
    eta = _load()
    with pytest.raises(ValueError, match="passing"):
        eta.estimate_eta(
            {
                "business_command_wall_seconds": 60.001,
                "single_day_wall_pass": False,
                "stage_telemetry": {"read": 1.0},
            },
            trading_dates=("2024-01-02",),
            calendar_hash="a" * 64,
            measured_merge_seconds=0.1,
            measured_pack_bytes=10,
        )


def test_pack_merge_measurement_reads_binary_support_batches(tmp_path: Path) -> None:
    eta = _load()
    path = tmp_path / "day_pack.arrow"
    schema = pa.schema((("values", pa.float64()), ("weights", pa.float64())))
    with pa.OSFile(str(path), "wb") as sink:
        with pa_ipc.new_file(sink, schema) as writer:
            writer.write_batch(
                pa.record_batch(
                    [pa.array([1.0, 2.0]), pa.array([0.5, 0.5])],
                    schema=schema,
                )
            )

    elapsed, size = eta.measure_pack_merge(path)

    assert elapsed >= 0.0
    assert size == path.stat().st_size
