#!/usr/bin/env python3
"""Build read-only all-period rankings and monthly RankIC summaries."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import pandas as pd


EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
SCHEMA_VERSION = "intraday-formal-interval-report-v1"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _nw_tstat(values: pd.Series, lag: int = 1) -> float:
    x = values.dropna().to_numpy(dtype=float)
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
    evaluation_root: Path,
    declaration: Mapping[str, object],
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


def _exclusion_reasons(
    exclusions: Sequence[Mapping[str, object]],
    month: str,
) -> list[str]:
    reasons: set[str] = set()
    for declaration in exclusions:
        if not str(declaration.get("date", "")).startswith(f"{month}-"):
            continue
        reason = str(declaration.get("reason", ""))
        if reason:
            reasons.add(reason)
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
    values_by_month = daily.copy()
    values_by_month["date"] = pd.to_datetime(
        values_by_month["date"], errors="raise"
    )
    values_by_month["month"] = (
        values_by_month["date"].dt.to_period("M").astype(str)
    )
    grouped = {
        str(month): values
        for month, values in values_by_month.groupby("month", sort=True)
    }
    rows: list[dict[str, object]] = []
    for month in expected_months:
        values = grouped.get(month)
        exclusion_count = sum(
            str(value.get("date", "")).startswith(f"{month}-")
            for value in exclusions
            if isinstance(value, Mapping)
        )
        exclusion_reasons = "|".join(
            _exclusion_reasons(exclusions, month)
        )
        if values is None:
            rows.append(
                {
                    "record_id": record_id,
                    "month": month,
                    "availability_state": "excluded_by_interval_contract",
                    "excluded_trading_date_count": exclusion_count,
                    "excluded_reasons": exclusion_reasons,
                    "trading_days": 0,
                    "valid_ic_days": 0,
                    "valid_stock_days": 0,
                    "mean_rank_ic": float("nan"),
                    "rank_ic_std": float("nan"),
                    "newey_west_t": float("nan"),
                    "cumulative_rank_ic": float("nan"),
                    "positive_rank_ic_days": 0,
                    "negative_rank_ic_days": 0,
                    "positive_rank_ic_share": float("nan"),
                }
            )
            continue
        ic = pd.to_numeric(values["rank_ic"], errors="coerce")
        valid_ic = ic.dropna()
        rows.append(
            {
                "record_id": record_id,
                "month": month,
                "availability_state": "evaluated",
                "excluded_trading_date_count": exclusion_count,
                "excluded_reasons": exclusion_reasons,
                "trading_days": int(len(values)),
                "valid_ic_days": int(ic.notna().sum()),
                "valid_stock_days": int(
                    pd.to_numeric(values["n"], errors="raise").sum()
                ),
                "mean_rank_ic": float(ic.mean()),
                "rank_ic_std": float(ic.std(ddof=1)),
                "newey_west_t": _nw_tstat(ic),
                "cumulative_rank_ic": float(ic.sum()),
                "positive_rank_ic_days": int((valid_ic > 0).sum()),
                "negative_rank_ic_days": int((valid_ic < 0).sum()),
                "positive_rank_ic_share": (
                    float((valid_ic > 0).mean())
                    if len(valid_ic)
                    else float("nan")
                ),
            }
        )
    return rows


def build_report(
    *,
    output_root: str | Path,
    report_root: str | Path,
    interval_contract: str | Path,
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    target = Path(report_root).expanduser().resolve()
    contract_path = Path(interval_contract).expanduser().resolve()
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    trading_dates = contract.get("trading_dates")
    exclusions = contract.get("excluded_trading_dates")
    if (
        contract.get("schema_version")
        != "formal-intraday-interval-extension-v1"
        or contract.get("status") != "accepted"
        or contract.get("evaluation_ids") != [EVALUATION_ID]
        or not isinstance(trading_dates, list)
        or not trading_dates
        or not isinstance(exclusions, list)
    ):
        raise ValueError("formal interval contract is incomplete")
    expected_months = [
        str(value)
        for value in pd.period_range(
            start=str(contract["requested_start"]),
            end=str(contract["requested_end"]),
            freq="M",
        )
    ]
    target.mkdir(parents=True, exist_ok=False)
    evaluation_root = (
        root / "evaluations" / f"evaluation={EVALUATION_ID}"
    )
    manifest_path = evaluation_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    bundles = manifest.get("result_bundles")
    if (
        manifest.get("evaluation_id") != EVALUATION_ID
        or manifest.get("expected_factors") != 165
        or manifest.get("failed_factors") != 0
        or not isinstance(bundles, Mapping)
        or len(bundles) != 165
        or manifest.get("date_range", {}).get("observed_days")
        != trading_dates
    ):
        raise ValueError("formal interval evaluation manifest is incomplete")
    all_rows: list[dict[str, object]] = []
    monthly_rows: list[dict[str, object]] = []
    for record_id, bundle in sorted(bundles.items()):
        if not isinstance(bundle, Mapping):
            raise ValueError(f"invalid result bundle: {record_id}")
        tables = bundle.get("tables")
        if not isinstance(tables, Mapping):
            raise ValueError(f"missing result tables: {record_id}")
        summary = _read_declared(evaluation_root, tables["summary"])
        daily = _read_declared(evaluation_root, tables["daily"])
        groups = _read_declared(evaluation_root, tables["groups"])
        bins = _read_declared(evaluation_root, tables["bins"])
        availability = _read_declared(evaluation_root, tables["availability"])
        if len(summary) != 1 or len(availability) != 1 or len(bins) != 100:
            raise ValueError(f"formal result table shape mismatch: {record_id}")
        return_columns = [
            value for value in groups.columns if str(value).endswith("_bps")
        ]
        if len(return_columns) != 1:
            raise ValueError(f"group return column mismatch: {record_id}")
        return_column = return_columns[0]
        ordered_groups = groups.dropna(subset=["group_id"]).sort_values("group_id")
        top_minus_bottom = (
            float(ordered_groups.iloc[-1][return_column])
            - float(ordered_groups.iloc[0][return_column])
            if len(ordered_groups) >= 2
            else float("nan")
        )
        daily = daily.copy()
        rank_ic = pd.to_numeric(daily["rank_ic"], errors="coerce")
        valid_rank_ic = rank_ic.dropna()
        summary_row = summary.iloc[0]
        availability_row = availability.iloc[0]
        all_rows.append(
            {
                "record_id": record_id,
                "availability_state": bundle.get("availability_state"),
                "formal_column": bundle.get("formal_column"),
                "trading_days": int(summary_row["n_days"]),
                "valid_stock_days": int(summary_row["sample_count"]),
                "date_coverage": float(summary_row["coverage"]),
                "factor_non_null_rate": float(
                    availability_row["factor_coverage"]
                ),
                "mean_rank_ic": float(summary_row["mean_ic"]),
                "rank_ic_std": float(summary_row["std_ic"]),
                "newey_west_t": float(summary_row["t_nw"]),
                "positive_rank_ic_days": int((valid_rank_ic > 0).sum()),
                "negative_rank_ic_days": int((valid_rank_ic < 0).sum()),
                "positive_rank_ic_share": float(summary_row["pos_share"]),
                "cumulative_rank_ic": float(valid_rank_ic.sum()),
                "top_minus_bottom_bps": top_minus_bottom,
                "bin_count": len(bins),
            }
        )
        monthly_rows.extend(
            _monthly_factor_rows(
                record_id=record_id,
                daily=daily,
                expected_months=expected_months,
                exclusions=exclusions,
            )
        )
    all_period = pd.DataFrame(all_rows).sort_values("record_id")
    monthly = pd.DataFrame(monthly_rows).sort_values(["month", "record_id"])
    if (
        len(all_period) != 165
        or len(monthly) != 165 * len(expected_months)
        or set(monthly["month"]) != set(expected_months)
    ):
        raise ValueError("formal interval report inventory mismatch")
    all_csv = target / "ALL_PERIOD_FACTOR_METRICS.csv"
    all_parquet = target / "ALL_PERIOD_FACTOR_METRICS.parquet"
    monthly_csv = target / "MONTHLY_FACTOR_METRICS.csv"
    monthly_parquet = target / "MONTHLY_FACTOR_METRICS.parquet"
    all_period.to_csv(all_csv, index=False)
    all_period.to_parquet(all_parquet, index=False)
    monthly.to_csv(monthly_csv, index=False)
    monthly.to_parquet(monthly_parquet, index=False)
    rankings: dict[str, dict[str, object]] = {}
    for name, column in (
        ("mean_rank_ic", "mean_rank_ic"),
        ("newey_west_t", "newey_west_t"),
        ("cumulative_rank_ic", "cumulative_rank_ic"),
        ("top_minus_bottom_bps", "top_minus_bottom_bps"),
    ):
        path = target / f"RANKING_{name.upper()}.csv"
        ordered = all_period.sort_values(
            [column, "record_id"],
            ascending=[False, True],
            na_position="last",
        )
        ordered.to_csv(path, index=False)
        rankings[name] = {
            "path": str(path),
            "sha256": _sha256(path),
            "metric": column,
            "purpose": "report_only_not_factor_selection_or_parameter_tuning",
        }
    files = {
        "all_period_csv": all_csv,
        "all_period_parquet": all_parquet,
        "monthly_csv": monthly_csv,
        "monthly_parquet": monthly_parquet,
    }
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "output_root": str(root),
        "evaluation_manifest": {
            "path": str(manifest_path),
            "sha256": _sha256(manifest_path),
        },
        "interval_contract": {
            "path": str(contract_path),
            "sha256": _sha256(contract_path),
        },
        "factor_count": len(all_period),
        "monthly_row_count": len(monthly),
        "months": sorted(monthly["month"].unique()),
        "files": {
            key: {
                "path": str(path),
                "sha256": _sha256(path),
                "bytes": path.stat().st_size,
            }
            for key, path in files.items()
        },
        "rankings": rankings,
        "ranking_policy": (
            "report_only_not_factor_selection_or_parameter_tuning"
        ),
    }
    manifest_target = target / "INTERVAL_REPORT_MANIFEST.json"
    temporary = manifest_target.with_name(f".{manifest_target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, manifest_target)
    return {
        **payload,
        "manifest": {
            "path": str(manifest_target),
            "sha256": _sha256(manifest_target),
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--report-root", type=Path, required=True)
    parser.add_argument("--interval-contract", type=Path, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_report(
        output_root=args.output_root,
        report_root=args.report_root,
        interval_contract=args.interval_contract,
    )
    target = args.json_output.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    print(
        json.dumps(
            {"path": str(target), "sha256": _sha256(target)},
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
