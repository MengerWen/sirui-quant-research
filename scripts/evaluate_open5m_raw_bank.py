#!/usr/bin/env python3
"""Evaluate accepted 601-day raw-bank panels with frozen daily-equal statistics."""

import argparse
import gzip
import hashlib
import html
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import yaml
from algobench.formal_raw_bank_evaluation import evaluate_factor, mean_uncertainty
from algobench.formal_raw_bank_diagnostics import diagnostic_tables
from algobench.formal_style_evaluation import STYLE_PROTOCOL, PREV_STYLE_COLUMNS, load_style_controls, daily_style_ics
from algobench.formal_state_version_evaluation import evaluate_state_versions
from algobench.formal_mechanism_evaluation import evaluate_mechanisms
from algobench.formal_mechanism_distributions import evaluate_order_distributions, evaluate_action_distributions
from algobench.formal_purpose_version_evaluation import evaluate_purpose_versions
from algobench.formal_context_version_evaluation import evaluate_context_versions
from algobench.formal_depth_dependence import evaluate_depth_dependence, read_development_dates
from algobench.depth_match_run import json_safe
from algobench.formal_preregister_loader import load_count_proxy_registry
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_raw_bank_startup import file_identity
from algobench.ml.artifacts import atomic_write_json

REGISTRY = ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
WINDOWS = ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
SIGNED_PURPOSES = {"p24_cancel_impact_signed_250ms", "p34_maker_minus_taker", "p35_refill_minus_withdrawal"}


def factor_metadata(registry_path=REGISTRY):
    registry = load_count_proxy_registry(registry_path)
    raw = yaml.safe_load(Path(registry_path).read_text(encoding="utf-8"))["count_proxy_registry"]
    signed_contexts = {row["id"] for section in ("contexts", "window_states")
        for row in raw[section] if row["signed"]}
    rows = []
    for item in registry.manifest:
        if item["factor_id"] not in registry.formal_factor_ids:
            continue
        signed = item.get("context") in signed_contexts or item.get("component_id") in SIGNED_PURPOSES
        rows.append({**dict(item), "domain": [-1., 1.] if signed else [0., 1.],
            "domain_source": "registry signed context/state metadata and fixed purpose formulas",
            "bin_count": 100, "overflow_policy": "separate_counts_no_clipping"})
    if len(rows) != 284:
        raise ValueError("raw-bank evaluation requires 284 declared formal columns")
    return registry, rows


def load_accepted_panel(source):
    source = Path(source).resolve()
    accepted = json.loads((source / "FACTOR_BANK_RESULT.json").read_text())
    effective = json.loads((source / "effective_config.json").read_text())
    if not accepted.get("passed") or not accepted.get("full_universe") or not effective["build_labels"]:
        raise ValueError("evaluation requires an accepted complete factor and label run")
    dates = effective["formal_dates"]["dates"]
    if accepted["dates"] != dates or len(dates) != 601:
        raise ValueError("evaluation requires all 601 frozen dates")
    registry, metadata = factor_metadata()
    if file_identity(REGISTRY)["file_sha256"] != effective["registry"]["file_sha256"]:
        raise ValueError("evaluation registry differs from the source factor registry")
    if file_identity(WINDOWS)["file_sha256"] != effective["window_config"]["file_sha256"]:
        raise ValueError("evaluation window specification differs from the source binding")
    specs = load_formal_evaluation_specs(WINDOWS)
    label = specs.label_families[registry.label_family_id]
    labels_by_day = {entry["date"]: entry for entry in accepted["label_files"]}
    if sorted(labels_by_day) != dates:
        raise ValueError("accepted label dates are incomplete")
    tables = []
    for entry in accepted["factor_files"]:
        if file_identity(entry["path"])["file_sha256"] != entry["sha256"]:
            raise ValueError("factor shard changed after acceptance")
        factor = pq.read_table(entry["path"], columns=["date", "code", *registry.formal_factor_ids]).to_pandas()
        day = str(factor["date"].iloc[0])
        label_entry = labels_by_day[day]
        if file_identity(label_entry["path"])["file_sha256"] != label_entry["file_sha256"]:
            raise ValueError("label shard changed after acceptance")
        labels = pq.read_table(label_entry["path"], columns=["date", "code", registry.return_column,
            "price_d1_0935_last_raw"]).to_pandas()
        for table in (factor, labels):
            table["date"] = table["date"].astype(str)
            table["code"] = table["code"].astype(str).str.zfill(6)
        merged = factor.merge(labels, on=["date", "code"], how="outer", validate="one_to_one", indicator=True)
        if not merged["_merge"].eq("both").all():
            raise ValueError("factor and label stock-day coverage differs")
        tables.append(merged.drop(columns="_merge"))
    panel = pd.concat(tables, ignore_index=True)
    if sorted(panel["date"].unique()) != dates or panel.duplicated(["date", "code"]).any():
        raise ValueError("combined evaluation panel has invalid date/stock identities")
    return panel, registry, metadata, label, accepted, effective


