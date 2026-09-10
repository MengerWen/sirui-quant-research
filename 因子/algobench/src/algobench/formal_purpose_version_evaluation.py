"""Evaluate L5 version evidence through the shared comparison statistics."""

import json
import tempfile
from pathlib import Path
import numpy as np
import pandas as pd
from .formal_state_version_evaluation import evaluate_comparison_features
from .formal_style_evaluation import PREV_STYLE_COLUMNS
from .formal_raw_bank_startup import file_identity
from .ml.artifacts import atomic_write_json


def evaluate_projection_versions(panel, registry, accepted, root, local_temp_root, *, nw_lag, publish_outputs,
                                 table_name, destination_name, feature_count, domain_for, input_contract):
    frames, sources, metadata = [], [], {}
    for day in accepted["dates"]:
        source = root/"diagnostics"/day/(table_name+".parquet")
        receipt = json.loads((source.parent/"receipt.json").read_text(encoding="utf-8"))
        expected = next(row for row in receipt["files"] if row["name"] == source.name)
        identity = file_identity(source)
        if identity["file_sha256"] != expected["sha256"]:
            raise ValueError("purpose comparison differs from committed diagnostics")
        table = pd.read_parquet(source)
        if table.empty or set(table.date) != {day}:
            raise ValueError("purpose comparison omits a formal date")
        table["feature"] = table.version + ":" + table.factor_id + ":" + table.side
        current = {feature:dict(version=rows.version.iloc[0], factor_id=rows.factor_id.iloc[0], side=rows.side.iloc[0])
            for feature,rows in table.groupby("feature", sort=False)}
        if len(current) != feature_count or (metadata and current != metadata):
            raise ValueError("projection comparison feature inventory differs between dates")
        metadata = current
        frames.append(table.pivot(index=["date","code"], columns="feature", values="value").reset_index())
        sources.append(identity)
    columns = ["date", "code", registry.return_column, "price_d1_0935_last_raw", "window_order_messages", *PREV_STYLE_COLUMNS]
    data = panel[columns].merge(pd.concat(frames, ignore_index=True), on=["date","code"], how="outer",
        validate="one_to_one", indicator=True)
    if data._merge.eq("right_only").any():
        raise ValueError("purpose comparison contains nonformal stock-days")
    data = data.drop(columns="_merge")
    destination = root/destination_name
    destination.mkdir(exist_ok=True)
    domains = {feature:domain_for(item) for feature,item in metadata.items()}
    summaries, years, receipts = evaluate_comparison_features(data, metadata, columns, registry.return_column,
        destination, local_temp_root, domains, nw_lag=nw_lag, publish_outputs=publish_outputs)
    differences = []
    for day, daily in data.groupby("date", sort=True):
        for feature,item in metadata.items():
            if item["version"] != "current":
                continue
            left = daily[feature.replace("current:", "reference:", 1)].to_numpy(float)
            right = daily[feature].to_numpy(float)
            valid = np.isfinite(left) & np.isfinite(right)
            delta = right[valid]-left[valid]
            differences.append(dict(date=day, factor_id=item["factor_id"], side=item["side"],
                expected_stock_days=len(daily), paired_stock_days=int(valid.sum()),
                equal_stock_days=int(np.count_nonzero(delta == 0)),
                mean_difference=float(delta.mean()) if len(delta) else np.nan,
                mean_absolute_difference=float(np.abs(delta).mean()) if len(delta) else np.nan))
    with tempfile.TemporaryDirectory(prefix="raw-bank-purpose-summary-", dir=local_temp_root) as hot:
        hot = Path(hot)
        for name,rows in (("ic_summary",summaries), ("yearly_sign_stability",years), ("paired_value_differences",differences)):
            pd.DataFrame(rows).sort_index(axis=1).to_parquet(hot/f"{name}.parquet",index=False)
        files = publish_outputs(hot,destination)
    result = dict(passed=True, feature_count=feature_count, dates=accepted["dates"], stock_day_count=len(data),
        inputs=input_contract,
        labels=registry.return_column, group_counts=[10,40], nw_lag=nw_lag, source_files=sources, receipts=receipts,
        files=files)
    return result, data, metadata


def evaluate_purpose_versions(panel, registry, accepted, root, local_temp_root, *, nw_lag, publish_outputs):
    def domain_for(item):
        signed = item["factor_id"].startswith(("p34","p35")) or (item["version"] == "reference" and item["factor_id"].startswith("p36"))
        return (-1.,1.) if signed else (0.,1.)
    result, _, _ = evaluate_projection_versions(panel, registry, accepted, root, local_temp_root,
        nw_lag=nw_lag, publish_outputs=publish_outputs, table_name="purpose_version_comparison",
        destination_name="purpose_versions", feature_count=20, domain_for=domain_for,
        input_contract="same frozen scoring inputs; only the stated L5 formulas differ")
    result["recovery_and_activity"]="mechanism_diagnostics/purpose_recovery_coverage.parquet and purpose_activities.parquet"
    atomic_write_json(root/"purpose_versions/comparison.json",result)
    return result
