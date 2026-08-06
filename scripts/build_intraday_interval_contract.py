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
    CALIBRATION_EXCLUSION_END,
    CALIBRATION_EXCLUSION_START,
    EVALUATION_ID,
    FIXED_HISTORY_EVALUATION_MODE,
    FIXED_HISTORY_INTERPRETATION,
    FIXED_HISTORY_REQUESTED_START,
    FIXED_HISTORY_RESULT_NATURE,
    HISTORY_BACKFILL_REQUESTED_START,
    HISTORY_BACKFILL_SCHEMA_VERSION,
    HISTORY_BACKFILL_SOURCE_DATE_COUNT,
    HISTORY_BACKFILL_SOURCE_END,
    HISTORY_BACKFILL_SOURCE_START,
    LABEL_FAMILY_ID,
    REQUESTED_START,
    SCHEMA_VERSION,
    STUDY_HISTORY_SCHEMA_VERSION,
    STUDY_ID,
    WINDOW_ID,
    WINDOW_TOKEN,
    calendar_exclusions,
    dates_sha256,
    load_intraday_study_identity,
    load_interval_contract,
    sha256_file,
    validate_requested_interval,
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
    requested_start: str = REQUESTED_START,
    requested_end: str,
    evaluation_mode: str = "strict_prior_day",
    data_completeness_evidence: str | Path,
    panel_readiness_evidence: str | Path | None = None,
    history_backfill_evidence: str | Path | None = None,
) -> dict[str, object]:
    identity = load_intraday_study_identity(
        study_config=study_config,
        evaluation_config=evaluation_config,
    )
    study_history = identity.study_id != STUDY_ID
    if not study_history and business_revision != BUSINESS_REVISION:
        raise ValueError("interval business revision is not the frozen a429 revision")
    if study_history and (
        len(business_revision) != 40
        or any(value not in "0123456789abcdef" for value in business_revision)
    ):
        raise ValueError("versioned interval business revision must be a git SHA")
    validate_requested_interval(
        identity,
        requested_start=requested_start,
        requested_end=requested_end,
    )
    fixed_history = evaluation_mode == FIXED_HISTORY_EVALUATION_MODE
    history_backfill = history_backfill_evidence is not None
    if study_history and not fixed_history:
        raise ValueError("versioned historical study requires fixed-parameter mode")
    if study_history and history_backfill:
        raise ValueError("versioned historical study cannot reuse an open3m seed")
    if evaluation_mode not in {"strict_prior_day", FIXED_HISTORY_EVALUATION_MODE}:
        raise ValueError("unsupported interval evaluation mode")
    expected_fixed_start = (
        HISTORY_BACKFILL_REQUESTED_START
        if history_backfill
        else FIXED_HISTORY_REQUESTED_START
    )
    if fixed_history and not study_history and requested_start != expected_fixed_start:
        raise ValueError(
            f"fixed-parameter history must start at {expected_fixed_start}"
        )
    history_path: Path | None = None
    history: dict[str, object] | None = None
    if history_backfill:
        history_path = Path(history_backfill_evidence).expanduser().resolve()
        history = _load_object(history_path)
        source_suffix = history.get("source_suffix")
        outputs = history.get("outputs")
        if (
            history.get("schema_version")
            != "intraday-history-backfill-evidence-v1"
            or history.get("status") != "complete"
            or history.get("business_revision") != business_revision
            or history.get("requested_start") != requested_start
            or history.get("requested_end") != requested_end
            or not isinstance(source_suffix, Mapping)
            or source_suffix.get("range")
            != [HISTORY_BACKFILL_SOURCE_START, HISTORY_BACKFILL_SOURCE_END]
            or source_suffix.get("reused_date_count")
            != HISTORY_BACKFILL_SOURCE_DATE_COUNT
            or not isinstance(outputs, Mapping)
            or outputs.get("data_completeness", {}).get("path")
            != str(Path(data_completeness_evidence).expanduser().resolve())
            or outputs.get("panel_readiness", {}).get("path")
            != str(Path(panel_readiness_evidence).expanduser().resolve())
        ):
            raise ValueError("history backfill evidence identity mismatch")
    study = load_formal_study(study_config)
    if (
        study.study_id != identity.study_id
        or study.evaluation_ids != (identity.evaluation_id,)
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
    requested_dates = tuple(
        load_formal_dates(
            config,
            start_date=requested_start,
            end_date=requested_end,
        )
    )
    data_complete_dates = tuple(
        load_formal_dates(
            config,
            start_date=requested_start,
            end_date=latest,
        )
    )
    if not data_complete_dates or data_complete_dates[-1] != latest:
        raise ValueError("latest complete date is absent from accepted L1 calendar")
    data_complete_digest = dates_sha256(data_complete_dates)
    if (
        evidence.get("accepted_trading_dates_sha256")
        != data_complete_digest
        or evidence.get("accepted_trading_date_count")
        != len(data_complete_dates)
    ):
        raise ValueError("data-completeness calendar evidence mismatch")
    readiness_artifact: dict[str, str] | None = None
    stock_day_absence_artifact: dict[str, object] | None = None
    excluded_trading_dates: list[dict[str, object]] = []
    dates = data_complete_dates
    if panel_readiness_evidence is not None:
        readiness_path = (
            Path(panel_readiness_evidence).expanduser().resolve()
        )
        readiness = _load_object(readiness_path)
        readiness_dates = tuple(
            str(value)
            for value in readiness.get("accepted_trading_dates", [])
        )
        excluded_trading_dates = list(
            readiness.get("excluded_trading_dates", [])
        )
        excluded_dates = [
            str(value.get("date", ""))
            for value in excluded_trading_dates
            if isinstance(value, Mapping)
        ]
        expected_excluded = [
            day for day in requested_dates if day not in set(readiness_dates)
        ]
        if (
            readiness.get("schema_version")
            != "intraday-interval-panel-readiness-v3"
            or readiness.get("status")
            != "accepted_dates_with_rejections"
            or readiness.get("requested_start") != requested_start
            or readiness.get("requested_end") != requested_end
            or (
                fixed_history
                and readiness.get("evaluation_mode")
                != FIXED_HISTORY_EVALUATION_MODE
            )
            or not readiness_dates
            or readiness_dates != tuple(
                day for day in requested_dates if day in set(readiness_dates)
            )
            or readiness.get("actual_start") != readiness_dates[0]
            or readiness.get("latest_panel_ready_date")
            != readiness_dates[-1]
            or int(readiness.get("accepted_trading_date_count", -1))
            != len(readiness_dates)
            or readiness.get("accepted_trading_dates_sha256")
            != dates_sha256(readiness_dates)
            or readiness.get("data_complete_prefix_date_count")
            != len(data_complete_dates)
            or readiness.get("data_complete_prefix_dates_sha256")
            != data_complete_digest
            or excluded_dates != expected_excluded
            or readiness.get("formal_gate_modified") is not False
            or readiness.get("business_semantics_changed") is not False
            or (
                study_history
                and readiness.get("evaluation_identity")
                != {
                    "evaluation_id": identity.evaluation_id,
                    "window_id": identity.window_id,
                    "window_token": identity.window_token,
                    "label_family_id": identity.label_family_id,
                }
            )
        ):
            raise ValueError("panel-readiness evidence identity mismatch")
        dates = readiness_dates
        readiness_artifact = {
            "path": str(readiness_path),
            "sha256": sha256_file(readiness_path),
        }
        accepted_absences = readiness.get(
            "accepted_stock_day_absences"
        )
        if accepted_absences is not None:
            if not isinstance(accepted_absences, Mapping):
                raise ValueError(
                    "panel-readiness stock-day absences are invalid"
                )
            absence_path = Path(
                str(accepted_absences.get("path", ""))
            ).expanduser().resolve()
            if (
                not absence_path.is_file()
                or accepted_absences.get("sha256")
                != sha256_file(absence_path)
                or accepted_absences.get("schema_version")
                != "intraday-stock-day-absence-evidence-v1"
                or int(accepted_absences.get("identity_count", -1)) <= 0
                or len(
                    str(accepted_absences.get("identities_sha256", ""))
                )
                != 64
            ):
                raise ValueError(
                    "panel-readiness stock-day absence evidence mismatch"
                )
            stock_day_absence_artifact = {
                "path": str(absence_path),
                "sha256": sha256_file(absence_path),
                "identity_count": accepted_absences["identity_count"],
                "identities_sha256": accepted_absences[
                    "identities_sha256"
                ],
            }
    elif data_complete_dates != requested_dates:
        raise ValueError(
            "a truncated interval requires panel-readiness evidence"
        )
    digest = dates_sha256(dates)
    artifacts = {
        "base_study_config": Path(study_config).resolve(),
        "evaluation_config": Path(evaluation_config).resolve(),
        "registry": Path(registry).resolve(),
    }
    payload = {
        "schema_version": (
            STUDY_HISTORY_SCHEMA_VERSION
            if study_history
            else (
                HISTORY_BACKFILL_SCHEMA_VERSION
                if history_backfill
                else SCHEMA_VERSION
            )
        ),
        "status": "accepted",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "study_id": identity.study_id,
        "business_revision": business_revision,
        "evaluation_mode": evaluation_mode,
        "requested_start": requested_start,
        "requested_end": requested_end,
        "actual_start": dates[0],
        "actual_end": dates[-1],
        "trading_date_count": len(dates),
        "trading_dates": list(dates),
        "trading_dates_sha256": digest,
        "excluded_calendar_dates": calendar_exclusions(
            requested_start=requested_start,
            requested_end=requested_end,
            trading_dates=requested_dates,
        ),
        "excluded_trading_dates": excluded_trading_dates,
        "evaluation_ids": [identity.evaluation_id],
        "factor_window": {
            "window_id": identity.window_id,
            "window_token": identity.window_token,
        },
        "label_family_id": identity.label_family_id,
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
            "accepted_trading_date_count": len(data_complete_dates),
            "accepted_trading_dates_sha256": data_complete_digest,
        },
        "business_semantics_changed": False,
        "parameter_recalibration": False,
        "factor_selection": False,
        "precalibration_period_interpretation": (
            FIXED_HISTORY_INTERPRETATION
            if fixed_history
            else "retrospective_fixed_parameter_diagnostic_not_out_of_sample"
        ),
    }
    if fixed_history:
        if dates[-1] != requested_end:
            raise ValueError(
                "fixed-parameter history must reach latest complete date"
            )
        calibration_start = (
            min(identity.history_excluded_dates)
            if study_history
            else CALIBRATION_EXCLUSION_START
        )
        calibration_end = (
            max(identity.history_excluded_dates)
            if study_history
            else CALIBRATION_EXCLUSION_END
        )
        payload.update(
            {
                "requested_end_mode": (
                    "source_completed_interval_end"
                    if history_backfill
                    else "latest_complete"
                ),
                "calibration_exclusion": {
                    "start": calibration_start,
                    "end": calibration_end,
                },
                "frozen_baseline_replay_through_date": (
                    calibration_end
                ),
                "evaluation_nature": FIXED_HISTORY_RESULT_NATURE,
            }
        )
    if history_backfill:
        assert history is not None and history_path is not None
        source_suffix = history["source_suffix"]
        prefix = history["prefix"]
        source_dates = list(source_suffix["source_dates"])
        source_date_set = set(source_dates)
        prefix_dates = [day for day in dates if day not in source_date_set]
        if (
            tuple((*prefix_dates, *source_dates)) != dates
            or len(source_dates) != HISTORY_BACKFILL_SOURCE_DATE_COUNT
            or any(not day.startswith("2025-") for day in prefix_dates)
            or prefix.get("accepted_dates_sha256")
            != dates_sha256(prefix_dates)
        ):
            raise ValueError("history backfill accepted date partition mismatch")
        payload.update(
            {
                "source_seed_start": HISTORY_BACKFILL_SOURCE_START,
                "source_seed_end": HISTORY_BACKFILL_SOURCE_END,
                "source_seed_date_count": HISTORY_BACKFILL_SOURCE_DATE_COUNT,
                "source_seed_dates": source_dates,
                "source_seed_dates_sha256": dates_sha256(source_dates),
                "prefix_accepted_dates": prefix_dates,
                "prefix_accepted_date_count": len(prefix_dates),
                "prefix_accepted_dates_sha256": dates_sha256(prefix_dates),
                "source_contract_sha256": source_suffix[
                    "source_contract_sha256"
                ],
                "source_final_sha256": source_suffix["source_final_sha256"],
                "history_backfill_evidence": {
                    "path": str(history_path),
                    "sha256": sha256_file(history_path),
                },
            }
        )
    # A readiness artifact belongs in the immutable contract only when it
    # explains at least one excluded trading date.  The loader deliberately
    # rejects redundant readiness declarations for a fully accepted interval.
    if readiness_artifact is not None and excluded_trading_dates:
        payload["panel_readiness"] = readiness_artifact
    if stock_day_absence_artifact is not None:
        payload["stock_day_absence_evidence"] = (
            stock_day_absence_artifact
        )
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--requested-start", default=REQUESTED_START)
    parser.add_argument("--requested-end", required=True)
    parser.add_argument(
        "--evaluation-mode",
        choices=("strict_prior_day", FIXED_HISTORY_EVALUATION_MODE),
        default="strict_prior_day",
    )
    parser.add_argument("--data-completeness-evidence", type=Path, required=True)
    parser.add_argument("--panel-readiness-evidence", type=Path)
    parser.add_argument("--history-backfill-evidence", type=Path)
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
        requested_start=args.requested_start,
        requested_end=args.requested_end,
        evaluation_mode=args.evaluation_mode,
        data_completeness_evidence=args.data_completeness_evidence,
        panel_readiness_evidence=args.panel_readiness_evidence,
        history_backfill_evidence=args.history_backfill_evidence,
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
