from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "evaluate_open5m_count_proxy_bank.py"
SPEC = importlib.util.spec_from_file_location("evaluate_open5m_proxy", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)
LABEL = "ret_intraday_vwap_0944_0945_from_d1_0935_last"


def _frames(days: tuple[str, ...], names: int = 30):
    panels = {}
    labels = {}
    for offset, day in enumerate(days):
        value = np.arange(names, dtype=np.float64) + offset
        identity = {
            "date": [day] * names,
            "code": [f"{index:06d}" for index in range(names)],
        }
        panels[day] = pd.DataFrame(
            {**identity, "factor_up": value, "factor_down": -value}
        )
        labels[day] = pd.DataFrame({**identity, LABEL: value * (offset + 1)})
    metadata = pd.DataFrame(
        [
            {
                "record_id": factor,
                "short_alias": factor,
                "formal_column": factor,
                "aggregation": "count",
            }
            for factor in ("factor_up", "factor_down")
        ]
    )
    return panels, labels, metadata


def test_q2_summary_reuses_pearson_spearman_and_raw_icir() -> None:
    panels, labels, metadata = _frames(("2026-04-01", "2026-04-02"))
    daily, summary = MODULE.evaluate_daily_frames(
        panels,
        labels,
        factor_metadata=metadata,
        return_column=LABEL,
        run_kind="q2",
        start="2026-04-01",
        end="2026-06-30",
    )
    up = daily.loc[daily["record_id"].eq("factor_up")]
    down = daily.loc[daily["record_id"].eq("factor_down")]
    assert np.allclose(up["pearson_ic"], 1.0)
    assert np.allclose(up["rank_ic"], 1.0)
    assert np.allclose(down["pearson_ic"], -1.0)
    assert list(summary.columns).index("Rank_IC") == list(summary.columns).index("IC") + 1
    assert list(summary.columns).index("ICIR") == list(summary.columns).index("IC") + 2
    assert summary["ICIR"].isna().all()  # zero daily Rank-IC variance


def test_canary_never_fabricates_icir_and_min_names_is_30() -> None:
    panels, labels, metadata = _frames(("2026-04-01",))
    _, summary = MODULE.evaluate_daily_frames(
        panels,
        labels,
        factor_metadata=metadata,
        return_column=LABEL,
        run_kind="canary",
        start="2026-04-01",
        end="2026-04-01",
    )
    assert summary["ICIR"].isna().all()

    short_panels, short_labels, metadata = _frames(("2026-04-01",), names=29)
    daily, _ = MODULE.evaluate_daily_frames(
        short_panels,
        short_labels,
        factor_metadata=metadata,
        return_column=LABEL,
        run_kind="canary",
        start="2026-04-01",
        end="2026-04-01",
    )
    assert daily[["pearson_ic", "rank_ic"]].isna().all(axis=None)


def test_rejects_any_nonfrozen_label() -> None:
    panels, labels, metadata = _frames(("2026-04-01",))
    with pytest.raises(ValueError, match="permits only"):
        MODULE.evaluate_daily_frames(
            panels,
            labels,
            factor_metadata=metadata,
            return_column="future_return",
            run_kind="canary",
            start="2026-04-01",
            end="2026-04-01",
        )
