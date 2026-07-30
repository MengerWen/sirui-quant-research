#!/usr/bin/env python3
"""Bind the latest prefix accepted by the frozen formal panel preflight."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Sequence

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.anchors import l1_io  # noqa: E402
from algobench.config import load_config  # noqa: E402
from algobench.formal_reference import (  # noqa: E402
    load_formal_dates,
    load_formal_universe,
)
from intraday_interval_contract import dates_sha256  # noqa: E402


SCHEMA_VERSION = "intraday-interval-panel-readiness-v2"
QUOTE_AUDIT_SCHEMA_VERSION = "intraday-interval-quote-tick-audit-v1"
HIST_BASELINE_SCHEMA_VERSION = "hist_baseline_v1"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_object(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _canonical_code(values: pd.Series) -> pd.Series:
    return values.astype(str).str.split(".", n=1).str[0].str.zfill(6)


def _load_frozen_historical_baseline(
    manifest_path: Path,
) -> dict[str, object]:
    manifest = _load_object(manifest_path)
    tables = manifest.get("tables")
    activity = tables.get("activity") if isinstance(tables, Mapping) else None
    version_dates = (
        activity.get("version_dates")
        if isinstance(activity, Mapping)
        else None
    )
    if (
        manifest.get("schema_version") != HIST_BASELINE_SCHEMA_VERSION
        or manifest.get("status") != "complete"
        or manifest.get("strict_prior_day") is not True
        or manifest.get("lookup_mode") != "calibration_frozen_lookup_v1"
        or not isinstance(version_dates, list)
        or not version_dates
        or any(
            not isinstance(value, str)
            or len(value) != 10
            or datetime.strptime(value, "%Y-%m-%d").date().isoformat()
            != value
            for value in version_dates
        )
        or int(activity.get("baseline_rows", -1)) <= 0
    ):
        raise ValueError("frozen historical-baseline identity mismatch")
    baseline_name = str(activity.get("baseline_file", ""))
    baseline_path = (manifest_path.parent / baseline_name).resolve()
    if (
        not baseline_name
        or baseline_path.parent != manifest_path.parent
        or not baseline_path.is_file()
        or activity.get("baseline_sha256") != _sha256(baseline_path)
    ):
        raise ValueError("frozen historical-baseline activity file changed")
    cutoff = max(version_dates)
    return {
        "manifest": {
            "path": str(manifest_path),
            "sha256": _sha256(manifest_path),
        },
        "activity": {
            "path": str(baseline_path),
            "sha256": _sha256(baseline_path),
            "rows": int(activity.get("baseline_rows", -1)),
            "version_dates": sorted(set(version_dates)),
            "strict_prior_cutoff": cutoff,
        },
        "bundle_hash": str(manifest.get("bundle_hash", "")),
        "lookup_mode": "calibration_frozen_lookup_v1",
        "strict_prior_day": True,
    }


def _merge_failures(
    failures: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    merged: dict[str, dict[str, object]] = {}
    for declaration in failures:
        day = str(declaration.get("date", ""))
        if not day:
            raise ValueError("panel-readiness failure date is missing")
        incoming = dict(declaration)
        existing = merged.get(day)
        if existing is None:
            merged[day] = incoming
            continue
        additional = existing.setdefault("additional_failures", [])
        if not isinstance(additional, list):
            raise ValueError("panel-readiness additional failures are invalid")
        additional.append(
            {
                key: value
                for key, value in incoming.items()
                if key != "date"
            }
        )
    return [merged[day] for day in sorted(merged)]


def audit(
    *,
    config: str | Path,
    requested_start: str,
    requested_end: str,
    accepted_end: str,
    accepted_quote_audit: str | Path,
    frozen_historical_baseline_manifest: str | Path,
    query_runner=None,
) -> dict[str, object]:
    config_path = Path(config).expanduser().resolve()
    quote_path = Path(accepted_quote_audit).expanduser().resolve()
    baseline_manifest_path = (
        Path(frozen_historical_baseline_manifest).expanduser().resolve()
    )
    quote = _load_object(quote_path)
    frozen_baseline = _load_frozen_historical_baseline(
        baseline_manifest_path
    )
    cfg = load_config(config_path)
    dates = tuple(
        load_formal_dates(
            cfg,
            start_date=requested_start,
            end_date=requested_end,
        )
    )
    if not dates or accepted_end not in dates:
        raise ValueError("accepted panel cutoff is absent from the trading calendar")
    data_complete_prefix = tuple(day for day in dates if day <= accepted_end)
    rejected_tail = tuple(day for day in dates if day > accepted_end)
    if not rejected_tail:
        raise ValueError("panel readiness evidence requires a rejected trading tail")
    if (
        quote.get("schema_version") != QUOTE_AUDIT_SCHEMA_VERSION
        or quote.get("status")
        not in {"passed", "diagnostic_failures_observed"}
        or quote.get("start") != data_complete_prefix[0]
        or quote.get("end") != data_complete_prefix[-1]
        or int(quote.get("date_count", -1)) != len(data_complete_prefix)
        or quote.get("formal_gate_modified") is not False
        or quote.get("catalog_modified") is not False
    ):
        raise ValueError("accepted quote-tick audit identity mismatch")
    quote_failures = quote.get("failed_dates", {})
    if not isinstance(quote_failures, Mapping) or int(
        quote.get("failed_date_count", -1)
    ) != len(quote_failures):
        raise ValueError("quote-tick audit failure inventory mismatch")
    prefix_failures: list[dict[str, object]] = []
    for day, declaration in sorted(quote_failures.items()):
        if day not in data_complete_prefix or not isinstance(
            declaration, Mapping
        ):
            raise ValueError("quote-tick failure date is outside accepted prefix")
        unresolved = declaration.get("unresolved_identities")
        if (
            declaration.get("failures") != ["exemption_unresolved"]
            or int(declaration.get("exemption_unresolved_count", -1))
            != len(unresolved or [])
            or not isinstance(unresolved, list)
            or not unresolved
        ):
            raise ValueError("quote-tick failure is not an unresolved exemption")
        prefix_failures.append(
            {
                "date": day,
                "reason": "formal_panel_quote_tick_exemption_unresolved",
                "unresolved_identities": unresolved,
            }
        )
    baseline_cutoff = str(
        frozen_baseline["activity"]["strict_prior_cutoff"]
    )
    baseline_failures = [
        {
            "date": day,
            "reason": "frozen_historical_baseline_not_strictly_prior",
            "strict_prior_cutoff": baseline_cutoff,
            "constraint": "version_date < current_date",
        }
        for day in data_complete_prefix
        if day <= baseline_cutoff
    ]

    universe = load_formal_universe(cfg, rejected_tail)
    days = universe.copy()
    days["date"] = pd.to_datetime(
        days["date"], errors="raise"
    ).dt.date.astype(str)
    days["code"] = _canonical_code(days["code"])
    if days.duplicated(["date", "code"]).any():
        raise ValueError("duplicate panel-readiness universe identity")

    sql = l1_io.sql_daily_bar(
        start=rejected_tail[0], end=rejected_tail[-1]
    )
    bars = (query_runner or l1_io.run_l1_query)(sql).copy()
    required = {"order_book_id", "date"}
    if not required.issubset(bars.columns):
        raise ValueError("panel-readiness daily_bar schema mismatch")
    bars = bars.rename(columns={"order_book_id": "code"})
    bars["date"] = pd.to_datetime(
        bars["date"], errors="raise"
    ).dt.date.astype(str)
    bars["code"] = _canonical_code(bars["code"])
    if bars.duplicated(["date", "code"]).any():
        raise ValueError("duplicate panel-readiness daily_bar identity")

    requested_codes = set(days["code"])
    bars = bars.loc[
        bars["code"].isin(requested_codes)
        & bars["date"].between(rejected_tail[0], rejected_tail[-1])
    ].copy()
    tail_failures: list[dict[str, object]] = []
    for target in rejected_tail:
        target_universe = days.loc[days["date"].eq(target)].copy()
        expected_codes = set(target_universe["code"])
        observed_codes = set(
            bars.loc[bars["date"].eq(target), "code"].astype(str)
        )
        missing = sorted(expected_codes - observed_codes)
        extra = sorted(observed_codes - expected_codes)
        if "de_listed_date" not in target_universe.columns:
            target_universe["de_listed_date"] = pd.NaT
        target_universe["de_listed_date"] = pd.to_datetime(
            target_universe["de_listed_date"],
            errors="coerce",
        ).dt.date.astype("string")
        resolved_missing = sorted(
            str(row.code)
            for row in target_universe.itertuples(index=False)
            if str(row.code) in missing
            and str(row.de_listed_date) == target
        )
        unresolved_missing = sorted(set(missing) - set(resolved_missing))
        if not unresolved_missing and not extra:
            raise ValueError(
                f"accepted panel cutoff is not latest: {target} passes "
                "the target daily-bar universe check"
            )
        tail_failures.append(
            {
                "date": target,
                "reason": "formal_panel_target_daily_bar_universe_mismatch",
                "missing": missing,
                "resolved_missing": resolved_missing,
                "unresolved_missing": unresolved_missing,
                "extra": extra,
            }
        )
    failures = _merge_failures(
        [*prefix_failures, *baseline_failures, *tail_failures]
    )
    excluded_dates = {str(value["date"]) for value in failures}
    accepted = tuple(day for day in dates if day not in excluded_dates)
    if not accepted or accepted[0] <= baseline_cutoff:
        raise ValueError("no causally valid interval remains after baseline gate")

    return {
        "schema_version": SCHEMA_VERSION,
        "status": "accepted_dates_with_rejections",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "requested_start": requested_start,
        "requested_end": requested_end,
        "actual_start": accepted[0],
        "latest_panel_ready_date": accepted[-1],
        "accepted_trading_dates": list(accepted),
        "accepted_trading_dates_sha256": dates_sha256(accepted),
        "accepted_trading_date_count": len(accepted),
        "data_complete_prefix_date_count": len(data_complete_prefix),
        "data_complete_prefix_dates_sha256": dates_sha256(
            data_complete_prefix
        ),
        "excluded_trading_date_count": len(failures),
        "excluded_trading_dates": failures,
        "accepted_quote_tick_audit": {
            "path": str(quote_path),
            "sha256": _sha256(quote_path),
        },
        "frozen_historical_baseline": frozen_baseline,
        "config": {
            "path": str(config_path),
            "sha256": _sha256(config_path),
        },
        "daily_bar_query": {
            "source": "DorisL1.daily_bar",
            "sql_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
            "row_count": int(len(bars)),
            "start": rejected_tail[0],
            "end": rejected_tail[-1],
        },
        "formal_gate_modified": False,
        "business_semantics_changed": False,
    }


def _write(payload: Mapping[str, object], path: Path) -> None:
    target = path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--requested-start", default="2026-01-01")
    parser.add_argument("--requested-end", required=True)
    parser.add_argument("--accepted-end", required=True)
    parser.add_argument("--accepted-quote-audit", type=Path, required=True)
    parser.add_argument(
        "--frozen-historical-baseline-manifest",
        type=Path,
        required=True,
    )
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = audit(
        config=args.config,
        requested_start=args.requested_start,
        requested_end=args.requested_end,
        accepted_end=args.accepted_end,
        accepted_quote_audit=args.accepted_quote_audit,
        frozen_historical_baseline_manifest=(
            args.frozen_historical_baseline_manifest
        ),
    )
    _write(payload, args.json_output)
    print(
        json.dumps(
            {
                "path": str(args.json_output.expanduser().resolve()),
                "latest_panel_ready_date": payload[
                    "latest_panel_ready_date"
                ],
                "excluded_trading_date_count": payload[
                    "excluded_trading_date_count"
                ],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
