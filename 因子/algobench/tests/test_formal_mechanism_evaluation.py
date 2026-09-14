import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

from algobench.formal_mechanism_evaluation import (
    stock_strata, reduce_diagnostic_day, combine_diagnostic_sums,
    diagnostic_rates, panel_dominance, evaluate_mechanisms, TABLE_KEYS,
    winner_source_weights, read_additive_diagnostic,
)
from algobench.formal_raw_bank_diagnostics import diagnostic_tables
from algobench.formal_raw_bank_startup import file_identity
from test_formal_raw_bank_diagnostics import example


def runtime():
    return dict(structural_calibration=dict(parameter_groups=dict(f85_depth_scale=dict(values=dict(
        stock_metadata={"000001":dict(exchange="XSHE",board="Main",liquidity="low")})))))


def test_frozen_strata_preserve_missing_inputs_and_global_fallback():
    tables = diagnostic_tables(example())
    strata = stock_strata(tables["stock_conditions"], runtime()).set_index("code")
    assert strata.loc["000001", "liquidity"] == "low"
    assert strata.loc["000002", "liquidity"] == "global"
    assert strata.loc["000002", "spread_ticks"] == "-1"
    reduced = reduce_diagnostic_day("stock_conditions", tables["stock_conditions"], strata.reset_index())
    all_rows = reduced.loc[("all","all")]
    assert all_rows.stock_days == 2 and all_rows.available_stock_days == 1


def test_observation_weighted_winner_rate_is_not_mean_of_daily_rates():
    strata = stock_strata(diagnostic_tables(example())["stock_conditions"], runtime())
    total = None
    for win, observed in ((9,10),(1,2)):
        frame = pd.DataFrame([dict(date="2026-04-22",code="000001",mechanism_group="all",side="buy",
            member="a",winning_orders=win,observable_orders=observed,public_orders=20)])
        total = combine_diagnostic_sums(total, reduce_diagnostic_day("mechanism_winners",frame,strata))
    rows = diagnostic_rates("mechanism_winners",total)
    row = rows.loc[rows.dimension.eq("all")].iloc[0]
    assert row.winner_share_observable == 10/12
    assert row.winner_share_public == .25


def test_compact_additive_table_preserves_exact_sums():
    strata = stock_strata(diagnostic_tables(example())["stock_conditions"], runtime())
    raw = pd.DataFrame([
        dict(date="2026-04-22", code="000001", mechanism_group="all", side="buy",
             member="a", winning_orders=9, observable_orders=10, public_orders=20),
    ])
    expected = reduce_diagnostic_day("mechanism_winners", raw, strata)
    restored = read_additive_diagnostic(
        "mechanism_winners", expected.reset_index()
    )
    pd.testing.assert_frame_equal(restored, expected)


def test_winner_source_concentration_retains_zero_sources_and_missing_concentration():
    rows = []
    for year, counts in [('2024', [9, 1, 0]), ('2025', [10, 0, 0])]:
        for code, count in zip(['000001','000002','000003'], counts):
            for member, wins in [('active', count), ('zero', 0)]:
                rows.append(dict(dimension='year_stock', stratum=year+'/'+code,
                    mechanism_group='all', side='buy', member=member,
                    winning_orders=wins, observable_orders=10, public_orders=12))
    weights, summary = winner_source_weights(pd.DataFrame(rows))
    assert len(weights) == 12
    row = summary.loc[summary.year.eq('2024') & summary.member.eq('active')].iloc[0]
    assert row.stock_source_hhi == pytest.approx(.82)
    assert row.maximum_stock_source_share == .9
    assert row.observed_sources == 3 and row.positive_sources == 2
    assert row.year_source_share == .5
    assert summary.loc[summary.member.eq('zero'), 'stock_source_hhi'].isna().all()
    assert weights.loc[weights.member.eq('zero'), 'stock_source_share'].isna().all()


def dominance_panel(dates):
    rows = []
    for day in dates:
        row = dict(date=day,code="000001")
        for side in ("buy","sell"):
            for name,value in (("f54_algo_union_strength",.8),("f55_algo_family_breadth",.4),
                ("f56_algo_second_strongest_family",.5),("f57_algo_third_strongest_family",.2)):
                row[name+f"__side_{side}__den_all_orders__win_0930_0935"] = value
        rows.append(row)
    return pd.DataFrame(rows)


def test_panel_dominance_keeps_missing_pairs_and_rejects_violations():
    frame = dominance_panel(["2026-04-22"])
    assert panel_dominance(frame).violations.sum() == 0
    key="f57_algo_third_strongest_family__side_buy__den_all_orders__win_0930_0935"
    frame[key]=np.nan
    assert panel_dominance(frame).paired_stock_days.sum()==5
    frame[key]=.9
    with pytest.raises(ValueError,match="algebraic dominance"):
        panel_dominance(frame)


def test_complete_diagnostic_summary_and_checksum_resume(tmp_path):
    sys.path.insert(0,str(Path(__file__).resolve().parents[3]/"scripts"))
    from evaluate_open5m_raw_bank import export_diagnostics, publish_outputs
    source=example()
    source["stock_proxy_bank_telemetry"][0]["response_template_winners"]["by_factor_side"]=[
        dict(factor_id="r1",side_code=1,order_count=1,score=dict(count=1,total=.5,quantiles={"0.5":.5}))]
    path=tmp_path/"day.json"
    path.write_text(json.dumps(source))
    accepted=dict(dates=[source["date"]],factor_manifest_files=[dict(date=source["date"],**file_identity(path))])
    root,hot=tmp_path/"results",tmp_path/"hot"
    hot.mkdir()
    export_diagnostics(accepted,root,hot)
    parameters=tmp_path/"runtime.json"
    parameters.write_text(json.dumps(runtime()))
    effective=dict(runtime=file_identity(parameters))
    panel=dominance_panel(accepted["dates"])
    result=evaluate_mechanisms(panel,accepted,effective,root,hot,publish_outputs=publish_outputs)
    assert result["passed"] and len(result["tables"])==len(TABLE_KEYS)
    coverage=pd.read_parquet(root/"mechanism_diagnostics/component_coverage.parquet")
    row=coverage.loc[coverage.dimension.eq("all") & coverage.kind.eq("window_state")].iloc[0]
    assert row.coverage_all_formal_stock_days==.5
    assert row.coverage_available_stock_days==1.
    identity=file_identity(root/"mechanism_diagnostics/result.json")
    assert evaluate_mechanisms(panel,accepted,effective,root,hot,publish_outputs=publish_outputs)==result
    assert file_identity(root/"mechanism_diagnostics/result.json")==identity
    changed=root/"mechanism_diagnostics/candidate_matching.parquet"
    changed.write_bytes(b"corrupt")
    with pytest.raises(ValueError,match="resume identity or files"):
        evaluate_mechanisms(panel,accepted,effective,root,hot,publish_outputs=publish_outputs)
