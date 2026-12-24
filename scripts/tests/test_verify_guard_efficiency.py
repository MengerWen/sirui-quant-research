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
    memory_peak_bytes: int = 18_275_921_920,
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
            "memory_peak_bytes": memory_peak_bytes,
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


def test_step4a_copy_amplification_oom_projection_blocked() -> None:
    guard = _guard_payload(
        wall_seconds=959.4,
        cpu_usage_seconds=959.4 * 8.0,
        cpu_system_seconds=600.0,
        average_effective_cores=8.0,
    )
    guard["resource_usage"]["memory_peak_bytes"] = 34_668_838_912
    rep = vge.verify_guard_efficiency(
        guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=3600.0,
        has_stage_checkpoint=True,
        watch_max_hours=4.0,
        gate_memory_units=117.0,
        full_memory_units=425.0,
    )
    assert rep["passed"] is False
    assert "projected_memory_peak_exceeded" in _codes(rep)
    assert rep["metrics"]["projected_memory_peak_bytes"] > 85.0 * (1024.0 ** 3)


def test_swap_and_cgroup_oom_events_blocked() -> None:
    guard = _guard_payload(
        wall_seconds=200.0,
        cpu_usage_seconds=1600.0,
        cpu_system_seconds=100.0,
        average_effective_cores=8.0,
    )
    guard["resource_usage"]["swap_peak_bytes"] = 4096
    guard["scope"] = {"events_delta": {"max": 1, "oom": 0, "oom_kill": 1, "oom_group_kill": 0}}
    rep = vge.verify_guard_efficiency(
        guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1200.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
    )
    assert rep["passed"] is False
    codes = _codes(rep)
    assert "swap_peak_nonzero" in codes
    assert "cgroup_oom_or_max_event" in codes
    assert any("sirui-dev mem -- <$PY>" in d for d in rep["recommended_diagnostics"])


def test_bounded_io_load_deduction_and_excessive_serial_io_guard() -> None:
    # 串行 I/O 占 25%（<= 35%），扣除后纯计算有效核 = (1100 - 50) / (200 - 50) = 7.0 >= 6.0，放行
    ok_guard = _guard_payload(
        wall_seconds=200.0,
        cpu_usage_seconds=1100.0,
        cpu_system_seconds=80.0,
        average_effective_cores=5.5,
    )
    rep_ok = vge.verify_guard_efficiency(
        ok_guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        io_load_seconds=50.0,
    )
    assert rep_ok["passed"] is True, rep_ok
    assert rep_ok["metrics"]["compute_effective_cores"] == 7.0

    # 串行 I/O 占 50%（> 35%），即使纯计算阶段高核数也须拦截
    bad_guard = _guard_payload(
        wall_seconds=200.0,
        cpu_usage_seconds=1000.0,
        cpu_system_seconds=80.0,
        average_effective_cores=5.0,
    )
    rep_bad = vge.verify_guard_efficiency(
        bad_guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        io_load_seconds=100.0,
    )
    assert rep_bad["passed"] is False
    assert "excessive_serial_io_share" in _codes(rep_bad)
    assert any("chronon-aid record" in d for d in rep_bad["recommended_diagnostics"])


def test_step4a_to_4b_memory_extrapolation_and_diagnostics_bridge() -> None:
    guard = _guard_payload(
        wall_seconds=959.4,
        cpu_usage_seconds=3938.62,
        cpu_system_seconds=1565.44,
        average_effective_cores=4.11,
        memory_peak_bytes=int(32.3 * (1024 ** 3)),
    )
    rep = vge.verify_guard_efficiency(
        guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=12600.0,
        has_stage_checkpoint=True,
        watch_max_hours=8.0,
        gate_memory_units=117.0,
        full_memory_units=425.0,
        runtime_kind="python_mixed",
    )
    assert rep["passed"] is False
    codes = _codes(rep)
    assert "projected_memory_peak_exceeded" in codes
    assert "low_effective_cores" in codes
    assert "high_kernel_sys_ratio" in codes
    diags = rep["recommended_diagnostics"]
    assert any("chronon-aid record" in d and "chronon-aid analyze" in d for d in diags)
    assert any("sirui-dev mem -- <$PY>" in d for d in diags)
    assert rep["metrics"]["projected_peak_memory_gib"] > 110.0

    # 纯 C++ 内存外推超限推荐 sirui-dev tcmalloc
    rep_cpp = vge.verify_guard_efficiency(
        _guard_payload(
            wall_seconds=300.0,
            cpu_usage_seconds=3600.0,
            cpu_system_seconds=150.0,
            average_effective_cores=12.0,
            memory_peak_bytes=int(30.0 * (1024 ** 3)),
        ),
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        gate_memory_units=10.0,
        full_memory_units=30.0,
        runtime_kind="pure_cpp",
    )
    assert rep_cpp["passed"] is False
    assert "projected_memory_peak_exceeded" in _codes(rep_cpp)
    assert rep_cpp["recommended_diagnostics"] == [
        "~/.local/bin/sirui-dev tcmalloc -- <cpp_bin> <small_sample_args>"
    ]

    # 安全内存外推放行且 recommended_diagnostics 为空
    rep_safe = vge.verify_guard_efficiency(
        _guard_payload(
            wall_seconds=300.0,
            cpu_usage_seconds=3600.0,
            cpu_system_seconds=150.0,
            average_effective_cores=12.0,
            memory_peak_bytes=int(15.0 * (1024 ** 3)),
        ),
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        gate_memory_units=117.0,
        full_memory_units=425.0,
    )
    assert rep_safe["passed"] is True, rep_safe
    assert rep_safe["recommended_diagnostics"] == []


