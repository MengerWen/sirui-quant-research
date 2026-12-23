"""verify_guard_efficiency.py 的事故反例与合规放行回归测试。"""

from __future__ import annotations

import json
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import verify_guard_efficiency as vge  # noqa: E402


def _guard_payload(
    *,
    wall_seconds: float,
    cpu_usage_seconds: float,
    cpu_system_seconds: float,
    cpu_throttled_seconds: float = 0.0,
    average_effective_cores: float | None = None,
) -> dict:
    avg_c = (
        average_effective_cores
        if average_effective_cores is not None
        else cpu_usage_seconds / max(wall_seconds, 1e-9)
    )
    return {
        "business_command_timing": {"active_wall_seconds": wall_seconds},
        "resource_usage": {
            "wall_seconds": wall_seconds,
            "cpu_usage_seconds": cpu_usage_seconds,
            "cpu_system_seconds": cpu_system_seconds,
            "cpu_throttled_seconds": cpu_throttled_seconds,
            "average_effective_cores": avg_c,
            "memory_peak_bytes": 18_275_921_920,
            "swap_peak_bytes": 0,
        },
    }


def _codes(report: dict) -> set[str]:
    return {v["code"] for v in report["violations"]}


def test_wenjie_step4a_incident_blocked_on_cores_and_sys() -> None:
    guard = _guard_payload(
        wall_seconds=3053.46,
        cpu_usage_seconds=6932.58,
        cpu_system_seconds=2318.47,
        average_effective_cores=2.27,
    )
    rep = vge.verify_guard_efficiency(
        guard,
        workers=1,
        threads_per_worker=16,
        projected_full_wall_seconds=3053.46,
        has_stage_checkpoint=False,
        watch_max_hours=2.0,
    )
    assert rep["passed"] is False
    codes = _codes(rep)
    assert "low_effective_cores" in codes
    assert "high_kernel_sys_ratio" in codes
    assert "missing_stage_checkpoint" in codes
    assert "insufficient_watcher_headroom" not in codes


def test_wangly_single_core_incident_blocked() -> None:
    guard = _guard_payload(
        wall_seconds=2020.96,
        cpu_usage_seconds=2020.96,
        cpu_system_seconds=80.0,
        average_effective_cores=1.00,
    )
    rep = vge.verify_guard_efficiency(
        guard,
        workers=1,
        threads_per_worker=1,
        projected_full_wall_seconds=2800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
    )
    assert rep["passed"] is False
    assert "low_effective_cores" in _codes(rep)
    assert "high_kernel_sys_ratio" not in _codes(rep)


def test_oversubscribed_24_threads_blocked() -> None:
    guard = _guard_payload(
        wall_seconds=300.0,
        cpu_usage_seconds=3600.0,
        cpu_system_seconds=180.0,
        average_effective_cores=12.0,
    )
    rep = vge.verify_guard_efficiency(
        guard,
        workers=1,
        threads_per_worker=24,
        projected_full_wall_seconds=1200.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
    )
    assert rep["passed"] is False
    assert "core_quota_oversubscribed" in _codes(rep)


def test_nonlinear_extrapolation_missing_ckpt_and_short_watcher_blocked() -> None:
    guard = _guard_payload(
        wall_seconds=170.0,
        cpu_usage_seconds=1700.0,
        cpu_system_seconds=100.0,
        average_effective_cores=10.0,
    )
    # 扩展折总训练日数与期限组数带来约 108x 工作量（非线性工期约 18,360s = 5.1h）
    rep = vge.verify_guard_efficiency(
        guard,
        workers=4,
        threads_per_worker=4,
        gate_train_units=30.0,
        full_train_units=1080.0,
        gate_horizons=1,
        full_horizons=3,
        reported_projected_seconds=5859.4,
        has_stage_checkpoint=False,
        watch_max_hours=2.0,
    )
    assert rep["passed"] is False
    codes = _codes(rep)
    assert "underestimated_nonlinear_fold_scaling" in codes
    assert "missing_stage_checkpoint" in codes
    assert "insufficient_watcher_headroom" in codes


def test_min_safe_float64_eps_blocks_sub_ulp_1e9() -> None:
    safe_eps = vge.min_safe_float64_eps(1e8)
    assert safe_eps > 1e-7
    assert safe_eps > 1e-9
    assert safe_eps < 1e-6


def test_compliant_4x4_and_exemptions_pass(tmp_path: Path) -> None:
    ok_guard = _guard_payload(
        wall_seconds=180.0,
        cpu_usage_seconds=2232.0,
        cpu_system_seconds=133.92,
        average_effective_cores=12.4,
    )
    rep_ok = vge.verify_guard_efficiency(
        ok_guard,
        mode="pure_cpu",
        workers=4,
        threads_per_worker=4,
        gate_train_units=30.0,
        full_train_units=300.0,
        gate_horizons=1,
        full_horizons=2,
        reported_projected_seconds=3400.0,
        has_stage_checkpoint=True,
        watch_max_hours=3.0,
    )
    assert rep_ok["passed"] is True, rep_ok

    # doris_io 低 CPU 核数零误杀
    io_guard = _guard_payload(
        wall_seconds=600.0,
        cpu_usage_seconds=900.0,
        cpu_system_seconds=60.0,
        average_effective_cores=1.5,
    )
    rep_io = vge.verify_guard_efficiency(
        io_guard,
        mode="doris_io",
        workers=2,
        threads_per_worker=4,
        projected_full_wall_seconds=3600.0,
        has_stage_checkpoint=True,
        watch_max_hours=4.0,
    )
    assert rep_io["passed"] is True, rep_io

    # <15 分钟短任务低核数零误杀
    short_guard = _guard_payload(
        wall_seconds=120.0,
        cpu_usage_seconds=120.0,
        cpu_system_seconds=10.0,
        average_effective_cores=1.0,
    )
    rep_short = vge.verify_guard_efficiency(
        short_guard,
        mode="pure_cpu",
        workers=1,
        threads_per_worker=1,
        projected_full_wall_seconds=600.0,
    )
    assert rep_short["passed"] is True, rep_short

    # CLI 退出码验证
    g_path = tmp_path / "guard.json"
    g_path.write_text(json.dumps(ok_guard), encoding="utf-8")
    assert vge.main([
        "--guard-json", str(g_path),
        "--workers", "4",
        "--threads-per-worker", "4",
        "--projected-full-wall-seconds", "1800",
        "--has-stage-checkpoint",
        "--watch-max-hours", "2.0",
    ]) == 0
    bad_path = tmp_path / "guard_bad.json"
    bad_path.write_text(json.dumps(_guard_payload(
        wall_seconds=1000.0,
        cpu_usage_seconds=1000.0,
        cpu_system_seconds=300.0,
        average_effective_cores=1.0,
    )), encoding="utf-8")
    assert vge.main([
        "--guard-json", str(bad_path),
        "--workers", "1",
        "--threads-per-worker", "24",
        "--projected-full-wall-seconds", "1800",
    ]) == 2
