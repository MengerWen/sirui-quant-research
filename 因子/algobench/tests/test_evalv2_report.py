from __future__ import annotations

import shutil
from pathlib import Path

import pandas as pd

from algobench.evalv2.registry import FactorEntry, Registry
from algobench.evalv2.report import (
    SCORECARD_V2_COLUMNS,
    assemble_scorecard_v2,
    assign_credibility_grades,
    write_factor_reports,
)


def test_assemble_stage_tables_produces_complete_scorecard_columns():
    scorecard = assemble_scorecard_v2(
        _registry(),
        selectivity_matrix=_selectivity(),
        event_sign_table=_events(),
        timescale_profile=_timescale(),
        reliability=_reliability(),
        params={"grade_A": {"event_hit": 0.8, "ts_pvalue": 0.05, "stability": 0.6}},
    )

    assert list(scorecard.columns) == SCORECARD_V2_COLUMNS
    assert set(scorecard["name"]) == {"factor_a", "factor_b", "factor_c", "factor_d"}
    row = scorecard.set_index("name").loc["factor_a"]
    assert row["event_sign_hits"] == 4
    assert bool(row["ts_distinguishable"]) is True
    assert row["credibility_grade"] == "A"


def test_grade_rules_cover_a_b_c_d():
    rows = pd.DataFrame(
        [
            _grade_row("a", "class_specific", 4, 5, True, 0.01, 0.8),
            _grade_row("b", "class_leaning", 0, 0, True, 0.01, 0.2),
            _grade_row("c", "generic_algo_activity", 0, 0, False, 0.5, 0.2, claimed_class="generic"),
            _grade_row("d", "no_anchor_signal", 0, 0, False, 0.5, 0.2),
        ]
    )

    graded = assign_credibility_grades(rows, params={"grade_A": {"event_hit": 0.8, "ts_pvalue": 0.05, "stability": 0.6}})

    assert graded.set_index("name").loc["a", "credibility_grade"] == "A"
    assert graded.set_index("name").loc["b", "credibility_grade"] == "B"
    assert graded.set_index("name").loc["c", "credibility_grade"] == "C"
    assert graded.set_index("name").loc["d", "credibility_grade"] == "D"


def test_report_generator_writes_markdown():
    scorecard = assign_credibility_grades(pd.DataFrame([_grade_row("factor_a", "class_specific", 4, 5, True, 0.01, 0.8)]))
    out_dir = _report_tmp_dir()

    paths = write_factor_reports(scorecard, out_dir)

    assert len(paths) == 1
    text = paths[0].read_text(encoding="utf-8")
    assert "# factor_a" in text
    assert "五层证据" in text


def test_report_generator_filters_to_requested_factor():
    scorecard = assign_credibility_grades(
        pd.DataFrame(
            [
                _grade_row("factor_a", "class_specific", 4, 5, True, 0.01, 0.8),
                _grade_row("factor_b", "class_leaning", 0, 0, True, 0.01, 0.2),
            ]
        )
    )
    out_dir = _report_tmp_dir()

    paths = write_factor_reports(scorecard, out_dir, factor_names=["factor_b"])

    assert [p.name for p in paths] == ["factor_b.md"]
    assert not (out_dir / "evalv2" / "reports" / "factor_a.md").exists()


def _registry() -> Registry:
    return Registry(
        entries=(
            _entry("factor_a", "active"),
            _entry("factor_b", "active"),
            _entry("factor_c", "generic"),
            _entry("factor_d", "active"),
        )
    )


def _entry(name: str, claimed_class: str) -> FactorEntry:
    return FactorEntry(
        name=name,
        method_family="fixture",
        claimed_class=claimed_class,
        claimed_mechanism="fixture",
        scale="stock_day",
        direction="high_is_more",
        features_used=("trade_aggressiveness",),
        cost_tier="lite",
    )


def _selectivity() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"name": "factor_a", "anchor_class": "active", "d": 2.0, "class_verdict": "class_specific", "actual_class": "active", "liquidity_variant_flag": False, "selectivity": 3.0, "r2_controls_strict": 0.1},
            {"name": "factor_b", "anchor_class": "active", "d": 1.0, "class_verdict": "class_leaning", "actual_class": "active", "liquidity_variant_flag": False, "selectivity": 1.5, "r2_controls_strict": 0.1},
            {"name": "factor_c", "anchor_class": "active", "d": 0.5, "class_verdict": "generic_algo_activity", "actual_class": "active", "liquidity_variant_flag": False, "r2_controls_strict": 0.1},
            {"name": "factor_d", "anchor_class": "active", "d": 0.0, "class_verdict": "no_anchor_signal", "actual_class": "", "liquidity_variant_flag": False, "r2_controls_strict": 0.1},
        ]
    )


def _events() -> pd.DataFrame:
    rows = [{"factor": "factor_a", "sign_hit": i < 4, "event_id": f"e{i}", "reason": ""} for i in range(5)]
    return pd.DataFrame(rows)


def _timescale() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"factor": "factor_a", "row_type": "factor_summary", "sample": "delta", "ts_life_ks": 0.4, "ts_life_wasserstein": 0.2, "ts_life_pvalue": 0.01, "ts_life_median_high": 0.4, "ts_life_median_base": 2.0, "ts_shift": "shorter", "ts_distinguishable": True, "ts_pvalue": 0.01, "ts_evidence_used": "lifetime", "reason": ""},
            {"factor": "factor_b", "row_type": "factor_summary", "sample": "delta", "ts_life_ks": 0.3, "ts_life_wasserstein": 0.1, "ts_life_pvalue": 0.01, "ts_life_median_high": 0.5, "ts_life_median_base": 1.5, "ts_shift": "shorter", "ts_distinguishable": True, "ts_pvalue": 0.01, "ts_evidence_used": "lifetime", "reason": ""},
        ]
    )


def _reliability() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"name": "factor_a", "stability_spearman": 0.8, "redundancy_mean": 0.2, "incremental_anchor_beta": 0.3, "reliability_reason": ""},
            {"name": "factor_b", "stability_spearman": 0.2, "redundancy_mean": 0.2, "incremental_anchor_beta": 0.1, "reliability_reason": ""},
        ]
    )


def _grade_row(
    name: str,
    verdict: str,
    hits: int,
    total: int,
    ts_distinguishable: bool,
    ts_pvalue: float,
    stability: float,
    *,
    claimed_class: str = "active",
) -> dict[str, object]:
    return {
        "name": name,
        "claimed_class": claimed_class,
        "mechanism": "fixture",
        "scale": "stock_day",
        "cost_tier": "lite",
        "class_verdict": verdict,
        "event_sign_hits": hits,
        "event_sign_total": total,
        "ts_distinguishable": ts_distinguishable,
        "ts_life_ks": 0.4 if ts_distinguishable else 0.0,
        "ts_shift": "shorter" if ts_distinguishable else "similar",
        "ts_pvalue": ts_pvalue,
        "ts_evidence_used": "lifetime",
        "stability_spearman": stability,
        "liquidity_variant_flag": False,
        "caveats": "",
    }


def _report_tmp_dir() -> Path:
    path = Path(__file__).with_name("_tmp_evalv2_report_output")
    if path.exists():
        shutil.rmtree(path)
    return path
