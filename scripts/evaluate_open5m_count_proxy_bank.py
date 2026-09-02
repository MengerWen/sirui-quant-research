#!/usr/bin/env python3
"""Evaluate a frozen, versioned Open5m count-proxy bank."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Mapping, Sequence
from uuid import uuid4

import numpy as np
import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = next(
    path for path in REPO_ROOT.iterdir() if (path / "algobench" / "src").is_dir()
) / "algobench"
if str(ALGOBENCH_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_ROOT / "src"))

from algobench.formal_artifact_commit import (  # noqa: E402
    FACTOR_BLOCK_SCHEMA_VERSION,
    resolve_artifact_components,
)
from algobench.formal_preregister_loader import (  # noqa: E402
    CountProxyRegistry,
    load_count_proxy_registry,
    require_approved_formal_registry,
)
from algobench.interday_count_comparison import (  # noqa: E402
    ComparisonPeriod,
    daily_cross_sectional_ics,
    summarise_daily_ics,
)


SCHEMA_VERSION = "open5m-count-proxy-evaluation-v2"
MIN_NAMES = 30
RUN_PERIODS = {
    "canary": ("2026-04-01", "2026-04-01"),
    "q2": ("2026-04-01", "2026-06-30"),
    "full_history": ("2025-01-02", "2026-06-30"),
}
_DATE_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})")


def proxy_factor_metadata(registry: CountProxyRegistry) -> pd.DataFrame:
    """Adapt the immutable proxy manifest to the shared IC helper contract."""

    rows = []
    for item in registry.manifest:
        factor_id = str(item["factor_id"])
        rows.append(
            {
                "record_id": factor_id,
                "short_alias": factor_id,
                "formal_column": factor_id,
                "aggregation": "count",
                "kind": str(item["kind"]),
                "family_id": str(item["logical_factor_id"]),
                "period_ms": item.get("period_ms"),
                "kernel": item.get("kernel"),
            }
        )
    return pd.DataFrame(rows)


def evaluate_daily_frames(
    panels: Mapping[str, pd.DataFrame],
    labels: Mapping[str, pd.DataFrame],
    *,
    factor_metadata: pd.DataFrame,
    return_column: str,
    run_kind: str,
    start: str,
    end: str,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Evaluate already-loaded frames using the frozen shared definitions."""

    if run_kind not in RUN_PERIODS:
        raise ValueError(f"unsupported run_kind: {run_kind}")
    if not return_column or return_column != (
        "ret_intraday_vwap_0944_0945_from_d1_0935_last"
    ):
        raise ValueError("the Open5m proxy bank permits only the frozen intraday label")
    days = tuple(sorted(day for day in panels if start <= day <= end))
    if not days:
        raise ValueError("no panel days fall inside the requested interval")
    if set(days).difference(labels):
        raise ValueError(
            "missing label days: " + ", ".join(sorted(set(days).difference(labels)))
        )
    parts = [
        daily_cross_sectional_ics(
            panels[day],
            labels[day],
            factor_metadata,
            min_names=MIN_NAMES,
            label_columns=(return_column,),
        )
        for day in days
    ]
    daily = pd.concat(parts, ignore_index=True).sort_values(
        ["date", "record_id"], kind="mergesort"
    ).reset_index(drop=True)
    periods = [ComparisonPeriod(run_kind, start, end)]
    if run_kind == "full_history":
        periods.append(ComparisonPeriod("q2", "2026-04-01", "2026-06-30"))
    summary = summarise_daily_ics(
        daily,
        periods=tuple(periods),
        label_columns=(return_column,),
    )
    # The shared helper already leaves a one-day ICIR undefined.  Make this
    # contract explicit so a canary can never manufacture an ICIR.
    if run_kind == "canary" and summary["ICIR"].notna().any():
        raise ValueError("single-day canary ICIR must remain undefined")
    return daily, summary


