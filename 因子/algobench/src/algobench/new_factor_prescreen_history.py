"""Daily commit, resume, and reduction contracts for the P0 full-history run."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
from typing import Callable, Mapping, Sequence
from uuid import uuid4

import numpy as np
import pandas as pd
import yaml

from .new_factor_prescreen import (
    ACTUAL_SUMMARY_COLUMNS,
    DAILY_PERSISTENCE_COLUMNS,
    RAW_BIN_COLUMNS,
    TOP_MODE_COLUMNS,
    validate_machine_frame,
)
from .new_factor_prescreen_registry import PrescreenRegistry
from .prescreen_runtime import sha256 as _sha256


FULL_HISTORY_SCHEMA_VERSION = "new-factor-actual-only-prescreen-full-history-v1"
DAY_IDENTITY_SCHEMA_VERSION = "new-factor-prescreen-day-identity-v1"
DAY_COMMIT_SCHEMA_VERSION = "new-factor-prescreen-day-commit-v1"
PERIODS = ("2024", "2025", "2026H1")
EXPECTED_CANDIDATES = ("C1.1", "C1.3", "C1.4", "C3.2", "C3.3", "C7.1")
CORRECTNESS_KEYS = (
    "candidate_inventory",
    "actual_inventory",
    "count_conservation",
    "one_observation_per_order",
    "machine_table_schema",
    "report_traceability",
    "artifact_hashes",
)


class DayShardValidationError(ValueError):
    """Raised when a daily package cannot cross the commit boundary."""


@dataclass(frozen=True)
class FullHistoryConfig:
    source_path: Path
    canonical_hash: str
    study_id: str
    start: str
    end: str
    market: str
    calendar_source: str
    calendar_reference_config: Path
    expected_date_count: int
    expected_period_date_counts: Mapping[str, int]
    registry_path: Path
    single_day_config_path: Path
    single_day_config_hash: str
    analysis_mode: str
    randomization_replicates: int
    candidates: tuple[str, ...]
    periods: tuple[str, ...]
    date_parallelism: int
    retry_attempts_per_date: int
    resume_allowed: bool
    required_daily_artifacts: tuple[str, ...]
    required_final_artifacts: tuple[str, ...]

    def validate_runtime(self, *, authorized: bool, analysis_mode: str) -> None:
        if authorized is not True:
            raise PermissionError("full_history requires explicit human approval")
        if analysis_mode != "actual_only" or analysis_mode != self.analysis_mode:
            raise ValueError("full_history analysis mode must remain actual_only")
        if self.randomization_replicates != 0:
            raise ValueError("full_history randomization_replicates must remain 0")


def _sequence_hash(values: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(str(value) for value in values).encode()).hexdigest()


def _mapping(value: object, *, name: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    return {str(key): item for key, item in value.items()}


def _repo_path(value: object, *, repo_root: Path) -> Path:
    path = Path(str(value)).expanduser()
    return path.resolve() if path.is_absolute() else (repo_root / path).resolve()


def load_full_history_config(
    path: str | Path,
    *,
    registry: PrescreenRegistry,
    performance_config: str | Path,
) -> FullHistoryConfig:
    source = Path(path).expanduser().resolve()
    raw_bytes = source.read_bytes()
    raw = _mapping(yaml.safe_load(raw_bytes), name="full-history config")
    if raw.get("schema_version") != FULL_HISTORY_SCHEMA_VERSION:
        raise ValueError("unsupported full-history config schema")
    repo_root = source.parents[3]
    calendar = _mapping(raw.get("calendar"), name="calendar")
    schedule = _mapping(raw.get("schedule"), name="schedule")
    window = _mapping(raw.get("window"), name="window")
    expected_periods = _mapping(
        calendar.get("expected_period_date_counts"),
        name="calendar.expected_period_date_counts",
    )
    registry_path = _repo_path(raw.get("registry"), repo_root=repo_root)
    workload_path = _repo_path(
        raw.get("single_day_workload_config"), repo_root=repo_root
    )
    supplied_workload = Path(performance_config).expanduser().resolve()
    daily = tuple(str(value) for value in raw.get("required_daily_artifacts", ()))
    final = tuple(str(value) for value in raw.get("required_final_artifacts", ()))
    errors: list[str] = []
    if raw.get("start") != "2024-01-01" or raw.get("end") != "2026-06-30":
        errors.append("date range must remain 2024-01-01 through 2026-06-30")
    if raw.get("market") != "mkt_szse" or registry.market != "mkt_szse":
        errors.append("market must remain mkt_szse")
    if calendar.get("source") != "accepted_doris_l1_trading_calendar":
        errors.append("calendar must use the accepted Doris L1 trading calendar")
    if int(calendar.get("expected_date_count", -1)) != 601:
        errors.append("calendar must contain 601 effective trading dates")
    if {str(key): int(value) for key, value in expected_periods.items()} != {
        "2024": 242,
        "2025": 243,
        "2026H1": 116,
    }:
        errors.append("period date counts must remain 242/243/116")
    if registry_path != registry.source_path:
        errors.append("full-history registry path does not match the loaded registry")
    if workload_path != supplied_workload:
        errors.append("full-history single-day workload config does not match")
    if raw.get("analysis_mode") != "actual_only" or int(
        raw.get("randomization_replicates", -1)
    ) != 0:
        errors.append("full-history workload must remain actual_only with 0 replicates")
    if tuple(str(value) for value in raw.get("required_candidates", ())) != EXPECTED_CANDIDATES:
        errors.append("full-history candidate inventory is not frozen")
    if tuple(str(value) for value in raw.get("periods", ())) != PERIODS:
        errors.append("full-history period inventory is not frozen")
    if window != {"start_inclusive": "09:30:00", "end_exclusive": "09:35:00"}:
        errors.append("full-history evidence window is not frozen")
    if (
        int(schedule.get("date_parallelism", -1)) != 1
        or int(schedule.get("retry_attempts_per_date", -1)) != 1
        or schedule.get("resume_allowed") is not True
        or schedule.get("atomic_daily_publish") is not True
    ):
        errors.append("full-history scheduling and resume contract is not frozen")
    if not daily or not final or any("null" in name.casefold() for name in (*daily, *final)):
        errors.append("full-history artifact inventories are invalid")
    workload = _mapping(
        yaml.safe_load(supplied_workload.read_text(encoding="utf-8")),
        name="single-day workload config",
    )
    if (
        workload.get("analysis_mode") != "actual_only"
        or int(workload.get("randomization_replicates", -1)) != 0
        or _mapping(workload.get("resources"), name="resources").get("replay_workers") != 16
    ):
        errors.append("referenced single-day workload is not the frozen actual-only workload")
    if registry.enabled_candidate_ids != EXPECTED_CANDIDATES:
        errors.append("loaded registry candidate inventory is not frozen")
    if errors:
        raise ValueError("; ".join(errors))
    return FullHistoryConfig(
        source_path=source,
        canonical_hash=hashlib.sha256(raw_bytes).hexdigest(),
        study_id=str(raw["study_id"]),
        start="2024-01-01",
        end="2026-06-30",
        market="mkt_szse",
        calendar_source="accepted_doris_l1_trading_calendar",
        calendar_reference_config=_repo_path(
            calendar.get("reference_config"), repo_root=repo_root
        ),
        expected_date_count=601,
        expected_period_date_counts={
            str(key): int(value) for key, value in expected_periods.items()
        },
        registry_path=registry_path,
        single_day_config_path=workload_path,
        single_day_config_hash=_sha256(workload_path),
        analysis_mode="actual_only",
        randomization_replicates=0,
        candidates=EXPECTED_CANDIDATES,
        periods=PERIODS,
        date_parallelism=1,
        retry_attempts_per_date=1,
        resume_allowed=True,
        required_daily_artifacts=daily,
        required_final_artifacts=final,
    )


def period_for_date(day: str) -> str:
    text = str(day)
    if text.startswith("2024-"):
        return "2024"
    if text.startswith("2025-"):
        return "2025"
    if text.startswith("2026-"):
        return "2026H1"
    raise ValueError(f"date is outside the frozen periods: {day}")


def validate_history_dates(
    dates: Sequence[str],
    config: FullHistoryConfig,
    *,
    parse_dates: bool = True,
) -> tuple[str, ...]:
    normalized = tuple(str(value) for value in dates)
    if len(normalized) != config.expected_date_count:
        raise ValueError(
            f"accepted L1 calendar must contain exactly {config.expected_date_count} dates"
        )
    if len(set(normalized)) != len(normalized) or tuple(sorted(normalized)) != normalized:
        raise ValueError("accepted L1 calendar dates must be unique and sorted")
    counts = {period: sum(period_for_date(day) == period for day in normalized) for period in PERIODS}
    if counts != dict(config.expected_period_date_counts):
        raise ValueError(f"accepted L1 period counts do not match: {counts}")
    if parse_dates:
        parsed = pd.to_datetime(pd.Series(normalized), errors="coerce")
        if parsed.isna().any():
            raise ValueError("accepted L1 calendar contains invalid dates")
        if normalized[0] != "2024-01-02" or normalized[-1] != "2026-06-30":
            raise ValueError("accepted L1 calendar endpoints are not frozen")
        if any(not config.start <= day <= config.end for day in normalized):
            raise ValueError("accepted L1 calendar contains an out-of-range date")
    return normalized


def build_day_identity(
    *,
    revision: str,
    registry_hash: str,
    full_history_config_hash: str,
    single_day_config_hash: str,
    date: str,
    universe_codes: Sequence[str],
    candidates: Sequence[str],
) -> dict[str, object]:
    codes = tuple(str(value) for value in universe_codes)
    if not codes or tuple(sorted(set(codes))) != codes:
        raise ValueError("daily universe codes must be non-empty, unique, and sorted")
    if tuple(str(value) for value in candidates) != EXPECTED_CANDIDATES:
        raise ValueError("daily candidate inventory is not frozen")
    return {
        "schema_version": DAY_IDENTITY_SCHEMA_VERSION,
        "revision": str(revision),
        "registry_hash": str(registry_hash),
        "full_history_config_hash": str(full_history_config_hash),
        "single_day_config_hash": str(single_day_config_hash),
        "date": str(date),
        "period": period_for_date(str(date)),
        "market": "mkt_szse",
        "window": "[09:30:00,09:35:00)",
        "analysis_mode": "actual_only",
        "randomization_replicates": 0,
        "candidates": list(EXPECTED_CANDIDATES),
        "universe_count": len(codes),
        "universe_hash": _sequence_hash(codes),
    }


def verify_sha256sums(path: str | Path) -> bool:
    source = Path(path).expanduser().resolve()
    try:
        lines = source.read_text(encoding="utf-8").splitlines()
        if not lines:
            return False
        for line in lines:
            digest, relative = line.split("  ", 1)
            target = (source.parent.parent / relative).resolve()
            target.relative_to(source.parent.parent.resolve())
            if len(digest) != 64 or not target.is_file() or _sha256(target) != digest:
                return False
    except (OSError, ValueError):
        return False
    return True


def _read_json(path: Path) -> dict[str, object]:
    try:
        return _mapping(json.loads(path.read_text(encoding="utf-8")), name=str(path))
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise DayShardValidationError(f"invalid JSON artifact {path}: {exc}") from exc


def _validate_shape(shape: pd.DataFrame) -> None:
    validate_machine_frame(shape, RAW_BIN_COLUMNS)
    for _, group in shape.groupby(
        ["candidate_id", "date", "period", "stratum"],
        sort=True,
        dropna=False,
    ):
        if (
            group["total"].nunique() != 1
            or int(group["count"].sum()) != int(group["total"].iloc[0])
            or abs(float(group["mass"].sum()) - 1.0) > 1e-9
        ):
            raise DayShardValidationError("daily shape-bin conservation failed")


def _validate_day_package(
    root: Path,
    *,
    identity: Mapping[str, object],
    required_artifacts: Sequence[str],
) -> None:
    missing = [name for name in required_artifacts if not (root / name).is_file()]
    if missing:
        raise DayShardValidationError(f"daily package is incomplete: {missing}")
    forbidden = [
        path
        for path in root.rglob("*")
        if path.is_file()
        and (
            "null_summary" in path.name.casefold()
            or "rank_ic" in path.name.casefold()
            or path.name.casefold().startswith("ic_")
        )
    ]
    if forbidden:
        raise DayShardValidationError(f"daily package contains forbidden artifacts: {forbidden}")
    if not verify_sha256sums(root / "evidence/SHA256SUMS"):
        raise DayShardValidationError("daily evidence/SHA256SUMS verification failed")

    day = str(identity["date"])
    runner = _read_json(root / "performance/runner_result.json")
    correctness = runner.get("correctness")
    if (
        runner.get("schema_version") != "new-factor-prescreen-actual-only-runner-v1"
        or runner.get("status") != "complete"
        or runner.get("analysis_mode") != "actual_only"
        or runner.get("benchmark_date") != day
        or tuple(runner.get("candidates", ())) != EXPECTED_CANDIDATES
        or int(runner.get("randomization_replicates", -1)) != 0
        or int(runner.get("planned_stock_count", -1)) != int(identity["universe_count"])
        or not isinstance(correctness, Mapping)
        or set(correctness) != set(CORRECTNESS_KEYS)
        or not all(correctness.get(key) is True for key in CORRECTNESS_KEYS)
    ):
        raise DayShardValidationError("daily runner result failed the frozen contract")
    quality = _read_json(root / "quality.json")
    if (
        quality.get("date") != day
        or not 0 <= int(quality.get("stock_count", -1)) <= int(identity["universe_count"])
        or int(quality.get("expected_stock_count", -1)) != int(identity["universe_count"])
        or quality.get("expected_codes_hash") != identity["universe_hash"]
        or int(quality.get("duplicate_order_keys", -1)) != 0
        or int(quality.get("off_grid_price_rows", -1)) < 0
        or quality.get("label_access") != "forbidden"
    ):
        raise DayShardValidationError("daily quality or universe identity failed")
    manifest = _read_json(root / "run_manifest.json")
    if (
        manifest.get("date") != day
        or manifest.get("analysis_mode") != "actual_only"
        or int(manifest.get("randomization_replicates", -1)) != 0
    ):
        raise DayShardValidationError("daily run manifest failed the frozen contract")
    result = _read_json(root / "PRESCREEN_RESULT.json")
    result_candidates = result.get("candidates")
    if not isinstance(result_candidates, list) or tuple(
        str(row.get("candidate_id"))
        for row in result_candidates
        if isinstance(row, Mapping)
    ) != EXPECTED_CANDIDATES:
        raise DayShardValidationError("daily result candidate inventory failed")
    statuses = {
        str(row.get("status"))
        for row in result_candidates
        if isinstance(row, Mapping)
    }
    if not statuses.issubset({"diagnostic_only", "not_run"}):
        raise DayShardValidationError("daily result contains a forbidden decision status")

    candidate_summary = pd.read_parquet(root / "candidate_summary.parquet")
    shape = pd.read_parquet(root / "shape_bins.parquet")
    actual = pd.read_parquet(root / "actual_summary.parquet")
    daily = pd.read_parquet(root / "daily_persistence.parquet")
    top = pd.read_parquet(root / "top_modes.parquet")
    if tuple(candidate_summary["candidate_id"].astype(str)) != EXPECTED_CANDIDATES:
        raise DayShardValidationError("daily candidate summary inventory failed")
    for frame in (shape, actual, daily, top):
        if set(frame["candidate_id"].astype(str).unique()) != set(EXPECTED_CANDIDATES):
            raise DayShardValidationError("daily machine table candidate inventory failed")
    _validate_shape(shape)
    validate_machine_frame(actual, ACTUAL_SUMMARY_COLUMNS)
    validate_machine_frame(daily, DAILY_PERSISTENCE_COLUMNS)
    validate_machine_frame(top, TOP_MODE_COLUMNS)
    if set(shape["date"].astype(str)) != {day} or set(daily["date"].astype(str)) != {day}:
        raise DayShardValidationError("daily machine table date identity failed")
    if set(shape["period"].astype(str)) != {period_for_date(day)}:
        raise DayShardValidationError("daily machine table period identity failed")


def _atomic_json(path: Path, value: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _validate_committed_day(
    root: Path,
    *,
    expected_identity: Mapping[str, object],
    required_artifacts: Sequence[str],
    package_validator: Callable | None = None,
) -> dict[str, object]:
    commit = _read_json(root / "day_commit.json")
    if commit.get("schema_version") != DAY_COMMIT_SCHEMA_VERSION:
        raise DayShardValidationError("daily commit schema mismatch")
    if commit.get("identity") != dict(expected_identity):
        raise DayShardValidationError("daily commit identity mismatch")
    if tuple(commit.get("required_artifacts", ())) != tuple(required_artifacts):
        raise DayShardValidationError("daily required artifact inventory mismatch")
    components = commit.get("components")
    if not isinstance(components, list) or len(components) != len(required_artifacts):
        raise DayShardValidationError("daily commit component inventory mismatch")
    if [str(component.get('path', '')) for component in components if isinstance(component, Mapping)] != [
            str(name).replace('\\', '/') for name in required_artifacts]:
        raise DayShardValidationError("daily commit component paths differ from the required inventory")
    for component in components:
        if not isinstance(component, Mapping):
            raise DayShardValidationError("daily commit component is invalid")
        relative = str(component.get("path", ""))
        path = (root / relative).resolve()
        try:
            path.relative_to(root.resolve())
        except ValueError as exc:
            raise DayShardValidationError("daily component escapes the shard") from exc
        if (
            not path.is_file()
            or int(component.get("byte_size", -1)) != path.stat().st_size
            or str(component.get("sha256", "")) != _sha256(path)
        ):
            raise DayShardValidationError(f"daily component hash mismatch: {relative}")
    (package_validator or _validate_day_package)(
        root,
        identity=expected_identity,
        required_artifacts=required_artifacts,
    )
    return commit


def reusable_day_shard(
    root: str | Path,
    *,
    expected_identity: Mapping[str, object],
    required_artifacts: Sequence[str],
    package_validator: Callable | None = None,
) -> bool:
    shard = Path(root).expanduser().resolve()
    if not shard.is_dir():
        return False
    try:
        _validate_committed_day(
            shard,
            expected_identity=expected_identity,
            required_artifacts=required_artifacts,
            package_validator=package_validator,
        )
    except (DayShardValidationError, OSError, ValueError, TypeError):
        return False
    return True


def _archive_path(output_root: Path, *, prefix: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return output_root / "rejected" / f"{prefix}.{stamp}.{uuid4().hex}"


def commit_day_shard(
    *,
    output_root: str | Path,
    identity: Mapping[str, object],
    required_artifacts: Sequence[str],
    build: Callable[[Path], object],
    package_validator: Callable | None = None,
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    day = str(identity.get("date", ""))
    if datetime.strptime(day, '%Y-%m-%d').strftime('%Y-%m-%d') != day:
        raise ValueError('daily identity requires a canonical ISO date')
    target = root / "daily" / f"date={day}"
    if reusable_day_shard(
        target,
        expected_identity=identity,
        required_artifacts=required_artifacts,
        package_validator=package_validator,
    ):
        commit = _read_json(target / "day_commit.json")
        return {**commit, "resume_used": True}
    if target.exists():
        archive = _archive_path(root, prefix=f"date={day}")
        archive.parent.mkdir(parents=True, exist_ok=True)
        os.replace(target, archive)

    staging_parent = root / ".staging"
    staging_parent.mkdir(parents=True, exist_ok=True)
    staging = staging_parent / f"date={day}.{uuid4().hex}"
    try:
        build(staging)
        if not staging.is_dir():
            raise DayShardValidationError("daily builder did not create a staging directory")
        (package_validator or _validate_day_package)(
            staging,
            identity=identity,
            required_artifacts=required_artifacts,
        )
        components = [
            {
                "path": str(name).replace("\\", "/"),
                "byte_size": int((staging / name).stat().st_size),
                "sha256": _sha256(staging / name),
            }
            for name in required_artifacts
        ]
        commit_id = hashlib.sha256(
            json.dumps(
                {"identity": dict(identity), "components": components},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        commit = {
            "schema_version": DAY_COMMIT_SCHEMA_VERSION,
            "commit_id": commit_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "identity": dict(identity),
            "required_artifacts": list(required_artifacts),
            "components": components,
        }
        _atomic_json(staging / "day_commit.json", commit)
        _validate_committed_day(
            staging,
            expected_identity=identity,
            required_artifacts=required_artifacts,
            package_validator=package_validator,
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, target)
        return {**commit, "resume_used": False}
    except BaseException:
        if staging.exists():
            archive = _archive_path(root, prefix=f"incomplete-date={day}")
            archive.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(staging, archive)
            except OSError:
                shutil.rmtree(staging, ignore_errors=True)
        raise


def _atomic_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, path)


def reduce_daily_shards(
    *,
    output_root: str | Path,
    dates: Sequence[str],
    candidates: Sequence[str],
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    selected_dates = tuple(str(value) for value in dates)
    candidate_ids = tuple(str(value) for value in candidates)
    if not selected_dates or len(set(selected_dates)) != len(selected_dates):
        raise ValueError("full-history reduction dates must be non-empty and unique")
    if candidate_ids != EXPECTED_CANDIDATES:
        raise ValueError("full-history reduction candidate inventory is not frozen")
    tables: dict[str, list[pd.DataFrame]] = {
        "candidate_summary": [],
        "shape_bins": [],
        "daily_persistence": [],
        "stage_metrics": [],
    }
    for day in selected_dates:
        shard = root / "daily" / f"date={day}"
        if not shard.is_dir() or not (shard / "day_commit.json").is_file():
            raise FileNotFoundError(f"missing committed full-history day: {day}")
        tables["candidate_summary"].append(
            pd.read_parquet(shard / "candidate_summary.parquet").assign(date=day)
        )
        tables["shape_bins"].append(pd.read_parquet(shard / "shape_bins.parquet"))
        tables["daily_persistence"].append(
            pd.read_parquet(shard / "daily_persistence.parquet")
        )
        tables["stage_metrics"].append(
            pd.read_parquet(shard / "performance/stage_metrics.parquet").assign(date=day)
        )

    daily_shape = pd.concat(tables["shape_bins"], ignore_index=True)
    shape = (
        daily_shape.groupby(
            ["candidate_id", "period", "stratum", "coordinate"],
            sort=True,
            as_index=False,
            dropna=False,
        )[["count", "total"]]
        .sum()
    )
    shape.insert(1, "date", "full_history")
    shape["mass"] = np.divide(
        shape["count"].to_numpy(dtype=float),
        shape["total"].to_numpy(dtype=float),
        out=np.zeros(len(shape), dtype=float),
        where=shape["total"].to_numpy(dtype=float) != 0,
    )
    shape = shape.loc[:, RAW_BIN_COLUMNS]
    _validate_shape(shape)

    actual = (
        shape.groupby(["candidate_id", "coordinate"], sort=True, as_index=False)["count"]
        .sum()
        .rename(columns={"count": "actual"})
    )
    totals = actual.groupby("candidate_id")["actual"].transform("sum")
    actual["actual_mass"] = np.divide(
        actual["actual"].to_numpy(dtype=float),
        totals.to_numpy(dtype=float),
        out=np.zeros(len(actual), dtype=float),
        where=totals.to_numpy(dtype=float) != 0,
    )
    actual["rank"] = actual.groupby("candidate_id")["actual"].rank(
        method="first", ascending=False
    ).astype(np.int64)
    actual = actual.loc[:, ACTUAL_SUMMARY_COLUMNS]

    persistence = pd.concat(tables["daily_persistence"], ignore_index=True)
    validate_machine_frame(persistence, DAILY_PERSISTENCE_COLUMNS)
    if persistence.duplicated(["candidate_id", "date", "coordinate"]).any():
        raise ValueError("daily persistence contains duplicate candidate/date/coordinate keys")

    summaries = pd.concat(tables["candidate_summary"], ignore_index=True)
    summary_rows: list[dict[str, object]] = []
    for candidate_id in candidate_ids:
        selected = summaries.loc[summaries["candidate_id"].astype(str).eq(candidate_id)]
        if len(selected) != len(selected_dates):
            raise ValueError(f"candidate summary date coverage failed: {candidate_id}")
        eligible = pd.to_numeric(selected["eligible_count"]).astype(np.int64)
        coverage = pd.to_numeric(selected["coverage"]).astype(float)
        row: dict[str, object] = {
            "candidate_id": candidate_id,
            "status": "diagnostic_only",
            "data_path": str(selected["data_path"].iloc[0]),
            "eligible_count": int(eligible.sum()),
            "coverage": float(np.average(coverage, weights=eligible)) if eligible.sum() else 0.0,
            "analysis_mode": "actual_only",
        }
        for period in PERIODS:
            mask = selected["date"].map(period_for_date).eq(period)
            period_eligible = eligible.loc[mask]
            row[f"eligible_count_{period}"] = int(period_eligible.sum())
            row[f"coverage_{period}"] = (
                float(np.average(coverage.loc[mask], weights=period_eligible))
                if period_eligible.sum()
                else 0.0
            )
        summary_rows.append(row)
    candidate_summary = pd.DataFrame(summary_rows)

    top_rows: list[pd.DataFrame] = []
    for candidate_id, group in actual.groupby("candidate_id", sort=True):
        selected = group.sort_values(["actual", "coordinate"], ascending=[False, True]).head(10).copy()
        selected["rank"] = np.arange(1, len(selected) + 1, dtype=np.int64)
        coverage = float(
            candidate_summary.loc[
                candidate_summary["candidate_id"].eq(candidate_id), "coverage"
            ].iloc[0]
        )
        period_presence = (
            shape.loc[shape["candidate_id"].eq(candidate_id)]
            .groupby("coordinate")["period"]
            .nunique()
        )
        selected["coverage"] = coverage
        selected["cross_period_direction"] = selected["coordinate"].map(
            lambda coordinate: f"observed_{int(period_presence.get(coordinate, 0))}_of_3_periods"
        )
        top_rows.append(selected.loc[:, TOP_MODE_COLUMNS])
    top = pd.concat(top_rows, ignore_index=True)

    stage_daily = pd.concat(tables["stage_metrics"], ignore_index=True)
    stage = (
        stage_daily.groupby(["stage_id", "status"], sort=False, as_index=False)
        .agg(
            wall_seconds=("wall_seconds", "sum"),
            cpu_seconds=("cpu_seconds", "sum"),
            peak_rss_bytes=("peak_rss_bytes", "max"),
            read_bytes=("read_bytes", "sum"),
            write_bytes=("write_bytes", "sum"),
            input_rows=("input_rows", "sum"),
            output_rows=("output_rows", "sum"),
        )
    )
    stage["throughput_rows_per_second"] = np.divide(
        stage["output_rows"].to_numpy(dtype=float),
        stage["wall_seconds"].to_numpy(dtype=float),
        out=np.zeros(len(stage), dtype=float),
        where=stage["wall_seconds"].to_numpy(dtype=float) != 0,
    )

    _atomic_parquet(candidate_summary, root / "candidate_summary.parquet")
    _atomic_parquet(shape, root / "shape_bins.parquet")
    _atomic_parquet(actual, root / "actual_summary.parquet")
    _atomic_parquet(persistence, root / "daily_persistence.parquet")
    _atomic_parquet(top, root / "top_modes.parquet")
    _atomic_parquet(stage, root / "performance/stage_metrics.parquet")
    count_conservation = int(actual["actual"].sum()) == int(shape["count"].sum())
    return {
        "date_count": len(selected_dates),
        "period_date_counts": {
            period: sum(period_for_date(day) == period for day in selected_dates)
            for period in PERIODS
        },
        "count_conservation": count_conservation,
        "actual_count": int(actual["actual"].sum()),
        "daily_persistence_rows": len(persistence),
    }


__all__ = [
    "DAY_COMMIT_SCHEMA_VERSION",
    "DAY_IDENTITY_SCHEMA_VERSION",
    "DayShardValidationError",
    "FullHistoryConfig",
    "build_day_identity",
    "commit_day_shard",
    "load_full_history_config",
    "period_for_date",
    "reduce_daily_shards",
    "reusable_day_shard",
    "validate_history_dates",
    "verify_sha256sums",
]
