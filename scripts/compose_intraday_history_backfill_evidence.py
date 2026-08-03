#!/usr/bin/env python3
"""Compose audited 2025 prefix evidence with an immutable 2026 suffix."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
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
from intraday_interval_contract import dates_sha256, sha256_file  # noqa: E402


SCHEMA_VERSION = "intraday-history-backfill-evidence-v1"
BUSINESS_REVISION = "a429f9f99b2e5a1475ea39d9529f64003461b423"
SOURCE_START = "2026-01-05"
SOURCE_END = "2026-07-31"
SOURCE_DATE_COUNT = 131


def _load(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise FileNotFoundError(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _canonical_dates(values: Sequence[str], *, name: str, allow_empty: bool = False) -> tuple[str, ...]:
    dates = tuple(str(value) for value in values)
    if not dates and not allow_empty:
        raise ValueError(f"{name} date list is empty")
    try:
        parsed = tuple(date.fromisoformat(value) for value in dates)
    except ValueError as exc:
        raise ValueError(f"{name} contains an invalid date") from exc
    if any(value.isoformat() != text for value, text in zip(parsed, dates)):
        raise ValueError(f"{name} contains a non-canonical date")
    if dates != tuple(sorted(set(dates))):
        raise ValueError(f"{name} dates must be unique and sorted")
    return dates


def identities_sha256(identities: Sequence[Mapping[str, object]]) -> str:
    normalized = [
        {
            "date": str(value.get("date", "")),
            "code": str(value.get("code", "")),
            "reason": str(value.get("reason", "")),
        }
        for value in identities
    ]
    return hashlib.sha256(
        json.dumps(
            normalized,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def prefix_dates_requiring_audit(
    prefix_dates: Sequence[str], *, source_dates: Sequence[str], prior_end: str = ""
) -> list[str]:
    """Only explicit source membership can skip a date; prior_end is non-authoritative."""

    del prior_end
    source = set(_canonical_dates(source_dates, name="source"))
    prefix = _canonical_dates(prefix_dates, name="prefix")
    return [day for day in prefix if day not in source]


def _exclusion_dates(values: Sequence[Mapping[str, object]], *, name: str) -> tuple[str, ...]:
    dates: list[str] = []
    for value in values:
        if not isinstance(value, Mapping) or not value.get("date") or not value.get("reason"):
            raise ValueError(f"{name} exclusion is invalid")
        dates.append(str(value["date"]))
    return _canonical_dates(dates, name=f"{name} exclusions", allow_empty=True)


def _validated_absences(
    values: Sequence[Mapping[str, object]], *, allowed_dates: set[str], name: str
) -> list[dict[str, object]]:
    identities: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for raw in values:
        value = dict(raw)
        day = str(value.get("date", ""))
        code = str(value.get("code", ""))
        raw_l2 = value.get("raw_l2")
        identity = (day, code)
        if (
            day not in allowed_dates
            or len(code) != 6
            or not code.isdigit()
            or identity in seen
            or value.get("reason") != "suspended_no_l1_events"
            or not isinstance(raw_l2, Mapping)
            or set(raw_l2) != {"order", "trade", "cancel"}
            or any(
                not isinstance(raw_l2[table], Mapping)
                or raw_l2[table].get("row_count") != 0
                or len(str(raw_l2[table].get("query_sha256", ""))) != 64
                for table in ("order", "trade", "cancel")
            )
        ):
            raise ValueError(f"{name} stock-day absence identity is invalid")
        seen.add(identity)
        identities.append(value)
    return sorted(identities, key=lambda item: (str(item["date"]), str(item["code"])))


def _atomic_write(payload: Mapping[str, object], path: Path) -> Path:
    target = path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return target


def compose_history_backfill(
    *,
    prefix_calendar_dates: Sequence[str],
    prefix_accepted_dates: Sequence[str],
    prefix_exclusions: Sequence[Mapping[str, object]],
    prefix_absences: Sequence[Mapping[str, object]],
    source_calendar_dates: Sequence[str],
    source_accepted_dates: Sequence[str],
    source_exclusions: Sequence[Mapping[str, object]],
    source_absences: Sequence[Mapping[str, object]],
    requested_start: str,
    requested_end: str,
    source_seed_start: str,
    expected_source_date_count: int,
    business_revision: str,
    execution_revision: str,
    source_contract_sha256: str,
    expected_source_contract_sha256: str,
    source_final_sha256: str,
    expected_source_final_sha256: str,
    output_root: str | Path,
    expected_source_exclusions: Sequence[Mapping[str, object]] | None = None,
    evidence_hashes: Mapping[str, Mapping[str, object]] | None = None,
) -> dict[str, object]:
    if business_revision != BUSINESS_REVISION:
        raise ValueError("history backfill business revision mismatch")
    if len(execution_revision) != 40:
        raise ValueError("history backfill execution revision is invalid")
    if (
        expected_source_contract_sha256 != source_contract_sha256
        or expected_source_final_sha256 != source_final_sha256
    ):
        raise ValueError("immutable source SHA-256 mismatch")
    if expected_source_date_count != SOURCE_DATE_COUNT:
        raise ValueError("source date count gate must remain exactly 131")
    if requested_start != "2025-01-02" or requested_end != SOURCE_END:
        raise ValueError("history backfill requested range mismatch")
    if source_seed_start != SOURCE_START:
        raise ValueError("history backfill source seed start mismatch")

    prefix_calendar = _canonical_dates(prefix_calendar_dates, name="prefix calendar")
    prefix_accepted = _canonical_dates(prefix_accepted_dates, name="prefix accepted")
    source_calendar = _canonical_dates(source_calendar_dates, name="source calendar")
    source_accepted = _canonical_dates(source_accepted_dates, name="source accepted")
    if set(prefix_calendar).intersection(source_calendar):
        raise ValueError("prefix and source calendar overlap")
    if set(prefix_accepted).intersection(source_accepted):
        raise ValueError("prefix and source accepted dates overlap")
    if any(not day.startswith("2025-") for day in prefix_calendar):
        raise ValueError("prefix calendar must end in 2025")
    if prefix_calendar[0] != requested_start or prefix_calendar[-1] >= source_seed_start:
        raise ValueError("prefix calendar boundary mismatch")
    if source_calendar[0] != source_seed_start or source_calendar[-1] != requested_end:
        raise ValueError("source calendar gap or boundary mismatch")
    if len(source_accepted) != SOURCE_DATE_COUNT:
        raise ValueError("source accepted date count must be exactly 131")
    if source_accepted[0] != source_seed_start or source_accepted[-1] != requested_end:
        raise ValueError("source accepted suffix boundary mismatch")
    if not set(prefix_accepted).issubset(prefix_calendar):
        raise ValueError("prefix accepted date-set gap")
    if not set(source_accepted).issubset(source_calendar):
        raise ValueError("source accepted date-set gap")
    if prefix_dates_requiring_audit(
        prefix_calendar, source_dates=source_calendar, prior_end=requested_end
    ) != list(prefix_calendar):
        raise ValueError("prefix audit coverage was incorrectly inherited")

    prefix_exclusion_dates = _exclusion_dates(prefix_exclusions, name="prefix")
    source_exclusion_dates = _exclusion_dates(source_exclusions, name="source")
    if set(prefix_accepted).union(prefix_exclusion_dates) != set(prefix_calendar):
        raise ValueError("prefix accepted/excluded date-set gap")
    if set(source_accepted).union(source_exclusion_dates) != set(source_calendar):
        raise ValueError("source accepted/excluded date-set gap")
    if set(prefix_accepted).intersection(prefix_exclusion_dates):
        raise ValueError("prefix accepted/excluded overlap")
    if set(source_accepted).intersection(source_exclusion_dates):
        raise ValueError("source accepted/excluded overlap")
    if expected_source_exclusions is not None and list(source_exclusions) != list(
        expected_source_exclusions
    ):
        raise ValueError("source exclusions changed")

    prefix_absence_values = _validated_absences(
        prefix_absences, allowed_dates=set(prefix_calendar), name="prefix"
    )
    source_absence_values = _validated_absences(
        source_absences, allowed_dates=set(source_calendar), name="source"
    )
    identities = sorted(
        [*prefix_absence_values, *source_absence_values],
        key=lambda item: (str(item["date"]), str(item["code"])),
    )
    if len({(str(row["date"]), str(row["code"])) for row in identities}) != len(identities):
        raise ValueError("prefix and source stock-day absences overlap")

    unified_calendar = tuple(sorted((*prefix_calendar, *source_calendar)))
    unified_accepted = tuple(sorted((*prefix_accepted, *source_accepted)))
    unified_exclusions = sorted(
        [*(dict(value) for value in prefix_exclusions), *(dict(value) for value in source_exclusions)],
        key=lambda value: str(value["date"]),
    )
    created_at = datetime.now(timezone.utc).isoformat()
    target = Path(output_root).expanduser().resolve()
    completeness = {
        "schema_version": "intraday-interval-data-completeness-v1",
        "status": "complete",
        "created_at": created_at,
        "requested_start": requested_start,
        "requested_end": requested_end,
        "latest_complete_date": requested_end,
        "accepted_trading_date_count": len(unified_calendar),
        "accepted_trading_dates_sha256": dates_sha256(unified_calendar),
        "accepted_trading_dates": list(unified_calendar),
        "composition_mode": "audited_2025_prefix_plus_immutable_2026_suffix",
    }
    absence = {
        "schema_version": "intraday-stock-day-absence-evidence-v1",
        "status": "complete",
        "created_at": created_at,
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "requested_start": requested_start,
        "requested_end": requested_end,
        "identity_count": len(identities),
        "identities_sha256": identities_sha256(identities),
        "identities": identities,
        "prefix_identity_count": len(prefix_absence_values),
        "source_identity_count": len(source_absence_values),
    }
    completeness_path = _atomic_write(completeness, target / "DATA_COMPLETENESS.json")
    absence_path = _atomic_write(absence, target / "STOCK_DAY_ABSENCE.json")
    readiness = {
        "schema_version": "intraday-interval-panel-readiness-v3",
        "status": "accepted_dates_with_rejections",
        "created_at": created_at,
        "evaluation_mode": "fixed_parameter_historical",
        "requested_start": requested_start,
        "requested_end": requested_end,
        "actual_start": unified_accepted[0],
        "latest_panel_ready_date": unified_accepted[-1],
        "accepted_trading_dates": list(unified_accepted),
        "accepted_trading_dates_sha256": dates_sha256(unified_accepted),
        "accepted_trading_date_count": len(unified_accepted),
        "data_complete_prefix_date_count": len(unified_calendar),
        "data_complete_prefix_dates_sha256": dates_sha256(unified_calendar),
        "excluded_trading_dates": unified_exclusions,
        "accepted_stock_day_absences": {
            "path": str(absence_path),
            "sha256": sha256_file(absence_path),
            "schema_version": absence["schema_version"],
            "identity_count": absence["identity_count"],
            "identities_sha256": absence["identities_sha256"],
        },
        "formal_gate_modified": False,
        "business_semantics_changed": False,
        "parameter_recalibration": False,
        "factor_selection": False,
    }
    readiness_path = _atomic_write(readiness, target / "PANEL_READINESS.json")
    history = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": created_at,
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "requested_start": requested_start,
        "requested_end": requested_end,
        "evaluation_nature": "fixed_parameter_historical_evaluation_not_pure_oos",
        "parameter_recalibration": False,
        "factor_selection": False,
        "business_semantics_changed": False,
        "prefix": {
            "range": [prefix_calendar[0], prefix_calendar[-1]],
            "calculated": True,
            "calendar_date_count": len(prefix_calendar),
            "calendar_dates_sha256": dates_sha256(prefix_calendar),
            "accepted_date_count": len(prefix_accepted),
            "accepted_dates_sha256": dates_sha256(prefix_accepted),
            "evidence_hashes": dict((evidence_hashes or {}).get("prefix", {})),
        },
        "source_suffix": {
            "range": [source_accepted[0], source_accepted[-1]],
            "calculated": False,
            "reused_date_count": len(source_accepted),
            "source_dates": list(source_accepted),
            "source_dates_sha256": dates_sha256(source_accepted),
            "source_contract_sha256": source_contract_sha256,
            "source_final_sha256": source_final_sha256,
            "source_exclusions": list(source_exclusions),
            "evidence_hashes": dict((evidence_hashes or {}).get("source_suffix", {})),
        },
        "unified": {
            "range": [unified_accepted[0], unified_accepted[-1]],
            "calendar_date_count": len(unified_calendar),
            "calendar_dates_sha256": dates_sha256(unified_calendar),
            "accepted_date_count": len(unified_accepted),
            "accepted_dates_sha256": dates_sha256(unified_accepted),
            "accepted_dates": list(unified_accepted),
        },
        "outputs": {
            "data_completeness": {"path": str(completeness_path), "sha256": sha256_file(completeness_path)},
            "stock_day_absence": {"path": str(absence_path), "sha256": sha256_file(absence_path)},
            "panel_readiness": {"path": str(readiness_path), "sha256": sha256_file(readiness_path)},
        },
    }
    history_path = _atomic_write(history, target / "HISTORY_BACKFILL_EVIDENCE.json")
    return {
        "data_completeness": completeness,
        "stock_day_absence": absence,
        "panel_readiness": readiness,
        "history_backfill": history,
        "paths": {
            "data_completeness": str(completeness_path),
            "stock_day_absence": str(absence_path),
            "panel_readiness": str(readiness_path),
            "history_backfill": str(history_path),
        },
    }


def _evidence_record(path: Path) -> dict[str, object]:
    return {"path": str(path), "sha256": sha256_file(path), "bytes": path.stat().st_size}


def compose_from_files(args: argparse.Namespace) -> dict[str, object]:
    source_output = args.source_output_root.expanduser().resolve()
    source_continuation = args.source_continuation_root.expanduser().resolve()
    source_contract_path = source_continuation / "INTERVAL_CONTRACT.json"
    source_final_path = source_continuation / "INTRADAY_INTERVAL_RESUME_RESULT.json"
    if sha256_file(source_contract_path) != args.expected_source_contract_sha256:
        raise ValueError("source interval contract SHA-256 mismatch")
    if sha256_file(source_final_path) != args.expected_source_final_sha256:
        raise ValueError("source final SHA-256 mismatch")
    source_contract = _load(source_contract_path)
    source_final = _load(source_final_path)
    source_dates = [str(value) for value in source_contract.get("trading_dates", [])]
    if (
        source_contract.get("status") != "accepted"
        or source_contract.get("business_revision") != args.business_revision
        or source_contract.get("actual_start") != args.source_seed_start
        or source_contract.get("actual_end") != args.requested_end
        or source_contract.get("trading_date_count") != args.expected_source_date_count
        or source_final.get("status") != "complete"
        or source_final.get("business_revision") != args.business_revision
        or Path(str(source_final.get("output_root", ""))).resolve() != source_output
    ):
        raise ValueError("completed source identity mismatch")
    source_readiness_decl = source_contract.get("panel_readiness")
    source_absence_decl = source_contract.get("stock_day_absence_evidence")
    if not isinstance(source_readiness_decl, Mapping) or not isinstance(source_absence_decl, Mapping):
        raise ValueError("source readiness or absence evidence is missing")
    source_readiness_path = Path(str(source_readiness_decl["path"])).resolve()
    source_absence_path = Path(str(source_absence_decl["path"])).resolve()
    if (
        source_readiness_decl.get("sha256") != sha256_file(source_readiness_path)
        or source_absence_decl.get("sha256") != sha256_file(source_absence_path)
    ):
        raise ValueError("source evidence changed")
    source_readiness = _load(source_readiness_path)
    source_absence = _load(source_absence_path)

    prefix_completeness_path = args.prefix_data_completeness.expanduser().resolve()
    prefix_quote_path = args.prefix_quote_audit.expanduser().resolve()
    prefix_absence_path = args.prefix_stock_day_absence.expanduser().resolve()
    prefix_readiness_path = args.prefix_panel_readiness.expanduser().resolve()
    prefix_completeness = _load(prefix_completeness_path)
    prefix_quote = _load(prefix_quote_path)
    prefix_absence = _load(prefix_absence_path)
    prefix_readiness = _load(prefix_readiness_path)
    if (
        prefix_completeness.get("status") != "complete"
        or prefix_quote.get("start") != args.requested_start
        or prefix_absence.get("requested_start") != args.requested_start
        or prefix_readiness.get("requested_start") != args.requested_start
        or prefix_readiness.get("requested_end") != prefix_completeness.get("latest_complete_date")
        or prefix_readiness.get("accepted_quote_tick_audit", {}).get("path") != str(prefix_quote_path)
        or prefix_readiness.get("accepted_quote_tick_audit", {}).get("sha256") != sha256_file(prefix_quote_path)
        or prefix_absence.get("quote_audit", {}).get("path") != str(prefix_quote_path)
        or prefix_absence.get("quote_audit", {}).get("sha256") != sha256_file(prefix_quote_path)
    ):
        raise ValueError("prefix evidence binding mismatch")

    config = load_config(args.config)
    all_calendar = tuple(
        load_formal_dates(config, start_date=args.requested_start, end_date=args.requested_end)
    )
    prefix_calendar = tuple(day for day in all_calendar if day < args.source_seed_start)
    source_calendar = tuple(day for day in all_calendar if day >= args.source_seed_start)
    if (
        prefix_completeness.get("accepted_trading_date_count") != len(prefix_calendar)
        or prefix_completeness.get("accepted_trading_dates_sha256") != dates_sha256(prefix_calendar)
        or prefix_completeness.get("latest_complete_date") != prefix_calendar[-1]
    ):
        raise ValueError("prefix data-completeness calendar mismatch")
    return compose_history_backfill(
        prefix_calendar_dates=prefix_calendar,
        prefix_accepted_dates=prefix_readiness.get("accepted_trading_dates", []),
        prefix_exclusions=prefix_readiness.get("excluded_trading_dates", []),
        prefix_absences=prefix_absence.get("identities", []),
        source_calendar_dates=source_calendar,
        source_accepted_dates=source_dates,
        source_exclusions=source_contract.get("excluded_trading_dates", []),
        expected_source_exclusions=source_readiness.get("excluded_trading_dates", []),
        source_absences=source_absence.get("identities", []),
        requested_start=args.requested_start,
        requested_end=args.requested_end,
        source_seed_start=args.source_seed_start,
        expected_source_date_count=args.expected_source_date_count,
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
        source_contract_sha256=sha256_file(source_contract_path),
        expected_source_contract_sha256=args.expected_source_contract_sha256,
        source_final_sha256=sha256_file(source_final_path),
        expected_source_final_sha256=args.expected_source_final_sha256,
        output_root=args.output_root,
        evidence_hashes={
            "prefix": {
                "data_completeness": _evidence_record(prefix_completeness_path),
                "quote_tick_audit": _evidence_record(prefix_quote_path),
                "stock_day_absence": _evidence_record(prefix_absence_path),
                "panel_readiness": _evidence_record(prefix_readiness_path),
            },
            "source_suffix": {
                "interval_contract": _evidence_record(source_contract_path),
                "final_result": _evidence_record(source_final_path),
                "stock_day_absence": _evidence_record(source_absence_path),
                "panel_readiness": _evidence_record(source_readiness_path),
            },
        },
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--prefix-data-completeness", type=Path, required=True)
    parser.add_argument("--prefix-quote-audit", type=Path, required=True)
    parser.add_argument("--prefix-stock-day-absence", type=Path, required=True)
    parser.add_argument("--prefix-panel-readiness", type=Path, required=True)
    parser.add_argument("--source-output-root", type=Path, required=True)
    parser.add_argument("--source-continuation-root", type=Path, required=True)
    parser.add_argument("--expected-source-contract-sha256", required=True)
    parser.add_argument("--expected-source-final-sha256", required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--execution-revision", required=True)
    parser.add_argument("--requested-start", required=True)
    parser.add_argument("--requested-end", required=True)
    parser.add_argument("--source-seed-start", required=True)
    parser.add_argument("--expected-source-date-count", type=int, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = compose_from_files(args)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "outputs": payload["paths"],
        "history_backfill_sha256": sha256_file(payload["paths"]["history_backfill"]),
    }
    _atomic_write(summary, args.json_output)
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
