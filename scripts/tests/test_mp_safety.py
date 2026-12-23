"""_mp_safety.py 的跨平台与单线程 fork 门禁测试。"""

from __future__ import annotations

from pathlib import Path
import sys
import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _mp_safety  # noqa: E402


def test_windows_forces_spawn(monkeypatch) -> None:
    captured: list[str] = []
    monkeypatch.setattr(_mp_safety.os, "name", "nt")
    monkeypatch.setattr(_mp_safety.mp, "get_context", lambda method: captured.append(method) or method)
    assert _mp_safety.safe_mp_context(prefer="forkserver") == "spawn"
    assert _mp_safety.safe_mp_context(allow_single_thread_fork=True) == "spawn"
    assert captured == ["spawn", "spawn"]


def test_linux_single_thread_fork_and_rejections(monkeypatch) -> None:
    captured: list[str] = []
    monkeypatch.setattr(_mp_safety.os, "name", "posix")
    monkeypatch.setattr(_mp_safety.sys, "platform", "linux")
    monkeypatch.setattr(_mp_safety.mp, "get_context", lambda method: captured.append(method) or method)

    assert _mp_safety.safe_mp_context() == "forkserver"
    assert _mp_safety.safe_mp_context("spawn") == "spawn"

    with pytest.raises(ValueError, match="禁止未经单线程校验"):
        _mp_safety.safe_mp_context("fork")

    monkeypatch.setattr(_mp_safety, "current_process_thread_count", lambda: 1)
    assert _mp_safety.safe_mp_context(allow_single_thread_fork=True) == "fork"

    monkeypatch.setattr(_mp_safety, "current_process_thread_count", lambda: 2)
    with pytest.raises(RuntimeError, match="Threads=2"):
        _mp_safety.safe_mp_context(allow_single_thread_fork=True)

    monkeypatch.setattr(_mp_safety, "current_process_thread_count", lambda: None)
    with pytest.raises(RuntimeError, match="Threads=None"):
        _mp_safety.safe_mp_context(allow_single_thread_fork=True)
