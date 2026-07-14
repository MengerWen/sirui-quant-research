from __future__ import annotations

import pytest

from clusterlob.cli import main
from clusterlob.config import load_config


def test_cli_requires_command() -> None:
    with pytest.raises(SystemExit):
        main([])


def test_config_run_names_are_separate() -> None:
    smoke = load_config("configs/mvp_smoke.yaml")
    phase = load_config("configs/phase_a_000001.yaml")
    assert smoke.run_name == "mvp_smoke"
    assert phase.run_name == "phase_a_000001"
    assert len(phase.train_dates) == 15
    assert len(phase.test_dates) == 5
