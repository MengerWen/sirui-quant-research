"""多进程上下文安全护栏：默认拒绝裸 fork，仅在 Linux 单线程进程显式校验后允许 CoW fork。"""

from __future__ import annotations

import multiprocessing as mp
import os
from pathlib import Path
import sys


def current_process_thread_count() -> int | None:
    """读取 /proc/self/status 中的 Threads 计数；非 Linux 或不可读时返回 None。"""
    status_path = Path("/proc/self/status")
    try:
        for line in status_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("Threads:"):
                return int(line.split(":", 1)[1].strip())
    except (OSError, ValueError):
        return None
    return None


def safe_mp_context(
    prefer: str = "forkserver",
    *,
    allow_single_thread_fork: bool = False,
) -> mp.context.BaseContext:
    """返回安全的多进程上下文；Windows 固定 spawn，Linux 仅在单线程校验通过时允许 fork。"""
    if os.name == "nt" or sys.platform == "win32":
        return mp.get_context("spawn")
    if allow_single_thread_fork:
        threads = current_process_thread_count()
        if threads != 1:
            raise RuntimeError(
                f"仅允许在单线程进程（Threads == 1）下使用 fork 上下文，当前 Threads={threads!r}；"
                "请改用 forkserver 或 spawn。"
            )
        return mp.get_context("fork")
    if prefer not in ("forkserver", "spawn"):
        raise ValueError(
            f"禁止未经单线程校验使用 {prefer!r} 上下文；请使用 forkserver / spawn，"
            "或确认单线程后显式传 allow_single_thread_fork=True。"
        )
    return mp.get_context(prefer)
