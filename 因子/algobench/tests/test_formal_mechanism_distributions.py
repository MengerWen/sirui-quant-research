import numpy as np
import pandas as pd
import pytest

from algobench.formal_mechanism_distributions import (
    METRICS, KEYS, distribution_counts, reduce_order_distribution,
    combine_distribution_counts, annual_distribution_table,
)


def test_distribution_bins_preserve_zero_endpoints_and_outside_population():
    values = [0., 1., .01, np.nextafter(.01, 0.), np.nan, np.inf, -.1, 1.1]
    counts, special, edges = distribution_counts(values)
    assert counts[0] == 2 and counts[1] == 1 and counts[99] == 1
    assert special == {-1:2, -2:1, -3:1}
    assert edges[0] == 0 and edges[-1] == 1
    from algobench.formal_raw_consensus_audit import value_summary
    boundary_values = np.r_[edges, np.nextafter(edges, -np.inf), np.nextafter(edges, np.inf), np.nan]
    expected, special, _ = distribution_counts(boundary_values)
    actual = value_summary(boundary_values, histogram_domain=(0., 1.))["fixed_histogram"]
    np.testing.assert_array_equal(actual["counts"], expected)
    assert [actual[name] for name in ("missing_count", "underflow_count", "overflow_count")] == list(special.values())


def sample():
    return pd.DataFrame(dict(mechanism_group=[0]*5, side_code=[1]*5,
        maximum=[0., .5, 1., np.nan, .5], runner_up=[np.nan, .5, .3, np.nan, .1]))


def test_chunk_and_row_order_preserve_every_order_and_missing_runner():
    frame = sample()
    whole = reduce_order_distribution("raw_consensus_orders", frame, ["all"])
    chunked = None
    for positions in np.array_split(np.arange(len(frame))[::-1], 4):
        chunked = combine_distribution_counts(chunked,
            reduce_order_distribution("raw_consensus_orders", frame.iloc[positions], ["all"]))
    pd.testing.assert_frame_equal(whole.sort_index(), chunked.sort_index())
    assert whole.groupby(level="metric")["count"].sum().eq(5).all()
    assert whole.loc[("raw_consensus_orders", "all", "buy", "winner_gap", -1), "count"] == 2
    with pytest.raises(ValueError, match="unknown consensus group"):
        reduce_order_distribution("raw_consensus_orders", frame, [])


def test_annual_pooled_counts_differ_from_equal_date_probability():
    a = sample().iloc[:1]
    b = pd.concat([sample().iloc[2:3]]*9, ignore_index=True)
    one = reduce_order_distribution("raw_consensus_orders", a, ["all"])
    nine = reduce_order_distribution("raw_consensus_orders", b, ["all"])
    result = annual_distribution_table([("2024-01-02", one), ("2024-01-03", nine), ("2026-01-05", one)])
    row = result.loc[result.year.eq("2024") & result.metric.eq("maximum") & result.bin_id.eq(0)].iloc[0]
    assert row.pooled_observation_share == .1
    assert row.mean_daily_probability == .5 and row.observed_date_count == 2
    assert set(result.year) == {"2024", "2026H1"}
    assert result.groupby(["year", *KEYS[:-1]]).pooled_observation_share.sum().eq(1).all()


def test_response_and_matching_populations_have_explicit_semantics():
    frame = pd.DataFrame(dict(factor_id=["response"], side_code=[-1],
        **{metric:[.5] for metric in METRICS["response_template_winners"]}))
    response = reduce_order_distribution("response_template_winners", frame, [])
    assert set(response.index.get_level_values("side")) == {"sell"}
    f40 = reduce_order_distribution("f40_matching_edges", pd.DataFrame(dict(W=[.1])), [])
    assert set(f40.index.get_level_values("side")) == {"unpartitioned"}
    empty = reduce_order_distribution("f40_matching_edges", pd.DataFrame(dict(W=[])), [])
    annual = annual_distribution_table([("2024-01-02", empty)])
    assert annual.empty and "observation_count" in annual