def render_plots(tables, directory, factor_id, return_column, dates):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    shape = tables["shape"]
    edges = np.r_[shape.bin_left.to_numpy(), shape.bin_right.iloc[-1]]
    centers = shape.bin_center.to_numpy()
    np.testing.assert_array_equal(centers, (edges[:-1]+edges[1:])/2)
    fig, axes = plt.subplots(2, 1, figsize=(12, 7), sharex=True, layout="constrained")
    axes[0].bar(centers, shape.observation_count, width=np.diff(edges), align="center")
    axes[0].set_ylabel("Stock-day observations")
    for name, caption in (("mean_forward_return_daily_equal", "Raw"), ("mean_excess_forward_return_daily_equal", "Cross-section demeaned")):
        axes[1].scatter(centers, shape[name]*1e4, s=10, label=caption)
    axes[1].axhline(0, color="grey", linewidth=.7)
    axes[1].set(xlim=(edges[0], edges[-1]), xlabel="Factor value", ylabel="Daily-equal return (bps)")
    axes[1].legend()
    coverage = tables["coverage"]
    note = (f"In-domain observations={int(shape.observation_count.sum())}; valid factor/return pairs={int(coverage.valid_pair_count.sum())}; "
        f"empty bins={int(shape.observation_count.eq(0).sum())}; bins with fewer than 2 return dates={int(shape.low_coverage.sum())}\n"
        f"Underflow={int(shape.underflow_count.iloc[0])}; overflow={int(shape.overflow_count.iloc[0])}; "
        f"missing factors={int(shape.missing_factor_count.iloc[0])}; missing returns={int(shape.missing_return_count.iloc[0])}")
    axes[1].set_title(note, fontsize=8)
    fig.suptitle(f"{factor_id}\n{dates[0]} to {dates[-1]} | {return_column}\n100 equal-width bins; shared x-axis", fontsize=9)
    fig.savefig(directory / "shape.png", dpi=140)
    plt.close(fig)
    summary = tables["group_summary"]
    fig, axes = plt.subplots(3, 2, figsize=(13, 12), layout="constrained")
    for axis, k, kind in ((axes[0,0],10,"raw"),(axes[0,1],10,"excess"),(axes[1,1],40,"excess")):
        rows = summary.loc[(summary.group_count == k) & (summary.return_kind == kind)]
        axis.errorbar(rows.group_id+1, rows["mean"]*1e4, yerr=2*rows.standard_error*1e4, fmt=".-", capsize=2)
        axis.axhline(0, color="grey", linewidth=.7)
        axis.set(title=f"{k} groups: {kind}; daily-equal mean +/- 2 daily SE", xlabel="Group", ylabel="Return (bps)")
    overlap = tables["overlaps"]
    ten = overlap.loc[(overlap.group_count == 10)&(overlap.return_kind == "excess")]
    heat = axes[1,0].imshow(ten.overlap_ratio.to_numpy().reshape(10,10), origin="lower", vmin=0, vmax=1)
    axes[1,0].set(title="10-group interval overlap ratio", xlabel="Group (0-based)", ylabel="Group (0-based)")
    fig.colorbar(heat, ax=axes[1,0])
    adjacent = overlap.loc[(overlap.group_count == 40)&(overlap.return_kind == "excess")&(overlap.group_b == overlap.group_a+1)]
    axes[2,0].plot(adjacent.group_a+1, adjacent.overlap_ratio, ".-")
    overlap_count = int(adjacent.overlap_ratio.gt(0).sum())
    valid_count = int(adjacent.overlap_ratio.notna().sum())
    axes[2,0].set(title=f"40-group adjacent overlap: {overlap_count}/39 pairs; {valid_count} valid", xlabel="Lower group", ylim=(0,1))
    ten_sizes = summary.loc[(summary.group_count == 10)&(summary.return_kind == "raw")]
    axes[2,1].bar(ten_sizes.group_id+1, ten_sizes.effective_date_count)
    axes[2,1].set(title="10-group effective dates", xlabel="Group", ylabel="Dates")
    fig.suptitle(factor_id, fontsize=9)
    fig.savefig(directory / "groups.png", dpi=140)
    plt.close(fig)


