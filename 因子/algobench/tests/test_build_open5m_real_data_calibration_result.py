from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
import pyarrow as pa
import pyarrow.ipc as pa_ipc

from algobench.formal_calibration_statistics import (
    BENCHMARK_RESULT_SCHEMA_VERSION,
    FORMAL_BUNDLE_SCHEMA_VERSION,
    PARAMETER_GROUP_IDS,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/build_open5m_real_data_calibration_result.py"


def _load():
    spec = importlib.util.spec_from_file_location("benchmark_result_builder", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _fixture(root: Path, *, wall: float = 59.5, correct: bool = True) -> tuple[Path, str]:
    revision = "a" * 40
    pack = {"parameter_groups": list(PARAMETER_GROUP_IDS)}
    pack_path = root / "daily_supports/date=2026-04-22/day_pack.json"
    _write(pack_path, pack)
    digest = hashlib.sha256(pack_path.read_bytes()).hexdigest()
    _write(
        root / "daily_supports/manifest.json",
        {"files": [{"path": str(pack_path), "sha256": digest}]},
    )
    _write(
        root / "run_summary.json",
        {
            "status": "complete",
            "business_exit_code": 0,
            "business_revision": revision,
            "dates": ["2026-04-22"],
            "business_command_wall_seconds": wall,
        },
    )
    _write(root / "business_correctness.json", {"passed": correct})
    _write(root / "scratch_inventory.json", {"orphan_files": []})
    report = root / "actual-guard.json"
    _write(
        report,
        {
            "exit_code": 0,
            "termination_reason": None,
            "scope": {"events_delta": {"oom": 0, "oom_kill": 0}},
            "watchdog": {"triggered": False},
            "scope_memory_peak_bytes": 10,
        },
    )
    pointer = root / "guard_manifest.json"
    pointer.write_text(str(report), encoding="utf-8")
    return pointer, revision


def test_passing_result_is_review_gate_not_formal_bundle(tmp_path: Path) -> None:
    builder = _load()
    pointer, revision = _fixture(tmp_path)
    result = builder.build_benchmark_result(
        output_root=tmp_path,
        guard_manifest_path=pointer,
        expected_revision=revision,
    )
    assert result["schema_version"] == BENCHMARK_RESULT_SCHEMA_VERSION
    assert result["schema_version"] != FORMAL_BUNDLE_SCHEMA_VERSION
    assert result["calibration_status"] == "benchmark_candidate"
    assert result["complete_business_run"] is True
    assert result["correctness_passed"] is True
    assert result["under_60s"] is True
    assert result["human_review_required"] is True
    assert result["full_period_authorized"] is False
    assert result["eta_safety_multiplier"] == 1.0
    assert (tmp_path / "single_day_review_package.json").is_file()
    assert not (tmp_path / "calibration_bundle.json").exists()


@pytest.mark.parametrize(
    ("wall", "correct", "failed_key"),
    [(60.001, True, "under_60s"), (59.0, False, "correctness_passed")],
)
def test_gate_fails_closed(wall: float, correct: bool, failed_key: str, tmp_path: Path) -> None:
    builder = _load()
    pointer, revision = _fixture(tmp_path, wall=wall, correct=correct)
    result = builder.build_benchmark_result(
        output_root=tmp_path, guard_manifest_path=pointer, expected_revision=revision
    )
    assert result[failed_key] is False
    assert result["single_day_gate_passed"] is False
    assert result["human_review_required"] is False
    assert not (tmp_path / "single_day_review_package.json").exists()


def test_result_rejects_old_consensus_fields() -> None:
    builder = _load()
    with pytest.raises(ValueError, match="forbidden"):
        builder.reject_legacy_result_fields({"scorer_cdfs": {}})


def test_result_validates_arrow_day_pack_metadata(tmp_path: Path) -> None:
    builder = _load()
    pointer, revision = _fixture(tmp_path)
    old_pack = tmp_path / "daily_supports/date=2026-04-22/day_pack.json"
    arrow_pack = old_pack.with_suffix(".arrow")
    schema = pa.schema(
        (("values", pa.float64()), ("weights", pa.float64())),
        metadata={
            b"day_pack_metadata": json.dumps(
                {"parameter_groups": list(PARAMETER_GROUP_IDS)}
            ).encode(),
        },
    )
    with pa.OSFile(str(arrow_pack), "wb") as sink:
        with pa_ipc.new_file(sink, schema):
            pass
    old_pack.unlink()
    digest = hashlib.sha256(arrow_pack.read_bytes()).hexdigest()
    _write(
        tmp_path / "daily_supports/manifest.json",
        {"files": [{"path": str(arrow_pack), "sha256": digest}]},
    )

    result = builder.build_benchmark_result(
        output_root=tmp_path,
        guard_manifest_path=pointer,
        expected_revision=revision,
    )

    assert result["complete_business_run"] is True
    assert result["correctness_passed"] is True
    assert result["single_day_gate_passed"] is True