def test_committed_bucket_adapter_counts_resume_and_source_integrity(tmp_path, monkeypatch):
    import json
    import sys
    from pathlib import Path
    from algobench.formal_derived_fragments import write_raw_bank_audit_fragments
    from algobench.formal_day_buckets import merge_day_fragments
    from algobench.formal_raw_bank_startup import file_identity
    from algobench.formal_mechanism_distributions import evaluate_order_distributions
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]/"scripts"))
    from evaluate_open5m_raw_bank import publish_outputs

    frame = sample().assign(order_id=range(5), tied_member_bits=np.array([1, 3, 1, 0, 1], dtype=np.uint64),
        observed_member_count=[1, 2, 2, 0, 2])
    scratch, output, root, hot = (tmp_path/name for name in ("scratch", "panel", "evaluation", "hot"))
    hot.mkdir()
    day = "2024-01-02"
    fragments = write_raw_bank_audit_fragments(scratch, run_id="distribution", date=day, code="000001",
        tables={"raw_consensus_orders": frame}, metadata={"consensus_groups":["all"]})
    commit = merge_day_fragments(fragments, output_root=output, scratch_root=scratch, date=day, bucket_count=1)
    audit = dict(date=day, manifest=file_identity(commit.manifest_path),
        row_counts={kind:5 if kind == "raw_consensus_orders" else 0 for kind in METRICS})
    accepted = dict(dates=[day], order_audits=[audit])
    result = evaluate_order_distributions(accepted, root, hot, publish_outputs=publish_outputs)
    assert result["passed"] and result["date_count"] == 1
    assert result == evaluate_order_distributions(accepted, root, hot, publish_outputs=publish_outputs)
    table = pd.read_parquet(root/"mechanism_distributions/annual_raw_consensus_orders.parquet")
    assert table.groupby("metric").observation_count.sum().eq(5).all()
    from algobench import formal_order_audit_retention as retention
    from algobench import formal_mechanism_distributions as distributions
    with monkeypatch.context() as context:
        context.setattr(retention, "release_record", lambda *a, **k: dict(original_full_order_validation=audit))
        def deny_order_read(*args, **kwargs):
            raise AssertionError("已完成统计不能重新读取已释放订单")
        context.setattr(distributions, "resolve_artifact_components", deny_order_read)
        assert retention.evaluate_retained_order_distributions(accepted, root, hot, publish_outputs=None) == result
        annual = root/"mechanism_distributions/annual_raw_consensus_orders.parquet"
        saved = annual.read_bytes()
        annual.write_bytes(saved + b"changed")
        with pytest.raises(ValueError, match="resume artifact"):
            retention.evaluate_retained_order_distributions(accepted, root, hot, publish_outputs=None)
        annual.write_bytes(saved)
        identity_path = root/"mechanism_distributions/identity.json"
        saved = identity_path.read_bytes()
        changed = json.loads(saved)
        changed["code"]["file_sha256"] = "changed"
        identity_path.write_text(json.dumps(changed), encoding="utf-8")
        with pytest.raises(ValueError, match="resume identity"):
            retention.evaluate_retained_order_distributions(accepted, root, hot, publish_outputs=None)
        identity_path.write_bytes(saved)
    receipt = root/"mechanism_distributions/2024-01-02.json"
    content = json.loads(receipt.read_text(encoding="utf-8"))
    content["identity"]["file_sha256"] = "changed"
    receipt.write_text(json.dumps(content))
    with pytest.raises(ValueError, match="resume artifact"):
        evaluate_order_distributions(accepted, root, hot, publish_outputs=publish_outputs)
    commit.manifest_path.write_text("changed")
    with pytest.raises(ValueError, match="manifest changed"):
        evaluate_order_distributions(accepted, root, hot, publish_outputs=publish_outputs)


def test_prepared_action_histograms_include_unobservable_channels_and_require_evidence(tmp_path):
    import json
    import sys
    from pathlib import Path
    from test_formal_raw_bank_diagnostics import example
    from algobench.formal_raw_bank_diagnostics import diagnostic_tables
    from algobench.formal_raw_bank_startup import file_identity
    from algobench.formal_mechanism_distributions import reduce_action_distributions, evaluate_action_distributions
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]/"scripts"))
    from evaluate_open5m_raw_bank import export_diagnostics, publish_outputs
    manifest = example()
    tables = diagnostic_tables(manifest)
    channels, maxima = tables["response_action_channels"], tables["response_action_maxima"]
    counts = reduce_action_distributions(channels, maxima)
    assert counts.groupby(level=["kind", "mechanism", "side", "metric"]).sum()["count"].sum() > 0
    bad = channels.copy()
    bad.loc[0, "fixed_histogram"] = "null"
    with pytest.raises(ValueError, match="requires the fixed histogram"):
        reduce_action_distributions(bad, maxima)
    bad = channels.copy()
    value = json.loads(bad.loc[0, "fixed_histogram"])
    value["missing_count"] += 1
    bad.loc[0, "fixed_histogram"] = json.dumps(value)
    with pytest.raises(ValueError, match="conserve"):
        reduce_action_distributions(bad, maxima)
    source = tmp_path/"day.json"
    source.write_text(json.dumps(manifest))
    accepted = dict(dates=[manifest["date"]], factor_manifest_files=[dict(date=manifest["date"], **file_identity(source))])
    root, hot = tmp_path/"evaluation", tmp_path/"hot"
    hot.mkdir()
    export_diagnostics(accepted, root, hot)
    result = evaluate_action_distributions(accepted, root, hot, publish_outputs=publish_outputs)
    assert result["passed"] and result["date_count"] == 1
    assert result == evaluate_action_distributions(accepted, root, hot, publish_outputs=publish_outputs)