def render_factor_page(tables, directory, factor_id, return_column):
    pairs = tables["pair_summary"].to_html(index=False, float_format=lambda value: f"{value:.6g}")
    groups = tables["group_summary"].to_html(index=False, float_format=lambda value: f"{value:.6g}")
    (directory / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><style>body{font:14px system-ui;margin:2em}img{max-width:100%}table{border-collapse:collapse}td,th{padding:.4em}h1{overflow-wrap:anywhere}</style>'
        f'<h1>{html.escape(factor_id)}</h1><p>{html.escape(return_column)}</p>'
        '<img src="groups.png"><h2>日期配对收益差</h2><p>收益采用小数单位。普通日期标准误与 Newey–West 标准误分别列示；不根据误差条重叠推断显著性。</p>'
        + pairs + '<h2>逐组收益与样本覆盖</h2>' + groups
        + '<h2>固定定义域形状</h2><img src="shape.png">', encoding="utf-8")


def publish_outputs(local, destination):
    destination.mkdir(parents=True, exist_ok=True)
    files = []
    for path in sorted(local.iterdir()):
        digest = file_identity(path)["file_sha256"]
        target = destination / path.name
        shutil.copyfile(path, target)
        if file_identity(target)["file_sha256"] != digest:
            raise ValueError("published evaluation artifact failed readback")
        files.append(dict(name=path.name, sha256=digest))
    return files


def export_diagnostics(accepted, root, local_temp_root):
    sources = accepted["factor_manifest_files"]
    if [row["date"] for row in sources] != accepted["dates"]:
        raise ValueError("diagnostic manifest dates differ from accepted factor dates")
    receipts = []
    for source in sources:
        if file_identity(source["path"])["file_sha256"] != source["file_sha256"]:
            raise ValueError("factor diagnostics changed after acceptance")
        destination = root / "diagnostics" / source["date"]
        receipt_path = destination / "receipt.json"
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            if receipt["source"] != source or any(file_identity(destination / item["name"])["file_sha256"] != item["sha256"] for item in receipt["files"]):
                raise ValueError("diagnostic recovery source or published artifact differs")
        else:
            with tempfile.TemporaryDirectory(prefix="raw-bank-diagnostics-", dir=local_temp_root) as local:
                local = Path(local)
                if source.get("artifact") == "compact_retention_receipt":
                    compact = json.loads(Path(source["path"]).read_text(encoding="utf-8"))
                    table_records = compact.get("diagnostic_tables", {})
                    if compact.get("diagnostics_status") != "complete" or not table_records:
                        raise ValueError("compact retention diagnostics are incomplete")
                    for name, record in table_records.items():
                        if record.get("empty"):
                            pd.DataFrame(columns=record.get("columns", ())).to_parquet(
                                local / f"{name}.parquet", index=False
                            )
                            continue
                        path = Path(source["path"]).parent / record["path"]
                        if file_identity(path)["file_sha256"] != record["sha256"]:
                            raise ValueError("compact diagnostic table hash differs")
                        shutil.copyfile(path, local / f"{name}.parquet")
                    missing_rows = int(table_records.get("missing_evidence", {}).get("rows", 0))
                    stock_count = int(table_records.get("stock_conditions", {}).get("rows", 0))
                    table_representations = {
                        name: record["representation"]
                        for name, record in table_records.items()
                        if record.get("representation")
                    }
                else:
                    payload = Path(source["path"]).read_bytes()
                    if source.get("compression") == "gzip":
                        payload = gzip.decompress(payload)
                    elif source.get("compression") is not None:
                        raise ValueError("unsupported diagnostic manifest compression")
                    tables = diagnostic_tables(json.loads(payload))
                    for name, table in tables.items():
                        table.to_parquet(local / f"{name}.parquet", index=False)
                    missing_rows = len(tables["missing_evidence"])
                    stock_count = len(tables["stock_conditions"])
                    table_representations = {}
                files = publish_outputs(local, destination)
            receipt = dict(source=source, files=files,
                missing_evidence_rows=missing_rows, stock_count=stock_count,
                table_representations=table_representations)
            atomic_write_json(receipt_path, receipt)
        receipts.append(receipt)
    return dict(date_count=len(receipts), stock_count=sum(row["stock_count"] for row in receipts),
        missing_evidence_rows=sum(row["missing_evidence_rows"] for row in receipts))


