#!/usr/bin/env python3
"""Unified Chronon profiling and live inspection workflow for Sirui servers."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
from typing import Any, Callable, Mapping, Sequence

DEFAULT_SITE_PACKAGES_REL = ".local/share/chronon-profiler/site-packages"
DEFAULT_PTRACER_REL = ".local/share/chronon-profiler/libchronon_ptracer.so"
DEFAULT_CLI_REL = ".local/bin/chronon"

_NOISE_FILE_SUBSTRINGS = (
    "_ctypes",
    "libffi",
    "libc.so",
    "libm.so",
    "ld-linux",
    "libpthread",
    "libstdc++",
    "libgcc_s",
    "libchronon_ptracer",
    "<frozen importlib",
    "importlib/_bootstrap",
)
_NOISE_FUNC_PREFIXES = ("fun_", "__GI_", "__libc_", "_start")
_WRAPPER_SUBSTRINGS = ("_guard_sentinel.py", "sirui-guarded-child", "oom_score_adj")
_SYSCALL_MODES = frozenset({"wall", "all"})


def _ensure_chronon_import() -> Any:
    """Import the isolated chronon package without mutating the active venv."""
    try:
        import chronon  # type: ignore[import-not-found]

        return chronon
    except ImportError:
        candidates: list[Path] = []
        override = os.environ.get("CHRONON_SITE_PACKAGES")
        if override:
            candidates.append(Path(override))
        candidates.append(Path.home() / DEFAULT_SITE_PACKAGES_REL)
        for cand in candidates:
            if cand.is_dir() and str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
        import chronon  # type: ignore[import-not-found]

        return chronon


def _find_chronon_bin() -> str:
    found = shutil.which("chronon")
    if found:
        return found
    candidate = Path.home() / DEFAULT_CLI_REL
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    raise FileNotFoundError(
        "未找到 chronon 可执行文件；请确认 ~/.local/bin/chronon 已安装并在 PATH 中"
    )


def _child_environ(
    base_env: Mapping[str, str] | None = None,
    *,
    home: Path | None = None,
) -> dict[str, str]:
    """Reuse _guard_sentinel._child_environ when available, else apply identical checks."""
    here = Path(__file__).resolve()
    sentinel_candidates = [here.with_name("_guard_sentinel.py")]
    repo_root = os.environ.get("SIRUI_REPO_ROOT")
    if repo_root:
        sentinel_candidates.append(Path(repo_root) / "scripts/_guard_sentinel.py")
    sentinel_candidates.append(Path.home() / "src/sirui-quant-research/scripts/_guard_sentinel.py")

    for cand in sentinel_candidates:
        if cand.is_file():
            scripts_dir = str(cand.parent)
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            try:
                from _guard_sentinel import _child_environ as sentinel_env  # type: ignore[import-not-found]

                return sentinel_env(base_env, home=home)
            except Exception:
                break

    env = dict(os.environ if base_env is None else base_env)
    if not sys.platform.startswith("linux") or env.get("SIRUI_GUARD_PTRACER", "1") == "0":
        return env
    override = env.get("SIRUI_CHRONON_PTRACER_LIB")
    lib = (
        Path(override)
        if override
        else (Path.home() if home is None else home) / DEFAULT_PTRACER_REL
    )
    try:
        st = os.lstat(lib)
    except OSError:
        return env
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_uid != os.getuid()
        or (st.st_mode & 0o002)
        or ((st.st_mode & 0o020) and st.st_gid != os.getgid())
    ):
        return env
    parts = [p for p in env.get("LD_PRELOAD", "").split(":") if p]
    lib_str = str(lib)
    if lib_str not in parts:
        parts.append(lib_str)
        env["LD_PRELOAD"] = ":".join(parts)
    return env


def _default_output_path(prefix: str = "chronon") -> Path:
    user = os.environ.get("USER") or os.environ.get("USERNAME") or "user"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path("/tmp") / f"{prefix}-{user}-{stamp}.bin"


def _frame_label(frame: Any) -> str:
    func = str(getattr(frame, "function", "") or "<unknown>")
    file_path = str(getattr(frame, "file", "") or "")
    line = int(getattr(frame, "line", 0) or 0)
    is_native = bool(getattr(frame, "is_native", False))
    base = os.path.basename(file_path) if file_path else ""
    if base and line > 0:
        loc = f"{base}:{line}"
    elif base:
        loc = base
    else:
        loc = ""
    tag = " [native]" if is_native else ""
    return f"{func} ({loc}){tag}" if loc else f"{func}{tag}"


def _is_noise_frame(frame: Any) -> bool:
    func = str(getattr(frame, "function", "") or "")
    file_path = str(getattr(frame, "file", "") or "")
    if any(tok in file_path for tok in _NOISE_FILE_SUBSTRINGS):
        return True
    if any(tok in func for tok in ("_ctypes", "ffi_call")):
        return True
    if bool(getattr(frame, "is_native", False)) and func.startswith(_NOISE_FUNC_PREFIXES):
        return True
    return False


def _pct(count: int, total: int) -> float:
    return round((count * 100.0 / total), 2) if total > 0 else 0.0


def _truncate_stack(labels: Sequence[str], *, max_head: int = 10, max_tail: int = 10) -> tuple[list[str], bool]:
    if len(labels) <= max_head + max_tail + 2:
        return list(labels), False
    return list(labels[:max_head]) + ["..."] + list(labels[-max_tail:]), True


def _build_record_argv(
    chronon_bin: str,
    *,
    output_path: Path,
    command: Sequence[str],
    rate: str,
    duration: str,
    mode: str,
    python_only: bool,
    native_only: bool,
    subprocesses: bool,
    syscalls: bool,
) -> list[str]:
    if python_only and native_only:
        raise ValueError("--python-only 与 --native-only 不能同时指定")
    effective_syscalls = syscalls and (mode in _SYSCALL_MODES)
    argv = [chronon_bin, "run", "--rate", str(rate), "--mode", mode, "-f", "binary", "-o", str(output_path)]
    if duration and str(duration) != "0":
        argv.extend(["--duration", str(duration)])
    if native_only:
        argv.append("--native-only")
    elif not python_only:
        argv.append("--native")
    if effective_syscalls:
        argv.append("--syscalls")
    if subprocesses:
        argv.extend(["--subprocesses", "--merge"])
    argv.append("--")
    argv.extend(command)
    return argv


def _build_attach_argv(
    chronon_bin: str,
    *,
    pid: int,
    sample_secs: float,
    output_path: Path,
    rate: str,
    mode: str,
    python_only: bool,
    native_only: bool,
    subprocesses: bool,
    syscalls: bool,
) -> list[str]:
    effective_syscalls = syscalls and (mode in _SYSCALL_MODES)
    argv = [
        chronon_bin,
        "run",
        "--pid",
        str(pid),
        "--duration",
        f"{sample_secs:g}s",
        "--rate",
        str(rate),
        "--mode",
        mode,
        "-f",
        "binary",
        "-o",
        str(output_path),
    ]
    if native_only:
        argv.append("--native-only")
    elif not python_only:
        argv.append("--native")
    if effective_syscalls:
        argv.append("--syscalls")
    if subprocesses:
        argv.extend(["--subprocesses", "--merge"])
    return argv


def _build_dump_argv(
    chronon_bin: str,
    *,
    pid: int,
    native_only: bool,
    syscalls: bool,
    subprocesses: bool,
    source_context: int,
) -> list[str]:
    argv = [chronon_bin, "dump", "--pid", str(pid), "--source-context", str(source_context)]
    if native_only:
        argv.append("--native-only")
    else:
        argv.extend(["--locals", "--native"])
    if syscalls:
        argv.append("--syscalls")
    if subprocesses:
        argv.append("--subprocesses")
    return argv


def _parse_proc_stat(stat_text: str) -> tuple[int, int] | None:
    """Return (ppid, starttime_ticks) from /proc/<pid>/stat."""
    close_idx = stat_text.rfind(")")
    if close_idx == -1:
        return None
    fields = stat_text[close_idx + 1 :].split()
    # After comm: state(0), ppid(1), ..., starttime(19)
    if len(fields) < 20:
        return None
    try:
        return int(fields[1]), int(fields[19])
    except ValueError:
        return None


def _is_wrapper_cmdline(cmdline: str) -> bool:
    return any(tok in cmdline for tok in _WRAPPER_SUBSTRINGS)


@dataclass(frozen=True)
class GuardTarget:
    scope: str
    pid: int
    starttime: int
    cmdline: str
    scope_pids: int


def discover_guard_target(
    *,
    scope_filter: str | None = None,
    cgroup_root: Path = Path("/sys/fs/cgroup"),
    proc_root: Path = Path("/proc"),
    uid: int | None = None,
) -> GuardTarget:
    """Locate the newest active guard-*.scope and return its business root PID."""
    target_uid = os.getuid() if uid is None else uid
    user_slice = cgroup_root / "user.slice" / f"user-{target_uid}.slice"
    if not user_slice.exists():
        raise LookupError(f"未找到用户 cgroup 目录：{user_slice}")

    candidates: list[GuardTarget] = []
    for scope_dir in user_slice.rglob("guard-*.scope"):
        if not scope_dir.is_dir():
            continue
        scope_name = scope_dir.name
        if scope_filter and scope_filter not in scope_name:
            continue
        procs_file = scope_dir / "cgroup.procs"
        if not procs_file.is_file():
            continue
        try:
            raw_pids = [int(x) for x in procs_file.read_text(encoding="utf-8").split() if x.strip()]
        except (OSError, ValueError):
            continue
        proc_info: dict[int, tuple[int, int, str]] = {}
        for pid in raw_pids:
            try:
                stat_text = (proc_root / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
                parsed = _parse_proc_stat(stat_text)
                if parsed is None:
                    continue
                ppid, starttime = parsed
                cmd_raw = (proc_root / str(pid) / "cmdline").read_bytes()
                cmdline = cmd_raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
            except OSError:
                continue
            proc_info[pid] = (ppid, starttime, cmdline)
        if not proc_info:
            continue

        business = {pid: info for pid, info in proc_info.items() if not _is_wrapper_cmdline(info[2])}
        pool = business if business else proc_info
        pool_pids = set(pool)
        roots = [pid for pid, (ppid, _, _) in pool.items() if ppid not in pool_pids]
        if not roots:
            roots = list(pool_pids)
        roots.sort(key=lambda p: (pool[p][1], p), reverse=True)
        chosen_pid = roots[0]
        _, chosen_start, chosen_cmd = pool[chosen_pid]
        candidates.append(
            GuardTarget(
                scope=scope_name,
                pid=chosen_pid,
                starttime=chosen_start,
                cmdline=chosen_cmd,
                scope_pids=len(proc_info),
            )
        )

    if not candidates:
        suffix = f"（筛选：{scope_filter}）" if scope_filter else ""
        raise LookupError(f"当前没有运行中的 guard-*.scope 业务进程{suffix}")
    candidates.sort(key=lambda t: (t.starttime, t.pid), reverse=True)
    return candidates[0]


def analyze_profile(
    profile: Any,
    *,
    process: int | None = None,
    thread: int | None = None,
    focus: str | None = None,
    top: int = 12,
    budget: int = 8000,
) -> dict[str, Any]:
    """Summarize a Chronon Profile into bounded, agent-friendly triage metrics.

    Empirically verified on chronon 0.17.1: sample frames are ordered root -> leaf.
    """
    total = 0
    on_cpu = 0
    cpu_unknown = 0
    off_cpu = 0
    native_leaf = 0
    python_leaf = 0
    gil_held = 0
    gil_requested = 0
    in_gc = 0
    has_exc = 0
    min_ts: int | None = None
    max_ts: int | None = None

    proc_counts: Counter[int] = Counter()
    thread_counts: Counter[tuple[int, int]] = Counter()
    on_cpu_leaves: Counter[str] = Counter()
    off_cpu_leaves: Counter[str] = Counter()
    project_cum: Counter[str] = Counter()
    all_leaves: Counter[str] = Counter()
    boundaries: Counter[str] = Counter()

    focus_needle = focus.lower() if focus else None
    focus_samples = 0
    focus_callers: Counter[str] = Counter()
    focus_stacks: Counter[tuple[str, ...]] = Counter()

    for sample in profile:
        pid = int(getattr(sample, "process_id", 0))
        tid = int(getattr(sample, "thread_id", 0))
        if process is not None and pid != process:
            continue
        if thread is not None and tid != thread:
            continue

        frames = list(sample)
        total += 1
        proc_counts[pid] += 1
        thread_counts[(pid, tid)] += 1

        ts = int(getattr(sample, "timestamp_us", 0) or 0)
        if ts > 0:
            min_ts = ts if min_ts is None else min(min_ts, ts)
            max_ts = ts if max_ts is None else max(max_ts, ts)

        s_on_cpu = bool(getattr(sample, "on_cpu", False))
        s_cpu_unk = bool(getattr(sample, "cpu_unknown", False))
        if s_on_cpu:
            on_cpu += 1
        elif s_cpu_unk:
            cpu_unknown += 1
        else:
            off_cpu += 1

        if getattr(sample, "has_gil", False):
            gil_held += 1
        if getattr(sample, "gil_requested", False):
            gil_requested += 1
        if getattr(sample, "in_gc", False):
            in_gc += 1
        if getattr(sample, "has_exception", False):
            has_exc += 1

        if not frames:
            continue

        leaf = frames[-1]
        leaf_label = _frame_label(leaf)
        all_leaves[leaf_label] += 1
        if s_on_cpu:
            on_cpu_leaves[leaf_label] += 1
            if getattr(leaf, "is_native", False):
                native_leaf += 1
            else:
                python_leaf += 1
        elif not s_cpu_unk:
            off_cpu_leaves[leaf_label] += 1

        # Unique non-noise cumulative frames per sample.
        seen_cum: set[str] = set()
        for f in frames:
            if not _is_noise_frame(f):
                seen_cum.add(_frame_label(f))
        for label in seen_cum:
            project_cum[label] += 1

        # First Python -> Native boundary crossing (prefer first non-noise native target).
        for idx in range(len(frames) - 1):
            cur_f = frames[idx]
            nxt_f = frames[idx + 1]
            if not getattr(cur_f, "is_native", False) and getattr(nxt_f, "is_native", False):
                target_f = nxt_f
                for j in range(idx + 1, len(frames)):
                    cand = frames[j]
                    if getattr(cand, "is_native", False) and not _is_noise_frame(cand):
                        target_f = cand
                        break
                boundaries[f"{_frame_label(cur_f)} -> {_frame_label(target_f)}"] += 1
                break

        if focus_needle:
            match_indices = [
                i
                for i, f in enumerate(frames)
                if focus_needle in str(getattr(f, "function", "")).lower()
                or focus_needle in str(getattr(f, "file", "")).lower()
            ]
            if match_indices:
                focus_samples += 1
                seen_callers: set[str] = set()
                for i in match_indices:
                    caller = _frame_label(frames[i - 1]) if i > 0 else "<root>"
                    seen_callers.add(caller)
                for c in seen_callers:
                    focus_callers[c] += 1
                focus_stacks[tuple(_frame_label(f) for f in frames)] += 1

    wall_span_secs = round((max_ts - min_ts) / 1_000_000.0, 4) if min_ts is not None and max_ts is not None and max_ts >= min_ts else 0.0
    raw_processes = list(getattr(profile, "processes", []) or [])
    known_procs = len(proc_counts) if (process is not None or thread is not None) else max(len(raw_processes), len(proc_counts))

    summary = {
        "python_version": ".".join(str(x) for x in getattr(profile, "python_version", ()) or ()),
        "profiler_version": getattr(profile, "profiler_version", None),
        "sample_interval_us": getattr(profile, "sample_interval_us", None),
        "total_samples": total,
        "processes": known_procs,
        "threads": len(thread_counts),
        "wall_span_secs": wall_span_secs,
        "on_cpu": on_cpu,
        "on_cpu_pct": _pct(on_cpu, total),
        "off_cpu_wait": off_cpu,
        "off_cpu_pct": _pct(off_cpu, total),
        "cpu_unknown": cpu_unknown,
        "cpu_unknown_pct": _pct(cpu_unknown, total),
        "native_leaf_on_cpu": native_leaf,
        "native_leaf_pct_of_on_cpu": _pct(native_leaf, on_cpu),
        "python_leaf_on_cpu": python_leaf,
        "python_leaf_pct_of_on_cpu": _pct(python_leaf, on_cpu),
        "gil_held_pct": _pct(gil_held, total),
        "gil_requested_pct": _pct(gil_requested, total),
        "in_gc_pct": _pct(in_gc, total),
        "has_exception_pct": _pct(has_exc, total),
    }

    def _build_rows(limit: int, *, include_secondary: bool = True, max_stack_half: int = 10) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "summary": summary,
            "worker_skew": {
                "processes": [
                    {"pid": pid, "samples": cnt, "pct": _pct(cnt, total)}
                    for pid, cnt in proc_counts.most_common(min(limit, 8))
                ],
                "threads": [
                    {"pid": pid, "tid": tid, "samples": cnt, "pct": _pct(cnt, total)}
                    for (pid, tid), cnt in thread_counts.most_common(min(limit, 8))
                ],
            },
            "top_on_cpu_leaves": [
                {"frame": name, "samples": cnt, "pct_of_on_cpu": _pct(cnt, on_cpu), "pct_of_total": _pct(cnt, total)}
                for name, cnt in on_cpu_leaves.most_common(limit)
            ],
            "top_py_to_native_boundaries": [
                {"crossing": name, "samples": cnt, "pct_of_total": _pct(cnt, total)}
                for name, cnt in boundaries.most_common(limit)
            ],
            "all_leaf_shares": {name: _pct(cnt, total) for name, cnt in all_leaves.most_common(max(limit, 50))},
            "boundary_shares": {name: _pct(cnt, total) for name, cnt in boundaries.most_common(max(limit, 50))},
            "truncated": False,
            "budget_bytes": budget,
            "budget_exceeded": False,
        }
        if include_secondary:
            payload["top_off_cpu_leaves"] = [
                {"frame": name, "samples": cnt, "pct_of_off_cpu": _pct(cnt, off_cpu), "pct_of_total": _pct(cnt, total)}
                for name, cnt in off_cpu_leaves.most_common(limit)
            ]
            payload["top_project_cumulative"] = [
                {"frame": name, "samples": cnt, "pct_of_total": _pct(cnt, total)}
                for name, cnt in project_cum.most_common(limit)
            ]
        else:
            payload["top_off_cpu_leaves"] = []
            payload["top_project_cumulative"] = []
        if focus_needle:
            stacks_out = []
            for stack_tuple, cnt in focus_stacks.most_common(min(limit, 3)):
                rendered, f_trunc = _truncate_stack(stack_tuple, max_head=max_stack_half, max_tail=max_stack_half)
                stacks_out.append({"samples": cnt, "frames": rendered, "frames_truncated": f_trunc})
            payload["focus"] = {
                "query": focus,
                "matched_samples": focus_samples,
                "pct_of_total": _pct(focus_samples, total),
                "top_callers": [
                    {"caller": c, "samples": cnt, "pct_of_matched": _pct(cnt, focus_samples)}
                    for c, cnt in focus_callers.most_common(limit)
                ],
                "top_stacks": stacks_out,
            }
        return payload

    return _build_rows(top)


def _strip_internal_maps(report: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in report.items() if k not in {"all_leaf_shares", "boundary_shares"}}


def _format_analyze_text(report: Mapping[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"Chronon 剖析摘要 | 样本={s['total_samples']} | 进程={s['processes']} 线程={s['threads']} | 跨度={s['wall_span_secs']}s | 采样间隔={s['sample_interval_us']}us",
        f"状态分布: on_cpu={s['on_cpu']} ({s['on_cpu_pct']}%) | off_cpu_wait={s['off_cpu_wait']} ({s['off_cpu_pct']}%) | unknown={s['cpu_unknown']} ({s['cpu_unknown_pct']}%)",
        f"On-CPU 叶子: native={s['native_leaf_on_cpu']} ({s['native_leaf_pct_of_on_cpu']}%) | python={s['python_leaf_on_cpu']} ({s['python_leaf_pct_of_on_cpu']}%)",
        f"运行时: gil_held={s['gil_held_pct']}% | gil_requested={s['gil_requested_pct']}% | gc={s['in_gc_pct']}% | exc={s['has_exception_pct']}%",
    ]
    procs = report.get("worker_skew", {}).get("processes", [])
    if procs:
        lines.append("\n[进程/Worker 负载分布]")
        for row in procs:
            lines.append(f"  pid={row['pid']}  {row['samples']} ({row['pct']}%)")
    leaves = report.get("top_on_cpu_leaves", [])
    if leaves:
        lines.append("\n[On-CPU 叶子热点 (Self-Time)]")
        for row in leaves:
            lines.append(f"  {row['samples']:>6}  {row['pct_of_on_cpu']:>6.2f}%  {row['frame']}")
    off_leaves = report.get("top_off_cpu_leaves", [])
    if off_leaves:
        lines.append("\n[Off-CPU / 阻塞等待与系统调用叶子]")
        for row in off_leaves:
            lines.append(f"  {row['samples']:>6}  {row['pct_of_off_cpu']:>6.2f}%  {row['frame']}")
    cum = report.get("top_project_cumulative", [])
    if cum:
        lines.append("\n[项目非噪声累计热点 (Inclusive)]")
        for row in cum:
            lines.append(f"  {row['samples']:>6}  {row['pct_of_total']:>6.2f}%  {row['frame']}")
    cross = report.get("top_py_to_native_boundaries", [])
    if cross:
        lines.append("\n[Python -> Native 跨界调用点]")
        for row in cross:
            lines.append(f"  {row['samples']:>6}  {row['pct_of_total']:>6.2f}%  {row['crossing']}")
    focus = report.get("focus")
    if focus:
        lines.append(f"\n[聚焦 '{focus['query']}'] 命中={focus['matched_samples']} ({focus['pct_of_total']}%)")
        for c in focus.get("top_callers", []):
            lines.append(f"  caller {c['samples']:>5} ({c['pct_of_matched']:>5.1f}%)  {c['caller']}")
        for idx, st in enumerate(focus.get("top_stacks", []), 1):
            trunc_note = " (truncated)" if st["frames_truncated"] else ""
            lines.append(f"  stack#{idx} ({st['samples']}){trunc_note}: " + " -> ".join(st["frames"]))
    if report.get("truncated"):
        lines.append(f"\n[提示] 输出已按 budget={report.get('budget_bytes')}B 裁剪")
    return "\n".join(lines) + "\n"


def _fit_analyze_budget(report: dict[str, Any], *, as_json: bool, top: int, budget: int) -> str:
    """Trim ranked tables progressively so serialized output stays within budget bytes."""
    base = _strip_internal_maps(report)
    truncated = False

    def _render(obj: dict[str, Any]) -> str:
        if as_json:
            return json.dumps(obj, ensure_ascii=False) + "\n"
        return _format_analyze_text(obj)

    out = _render(base)
    if len(out.encode("utf-8")) <= budget:
        return out

    truncated = True
    for limit in range(max(top - 1, 1), 0, -1):
        trimmed = dict(base)
        trimmed["truncated"] = True
        trimmed["worker_skew"] = {
            "processes": base["worker_skew"]["processes"][: min(limit, 5)],
            "threads": base["worker_skew"]["threads"][: min(limit, 5)],
        }
        trimmed["top_on_cpu_leaves"] = base["top_on_cpu_leaves"][:limit]
        trimmed["top_off_cpu_leaves"] = base["top_off_cpu_leaves"][:limit]
        trimmed["top_project_cumulative"] = base["top_project_cumulative"][:limit]
        trimmed["top_py_to_native_boundaries"] = base["top_py_to_native_boundaries"][:limit]
        if "focus" in base:
            f_copy = dict(base["focus"])
            f_copy["top_callers"] = f_copy["top_callers"][:limit]
            f_copy["top_stacks"] = f_copy["top_stacks"][:1]
            trimmed["focus"] = f_copy
        out = _render(trimmed)
        if len(out.encode("utf-8")) <= budget:
            return out

    # Drop secondary sections, then fall back to summary-only marker.
    minimal = {
        "summary": base["summary"],
        "worker_skew": {"processes": base["worker_skew"]["processes"][:2], "threads": []},
        "top_on_cpu_leaves": base["top_on_cpu_leaves"][:2],
        "top_off_cpu_leaves": [],
        "top_project_cumulative": [],
        "top_py_to_native_boundaries": base["top_py_to_native_boundaries"][:1],
        "truncated": truncated,
        "budget_bytes": budget,
        "budget_exceeded": False,
    }
    out = _render(minimal)
    if len(out.encode("utf-8")) <= budget:
        return out
    minimal["top_on_cpu_leaves"] = []
    minimal["top_py_to_native_boundaries"] = []
    minimal["worker_skew"] = {"processes": [], "threads": []}
    minimal["budget_exceeded"] = True
    return _render(minimal)


def diff_reports(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    top: int = 12,
    budget: int = 8000,
) -> dict[str, Any]:
    """Compare global metrics, leaf self-time shares, and boundary crossings."""
    bs = before["summary"]
    as_ = after["summary"]
    metric_keys = (
        "total_samples",
        "wall_span_secs",
        "on_cpu_pct",
        "off_cpu_pct",
        "native_leaf_pct_of_on_cpu",
        "python_leaf_pct_of_on_cpu",
        "gil_held_pct",
        "gil_requested_pct",
        "in_gc_pct",
    )
    deltas = {
        k: {
            "before": bs[k],
            "after": as_[k],
            "delta": round(as_[k] - bs[k], 4),
        }
        for k in metric_keys
    }

    def _shift_rows(key: str, label_field: str) -> list[dict[str, Any]]:
        b_map = before.get(key, {})
        a_map = after.get(key, {})
        keys = set(b_map) | set(a_map)
        rows = []
        for name in keys:
            bv = float(b_map.get(name, 0.0))
            av = float(a_map.get(name, 0.0))
            rows.append({label_field: name, "before_pct": bv, "after_pct": av, "delta_pct": round(av - bv, 2)})
        rows.sort(key=lambda r: abs(r["delta_pct"]), reverse=True)
        return rows[:top]

    return {
        "metrics": deltas,
        "leaf_shifts": _shift_rows("all_leaf_shares", "frame"),
        "boundary_shifts": _shift_rows("boundary_shares", "crossing"),
        "budget_bytes": budget,
        "truncated": False,
    }


def _format_diff_text(diff: Mapping[str, Any]) -> str:
    lines = ["Chronon 配对对比 (before -> after)"]
    for k, v in diff["metrics"].items():
        lines.append(f"  {k}: {v['before']} -> {v['after']} (delta={v['delta']:+})")
    if diff["leaf_shifts"]:
        lines.append("\n[叶子占比变化 (pct of total)]")
        for r in diff["leaf_shifts"]:
            lines.append(f"  {r['before_pct']:>6.2f}% -> {r['after_pct']:>6.2f}% ({r['delta_pct']:>+6.2f}%)  {r['frame']}")
    if diff["boundary_shifts"]:
        lines.append("\n[Python -> Native 跨界占比变化]")
        for r in diff["boundary_shifts"]:
            lines.append(f"  {r['before_pct']:>6.2f}% -> {r['after_pct']:>6.2f}% ({r['delta_pct']:>+6.2f}%)  {r['crossing']}")
    if diff.get("truncated"):
        lines.append(f"\n[提示] 输出已按 budget={diff['budget_bytes']}B 裁剪")
    return "\n".join(lines) + "\n"


def _fit_diff_budget(diff: dict[str, Any], *, as_json: bool, top: int, budget: int) -> str:
    def _render(obj: dict[str, Any]) -> str:
        return (json.dumps(obj, ensure_ascii=False) + "\n") if as_json else _format_diff_text(obj)

    out = _render(diff)
    if len(out.encode("utf-8")) <= budget:
        return out
    for limit in range(max(top - 1, 1), 0, -1):
        trimmed = dict(diff)
        trimmed["leaf_shifts"] = diff["leaf_shifts"][:limit]
        trimmed["boundary_shifts"] = diff["boundary_shifts"][:limit]
        trimmed["truncated"] = True
        out = _render(trimmed)
        if len(out.encode("utf-8")) <= budget:
            return out
    trimmed = dict(diff)
    trimmed["leaf_shifts"] = []
    trimmed["boundary_shifts"] = []
    trimmed["truncated"] = True
    return _render(trimmed)


def _read_profile_file(path: Path) -> Any:
    chronon = _ensure_chronon_import()
    return chronon.read_profile(str(path))


def _cmd_record(args: argparse.Namespace) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        print("错误：record 需要在 `--` 后提供要执行的命令", file=sys.stderr)
        return 2
    rate = args.rate if args.rate is not None else ("1000" if args.python_only else "200")
    mode = args.mode
    output_path = Path(args.output) if args.output else _default_output_path("chronon")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    chronon_bin = _find_chronon_bin()
    try:
        argv = _build_record_argv(
            chronon_bin,
            output_path=output_path,
            command=command,
            rate=rate,
            duration=args.duration,
            mode=mode,
            python_only=args.python_only,
            native_only=args.native_only,
            subprocesses=not args.no_subprocesses,
            syscalls=not args.no_syscalls,
        )
    except ValueError as exc:
        print(f"参数错误：{exc}", file=sys.stderr)
        return 2

    env = _child_environ()
    res = subprocess.run(argv, env=env, check=False)
    if res.returncode != 0:
        return res.returncode

    if args.svg:
        svg_path = Path(args.svg)
        svg_path.parent.mkdir(parents=True, exist_ok=True)
        rep = subprocess.run(
            [chronon_bin, "replay", str(output_path), "-f", "flamegraph", "-o", str(svg_path)],
            check=False,
        )
        if rep.returncode != 0:
            return rep.returncode

    if not args.no_summary and output_path.is_file():
        prof = _read_profile_file(output_path)
        report = analyze_profile(prof, top=args.top, budget=args.budget)
        sys.stdout.write(_fit_analyze_budget(report, as_json=args.json, top=args.top, budget=args.budget))
    print(f"profile={output_path}", file=sys.stderr)
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    chronon_bin = _find_chronon_bin()
    if args.pid is not None:
        target_pid = args.pid
        target_desc = f"pid={target_pid}"
    else:
        try:
            tgt = discover_guard_target(scope_filter=args.scope)
        except LookupError as exc:
            print(f"定位目标失败：{exc}", file=sys.stderr)
            return 1
        target_pid = tgt.pid
        target_desc = f"scope={tgt.scope} pid={tgt.pid} cmd={tgt.cmdline[:120]}"
    print(f"[inspect] {target_desc}", file=sys.stderr)

    dump_argv = _build_dump_argv(
        chronon_bin,
        pid=target_pid,
        native_only=args.native_only,
        syscalls=not args.no_syscalls,
        subprocesses=not args.no_subprocesses,
        source_context=args.source_context,
    )
    dump_res = subprocess.run(dump_argv, capture_output=True, text=True, check=False)
    if dump_res.stdout:
        sys.stdout.write(dump_res.stdout)
    if dump_res.stderr:
        sys.stderr.write(dump_res.stderr)
    if dump_res.returncode != 0:
        combined = (dump_res.stdout + "\n" + dump_res.stderr).lower()
        if "permission" in combined or "eperm" in combined or "ptrace" in combined:
            print(
                "诊断：该进程启动早于 libchronon_ptracer.so 启用，或显式设置了 SIRUI_GUARD_PTRACER=0；"
                "新启动的 run_guarded.py / chronon-aid 任务已自动支持同 UID 热挂载。",
                file=sys.stderr,
            )
        return dump_res.returncode

    if args.sample_secs and args.sample_secs > 0:
        output_path = Path(args.output) if args.output else _default_output_path("chronon-inspect")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        rate = args.rate if args.rate is not None else ("1000" if args.python_only else "200")
        try:
            attach_argv = _build_attach_argv(
                chronon_bin,
                pid=target_pid,
                sample_secs=args.sample_secs,
                output_path=output_path,
                rate=rate,
                mode=args.mode,
                python_only=args.python_only,
                native_only=args.native_only,
                subprocesses=not args.no_subprocesses,
                syscalls=not args.no_syscalls,
            )
        except ValueError as exc:
            print(f"参数错误：{exc}", file=sys.stderr)
            return 2
        attach_res = subprocess.run(attach_argv, check=False)
        if attach_res.returncode != 0:
            return attach_res.returncode
        if output_path.is_file():
            prof = _read_profile_file(output_path)
            report = analyze_profile(prof, top=args.top, budget=args.budget)
            sys.stdout.write(_fit_analyze_budget(report, as_json=args.json, top=args.top, budget=args.budget))
        print(f"profile={output_path}", file=sys.stderr)
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    prof = _read_profile_file(Path(args.profile))
    report = analyze_profile(
        prof,
        process=args.process,
        thread=args.thread,
        focus=args.focus,
        top=args.top,
        budget=args.budget,
    )
    sys.stdout.write(_fit_analyze_budget(report, as_json=args.json, top=args.top, budget=args.budget))
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    before = analyze_profile(_read_profile_file(Path(args.before)), top=args.top, budget=args.budget)
    after = analyze_profile(_read_profile_file(Path(args.after)), top=args.top, budget=args.budget)
    diff = diff_reports(before, after, top=args.top, budget=args.budget)
    sys.stdout.write(_fit_diff_budget(diff, as_json=args.json, top=args.top, budget=args.budget))
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    chronon_bin = _find_chronon_bin()
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [chronon_bin, "replay", str(args.profile), "-f", args.format, "-o", str(out_path)],
        check=False,
    )
    return res.returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chronon-aid",
        description="思瑞量化研究 Chronon 剖析与热诊断工作流入口（兼容 Yama ptrace_scope=1）。",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_rec = sub.add_parser("record", help="运行并录制混合栈/多进程 binary profile，自动启用同 UID 热挂载。")
    p_rec.add_argument("-o", "--output", help="输出 .bin 路径（默认 /tmp/chronon-<user>-<timestamp>.bin）")
    p_rec.add_argument("--svg", help="同时导出火焰图 SVG 路径")
    p_rec.add_argument("-r", "--rate", help="采样频率（默认混合/原生 200Hz，纯 Python 1000Hz）")
    p_rec.add_argument("-d", "--duration", default="0", help="时长（如 30s；默认 0 直至退出）")
    p_rec.add_argument("--mode", default="all", choices=("wall", "cpu", "gil", "all", "exception"))
    p_rec.add_argument("--python-only", action="store_true")
    p_rec.add_argument("--native-only", action="store_true")
    p_rec.add_argument("--no-subprocesses", action="store_true")
    p_rec.add_argument("--no-syscalls", action="store_true")
    p_rec.add_argument("--no-summary", action="store_true")
    p_rec.add_argument("--top", type=int, default=12)
    p_rec.add_argument("--budget", type=int, default=8000)
    p_rec.add_argument("--json", action="store_true")
    p_rec.add_argument("command", nargs=argparse.REMAINDER)
    p_rec.set_defaults(func=_cmd_record)

    p_ins = sub.add_parser("inspect", help="对运行中的 PID 或最新 guard-*.scope 做热快照/采样。")
    grp = p_ins.add_mutually_exclusive_group()
    grp.add_argument("--pid", type=int, help="目标 PID")
    grp.add_argument("--scope", help="按子串匹配 guard-*.scope")
    grp.add_argument("--latest-guard", action="store_true", help="自动选择最新 guard-*.scope 业务根进程（默认）")
    p_ins.add_argument("--sample-secs", type=float, default=0.0, help="附加持续采样秒数（>0 时录制并输出摘要）")
    p_ins.add_argument("-o", "--output", help="附加采样 .bin 输出路径")
    p_ins.add_argument("-r", "--rate", help="附加采样频率")
    p_ins.add_argument("--mode", default="all", choices=("wall", "cpu", "gil", "all", "exception"))
    p_ins.add_argument("--python-only", action="store_true")
    p_ins.add_argument("--native-only", action="store_true")
    p_ins.add_argument("--no-subprocesses", action="store_true")
    p_ins.add_argument("--no-syscalls", action="store_true")
    p_ins.add_argument("--source-context", type=int, default=2)
    p_ins.add_argument("--top", type=int, default=12)
    p_ins.add_argument("--budget", type=int, default=8000)
    p_ins.add_argument("--json", action="store_true")
    p_ins.set_defaults(func=_cmd_inspect)

    p_ana = sub.add_parser("analyze", help="离线聚合 .bin profile，输出受字节预算约束的瓶颈摘要。")
    p_ana.add_argument("profile", help="Chronon .bin 文件路径")
    p_ana.add_argument("--process", type=int)
    p_ana.add_argument("--thread", type=int)
    p_ana.add_argument("--focus", help="按函数名或文件名子串聚焦 caller 与完整调用栈")
    p_ana.add_argument("--top", type=int, default=12)
    p_ana.add_argument("--budget", type=int, default=8000)
    p_ana.add_argument("--json", action="store_true")
    p_ana.set_defaults(func=_cmd_analyze)

    p_dif = sub.add_parser("diff", help="对比优化前后两份 .bin profile 的热点变化。")
    p_dif.add_argument("before", help="基准 .bin")
    p_dif.add_argument("after", help="候选 .bin")
    p_dif.add_argument("--top", type=int, default=12)
    p_dif.add_argument("--budget", type=int, default=8000)
    p_dif.add_argument("--json", action="store_true")
    p_dif.set_defaults(func=_cmd_diff)

    p_exp = sub.add_parser("export", help="将 .bin 导出为火焰图 SVG/gecko/speedscope 等格式。")
    p_exp.add_argument("profile", help="Chronon .bin 文件路径")
    p_exp.add_argument(
        "-f",
        "--format",
        default="flamegraph",
        choices=("flamegraph", "gecko", "speedscope", "chrometrace", "stackcollapse", "pprof", "binary"),
    )
    p_exp.add_argument("-o", "--output", required=True, help="导出文件路径")
    p_exp.set_defaults(func=_cmd_export)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
