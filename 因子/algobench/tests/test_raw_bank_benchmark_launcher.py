import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


def test_single_stock_reference_keeps_formal_and_populated_diagnostics():
    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location("raw_bank_benchmark_launcher",
        root / "reports/2026-09/2026-09-11-old-factor-300s-evidence/benchmark_launcher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    current = pd.DataFrame({"code": ["002202"], "formal": [.5]})
    previous = pd.DataFrame({"code": ["000001", "002202"], "formal": [.3, .5],
        "diag__empty": [np.nan, np.nan]})
    pd.testing.assert_frame_equal(module.diagnostic_reference_panel(current, previous, "002202"), current)
    for changed in (previous.assign(diag__empty=[np.nan, 1.]), previous.assign(other_formal=np.nan)):
        with pytest.raises(ValueError, match="cannot omit"):
            module.diagnostic_reference_panel(current, changed, "002202")
