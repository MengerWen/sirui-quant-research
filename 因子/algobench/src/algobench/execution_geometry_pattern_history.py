"""Atomic daily shards and pooled reduction for the C7 pattern study."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
from collections.abc import Callable, Mapping, Sequence
from uuid import uuid4

import numpy as np
import pandas as pd

from .execution_geometry_pattern import validate_pattern_bundle


DAILY_TABLES = (
    "joint_counts.parquet",
    "qty_frequency_exact.parquet",
    "lagged_match_counts.parquet",
    "order_type_price_reach.parquet",
)
PERIOD_DATE_COUNTS = {"2024": 242, "2025": 243, "2026H1": 116}


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def period_for_date(day: str) -> str:
    if str(day).startswith("2024-"):
        return "2024"
    if str(day).startswith("2025-"):
        return "2025"
    if str(day).startswith("2026-"):
        return "2026H1"
    raise ValueError(f"date is outside frozen periods: {day}")


def validate_history_dates(
    dates: Sequence[str], *, require_calendar_endpoints: bool = True
) -> tuple[str, ...]:
    values = tuple(str(value) for value in dates)
    if len(values) != 601:
        raise ValueError("accepted L1 calendar must contain exactly 601 dates")
    if tuple(sorted(set(values))) != values:
        raise ValueError("accepted L1 calendar dates must be unique and sorted")
    counts = {
        period: sum(period_for_date(day) == period for day in values)
        for period in PERIOD_DATE_COUNTS
    }
    if counts != PERIOD_DATE_COUNTS:
        raise ValueError(f"accepted L1 period counts do not match: {counts}")
    if require_calendar_endpoints and (
        values[0] != "2024-01-02" or values[-1] != "2026-06-30"
    ):
        raise ValueError("accepted L1 calendar endpoints are not frozen")
    return values


def day_identity(
    *, revision: str, config_sha256: str, date: str, universe_codes: Sequence[str]
) -> dict[str, object]:
    codes = tuple(sorted(str(code) for code in universe_codes))
    if not codes or len(set(codes)) != len(codes):
        raise ValueError("daily universe must be non-empty and unique")
    return {
        "schema_version": "c7-exact-depth-day-identity-v1",
        "revision": str(revision),
        "config_sha256": str(config_sha256),
        "date": str(date),
        "period": period_for_date(str(date)),
        "market": "mkt_szse",
        "window": "[09:30:00,09:35:00)",
        "analysis_mode": "actual_only",
        "research_mode": "descriptive_only",
        "universe_count": len(codes),
        "universe_sha256": hashlib.sha256("\n".join(codes).encode()).hexdigest(),
    }


def _read_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def _validate_shard(root: Path, expected_identity: Mapping[str, object]) -> None:
    if _read_json(root / "day_identity.json") != dict(expected_identity):
        raise ValueError("daily shard identity mismatch")
    missing = [name for name in DAILY_TABLES if not (root / name).is_file()]
    if missing:
        raise ValueError(f"daily shard is incomplete: {missing}")
    sums = (root / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    if len(sums) != len(DAILY_TABLES) + 1:
        raise ValueError("daily hash inventory mismatch")
    for line in sums:
        digest, relative = line.split("  ", 1)
        target = root / relative
        if not target.is_file() or sha256_file(target) != digest:
            raise ValueError(f"daily hash mismatch: {relative}")
    validate_pattern_bundle(
        {
            "joint_relation_execution": pd.read_parquet(root / DAILY_TABLES[0]),
            "qty_frequency_exact": pd.read_parquet(root / DAILY_TABLES[1]),
            "order_type_price_reach": pd.read_parquet(root / DAILY_TABLES[3]),
        }
    )


def reusable_day_shard(
    root: str | Path, *, expected_identity: Mapping[str, object]
) -> bool:
    try:
        _validate_shard(Path(root), expected_identity)
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        return False
    return True


def commit_day_shard(
    *,
    output_root: str | Path,
    identity: Mapping[str, object],
    build: Callable[[Path], object],
) -> Path:
    root = Path(output_root).resolve()
    target = root / "daily" / f"date={identity['date']}"
    if target.exists():
        if reusable_day_shard(target, expected_identity=identity):
            return target
        raise ValueError("existing daily shard does not match revision/config/date/universe")
    staging = root / ".staging" / f"date={identity['date']}.{uuid4().hex}"
    try:
        staging.mkdir(parents=True)
        build(staging)
        (staging / "day_identity.json").write_text(
            json.dumps(dict(identity), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        targets = ("day_identity.json", *DAILY_TABLES)
        (staging / "SHA256SUMS").write_text(
            "".join(f"{sha256_file(staging / name)}  {name}\n" for name in targets),
            encoding="utf-8",
        )
        _validate_shard(staging, identity)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, target)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise
    return target


def _pooled_mass(
    frame: pd.DataFrame, *, groups: Sequence[str], count: str = "order_count"
) -> pd.DataFrame:
    result = frame.copy()
    denominator = result.groupby(list(groups), dropna=False)[count].transform("sum")
    result["order_mass"] = np.divide(
        result[count].to_numpy(dtype=float),
        denominator.to_numpy(dtype=float),
        out=np.zeros(len(result), dtype=float),
        where=denominator.to_numpy(dtype=float) != 0,
    )
    return result


def reduce_daily_shards(
    *, output_root: str | Path, dates: Sequence[str]
) -> dict[str, pd.DataFrame]:
    root = Path(output_root).resolve()
    if not dates or len(set(dates)) != len(dates):
        raise ValueError("reduction dates must be non-empty and unique")
    daily: dict[str, list[pd.DataFrame]] = {name: [] for name in DAILY_TABLES}
    pattern_rows: list[dict[str, object]] = []
    for day in dates:
        shard = root / "daily" / f"date={day}"
        if not shard.is_dir():
            raise FileNotFoundError(f"missing daily shard: {day}")
        for name in DAILY_TABLES:
            daily[name].append(pd.read_parquet(shard / name))
        all_joint = daily[DAILY_TABLES[0]][-1].query(
            "scope_type == 'all' and scope_value == 'all'"
        )
        pattern_rows.append(
            {
                "date": str(day),
                "period": period_for_date(str(day)),
                "joint_orders": int(all_joint["order_count"].sum()),
            }
        )

    joint_raw = pd.concat(daily[DAILY_TABLES[0]], ignore_index=True)
    joint_keys = [
        "scope_type", "scope_value", "q_relation", "execution_status"
    ]
    joint = joint_raw.groupby(joint_keys, as_index=False, dropna=False)["order_count"].sum()
    joint["order_count"] = joint["order_count"].astype("int64")
    joint = _pooled_mass(joint, groups=["scope_type", "scope_value"])

    qty_raw = pd.concat(daily[DAILY_TABLES[1]], ignore_index=True)
    qty_keys = [
        "scope_type", "scope_value", "event_subset", "quantity_role", "qty"
    ]
    qty = qty_raw.groupby(qty_keys, as_index=False, dropna=False)["order_count"].sum()
    qty["order_count"] = qty["order_count"].astype("int64")
    qty = _pooled_mass(qty, groups=qty_keys[:-1])
    qty = qty.sort_values(
        [*qty_keys[:-1], "order_count", "qty"],
        ascending=[True] * (len(qty_keys) - 1) + [False, True],
    ).reset_index(drop=True)
    qty["qty_rank"] = qty.groupby(qty_keys[:-1]).cumcount().add(1).astype("int64")

    lag_raw = pd.concat(daily[DAILY_TABLES[2]], ignore_index=True)
    lag_keys = [column for column in ("offset_ms", "is_future_descriptive") if column in lag_raw]
    lag_value_columns = [
        column for column in lag_raw if column.endswith("_orders")
    ]
    lag = lag_raw.groupby(lag_keys, as_index=False)[lag_value_columns].sum()
    for column in lag_value_columns:
        lag[column] = lag[column].astype("int64")
    lag["exact_qty_match_mass"] = np.divide(
        lag["exact_qty_match_orders"], lag["observable_orders"],
        out=np.zeros(len(lag), dtype=float), where=lag["observable_orders"].ne(0),
    )

    reach_raw = pd.concat(daily[DAILY_TABLES[3]], ignore_index=True)
    reach_keys = [column for column in reach_raw if column not in {"order_count", "order_mass"}]
    reach = reach_raw.groupby(reach_keys, as_index=False, dropna=False)["order_count"].sum()
    reach["order_count"] = reach["order_count"].astype("int64")
    reach = _pooled_mass(
        reach, groups=["dimension_type", "side", "dimension_value"]
    )

    outputs = {
        "joint_relation_execution": joint,
        "qty_frequency_exact": qty,
        "lagged_depth_match": lag,
        "order_type_price_reach": reach,
        "daily_pattern": pd.DataFrame(pattern_rows),
    }
    validate_pattern_bundle(
        {
            "joint_relation_execution": joint,
            "qty_frequency_exact": qty,
            "order_type_price_reach": reach,
        }
    )
    table_root = root / "tables"
    table_root.mkdir(parents=True, exist_ok=True)
    for name, frame in outputs.items():
        temporary = table_root / f".{name}.parquet.tmp"
        frame.to_parquet(temporary, index=False)
        os.replace(temporary, table_root / f"{name}.parquet")
    return outputs


__all__ = [
    "DAILY_TABLES",
    "commit_day_shard",
    "day_identity",
    "period_for_date",
    "reduce_daily_shards",
    "reusable_day_shard",
    "sha256_file",
    "validate_history_dates",
]
