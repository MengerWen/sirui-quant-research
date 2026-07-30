#!/usr/bin/env python3
"""Collect all formal quote-tick failures without weakening the formal gate."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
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
) -> dict[str, object]:
    cfg = load_config(config)
    dates = tuple(
        load_formal_dates(cfg, start_date=start, end_date=end)
    )
    universe = load_formal_universe(cfg, dates)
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
            dates,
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
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "passed" if not failed else "diagnostic_failures_observed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "config": str(Path(config).expanduser().resolve()),
        "start": dates[0],
        "end": dates[-1],
        "date_count": len(dates),
        "failed_date_count": len(failed),
        "failed_dates": failed,
        "formal_gate_modified": False,
        "catalog_modified": False,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = audit(config=args.config, start=args.start, end=args.end)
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