def test_streaming_bounded_and_two_point_memory_slope() -> None:
    gib = 1024.0 ** 3
    stream_guard = _guard_payload(
        wall_seconds=200.0,
        cpu_usage_seconds=2400.0,
        cpu_system_seconds=100.0,
        average_effective_cores=12.0,
        memory_peak_bytes=int(8.0 * gib),
    )
    # streaming_bounded 不做 8 GiB * 308/3 = 821 GiB 假线性放大
    rep_stream = vge.verify_guard_efficiency(
        stream_guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        gate_memory_units=3.0,
        full_memory_units=308.0,
        memory_scaling="streaming_bounded",
    )
    assert rep_stream["passed"] is True, rep_stream
    assert rep_stream["metrics"]["memory_scaling"] == "streaming_bounded"
    assert rep_stream["metrics"]["memory_scale_factor"] == 1.0
    assert rep_stream["metrics"]["memory_marginal_bytes_per_unit"] == 0.0
    assert abs(rep_stream["metrics"]["projected_peak_memory_gib"] - 8.0) < 0.01

    # 两点实测平坦（8 GiB @ 3, 8 GiB @ 9 -> 斜率 0）放行
    rep_flat = vge.verify_guard_efficiency(
        stream_guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        gate_memory_units=3.0,
        full_memory_units=308.0,
        second_gate_memory_bytes=8.0 * gib,
        second_gate_memory_units=9.0,
    )
    assert rep_flat["passed"] is True, rep_flat
    assert rep_flat["metrics"]["memory_marginal_bytes_per_unit"] == 0.0
    assert abs(rep_flat["metrics"]["projected_peak_memory_gib"] - 8.0) < 0.01

    # 两点实测线性增长（8 GiB @ 3, 14 GiB @ 9 -> 斜率 1 GiB/unit -> 308 单位外推 313 GiB）拦截
    rep_grow = vge.verify_guard_efficiency(
        stream_guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        gate_memory_units=3.0,
        full_memory_units=308.0,
        second_gate_memory_bytes=14.0 * gib,
        second_gate_memory_units=9.0,
    )
    assert rep_grow["passed"] is False
    assert "projected_memory_peak_exceeded" in _codes(rep_grow)
    assert abs(rep_grow["metrics"]["projected_peak_memory_gib"] - 313.0) < 0.5


def test_wall_target_met_moves_efficiency_to_advisories_and_pure_cpp_native_only() -> None:
    fast_cpp_guard = _guard_payload(
        wall_seconds=120.0,
        cpu_usage_seconds=360.0,
        cpu_system_seconds=120.0,
        average_effective_cores=3.0,
        memory_peak_bytes=int(4.0 * (1024 ** 3)),
    )
    rep_fast = vge.verify_guard_efficiency(
        fast_cpp_guard,
        workers=2,
        threads_per_worker=2,
        projected_full_wall_seconds=1200.0,
        target_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        runtime_kind="pure_cpp",
    )
    assert rep_fast["passed"] is True, rep_fast
    assert rep_fast["violations"] == []
    assert rep_fast["metrics"]["wall_target_met"] is True
    adv_codes = {a["code"] for a in rep_fast["advisories"]}
    assert "low_effective_cores" in adv_codes
    assert "high_kernel_sys_ratio" in adv_codes
    assert any("chronon-aid record --native-only" in d for d in rep_fast["recommended_diagnostics"])

    # 墙钟未达标（1900 > 1800）仍按阻断处理，且 pure_cpp 推荐 --native-only
    rep_slow = vge.verify_guard_efficiency(
        fast_cpp_guard,
        workers=2,
        threads_per_worker=2,
        projected_full_wall_seconds=1900.0,
        target_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        runtime_kind="pure_cpp",
    )
    assert rep_slow["passed"] is False
    assert rep_slow["metrics"]["wall_target_met"] is False
    assert "low_effective_cores" in _codes(rep_slow)
    assert "high_kernel_sys_ratio" in _codes(rep_slow)
    assert any("chronon-aid record --native-only" in d for d in rep_slow["recommended_diagnostics"])


