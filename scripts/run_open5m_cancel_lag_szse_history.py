#!/usr/bin/env python3
"""Run the frozen 2024-through-2026Q2 SZSE cancel-lag study."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
for source in (
    REPO_ROOT / "因子" / "algobench" / "src",
    REPO_ROOT / "因子" / "lowlat" / "src",
    REPO_ROOT / "lv2_snapshot_workspace" / "src",
):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from algobench.cancel_lag_distribution import (  # noqa: E402
    QUALITY_FIELDS,
    SZSE_HISTORY_STUDY_ID,
    aggregate_cancel_lag_days,
    completed_cancel_lag_dates,
    finalize_cancel_lag_day,
    load_cancel_lag_calendar,
    load_cancel_lag_study_config,
    load_cancel_lag_universe,
)
from algobench.cancel_lag_fast import (  # noqa: E402
    FastCancelLagDay,
    build_fast_task_records,
    reduce_cancel_lag_day_in_doris,
)


STUDY_START = "2024-01-02"
STUDY_END = "2026-06-30"
REUSE_START = "2026-01-05"
EXPECTED_DATE_COUNT = 601
EXPECTED_COMPUTED_DATE_COUNT = 485
EXPECTED_REUSED_DATE_COUNT = 116
DEFAULT_REFERENCE_ROOT = Path("/home/wenjie/hdd-store/outputs/sirui/algobench")
DEFAULT_REUSE_SOURCE_ROOT = Path(
    "/home/wenjie/hdd-store/outputs/sirui/open5m-cancel-lag/"
    "open5m_cancel_lag_20260105_20260630_20260820T011241Z_55a72509"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument(
        "--reference-root",
        type=Path,
        default=Path(
            os.environ.get("SIRUI_REFERENCE_ALGOBENCH_ROOT", DEFAULT_REFERENCE_ROOT)
        ),
    )
    parser.add_argument(
        "--reuse-source-root",
        type=Path,
        default=Path(
            os.environ.get(
                "SIRUI_CANCEL_LAG_REUSE_ROOT", DEFAULT_REUSE_SOURCE_ROOT
            )
        ),
    )
    return parser


def load_history_dates(reference_root: str | Path) -> tuple[str, ...]:
    dates = load_cancel_lag_calendar(
        reference_root, start=STUDY_START, end=STUDY_END
    )
    year_counts = {
        year: sum(day.startswith(year) for day in dates)
        for year in ("2024", "2025", "2026")
    }
    if (
        len(dates) != EXPECTED_DATE_COUNT
        or dates[0] != STUDY_START
        or dates[-1] != STUDY_END
        or year_counts != {"2024": 242, "2025": 243, "2026": 116}
    ):
        raise ValueError(
            "accepted L1 calendar must contain 242/243/116 dates for 2024/2025/2026H1"
        )
    return dates


def load_reuse_contract(config_path: str | Path) -> dict[str, str]:
    raw = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    reuse = raw.get("reuse") if isinstance(raw, dict) else None
    required = {
        "market",
        "start",
        "end",
        "source_study_id",
        "source_config_sha256",
        "source_dates_sha256",
        "source_business_revision",
    }
    if not isinstance(reuse, dict) or set(reuse) != required:
        raise ValueError("SZSE history config must freeze the complete reuse contract")
    normalized = {key: str(value) for key, value in reuse.items()}
    if (
        normalized["market"] != "szse"
        or normalized["start"] != REUSE_START
        or normalized["end"] != STUDY_END
    ):
        raise ValueError("reuse contract must cover SZSE 2026H1")
    return normalized


def verify_reuse_source(
    source_root: str | Path,
    *,
    reuse_contract: Mapping[str, str],
    reuse_dates: Sequence[str],
) -> dict[str, object]:
    root = Path(source_root).expanduser().resolve()
    result_path = root / "OPEN5M_CANCEL_LAG_RESULT.json"
    manifest_path = root / "RESEARCH_MANIFEST.json"
    result = _read_json(result_path)
    manifest = _read_json(manifest_path)
    source_config_path = Path(str(manifest.get("config_path", ""))).expanduser()
    source_study_id = ""
    source_config_hash = ""
    if source_config_path.is_file():
        source_config_hash = _sha256_file(source_config_path)
        source_config = yaml.safe_load(source_config_path.read_text(encoding="utf-8"))
        if isinstance(source_config, dict):
            source_study_id = str(source_config.get("study_id", ""))
    expected_dates = tuple(str(day) for day in manifest.get("accepted_dates", ()))
    checks = {
        "result_status": result.get("status") == "complete",
        "source_study_id": source_study_id == reuse_contract["source_study_id"],
        "source_config_file": source_config_hash
        == reuse_contract["source_config_sha256"],
        "source_config_hash": result.get("config_hash")
        == reuse_contract["source_config_sha256"],
        "source_dates_hash": result.get("date_hash")
        == reuse_contract["source_dates_sha256"],
        "source_business_revision": result.get("business_revision")
        == reuse_contract["source_business_revision"],
        "source_dates": expected_dates == tuple(reuse_dates),
        "source_count": int(result.get("completed_date_count", -1))
        == EXPECTED_REUSED_DATE_COUNT,
        "guard": int(result.get("guard_exit_code", -1)) == 0,
        "oom": int(result.get("oom_kill_count", -1)) == 0,
    }
    failed = sorted(name for name, passed in checks.items() if not passed)
    if failed:
        raise ValueError(f"reuse source failed frozen gates: {failed}")
    committed = completed_cancel_lag_dates(
        root, config_hash=reuse_contract["source_config_sha256"]
    )
    if committed != tuple(reuse_dates):
        raise ValueError("reuse source daily manifests do not match 2026H1 dates")
    return {
        "source_root": str(root),
        "source_result_sha256": _sha256_file(result_path),
        "source_manifest_sha256": _sha256_file(manifest_path),
        "source_run_id": str(result.get("run_id", root.name)),
        "source_config_sha256": reuse_contract["source_config_sha256"],
        "source_dates_sha256": reuse_contract["source_dates_sha256"],
        "source_business_revision": reuse_contract["source_business_revision"],
    }


def build_research_manifest(
    *,
    config_path: Path,
    config_hash: str,
    dates: Sequence[str],
    universe: pd.DataFrame,
    reuse_contract: Mapping[str, str],
    reuse_evidence: Mapping[str, object],
    execute: bool,
) -> dict[str, object]:
    universe_rows = [
        f"{row.date}|{row.market}|{row.code}"
        for row in universe.itertuples(index=False)
    ]
    return {
        "schema_version": "open5m-cancel-lag-szse-history-run-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": "execute" if execute else "manifest_only",
        "study_id": SZSE_HISTORY_STUDY_ID,
        "engine": "fast_doris",
        "markets": ["szse"],
        "start": STUDY_START,
        "end": STUDY_END,
        "selected_date_count": len(dates),
        "accepted_dates": list(dates),
        "accepted_dates_sha256": _sequence_hash(dates),
        "year_date_counts": {
            year: sum(day.startswith(year) for day in dates)
            for year in ("2024", "2025", "2026")
        },
        "config_path": str(config_path.resolve()),
        "config_sha256": config_hash,
        "universe_sha256": _sequence_hash(universe_rows),
        "stock_day_counts": {"szse": len(universe)},
        "daily_universe_counts": {
            day: int(universe["date"].eq(day).sum()) for day in dates
        },
        "computed_dates": [day for day in dates if day < REUSE_START],
        "reused_dates": [day for day in dates if day >= REUSE_START],
        "reuse_contract": dict(reuse_contract),
        "reuse_evidence": dict(reuse_evidence),
        "query_contract": {
            "read_only": True,
            "market": "szse",
            "data_time_start_inclusive": "09:30:00",
            "data_time_end_exclusive": "09:35:00",
            "raw_rows_persisted": False,
        },
    }


def import_reused_dates(
    source_root: str | Path,
    output_root: str | Path,
    *,
    dates: Sequence[str],
    universe: pd.DataFrame,
    target_config_hash: str,
    reuse_evidence: Mapping[str, object],
) -> tuple[str, ...]:
    source = Path(source_root).expanduser().resolve()
    target = Path(output_root).expanduser().resolve()
    imported: list[str] = []
    for day in dates:
        target_manifest = target / "daily/manifests" / f"date={day}.json"
        if target_manifest.is_file():
            continue
        frame = pd.read_parquet(
            source / "daily" / "market=szse" / f"date={day}.parquet"
        )
        histogram = _dense_histogram(frame, day=day)
        quality_frame = pd.read_parquet(
            source / "quality" / "daily" / f"date={day}.parquet"
        )
        selected = quality_frame.loc[quality_frame["market"].eq("szse")]
        if len(selected) != 1:
            raise ValueError(f"reuse quality must have one SZSE row: {day}")
        quality = selected.iloc[0].to_dict()
        _validate_quality(quality, histogram=histogram, day=day)
        codes = tuple(
            universe.loc[universe["date"].eq(day), "code"].astype(str)
        )
        result = FastCancelLagDay(
            date=day,
            histograms=MappingProxyType({"szse": histogram}),
            qualities=MappingProxyType(
                {"szse": MappingProxyType(dict(quality))}
            ),
            input_rows_by_market=MappingProxyType({"szse": 0}),
            elapsed_seconds=0.0,
            stdout_bytes=0,
            result_rows=len(frame),
        )
        records = build_fast_task_records(
            result,
            codes,
            config_hash=target_config_hash,
            markets=("szse",),
        )
        source_daily_manifest = (
            source / "daily/manifests" / f"date={day}.json"
        )
        finalize_cancel_lag_day(
            day,
            records,
            output_root=target,
            config_hash=target_config_hash,
            markets=("szse",),
            provenance={
                "mode": "reused",
                "source_run_id": reuse_evidence["source_run_id"],
                "source_daily_manifest_sha256": _sha256_file(
                    source_daily_manifest
                ),
            },
        )
        imported.append(day)
    return tuple(imported)


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    config = load_cancel_lag_study_config(args.config)
    if config.study_id != SZSE_HISTORY_STUDY_ID or config.markets != ("szse",):
        raise ValueError("runner requires the frozen SZSE history config")
    if args.start != STUDY_START or args.end != STUDY_END:
        raise ValueError("CLI bounds must match 2024-01-02 through 2026-06-30")
    dates = load_history_dates(args.reference_root)
    reuse_dates = tuple(day for day in dates if day >= REUSE_START)
    computed_dates = tuple(day for day in dates if day < REUSE_START)
    if (
        len(reuse_dates) != EXPECTED_REUSED_DATE_COUNT
        or len(computed_dates) != EXPECTED_COMPUTED_DATE_COUNT
    ):
        raise ValueError("history split must be 485 computed and 116 reused dates")
    universe = load_cancel_lag_universe(args.reference_root, dates)
    universe = universe.loc[universe["market"].eq("szse")].reset_index(drop=True)
    if universe.empty or not universe["code"].astype(str).str.match(r"[03]\d{5}").all():
        raise ValueError("history universe must contain only SZSE ordinary A shares")
    reuse_contract = load_reuse_contract(args.config)
    reuse_evidence = verify_reuse_source(
        args.reuse_source_root,
        reuse_contract=reuse_contract,
        reuse_dates=reuse_dates,
    )
    manifest = build_research_manifest(
        config_path=Path(args.config),
        config_hash=config.config_hash,
        dates=dates,
        universe=universe,
        reuse_contract=reuse_contract,
        reuse_evidence=reuse_evidence,
        execute=args.execute,
    )
    output_root = Path(args.output_root).expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    _publish_or_validate_manifest(output_root / "RESEARCH_MANIFEST.json", manifest)
    if not args.execute:
        print(json.dumps({"status": "manifest_only", "manifest": manifest}))
        return 0

    imported = import_reused_dates(
        args.reuse_source_root,
        output_root,
        dates=reuse_dates,
        universe=universe,
        target_config_hash=config.config_hash,
        reuse_evidence=reuse_evidence,
    )
    completed = set(
        completed_cancel_lag_dates(output_root, config_hash=config.config_hash)
    )
    _write_progress(args.progress_path, completed, dates)
    performance_path = output_root / "performance/fast_doris_daily.jsonl"
    telemetry_path = output_root / "performance/query_telemetry.jsonl"
    for day in computed_dates:
        if day in completed:
            continue
        codes = tuple(
            universe.loc[universe["date"].eq(day), "code"].astype(str)
        )
        result = reduce_cancel_lag_day_in_doris(day, codes)
        records = build_fast_task_records(
            result,
            codes,
            config_hash=config.config_hash,
            markets=("szse",),
        )
        finalize_cancel_lag_day(
            day,
            records,
            output_root=output_root,
            config_hash=config.config_hash,
            markets=("szse",),
            provenance={"mode": "computed", "engine": "fast_doris"},
        )
        completed.add(day)
        _append_jsonl(
            performance_path,
            {
                "schema_version": "open5m-cancel-lag-fast-doris-v1",
                "date": day,
                "market": "szse",
                "code_count": len(codes),
                "elapsed_seconds": result.elapsed_seconds,
                "stdout_bytes": result.stdout_bytes,
                "result_rows": result.result_rows,
                "input_rows": result.input_rows_by_market["szse"],
            },
        )
        for table in ("order", "trade", "cancel"):
            _append_jsonl(
                telemetry_path,
                {"date": day, "market": "szse", "table": table, "query_count": 1},
            )
        _write_progress(args.progress_path, completed, dates)
    if completed != set(dates):
        missing = sorted(set(dates) - completed)
        raise RuntimeError(f"run ended without committed dates: {missing[:10]}")
    aggregate_cancel_lag_days(
        output_root, expected_dates=dates, markets=("szse",)
    )
    _atomic_write_json(
        output_root / "BUSINESS_RUN_COMPLETE.json",
        {
            "schema_version": "open5m-cancel-lag-szse-history-business-v1",
            "status": "complete",
            "completed_date_count": len(completed),
            "computed_date_count": len(computed_dates),
            "reused_date_count": len(reuse_dates),
            "newly_imported_date_count": len(imported),
            "wall_seconds": time.perf_counter() - started,
            "completed_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    return 0


def _dense_histogram(frame: pd.DataFrame, *, day: str) -> np.ndarray:
    required = {"date", "market", "lag_bin_ms", "cancel_message_count"}
    if set(frame.columns) != required or (
        not frame.empty
        and (
            not frame["date"].astype(str).eq(day).all()
            or not frame["market"].astype(str).eq("szse").all()
        )
    ):
        raise ValueError(f"invalid reused SZSE histogram identity: {day}")
    bins = frame["lag_bin_ms"].to_numpy(dtype=np.int64)
    counts = frame["cancel_message_count"].to_numpy(dtype=np.int64)
    if (
        np.any(counts < 0)
        or np.any(bins < 0)
        or np.any(bins >= 300_000)
        or np.any(bins % 10)
        or len(np.unique(bins)) != len(bins)
    ):
        raise ValueError(f"invalid reused SZSE histogram grid: {day}")
    dense = np.zeros(30_000, dtype=np.int64)
    dense[bins // 10] = counts
    return dense


def _validate_quality(
    quality: Mapping[str, object], *, histogram: np.ndarray, day: str
) -> None:
    if str(quality.get("date")) != day or quality.get("status") != "complete":
        raise ValueError(f"invalid reused SZSE quality identity: {day}")
    failures = sum(
        int(quality.get(field, 0))
        for field in (
            "negative_lag_count",
            "off_10ms_grid_count",
            "lag_ge_300s_count",
            "duplicate_order_id_count",
            "orphan_cancel_count",
        )
    )
    if failures or int(histogram.sum()) != int(
        quality.get("matched_cancel_messages", -1)
    ):
        raise ValueError(f"reused SZSE quality gates failed: {day}")
    missing = sorted(set(QUALITY_FIELDS) - set(quality))
    if missing:
        raise ValueError(f"reused SZSE quality fields missing: {missing}")


def _publish_or_validate_manifest(path: Path, payload: Mapping[str, object]) -> None:
    if path.is_file():
        existing = _read_json(path)
        mutable = {"created_at", "mode"}
        left = {key: value for key, value in existing.items() if key not in mutable}
        right = {key: value for key, value in payload.items() if key not in mutable}
        if left != right:
            raise ValueError("existing research manifest differs from frozen contract")
        return
    _atomic_write_json(path, payload)


def _write_progress(
    path: str | Path, completed: set[str], expected: Sequence[str]
) -> None:
    _atomic_write_json(
        Path(path).expanduser().resolve(),
        {
            "schema_version": "open5m-cancel-lag-szse-history-progress-v1",
            "completed_date_count": len(completed),
            "expected_date_count": len(expected),
            "completed_dates": sorted(completed),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )


def _append_jsonl(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(dict(payload), ensure_ascii=False, sort_keys=True) + "\n")


def _read_json(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _sequence_hash(values: Sequence[str]) -> str:
    return hashlib.sha256(("\n".join(values) + "\n").encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
