from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/benchmark_intraday_ml_mixed_scheduler.py"


def _module():
    spec = importlib.util.spec_from_file_location("mixed_scheduler_canary", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_main_executes_clean_checkout_preflight(monkeypatch, tmp_path: Path) -> None:
    module = _module()
    revision = "9" * 40
    calls: list[tuple[str, ...]] = []

    def check_output(argv, *, cwd, text):
        calls.append(tuple(argv))
        assert cwd == ROOT
        assert text is True
        return f"{revision}\n" if argv[-2:] == ["rev-parse", "HEAD"] else ""

    monkeypatch.setattr(module.subprocess, "check_output", check_output)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(SCRIPT),
            "--task-manifest", str(tmp_path / "tasks.json"),
            "--ae-input", str(tmp_path / "ae.npz"),
            "--output-root", str(tmp_path),
            "--expected-revision", revision,
        ],
    )

    with pytest.raises(RuntimeError, match="output root must be absent"):
        module.main()

    assert calls == [
        ("git", "rev-parse", "HEAD"),
        ("git", "status", "--porcelain=v1"),
    ]
