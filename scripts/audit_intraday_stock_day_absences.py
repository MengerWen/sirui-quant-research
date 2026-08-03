#!/usr/bin/env python3
"""Prove daily-bar-missing stock-days have no raw L2 events."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Callable, Mapping


REPO_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_SRC = REPO_ROOT / "lv2_snapshot_workspace" / "src"
for value in (SNAPSHOT_SRC,):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from snapshot.io import (  # noqa: E402
    StreamMetrics,
    build_select_sql,
    iter_table_by_code,
    make_query_spec,
)


SCHEMA_VERSION = "intraday-stock-day-absence-evidence-v1"
QUOTE_SCHEMA_VERSION = "intraday-interval-quote-tick-audit-v1"
DAILY_BAR_FAILURE_REASON = "formal_panel_target_daily_bar_universe_mismatch"
ABSENCE_REASON = "suspended_no_l1_events"
RAW_TABLES = ("order", "trade", "cancel")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CODE_RE = re.compile(r"^\d{6}$")
_REVISION_RE = re.compile(r"^[0-9a-f]{40}$")

RawRowCounter = Callable[[str, str, str], Mapping[str, object]]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _identity_sha256(identities: list[dict[str, object]]) -> str:
    normalized = [
        {
            "date": value["date"],
            "code": value["code"],
            "reason": value["reason"],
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


def _raw_row_count(day: str, code: str, table: str) -> dict[str, object]:
    spec = make_query_spec(
        day,
        table,
        (code,),
        columns=("seq", "channel_no", "code"),
    )
    metrics = StreamMetrics()
    row_count = sum(
        len(frame)
        for _observed_code, frame in iter_table_by_code(
            spec,
            metrics=metrics,
        )
    )
    return {
        "row_count": int(row_count),
        "query_sha256": hashlib.sha256(
            build_select_sql(spec).encode("utf-8")
        ).hexdigest(),
    }


def audit(
    *,
    quote_audit: str | Path,
    requested_start: str,
    requested_end: str,
    business_revision: str,
    execution_revision: str,
    raw_row_counter: RawRowCounter | None = None,
) -> dict[str, object]:
    quote_path = Path(quote_audit).expanduser().resolve()
    quote = json.loads(quote_path.read_text(encoding="utf-8"))
    if (
        not _DATE_RE.fullmatch(requested_start)
        or not _DATE_RE.fullmatch(requested_end)
        or requested_start > requested_end
        or not _REVISION_RE.fullmatch(business_revision)
        or not _REVISION_RE.fullmatch(execution_revision)
    ):
        raise ValueError("stock-day absence audit identity is invalid")
    failures = quote.get("skipped_data_failure_dates")
    if (
        quote.get("schema_version") != QUOTE_SCHEMA_VERSION
        or quote.get("status")
        not in {"passed", "diagnostic_failures_observed"}
        or quote.get("start") != requested_start
        or quote.get("end") != requested_end
        or not isinstance(failures, list)
    ):
        raise ValueError("quote audit identity mismatch")

    declared: set[tuple[str, str]] = set()
    for failure in failures:
        if not isinstance(failure, Mapping):
            raise ValueError("daily-bar failure declaration is invalid")
        day = str(failure.get("date", ""))
        missing = [str(value) for value in failure.get("missing", [])]
        unresolved = [
            str(value) for value in failure.get("unresolved_missing", [])
        ]
        if (
            failure.get("reason") != DAILY_BAR_FAILURE_REASON
            or not _DATE_RE.fullmatch(day)
            or not requested_start <= day <= requested_end
            or not missing
            or sorted(missing) != sorted(unresolved)
            or failure.get("resolved_missing") != []
            or failure.get("extra") != []
            or any(not _CODE_RE.fullmatch(code) for code in missing)
        ):
            raise ValueError("daily-bar absence is not an exact unresolved identity")
        for code in missing:
            identity = (day, code)
            if identity in declared:
                raise ValueError("duplicate stock-day absence identity")
            declared.add(identity)

    counter = raw_row_counter or _raw_row_count
    identities: list[dict[str, object]] = []
    for day, code in sorted(declared):
        raw_l2: dict[str, dict[str, object]] = {}
        for table in RAW_TABLES:
            evidence = dict(counter(day, code, table))
            row_count = evidence.get("row_count")
            query_sha256 = str(evidence.get("query_sha256", ""))
            if (
                not isinstance(row_count, int)
                or row_count < 0
                or not re.fullmatch(r"[0-9a-f]{64}", query_sha256)
            ):
                raise ValueError("raw L2 absence evidence is invalid")
            if row_count:
                raise ValueError(
                    f"raw L2 rows are present: {day} {code} {table}={row_count}"
                )
            raw_l2[table] = {
                "row_count": row_count,
                "query_sha256": query_sha256,
            }
        identities.append(
            {
                "date": day,
                "code": code,
                "reason": ABSENCE_REASON,
                "raw_l2": raw_l2,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "requested_start": requested_start,
        "requested_end": requested_end,
        "quote_audit": {
            "path": str(quote_path),
            "sha256": _sha256(quote_path),
        },
        "identity_count": len(identities),
        "identities_sha256": _identity_sha256(identities),
        "identities": identities,
    }


def _atomic_write(payload: Mapping[str, object], path: str | Path) -> None:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quote-audit", required=True)
    parser.add_argument("--requested-start", required=True)
    parser.add_argument("--requested-end", required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--execution-revision", required=True)
    parser.add_argument("--json-output", required=True)
    args = parser.parse_args()
    payload = audit(
        quote_audit=args.quote_audit,
        requested_start=args.requested_start,
        requested_end=args.requested_end,
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
    )
    _atomic_write(payload, args.json_output)
    print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