def run(args):
    started = time.monotonic()
    root = args.output_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    panel, registry, metadata, label, accepted, effective = load_accepted_panel(args.panel_root)
    development_file = getattr(args, "development_dates", None)
    if development_file and not set(read_development_dates(development_file)).issubset(set(accepted["dates"])):
        raise ValueError("development dates differ from the accepted formal calendar")
    controls = load_style_controls(args.style_bars, args.style_flow, accepted["dates"])
    panel = panel.merge(controls, on=["date", "code"], how="left", validate="one_to_one")
    identity = dict(schema_version="open5m-raw-bank-evaluation-v2", source_acceptance=file_identity(args.panel_root/"FACTOR_BANK_RESULT.json"),
        registry=file_identity(REGISTRY), window_config=file_identity(WINDOWS),
        evaluation_code=file_identity(Path(__file__)), statistics_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_raw_bank_evaluation.py"),
        diagnostics_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_raw_bank_diagnostics.py"),
        style_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_style_evaluation.py"),
        state_evaluation_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_state_version_evaluation.py"),
        state_comparison_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_window_state_comparison.py"),
        mechanism_evaluation_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_mechanism_evaluation.py"),
        mechanism_distribution_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_mechanism_distributions.py"),
        stock_metadata_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_structural_binding.py"),
        purpose_evaluation_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_purpose_version_evaluation.py"),
        purpose_comparison_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_purpose_version_comparison.py"),
        context_evaluation_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_context_version_evaluation.py"),
        context_comparison_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_context_version_comparison.py"),
        depth_dependence_code=file_identity(ROOT/"因子/algobench/src/algobench/formal_depth_dependence.py"),
        development_dates=None if development_file is None else file_identity(development_file),
        style_bars=file_identity(args.style_bars), style_flow=file_identity(args.style_flow), style_protocol=STYLE_PROTOCOL,
        runtime=effective["runtime"], dates=accepted["dates"], metadata=metadata,
        group_counts=[10,40], excess_universe="same finite factor/return daily cross-section",
        nw_lag=label.nw_lags[registry.return_column])
    identity_path = root / "evaluation_identity.json"
    if identity_path.exists():
        if not args.resume or json.loads(identity_path.read_text()) != identity:
            raise ValueError("evaluation resume identity differs")
    elif args.resume or any(root.iterdir()):
        raise ValueError("fresh evaluation requires an empty output directory")
    else:
        atomic_write_json(identity_path, identity)
    summaries, index = [], []
    args.local_temp_root.mkdir(parents=True, exist_ok=True)
    for ordinal, item in enumerate(metadata):
        factor_id = item["factor_id"]
        token = hashlib.sha256(factor_id.encode()).hexdigest()[:16]
        destination = root / "factors" / token
        receipt_path = destination / "receipt.json"
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            if receipt["factor_id"] != factor_id or any(file_identity(destination/f["name"])["file_sha256"] != f["sha256"] for f in receipt["files"]):
                raise ValueError("evaluation factor receipt or output hash differs")
            summaries.extend(receipt["ic_summary"])
        else:
            frame = panel[["date", "code", factor_id, registry.return_column]].rename(columns={factor_id:"value",registry.return_column:"return"})
            tables = evaluate_factor(frame, domain=item["domain"], nw_lag=identity["nw_lag"])
            style_frame = panel[["date", "code", factor_id, registry.return_column, "price_d1_0935_last_raw",
                "window_order_messages", *PREV_STYLE_COLUMNS]].rename(columns={factor_id:"value", registry.return_column:"return"})
            tables["style_neutral_daily_ic"], tables["style_control_coverage"] = daily_style_ics(style_frame)
            ic_summary = [dict(factor_id=factor_id, statistic=name, variant=variant,
                **mean_uncertainty(tables[table][name], nw_lag=identity["nw_lag"]))
                for variant, table in (("raw", "daily_ic"), ("style_neutral", "style_neutral_daily_ic"))
                for name in ("rank_ic", "pearson_ic")]
            for row in ic_summary:
                std = row["standard_error"] * np.sqrt(row["effective_date_count"])
                row["icir_raw"] = row["mean"] / std if std > 0 else np.nan
                row["t_naive"] = row["mean"] / row["standard_error"] if row["standard_error"] > 0 else np.nan
                row["t_nw"] = row["mean"] / row["newey_west_standard_error"] if row["newey_west_standard_error"] > 0 else np.nan
            ic_summary = json_safe(ic_summary)
            summaries.extend(ic_summary)
            with tempfile.TemporaryDirectory(prefix="raw-bank-evaluation-", dir=args.local_temp_root) as local:
                local = Path(local)
                for name, table in tables.items():
                    table["factor_id"] = factor_id
                    table["forward_return_id"] = registry.return_column
                    table.to_parquet(local/f"{name}.parquet", index=False)
                render_plots(tables, local, factor_id, registry.return_column, accepted["dates"])
                render_factor_page(tables, local, factor_id, registry.return_column)
                files = publish_outputs(local, destination)
            receipt = dict(factor_id=factor_id, files=files, ic_summary=ic_summary)
            atomic_write_json(receipt_path, receipt)
        index.append(dict(factor_id=factor_id, directory=f"factors/{token}"))
        atomic_write_json(root/"progress.json",dict(completed_factors=ordinal+1,total_factors=len(metadata),factor_id=factor_id,elapsed_seconds=time.monotonic()-started))
    pd.DataFrame(summaries).sort_index(axis=1).to_parquet(root/"ic_summary.parquet", index=False)
    body = "\n".join(f'<article><h2><a href="{row["directory"]}/index.html">{html.escape(row["factor_id"])}</a></h2><img loading="lazy" src="{row["directory"]}/groups.png"><img loading="lazy" src="{row["directory"]}/shape.png"></article>' for row in index)
    (root/"index.html").write_text('<!doctype html><meta charset="utf-8"><title>Open5m raw-bank evaluation</title><style>body{max-width:1300px;margin:auto;font:16px system-ui}img{max-width:100%}h2{overflow-wrap:anywhere}article{margin:4em 0}</style><h1>Open5m raw-bank: 601 trading days</h1><p>Retrospective frozen parameters; daily-equal returns. Empty groups and bins retain missing returns. NW lag=1. Tables retain coverage and paired return uncertainty.</p>'+body,encoding="utf-8")
    diagnostics = export_diagnostics(accepted, root, args.local_temp_root)
    state_comparison = evaluate_state_versions(panel, registry, accepted, root, args.local_temp_root,
        nw_lag=identity["nw_lag"], publish_outputs=publish_outputs)
    mechanisms = evaluate_mechanisms(panel, accepted, effective, root, args.local_temp_root,
        publish_outputs=publish_outputs)
    distributions = evaluate_order_distributions(accepted, root, args.local_temp_root,
        publish_outputs=publish_outputs)
    action_distributions = evaluate_action_distributions(accepted, root, args.local_temp_root,
        publish_outputs=publish_outputs)
    purpose_comparison = evaluate_purpose_versions(panel, registry, accepted, root, args.local_temp_root,
        nw_lag=identity["nw_lag"], publish_outputs=publish_outputs)
    context_comparison = evaluate_context_versions(panel, registry, accepted, root, args.local_temp_root,
        nw_lag=identity["nw_lag"], publish_outputs=publish_outputs)
    depth_comparison = None if development_file is None else evaluate_depth_dependence(
        panel, registry.return_column, development_file, root, args.local_temp_root,
        nw_lag=identity["nw_lag"], publish_outputs=publish_outputs)
    result=dict(schema_version=identity["schema_version"],passed=True,statistical_evaluation_passed=True,
        diagnostic_extraction=diagnostics,
        state_comparison=state_comparison,
        mechanism_evaluation=mechanisms,
        annual_order_distributions=distributions,
        annual_prepared_action_distributions=action_distributions,
        purpose_comparison=purpose_comparison,
        context_comparison=context_comparison,
        depth_dependence=depth_comparison,
        final_delivery_passed=False, remaining=([] if depth_comparison else
            ["f84/f85 explicit development-window dependence and conditional increment"])+[
            "repository-wide control-factor removal acceptance",
            "final correctness/performance/resource report and formal-results index"],
        factor_count=len(index),date_count=601,stock_day_count=len(panel),elapsed_seconds=time.monotonic()-started,
        identity=file_identity(identity_path),factors=index)
    atomic_write_json(root/"evaluation_result.json",result)
    return result


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel-root",type=Path,required=True)
    parser.add_argument("--output-root",type=Path,required=True)
    parser.add_argument("--style-bars",type=Path,required=True,help="Company daily-bar/share cache including the preceding trading day")
    parser.add_argument("--style-flow",type=Path,required=True,help="Company Open5m raw order-message counts covering the 601 formal dates")
    parser.add_argument("--local-temp-root",type=Path,default=Path.home()/".cache/sirui-f40")
    parser.add_argument("--development-dates",type=Path,help="Explicit development window, one ISO trading date per line; no inferred default")
    parser.add_argument("--resume",action="store_true")
    print(json.dumps(run(parser.parse_args()),ensure_ascii=False))