def test_diagnostic_policy_distinguishes_literal_config_vs_blackbox_perf(tmp_path: Path) -> None:
    # 仅字面配置错误（超核数参数/缺断点/监听过短）无需先录火焰图
    ok_metrics = _guard_payload(
        wall_seconds=180.0,
        cpu_usage_seconds=2160.0,
        cpu_system_seconds=100.0,
        average_effective_cores=12.0,
    )
    rep_literal = vge.verify_guard_efficiency(
        ok_metrics,
        workers=1,
        threads_per_worker=24,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=False,
        watch_max_hours=0.5,
    )
    assert rep_literal["passed"] is False
    assert rep_literal["schema_version"] == "sirui-guard-efficiency-v1"
    assert rep_literal["diagnostic_policy"]["profile_required_before_second_retry"] is False

    # 黑盒性能/内存违规要求第 2 次改动前必须有真实剖析证据
    bad_perf = _guard_payload(
        wall_seconds=180.0,
        cpu_usage_seconds=540.0,
        cpu_system_seconds=80.0,
        average_effective_cores=3.0,
    )
    rep_perf = vge.verify_guard_efficiency(
        bad_perf,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
    )
    assert rep_perf["passed"] is False
    assert rep_perf["diagnostic_policy"]["profile_required_before_second_retry"] is True

    # CLI --out-json 原子写出准入回执
    g_path = tmp_path / "guard.json"
    out_path = tmp_path / "admission.json"
    g_path.write_text(json.dumps(ok_metrics), encoding="utf-8")
    rc = vge.main([
        "--guard-json", str(g_path),
        "--workers", "4",
        "--threads-per-worker", "4",
        "--projected-full-wall-seconds", "1800",
        "--has-stage-checkpoint",
        "--watch-max-hours", "2.0",
        "--out-json", str(out_path),
    ])
    assert rc == 0
    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert saved["schema_version"] == "sirui-guard-efficiency-v1"
    assert saved["passed"] is True


def test_cgroup_memory_stat_component_admission_and_reader(tmp_path: Path) -> None:
    cg_dir = tmp_path / "cgroup"
    cg_dir.mkdir()
    (cg_dir / "memory.stat").write_text("anon 12884901888\nshmem 6442450944\nfile 2147483648\n", encoding="utf-8")
    (cg_dir / "memory.peak").write_text("21474836480\n", encoding="utf-8")
    stat = vge.read_linux_cgroup_memory_stat(cgroup_dir=cg_dir)
    assert stat["available"] is True
    assert stat["shmem_bytes"] == 6 * 1024 ** 3
    assert stat["anon_bytes"] == 12 * 1024 ** 3
    assert stat["file_bytes"] == 2 * 1024 ** 3

    adm_pass = vge.evaluate_cgroup_component_memory_admission(
        6 * 1024 ** 3, 12 * 1024 ** 3, gate_days=117, full_days=425, limit_gib=85.0,
    )
    assert adm_pass["passed"] is True
    assert adm_pass["projected_total_gib"] == round(6.0 * (425.0 / 117.0) + 12.0, 4)

    guard = _guard_payload(
        wall_seconds=180.0,
        cpu_usage_seconds=1800.0,
        cpu_system_seconds=100.0,
        average_effective_cores=10.0,
        memory_peak_bytes=20 * 1024 ** 3,
    )
    rep_ok = vge.verify_guard_efficiency(
        guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        memory_scaling="cgroup_component",
        gate_memory_units=117.0,
        full_memory_units=425.0,
        cgroup_shmem_bytes=6 * 1024 ** 3,
        cgroup_peak_anon_bytes=12 * 1024 ** 3,
    )
    assert rep_ok["passed"] is True
    assert rep_ok["metrics"]["cgroup_component_admission"]["passed"] is True

    rep_fail = vge.verify_guard_efficiency(
        guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        memory_scaling="cgroup_component",
        gate_memory_units=117.0,
        full_memory_units=425.0,
        cgroup_shmem_bytes=22 * 1024 ** 3,
        cgroup_peak_anon_bytes=12 * 1024 ** 3,
    )
    assert rep_fail["passed"] is False
    assert "projected_memory_peak_exceeded" in _codes(rep_fail)


