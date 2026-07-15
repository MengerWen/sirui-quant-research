from __future__ import annotations

from pathlib import Path

import pytest

from clusterlob.cli import main
from clusterlob.config import load_config


def test_cli_requires_command() -> None:
    with pytest.raises(SystemExit):
        main([])


def test_config_run_names_are_separate(monkeypatch) -> None:
    monkeypatch.setenv("SIRUI_REPO_ROOT", str(Path(__file__).resolve().parents[3]))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(Path(__file__).resolve().parent / "_tmp_outputs"))
    smoke = load_config("configs/mvp_smoke.yaml")
    phase = load_config("configs/phase_a_000001.yaml")
    assert smoke.run_name == "mvp_smoke"
    assert phase.run_name == "phase_a_000001"
    assert len(phase.train_dates) == 15
    assert len(phase.test_dates) == 5
