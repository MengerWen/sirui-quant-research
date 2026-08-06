#!/usr/bin/env python3
"""Build read-only full, yearly, monthly, and correlation-validity reports."""

from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import pandas as pd


EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
OPEN5M_EVALUATION_ID = "intraday_open5m_vwap0944_0945_v1"
OPEN5M_STUDY_ID = "formal_logic_intraday_open5m_2025_2026h1_v1"
OPEN5M_WINDOW_ID = "open5m_v1"
OPEN5M_WINDOW_TOKEN = "win_0930_0935"
OPEN5M_LABEL_FAMILY_ID = "intraday_vwap_0944_0945_from_0935_v1"
OPEN5M_MAX_DATE = "2026-06-30"
DEFAULT_WINDOW_TOKEN = "win_0930_0933"
SCHEMA_VERSION = "intraday-formal-interval-report-v2"
PURPOSE = "report_only_not_factor_selection_or_parameter_tuning"
FULL_PERIOD = "full_2025_to_2026-07-31"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _nw_tstat(values: pd.Series, lag: int = 1) -> float:
    x = pd.to_numeric(values, errors="coerce").dropna().to_numpy(dtype=float)
    n = len(x)
    if n < 3:
        return float("nan")
    mean = float(x.mean())
    errors = x - mean
    variance = float(errors @ errors) / n
    for offset in range(1, min(lag, n - 1) + 1):
        covariance = float(errors[offset:] @ errors[:-offset]) / n
        variance += 2.0 * (1.0 - offset / (lag + 1.0)) * covariance
    return mean / np.sqrt(variance / n) if variance > 0 else float("nan")


def _read_declared(
    evaluation_root: Path, declaration: Mapping[str, object]
) -> pd.DataFrame:
    path = (evaluation_root / str(declaration.get("path", ""))).resolve()
    if (
        evaluation_root not in path.parents
        or not path.is_file()
        or declaration.get("sha256") != _sha256(path)
    ):
        raise ValueError(f"evaluation table declaration changed: {path}")
    frame = pd.read_parquet(path)
    if len(frame) != int(declaration.get("rows", -1)):
        raise ValueError(f"evaluation table row count changed: {path}")
    return frame


def _undefined_reason(n: int) -> str:
    return "insufficient_observations" if n < 2 else "constant_input_or_zero_variance"


def _metric_fields(values: pd.Series, *, prefix: str) -> dict[str, object]:
    numeric = pd.to_numeric(values, errors="coerce")
    valid = numeric.dropna()
    return {
        f"valid_{prefix}_days": int(numeric.notna().sum()),
        f"mean_{prefix}": float(numeric.mean()),
        f"{prefix}_std": float(numeric.std(ddof=1)),
        f"{prefix}_newey_west_t": _nw_tstat(numeric),
        f"positive_{prefix}_share": (
            float((valid > 0).mean()) if len(valid) else float("nan")
        ),
        f"positive_{prefix}_days": int((valid > 0).sum()),
        f"negative_{prefix}_days": int((valid < 0).sum()),
        f"cumulative_{prefix}": float(valid.sum()),
    }


