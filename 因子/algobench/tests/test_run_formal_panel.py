from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "run_formal_panel.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("run_formal_panel_cli", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ([], None),
        (["--compute-workers", "2"], 2),
    ],
)
def test_cli_forwards_optional_compute_workers(monkeypatch, arguments, expected):
    module = _load_module()
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda path: object())

    def fake_run_formal_panel(cfg, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            dates=(),
            processed_dates=(),
            skipped_dates=(),
            failed_dates=(),
        )

    monkeypatch.setattr(module, "run_formal_panel", fake_run_formal_panel)

    assert module.main(arguments) == 0
    assert captured["compute_workers"] is expected
