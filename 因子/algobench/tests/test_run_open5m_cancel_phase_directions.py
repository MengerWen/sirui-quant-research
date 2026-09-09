from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import run_open5m_cancel_phase_directions as runner
from run_open5m_cancel_phase_panel import commit_day, day_identity


def panel():
    return pd.DataFrame([["2026-06-30", "000001", *([np.nan] + [0.2] * 23)]],
                        columns=["date", "code", *runner.cancel_phase_columns()])


def test_total_comparison_checks_missingness_and_values():
    frame = panel()
    assert runner.compare_total(frame, frame.copy())["max_absolute_error"] == 0
    changed = frame.copy()
    changed.iloc[0, 2] = 0
    with pytest.raises(AssertionError):
        runner.compare_total(changed, frame)
    changed = frame.copy()
    changed.iloc[0, 3] += 0.01
    with pytest.raises(AssertionError):
        runner.compare_total(changed, frame)


def test_direction_identity_prevents_cross_side_or_revision_reuse(tmp_path):
    base = day_identity("2026-06-30", ("000001",), "a" * 40, "b" * 64, {"source": "fixture"})
    identity = {**base, "direction": "buy", "direction_contract": runner.CONTRACT}
    frame = panel()
    commit_day(tmp_path / "day", identity, frame, frame[["date", "code"]], {})
    runner.check_direction_day(tmp_path / "day", "buy", "a" * 40, "b" * 64, base)
    for side, revision in (("sell", "a" * 40), ("buy", "c" * 40)):
        with pytest.raises(ValueError, match="identity mismatch"):
            runner.check_direction_day(tmp_path / "day", side, revision, "b" * 64, base)
