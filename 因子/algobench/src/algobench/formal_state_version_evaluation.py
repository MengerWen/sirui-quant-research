"""Evaluate required L4 comparisons through the shared return and style statistics."""

import json
from pathlib import Path
import tempfile
import numpy as np
import pandas as pd
from .formal_raw_bank_evaluation import evaluate_factor, mean_uncertainty
from .formal_style_evaluation import PREV_STYLE_COLUMNS, daily_style_ics, _uniform_rank, _standardise
from .formal_raw_bank_startup import file_identity
from .formal_contexts import SIGNED_WINDOW_STATE_IDS
from .ml.artifacts import atomic_write_json
from .depth_match_run import json_safe


def comparison_spectrum(frame, columns):
    """Daily rank-standardised complete cases with equal total weight per day."""
    from .ml.structural import weighted_pca, equal_date_structural_weights
    matrices, dates = [], []
    for day, rows in frame.groupby("date", sort=True):
        values = rows[columns].to_numpy(float)
        values = values[np.isfinite(values).all(axis=1)]
        if len(values) < 2:
            continue
        ranks = _uniform_rank(values)
        standard, _ = _standardise(ranks)
        matrices.append(standard)
        dates.extend([day] * len(standard))
    if not matrices:
        return dict(complete_stock_days=0, effective_date_count=0, participation_ratio=None,
            entropy_effective_rank=None, eigenvalues=[], columns=columns)
    dates = np.asarray(dates)
    result = weighted_pca(np.concatenate(matrices), equal_date_structural_weights(dates))
    return dict(complete_stock_days=len(dates), effective_date_count=len(np.unique(dates)),
        participation_ratio=result.participation_ratio, entropy_effective_rank=result.effective_rank,
        numerical_rank=result.numerical_rank, eigenvalues=result.eigenvalues.tolist(), columns=columns)


def evaluate_comparison_features(data, metadata, columns, return_column, destination, local_temp_root,
                                 domains, *, nw_lag, publish_outputs):
    """Shared daily returns, shape, style and annual-sign statistics for versioned inputs."""
    summary_rows, year_rows, files = [], [], []
    for feature, item in sorted(metadata.items()):
        token = feature.replace(":", "__")
        target = destination/token
        receipt_path = target/"receipt.json"
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            if receipt["feature"] != feature or any(file_identity(target/row["name"])["file_sha256"] != row["sha256"]
                    for row in receipt["files"]):
                raise ValueError("state comparison recovery receipt differs")
        else:
            frame = data[[*columns, feature]].rename(columns={return_column:"return", feature:"value"})
            tables = evaluate_factor(frame, domain=domains[feature], nw_lag=nw_lag)
            tables["style_neutral_daily_ic"], tables["style_control_coverage"] = daily_style_ics(frame)
            summaries, years = [], []
            for variant, name in (("raw", "daily_ic"), ("style_neutral", "style_neutral_daily_ic")):
                daily = tables[name]
                for statistic in ("pearson_ic", "rank_ic"):
                    summaries.append(dict(feature=feature, **item, variant=variant, statistic=statistic,
                        **mean_uncertainty(daily[statistic], nw_lag=nw_lag)))
                    for year, rows in daily.groupby(daily.date.str[:4]):
                        valid = rows[statistic].dropna()
                        years.append(dict(feature=feature, **item, variant=variant, statistic=statistic, year=year,
                            positive_day_share=float(valid.gt(0).mean()) if len(valid) else np.nan,
                            negative_day_share=float(valid.lt(0).mean()) if len(valid) else np.nan,
                            **mean_uncertainty(valid, nw_lag=nw_lag)))
            with tempfile.TemporaryDirectory(prefix="raw-bank-state-evaluation-", dir=local_temp_root) as hot:
                hot=Path(hot)
                for name, table in tables.items():
                    table.to_parquet(hot/f"{name}.parquet", index=False)
                published=publish_outputs(hot, target)
            receipt=json_safe(dict(feature=feature, metadata=item, files=published, ic_summary=summaries, yearly_ic=years))
            atomic_write_json(receipt_path, receipt)
        summary_rows.extend(receipt["ic_summary"]); year_rows.extend(receipt["yearly_ic"])
        files.append(file_identity(receipt_path))
    return summary_rows, year_rows, files


