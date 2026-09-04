from __future__ import annotations

import json
from pathlib import Path
import sys

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from render_c7_exact_depth_pattern_report import PLOT_NAMES, render_report


def _fixture(root: Path) -> None:
    tables = root / "tables"
    tables.mkdir(parents=True)
    joint_rows = []
    for relation in ("Q<D", "Q=D", "Q>D"):
        for status in ("no_exact_depletion_no_penetration", "exact_best_depletion", "penetrated_next_level"):
            joint_rows.append({"scope_type": "all", "scope_value": "all", "q_relation": relation, "execution_status": status, "order_count": 1, "order_mass": 1/9})
    pd.DataFrame(joint_rows).to_parquet(tables / "joint_relation_execution.parquet", index=False)
    subsets = (
        ("ratio_exact_submit_qty", "common_qty"),
        ("exact_depletion_depth_qty", "depth_qty"),
        ("ratio_exact_and_depletion_qty", "common_qty"),
        ("depletion_with_q_gt_d_submit_qty", "submit_qty"),
        ("depletion_with_q_gt_d_depth_qty", "depth_qty"),
    )
    rows = []
    quantities = (100, 157, 500, 100_000_003)
    for subset, role in subsets:
        for rank, qty in enumerate(quantities, start=1):
            rows.append({"scope_type": "all", "scope_value": "all", "event_subset": subset, "quantity_role": role, "qty": qty, "order_count": 5-rank, "order_mass": (5-rank)/10, "qty_rank": rank})
    pd.DataFrame(rows).to_parquet(tables / "qty_frequency_exact.parquet", index=False)
    pd.DataFrame({"offset_ms": [-100, 0, 100], "is_future_descriptive": [False, False, True], "eligible_orders": [9]*3, "observable_orders": [9]*3, "exact_qty_match_orders": [1,3,2], "q_lt_d_orders": [3]*3, "q_eq_d_orders": [3]*3, "q_gt_d_orders": [3]*3, "exact_qty_match_mass": [1/9,3/9,2/9]}).to_parquet(tables / "lagged_depth_match.parquet", index=False)
    pd.DataFrame({"dimension_type": ["ord_type", "price_reach"], "side": ["B", "S"], "dimension_value": ["L", "best_only"], "q_relation": ["Q=D", "Q>D"], "execution_status": ["exact_best_depletion", "penetrated_next_level"], "order_count": [3,2], "order_mass": [1.0,1.0]}).to_parquet(tables / "order_type_price_reach.parquet", index=False)
    (root / "run_manifest.json").write_text(json.dumps({"revision": "a"*40}), encoding="utf-8")


def test_renderer_creates_all_seven_plots_and_html(tmp_path: Path) -> None:
    _fixture(tmp_path)
    output = render_report(run_root=tmp_path)
    assert output.is_file()
    assert all((tmp_path / "plots" / name).is_file() for name in PLOT_NAMES)


def test_every_exact_qty_row_is_drawn_without_top_n_filter(tmp_path: Path) -> None:
    _fixture(tmp_path)
    render_report(run_root=tmp_path)
    manifest = json.loads((tmp_path / "plots/plot_manifest.json").read_text())
    assert manifest["all_exact_quantity_rows_drawn"] is True
    assert manifest["quantity_points_by_plot"][PLOT_NAMES[1]] == 4


def test_qty_plot_uses_exact_qty_not_binned_centers(tmp_path: Path) -> None:
    _fixture(tmp_path)
    render_report(run_root=tmp_path)
    html = (tmp_path / "c7_exact_depth_pattern.html").read_text()
    assert "100000003" in html and "157" in html


def test_joint_table_numbers_equal_source_parquet(tmp_path: Path) -> None:
    _fixture(tmp_path)
    render_report(run_root=tmp_path)
    html = (tmp_path / "c7_exact_depth_pattern.html").read_text()
    assert html.count(">1<") >= 9


def test_lag_chart_marks_future_offsets_as_descriptive(tmp_path: Path) -> None:
    _fixture(tmp_path)
    render_report(run_root=tmp_path)
    assert "Positive offsets in the lag table are descriptive only" in (tmp_path / "c7_exact_depth_pattern.html").read_text()


def test_report_contains_no_null_factor_return_or_identity_claim(tmp_path: Path) -> None:
    _fixture(tmp_path)
    output = render_report(run_root=tmp_path)
    text = output.read_text().casefold()
    for token in ("factor", "forward return", "algorithm identity"):
        assert token not in text
