import numpy as np
import pandas as pd
import pytest

from algobench.formal_raw_bank_evaluation import evaluate_factor, mean_uncertainty, quantile_groups, shape_bins, interval_overlaps


def test_average_rank_ties_are_kept_together_and_groups_are_independent():
    values = [0, 0, 0, 1]
    np.testing.assert_array_equal(quantile_groups(values, 10), [4, 4, 4, 9])
    np.testing.assert_array_equal(quantile_groups(values, 40), [19, 19, 19, 39])


def test_signed_fixed_bins_keep_boundaries_and_overflow_separate():
    bins, edges = shape_bins([-2, -1, -.98, 0, 1, 2, np.nan], [-1, 1])
    np.testing.assert_array_equal(bins, [-1, 0, 1, 50, 99, -1, -1])
    assert len(edges) == 101


def test_day_equal_means_differ_from_pooled_and_empty_bins_remain():
    frame = pd.DataFrame(dict(date=["2024-01-02"] * 3 + ["2024-01-03"],
        code=["1", "2", "3", "1"], value=[.5]*4, **{"return": [0, 0, 0, 1]}))
    tables = evaluate_factor(frame, domain=[0, 1])
    shape = tables["shape"]
    assert len(shape) == 100 and shape["observation_count"].sum() == 4
    active = shape.loc[shape["bin_id"] == 50].iloc[0]
    assert active["mean_forward_return_daily_equal"] == .5
    assert active["standard_error"] == .5
    assert shape.loc[shape["bin_id"] == 0, "mean_forward_return_daily_equal"].isna().all()
    assert len(tables["group_summary"]) == 100
    assert len(tables["overlaps"]) == 2 * (100 + 1600)


def test_uncertainty_and_degenerate_overlap_are_explicit():
    assert np.isnan(mean_uncertainty([1])["standard_error"])
    result = mean_uncertainty([0, 1, 0], nw_lag=1)
    assert result["newey_west_standard_error"] == pytest.approx(np.sqrt(2/81))
    rows = pd.DataFrame(dict(interval_low=[0, 0, 1], interval_high=[0, 2, 3]))
    overlap = interval_overlaps(rows)
    assert np.isnan(overlap.iloc[0]["overlap_ratio"])
    assert overlap.loc[(overlap.group_a == 1) & (overlap.group_b == 2), "overlap_ratio"].iloc[0] == .5


def test_missing_return_does_not_remove_factor_distribution_observations():
    frame = pd.DataFrame(dict(date=["2024-01-02"]*4, code=list("abcd"),
        value=[0, 1, np.nan, 2], **{"return": [np.nan, .1, .2, .3]}))
    shape = evaluate_factor(frame, domain=[0, 1])["shape"]
    assert shape.observation_count.sum() == 2
    assert shape.missing_factor_count.iloc[0] == 1
    assert shape.overflow_count.iloc[0] == 1
    assert shape.missing_return_count.iloc[0] == 1


def test_all_missing_factor_keeps_empty_groups_and_ic_schema():
    frame = pd.DataFrame(dict(date=["2024-01-02"],code=["000001"],value=[np.nan],**{"return":[.1]}))
    tables = evaluate_factor(frame, domain=[0,1])
    assert len(tables["group_daily"]) == 50
    assert tables["group_summary"]["mean"].isna().all()
    assert tables["group_summary"].empty_date_count.eq(1).all()
    assert "rank_ic" in tables["daily_ic"]


def test_registry_domains_and_scientific_plot_export(tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[3]/"scripts"))
    from evaluate_open5m_raw_bank import factor_metadata, render_plots
    _, metadata = factor_metadata()
    assert len(metadata) == 284
    assert all(row["domain"] == [-1.,1.] for row in metadata if row["logical_factor_id"].startswith("f87_"))
    assert all(row["domain"] == [-1.,1.] for row in metadata if row.get("component_id") == "p34_maker_minus_taker")
    assert all(row["domain"] == [0.,1.] for row in metadata if row.get("component_id") == "p36_directional_taker_net")
    frame=pd.DataFrame(dict(date=["2024-01-02"]*40+["2024-01-03"]*40,
        code=[str(i) for i in range(40)]*2,value=list(np.linspace(-1,1,40))*2,**{"return":np.linspace(-.01,.01,80)}))
    tables=evaluate_factor(frame,domain=[-1,1])
    render_plots(tables,tmp_path,"test_signed_factor","test_return",["2024-01-02","2024-01-03"])
    assert (tmp_path/"shape.png").stat().st_size > 1000
    assert (tmp_path/"groups.png").stat().st_size > 1000


def test_diagnostic_export_reads_compact_retention_tables(tmp_path):
    import hashlib
    import json
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    from evaluate_open5m_raw_bank import export_diagnostics

    retained = tmp_path / "retained"
    retained.mkdir()
    tables = {
        "stock_conditions": pd.DataFrame({"date": ["2024-01-02"], "code": ["000001"]}),
        "missing_evidence": pd.DataFrame({"date": [], "code": [], "evidence": []}),
    }
    records = {}
    for name, frame in tables.items():
        path = retained / f"diagnostic__{name}.parquet"
        frame.to_parquet(path, index=False)
        records[name] = {
            "path": path.name, "rows": len(frame), "columns": list(frame.columns),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            **({"representation": "additive_strata_v1"}
               if name == "missing_evidence" else {}),
        }
    receipt_path = retained / "retention.json"
    receipt_path.write_text(json.dumps({
        "diagnostics_status": "complete", "diagnostic_tables": records,
    }))
    source = {
        "date": "2024-01-02", "path": str(receipt_path),
        "file_sha256": hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
        "artifact": "compact_retention_receipt",
    }
    hot = tmp_path / "hot"
    hot.mkdir()
    result = export_diagnostics(
        {"dates": ["2024-01-02"], "factor_manifest_files": [source]},
        tmp_path / "evaluation", hot,
    )
    assert result == {"date_count": 1, "stock_count": 1, "missing_evidence_rows": 0}
    exported = json.loads(
        (tmp_path / "evaluation/diagnostics/2024-01-02/receipt.json").read_text()
    )
    assert exported["table_representations"] == {
        "missing_evidence": "additive_strata_v1"
    }
