from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import evaluate_open5m_cancel_phase_2026h1 as module
from algobench.interday_count_comparison import daily_cross_sectional_ics, summarise_daily_ics, ComparisonPeriod


def test_shared_ic_exactness_with_ties_missing_constants_and_small_samples():
    rng = np.random.default_rng(8)
    panels, labels = {}, {}
    for day, n in [("2026-01-05",40),("2026-04-01",45),("2026-06-30",29)]:
        panel = pd.DataFrame(rng.integers(0,5,size=(n,24)).astype(float), columns=module.cancel_phase_columns())
        panel.iloc[:3,0] = np.nan
        panel.iloc[:,1] = 1
        panel.iloc[:,2] = np.nan
        panel.insert(0,"code",[f"{i:06}" for i in range(n)])
        panel.insert(0,"date",day)
        label = panel[["date","code"]].copy()
        label[module.LABEL] = rng.normal(size=n)
        label.loc[0,module.LABEL] = np.nan
        panels[day], labels[day] = panel, label
    daily, summary = module.evaluate_frames(panels,labels)
    expected = pd.concat([daily_cross_sectional_ics(panels[d], labels[d],module.factor_metadata(),min_names=30,label_columns=(module.LABEL,)) for d in sorted(panels)],ignore_index=True).sort_values(["date","record_id"],kind="mergesort").reset_index(drop=True)
    pd.testing.assert_frame_equal(daily,expected)
    expected_summary = summarise_daily_ics(expected,periods=(ComparisonPeriod("2026H1","2026-01-05","2026-06-30"),),label_columns=(module.LABEL,))
    pd.testing.assert_frame_equal(summary.loc[summary.period.eq("2026H1")].reset_index(drop=True),expected_summary.reset_index(drop=True))
    bad = panels.copy()
    bad["2026-01-05"] = panels["2026-01-05"].assign(f01=0)
    with pytest.raises(ValueError,match="column"):
        module.evaluate_frames(bad,labels)