def run_evaluation(
    *,
    panel_root: str | Path,
    output_root: str | Path,
    run_kind: str,
    start: str,
    end: str,
    result_json: str | Path,
    registry_path: str | Path,
    interval_contract_path: str | Path | None = None,
) -> Path:
    """Load committed factor blocks and labels, then publish IC artifacts."""

    if run_kind not in RUN_PERIODS:
        raise ValueError(f"unsupported run_kind: {run_kind}")
    expected_start, expected_end = RUN_PERIODS[run_kind]
    if (start, end) != (expected_start, expected_end):
        raise ValueError(
            f"{run_kind} requires interval {expected_start}..{expected_end}"
        )
    source = Path(panel_root).expanduser().resolve()
    output = Path(output_root).expanduser().resolve()
    result_path = Path(result_json).expanduser().resolve()
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"evaluation output root must be fresh: {output}")
    output.mkdir(parents=True, exist_ok=True)
    if result_path.parent != output:
        raise ValueError("result_json must be directly inside output_root")

    registry = load_count_proxy_registry(registry_path)
    require_approved_formal_registry(registry)
    panel_days = _discover_block_days(source, registry)
    selected = tuple(sorted(day for day in panel_days if start <= day <= end))
    if not selected:
        raise ValueError("no committed factor block days found")
    expected_dates = _expected_interval_dates(
        run_kind=run_kind,
        start=start,
        end=end,
        interval_contract_path=interval_contract_path,
    )
    if expected_dates is not None and selected != expected_dates:
        raise ValueError("committed factor block days differ from interval contract")
    label_dir = source / "intraday_labels" / registry.label_family_id / "shards"
    label_paths = _dated_parquets(label_dir)
    missing_labels = sorted(set(selected).difference(label_paths))
    if missing_labels:
        raise ValueError(f"missing frozen intraday labels: {missing_labels[:5]}")

    panels = {day: _read_factor_day(panel_days[day], registry) for day in selected}
    labels = {
        day: _read_label_day(
            label_paths[day], day=day, return_column=registry.return_column
        )
        for day in selected
    }
    daily, summary = evaluate_daily_frames(
        panels,
        labels,
        factor_metadata=proxy_factor_metadata(registry),
        return_column=registry.return_column,
        run_kind=run_kind,
        start=start,
        end=end,
    )
    daily_path = output / "daily_ic.parquet"
    summary_path = output / "period_summary.parquet"
    _atomic_write_parquet(daily, daily_path)
    _atomic_write_parquet(summary, summary_path)
    _atomic_write_csv(daily, output / "daily_ic.csv")
    _atomic_write_csv(summary, output / "period_summary.csv")
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "success",
        "run_kind": run_kind,
        "start": start,
        "end": end,
        "label": registry.return_column,
        "min_names": MIN_NAMES,
        "registry_hash": registry.registry_hash,
        "factor_count": len(registry.factor_ids),
        "day_count": len(selected),
        "daily_row_count": int(len(daily)),
        "summary_row_count": int(len(summary)),
        "ic_definition": "daily cross-sectional Pearson correlation",
        "rank_ic_definition": "daily cross-sectional Spearman correlation",
        "icir_definition": "mean daily Rank_IC / sample std daily Rank_IC; unannualized",
        "canary_icir_undefined": bool(
            run_kind == "canary" and summary["ICIR"].isna().all()
        ),
        "outputs": {
            "daily_ic": str(daily_path),
            "period_summary": str(summary_path),
        },
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write_json(payload, result_path)
    return result_path


def _discover_block_days(
    root: Path, registry: CountProxyRegistry
) -> dict[str, Path]:
    blocks = (
        root
        / f"panel_{registry.factor_window_token.replace('win_', 'win', 1)}"
        / "factor_blocks"
    )
    result: dict[str, Path] = {}
    if not blocks.is_dir():
        raise FileNotFoundError(f"factor block root does not exist: {blocks}")
    for path in blocks.glob("date=*"):
        match = _DATE_RE.fullmatch(path.name)
        if match and (path / "manifest.json").is_file():
            result[match.group(1)] = path
    return result


