import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

path = Path(__file__).resolve().parents[3] / "scripts/compare_open5m_registered_panels.py"
spec = importlib.util.spec_from_file_location("registered_comparison", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_registered_comparison_aligns_keys_and_enforces_nan_and_relative_contract():
    left = pd.DataFrame(dict(date=["2026-04-22"] * 4, code=["1", "2", "3", "4"],
        f=[1., 0., np.nan, -2.], unrelated=[1.] * 4))
    right = left.drop(columns="unrelated").copy()
    right.loc[0, "f"] += 5e-13
    row = module.compare_registered(left, right.iloc[::-1], ["f"])[0]
    assert row["accepted_cells"] == 4 and row["exact_cells"] == 3
    right.loc[1, "f"] = 1e-30
    right.loc[2, "f"] = 0.
    row = module.compare_registered(left, right, ["f"])[0]
    assert row["outside_tolerance_cells"] == 2
    assert row["nan_mismatches"] == 1 and row["zero_reference_changed_cells"] == 1
    with pytest.raises(ValueError, match="keys differ"):
        module.compare_registered(left, right.iloc[:-1], ["f"])
    with pytest.raises(ValueError, match="duplicate"):
        module.compare_registered(pd.concat([left, left.iloc[:1]]), right, ["f"])
    with pytest.raises(ValueError, match="columns are missing"):
        module.compare_registered(left, right, ["missing"])
    right.loc[0, "f"] = np.inf
    with pytest.raises(ValueError, match="finite or NaN"):
        module.compare_registered(left, right, ["f"])