def _period_factor_rows(
    *,
    record_id: str,
    daily: pd.DataFrame,
    periods: Mapping[str, tuple[str, str]],
    factor_non_null_by_date: Mapping[str, tuple[int, int]],
    full_group_metrics: Mapping[str, object],
    full_period: str = FULL_PERIOD,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Aggregate only daily ICs for slices and inventory every correlation."""

    values = daily.copy()
    if "pearson_ic" not in values.columns:
        values["pearson_ic"] = float("nan")
    values["date"] = pd.to_datetime(values["date"], errors="raise")
    if set(("n", "rank_ic", "pearson_ic")).difference(values.columns):
        raise ValueError(f"daily correlation columns are missing: {record_id}")
    inventory: list[dict[str, object]] = []
    for row in values.itertuples(index=False):
        day = pd.Timestamp(row.date).strftime("%Y-%m-%d")
        n = int(row.n)
        for correlation_type in ("rank_ic", "pearson_ic"):
            raw_value = getattr(row, correlation_type)
            valid = pd.notna(raw_value) and np.isfinite(float(raw_value))
            inventory.append(
                {
                    "record_id": record_id,
                    "date": day,
                    "correlation_type": correlation_type,
                    "validity_state": "valid" if valid else "undefined",
                    "reason": "finite" if valid else _undefined_reason(n),
                    "n": n,
                    "value": float(raw_value) if valid else float("nan"),
                }
            )

    rows: list[dict[str, object]] = []
    for period, (start, end) in periods.items():
        mask = (values["date"] >= pd.Timestamp(start)) & (
            values["date"] <= pd.Timestamp(end)
        )
        selected = values.loc[mask].copy()
        selected_dates = selected["date"].dt.strftime("%Y-%m-%d").tolist()
        coverage = [factor_non_null_by_date[day] for day in selected_dates]
        factor_non_null = sum(int(value[0]) for value in coverage)
        panel_rows = sum(int(value[1]) for value in coverage)
        rank_ic = pd.to_numeric(selected["rank_ic"], errors="coerce")
        pearson_ic = pd.to_numeric(selected["pearson_ic"], errors="coerce")
        rank_undefined = [
            _undefined_reason(int(n))
            for n, value in zip(selected["n"], rank_ic)
            if pd.isna(value)
        ]
        pearson_undefined = [
            _undefined_reason(int(n))
            for n, value in zip(selected["n"], pearson_ic)
            if pd.isna(value)
        ]
        is_full = period == full_period
        rows.append(
            {
                "record_id": record_id,
                "period": period,
                "period_start": start,
                "period_end": end,
                "trading_days": int(len(selected)),
                "valid_stock_days": int(
                    pd.to_numeric(selected["n"], errors="raise").sum()
                ),
                "factor_non_null_rate": (
                    float(factor_non_null / panel_rows)
                    if panel_rows
                    else float("nan")
                ),
                **_metric_fields(rank_ic, prefix="rank_ic"),
                **_metric_fields(pearson_ic, prefix="pearson_ic"),
                "undefined_rank_ic_days": len(rank_undefined),
                "undefined_pearson_ic_days": len(pearson_undefined),
                "undefined_rank_ic_insufficient_observations_days": rank_undefined.count(
                    "insufficient_observations"
                ),
                "undefined_rank_ic_constant_or_zero_variance_days": rank_undefined.count(
                    "constant_input_or_zero_variance"
                ),
                "undefined_pearson_ic_insufficient_observations_days": pearson_undefined.count(
                    "insufficient_observations"
                ),
                "undefined_pearson_ic_constant_or_zero_variance_days": pearson_undefined.count(
                    "constant_input_or_zero_variance"
                ),
                "undefined_rank_ic_reasons": json.dumps(
                    {
                        reason: rank_undefined.count(reason)
                        for reason in sorted(set(rank_undefined))
                    },
                    sort_keys=True,
                ),
                "undefined_pearson_ic_reasons": json.dumps(
                    {
                        reason: pearson_undefined.count(reason)
                        for reason in sorted(set(pearson_undefined))
                    },
                    sort_keys=True,
                ),
                "group_metric_state": (
                    "computed_from_unified_full_evaluation"
                    if is_full
                    else "not_computed_for_slice"
                ),
                "top_minus_bottom_bps": (
                    float(full_group_metrics["top_minus_bottom_bps"])
                    if is_full
                    else float("nan")
                ),
                "bin_count": (
                    int(full_group_metrics["bin_count"]) if is_full else 0
                ),
            }
        )
    return rows, inventory


def _exclusion_reasons(
    exclusions: Sequence[Mapping[str, object]], month: str
) -> list[str]:
    reasons: set[str] = set()
    for declaration in exclusions:
        if not str(declaration.get("date", "")).startswith(f"{month}-"):
            continue
        if declaration.get("reason"):
            reasons.add(str(declaration["reason"]))
        additional = declaration.get("additional_failures", [])
        if isinstance(additional, list):
            reasons.update(
                str(value.get("reason", ""))
                for value in additional
                if isinstance(value, Mapping) and value.get("reason")
            )
    return sorted(reasons)


def _monthly_factor_rows(
    *,
    record_id: str,
    daily: pd.DataFrame,
    expected_months: Sequence[str],
    exclusions: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    values = daily.copy()
    if "pearson_ic" not in values.columns:
        values["pearson_ic"] = float("nan")
    values["date"] = pd.to_datetime(values["date"], errors="raise")
    values["month"] = values["date"].dt.to_period("M").astype(str)
    grouped = {str(month): frame for month, frame in values.groupby("month", sort=True)}
    rows: list[dict[str, object]] = []
    for month in expected_months:
        frame = grouped.get(month)
        exclusion_count = sum(
            str(value.get("date", "")).startswith(f"{month}-")
            for value in exclusions
            if isinstance(value, Mapping)
        )
        base = {
            "record_id": record_id,
            "month": month,
            "excluded_trading_date_count": exclusion_count,
            "excluded_reasons": "|".join(_exclusion_reasons(exclusions, month)),
            "group_metric_state": "not_computed_for_slice",
            "top_minus_bottom_bps": float("nan"),
            "bin_count": 0,
        }
        if frame is None:
            rows.append(
                {
                    **base,
                    "availability_state": "excluded_by_interval_contract",
                    "trading_days": 0,
                    "valid_stock_days": 0,
                    "valid_ic_days": 0,
                    "valid_rank_ic_days": 0,
                    "valid_pearson_ic_days": 0,
                    "mean_rank_ic": float("nan"),
                    "rank_ic_std": float("nan"),
                    "rank_ic_newey_west_t": float("nan"),
                    "newey_west_t": float("nan"),
                    "cumulative_rank_ic": float("nan"),
                    "positive_rank_ic_days": 0,
                    "negative_rank_ic_days": 0,
                    "positive_rank_ic_share": float("nan"),
                    "mean_pearson_ic": float("nan"),
                    "pearson_ic_std": float("nan"),
                    "pearson_ic_newey_west_t": float("nan"),
                    "positive_pearson_ic_share": float("nan"),
                    "undefined_rank_ic_days": 0,
                    "undefined_pearson_ic_days": 0,
                }
            )
            continue
        rank = pd.to_numeric(frame["rank_ic"], errors="coerce")
        pearson = pd.to_numeric(frame["pearson_ic"], errors="coerce")
        rank_fields = _metric_fields(rank, prefix="rank_ic")
        pearson_fields = _metric_fields(pearson, prefix="pearson_ic")
        rows.append(
            {
                **base,
                "availability_state": "evaluated",
                "trading_days": int(len(frame)),
                "valid_stock_days": int(pd.to_numeric(frame["n"], errors="raise").sum()),
                "valid_ic_days": rank_fields["valid_rank_ic_days"],
                **rank_fields,
                **pearson_fields,
                "newey_west_t": rank_fields["rank_ic_newey_west_t"],
                "undefined_rank_ic_days": int(rank.isna().sum()),
                "undefined_pearson_ic_days": int(pearson.isna().sum()),
            }
        )
    return rows


def _panel_non_null_inventory(
    *,
    output_root: Path,
    trading_dates: Sequence[str],
    formal_columns: Mapping[str, str],
    window_token: str = DEFAULT_WINDOW_TOKEN,
) -> dict[str, dict[str, tuple[int, int]]]:
    result = {record_id: {} for record_id in formal_columns}
    columns = list(formal_columns.values())
    for day in trading_dates:
        shard = (
            output_root
            / f"panel_{window_token.replace('win_', 'win', 1)}"
            / "shards"
            / f"date={day}.parquet"
        )
        if not shard.is_file():
            raise FileNotFoundError(shard)
        frame = pd.read_parquet(shard, columns=columns)
        counts = frame.notna().sum()
        for record_id, column in formal_columns.items():
            result[record_id][day] = (int(counts[column]), int(len(frame)))
    return result


def _write_frame(frame: pd.DataFrame, csv_path: Path, parquet_path: Path) -> None:
    frame.to_csv(csv_path, index=False)
    frame.to_parquet(parquet_path, index=False)


def _report_identity(
    contract: Mapping[str, object],
) -> tuple[str, str]:
    evaluation_ids = contract.get("evaluation_ids")
    if (
        not isinstance(evaluation_ids, list)
        or len(evaluation_ids) != 1
        or not isinstance(evaluation_ids[0], str)
    ):
        raise ValueError("formal interval report requires one evaluation")
    evaluation_id = evaluation_ids[0]
    factor_window = contract.get("factor_window")
    window_token = (
        str(factor_window.get("window_token", ""))
        if isinstance(factor_window, Mapping)
        else DEFAULT_WINDOW_TOKEN
    )
    if evaluation_id == EVALUATION_ID:
        if not window_token:
            window_token = DEFAULT_WINDOW_TOKEN
        return evaluation_id, window_token
    if evaluation_id != OPEN5M_EVALUATION_ID:
        raise ValueError("formal interval report evaluation is unsupported")
    bound_dates = [
        str(contract.get(key, ""))
        for key in ("requested_start", "requested_end", "actual_start", "actual_end")
    ]
    trading_dates = contract.get("trading_dates")
    if isinstance(trading_dates, list):
        bound_dates.extend(str(value) for value in trading_dates)
    exclusions = contract.get("excluded_trading_dates")
    if isinstance(exclusions, list):
        bound_dates.extend(
            str(value.get("date", ""))
            for value in exclusions
            if isinstance(value, Mapping)
        )
    if (
        contract.get("study_id") != OPEN5M_STUDY_ID
        or factor_window
        != {"window_id": OPEN5M_WINDOW_ID, "window_token": OPEN5M_WINDOW_TOKEN}
        or contract.get("label_family_id") != OPEN5M_LABEL_FAMILY_ID
        or any(not value or value > OPEN5M_MAX_DATE for value in bound_dates)
    ):
        raise ValueError("open5m interval report identity/date ceiling mismatch")
    return evaluation_id, OPEN5M_WINDOW_TOKEN


def _report_periods(
    contract: Mapping[str, object],
    *,
    evaluation_id: str,
) -> tuple[dict[str, tuple[str, str]], str]:
    if evaluation_id == EVALUATION_ID:
        return (
            {
                "2025": ("2025-01-01", "2025-12-31"),
                "2026_through_2026-07-31": ("2026-01-01", "2026-07-31"),
                FULL_PERIOD: ("2025-01-01", "2026-07-31"),
            },
            FULL_PERIOD,
        )
    start = str(contract["requested_start"])
    end = str(contract["requested_end"])
    if start > end:
        raise ValueError("formal interval report date range is reversed")
    start_year = int(start[:4])
    end_year = int(end[:4])
    periods: dict[str, tuple[str, str]] = {}
    for year in range(start_year, end_year + 1):
        segment_start = max(start, f"{year:04d}-01-01")
        segment_end = min(end, f"{year:04d}-12-31")
        periods[
            f"{year:04d}_{segment_start}_to_{segment_end}"
        ] = (segment_start, segment_end)
    full_period = f"full_{start}_to_{end}"
    periods[full_period] = (start, end)
    return periods, full_period


def _read_report_bundle(
    evaluation_root: Path,
    record_id: str,
    bundle: Mapping[str, object],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    tables = bundle.get("tables")
    if not isinstance(tables, Mapping):
        raise ValueError(f"invalid result bundle: {record_id}")
    required = {"summary", "daily", "groups", "bins", "availability"}
    if required.difference(tables):
        raise ValueError(f"missing result tables: {record_id}")
    return tuple(
        _read_declared(evaluation_root, tables[name])
        for name in ("summary", "daily", "groups", "bins", "availability")
    )


def build_report(
    *,
    output_root: str | Path,
    report_root: str | Path,
    interval_contract: str | Path,
    panel_seed_import: str | Path | None = None,
    panel_resume_validation: str | Path | None = None,
    read_workers: int = 1,
) -> dict[str, object]:
    if not 1 <= read_workers <= 64:
        raise ValueError("read_workers must be between 1 and 64")
    root = Path(output_root).expanduser().resolve()
    target = Path(report_root).expanduser().resolve()
    contract_path = Path(interval_contract).expanduser().resolve()
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    trading_dates = contract.get("trading_dates")
    exclusions = contract.get("excluded_trading_dates")
    if (
        contract.get("schema_version")
        not in {
            "formal-intraday-interval-extension-v1",
            "formal-intraday-interval-extension-v2",
            "formal-intraday-interval-extension-v3",
        }
        or contract.get("status") != "accepted"
        or not isinstance(trading_dates, list)
        or not trading_dates
        or not isinstance(exclusions, list)
    ):
        raise ValueError("formal interval contract is incomplete")
    evaluation_id, window_token = _report_identity(contract)
    recovery_contract: dict[str, object] | None = None
    if (
        evaluation_id == EVALUATION_ID
        and contract.get("requested_start") == "2025-01-02"
    ):
        seed_path = Path(str(panel_seed_import or "")).resolve()
        resume_path = Path(str(panel_resume_validation or "")).resolve()
        if not seed_path.is_file() or not resume_path.is_file():
            raise ValueError("report requires panel recovery evidence")
        seed = json.loads(seed_path.read_text(encoding="utf-8"))
        resume = json.loads(resume_path.read_text(encoding="utf-8"))
        lineage = seed.get("recovery_lineage")
        engine_contract = seed.get("fixed_history_engine_config_contract")
        label_contract = seed.get("label_resume_compatibility_contract")
        label_resume = resume.get("label_resume_compatibility")
        if (
            seed.get("source_seed_date_count") != 131
            or seed.get("source_suffix_reused_date_count") != 131
            or seed.get("reused_date_count") != 363
            or seed.get("recovery_seed_date_count") != 232
            or seed.get("newly_processed_prefix_date_count") != 1
            or seed.get("prefix_total_date_count") != 233
            or seed.get("unified_total_date_count") != 364
            or resume.get("processed") != 1
            or resume.get("skipped") != 363
            or resume.get("failed") != 0
            or not isinstance(lineage, Mapping)
            or not isinstance(engine_contract, Mapping)
            or not isinstance(label_contract, Mapping)
            or label_contract.get("compatible_date_count") != 363
            or not isinstance(label_resume, Mapping)
            or label_resume.get("accepted_date_count") != 363
            or label_resume.get("accepted_dates_sha256")
            != label_contract.get("compatible_dates_sha256")
            or lineage.get("business_semantics_changed") is not False
            or lineage.get("parameter_recalibration") is not False
            or lineage.get("factor_selection") is not False
        ):
            raise ValueError("report panel recovery contract mismatch")
        recovery_contract = {
            "source_imported": 131,
            "recovery_imported": 232,
            "newly_computed": 1,
            "total_prefix_coverage": 233,
            "unified_coverage": 364,
            "processed": 1,
            "skipped": 363,
            "failed": 0,
            "panel_seed_import": {
                "path": str(seed_path), "sha256": _sha256(seed_path)
            },
            "panel_resume_validation": {
                "path": str(resume_path), "sha256": _sha256(resume_path)
            },
            "recovery_lineage": lineage,
            "fixed_history_engine_config_contract": engine_contract,
            "label_resume_compatibility_contract": label_contract,
            "label_resume_compatibility": label_resume,
        }
    expected_months = [
        str(value)
        for value in pd.period_range(
            start=str(contract["requested_start"]),
            end=str(contract["requested_end"]),
            freq="M",
        )
    ]
    target.mkdir(parents=True, exist_ok=False)
    evaluation_root = root / "evaluations" / f"evaluation={evaluation_id}"
    manifest_path = evaluation_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    bundles = manifest.get("result_bundles")
    if (
        manifest.get("evaluation_id") != evaluation_id
        or manifest.get("expected_factors") != 165
        or manifest.get("failed_factors") != 0
        or not isinstance(bundles, Mapping)
        or len(bundles) != 165
        or manifest.get("date_range", {}).get("observed_days") != trading_dates
    ):
        raise ValueError("formal interval evaluation manifest is incomplete")
    formal_columns = {
        str(record_id): str(bundle.get("formal_column", ""))
        for record_id, bundle in bundles.items()
        if isinstance(bundle, Mapping)
    }
    if len(formal_columns) != 165 or any(not value for value in formal_columns.values()):
        raise ValueError("formal factor column inventory mismatch")
    coverage = _panel_non_null_inventory(
        output_root=root,
        trading_dates=trading_dates,
        formal_columns=formal_columns,
        window_token=window_token,
    )
    periods, full_period = _report_periods(
        contract,
        evaluation_id=evaluation_id,
    )
    all_rows: list[dict[str, object]] = []
    period_rows: list[dict[str, object]] = []
    monthly_rows: list[dict[str, object]] = []
    validity_rows: list[dict[str, object]] = []
    pending_reads: list[
        tuple[
            str,
            Mapping[str, object],
            Future[
                tuple[
                    pd.DataFrame,
                    pd.DataFrame,
                    pd.DataFrame,
                    pd.DataFrame,
                    pd.DataFrame,
                ]
            ],
        ]
    ] = []
    with ThreadPoolExecutor(
        max_workers=read_workers,
        thread_name_prefix="intraday-report-read",
    ) as read_pool:
        for record_id, bundle in sorted(bundles.items()):
            if not isinstance(bundle, Mapping):
                raise ValueError(f"invalid result bundle: {record_id}")
            pending_reads.append(
                (
                    str(record_id),
                    bundle,
                    read_pool.submit(
                        _read_report_bundle,
                        evaluation_root,
                        str(record_id),
                        bundle,
                    ),
                )
            )

        for record_id, bundle, future in pending_reads:
            summary, daily, groups, bins, availability = future.result()
            if len(summary) != 1 or len(availability) != 1 or len(bins) != 100:
                raise ValueError(f"formal result table shape mismatch: {record_id}")
            return_columns = [
                name for name in groups.columns if str(name).endswith("_bps")
            ]
            if len(return_columns) != 1:
                raise ValueError(f"group return column mismatch: {record_id}")
            ordered = groups.dropna(subset=["group_id"]).sort_values("group_id")
            top_minus_bottom = (
                float(ordered.iloc[-1][return_columns[0]])
                - float(ordered.iloc[0][return_columns[0]])
                if len(ordered) >= 2
                else float("nan")
            )
            factor_periods, factor_validity = _period_factor_rows(
                record_id=str(record_id),
                daily=daily,
                periods=periods,
                factor_non_null_by_date=coverage[str(record_id)],
                full_group_metrics={
                    "top_minus_bottom_bps": top_minus_bottom,
                    "bin_count": len(bins),
                },
                full_period=full_period,
            )
            period_rows.extend(factor_periods)
            validity_rows.extend(factor_validity)
            full_row = next(
                value for value in factor_periods if value["period"] == full_period
            )
            all_rows.append(
                {
                    **full_row,
                    "availability_state": bundle.get("availability_state"),
                    "formal_column": bundle.get("formal_column"),
                    "date_coverage": float(summary.iloc[0]["coverage"]),
                }
            )
            monthly_rows.extend(
                _monthly_factor_rows(
                    record_id=str(record_id),
                    daily=daily,
                    expected_months=expected_months,
                    exclusions=exclusions,
                )
            )
    all_period = pd.DataFrame(all_rows).sort_values("record_id")
    period = pd.DataFrame(period_rows).sort_values(["period", "record_id"])
    monthly = pd.DataFrame(monthly_rows).sort_values(["month", "record_id"])
    validity = pd.DataFrame(validity_rows).sort_values(
        ["date", "record_id", "correlation_type"]
    )
    if (
        len(all_period) != 165
        or len(period) != 165 * len(periods)
        or len(monthly) != 165 * len(expected_months)
        or len(validity) != 165 * len(trading_dates) * 2
        or set(period["period"]) != set(periods)
    ):
        raise ValueError("formal interval report inventory mismatch")
    files: dict[str, Path] = {}
    for stem, frame in (
        ("ALL_PERIOD_FACTOR_METRICS", all_period),
        ("PERIOD_FACTOR_METRICS", period),
        ("MONTHLY_FACTOR_METRICS", monthly),
        ("CORRELATION_VALIDITY_INVENTORY", validity),
    ):
        csv_path = target / f"{stem}.csv"
        parquet_path = target / f"{stem}.parquet"
        _write_frame(frame, csv_path, parquet_path)
        files[f"{stem.lower()}_csv"] = csv_path
        files[f"{stem.lower()}_parquet"] = parquet_path
    rankings: dict[str, dict[str, object]] = {}
    for filename, key, column in (
        ("RANKING_MEAN_RANK_IC.csv", "mean_rank_ic", "mean_rank_ic"),
        ("RANKING_MEAN_PEARSON_IC.csv", "mean_pearson_ic", "mean_pearson_ic"),
        ("RANKING_NEWEY_WEST_T.csv", "newey_west_t", "rank_ic_newey_west_t"),
        ("RANKING_TOP_MINUS_BOTTOM_BPS.csv", "top_minus_bottom_bps", "top_minus_bottom_bps"),
    ):
        path = target / filename
        ordered = all_period.sort_values(
            [column, "record_id"], ascending=[False, True], na_position="last"
        ).copy()
        ordered.insert(0, "purpose", PURPOSE)
        ordered.to_csv(path, index=False)
        rankings[key] = {
            "path": str(path),
            "sha256": _sha256(path),
            "metric": column,
            "purpose": PURPOSE,
        }
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "output_root": str(root),
        "evaluation_manifest": {"path": str(manifest_path), "sha256": _sha256(manifest_path)},
        "evaluation_id": evaluation_id,
        "factor_window_token": window_token,
        "interval_contract": {"path": str(contract_path), "sha256": _sha256(contract_path)},
        "factor_count": len(all_period),
        "period_row_count": len(period),
        "monthly_row_count": len(monthly),
        "correlation_validity_row_count": len(validity),
        "undefined_correlation_count": int((validity["validity_state"] == "undefined").sum()),
        "periods": list(periods),
        "full_period": full_period,
        "months": sorted(monthly["month"].unique()),
        "files": {
            key: {"path": str(path), "sha256": _sha256(path), "bytes": path.stat().st_size}
            for key, path in files.items()
        },
        "rankings": rankings,
        "ranking_policy": PURPOSE,
        "parameter_recalibration": False,
        "factor_selection": False,
        "factor_sign_flip": False,
        "read_workers": read_workers,
    }
    if recovery_contract is not None:
        payload["panel_recovery"] = recovery_contract
    manifest_target = target / "INTERVAL_REPORT_MANIFEST.json"
    temporary = manifest_target.with_name(f".{manifest_target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, manifest_target)
    return {
        **payload,
        "manifest": {"path": str(manifest_target), "sha256": _sha256(manifest_target)},
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--report-root", type=Path, required=True)
    parser.add_argument("--interval-contract", type=Path, required=True)
    parser.add_argument("--panel-seed-import", type=Path)
    parser.add_argument("--panel-resume-validation", type=Path)
    parser.add_argument("--read-workers", type=int, default=1)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_report(
        output_root=args.output_root,
        report_root=args.report_root,
        interval_contract=args.interval_contract,
        panel_seed_import=args.panel_seed_import,
        panel_resume_validation=args.panel_resume_validation,
        read_workers=args.read_workers,
    )
    target = args.json_output.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    print(json.dumps({"path": str(target), "sha256": _sha256(target)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
