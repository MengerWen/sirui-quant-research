#!/usr/bin/env python3
"""验证 run_guarded.py 回执的 16 核效率、非线性工期外推、断点与监听裕度。"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import threading
from typing import Any, Mapping


_BLACKBOX_PERF_CODES = frozenset({
    "low_effective_cores",
    "high_kernel_sys_ratio",
    "excessive_serial_io_share",
    "cpu_throttle_excessive",
    "memory_peak_exceeded",
    "projected_memory_peak_exceeded",
    "swap_peak_nonzero",
    "cgroup_oom_or_max_event",
})


def min_safe_float64_eps(max_abs_scale: float, min_ulp_mult: float = 8.0) -> float:
    """返回指定量级 float64 金额/权益下安全的非负容差下界。"""
    scale = abs(float(max_abs_scale))
    mult = float(min_ulp_mult)
    if not (math.isfinite(scale) and scale > 0.0):
        raise ValueError(f"max_abs_scale 必须为正有限数，收到: {max_abs_scale!r}")
    if not (math.isfinite(mult) and mult > 0.0):
        raise ValueError(f"min_ulp_mult 必须为正有限数，收到: {min_ulp_mult!r}")
    return math.ulp(scale) * mult


def _parse_kv_int_file(path: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        parts = raw_line.strip().split()
        if len(parts) == 2:
            try:
                out[parts[0]] = int(parts[1])
            except ValueError:
                continue
    return out


def read_linux_cgroup_memory_stat(
    cgroup_dir: str | Path | None = None,
    *,
    proc_cgroup_path: str | Path = "/proc/self/cgroup",
    cgroup_root: str | Path = "/sys/fs/cgroup",
) -> dict[str, Any]:
    """读取 Linux cgroup v2 `memory.stat`（shmem / anon / file）及可选 memory.peak/current。"""
    if cgroup_dir is None and not sys.platform.startswith("linux"):
        return {
            "available": False,
            "platform": sys.platform,
            "cgroup_path": None,
            "shmem_bytes": None,
            "anon_bytes": None,
            "file_bytes": None,
            "memory_peak_bytes": None,
            "memory_current_bytes": None,
        }
    cg_path: Path | None = Path(cgroup_dir) if cgroup_dir is not None else None
    if cg_path is None:
        pcg = Path(proc_cgroup_path)
        if not pcg.is_file():
            return {
                "available": False,
                "platform": sys.platform,
                "cgroup_path": None,
                "shmem_bytes": None,
                "anon_bytes": None,
                "file_bytes": None,
                "memory_peak_bytes": None,
                "memory_current_bytes": None,
            }
        rel = ""
        for line in pcg.read_text(encoding="utf-8").splitlines():
            if line.startswith("0::"):
                rel = line[3:].strip()
                break
        cg_path = Path(cgroup_root) / rel.lstrip("/")
    stat_file = cg_path / "memory.stat"
    if not stat_file.is_file():
        return {
            "available": False,
            "platform": sys.platform,
            "cgroup_path": str(cg_path),
            "shmem_bytes": None,
            "anon_bytes": None,
            "file_bytes": None,
            "memory_peak_bytes": None,
            "memory_current_bytes": None,
        }
    kv = _parse_kv_int_file(stat_file)

    def _read_opt_int(p: Path) -> int | None:
        if not p.is_file():
            return None
        txt = p.read_text(encoding="utf-8").strip()
        try:
            return int(txt)
        except ValueError:
            return None

    return {
        "available": True,
        "platform": sys.platform,
        "cgroup_path": str(cg_path),
        "shmem_bytes": int(kv.get("shmem", 0)),
        "anon_bytes": int(kv.get("anon", 0)),
        "file_bytes": int(kv.get("file", 0)),
        "memory_peak_bytes": _read_opt_int(cg_path / "memory.peak"),
        "memory_current_bytes": _read_opt_int(cg_path / "memory.current"),
    }


class CgroupMemorySampler:
    """后台守护线程持续采样 Linux cgroup v2 `memory.stat` 与 `memory.peak`，覆盖加载、拟合进程池与账簿扫描全期。"""

    def __init__(
        self,
        *,
        interval_s: float = 0.5,
        cgroup_dir: str | Path | None = None,
        reader_fn: Any = None,
    ) -> None:
        self._interval_s = max(0.01, float(interval_s))
        self._cgroup_dir = cgroup_dir
        self._reader_fn = reader_fn
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._phase = "init"
        self._available = False
        self._samples_count = 0
        self._peak_shmem = 0
        self._peak_anon = 0
        self._peak_mem = 0
        self._baseline_anon: int | None = None
        self._resident_panel_anon_delta = 0
        self._phase_post_attach_anon: int | None = None
        self._fit_transient_anon = 0
        self._ledger_baseline_anon: int | None = None
        self._ledger_phase_anon_delta = 0
        self._last_anon: int | None = None

    def _read_stat(self) -> dict[str, Any]:
        if self._reader_fn is not None:
            return dict(self._reader_fn())
        return read_linux_cgroup_memory_stat(cgroup_dir=self._cgroup_dir)

    def _record_unlocked(self, st: Mapping[str, Any]) -> None:
        self._samples_count += 1
        if not bool(st.get("available")):
            return
        self._available = True
        sh = max(0, int(st.get("shmem_bytes") or 0))
        an = max(0, int(st.get("anon_bytes") or 0))
        mp = max(0, int(st.get("memory_peak_bytes") or 0))
        self._last_anon = an
        self._peak_shmem = max(self._peak_shmem, sh)
        self._peak_anon = max(self._peak_anon, an)
        self._peak_mem = max(self._peak_mem, mp, sh + an)
        if self._baseline_anon is None:
            self._baseline_anon = an
        if self._phase == "load_attach" and self._baseline_anon is not None:
            self._resident_panel_anon_delta = max(
                self._resident_panel_anon_delta, max(0, an - self._baseline_anon)
            )
        elif self._phase == "fold_fit":
            ref_an = self._phase_post_attach_anon if self._phase_post_attach_anon is not None else self._baseline_anon
            if ref_an is not None:
                self._fit_transient_anon = max(self._fit_transient_anon, max(0, an - ref_an))
        elif self._phase == "ledger_curves":
            if self._ledger_baseline_anon is None:
                self._ledger_baseline_anon = an
            self._ledger_phase_anon_delta = max(
                self._ledger_phase_anon_delta, max(0, an - self._ledger_baseline_anon)
            )

    def sample(self, _tag: str = "manual") -> dict[str, Any]:
        st = self._read_stat()
        with self._lock:
            self._record_unlocked(st)
        return st

    def set_phase(self, phase: str) -> None:
        st = self._read_stat()
        with self._lock:
            self._record_unlocked(st)
            self._phase = str(phase)
            if phase == "load_attach":
                self._phase_post_attach_anon = None
            elif phase == "fold_fit" and self._phase_post_attach_anon is None and self._last_anon is not None:
                self._phase_post_attach_anon = self._last_anon
            elif phase == "ledger_curves" and self._last_anon is not None:
                self._ledger_baseline_anon = self._last_anon

    def record_post_attach(self, _tag: str = "post_attach") -> None:
        st = self._read_stat()
        with self._lock:
            self._record_unlocked(st)
            if bool(st.get("available")) and self._last_anon is not None:
                self._phase_post_attach_anon = self._last_anon
                if self._baseline_anon is not None:
                    self._resident_panel_anon_delta = max(
                        self._resident_panel_anon_delta, max(0, self._last_anon - self._baseline_anon)
                    )

    def _run_loop(self) -> None:
        while not self._stop.wait(self._interval_s):
            try:
                st = self._read_stat()
                with self._lock:
                    self._record_unlocked(st)
            except Exception:
                continue

    def start(self) -> "CgroupMemorySampler":
        self.sample("start")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="cgroup-mem-sampler", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, self._interval_s * 3.0))
            self._thread = None
        try:
            self.sample("stop")
        except Exception:
            pass

    def __enter__(self) -> "CgroupMemorySampler":
        return self.start()

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.stop()

    def summary(self) -> dict[str, Any]:
        with self._lock:
            if not self._available:
                return {
                    "available": False,
                    "samples_count": int(self._samples_count),
                    "shmem_bytes": None,
                    "peak_shmem_bytes": None,
                    "peak_anon_bytes": None,
                    "memory_peak_bytes": None,
                    "baseline_anon_bytes": None,
                    "resident_panel_anon_delta_bytes": None,
                    "fit_transient_anon_bytes": None,
                    "ledger_baseline_anon_bytes": None,
                    "ledger_phase_anon_delta_bytes": None,
                }
            return {
                "available": True,
                "samples_count": int(self._samples_count),
                "shmem_bytes": int(self._peak_shmem),
                "peak_shmem_bytes": int(self._peak_shmem),
                "peak_anon_bytes": int(self._peak_anon),
                "memory_peak_bytes": int(self._peak_mem),
                "baseline_anon_bytes": int(self._baseline_anon or 0),
                "resident_panel_anon_delta_bytes": int(self._resident_panel_anon_delta),
                "fit_transient_anon_bytes": int(self._fit_transient_anon),
                "ledger_baseline_anon_bytes": int(
                    self._ledger_baseline_anon if self._ledger_baseline_anon is not None else (self._baseline_anon or 0)
                ),
                "ledger_phase_anon_delta_bytes": int(self._ledger_phase_anon_delta),
            }


def evaluate_cgroup_component_memory_admission(
    shmem_bytes: int | float,
    peak_anon_bytes: int | float,
    *,
    gate_days: int | float = 117,
    full_days: int | float = 425,
    limit_gib: float = 85.0,
    baseline_anon_bytes: int | float | None = None,
    resident_panel_anon_delta_bytes: int | float | None = None,
    fit_transient_anon_bytes: int | float | None = None,
    ledger_baseline_anon_bytes: int | float | None = None,
    ledger_phase_anon_delta_bytes: int | float | None = None,
    structural_ledger_ctx_bytes: int | float | None = None,
    gate_eval_days: int | float | None = None,
    full_oof_days: int | float = 308,
    signal_sets_k: int | float = 3,
) -> dict[str, Any]:
    """Linux cgroup memory.stat 分项准入（向后兼容原公式，提供阶段分项时按加载拟合/账簿两阶段取最大外推）。"""
    sh_b = float(shmem_bytes)
    an_b = float(peak_anon_bytes)
    g_d = float(gate_days)
    f_d = float(full_days)
    lim_g = float(limit_gib)
    if not (math.isfinite(sh_b) and sh_b >= 0.0):
        raise ValueError(f"shmem_bytes 必须为非负有限数，收到: {shmem_bytes!r}")
    if not (math.isfinite(an_b) and an_b >= 0.0):
        raise ValueError(f"peak_anon_bytes 必须为非负有限数，收到: {peak_anon_bytes!r}")
    if not (math.isfinite(g_d) and g_d > 0.0):
        raise ValueError(f"gate_days 必须为正有限数，收到: {gate_days!r}")
    if not (math.isfinite(f_d) and f_d > 0.0):
        raise ValueError(f"full_days 必须为正有限数，收到: {full_days!r}")
    if not (math.isfinite(lim_g) and lim_g > 0.0):
        raise ValueError(f"limit_gib 必须为正有限数，收到: {limit_gib!r}")

    gib_div = 1024.0 ** 3
    scale = f_d / g_d
    proj_shmem_b = sh_b * scale
    naive_total_b = proj_shmem_b + an_b
    phase_inputs = (
        baseline_anon_bytes,
        resident_panel_anon_delta_bytes,
        fit_transient_anon_bytes,
        ledger_baseline_anon_bytes,
        ledger_phase_anon_delta_bytes,
        structural_ledger_ctx_bytes,
    )
    phase_decomp = any(x is not None for x in phase_inputs)

    if phase_decomp:
        base_an = max(0.0, float(baseline_anon_bytes or 0.0))
        res_panel_an = max(0.0, float(resident_panel_anon_delta_bytes or 0.0))
        fit_trans_an = max(0.0, float(fit_transient_anon_bytes or 0.0))
        proj_load_fit_b = max(naive_total_b, proj_shmem_b + res_panel_an * scale + base_an + fit_trans_an)

        eff_eval_d = float(gate_eval_days) if (gate_eval_days is not None and float(gate_eval_days) > 0.0) else g_d
        r_oof = max(1.0, float(full_oof_days) / eff_eval_d)
        k_sets = max(1.0, float(signal_sets_k))
        led_base_an = max(
            0.0,
            float(ledger_baseline_anon_bytes if ledger_baseline_anon_bytes is not None else base_an),
        )
        led_delta_an = max(
            0.0,
            float(ledger_phase_anon_delta_bytes or 0.0),
            float(structural_ledger_ctx_bytes or 0.0),
        )
        proj_ledger_b = led_base_an + led_delta_an * r_oof * k_sets
        proj_total_b = max(proj_load_fit_b, proj_ledger_b)
        dominant_phase = "ledger_curves" if proj_ledger_b > proj_load_fit_b else "load_fit"
        formula = (
            "max(shmem*(full_days/gate_days) + res_panel_anon*(full_days/gate_days) + base_anon + fit_transient_anon, "
            "ledger_base_anon + max(ledger_delta_anon, structural_ctx)*(full_oof_days/gate_eval_days)*k) <= limit_gib"
        )
        schema_nm = "t0fp.wave4.cgroup_component_memory_admission.v2"
    else:
        proj_load_fit_b = naive_total_b
        proj_ledger_b = 0.0
        proj_total_b = naive_total_b
        dominant_phase = "naive_shmem_only"
        formula = "shmem * (full_days / gate_days) + peak_anon <= limit_gib"
        schema_nm = "t0fp.wave4.cgroup_component_memory_admission.v1"

    proj_total_gib = proj_total_b / gib_div
    lim_b = lim_g * gib_div
    return {
        "schema": schema_nm,
        "formula": formula,
        "phase_decomposition_applied": phase_decomp,
        "dominant_phase": dominant_phase,
        "shmem_bytes": int(round(sh_b)),
        "peak_anon_bytes": int(round(an_b)),
        "shmem_gib": round(sh_b / gib_div, 4),
        "peak_anon_gib": round(an_b / gib_div, 4),
        "baseline_anon_bytes": (None if baseline_anon_bytes is None else int(round(max(0.0, float(baseline_anon_bytes))))),
        "resident_panel_anon_delta_bytes": (
            None
            if resident_panel_anon_delta_bytes is None
            else int(round(max(0.0, float(resident_panel_anon_delta_bytes))))
        ),
        "fit_transient_anon_bytes": (
            None if fit_transient_anon_bytes is None else int(round(max(0.0, float(fit_transient_anon_bytes))))
        ),
        "ledger_baseline_anon_bytes": (
            None if ledger_baseline_anon_bytes is None else int(round(max(0.0, float(ledger_baseline_anon_bytes))))
        ),
        "ledger_phase_anon_delta_bytes": (
            None
            if ledger_phase_anon_delta_bytes is None
            else int(round(max(0.0, float(ledger_phase_anon_delta_bytes))))
        ),
        "structural_ledger_ctx_bytes": (
            None if structural_ledger_ctx_bytes is None else int(round(max(0.0, float(structural_ledger_ctx_bytes))))
        ),
        "gate_days": int(g_d) if g_d.is_integer() else g_d,
        "full_days": int(f_d) if f_d.is_integer() else f_d,
        "shmem_scale_factor": round(scale, 6),
        "projected_shmem_gib": round(proj_shmem_b / gib_div, 4),
        "projected_load_fit_gib": round(proj_load_fit_b / gib_div, 4),
        "projected_ledger_gib": round(proj_ledger_b / gib_div, 4),
        "projected_total_bytes": int(round(proj_total_b)),
        "projected_total_gib": round(proj_total_gib, 4),
        "limit_gib": lim_g,
        "headroom_gib": round(lim_g - proj_total_gib, 4),
        "passed": bool(proj_total_b <= lim_b),
    }


def _extract_guard_metrics(guard_data: Mapping[str, Any]) -> dict[str, float]:
    usage = guard_data.get("resource_usage")
    if not isinstance(usage, Mapping):
        raise ValueError("guard JSON 缺少 resource_usage 对象")
    timing = guard_data.get("business_command_timing")
    wall_raw = usage.get("wall_seconds")
    if wall_raw is None and isinstance(timing, Mapping):
        wall_raw = timing.get("active_wall_seconds")
    active_raw = timing.get("active_wall_seconds") if isinstance(timing, Mapping) else None
    wall_s = float(wall_raw or 0.0)
    active_wall_s = float(active_raw) if active_raw is not None else wall_s
    if wall_s <= 0.0 and active_wall_s > 0.0:
        wall_s = active_wall_s

    cpu_usage_s = float(usage.get("cpu_usage_seconds") or 0.0)
    cpu_system_s = float(usage.get("cpu_system_seconds") or 0.0)
    cpu_throttled_s = float(usage.get("cpu_throttled_seconds") or 0.0)
    avg_cores_raw = usage.get("average_effective_cores")
    if avg_cores_raw is not None:
        avg_cores = float(avg_cores_raw)
    elif wall_s > 0.0:
        avg_cores = cpu_usage_s / wall_s
    else:
        avg_cores = 0.0

    scope_obj = guard_data.get("scope")
    scope_delta = scope_obj.get("events_delta") if isinstance(scope_obj, Mapping) else None
    if not isinstance(scope_delta, Mapping):
        scope_delta = {}
    parent_obj = guard_data.get("parent_slice")
    parent_delta = parent_obj.get("events_delta") if isinstance(parent_obj, Mapping) else None
    if not isinstance(parent_delta, Mapping):
        parent_delta = {}

    memory_peak_bytes = max(
        float(usage.get("memory_peak_bytes") or 0.0),
        float(guard_data.get("scope_memory_peak_bytes") or 0.0),
    )

    return {
        "wall_seconds": wall_s,
        "active_wall_seconds": active_wall_s,
        "cpu_usage_seconds": cpu_usage_s,
        "cpu_system_seconds": cpu_system_s,
        "cpu_throttled_seconds": cpu_throttled_s,
        "average_effective_cores": avg_cores,
        "memory_peak_bytes": memory_peak_bytes,
        "swap_peak_bytes": float(usage.get("swap_peak_bytes") or 0.0),
        "scope_max_events": int(scope_delta.get("max") or 0),
        "scope_oom_events": int(
            (scope_delta.get("oom") or 0)
            + (scope_delta.get("oom_kill") or 0)
            + (scope_delta.get("oom_group_kill") or 0)
        ),
        "parent_oom_events": int(
            (parent_delta.get("oom") or 0)
            + (parent_delta.get("oom_kill") or 0)
            + (parent_delta.get("oom_group_kill") or 0)
        ),
    }


def verify_guard_efficiency(
    guard_data: Mapping[str, Any],
    *,
    mode: str = "pure_cpu",
    workers: int = 1,
    threads_per_worker: int = 1,
    max_cores_quota: int = 16,
    min_effective_cores: float = 6.0,
    max_sys_cpu_ratio: float = 0.22,
    max_throttle_ratio: float = 0.10,
    gate_train_units: float | None = None,
    full_train_units: float | None = None,
    gate_horizons: int = 1,
    full_horizons: int = 1,
    reported_projected_seconds: float | None = None,
    projected_full_wall_seconds: float | None = None,
    has_stage_checkpoint: bool | None = None,
    watch_max_hours: float | None = None,
    extrapolation_underest_factor: float = 1.5,
    max_memory_gib: float = 85.0,
    gate_memory_units: float | None = None,
    full_memory_units: float | None = None,
    fixed_memory_bytes: float = 0.0,
    io_load_seconds: float = 0.0,
    max_serial_io_wall_ratio: float = 0.35,
    runtime_kind: str = "python_mixed",
    memory_scaling: str = "resident_linear",
    second_gate_memory_bytes: float | None = None,
    second_gate_memory_units: float | None = None,
    cgroup_shmem_bytes: float | None = None,
    cgroup_peak_anon_bytes: float | None = None,
    target_wall_seconds: float | None = None,
) -> dict[str, Any]:
    """对 run_guarded.py 回执执行 6 道 fail-closed 硬件效率、内存准入与工程防呆检查。"""
    if mode not in ("pure_cpu", "doris_io"):
        raise ValueError(f"mode 仅支持 pure_cpu / doris_io，收到: {mode!r}")
    if runtime_kind not in ("python_mixed", "pure_cpp"):
        raise ValueError(f"runtime_kind 仅支持 python_mixed / pure_cpp，收到: {runtime_kind!r}")
    if memory_scaling not in ("resident_linear", "streaming_bounded", "cgroup_component"):
        raise ValueError(
            f"memory_scaling 仅支持 resident_linear / streaming_bounded / cgroup_component，收到: {memory_scaling!r}"
        )
    if float(io_load_seconds) < 0.0:
        raise ValueError(f"io_load_seconds 不能为负，收到: {io_load_seconds!r}")
    if not (math.isfinite(float(max_memory_gib)) and float(max_memory_gib) > 0.0):
        raise ValueError(f"max_memory_gib 必须为正有限数，收到: {max_memory_gib!r}")
    if (gate_memory_units is None) != (full_memory_units is None):
        raise ValueError("gate_memory_units 与 full_memory_units 必须同时提供或同时省略")
    if gate_memory_units is not None and full_memory_units is not None:
        if not (math.isfinite(float(gate_memory_units)) and float(gate_memory_units) > 0.0):
            raise ValueError(f"gate_memory_units 必须为正有限数，收到: {gate_memory_units!r}")
        if not (math.isfinite(float(full_memory_units)) and float(full_memory_units) > 0.0):
            raise ValueError(f"full_memory_units 必须为正有限数，收到: {full_memory_units!r}")
    if (second_gate_memory_bytes is None) != (second_gate_memory_units is None):
        raise ValueError(
            "second_gate_memory_bytes 与 second_gate_memory_units 必须同时提供或同时省略"
        )
    if second_gate_memory_bytes is not None and second_gate_memory_units is not None:
        if gate_memory_units is None or full_memory_units is None:
            raise ValueError("使用两点内存斜率外推时须同时提供 gate_memory_units 与 full_memory_units")
        if not (math.isfinite(float(second_gate_memory_bytes)) and float(second_gate_memory_bytes) > 0.0):
            raise ValueError(
                f"second_gate_memory_bytes 必须为正有限数，收到: {second_gate_memory_bytes!r}"
            )
        if not (math.isfinite(float(second_gate_memory_units)) and float(second_gate_memory_units) > 0.0):
            raise ValueError(
                f"second_gate_memory_units 必须为正有限数，收到: {second_gate_memory_units!r}"
            )
        if float(second_gate_memory_units) == float(gate_memory_units):
            raise ValueError("second_gate_memory_units 必须与 gate_memory_units 不同以计算两点斜率")
    if target_wall_seconds is not None:
        if not (math.isfinite(float(target_wall_seconds)) and float(target_wall_seconds) > 0.0):
            raise ValueError(f"target_wall_seconds 必须为正有限数，收到: {target_wall_seconds!r}")

    m = _extract_guard_metrics(guard_data)
    wall_s = m["wall_seconds"]
    cpu_usage_s = m["cpu_usage_seconds"]
    cpu_system_s = m["cpu_system_seconds"]
    cpu_throttled_s = m["cpu_throttled_seconds"]
    avg_cores = m["average_effective_cores"]

    cpu_diag_cmd = (
        "~/.local/bin/chronon-aid record --native-only -o /tmp/$USER-gate-prof.bin -- <cpp_bin> <small_sample_args> "
        "&& ~/.local/bin/chronon-aid analyze /tmp/$USER-gate-prof.bin --json --budget 4000"
        if runtime_kind == "pure_cpp"
        else (
            "~/.local/bin/chronon-aid record -o /tmp/$USER-gate-prof.bin -- <$PY> <script.py> <small_sample_args> "
            "&& ~/.local/bin/chronon-aid analyze /tmp/$USER-gate-prof.bin --json --budget 4000"
        )
    )
    mem_diag_cmd = (
        "~/.local/bin/sirui-dev tcmalloc -- <cpp_bin> <small_sample_args>"
        if runtime_kind == "pure_cpp"
        else "~/.local/bin/sirui-dev mem -- <$PY> <script.py> <small_sample_args>"
    )

    violations: list[dict[str, Any]] = []
    advisories: list[dict[str, Any]] = []
    recommended_diagnostics: list[str] = []

    def _add_diag(cmd: str) -> None:
        if cmd not in recommended_diagnostics:
            recommended_diagnostics.append(cmd)

    # 1. 账户 16 核配额与 CFS 限流检查
    requested_cores = int(workers) * int(threads_per_worker)
    if workers < 1 or threads_per_worker < 1:
        violations.append({
            "check": "quota_16_cores",
            "code": "invalid_parallel_config",
            "message": f"workers ({workers}) 与 threads_per_worker ({threads_per_worker}) 必须 >= 1",
        })
    elif requested_cores > int(max_cores_quota):
        violations.append({
            "check": "quota_16_cores",
            "code": "core_quota_oversubscribed",
            "message": (
                f"请求总核数 {workers}×{threads_per_worker}={requested_cores} "
                f"超过账户硬上限 {max_cores_quota}"
            ),
            "requested_cores": requested_cores,
            "max_cores_quota": int(max_cores_quota),
        })

    throttle_ratio = cpu_throttled_s / max(wall_s, 1.0)
    if throttle_ratio > float(max_throttle_ratio):
        _add_diag(cpu_diag_cmd)
        violations.append({
            "check": "quota_16_cores",
            "code": "cpu_throttle_excessive",
            "message": (
                f"CPU 限流占比 {throttle_ratio:.3f} 超过上限 {max_throttle_ratio:.3f}"
            ),
            "throttle_ratio": round(throttle_ratio, 6),
            "limit": float(max_throttle_ratio),
            "diagnostic_action": cpu_diag_cmd,
        })

    # 2. 扩展折非线性工作量外推检查
    workload_multiplier = 1.0
    if (gate_train_units is None) != (full_train_units is None):
        raise ValueError("gate_train_units 与 full_train_units 必须同时提供或同时省略")
    if gate_train_units is not None and full_train_units is not None:
        if gate_train_units <= 0.0 or full_train_units <= 0.0:
            raise ValueError("gate_train_units 与 full_train_units 必须 > 0")
        if gate_horizons < 1 or full_horizons < 1:
            raise ValueError("gate_horizons 与 full_horizons 必须 >= 1")
        workload_multiplier = (float(full_train_units) / float(gate_train_units)) * (
            float(full_horizons) / float(gate_horizons)
        )
        eff_projected_s = wall_s * workload_multiplier
    elif projected_full_wall_seconds is not None:
        eff_projected_s = float(projected_full_wall_seconds)
        if wall_s > 0.0:
            workload_multiplier = eff_projected_s / wall_s
    else:
        eff_projected_s = wall_s

    if reported_projected_seconds is not None and float(reported_projected_seconds) > 0.0:
        rep_s = float(reported_projected_seconds)
        if eff_projected_s > rep_s * float(extrapolation_underest_factor):
            violations.append({
                "check": "nonlinear_expanding_extrapolation",
                "code": "underestimated_nonlinear_fold_scaling",
                "message": (
                    f"自报工期 {rep_s:.1f}s 相对非线性外推 {eff_projected_s:.1f}s "
                    f"低估 {eff_projected_s / rep_s:.2f}×（超过阈值 {extrapolation_underest_factor:.2f}×）"
                ),
                "reported_projected_seconds": round(rep_s, 3),
                "nonlinear_projected_seconds": round(eff_projected_s, 3),
                "underestimation_factor": round(eff_projected_s / rep_s, 4),
            })

    # 3. 纯计算长任务有效核下界检查（支持扣除有界串行 I/O，doris_io 或 <15m 短任务显式豁免；墙钟达标降级为 advisory）
    wall_target_met = (
        target_wall_seconds is not None and eff_projected_s <= float(target_wall_seconds)
    )
    efficiency_bucket = advisories if wall_target_met else violations
    io_load_s = float(io_load_seconds)
    io_wall_ratio = (io_load_s / wall_s) if wall_s > 0.0 else 0.0
    compute_wall_s = max(0.0, wall_s - io_load_s)
    compute_cpu_s = max(0.0, cpu_usage_s - io_load_s)
    compute_effective_cores = (
        (compute_cpu_s / compute_wall_s)
        if (io_load_s > 0.0 and compute_wall_s >= 30.0)
        else avg_cores
    )
    if mode == "pure_cpu" and wall_s >= 45.0 and eff_projected_s >= 900.0:
        if io_load_s > 0.0 and io_wall_ratio > float(max_serial_io_wall_ratio):
            _add_diag(cpu_diag_cmd)
            efficiency_bucket.append({
                "check": "effective_cores_floor",
                "code": "excessive_serial_io_share",
                "message": (
                    f"串行 I/O 占比 {io_wall_ratio:.3f} ({io_load_s:.1f}s/{wall_s:.1f}s) "
                    f"超过上限 {max_serial_io_wall_ratio:.3f}"
                ),
                "io_wall_ratio": round(io_wall_ratio, 6),
                "max_serial_io_wall_ratio": float(max_serial_io_wall_ratio),
                "diagnostic_action": cpu_diag_cmd,
            })
        eff_cores_for_gate = (
            compute_effective_cores
            if (io_load_s > 0.0 and io_wall_ratio <= float(max_serial_io_wall_ratio))
            else avg_cores
        )
        if eff_cores_for_gate < float(min_effective_cores):
            _add_diag(cpu_diag_cmd)
            efficiency_bucket.append({
                "check": "effective_cores_floor",
                "code": "low_effective_cores",
                "message": (
                    f"纯计算长任务实测平均有效核 {eff_cores_for_gate:.2f} 低于下界 {min_effective_cores:.2f}"
                ),
                "average_effective_cores": round(avg_cores, 4),
                "compute_effective_cores": round(compute_effective_cores, 4),
                "min_effective_cores": float(min_effective_cores),
                "diagnostic_action": cpu_diag_cmd,
            })

    # 4. 内核态 sys CPU 占比上限检查（拦截缺页拷贝风暴与 OpenMP 忙等自旋；墙钟达标降级为 advisory）
    sys_cpu_ratio = (cpu_system_s / cpu_usage_s) if cpu_usage_s > 0.0 else 0.0
    if cpu_usage_s >= 45.0 and sys_cpu_ratio > float(max_sys_cpu_ratio):
        _add_diag(cpu_diag_cmd)
        _add_diag(mem_diag_cmd)
        efficiency_bucket.append({
            "check": "kernel_sys_thrash_ceiling",
            "code": "high_kernel_sys_ratio",
            "message": (
                f"内核态 CPU 占比 {sys_cpu_ratio:.3f} ({cpu_system_s:.1f}s/{cpu_usage_s:.1f}s) "
                f"超过上限 {max_sys_cpu_ratio:.3f}"
            ),
            "sys_cpu_ratio": round(sys_cpu_ratio, 6),
            "max_sys_cpu_ratio": float(max_sys_cpu_ratio),
            "diagnostic_action": cpu_diag_cmd,
        })

    # 5. 长任务阶段断点与远端监听超时裕度检查
    required_watch_s: float | None = None
    if eff_projected_s >= 900.0:
        if has_stage_checkpoint is not True:
            violations.append({
                "check": "checkpoint_and_watcher_headroom",
                "code": "missing_stage_checkpoint",
                "message": (
                    f"外推全期耗时 {eff_projected_s:.1f}s >= 900s，必须在重计算与下游接缝启用阶段断点"
                ),
                "projected_full_wall_seconds": round(eff_projected_s, 3),
                "has_stage_checkpoint": has_stage_checkpoint,
            })
        if watch_max_hours is not None:
            required_watch_s = max(1800.0, 2.0 * eff_projected_s)
            actual_watch_s = float(watch_max_hours) * 3600.0
            if actual_watch_s < required_watch_s:
                violations.append({
                    "check": "checkpoint_and_watcher_headroom",
                    "code": "insufficient_watcher_headroom",
                    "message": (
                        f"监听上限 {watch_max_hours:.2f}h ({actual_watch_s:.0f}s) "
                        f"低于所需安全下界 {required_watch_s / 3600.0:.2f}h ({required_watch_s:.0f}s)"
                    ),
                    "watch_max_hours": float(watch_max_hours),
                    "required_watch_hours": round(required_watch_s / 3600.0, 4),
                })

    # 6. 全 cgroup 峰值内存、swap 与 OOM/max 事件准入检查
    max_memory_bytes = float(max_memory_gib) * (1024.0 ** 3)
    peak_memory_gib = m["memory_peak_bytes"] / (1024.0 ** 3)
    memory_marginal_bytes_per_unit: float | None = None
    cgroup_component_admission: dict[str, Any] | None = None
    if memory_scaling == "streaming_bounded":
        memory_scale_factor = 1.0
        memory_marginal_bytes_per_unit = 0.0
        projected_memory_peak_bytes = m["memory_peak_bytes"]
    elif memory_scaling == "cgroup_component":
        usage_obj = guard_data.get("resource_usage") if isinstance(guard_data.get("resource_usage"), Mapping) else {}
        ms_obj = usage_obj.get("memory_stat") if isinstance(usage_obj.get("memory_stat"), Mapping) else {}
        eff_sh = (
            float(cgroup_shmem_bytes)
            if cgroup_shmem_bytes is not None
            else (
                float(ms_obj["shmem_bytes"])
                if ms_obj.get("shmem_bytes") is not None
                else (
                    float(ms_obj["peak_shmem_bytes"])
                    if ms_obj.get("peak_shmem_bytes") is not None
                    else (float(ms_obj["shmem"]) if ms_obj.get("shmem") is not None else None)
                )
            )
        )
        eff_an = (
            float(cgroup_peak_anon_bytes)
            if cgroup_peak_anon_bytes is not None
            else (
                float(ms_obj["peak_anon_bytes"])
                if ms_obj.get("peak_anon_bytes") is not None
                else (float(ms_obj["anon"]) if ms_obj.get("anon") is not None else None)
            )
        )
        if eff_sh is None or eff_an is None:
            raise ValueError(
                "memory_scaling='cgroup_component' 须提供 cgroup_shmem_bytes 与 cgroup_peak_anon_bytes（或在 resource_usage.memory_stat 中包含 shmem/anon）"
            )
        eff_gate_d = float(gate_memory_units) if gate_memory_units is not None else 117.0
        eff_full_d = float(full_memory_units) if full_memory_units is not None else 425.0
        cgroup_component_admission = evaluate_cgroup_component_memory_admission(
            eff_sh,
            eff_an,
            gate_days=eff_gate_d,
            full_days=eff_full_d,
            limit_gib=float(max_memory_gib),
            baseline_anon_bytes=ms_obj.get("baseline_anon_bytes"),
            resident_panel_anon_delta_bytes=ms_obj.get("resident_panel_anon_delta_bytes"),
            fit_transient_anon_bytes=ms_obj.get("fit_transient_anon_bytes"),
            ledger_baseline_anon_bytes=ms_obj.get("ledger_baseline_anon_bytes"),
            ledger_phase_anon_delta_bytes=ms_obj.get("ledger_phase_anon_delta_bytes"),
            structural_ledger_ctx_bytes=ms_obj.get("structural_ledger_ctx_bytes"),
            gate_eval_days=ms_obj.get("gate_eval_days"),
            full_oof_days=float(ms_obj.get("full_oof_days", 308)),
            signal_sets_k=float(ms_obj.get("signal_sets_k", 3)),
        )
        memory_scale_factor = float(cgroup_component_admission["shmem_scale_factor"])
        projected_memory_peak_bytes = float(cgroup_component_admission["projected_total_bytes"])
    elif second_gate_memory_bytes is not None and second_gate_memory_units is not None:
        assert gate_memory_units is not None and full_memory_units is not None
        u1, b1 = float(gate_memory_units), float(m["memory_peak_bytes"])
        u2, b2 = float(second_gate_memory_units), float(second_gate_memory_bytes)
        memory_marginal_bytes_per_unit = max(0.0, (b2 - b1) / (u2 - u1))
        u_hi, b_hi = (u2, b2) if u2 >= u1 else (u1, b1)
        memory_scale_factor = float(full_memory_units) / u_hi
        delta_u = max(0.0, float(full_memory_units) - u_hi)
        projected_memory_peak_bytes = max(
            b1, b2, b_hi + memory_marginal_bytes_per_unit * delta_u
        )
    else:
        memory_scale_factor = (
            (float(full_memory_units) / float(gate_memory_units))
            if (gate_memory_units is not None and full_memory_units is not None)
            else 1.0
        )
        fixed_b = max(0.0, float(fixed_memory_bytes))
        projected_memory_peak_bytes = (
            fixed_b + max(0.0, m["memory_peak_bytes"] - fixed_b) * memory_scale_factor
            if memory_scale_factor > 1.0
            else m["memory_peak_bytes"]
        )
    projected_peak_memory_gib = projected_memory_peak_bytes / (1024.0 ** 3)
    if m["swap_peak_bytes"] > 0.0:
        _add_diag(mem_diag_cmd)
        violations.append({
            "check": "cgroup_memory_and_swap_admission",
            "code": "swap_peak_nonzero",
            "message": f"检测到非零 swap 峰值 {m['swap_peak_bytes']:.0f} B（严禁使用 swap）",
            "swap_peak_bytes": m["swap_peak_bytes"],
            "diagnostic_action": mem_diag_cmd,
        })
    if m["scope_max_events"] > 0 or m["scope_oom_events"] > 0 or m["parent_oom_events"] > 0:
        _add_diag(mem_diag_cmd)
        violations.append({
            "check": "cgroup_memory_and_swap_admission",
            "code": "cgroup_oom_or_max_event",
            "message": (
                f"检测到 cgroup 内存超限或 OOM 事件: scope_max={m['scope_max_events']}, "
                f"scope_oom={m['scope_oom_events']}, parent_oom={m['parent_oom_events']}"
            ),
            "scope_max_events": m["scope_max_events"],
            "scope_oom_events": m["scope_oom_events"],
            "parent_oom_events": m["parent_oom_events"],
            "diagnostic_action": mem_diag_cmd,
        })
    if m["memory_peak_bytes"] > max_memory_bytes:
        _add_diag(mem_diag_cmd)
        violations.append({
            "check": "cgroup_memory_and_swap_admission",
            "code": "memory_peak_exceeded",
            "message": (
                f"实测 cgroup 峰值内存 {peak_memory_gib:.2f} GiB "
                f"超过准入上限 {float(max_memory_gib):.2f} GiB"
            ),
            "memory_peak_bytes": m["memory_peak_bytes"],
            "max_memory_bytes": max_memory_bytes,
            "diagnostic_action": mem_diag_cmd,
        })
    elif projected_memory_peak_bytes > max_memory_bytes:
        _add_diag(mem_diag_cmd)
        violations.append({
            "check": "cgroup_memory_and_swap_admission",
            "code": "projected_memory_peak_exceeded",
            "message": (
                f"外推全期 cgroup 峰值内存 {projected_peak_memory_gib:.2f} GiB "
                f"({memory_scale_factor:.2f}×) 超过准入上限 {float(max_memory_gib):.2f} GiB"
            ),
            "memory_peak_bytes": m["memory_peak_bytes"],
            "projected_memory_peak_bytes": round(projected_memory_peak_bytes, 1),
            "memory_scale_factor": round(memory_scale_factor, 4),
            "max_memory_bytes": max_memory_bytes,
            "diagnostic_action": mem_diag_cmd,
        })

    has_blackbox_perf_violation = any(
        v.get("code") in _BLACKBOX_PERF_CODES for v in violations
    )
    diagnostic_policy = (
        {
            "profile_required_before_second_retry": True,
            "reason": (
                "黑盒性能或内存未达标：字面配置项可直接修正；若首次调整后仍未过线，"
                "禁止第 2 次凭直觉盲改，须先执行 recommended_diagnostics 获取真实热点证据。"
            ),
        }
        if has_blackbox_perf_violation
        else {
            "profile_required_before_second_retry": False,
            "reason": "无黑盒性能阻塞，字面配置修正或已达标项无需额外剖析。",
        }
    )

    return {
        "schema_version": "sirui-guard-efficiency-v1",
        "passed": len(violations) == 0,
        "mode": mode,
        "violations": violations,
        "advisories": advisories,
        "recommended_diagnostics": recommended_diagnostics,
        "diagnostic_policy": diagnostic_policy,
        "metrics": {
            **m,
            "requested_cores": requested_cores,
            "throttle_ratio": round(throttle_ratio, 6),
            "sys_cpu_ratio": round(sys_cpu_ratio, 6),
            "compute_effective_cores": round(compute_effective_cores, 4),
            "io_wall_ratio": round(io_wall_ratio, 6),
            "workload_multiplier": round(workload_multiplier, 4),
            "projected_full_wall_seconds": round(eff_projected_s, 3),
            "wall_target_met": wall_target_met,
            "required_watch_seconds": (
                round(required_watch_s, 3) if required_watch_s is not None else None
            ),
            "peak_memory_gib": round(peak_memory_gib, 4),
            "memory_scaling": memory_scaling,
            "memory_marginal_bytes_per_unit": (
                round(memory_marginal_bytes_per_unit, 2)
                if memory_marginal_bytes_per_unit is not None
                else None
            ),
            "memory_scale_factor": round(memory_scale_factor, 4),
            "projected_peak_memory_gib": round(projected_peak_memory_gib, 4),
            "projected_memory_peak_bytes": round(projected_memory_peak_bytes, 1),
            "max_memory_bytes": round(max_memory_bytes, 1),
            "cgroup_component_admission": cgroup_component_admission,
            "min_safe_eps_1e8_rmb": min_safe_float64_eps(1e8),
        },
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--guard-json", type=Path, required=True, help="run_guarded.py 输出的 guard_*.json 路径")
    parser.add_argument("--mode", choices=("pure_cpu", "doris_io"), default="pure_cpu")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--threads-per-worker", type=int, default=1)
    parser.add_argument("--max-cores-quota", type=int, default=16)
    parser.add_argument("--min-effective-cores", type=float, default=6.0)
    parser.add_argument("--max-sys-cpu-ratio", type=float, default=0.22)
    parser.add_argument("--max-throttle-ratio", type=float, default=0.10)
    parser.add_argument("--gate-train-units", type=float, default=None)
    parser.add_argument("--full-train-units", type=float, default=None)
    parser.add_argument("--gate-horizons", type=int, default=1)
    parser.add_argument("--full-horizons", type=int, default=1)
    parser.add_argument("--reported-projected-seconds", type=float, default=None)
    parser.add_argument("--projected-full-wall-seconds", type=float, default=None)
    ckpt_group = parser.add_mutually_exclusive_group()
    ckpt_group.add_argument("--has-stage-checkpoint", dest="has_stage_checkpoint", action="store_true", default=None)
    ckpt_group.add_argument("--no-stage-checkpoint", dest="has_stage_checkpoint", action="store_false")
    parser.add_argument("--watch-max-hours", type=float, default=None)
    parser.add_argument("--extrapolation-underest-factor", type=float, default=1.5)
    parser.add_argument("--max-memory-gib", type=float, default=85.0)
    parser.add_argument("--gate-memory-units", type=float, default=None)
    parser.add_argument("--full-memory-units", type=float, default=None)
    parser.add_argument("--fixed-memory-bytes", type=float, default=0.0)
    parser.add_argument("--io-load-seconds", type=float, default=0.0)
    parser.add_argument("--max-serial-io-wall-ratio", type=float, default=0.35)
    parser.add_argument("--runtime-kind", choices=("python_mixed", "pure_cpp"), default="python_mixed")
    parser.add_argument(
        "--memory-scaling",
        choices=("resident_linear", "streaming_bounded", "cgroup_component"),
        default="resident_linear",
    )
    parser.add_argument("--second-gate-memory-bytes", type=float, default=None)
    parser.add_argument("--second-gate-memory-units", type=float, default=None)
    parser.add_argument("--cgroup-shmem-bytes", type=float, default=None)
    parser.add_argument("--cgroup-peak-anon-bytes", type=float, default=None)
    parser.add_argument("--target-wall-seconds", type=float, default=None)
    parser.add_argument("--out-json", type=Path, default=None, help="可选原子写入机读准入回执 JSON 路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    import os

    args = _build_parser().parse_args(argv)
    guard_data = json.loads(args.guard_json.read_text(encoding="utf-8"))
    report = verify_guard_efficiency(
        guard_data,
        mode=args.mode,
        workers=args.workers,
        threads_per_worker=args.threads_per_worker,
        max_cores_quota=args.max_cores_quota,
        min_effective_cores=args.min_effective_cores,
        max_sys_cpu_ratio=args.max_sys_cpu_ratio,
        max_throttle_ratio=args.max_throttle_ratio,
        gate_train_units=args.gate_train_units,
        full_train_units=args.full_train_units,
        gate_horizons=args.gate_horizons,
        full_horizons=args.full_horizons,
        reported_projected_seconds=args.reported_projected_seconds,
        projected_full_wall_seconds=args.projected_full_wall_seconds,
        has_stage_checkpoint=args.has_stage_checkpoint,
        watch_max_hours=args.watch_max_hours,
        extrapolation_underest_factor=args.extrapolation_underest_factor,
        max_memory_gib=args.max_memory_gib,
        gate_memory_units=args.gate_memory_units,
        full_memory_units=args.full_memory_units,
        fixed_memory_bytes=args.fixed_memory_bytes,
        io_load_seconds=args.io_load_seconds,
        max_serial_io_wall_ratio=args.max_serial_io_wall_ratio,
        runtime_kind=args.runtime_kind,
        memory_scaling=args.memory_scaling,
        second_gate_memory_bytes=args.second_gate_memory_bytes,
        second_gate_memory_units=args.second_gate_memory_units,
        cgroup_shmem_bytes=args.cgroup_shmem_bytes,
        cgroup_peak_anon_bytes=args.cgroup_peak_anon_bytes,
        target_wall_seconds=args.target_wall_seconds,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        tmp = args.out_json.with_name(f".{args.out_json.name}.{os.getpid()}.tmp")
        tmp.write_text(rendered + "\n", encoding="utf-8")
        os.replace(tmp, args.out_json)
    print(rendered)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