def evaluate_state_versions(panel, registry, accepted, root, local_temp_root, *, nw_lag, publish_outputs):
    frames, source_identities, metadata = [], [], {}
    for day in accepted["dates"]:
        source = root/"diagnostics"/day/"window_state_comparison.parquet"
        receipt = json.loads((source.parent/"receipt.json").read_text())
        expected = next(item for item in receipt["files"] if item["name"] == source.name)
        identity = file_identity(source)
        if identity["file_sha256"] != expected["sha256"]:
            raise ValueError("state comparison day changed after diagnostic publication")
        source_identities.append(identity)
        table = pd.read_parquet(source)
        if table.empty or set(table.date) != {day}:
            raise ValueError("state comparison omits an entire formal day")
        table["code"] = table.code.astype(str).str.zfill(6)
        table["feature"] = table.version + ":" + table.token + ":" + table.projection
        for feature, rows in table.groupby("feature", sort=False):
            names = rows.state_id.unique()
            if len(names) != 1:
                raise ValueError("state comparison feature has inconsistent state identifiers")
            item = dict(version=rows.version.iloc[0], token=rows.token.iloc[0],
                projection=rows.projection.iloc[0], state_id=names[0])
            if feature in metadata and metadata[feature] != item:
                raise ValueError("state comparison schema changes between days")
            metadata[feature] = item
        frames.append(table.pivot(index=["date", "code"], columns="feature", values="value").reset_index())
    wide = pd.concat(frames, ignore_index=True)
    if len(metadata) != 69:
        raise ValueError("L4 comparison requires eleven reference and twelve current states with raw/buy/sell projections")
    columns = ["date", "code", registry.return_column, "price_d1_0935_last_raw",
        "window_order_messages", *PREV_STYLE_COLUMNS]
    data = panel[columns].merge(wide, on=["date", "code"], how="outer", validate="one_to_one", indicator=True)
    if data._merge.eq("right_only").any():
        raise ValueError("state comparison contains stock-days outside the accepted panel")
    data = data.drop(columns="_merge")
    destination = root/"state_versions"
    destination.mkdir(exist_ok=True)
    domains = {feature: ((-1., 1.) if (item["token"] in {"z02", "z03", "z07"} if item["version"] == "current"
        else item["state_id"] in SIGNED_WINDOW_STATE_IDS) else (0., 1.)) for feature,item in metadata.items()}
    summary_rows, year_rows, files = evaluate_comparison_features(data, metadata, columns, registry.return_column,
        destination, local_temp_root, domains, nw_lag=nw_lag, publish_outputs=publish_outputs)
    spectra = []
    common = sorted({item["token"] for item in metadata.values() if item["version"] == "reference"})
    for projection in ("raw", "buy", "sell"):
        paired = [f"{version}:{token}:{projection}" for version in ("reference", "current") for token in common]
        matched = data.loc[np.isfinite(data[paired].to_numpy(float)).all(axis=1)]
        for version in ("reference", "current"):
            selected = [f"{version}:{token}:{projection}" for token in common]
            spectra.append(dict(version=version, projection=projection, universe="joint observed common states",
                **comparison_spectrum(matched, selected)))
        selected = sorted(feature for feature, item in metadata.items() if item["version"] == "current" and item["projection"] == projection)
        spectra.append(dict(version="current", projection=projection, universe="all twelve current states",
            **comparison_spectrum(data, selected)))
    with tempfile.TemporaryDirectory(prefix="raw-bank-state-summary-", dir=local_temp_root) as hot:
        hot=Path(hot)
        for name, rows in (("ic_summary", summary_rows), ("yearly_sign_stability", year_rows)):
            table = pd.DataFrame(rows).sort_index(axis=1)
            table.to_parquet(hot/f"{name}.parquet", index=False)
        published=publish_outputs(hot,destination)
    comparison=dict(passed=True,date_count=len(accepted["dates"]),stock_day_count=len(data),
        compared_features=len(metadata),reference_state_count=len(common),current_state_count=12,
        same_input_identity=accepted["complete_manifest"],same_resources="both versions collected within the same factor workers",
        label_family_id=registry.label_family_id,return_column=registry.return_column,
        coverage_universe="same expected stock-days; each version retains its own observation mask",
        shared_attention="same current raw algorithm union, all-order denominator, buy/sell only",
        group_counts=[10,40],nw_lag=nw_lag,sources=source_identities,receipts=files,files=published,spectra=spectra)
    atomic_write_json(destination/"comparison.json",comparison)
    return dict(passed=True,comparison=file_identity(destination/"comparison.json"),feature_count=len(metadata))
