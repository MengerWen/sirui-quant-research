from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest

from algobench.ml.contracts import ContractError


ROOT = Path(__file__).parents[3]
SCRIPT = ROOT / "scripts/benchmark_intraday_ml_raw_linear.py"


def _module():
    spec = importlib.util.spec_from_file_location("raw_linear_canary", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_real_canary_rejects_subminimum_daily_rankic_context(tmp_path: Path) -> None:
    module = _module()
    rows_per_date = 8
    dates = np.repeat(
        np.asarray([f"2025-01-{day:02d}" for day in range(1, 22)], dtype="U10"),
        rows_per_date,
    )
    path = tmp_path / "too-small.npz"
    np.savez(
        path,
        x=np.zeros((len(dates), 127), dtype=np.float64),
        y=np.linspace(-1.0, 1.0, len(dates), dtype=np.float64),
        row_dates=dates,
    )
    with pytest.raises(ContractError, match="frozen daily RankIC minimum"):
        module._context_input(path)
