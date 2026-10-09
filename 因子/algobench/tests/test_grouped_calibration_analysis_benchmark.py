"""科学字段逐表对照，回归耗时另作性能证据。"""
from pathlib import Path
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from benchmark_grouped_calibration_analysis import compare_tables


@pytest.mark.parametrize("changed_science", [False, True])
def test_table_comparison_checks_science_with_independent_runtime(tmp_path, changed_science):
    a, b = tmp_path / "reference", tmp_path / "optimized"
    (a / "tables").mkdir(parents=True)
    (b / "tables").mkdir(parents=True)
    names = ["prediction_fits", "prediction_scores"] + ["diagnostic_" + str(i) for i in range(19)]
    for name in names:
        reference = pd.DataFrame({"kernel": ["theta_events"], "score": [.3]})
        optimized = reference.copy()
        if name in ("prediction_fits", "prediction_scores"):
            reference["seconds"], optimized["seconds"] = 10., 2.
        if name == "prediction_scores" and changed_science:
            optimized["score"] = .31
        reference.to_parquet(a / "tables" / (name + ".parquet"), index=False)
        optimized.to_parquet(b / "tables" / (name + ".parquet"), index=False)
    if changed_science:
        with pytest.raises(AssertionError):
            compare_tables(a, b, atol=1e-8)
    else:
        assert len(compare_tables(a, b, atol=1e-8)) == 21
