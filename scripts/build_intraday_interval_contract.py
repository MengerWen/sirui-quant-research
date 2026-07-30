#!/usr/bin/env python3
"""Build the immutable date-only extension contract for the intraday study."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.config import load_config  # noqa: E402
from algobench.formal_reference import load_formal_dates  # noqa: E402
from algobench.formal_study import load_formal_study  # noqa: E402

from intraday_interval_contract import (  # noqa: E402
    BUSINESS_REVISION,
    EVALUATION_ID,
    LABEL_FAMILY_ID,
    REQUESTED_START,
    SCHEMA_VERSION,
    STUDY_ID,
    WINDOW_ID,
    WINDOW_TOKEN,
    calendar_exclusions,
    dates_sha256,
    load_interval_contract,
    sha256_file,
)


def _load_object(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _atomic_write(payload: Mapping[str, object], path: Path) -> Path:
    target = path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return target


def build_contract(
    *,
    config_path: str | Path,
    study_config: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
    business_revision: str,
    requested_end: str,
    data_completeness_evidence: str | Path,
) -> dict[str, object]:
    if business_revision != BUSINESS_REVISION:
        raise ValueError("interval business revision is not the frozen a429 revision")
    study = load_formal_study(study_config)
    if (
        study.study_id != STUDY_ID
        or study.evaluation_ids != (EVALUATION_ID,)
        or study.evaluation_config != Path(evaluation_config).resolve()
        or study.registry != Path(registry).resolve()
    ):
        raise ValueError("base formal study identity mismatch")
    evidence_path = Path(data_completeness_evidence).expanduser().resolve()
    evidence = _load_object(evidence_path)
    latest = str(evidence.get("latest_complete_date", ""))
    if (
        evidence.get("schema_version")
        != "intraday-interval-data-completeness-v1"
        or evidence.get("status") != "complete"
        or latest > requested_end
    ):
        raise ValueError("data-completeness evidence is not accepted")
    config = load_config(config_path)
    dates = tuple(
        load_formal_dates(
            config,
            start_date=REQUESTED_START,
            end_date=latest,
        )
    )
    if not dates or dates[-1] != latest:
        raise ValueError("latest complete date is absent from accepted L1 calendar")
    digest = dates_sha256(dates)
    if (
        evidence.get("accepted_trading_dates_sha256") != digest
        or evidence.get("accepted_trading_date_count") != len(dates)
    ):
        raise ValueError("data-completeness calendar evidence mismatch")
    artifacts = {
        "base_study_config": Path(study_config).resolve(),
        "evaluation_config": Path(evaluation_config).resolve(),
        "registry": Path(registry).resolve(),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "accepted",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "study_id": STUDY_ID,
        "business_revision": business_revision,
        "requested_start": REQUESTED_START,
        "requested_end": requested_end,
        "actual_start": dates[0],
        "actual_end": dates[-1],
        "trading_date_count": len(dates),
        "trading_dates": list(dates),
        "trading_dates_sha256": digest,
        "excluded_calendar_dates": calendar_exclusions(
            requested_start=REQUESTED_START,
            requested_end=requested_end,
            trading_dates=dates,
        ),
        "evaluation_ids": [EVALUATION_ID],
        "factor_window": {
            "window_id": WINDOW_ID,
            "window_token": WINDOW_TOKEN,
        },
        "label_family_id": LABEL_FAMILY_ID,
        "base_study_config": {
            "path": str(artifacts["base_study_config"]),
            "sha256": sha256_file(artifacts["base_study_config"]),
        },
        "evaluation_config": {
            "path": str(artifacts["evaluation_config"]),
            "sha256": sha256_file(artifacts["evaluation_config"]),
        },
        "registry": {
            "path": str(artifacts["registry"]),
            "sha256": sha256_file(artifacts["registry"]),
        },
        "data_completeness": {
            "path": str(evidence_path),
            "sha256": sha256_file(evidence_path),
        },
        "business_semantics_changed": False,
        "parameter_recalibration": False,
        "factor_selection": False,
        "precalibration_period_interpretation": (
            "retrospective_fixed_parameter_diagnostic_not_out_of_sample"
        ),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--requested-end", required=True)
    parser.add_argument("--data-completeness-evidence", type=Path, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_contract(
        config_path=args.config,
        study_config=args.study_config,
        evaluation_config=args.evaluation_config,
        registry=args.registry,
        business_revision=args.business_revision,
        requested_end=args.requested_end,
        data_completeness_evidence=args.data_completeness_evidence,
    )
    path = _atomic_write(payload, args.json_output)
    load_interval_contract(
        path,
        study_config=args.study_config,
        evaluation_config=args.evaluation_config,
        registry=args.registry,
        business_revision=args.business_revision,
    )
    print(
        json.dumps(
            {"path": str(path), "sha256": sha256_file(path)},
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
