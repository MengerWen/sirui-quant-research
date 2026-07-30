#!/usr/bin/env python3
"""Audit the latest complete formal intraday date using read-only Doris counts."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.config import load_config  # noqa: E402
from algobench.formal_reference import load_formal_dates  # noqa: E402

from intraday_interval_contract import dates_sha256  # noqa: E402


SCHEMA_VERSION = "intraday-interval-data-completeness-v1"
TABLE_CONTRACTS = {
    "order": {
        "minimum_rows": 100_000_000,
        "minimum_codes": 6_000,
        "minimum_time": "09:15:00",
        "maximum_time": "14:56:00",
    },
    "trade": {
        "minimum_rows": 50_000_000,
        "minimum_codes": 6_000,
        "minimum_time": "09:25:00",
        "maximum_time": "15:00:00",
    },
    "cancel": {
        "minimum_rows": 30_000_000,
        "minimum_codes": 6_000,
        "minimum_time": "09:15:00",
        "maximum_time": "14:55:00",
    },
}


def _run_mysql(
    *,
    login_path: str,
    database: str,
    sql: str,
) -> list[list[str]]:
    completed = subprocess.run(
        [
            "mysql",
            f"--login-path={login_path}",
            "--batch",
            "--skip-column-names",
            f"--database={database}",
            "-e",
            sql,
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return [
        line.split("\t")
        for line in completed.stdout.splitlines()
        if line.strip()
    ]


def _l2_tail(
    dates: Sequence[str],
    *,
    login_path: str,
) -> dict[str, dict[str, dict[str, object]]]:
    values = ",".join(f"'{value}'" for value in dates)
    result: dict[str, dict[str, dict[str, object]]] = {}
    for table in TABLE_CONTRACTS:
        escaped = f"`{table}`"
        rows = _run_mysql(
            login_path=login_path,
            database="l2",
            sql=(
                "SELECT CAST(`date` AS CHAR), COUNT(*), "
                "COUNT(DISTINCT `code`), "
                "CAST(MIN(`data_time`) AS CHAR), "
                "CAST(MAX(`data_time`) AS CHAR) "
                f"FROM {escaped} WHERE `date` IN ({values}) "
                "GROUP BY `date` ORDER BY `date`"
            ),
        )
        result[table] = {
            row[0]: {
                "rows": int(row[1]),
                "codes": int(row[2]),
                "min_data_time": row[3],
                "max_data_time": row[4],
            }
            for row in rows
        }
    return result


def _daily_bar_tail(
    dates: Sequence[str],
    *,
    login_path: str,
) -> dict[str, dict[str, int]]:
    values = ",".join(f"'{value}'" for value in dates)
    rows = _run_mysql(
        login_path=login_path,
        database="l1",
        sql=(
            "SELECT CAST(`date` AS CHAR), COUNT(*), COUNT(DISTINCT `code`) "
            f"FROM `daily_bar` WHERE `date` IN ({values}) "
            "GROUP BY `date` ORDER BY `date`"
        ),
    )
    return {
        row[0]: {"rows": int(row[1]), "codes": int(row[2])}
        for row in rows
    }


def _clock(value: object) -> str:
    text = str(value)
    clock = text.split()[-1] if " " in text else text
    return clock[:8]


def _day_checks(
    day: str,
    *,
    l2: Mapping[str, Mapping[str, Mapping[str, object]]],
    daily_bar: Mapping[str, Mapping[str, int]],
) -> tuple[bool, list[str]]:
    failures: list[str] = []
    bar = daily_bar.get(day)
    if (
        not isinstance(bar, Mapping)
        or int(bar.get("rows", 0)) < 5_000
        or int(bar.get("codes", 0)) < 5_000
    ):
        failures.append("l1_daily_bar_incomplete")
    for table, contract in TABLE_CONTRACTS.items():
        observed = l2.get(table, {}).get(day)
        if not isinstance(observed, Mapping):
            failures.append(f"l2_{table}_missing")
            continue
        if int(observed.get("rows", 0)) < int(contract["minimum_rows"]):
            failures.append(f"l2_{table}_row_count_below_floor")
        if int(observed.get("codes", 0)) < int(contract["minimum_codes"]):
            failures.append(f"l2_{table}_code_count_below_floor")
        if _clock(observed.get("min_data_time")) > str(contract["minimum_time"]):
            failures.append(f"l2_{table}_starts_too_late")
        if _clock(observed.get("max_data_time")) < str(contract["maximum_time"]):
            failures.append(f"l2_{table}_ends_too_early")
    return not failures, failures


def audit(
    *,
    config_path: str | Path,
    requested_start: str,
    requested_end: str,
    tail_dates: int,
    l1_login_path: str,
    l2_login_path: str,
) -> dict[str, object]:
    if tail_dates < 3:
        raise ValueError("tail date audit requires at least three trading dates")
    config = load_config(config_path)
    dates = tuple(
        load_formal_dates(
            config,
            start_date=requested_start,
            end_date=requested_end,
        )
    )
    if not dates:
        raise ValueError("accepted L1 calendar contains no requested trading dates")
    candidates = dates[-tail_dates:]
    l2 = _l2_tail(candidates, login_path=l2_login_path)
    daily_bar = _daily_bar_tail(candidates, login_path=l1_login_path)
    checks: dict[str, object] = {}
    latest = ""
    for day in reversed(candidates):
        complete, failures = _day_checks(day, l2=l2, daily_bar=daily_bar)
        checks[day] = {
            "complete": complete,
            "failures": failures,
            "l1_daily_bar": daily_bar.get(day),
            "l2": {
                table: values.get(day)
                for table, values in l2.items()
            },
        }
        if complete and not latest:
            latest = day
    if not latest:
        raise ValueError("no complete trading day was found in the audited tail")
    accepted = tuple(day for day in dates if day <= latest)
    excluded = [
        {
            "date": day,
            "reason": (
                "latest_tail_data_incomplete:"
                + ",".join(checks[day]["failures"])
            ),
        }
        for day in dates
        if day > latest
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "requested_start": requested_start,
        "requested_end": requested_end,
        "latest_complete_date": latest,
        "accepted_trading_date_count": len(accepted),
        "accepted_trading_dates_sha256": dates_sha256(accepted),
        "audited_tail_dates": list(candidates),
        "tail_checks": checks,
        "excluded_trading_dates": excluded,
        "thresholds": TABLE_CONTRACTS,
        "source": {
            "l1_database": "l1",
            "l2_database": "l2",
            "query_mode": "read_only_mysql_select",
            "l1_login_path": l1_login_path,
            "l2_login_path": l2_login_path,
        },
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
    parser.add_argument("--tail-dates", type=int, default=5)
    parser.add_argument(
        "--l1-login-path",
        default=os.environ.get("SIRUI_L1_DB_LOGIN_PATH", "l2"),
    )
    parser.add_argument(
        "--l2-login-path",
        default=os.environ.get("SIRUI_DB_LOGIN_PATH", "l2"),
    )
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = audit(
        config_path=args.config,
        requested_start=args.requested_start,
        requested_end=args.requested_end,
        tail_dates=args.tail_dates,
        l1_login_path=args.l1_login_path,
        l2_login_path=args.l2_login_path,
    )
    _write(payload, args.json_output)
    digest = hashlib.sha256(args.json_output.read_bytes()).hexdigest()
    print(
        json.dumps(
            {
                "latest_complete_date": payload["latest_complete_date"],
                "trading_date_count": payload["accepted_trading_date_count"],
                "path": str(args.json_output.resolve()),
                "sha256": digest,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
