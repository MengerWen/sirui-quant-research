#!/usr/bin/env python3
"""Prepare the audited fixed-parameter history contract for the Open5m bank."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Mapping


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
SRC = REPO_ROOT / "因子" / "algobench" / "src"
for value in (SCRIPTS, SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from algobench.config import load_config  # noqa: E402
from algobench.formal_reference import load_formal_dates  # noqa: E402
from build_intraday_interval_contract import build_contract  # noqa: E402
from intraday_interval_contract import (  # noqa: E402
    FIXED_HISTORY_EVALUATION_MODE,
    dates_sha256,
    load_intraday_study_identity,
    load_interval_contract,
)


READINESS_SCHEMA_VERSION = "intraday-interval-panel-readiness-v3"
COMPLETENESS_SCHEMA_VERSION = "intraday-interval-data-completeness-v1"
QUOTE_AUDIT_SCHEMA_VERSION = "intraday-interval-quote-tick-audit-v1"
CALIBRATION_EXCLUSION_REASON = (
    "calibration_period_excluded_from_fixed_parameter_historical_evaluation"
)


def _read_object(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _atomic_write(payload: Mapping[str, object], path: Path) -> Path:
    target = path.expanduser().resolve()
    if target.exists():
        raise FileExistsError(f"refusing to overwrite history evidence: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def prepare_history_contract(
    *,
    config: str | Path,
    study_config: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
    business_revision: str,
    requested_start: str,
    requested_end: str,
    data_completeness: str | Path,
    quote_tick_audit: str | Path | None = None,
    readiness_output: str | Path,
    contract_output: str | Path,
) -> tuple[Path, Path]:
    """Validate preflight evidence, exclude calibration, and freeze the dates."""

    identity = load_intraday_study_identity(
        study_config=study_config,
        evaluation_config=evaluation_config,
    )
    if (requested_start, requested_end) != (
        identity.history_start,
        identity.history_end,
    ):
        raise ValueError("requested interval differs from the frozen study history")

    cfg = load_config(config)
    requested_dates = tuple(
        load_formal_dates(
            cfg,
            start_date=requested_start,
            end_date=requested_end,
        )
    )
    if not requested_dates:
        raise ValueError("frozen history contains no trading dates")

    completeness_path = Path(data_completeness).expanduser().resolve()
    completeness = _read_object(completeness_path)
    requested_digest = dates_sha256(requested_dates)
    if (
        completeness.get("schema_version") != COMPLETENESS_SCHEMA_VERSION
        or completeness.get("status") != "complete"
        or completeness.get("requested_start") != requested_start
        or completeness.get("requested_end") != requested_end
        or completeness.get("latest_complete_date") != requested_end
        or completeness.get("accepted_trading_date_count") != len(requested_dates)
        or completeness.get("accepted_trading_dates_sha256") != requested_digest
        or completeness.get("excluded_trading_dates") != []
    ):
        raise ValueError("full-history data-completeness evidence mismatch")

    quote_path: Path | None = None
    if quote_tick_audit is not None:
        quote_path = Path(quote_tick_audit).expanduser().resolve()
        quote = _read_object(quote_path)
        if (
            quote.get("schema_version") != QUOTE_AUDIT_SCHEMA_VERSION
            or quote.get("status") != "passed"
            or quote.get("start") != requested_start
            or quote.get("end") != requested_end
            or quote.get("date_count") != len(requested_dates)
            or quote.get("audited_trading_dates") != list(requested_dates)
            or quote.get("audited_trading_date_count") != len(requested_dates)
            or quote.get("skipped_data_failure_dates") != []
            or quote.get("failed_date_count") != 0
            or quote.get("failed_dates") != {}
            or quote.get("formal_gate_modified") is not False
            or quote.get("catalog_modified") is not False
        ):
            raise ValueError(
                "full-history quote-tick audit did not pass every trading date"
            )

    excluded = tuple(identity.history_excluded_dates)
    if not excluded or any(day not in requested_dates for day in excluded):
        raise ValueError("frozen calibration exclusions are absent from history")
    excluded_set = set(excluded)
    accepted_dates = tuple(day for day in requested_dates if day not in excluded_set)
    exclusions = [
        {"date": day, "reason": CALIBRATION_EXCLUSION_REASON}
        for day in excluded
    ]
    readiness = {
        "schema_version": READINESS_SCHEMA_VERSION,
        "status": "accepted_dates_with_rejections",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "evaluation_mode": FIXED_HISTORY_EVALUATION_MODE,
        "requested_start": requested_start,
        "requested_end": requested_end,
        "actual_start": accepted_dates[0],
        "latest_panel_ready_date": accepted_dates[-1],
        "accepted_trading_dates": list(accepted_dates),
        "accepted_trading_dates_sha256": dates_sha256(accepted_dates),
        "accepted_trading_date_count": len(accepted_dates),
        "data_complete_prefix_date_count": len(requested_dates),
        "data_complete_prefix_dates_sha256": requested_digest,
        "excluded_trading_date_count": len(exclusions),
        "excluded_trading_dates": exclusions,
        "quote_tick_validation": (
            {"mode": "interval_preflight", "path": str(quote_path)}
            if quote_path is not None
            else {
                "mode": "formal_panel_per_day_fail_closed",
                "reason": "avoid_redundant_quadratic_interval_preflight",
            }
        ),
        "data_completeness": {"path": str(completeness_path)},
        "calibration_exclusion": {
            "start": min(excluded),
            "end": max(excluded),
            "reason": CALIBRATION_EXCLUSION_REASON,
        },
        "evaluation_identity": {
            "evaluation_id": identity.evaluation_id,
            "window_id": identity.window_id,
            "window_token": identity.window_token,
            "label_family_id": identity.label_family_id,
        },
        "formal_gate_modified": False,
        "business_semantics_changed": False,
        "parameter_recalibration": False,
        "factor_selection": False,
    }
    readiness_path = _atomic_write(readiness, Path(readiness_output))

    contract = build_contract(
        config_path=config,
        study_config=study_config,
        evaluation_config=evaluation_config,
        registry=registry,
        business_revision=business_revision,
        requested_start=requested_start,
        requested_end=requested_end,
        evaluation_mode=FIXED_HISTORY_EVALUATION_MODE,
        data_completeness_evidence=completeness_path,
        panel_readiness_evidence=readiness_path,
    )
    contract_path = _atomic_write(contract, Path(contract_output))
    loaded = load_interval_contract(
        contract_path,
        study_config=study_config,
        evaluation_config=evaluation_config,
        registry=registry,
    )
    if (
        loaded["actual_start"] != accepted_dates[0]
        or loaded["actual_end"] != accepted_dates[-1]
        or tuple(loaded["trading_dates"]) != accepted_dates
    ):
        raise ValueError("published history contract failed round-trip validation")
    return readiness_path, contract_path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--requested-start", required=True)
    parser.add_argument("--requested-end", required=True)
    parser.add_argument("--data-completeness", type=Path, required=True)
    parser.add_argument("--quote-tick-audit", type=Path)
    parser.add_argument("--readiness-output", type=Path, required=True)
    parser.add_argument("--contract-output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    readiness, contract = prepare_history_contract(
        config=args.config,
        study_config=args.study_config,
        evaluation_config=args.evaluation_config,
        registry=args.registry,
        business_revision=args.business_revision,
        requested_start=args.requested_start,
        requested_end=args.requested_end,
        data_completeness=args.data_completeness,
        quote_tick_audit=args.quote_tick_audit,
        readiness_output=args.readiness_output,
        contract_output=args.contract_output,
    )
    print(
        json.dumps(
            {"status": "accepted", "readiness": str(readiness), "contract": str(contract)},
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
