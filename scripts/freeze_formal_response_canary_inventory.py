#!/usr/bin/env python3
"""Freeze real-stock canary selection and old-query projection identities."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
import subprocess
import sys
from typing import Mapping, Sequence

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
SNAPSHOT_SRC = REPO_ROOT / "lv2_snapshot_workspace" / "src"
for source in (ALGOBENCH_SRC, SNAPSHOT_SRC):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from algobench.config import load_config  # noqa: E402
from algobench.data import events_from_tables  # noqa: E402
from algobench.formal_artifact_graph import Artifact  # noqa: E402
from algobench.formal_engine import build_shared_artifacts  # noqa: E402
from algobench.formal_exactness import (  # noqa: E402
    frame_exactness_identity,
    identities_sha256,
)
from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)
from algobench.formal_pair_execution import plan_pair_execution  # noqa: E402
from algobench.paths import DEFAULT_FORMAL_EVALUATION_CONFIG  # noqa: E402
from snapshot.io import TABLE_COLUMNS, validate_codes, validate_date  # noqa: E402
from snapshot.paths import DB_LOGIN_PATH, DB_NAME  # noqa: E402
from snapshot.query_plan import QueryPlan, load_raw_day  # noqa: E402


SCHEMA_VERSION = "formal-response-canary-selection-v1"
INVENTORY_SCHEMA_VERSION = "formal-response-canary-inventory-v1"
TARGETS = {"small": "002528", "medium": "002811"}
OLD_END = "09:45:00"
FACTOR_END = "09:33:00"


def freeze_selection(
    *,
    group: str,
    date: str,
    output: Path,
    inventory_output: Path | None,
    inventory_input: Path | None,
    exclude_codes: Sequence[str],
    config_path: Path,
    evaluation_config: Path,
) -> dict[str, object]:
    day = validate_date(date)
    if group not in TARGETS:
        raise ValueError("group must be small or medium")
    if DB_NAME != "l2":
        raise ValueError("canary inventory requires the l2 database")
    if inventory_input is None:
        inventory_rows = _query_inventory(day)
        inventory_payload = {
            "schema_version": INVENTORY_SCHEMA_VERSION,
            "date": day,
            "old_query_end_exclusive": OLD_END,
            "factor_end_exclusive": FACTOR_END,
            "selection_metric": (
                "sum of retained <09:33 order/trade/cancel rows"
            ),
            "rows": inventory_rows,
            "inventory_sha256": identities_sha256(
                {"rows": inventory_rows}
            ),
        }
        if inventory_output is None:
            raise ValueError(
                "--inventory-output is required when querying inventory"
            )
        _atomic_write_json(inventory_payload, inventory_output)
    else:
        inventory_payload = _json_object(inventory_input)
        if (
            inventory_payload.get("schema_version")
            != INVENTORY_SCHEMA_VERSION
            or inventory_payload.get("date") != day
        ):
            raise ValueError("inventory input identity mismatch")
        raw_rows = inventory_payload.get("rows")
        if not isinstance(raw_rows, list):
            raise ValueError("inventory input rows must be a list")
        inventory_rows = [
            dict(row) for row in raw_rows if isinstance(row, Mapping)
        ]
        if len(inventory_rows) != len(raw_rows):
            raise ValueError("inventory input contains a non-object row")

    target = TARGETS[group]
    excluded = set(validate_codes(exclude_codes)) if exclude_codes else set()
    if target in excluded:
        raise ValueError("target stock cannot be excluded")
    by_code = {str(row["code"]): row for row in inventory_rows}
    if target not in by_code:
        raise ValueError(f"inventory is missing target stock {target}")
    ranked = _rank_candidates(
        inventory_rows,
        target=target,
        group=group,
        exclude_codes=excluded,
    )
    selected_codes = validate_codes(
        (target, ranked[0]["code"], ranked[1]["code"])
    )
    projection = _old_query_projection(
        day=day,
        codes=selected_codes,
        config_path=config_path,
        evaluation_config=evaluation_config,
    )
    projection_query_telemetry = projection.pop("_query_telemetry")
    selected_rows: list[dict[str, object]] = []
    for code in selected_codes:
        counts = dict(by_code[code])
        projected = projection[code]
        if counts["new_retained_total_rows"] != projected[
            "new_retained_total_rows"
        ]:
            raise ValueError(
                f"aggregate/raw retained row mismatch for {code}"
            )
        if counts["old_read_total_rows"] != projected[
            "old_read_total_rows"
        ]:
            raise ValueError(
                f"aggregate/raw old row mismatch for {code}"
            )
        selected_rows.append({**counts, **projected})
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "frozen_before_algorithm",
        "date": day,
        "group": group,
        "target_code": target,
        "excluded_codes": sorted(excluded),
        "selection_rule": (
            "target plus the first two distinct codes sorted by absolute "
            "difference in retained <09:33 total rows, then retained rows, "
            "then code"
            if group == "small"
            else "target plus the first two distinct codes inside the "
            "positive-row 40th-60th percentile rank band, sorted by "
            "absolute difference in retained <09:33 total rows, then "
            "distance to the median rank, then code"
        ),
        "old_query_end_exclusive": OLD_END,
        "factor_end_exclusive": FACTOR_END,
        "inventory_sha256": inventory_payload.get(
            "inventory_sha256"
        ),
        "candidate_sorting": ranked,
        "selected_codes": list(selected_codes),
        "selected": selected_rows,
        "selected_input_sha256": identities_sha256(
            {
                code: projection[code]["projected_input_sha256"]
                for code in selected_codes
            }
        ),
        "projection_query_telemetry": projection_query_telemetry,
        "raw_rows_persisted": False,
        "third_full_scorer_run": False,
        "projection_scope": (
            "old <09:45 input filtered to <09:33, then only shared "
            "events/prestate/lifecycle/pair/impact artifacts; no scorer"
        ),
    }
    _atomic_write_json(payload, output)
    return payload


def _query_inventory(day: str) -> list[dict[str, object]]:
    rows_by_table: dict[str, dict[str, tuple[int, int]]] = {}
    old_end = f"{day} {OLD_END}"
    factor_end = f"{day} {FACTOR_END}"
    for table in TABLE_COLUMNS:
        table_sql = "`order`" if table == "order" else table
        statement = (
            "SELECT code, COUNT(*), "
            f"SUM(IF(data_time < '{factor_end}', 1, 0)) "
            f"FROM {table_sql} "
            f"WHERE date = '{day}' AND data_time < '{old_end}' "
            "AND code REGEXP '^[03][0-9]{5}$' "
            "GROUP BY code ORDER BY code"
        )
        completed = subprocess.run(
            [
                "mysql",
                f"--login-path={DB_LOGIN_PATH}",
                f"--database={DB_NAME}",
                "--batch",
                "--raw",
                "--skip-column-names",
                "--execute",
                statement,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        table_rows: dict[str, tuple[int, int]] = {}
        for line in completed.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) != 3:
                raise ValueError(
                    f"unexpected aggregate inventory row: {line!r}"
                )
            code = validate_codes((fields[0],))[0]
            old_rows = int(fields[1])
            retained_rows = int(fields[2])
            if not 0 <= retained_rows <= old_rows:
                raise ValueError(
                    f"invalid aggregate inventory counts for {table}/{code}"
                )
            table_rows[code] = (old_rows, retained_rows)
        rows_by_table[table] = table_rows
    codes = sorted(
        set().union(*(set(values) for values in rows_by_table.values()))
    )
    result: list[dict[str, object]] = []
    for code in codes:
        row: dict[str, object] = {"code": code}
        old_total = 0
        retained_total = 0
        for table in TABLE_COLUMNS:
            old_rows, retained_rows = rows_by_table[table].get(
                code, (0, 0)
            )
            row[f"{table}_old_read_rows"] = old_rows
            row[f"{table}_new_retained_rows"] = retained_rows
            row[f"{table}_new_discarded_rows"] = (
                old_rows - retained_rows
            )
            old_total += old_rows
            retained_total += retained_rows
        row["old_read_total_rows"] = old_total
        row["new_retained_total_rows"] = retained_total
        row["new_discarded_total_rows"] = old_total - retained_total
        row["event_rows_selection_metric"] = retained_total
        result.append(row)
    return result


def _rank_candidates(
    rows: Sequence[Mapping[str, object]],
    *,
    target: str,
    group: str,
    exclude_codes: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, object]]:
    positive = sorted(
        (
            (str(row["code"]), int(row["new_retained_total_rows"]))
            for row in rows
            if int(row["new_retained_total_rows"]) > 0
        ),
        key=lambda item: (item[1], item[0]),
    )
    positions = {
        code: position for position, (code, _) in enumerate(positive)
    }
    target_rows = next(
        count for code, count in positive if code == target
    )
    median_position = (len(positive) - 1) / 2.0
    lower = math.floor((len(positive) - 1) * 0.40)
    upper = math.ceil((len(positive) - 1) * 0.60)
    candidates = [
        {
            "code": code,
            "new_retained_total_rows": count,
            "absolute_row_difference": abs(count - target_rows),
            "rank": positions[code],
            "absolute_median_rank_difference": abs(
                positions[code] - median_position
            ),
            "inside_median_rank_band": (
                lower <= positions[code] <= upper
            ),
        }
        for code, count in positive
        if code != target
        and code not in exclude_codes
        and (
            group == "small"
            or lower <= positions[code] <= upper
        )
    ]
    return sorted(
        candidates,
        key=(
            (
                lambda row: (
                    int(row["absolute_row_difference"]),
                    int(row["new_retained_total_rows"]),
                    str(row["code"]),
                )
            )
            if group == "small"
            else (
                lambda row: (
                    int(row["absolute_row_difference"]),
                    float(row["absolute_median_rank_difference"]),
                    str(row["code"]),
                )
            )
        ),
    )


def _old_query_projection(
    *,
    day: str,
    codes: Sequence[str],
    config_path: Path,
    evaluation_config: Path,
) -> dict[str, dict[str, object]]:
    query_telemetry: list[object] = []
    raw = load_raw_day(
        QueryPlan.create(
            day,
            codes,
            data_time_upper_bound=f"{day} {OLD_END}",
            table_parallelism=3,
        ),
        backend="pyarrow",
        arrow_threads=4,
        telemetry_sink=query_telemetry.append,
    )
    cfg = load_config(config_path)
    specs = load_formal_evaluation_specs(evaluation_config)
    binding = specs.evaluation("intraday_open3m_vwap0944_0945_v1")
    window = specs.factor_windows[binding.factor_window_id]
    execution = plan_pair_execution(
        phase="score",
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        has_active_pair_specs=True,
        stream_coverage_complete=True,
    )
    cutoff = pd.Timestamp(f"{day} {FACTOR_END}")
    result: dict[str, dict[str, object]] = {}
    for code in codes:
        old_frames = raw.for_code(code)
        projected_frames = tuple(
            frame.loc[
                pd.to_datetime(frame["data_time"], errors="raise")
                < cutoff
            ].copy()
            for frame in old_frames
        )
        input_identities = {
            table: frame_exactness_identity(frame)
            for table, frame in zip(
                TABLE_COLUMNS, projected_frames, strict=True
            )
        }
        events = events_from_tables(
            *projected_frames,
            cfg,
            continuous_only=False,
            passthrough_vendor_side=True,
        )
        artifacts = build_shared_artifacts(
            events,
            event_replay_mode="fused",
            pair_execution_plan=execution,
            pair_scoring_mode="stream",
            required_artifacts=(
                Artifact.PRESTATE,
                Artifact.LIFECYCLE,
                Artifact.ORDER_PRESTATE,
                Artifact.PAIRS,
                Artifact.IMPACTS,
            ),
            window_spec=window,
            retain_market_impacts_dataframe=False,
            capture_exactness_evidence=True,
        )
        old_counts = {
            table: len(frame)
            for table, frame in zip(
                TABLE_COLUMNS, old_frames, strict=True
            )
        }
        retained_counts = {
            table: len(frame)
            for table, frame in zip(
                TABLE_COLUMNS, projected_frames, strict=True
            )
        }
        result[code] = {
            "old_read_rows_by_table": old_counts,
            "new_retained_rows_by_table": retained_counts,
            "new_discarded_rows_by_table": {
                table: old_counts[table] - retained_counts[table]
                for table in TABLE_COLUMNS
            },
            "old_read_total_rows": sum(old_counts.values()),
            "new_retained_total_rows": sum(retained_counts.values()),
            "new_discarded_total_rows": (
                sum(old_counts.values()) - sum(retained_counts.values())
            ),
            "projected_factor_event_rows": int(len(events)),
            "projected_input_tables": input_identities,
            "projected_input_sha256": identities_sha256(
                input_identities
            ),
            "projected_factor_events": frame_exactness_identity(events),
            "projected_shared_artifacts": dict(
                artifacts.exactness_evidence
            ),
        }
    result["_query_telemetry"] = {
        "records": [asdict(value) for value in query_telemetry],
    }
    return result


def _json_object(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return value


def _atomic_write_json(value: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", choices=tuple(TARGETS), required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--inventory-output", type=Path)
    parser.add_argument("--inventory-input", type=Path)
    parser.add_argument(
        "--exclude-codes",
        default="",
        help="comma-separated codes excluded from companion selection",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=(
            REPO_ROOT
            / "因子"
            / "algobench"
            / "configs"
            / "attention_ic_1d3d.yaml"
        ),
    )
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.inventory_input is not None and args.inventory_output is not None:
        raise ValueError(
            "pass --inventory-input or --inventory-output, not both"
        )
    payload = freeze_selection(
        group=args.group,
        date=args.date,
        output=args.output,
        inventory_output=args.inventory_output,
        inventory_input=args.inventory_input,
        exclude_codes=(
            tuple(
                value.strip()
                for value in args.exclude_codes.split(",")
                if value.strip()
            )
        ),
        config_path=args.config,
        evaluation_config=args.evaluation_config,
    )
    print(
        json.dumps(
            {
                "status": payload["status"],
                "group": payload["group"],
                "selected_codes": payload["selected_codes"],
                "selected_input_sha256": payload[
                    "selected_input_sha256"
                ],
                "output": str(args.output.resolve()),
            },
            ensure_ascii=True,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