def _expected_interval_dates(
    *,
    run_kind: str,
    start: str,
    end: str,
    interval_contract_path: str | Path | None,
) -> tuple[str, ...] | None:
    if run_kind != "full_history":
        if interval_contract_path is not None:
            raise ValueError("interval contract is valid only for full_history")
        return None
    if interval_contract_path is None:
        raise ValueError("full_history requires an interval contract")
    path = Path(interval_contract_path).expanduser().resolve()
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("interval contract root must be an object")
    dates = payload.get("trading_dates")
    if not isinstance(dates, list) or not dates:
        raise ValueError("interval contract has no trading_dates")
    expected = tuple(str(value) for value in dates)
    if (
        len(expected) != len(set(expected))
        or tuple(sorted(expected)) != expected
        or payload.get("actual_start") != expected[0]
        or payload.get("actual_end") != expected[-1]
        or payload.get("trading_date_count") != len(expected)
        or any(not start <= day <= end for day in expected)
    ):
        raise ValueError("interval contract trading dates are inconsistent")
    return expected


def _read_factor_day(root: Path, registry: CountProxyRegistry) -> pd.DataFrame:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    metadata = manifest.get("metadata", {})
    if metadata.get("registry_hash") != registry.registry_hash:
        raise ValueError(f"factor block registry hash mismatch: {root}")
    components = resolve_artifact_components(
        root, expected_artifact_schema=FACTOR_BLOCK_SCHEMA_VERSION
    )
    merged: pd.DataFrame | None = None
    observed: list[str] = []
    for _, path in sorted(components.items()):
        frame = pd.read_parquet(path)
        factors = [column for column in frame if column not in {"date", "code"}]
        observed.extend(factors)
        if merged is None:
            merged = frame
        else:
            merged = merged.merge(
                frame, on=["date", "code"], how="inner", validate="one_to_one"
            )
    if merged is None or tuple(observed) != registry.factor_ids:
        raise ValueError(f"factor block inventory mismatch: {root}")
    merged["date"] = _normalise_dates(merged["date"])
    merged["code"] = merged["code"].astype(str).str.zfill(6)
    if merged.duplicated(["date", "code"]).any():
        raise ValueError(f"duplicate factor stock-days: {root}")
    return merged


def _read_label_day(path: Path, *, day: str, return_column: str) -> pd.DataFrame:
    frame = pd.read_parquet(path, columns=["date", "code", return_column])
    frame["date"] = _normalise_dates(frame["date"])
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    if frame["date"].nunique() != 1 or str(frame["date"].iloc[0]) != day:
        raise ValueError(f"label shard date mismatch: {path}")
    if frame.duplicated(["date", "code"]).any():
        raise ValueError(f"duplicate label stock-days: {path}")
    return frame


def _dated_parquets(root: Path) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for path in root.glob("date=*.parquet") if root.is_dir() else ():
        match = _DATE_RE.search(path.stem)
        if match:
            result[match.group(1)] = path
    return result


def _normalise_dates(values: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(values, errors="raise")
    return parsed.dt.strftime("%Y-%m-%d")


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        frame.to_parquet(temporary, index=False)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_write_csv(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        frame.to_csv(temporary, index=False)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--run-kind", choices=tuple(RUN_PERIODS), required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--result-json", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--interval-contract", type=Path)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    result = run_evaluation(
        panel_root=args.panel_root,
        output_root=args.output_root,
        run_kind=args.run_kind,
        start=args.start,
        end=args.end,
        result_json=args.result_json,
        registry_path=args.registry,
        interval_contract_path=args.interval_contract,
    )
    print(json.dumps({"status": "success", "result_json": str(result)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
