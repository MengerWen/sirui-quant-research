"""Development-window dependence of the two formal best-depth projections."""

import numpy as np
import pandas as pd
import json
import tempfile
from datetime import date
from pathlib import Path
from .formal_state_version_evaluation import comparison_spectrum
from .formal_raw_bank_evaluation import mean_uncertainty
from .formal_style_evaluation import (
    STYLE_COLUMNS, STYLE_PROTOCOL, _uniform_rank, _standardise, _residualise,
)
from .formal_raw_bank_startup import file_identity, list_identity
from .ml.artifacts import atomic_write_json
from .depth_match_run import json_safe


def depth_dependence(panel, return_column, dates, *, nw_lag):
    """Use explicit dates and shared daily OLS; increments are descriptive in-sample R2."""
    dates = list(dates)
    if not dates or dates != sorted(set(dates)) or not set(dates).issubset(set(panel.date)):
        raise ValueError("development dates must be explicit, ordered, unique and present")
    if panel.duplicated(["date", "code"]).any():
        raise ValueError("depth dependence contains duplicate stock-days")
    selected = panel.loc[panel.date.isin(dates)]
    correlations, increments, coverage, spectra = [], [], [], {}
    for side in ("buy", "sell"):
        suffix = f"__side_{side}__den_all_orders__win_0930_0935"
        names = [name+suffix for name in ("f84_algo_same_best_thickness",
            "f85_algo_opponent_best_thickness", "f54_algo_union_strength")]
        spectra[side] = dict(pair=comparison_spectrum(selected, names[:2]),
            with_union=comparison_spectrum(selected, names))
        for day, source in selected.groupby("date", sort=True):
            values = source[[*names, return_column]].to_numpy(float)
            complete = np.isfinite(values).all(axis=1)
            values = values[complete]
            n = len(values)
            raw_style = source.loc[complete, list(STYLE_COLUMNS)].to_numpy(float)
            coverage.append(dict(date=day, side=side, stock_days=len(source), complete_pairs=n,
                missing_pairs=len(source)-n,
                **{name+"_observed":int(np.isfinite(raw_style[:, i]).sum())
                    for i, name in enumerate(STYLE_COLUMNS)}))
            for statistic, transformed in (("pearson", values), ("rank", _uniform_rank(values))):
                standard, valid = _standardise(transformed) if n else (transformed, np.zeros(4, bool))
                for left, right in ((0, 1), (0, 2), (1, 2)):
                    correlations.append(dict(date=day, side=side, statistic=statistic,
                        left=names[left], right=names[right], n=n,
                        correlation=float(standard[:, left] @ standard[:, right]/n)
                            if n >= STYLE_PROTOCOL["minimum_stocks"] and valid[left] and valid[right] else np.nan))
                for style in (False, True):
                    row = dict(date=day, side=side, statistic=statistic, style_neutral=style, n=n,
                        f84_partial_ic=np.nan, f85_partial_ic=np.nan, joint_increment_r2=np.nan)
                    if n >= STYLE_PROTOCOL["minimum_stocks"]:
                        design = standard[:, 2:3]
                        if style:
                            if np.any(np.isfinite(raw_style).sum(axis=0) == 0):
                                raise ValueError(f"required style control has no development observations on {day}")
                            controls = _uniform_rank(raw_style)
                            controls = np.where(np.isfinite(controls), controls, .5)
                            controls -= controls.mean(axis=0, keepdims=True)
                            design = np.column_stack([design, controls])
                        design = design[:, np.sqrt((design**2).mean(axis=0)) > 1e-12]
                        baseline = _residualise(standard[:, 3:4], design)[:, 0]
                        augmented = np.column_stack([design, standard[:, :2]])
                        remainder = _residualise(standard[:, 3:4], augmented)[:, 0]
                        total = float(standard[:, 3] @ standard[:, 3])
                        if valid[3] and total > 0:
                            row["joint_increment_r2"] = float((baseline @ baseline - remainder @ remainder)/total)
                        for target, other in ((0, 1), (1, 0)):
                            conditioned = np.column_stack([design, standard[:, other]])
                            residual = _residualise(standard[:, [target, 3]], conditioned)
                            normal, available = _standardise(residual)
                            if valid[target] and valid[3] and available.all():
                                row[f"f{84+target}_partial_ic"] = float(normal[:, 0] @ normal[:, 1]/n)
                    increments.append(row)
    correlations, increments = pd.DataFrame(correlations), pd.DataFrame(increments)
    summary = []
    for keys, rows in increments.groupby(["side", "statistic", "style_neutral"], sort=True):
        for metric in ("f84_partial_ic", "f85_partial_ic", "joint_increment_r2"):
            summary.append(dict(side=keys[0], statistic=keys[1], style_neutral=keys[2], metric=metric,
                **mean_uncertainty(rows[metric], nw_lag=nw_lag)))
    for keys, rows in correlations.groupby(["side", "statistic", "left", "right"], sort=True):
        summary.append(dict(side=keys[0], statistic=keys[1], left=keys[2], right=keys[3],
            metric="correlation", **mean_uncertainty(rows.correlation, nw_lag=nw_lag)))
    return dict(daily_correlations=correlations, daily_conditional_increments=increments,
        coverage=pd.DataFrame(coverage), summary=pd.DataFrame(summary)), spectra


def read_development_dates(path):
    values = [row.strip() for row in Path(path).read_text(encoding="utf-8-sig").splitlines() if row.strip()]
    if not values or values != sorted(set(values)) or any(date.fromisoformat(value).isoformat() != value for value in values):
        raise ValueError("development date file must contain ordered unique ISO dates")
    return values


def evaluate_depth_dependence(panel, return_column, date_file, root, local_temp_root, *, nw_lag, publish_outputs):
    from .ml import structural
    dates = read_development_dates(date_file)
    if not set(dates).issubset(set(panel.date)):
        raise ValueError("development date is outside the accepted formal panel")
    destination = root/"depth_dependence"
    destination.mkdir(exist_ok=True)
    identity = dict(parent=file_identity(root/"evaluation_identity.json"),
        date_file=file_identity(date_file), dates=list_identity(dates),
        code=file_identity(Path(__file__)), pca_code=file_identity(Path(structural.__file__)), nw_lag=nw_lag)
    receipt_path = destination/"result.json"
    if receipt_path.exists():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if receipt["identity"] != identity or any(file_identity(destination/item["name"])["file_sha256"] != item["sha256"] for item in receipt["files"]):
            raise ValueError("depth dependence recovery identity or files differ")
        return receipt
    tables, spectrum = depth_dependence(panel, return_column, dates, nw_lag=nw_lag)
    with tempfile.TemporaryDirectory(prefix="depth-dependence-", dir=local_temp_root) as hot:
        hot = Path(hot)
        for name, table in tables.items():
            table.to_parquet(hot/f"{name}.parquet", index=False)
        atomic_write_json(hot/"spectrum.json", json_safe(spectrum))
        files = publish_outputs(hot, destination)
    receipt = dict(passed=True, dates=dates, identity=identity, files=files,
        conditional_controls="same-side union and the other best-depth projection; also report existing PIT style controls",
        increment="daily in-sample incremental R2 of f84 and f85 added together to union, with and without PIT style controls; descriptive, not out-of-sample predictive performance",
        weighting="daily equal means and frozen NW lag; effective rank uses factor-only complete cases and existing equal-date rank spectrum")
    atomic_write_json(receipt_path, receipt)
    return receipt
