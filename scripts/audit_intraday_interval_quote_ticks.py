#!/usr/bin/env python3
"""Collect all formal quote-tick failures without weakening the formal gate."""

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

from algobench.config import load_config  # noqa: E402
from algobench.formal_quote_tick_daily_validation import (  # noqa: E402
    RULE_3315_EXEMPTIONS,
    DailyQuoteTickValidation,
)
from algobench.formal_reference import (  # noqa: E402
    load_formal_dates,
    load_formal_universe,
)
import algobench.formal_quote_tick_evidence as quote_evidence  # noqa: E402


SCHEMA_VERSION = "intraday-interval-quote-tick-audit-v1"
PRIOR_READINESS_SCHEMA_VERSION = "intraday-interval-panel-readiness-v3"
DAILY_BAR_FAILURE_REASON = "formal_panel_target_daily_bar_universe_mismatch"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_prior_daily_bar_failures(
    path: Path,
    *,
    current_dates: Sequence[str],
) -> tuple[list[dict[str, object]], dict[str, object]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("prior panel-readiness evidence is not an object")
    exclusions = payload.get("excluded_trading_dates")
    if (
        payload.get("schema_version") != PRIOR_READINESS_SCHEMA_VERSION
        or payload.get("status") != "accepted_dates_with_rejections"
        or not isinstance(exclusions, list)
        or payload.get("formal_gate_modified") is not False
        or payload.get("business_semantics_changed") is not False
    ):
        raise ValueError("prior panel-readiness evidence identity mismatch")

    current = set(str(value) for value in current_dates)
    failures: dict[str, dict[str, object]] = {}
    for declaration in exclusions:
        if not isinstance(declaration, Mapping):
            raise ValueError("prior panel-readiness exclusion is invalid")
        day = str(declaration.get("date", ""))
        candidates = [dict(declaration)]
        additional = declaration.get("additional_failures", [])
        if not isinstance(additional, list) or any(
            not isinstance(value, Mapping) for value in additional
        ):
            raise ValueError(
                "prior panel-readiness additional failures are invalid"
            )
        candidates.extend(
            {"date": day, **dict(value)} for value in additional
        )
        for candidate in candidates:
            if (
                day in current
                and candidate.get("reason") == DAILY_BAR_FAILURE_REASON
            ):
                candidate.pop("additional_failures", None)
                existing = failures.get(day)
                if existing is not None and candidate != existing:
                    raise ValueError(
                        "conflicting prior daily-bar failure declarations"
                    )
                failures[day] = candidate

    skipped = [failures[day] for day in sorted(failures)]
    evidence = {
        "path": str(path),
        "sha256": _sha256(path),
        "skipped_daily_bar_failure_count": len(skipped),
    }
    return skipped, evidence


def unresolved_exemption_identities(
    bars: pd.DataFrame,
    *,
    target_date: str,
    exemption_reasons: Mapping[tuple[str, str], str],
) -> list[dict[str, str]]:
    target = pd.Timestamp(target_date).date().isoformat()
    rows = bars.copy()
    rows["date"] = pd.to_datetime(
        rows["date"], errors="raise"
    ).dt.date.astype(str)
    rows["code"] = (
        rows["code"].astype(str).str.split(".", n=1).str[0].str.zfill(6)
    )
    rows = rows.loc[rows["date"].eq(target)]
    unresolved: list[dict[str, str]] = []
    for row in rows.itertuples(index=False):
        code = str(row.code)
        zero_columns = [
            column
            for column in ("limit_up", "limit_down")
            if pd.notna(getattr(row, column))
            and float(getattr(row, column)) == 0.0
        ]
        if not zero_columns:
            continue
        reason = str(exemption_reasons.get((target, code), "")).strip()
        if reason not in RULE_3315_EXEMPTIONS:
            unresolved.append(
                {
                    "date": target,
                    "code": code,
                    "zero_columns": ",".join(zero_columns),
                }
            )
    return sorted(
        unresolved,
        key=lambda value: (value["date"], value["code"]),
    )


def audit(
    *,
    config: str | Path,
    start: str,
    end: str,
    prior_readiness_evidence: str | Path | None = None,
) -> dict[str, object]:
    cfg = load_config(config)
    dates = tuple(
        load_formal_dates(cfg, start_date=start, end_date=end)
    )
    skipped_data_failure_dates: list[dict[str, object]] = []
    prior_readiness: dict[str, object] | None = None
    if prior_readiness_evidence is not None:
        prior_path = Path(prior_readiness_evidence).expanduser().resolve()
        (
            skipped_data_failure_dates,
            prior_readiness,
        ) = _load_prior_daily_bar_failures(
            prior_path,
            current_dates=dates,
        )
    skipped_days = {
        str(value["date"]) for value in skipped_data_failure_dates
    }
    audited_dates = tuple(day for day in dates if day not in skipped_days)
    if not audited_dates:
        raise ValueError("no trading dates remain for quote-tick audit")
    universe = load_formal_universe(cfg, audited_dates)
    captured: dict[str, list[dict[str, str]]] = {}
    original_validate = quote_evidence.validate_daily_quote_ticks
    original_require = DailyQuoteTickValidation.require_passed

    def capture_validate(
        bars,
        metadata,
        *,
        target_date,
        rqdata_tick_sizes,
        exemption_reasons=None,
        **kwargs,
    ):
        result = original_validate(
            bars,
            metadata,
            target_date=target_date,
            rqdata_tick_sizes=rqdata_tick_sizes,
            exemption_reasons=exemption_reasons,
            **kwargs,
        )
        captured[str(target_date)] = unresolved_exemption_identities(
            bars,
            target_date=str(target_date),
            exemption_reasons=dict(exemption_reasons or {}),
        )
        return result

    try:
        quote_evidence.validate_daily_quote_ticks = capture_validate
        DailyQuoteTickValidation.require_passed = lambda self: self
        payloads = quote_evidence.build_formal_quote_tick_daily_validations(
            universe,
            audited_dates,
        )
    finally:
        quote_evidence.validate_daily_quote_ticks = original_validate
        DailyQuoteTickValidation.require_passed = original_require

    failed = {
        day: {
            "failures": list(payload.get("failures", ())),
            "exemption_unresolved_count": payload.get(
                "exemption_unresolved_count"
            ),
            "unresolved_identities": captured.get(day, []),
        }
        for day, payload in payloads.items()
        if payload.get("status") != "passed"
    }
    result: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "status": "passed" if not failed else "diagnostic_failures_observed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "config": str(Path(config).expanduser().resolve()),
        "start": dates[0],
        "end": dates[-1],
        "date_count": len(dates),
        "audited_trading_dates": list(audited_dates),
        "audited_trading_date_count": len(audited_dates),
        "skipped_data_failure_dates": skipped_data_failure_dates,
        "failed_date_count": len(failed),
        "failed_dates": failed,
        "formal_gate_modified": False,
        "catalog_modified": False,
    }
    if prior_readiness is not None:
        result["prior_readiness_evidence"] = prior_readiness
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--prior-readiness-evidence", type=Path)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = audit(
        config=args.config,
        start=args.start,
        end=args.end,
        prior_readiness_evidence=args.prior_readiness_evidence,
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
            {
                "path": str(target),
                "status": payload["status"],
                "failed_date_count": payload["failed_date_count"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