def test_b1_cgroup_sampler_and_two_phase_private_scaling_catches_underestimation() -> None:
    import time as _time

    gib = 1024 ** 3
    # 1) 私有常驻内存随天数线性放大：naive 公式算出 15*(425/117)+17=71.49 GiB (<=85G 假绿)，
    #    两阶段公式算出 15*(425/117)+10*(425/117)+2+5=97.81 GiB (>85G 正确拦截)
    naive = vge.evaluate_cgroup_component_memory_admission(
        15 * gib, 17 * gib, gate_days=117, full_days=425, limit_gib=85.0,
    )
    assert naive["passed"] is True
    assert naive["phase_decomposition_applied"] is False
    two_phase_fail = vge.evaluate_cgroup_component_memory_admission(
        15 * gib,
        17 * gib,
        gate_days=117,
        full_days=425,
        limit_gib=85.0,
        baseline_anon_bytes=2 * gib,
        resident_panel_anon_delta_bytes=10 * gib,
        fit_transient_anon_bytes=5 * gib,
        ledger_baseline_anon_bytes=2 * gib,
        ledger_phase_anon_delta_bytes=1 * gib,
        gate_eval_days=117,
        full_oof_days=308,
        signal_sets_k=3,
    )
    assert two_phase_fail["passed"] is False
    assert two_phase_fail["phase_decomposition_applied"] is True
    assert two_phase_fail["dominant_phase"] == "load_fit"
    assert two_phase_fail["projected_load_fit_gib"] > 85.0

    # 2) 仅在 worker 池存续短窗口内出现的 shmem/anon 峰值须被后台采样线程捕获
    state = {"shmem": 2 * gib, "anon": 2 * gib, "peak": 4 * gib}

    def _fake_reader() -> dict[str, object]:
        return {
            "available": True,
            "shmem_bytes": state["shmem"],
            "anon_bytes": state["anon"],
            "memory_peak_bytes": state["peak"],
        }

    with vge.CgroupMemorySampler(interval_s=0.02, reader_fn=_fake_reader) as sampler:
        sampler.set_phase("load_attach")
        state["shmem"] = 8 * gib
        state["anon"] = 10 * gib
        state["peak"] = 18 * gib
        sampler.record_post_attach("XSHG_post_attach")
        sampler.set_phase("fold_fit")
        # 模拟 worker 池存活短暂窗口内 aux SHM + 4 workers 瞬时飙升，退出前跌回低位
        state["shmem"] = 18 * gib
        state["anon"] = 24 * gib
        state["peak"] = 42 * gib
        _time.sleep(0.10)
        state["shmem"] = 8 * gib
        state["anon"] = 10 * gib
        sampler.sample("after_pool_exit")
        sampler.set_phase("ledger_curves")
        state["anon"] = 11 * gib
        _time.sleep(0.06)

    sm = sampler.summary()
    assert sm["available"] is True
    assert sm["peak_shmem_bytes"] == 18 * gib
    assert sm["peak_anon_bytes"] == 24 * gib
    assert sm["baseline_anon_bytes"] == 2 * gib
    assert sm["resident_panel_anon_delta_bytes"] == 8 * gib
    assert sm["fit_transient_anon_bytes"] == 14 * gib
    guard = _guard_payload(
        wall_seconds=180.0,
        cpu_usage_seconds=1800.0,
        cpu_system_seconds=100.0,
        average_effective_cores=10.0,
        memory_peak_bytes=42 * gib,
    )
    guard["resource_usage"]["memory_stat"] = sm
    rep_spike = vge.verify_guard_efficiency(
        guard,
        workers=4,
        threads_per_worker=4,
        projected_full_wall_seconds=1800.0,
        has_stage_checkpoint=True,
        watch_max_hours=2.0,
        memory_scaling="cgroup_component",
        gate_memory_units=117.0,
        full_memory_units=425.0,
    )
    assert rep_spike["passed"] is False
    assert "projected_memory_peak_exceeded" in _codes(rep_spike)

    # 3) 账簿阶段 anon 增量按 (308/117)*k 放大超限须被拦下
    led_fail = vge.evaluate_cgroup_component_memory_admission(
        4 * gib,
        12 * gib,
        gate_days=117,
        full_days=425,
        limit_gib=85.0,
        baseline_anon_bytes=2 * gib,
        resident_panel_anon_delta_bytes=2 * gib,
        fit_transient_anon_bytes=2 * gib,
        ledger_baseline_anon_bytes=4 * gib,
        ledger_phase_anon_delta_bytes=12 * gib,
        gate_eval_days=117,
        full_oof_days=308,
        signal_sets_k=3,
    )
    assert led_fail["passed"] is False
    assert led_fail["dominant_phase"] == "ledger_curves"
    assert led_fail["projected_ledger_gib"] > 85.0
