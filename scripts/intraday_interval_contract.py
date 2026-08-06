"""Fail-closed contract for an authorised formal intraday date extension.

The frozen study YAML remains the source of every business-semantic setting.
This contract can extend only the evaluation calendar.  It deliberately does
not expose factor, label, panel, binding, registry, or parameter overrides.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
from typing import Mapping, Sequence


SCHEMA_VERSION = "formal-intraday-interval-extension-v1"
HISTORY_BACKFILL_SCHEMA_VERSION = "formal-intraday-interval-extension-v2"
STUDY_HISTORY_SCHEMA_VERSION = "formal-intraday-interval-extension-v3"
BUSINESS_REVISION = "a429f9f99b2e5a1475ea39d9529f64003461b423"
STUDY_ID = "formal_logic_intraday_feasibility_2026q2_v4"
EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
WINDOW_ID = "open3m_v1"
WINDOW_TOKEN = "win_0930_0933"
LABEL_FAMILY_ID = "intraday_vwap_0944_0945_from_0933_v1"
REQUESTED_START = "2026-01-01"
FIXED_HISTORY_EVALUATION_MODE = "fixed_parameter_historical"
FIXED_HISTORY_REQUESTED_START = "2026-01-05"
HISTORY_BACKFILL_REQUESTED_START = "2025-01-02"
HISTORY_BACKFILL_SOURCE_START = "2026-01-05"
HISTORY_BACKFILL_SOURCE_END = "2026-07-31"
HISTORY_BACKFILL_SOURCE_DATE_COUNT = 131
CALIBRATION_EXCLUSION_START = "2026-03-23"
CALIBRATION_EXCLUSION_END = "2026-03-27"
FIXED_HISTORY_INTERPRETATION = (
    "retrospective_fixed_parameter_backcast_not_out_of_sample"
)
FIXED_HISTORY_RESULT_NATURE = (
    "fixed_parameter_historical_evaluation_not_pure_oos"
)


@dataclass(frozen=True)
class IntradayStudyIdentity:
    study_id: str
    evaluation_id: str
    window_id: str
    window_token: str
    label_family_id: str
    history_start: str
    history_end: str
    history_excluded_dates: tuple[str, ...]
    study_config: Path
    evaluation_config: Path
    registry: Path


def load_intraday_study_identity(
    *,
    study_config: str | Path,
    evaluation_config: str | Path | None = None,
) -> IntradayStudyIdentity:
    """Derive the complete interval identity from versioned study artifacts."""

    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_study import load_formal_study

    study = load_formal_study(study_config)
    evaluation_path = (
        study.evaluation_config
        if evaluation_config is None
        else Path(evaluation_config).expanduser().resolve()
    )
    if evaluation_path != study.evaluation_config:
        raise ValueError("study/evaluation config path binding mismatch")
    specs = load_formal_evaluation_specs(evaluation_path)
    if len(study.evaluation_ids) != 1 or len(specs.evaluations) != 1:
        raise ValueError("interval identity requires exactly one intraday evaluation")
    evaluation_id = study.evaluation_ids[0]
    binding = specs.evaluation(evaluation_id)
    window = specs.factor_windows[binding.factor_window_id]
    label = specs.label_families[binding.label_family_id]
    if set(specs.factor_windows) != {window.window_id}:
        raise ValueError("interval identity requires exactly one factor window")
    if set(specs.label_families) != {label.family_id}:
        raise ValueError("interval identity requires exactly one label family")
    return IntradayStudyIdentity(
        study_id=study.study_id,
        evaluation_id=evaluation_id,
        window_id=window.window_id,
        window_token=window.output_token,
        label_family_id=label.family_id,
        history_start=study.history_start,
        history_end=study.history_end,
        history_excluded_dates=study.history_excluded_dates,
        study_config=study.source_path,
        evaluation_config=evaluation_path,
        registry=study.registry,
    )


def validate_requested_interval(
    identity: IntradayStudyIdentity,
    *,
    requested_start: str,
    requested_end: str,
) -> None:
    start = _canonical_date(requested_start, field="requested_start")
    end = _canonical_date(requested_end, field="requested_end")
    if start > end:
        raise ValueError("requested interval start is after end")
    if identity.study_id == "formal_logic_intraday_open5m_2025_2026h1_v1" and not (
        identity.history_start <= start <= end <= identity.history_end
    ):
        raise ValueError(
            "open5m requested interval must stay within "
            f"{identity.history_start} through {identity.history_end}"
        )


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dates_sha256(dates: Sequence[str]) -> str:
    return hashlib.sha256(
        ("\n".join(str(value) for value in dates) + "\n").encode("utf-8")
    ).hexdigest()


def _load_object(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _canonical_dates(values: object) -> tuple[str, ...]:
    if not isinstance(values, list) or not values:
        raise ValueError("interval contract requires a non-empty trading_dates list")
    dates = tuple(str(value) for value in values)
    parsed = tuple(date.fromisoformat(value) for value in dates)
    if any(parsed_day.isoformat() != value for parsed_day, value in zip(parsed, dates)):
        raise ValueError("interval trading dates must use canonical ISO dates")
    if dates != tuple(sorted(set(dates))):
        raise ValueError("interval trading dates must be unique and sorted")
    if any(left >= right for left, right in zip(parsed, parsed[1:])):
        raise ValueError("interval trading dates are not strictly increasing")
    return dates


def _canonical_date(value: object, *, field: str) -> str:
    text = str(value)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"interval {field} must be a canonical ISO date") from exc
    if parsed.isoformat() != text:
        raise ValueError(f"interval {field} must be a canonical ISO date")
    return text


def _date_range(start: str, end: str) -> tuple[str, ...]:
    first = date.fromisoformat(start)
    last = date.fromisoformat(end)
    return tuple(
        (first + timedelta(days=offset)).isoformat()
        for offset in range((last - first).days + 1)
    )


def _artifact(
    payload: Mapping[str, object],
    key: str,
    expected_path: Path,
) -> dict[str, str]:
    value = payload.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"interval contract is missing {key}")
    path = Path(str(value.get("path", ""))).expanduser().resolve()
    if path != expected_path.expanduser().resolve() or not path.is_file():
        raise ValueError(f"interval contract {key} path mismatch")
    observed = sha256_file(path)
    if value.get("sha256") != observed:
        raise ValueError(f"interval contract {key} SHA-256 mismatch")
    return {"path": str(path), "sha256": observed}


def validate_history_backfill_identity(payload: Mapping[str, object]) -> None:
    """Validate the immutable high-level v2 prefix/suffix date identity."""

    dates = _canonical_dates(payload.get("trading_dates"))
    if (
        payload.get("schema_version") != HISTORY_BACKFILL_SCHEMA_VERSION
        or payload.get("status") != "accepted"
        or payload.get("evaluation_mode") != FIXED_HISTORY_EVALUATION_MODE
        or payload.get("requested_start") != HISTORY_BACKFILL_REQUESTED_START
        or payload.get("actual_start") != HISTORY_BACKFILL_REQUESTED_START
        or payload.get("source_seed_start") != HISTORY_BACKFILL_SOURCE_START
        or payload.get("source_seed_end") != HISTORY_BACKFILL_SOURCE_END
        or payload.get("source_seed_date_count")
        != HISTORY_BACKFILL_SOURCE_DATE_COUNT
        or payload.get("requested_end_mode")
        != "source_completed_interval_end"
        or payload.get("requested_end") != HISTORY_BACKFILL_SOURCE_END
        or payload.get("actual_end") != HISTORY_BACKFILL_SOURCE_END
        or dates[0] != HISTORY_BACKFILL_REQUESTED_START
        or dates[-1] != HISTORY_BACKFILL_SOURCE_END
    ):
        raise ValueError(
            "history backfill end must equal the source completed end"
        )


def load_interval_contract(
    path: str | Path,
    *,
    study_config: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
    business_revision: str = BUSINESS_REVISION,
) -> dict[str, object]:
    """Load and independently revalidate an interval extension contract."""

    source = Path(path).expanduser().resolve()
    payload = _load_object(source)
    identity = load_intraday_study_identity(
        study_config=study_config,
        evaluation_config=evaluation_config,
    )
    if Path(registry).expanduser().resolve() != identity.registry:
        raise ValueError("study/registry path binding mismatch")
    dates = _canonical_dates(payload.get("trading_dates"))
    history_backfill = (
        payload.get("schema_version") == HISTORY_BACKFILL_SCHEMA_VERSION
    )
    study_history = payload.get("schema_version") == STUDY_HISTORY_SCHEMA_VERSION
    if study_history and business_revision == BUSINESS_REVISION:
        # Legacy callers do not carry a revision argument.  A versioned-study
        # contract is self-authenticating through its exact config/registry
        # hashes, so resolve its revision from the contract while preserving
        # rejection of any explicitly supplied non-default mismatch.
        declared_revision = str(payload.get("business_revision", ""))
        if len(declared_revision) != 40 or any(
            value not in "0123456789abcdef" for value in declared_revision
        ):
            raise ValueError("versioned interval business revision is invalid")
        business_revision = declared_revision
    evaluation_mode = str(payload.get("evaluation_mode", "strict_prior_day"))
    requested_start = _canonical_date(
        payload.get("requested_start", ""),
        field="requested_start",
    )
    requested_end = _canonical_date(
        payload.get("requested_end", ""),
        field="requested_end",
    )
    actual_start = _canonical_date(
        payload.get("actual_start", ""),
        field="actual_start",
    )
    actual_end = _canonical_date(
        payload.get("actual_end", ""),
        field="actual_end",
    )
    fixed_history = evaluation_mode == FIXED_HISTORY_EVALUATION_MODE
    expected_requested_start = (
        requested_start
        if study_history
        else (
            HISTORY_BACKFILL_REQUESTED_START
            if history_backfill
            else (FIXED_HISTORY_REQUESTED_START if fixed_history else REQUESTED_START)
        )
    )
    if study_history:
        validate_requested_interval(
            identity,
            requested_start=requested_start,
            requested_end=requested_end,
        )
    expected_interpretation = (
        FIXED_HISTORY_INTERPRETATION
        if fixed_history
        else "retrospective_fixed_parameter_diagnostic_not_out_of_sample"
    )
    if (
        payload.get("schema_version")
        not in {
            SCHEMA_VERSION,
            HISTORY_BACKFILL_SCHEMA_VERSION,
            STUDY_HISTORY_SCHEMA_VERSION,
        }
        or payload.get("status") != "accepted"
        or payload.get("study_id") != identity.study_id
        or payload.get("business_revision") != business_revision
        or requested_start != expected_requested_start
        or payload.get("evaluation_ids") != [identity.evaluation_id]
        or payload.get("factor_window") != {
            "window_id": identity.window_id,
            "window_token": identity.window_token,
        }
        or payload.get("label_family_id") != identity.label_family_id
        or payload.get("business_semantics_changed") is not False
        or payload.get("parameter_recalibration") is not False
        or payload.get("factor_selection") is not False
        or payload.get("precalibration_period_interpretation")
        != expected_interpretation
        or actual_start != dates[0]
        or actual_end != dates[-1]
        or int(payload.get("trading_date_count", -1)) != len(dates)
        or payload.get("trading_dates_sha256") != dates_sha256(dates)
        or not (
            requested_start <= actual_start <= actual_end <= requested_end
        )
    ):
        raise ValueError("interval extension identity or date contract mismatch")
    if history_backfill:
        validate_history_backfill_identity(payload)
        source_dates = _canonical_dates(
            payload.get("source_seed_dates"),
        )
        prefix_dates = _canonical_dates(payload.get("prefix_accepted_dates"))
        history_declaration = payload.get("history_backfill_evidence")
        if not isinstance(history_declaration, Mapping):
            raise ValueError("history backfill evidence is missing")
        history_path = Path(
            str(history_declaration.get("path", ""))
        ).expanduser().resolve()
        if (
            not history_path.is_file()
            or history_declaration.get("sha256") != sha256_file(history_path)
            or len(source_dates) != HISTORY_BACKFILL_SOURCE_DATE_COUNT
            or source_dates[0] != HISTORY_BACKFILL_SOURCE_START
            or source_dates[-1] != HISTORY_BACKFILL_SOURCE_END
            or tuple((*prefix_dates, *source_dates)) != dates
            or set(prefix_dates).intersection(source_dates)
            or any(not value.startswith("2025-") for value in prefix_dates)
        ):
            raise ValueError("history backfill prefix/suffix evidence mismatch")
        history_payload = _load_object(history_path)
        source_suffix = history_payload.get("source_suffix")
        unified = history_payload.get("unified")
        if (
            history_payload.get("schema_version")
            != "intraday-history-backfill-evidence-v1"
            or history_payload.get("status") != "complete"
            or history_payload.get("business_revision") != business_revision
            or not isinstance(source_suffix, Mapping)
            or source_suffix.get("source_dates") != list(source_dates)
            or source_suffix.get("source_dates_sha256")
            != dates_sha256(source_dates)
            or source_suffix.get("source_contract_sha256")
            != payload.get("source_contract_sha256")
            or source_suffix.get("source_final_sha256")
            != payload.get("source_final_sha256")
            or not isinstance(unified, Mapping)
            or unified.get("accepted_dates") != list(dates)
            or unified.get("accepted_dates_sha256") != dates_sha256(dates)
        ):
            raise ValueError("history backfill evidence identity mismatch")
    if fixed_history:
        calibration_exclusion = payload.get("calibration_exclusion")
        calibration_dates = set(
            identity.history_excluded_dates
            if study_history
            else _date_range(
                CALIBRATION_EXCLUSION_START,
                CALIBRATION_EXCLUSION_END,
            )
        )
        expected_calibration_start = (
            min(calibration_dates)
            if calibration_dates
            else CALIBRATION_EXCLUSION_START
        )
        expected_calibration_end = (
            max(calibration_dates)
            if calibration_dates
            else CALIBRATION_EXCLUSION_END
        )
        if (
            calibration_exclusion
            != {
                "start": expected_calibration_start,
                "end": expected_calibration_end,
            }
            or payload.get("frozen_baseline_replay_through_date")
            != expected_calibration_end
            or payload.get("evaluation_nature")
            != FIXED_HISTORY_RESULT_NATURE
            or calibration_dates.intersection(dates)
            or actual_end != requested_end
        ):
            raise ValueError("fixed-history calibration exclusion mismatch")
    artifacts = {
        "base_study_config": _artifact(
            payload, "base_study_config", Path(study_config)
        ),
        "evaluation_config": _artifact(
            payload, "evaluation_config", Path(evaluation_config)
        ),
        "registry": _artifact(payload, "registry", Path(registry)),
    }
    completeness = payload.get("data_completeness")
    if not isinstance(completeness, Mapping):
        raise ValueError("interval data-completeness evidence is missing")
    evidence_path = Path(
        str(completeness.get("path", ""))
    ).expanduser().resolve()
    if not evidence_path.is_file() or completeness.get(
        "sha256"
    ) != sha256_file(evidence_path):
        raise ValueError("interval data-completeness evidence changed")
    evidence = _load_object(evidence_path)
    expected_complete_sha = completeness.get(
        "accepted_trading_dates_sha256", dates_sha256(dates)
    )
    expected_complete_count = int(
        completeness.get("accepted_trading_date_count", len(dates))
    )
    if (
        evidence.get("schema_version")
        != "intraday-interval-data-completeness-v1"
        or evidence.get("status") != "complete"
        or evidence.get("latest_complete_date")
        != (requested_end if fixed_history else actual_end)
        or evidence.get("accepted_trading_dates_sha256")
        != expected_complete_sha
        or int(evidence.get("accepted_trading_date_count", -1))
        != expected_complete_count
    ):
        raise ValueError("interval data-completeness identity mismatch")
    excluded_trading_dates = payload.get("excluded_trading_dates", [])
    if not isinstance(excluded_trading_dates, list):
        raise ValueError("interval excluded trading dates are invalid")
    readiness_declaration = payload.get("panel_readiness")
    readiness_payload: dict[str, object] | None = None
    if excluded_trading_dates:
        if not isinstance(readiness_declaration, Mapping):
            raise ValueError("interval panel-readiness evidence is missing")
        readiness_path = Path(
            str(readiness_declaration.get("path", ""))
        ).expanduser().resolve()
        if not readiness_path.is_file() or readiness_declaration.get(
            "sha256"
        ) != sha256_file(readiness_path):
            raise ValueError("interval panel-readiness evidence changed")
        readiness_payload = _load_object(readiness_path)
        if (
            readiness_payload.get("schema_version")
            != "intraday-interval-panel-readiness-v3"
            or readiness_payload.get("status")
            != "accepted_dates_with_rejections"
            or readiness_payload.get("requested_start") != requested_start
            or readiness_payload.get("requested_end") != requested_end
            or readiness_payload.get("actual_start") != actual_start
            or readiness_payload.get("latest_panel_ready_date")
            != actual_end
            or readiness_payload.get("accepted_trading_dates")
            != list(dates)
            or readiness_payload.get("accepted_trading_dates_sha256")
            != dates_sha256(dates)
            or int(
                readiness_payload.get("accepted_trading_date_count", -1)
            )
            != len(dates)
            or readiness_payload.get("excluded_trading_dates")
            != excluded_trading_dates
            or readiness_payload.get("formal_gate_modified") is not False
            or readiness_payload.get("business_semantics_changed") is not False
            or (
                study_history
                and readiness_payload.get("evaluation_identity")
                != {
                    "evaluation_id": identity.evaluation_id,
                    "window_id": identity.window_id,
                    "window_token": identity.window_token,
                    "label_family_id": identity.label_family_id,
                }
            )
            or (
                fixed_history
                and readiness_payload.get("evaluation_mode")
                != FIXED_HISTORY_EVALUATION_MODE
            )
        ):
            raise ValueError("interval panel-readiness identity mismatch")
    elif readiness_declaration is not None:
        raise ValueError("unexpected interval panel-readiness evidence")
    absence_declaration = payload.get("stock_day_absence_evidence")
    absence_payload: dict[str, object] | None = None
    readiness_absences = (
        readiness_payload.get("accepted_stock_day_absences")
        if isinstance(readiness_payload, Mapping)
        else None
    )
    if readiness_absences is not None:
        if (
            not isinstance(readiness_absences, Mapping)
            or not isinstance(absence_declaration, Mapping)
            or dict(absence_declaration)
            != {
                key: readiness_absences.get(key)
                for key in (
                    "path",
                    "sha256",
                    "identity_count",
                    "identities_sha256",
                )
            }
        ):
            raise ValueError("interval stock-day absence binding mismatch")
        absence_path = Path(
            str(absence_declaration.get("path", ""))
        ).expanduser().resolve()
        if (
            not absence_path.is_file()
            or absence_declaration.get("sha256")
            != sha256_file(absence_path)
        ):
            raise ValueError("interval stock-day absence evidence changed")
        absence_payload = _load_object(absence_path)
        if (
            absence_payload.get("schema_version")
            != "intraday-stock-day-absence-evidence-v1"
            or absence_payload.get("status") != "complete"
            or absence_payload.get("business_revision")
            != business_revision
            or absence_payload.get("requested_start") != requested_start
            or absence_payload.get("requested_end") != requested_end
            or absence_payload.get("identity_count")
            != absence_declaration.get("identity_count")
            or absence_payload.get("identities_sha256")
            != absence_declaration.get("identities_sha256")
        ):
            raise ValueError("interval stock-day absence identity mismatch")
    elif absence_declaration is not None:
        raise ValueError("unexpected interval stock-day absence evidence")
    return {
        **payload,
        "path": str(source),
        "sha256": sha256_file(source),
        "trading_dates": list(dates),
        "artifacts": artifacts,
        "data_completeness": {
            **dict(completeness),
            "payload": evidence,
        },
        "panel_readiness": (
            {
                **dict(readiness_declaration),
                "payload": readiness_payload,
            }
            if isinstance(readiness_declaration, Mapping)
            else None
        ),
        "stock_day_absence_evidence": (
            {
                **dict(absence_declaration),
                "payload": absence_payload,
            }
            if isinstance(absence_declaration, Mapping)
            else None
        ),
        "history_backfill_evidence": (
            {
                **dict(payload["history_backfill_evidence"]),
                "payload": _load_object(
                    Path(
                        str(payload["history_backfill_evidence"]["path"])
                    ).expanduser().resolve()
                ),
            }
            if history_backfill
            else None
        ),
    }


def calendar_exclusions(
    *,
    requested_start: str,
    requested_end: str,
    trading_dates: Sequence[str],
) -> list[dict[str, str]]:
    """Describe requested calendar dates absent from the accepted calendar."""

    observed = set(str(value) for value in trading_dates)
    start = date.fromisoformat(requested_start)
    end = date.fromisoformat(requested_end)
    values: list[dict[str, str]] = []
    current = start
    while current <= end:
        text = current.isoformat()
        if text not in observed:
            values.append(
                {
                    "date": text,
                    "reason": "not_in_accepted_l1_trading_calendar",
                }
            )
        current += timedelta(days=1)
    return values
