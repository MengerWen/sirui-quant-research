#!/usr/bin/env python3
"""Run resumable daily Open5m real-data calibration statistics."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from functools import partial
import hashlib
import importlib.util
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import MappingProxyType
from typing import Mapping, NamedTuple, Sequence

import yaml


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return Path(configured).resolve() if configured else Path(__file__).resolve().parents[1]


REPO_ROOT = _repo_root()
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_calibration_statistics import (  # noqa: E402
    DailyCalibrationStatistics,
    STATISTICS_SCHEMA_VERSION,
)
from algobench.formal_calibration_scratch import (  # noqa: E402
    STAGE_A_SCHEMA_VERSION,
    ScorerCodebook,
    reduce_stage_b,
    write_stage_a_day_pack,
)
from algobench.formal_consensus import (  # noqa: E402
    FORMAL_FAMILY_GROUPS,
    FORMAL_SCORER_MEMBER_ORDER,
)
from algobench.formal_response_templates import (  # noqa: E402
    RESPONSE_REGISTRY_HASH,
    prewarm_response_factor_bank_kernel,
)
from algobench.ml.artifacts import atomic_write_json  # noqa: E402


PERIOD_START = date(2024, 1, 2)
PERIOD_END = date(2026, 6, 30)
RESUME_IDENTITY_FIELDS = (
    "date",
    "universe_hash",
    "input_fingerprints",
    "calculation_contract_hash",
    "config_hash",
    "kernel_bundle_hash",
    "scorer_member_set_hash",
    "statistics_schema_version",
    "stage_a_schema_version",
    "stage_a_manifest_hash",
    "marginal_cdf_hash",
)
STAGE_A_DONE_STATUSES = frozenset({"done", "success"})
STAGE_A_NO_EVIDENCE_STATUS = "no_evidence"


class DailyArtifactPaths(NamedTuple):
    shard_path: Path
    receipt_path: Path


def _contains_synthetic(value: object) -> bool:
    if isinstance(value, Mapping):
        return any(
            (
                str(key).lower().startswith(("synthetic", "fixture", "mock"))
                and child not in (False, 0, None, "false", "disabled", "none")
            )
            or _contains_synthetic(child)
            for key, child in value.items()
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(_contains_synthetic(child) for child in value)
    return isinstance(value, str) and value.strip().lower() in {
        "synthetic",
        "fixture",
        "mock",
        "generated",
    }


def validate_run_contract(
    *,
    start_date: str,
    end_date: str,
    output_root: Path,
    scratch_root: Path,
    requested_revision: str,
    actual_revision: str,
    config: Mapping[str, object],
) -> None:
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if start > end:
        raise ValueError("calibration period is reversed")
    if start < PERIOD_START or end > PERIOD_END:
        raise ValueError("calibration period is outside the frozen 2024-01-02..2026-06-30 range")
    if requested_revision != actual_revision:
        raise ValueError("requested revision differs from the checked-out revision")
    output = output_root.expanduser().resolve()
    scratch = scratch_root.expanduser().resolve()
    if output == scratch:
        raise ValueError("output and scratch roots must be distinct")
    if "formal-results" in {part.lower() for part in output.parts}:
        raise ValueError("formal-results cannot be used as a calibration output root")
    if _contains_synthetic(config):
        raise ValueError("synthetic, fixture, or mock calibration modes are forbidden")
    input_policy = config.get("input_policy")
    if not isinstance(input_policy, Mapping) or input_policy.get("labels_and_returns") != "forbidden":
        raise ValueError("calibration config must forbid labels and returns")


def resume_identity(
    shard: DailyCalibrationStatistics,
    *,
    stage_identity: Mapping[str, object] | None = None,
) -> dict[str, object]:
    result = {
        "date": shard.date,
        "universe_hash": shard.universe_hash,
        "input_fingerprints": dict(shard.input_fingerprints),
        "calculation_contract_hash": shard.calculation_contract_hash,
        "config_hash": shard.config_hash,
        "kernel_bundle_hash": shard.kernel_bundle_hash,
        "scorer_member_set_hash": shard.scorer_member_set_hash,
        "statistics_schema_version": shard.schema_version,
    }
    if stage_identity is not None:
        result.update(
            {
                field: stage_identity[field]
                for field in (
                    "stage_a_schema_version",
                    "stage_a_manifest_hash",
                    "marginal_cdf_hash",
                )
            }
        )
    return result


def daily_artifact_paths(output_root: Path, day: str) -> DailyArtifactPaths:
    root = output_root / "daily" / f"date={day}"
    return DailyArtifactPaths(root / "statistics.json", root / "receipt.json")


def partition_stage_a_tasks(
    tasks: Sequence[object],
    *,
    expected_codes_by_date: Mapping[str, Sequence[str]],
) -> tuple[dict[str, list[object]], dict[str, tuple[str, ...]]]:
    expected = {
        str(day): tuple(str(code).zfill(6) for code in codes)
        for day, codes in expected_codes_by_date.items()
    }
    available: dict[str, list[object]] = {day: [] for day in expected}
    no_evidence: dict[str, list[str]] = {day: [] for day in expected}
    seen: set[tuple[str, str]] = set()
    failures: list[str] = []
    for task in tasks:
        day = str(getattr(task, "date"))
        code = str(getattr(task, "code")).zfill(6)
        key = (day, code)
        if day not in expected or code not in expected[day]:
            raise ValueError(f"unexpected Stage A scheduler task: {day}/{code}")
        if key in seen:
            raise ValueError(f"duplicate Stage A scheduler task: {day}/{code}")
        seen.add(key)
        status = str(getattr(task, "status"))
        if status in STAGE_A_DONE_STATUSES:
            available[day].append(task)
        elif status == STAGE_A_NO_EVIDENCE_STATUS:
            no_evidence[day].append(code)
        else:
            failures.append(
                f"{day}/{code}: {getattr(task, 'error', status)}"
            )
    if failures:
        raise RuntimeError("Stage A failed: " + "; ".join(failures[:10]))
    for day, codes in expected.items():
        observed = sorted(
            [str(getattr(task, "code")).zfill(6) for task in available[day]]
            + no_evidence[day]
        )
        if observed != sorted(codes):
            raise ValueError(f"Stage A stock-day coverage mismatch for {day}")
    return available, {
        day: tuple(sorted(codes)) for day, codes in no_evidence.items()
    }


def _validate_shard(shard: DailyCalibrationStatistics) -> None:
    if shard.schema_version != STATISTICS_SCHEMA_VERSION:
        raise ValueError("daily statistics shard has an invalid schema")
    if not shard.distributions:
        raise ValueError("daily statistics shard has no distributions")
    if int(shard.coverage.get("stock_days", 0)) <= 0:
        raise ValueError("daily statistics shard has no covered stock-days")
    if int(shard.coverage.get("return_labels_read", 0)) != 0:
        raise ValueError("daily statistics shard reports reading return labels")
    shard.canonical_sha256()


def commit_daily_shard(
    shard: DailyCalibrationStatistics,
    *,
    output_root: Path,
    scratch_root: Path,
    stage_identity: Mapping[str, object] | None = None,
) -> DailyArtifactPaths:
    _validate_shard(shard)
    paths = daily_artifact_paths(output_root, shard.date)
    temporary = scratch_root / "daily" / f"date={shard.date}" / "statistics.pending.json"
    temporary.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(temporary, shard.to_artifact())
    restored = DailyCalibrationStatistics.from_artifact(
        json.loads(temporary.read_text(encoding="utf-8"))
    )
    _validate_shard(restored)
    if restored.canonical_sha256() != shard.canonical_sha256():
        raise ValueError("scratch shard canonical hash changed during serialization")
    paths.shard_path.parent.mkdir(parents=True, exist_ok=True)
    os.replace(temporary, paths.shard_path)
    receipt = {
        "schema_version": "open5m-real-data-calibration-receipt-v1",
        **resume_identity(restored, stage_identity=stage_identity),
        "source_business_revision": restored.business_revision,
        "shard_sha256": restored.canonical_sha256(),
    }
    atomic_write_json(paths.receipt_path, receipt)
    return paths


def load_reusable_shard(
    shard_path: Path,
    receipt_path: Path,
    *,
    expected_identity: Mapping[str, object],
) -> DailyCalibrationStatistics | None:
    if not shard_path.is_file() or not receipt_path.is_file():
        return None
    try:
        shard = DailyCalibrationStatistics.from_artifact(
            json.loads(shard_path.read_text(encoding="utf-8"))
        )
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        _validate_shard(shard)
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return None
    if receipt.get("schema_version") != "open5m-real-data-calibration-receipt-v1":
        return None
    if receipt.get("shard_sha256") != shard.canonical_sha256():
        return None
    actual_identity = resume_identity(shard)
    shard_fields = tuple(field for field in RESUME_IDENTITY_FIELDS if field in actual_identity)
    if any(actual_identity.get(field) != expected_identity.get(field) for field in shard_fields):
        return None
    if any(receipt.get(field) != expected_identity.get(field) for field in RESUME_IDENTITY_FIELDS):
        return None
    return shard


def _git_revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()


def _load_config(path: Path) -> dict[str, object]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("calibration config must be a mapping")
    return payload


def _calendar_days(start: str, end: str) -> tuple[str, ...]:
    current = date.fromisoformat(start)
    finish = date.fromisoformat(end)
    result: list[str] = []
    while current <= finish:
        if current.weekday() < 5:
            result.append(current.isoformat())
        current += timedelta(days=1)
    return tuple(result)


def _sha256_json(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_progress(path: Path, **payload: object) -> None:
    atomic_write_json(
        path,
        {
            "schema_version": "open5m-real-data-calibration-progress-v1",
            "updated_unix_seconds": time.time(),
            **payload,
        },
    )


def audit_scratch_files(
    scratch_root: Path,
    *,
    manifests: Sequence[object],
) -> dict[str, object]:
    """Fail closed when scratch contains a file outside the run manifests."""

    root = scratch_root.expanduser().resolve()
    registered = {
        (root / name).resolve()
        for name in (
            "scheduler_manifest.jsonl",
            ".scheduler_manifest.jsonl.lock",
            "scheduler_manifest.failures.jsonl",
            ".scheduler_manifest.failures.jsonl.lock",
            "scheduler_progress.jsonl",
            ".scheduler_progress.jsonl.lock",
        )
    }
    for manifest in manifests:
        manifest_path = Path(getattr(manifest, "path")).expanduser().resolve()
        payload = getattr(manifest, "payload")
        registered.add(manifest_path)
        registered.add(Path(str(payload["fragment_path"])).expanduser().resolve())
        primitive_path = str(payload.get("primitive_sample_path", "")).strip()
        if primitive_path:
            registered.add(Path(primitive_path).expanduser().resolve())
        marginal_path = str(payload.get("marginal_histogram_path", "")).strip()
        if marginal_path:
            registered.add(Path(marginal_path).expanduser().resolve())

    def require_inside(path: Path) -> None:
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"registered scratch path escapes the run root: {path}") from exc

    for path in registered:
        require_inside(path)
    observed = {path.resolve() for path in root.rglob("*") if path.is_file()}
    for path in observed:
        require_inside(path)
    orphans = sorted(observed.difference(registered))
    if orphans:
        rendered = ", ".join(str(path.relative_to(root)) for path in orphans[:10])
        raise ValueError(f"unregistered scratch files detected: {rendered}")
    missing = sorted(path for path in registered if not path.is_file())
    # Scheduler writes only the success or failure manifest. Missing scheduler
    # bookkeeping paths are allowed; every data fragment remains mandatory.
    required = {
        path
        for path in registered
        if path.name
        not in {
            "scheduler_manifest.jsonl",
            ".scheduler_manifest.jsonl.lock",
            "scheduler_manifest.failures.jsonl",
            ".scheduler_manifest.failures.jsonl.lock",
            "scheduler_progress.jsonl",
            ".scheduler_progress.jsonl.lock",
        }
    }
    missing_required = sorted(required.difference(observed))
    if missing_required:
        rendered = ", ".join(
            str(path.relative_to(root)) for path in missing_required[:10]
        )
        raise ValueError(f"registered scratch files are missing: {rendered}")
    rows = [
        {
            "path": str(path.relative_to(root)),
            "bytes": path.stat().st_size,
        }
        for path in sorted(observed)
    ]
    return {
        "schema_version": "open5m-calibration-scratch-inventory-v1",
        "scratch_root": str(root),
        "file_count": len(rows),
        "total_bytes": sum(int(row["bytes"]) for row in rows),
        "unregistered_files": [],
        "missing_optional_scheduler_files": [
            str(path.relative_to(root)) for path in missing
        ],
        "files": rows,
    }


def _load_builder_module():
    path = REPO_ROOT / "scripts" / "build_open5m_real_data_calibration_result.py"
    spec = importlib.util.spec_from_file_location("open5m_calibration_builder_runtime", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load calibration result builder")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_real_calibration(args: argparse.Namespace, config: Mapping[str, object]) -> None:
    from algobench.config import load_config
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_panel import (
        FORMAL_L2_COLUMNS_BY_TABLE,
        FORMAL_L2_TABLE_PARALLELISM,
    )
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.formal_real_data_calibration import CalibrationStageAConsumer
    from algobench.formal_reference import load_formal_dates, load_formal_universe
    from algobench.paths import ensure_reuse_paths

    started = time.perf_counter()
    cfg = load_config(args.config)
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from snapshot.query_plan import QueryPlan
    from snapshot.scheduler import DailyScheduler, SchedulerSettings

    requested_dates = tuple(
        load_formal_dates(
            cfg, start_date=args.start_date, end_date=args.end_date
        )
    )
    if not requested_dates:
        raise ValueError("calibration range contains no accepted trading dates")
    universe = load_formal_universe(cfg, requested_dates).copy()
    universe["date"] = universe["date"].astype(str)
    universe["code"] = universe["code"].astype(str).str.zfill(6)
    expected_codes_by_date = {
        day: tuple(
            sorted(universe.loc[universe["date"].eq(day), "code"].unique())
        )
        for day in requested_dates
    }
    if any(not values for values in expected_codes_by_date.values()):
        raise ValueError("calibration universe has an empty trading date")

    calibration_cfg = config.get("real_data_calibration")
    if not isinstance(calibration_cfg, Mapping):
        raise ValueError("config is missing real_data_calibration")
    preregister_path = (args.config.parent / str(calibration_cfg["preregister"])).resolve()
    output_env = os.environ.get("SIRUI_OUTPUT_ROOT", "").strip()
    frozen_text = str(calibration_cfg["frozen_parameters"])
    if "${SIRUI_OUTPUT_ROOT}" in frozen_text:
        if not output_env:
            raise ValueError("SIRUI_OUTPUT_ROOT is required for frozen parameters")
        frozen_text = frozen_text.replace("${SIRUI_OUTPUT_ROOT}", output_env)
    frozen_parameters_path = Path(frozen_text).expanduser().resolve()
    if not frozen_parameters_path.is_file():
        raise ValueError(f"frozen scorer parameters are missing: {frozen_parameters_path}")
    count_registry = load_count_proxy_registry(preregister_path)
    if tuple(count_registry.scorers) != FORMAL_SCORER_MEMBER_ORDER:
        raise ValueError("calibration registry does not expose the final scorer order")
    codebook = ScorerCodebook(args.histogram_bins, FORMAL_SCORER_MEMBER_ORDER)
    config_hash = _sha256_json(config)
    universe_hash = _sha256_json(
        universe.sort_values(["date", "code"], kind="mergesort").to_dict("records")
    )
    scorer_member_set_hash = _sha256_json(list(FORMAL_SCORER_MEMBER_ORDER))
    kernel_path = (
        REPO_ROOT
        / "因子"
        / "algobench"
        / "configs"
        / "formal_kernel_calibration_open5m_2024_2026q2_v1.yaml"
    )
    kernel_bundle_hash = hashlib.sha256(kernel_path.read_bytes()).hexdigest()
    calculation_contract_hash = _sha256_json(
        {
            "schema_version": "open5m-real-data-calculation-contract-v2",
            "stage_a": codebook.identity,
            "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
            "response_registry_hash": RESPONSE_REGISTRY_HASH,
            "family_groups": {
                family_id: [
                    {"id": group.group_id, "members": list(group.members)}
                    for group in FORMAL_FAMILY_GROUPS[family_id]
                ]
                for family_id in "LPCR"
            },
            "tail_threshold": float(calibration_cfg["tail_threshold"]),
            "weighting_contract": calibration_cfg["weighting_contract"],
        }
    )
    identity = {
        "business_revision": args.revision,
        "calculation_contract_hash": calculation_contract_hash,
        "config_hash": config_hash,
        "universe_hash": universe_hash,
        "kernel_bundle_hash": kernel_bundle_hash,
        "scorer_member_set_hash": scorer_member_set_hash,
        "return_labels_read": False,
        "synthetic_data_used": False,
    }
    args.output_root.mkdir(parents=True, exist_ok=True)
    args.scratch_root.mkdir(parents=True, exist_ok=True)
    _write_progress(
        args.progress_path,
        phase="stage_a_start",
        dates=list(requested_dates),
        stock_days=sum(len(value) for value in expected_codes_by_date.values()),
    )
    plans = [
        QueryPlan.create(
            day,
            expected_codes_by_date[day],
            data_time_upper_bound=(
                f"{day} {calibration_cfg['evidence_end_exclusive']}"
            ),
            columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
            table_parallelism=FORMAL_L2_TABLE_PARALLELISM,
        )
        for day in requested_dates
    ]
    resources = calibration_cfg["resource"]
    settings = SchedulerSettings.from_env(
        extract_workers=int(resources["extract_workers"]),
        compute_workers=int(resources["compute_workers"]),
        compute_queue_depth=int(resources["compute_queue_depth"]),
        parser_threads_per_stream=int(resources["parser_threads_per_stream"]),
        materialized_day_limit=int(resources["materialized_day_limit"]),
        worker_internal_threads=int(resources["worker_internal_threads"]),
    )
    scheduler_kwargs: dict[str, object] = {}
    if os.name == "posix":
        prewarm_response_factor_bank_kernel()
        scheduler_kwargs["compute_executor_factory"] = partial(
            ProcessPoolExecutor,
            mp_context=multiprocessing.get_context("fork"),
        )
    scheduler = DailyScheduler(settings, **scheduler_kwargs)
    evaluation_specs_path = (
        REPO_ROOT
        / "因子"
        / "algobench"
        / "configs"
        / "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    )
    window_spec = load_formal_evaluation_specs(
        evaluation_specs_path
    ).factor_windows["open5m_v1"]
    scheduler.register(
        "open5m_real_data_calibration_stage_a",
        CalibrationStageAConsumer(
            cfg=cfg,
            engine_output_root=cfg.output_root,
            scratch_root=args.scratch_root,
            preregister_path=preregister_path,
            frozen_parameters_path=frozen_parameters_path,
            codebook=codebook,
            identity=identity,
            window_spec=window_spec,
        ),
    )
    hot_progress_root = (
        Path(tempfile.gettempdir()).resolve()
        / "sirui-open5m-calibration-progress"
        / hashlib.sha256(
            f"{args.output_root.resolve()}\0{args.scratch_root.resolve()}".encode()
        ).hexdigest()[:16]
    )
    hot_progress_path = hot_progress_root / "scheduler_progress.jsonl"
    hot_progress_root.mkdir(parents=True, exist_ok=False)
    scheduler_run = scheduler.run(
        plans,
        manifest_path=args.scratch_root / "scheduler_manifest.jsonl",
        progress_path=args.scratch_root / "scheduler_progress.jsonl",
        progress_hot_path=hot_progress_path,
        progress_checkpoint_interval_seconds=300.0,
    )
    if hot_progress_path.exists() or hot_progress_path.with_name(
        f".{hot_progress_path.name}.lock"
    ).exists():
        raise RuntimeError("scheduler did not finalize its hot progress file")
    hot_progress_root.rmdir()
    available_tasks_by_date, no_evidence_codes_by_date = partition_stage_a_tasks(
        scheduler_run.tasks,
        expected_codes_by_date=expected_codes_by_date,
    )
    manifests_by_date: dict[str, list[object]] = {
        day: [] for day in requested_dates
    }
    payloads_by_date: dict[str, list[Mapping[str, object]]] = {
        day: [] for day in requested_dates
    }
    for day in requested_dates:
        day_tasks = available_tasks_by_date[day]
        encoded = []
        for task in day_tasks:
            if not isinstance(task.payload, Mapping):
                raise ValueError("Stage A scheduler payload is missing")
            encoded.append(task.payload["encoded_stage_a"])
            payloads_by_date[day].append(task.payload)
        if encoded:
            manifests_by_date[day].extend(
                write_stage_a_day_pack(
                    args.scratch_root
                    / "stage_a"
                    / f"date={day}"
                    / "scorer-code.parquet",
                    date=day,
                    stocks=encoded,
                    codebook=codebook,
                )
            )
    for day in requested_dates:
        if not manifests_by_date[day]:
            raise ValueError(f"Stage A date has no real order evidence: {day}")
    stage_a_seconds = time.perf_counter() - started
    _write_progress(
        args.progress_path,
        phase="stage_b_start",
        stage_a_seconds=stage_a_seconds,
    )
    stage_b_started = time.perf_counter()
    reduction = reduce_stage_b(
        {day: tuple(manifests_by_date[day]) for day in requested_dates},
        scorer_codebook=codebook,
        family_groups=FORMAL_FAMILY_GROUPS,
        scratch_root=args.scratch_root,
        identity=identity,
        tail_threshold=float(calibration_cfg["tail_threshold"]),
    )
    stage_b_seconds = time.perf_counter() - stage_b_started
    for day in requested_dates:
        rows = payloads_by_date[day]
        input_fingerprint = _sha256_json(
            {
                "available": {
                    str(row["code"]): row["rows"]
                    for row in sorted(rows, key=lambda value: str(value["code"]))
                },
                "no_evidence_codes": list(no_evidence_codes_by_date[day]),
            }
        )
        coverage = {
            "stock_days": len(expected_codes_by_date[day]),
            "evidence_stock_days": len(rows),
            "no_evidence_stock_days": len(no_evidence_codes_by_date[day]),
            "orders": sum(int(row["rows"]["scored_order"]) for row in rows),
            "raw_orders": sum(int(row["rows"]["order"]) for row in rows),
            "trades": sum(int(row["rows"]["trade"]) for row in rows),
            "cancels": sum(int(row["rows"]["cancel"]) for row in rows),
            "return_labels_read": 0,
            "synthetic_data_used": 0,
        }
        shard = DailyCalibrationStatistics(
            schema_version=STATISTICS_SCHEMA_VERSION,
            business_revision=args.revision,
            calculation_contract_hash=calculation_contract_hash,
            config_hash=config_hash,
            date=day,
            universe_hash=universe_hash,
            input_fingerprints=MappingProxyType({"real_l2_rows": input_fingerprint}),
            scorer_member_set_hash=scorer_member_set_hash,
            kernel_bundle_hash=kernel_bundle_hash,
            distributions=MappingProxyType(dict(reduction.daily_distributions[day])),
            tail_moments=MappingProxyType(dict(reduction.daily_tail_moments[day])),
            coverage=MappingProxyType(coverage),
            fallback_counts=MappingProxyType({}),
            right_censored_counts=MappingProxyType({"f40": 0}),
            stage_telemetry=MappingProxyType(
                {
                    "source_read_and_stage_a_seconds": stage_a_seconds,
                    "stage_b_seconds": stage_b_seconds,
                    "worker_cpu_seconds": sum(float(row["worker_seconds"]) for row in rows),
                    "event_replay_seconds": sum(float(row["event_seconds"]) for row in rows),
                    "serialize_seconds": sum(float(row["serialization_seconds"]) for row in rows),
                }
            ),
        )
        commit_daily_shard(
            shard,
            output_root=args.output_root,
            scratch_root=args.scratch_root,
            stage_identity={
                "stage_a_schema_version": STAGE_A_SCHEMA_VERSION,
                "stage_a_manifest_hash": reduction.stage_a_manifest_hash,
                "marginal_cdf_hash": reduction.marginal_cdf_hash,
            },
        )
    scratch_inventory = audit_scratch_files(
        args.scratch_root,
        manifests=(
            *(
                manifest
                for day in requested_dates
                for manifest in manifests_by_date[day]
            ),
            *(
                manifest
                for day in requested_dates
                for manifest in reduction.group_manifests_by_date[day]
            ),
            *(
                manifest
                for day in requested_dates
                for manifest in reduction.family_manifests_by_date[day]
            ),
        ),
    )
    atomic_write_json(args.output_root / "scratch_inventory.json", scratch_inventory)
    _write_progress(
        args.progress_path,
        phase="result_build",
        stage_a_seconds=stage_a_seconds,
        stage_b_seconds=stage_b_seconds,
    )
    builder = _load_builder_module()
    builder.build_result(
        output_root=args.output_root,
        expected_dates=requested_dates,
        calibration_status="candidate",
    )
    total_seconds = time.perf_counter() - started
    atomic_write_json(
        args.output_root / "run_summary.json",
        {
            "schema_version": "open5m-real-data-calibration-run-summary-v1",
            "status": "complete",
            "business_revision": args.revision,
            "dates": list(requested_dates),
            "stock_days": sum(len(value) for value in expected_codes_by_date.values()),
            "evidence_stock_days": sum(
                len(value) for value in payloads_by_date.values()
            ),
            "no_evidence_stock_days": sum(
                len(value) for value in no_evidence_codes_by_date.values()
            ),
            "stage_a_seconds": stage_a_seconds,
            "stage_b_seconds": stage_b_seconds,
            "business_command_wall_seconds": total_seconds,
            "single_day_wall_limit_seconds": 60.0,
            "single_day_wall_pass": len(requested_dates) == 1 and total_seconds <= 60.0,
            "stage_a_manifest_hash": reduction.stage_a_manifest_hash,
            "marginal_cdf_hash": reduction.marginal_cdf_hash,
            "family_cdf_hash": reduction.family_cdf_hash,
            "return_labels_read": False,
            "synthetic_data_used": False,
        },
    )
    _write_progress(
        args.progress_path,
        phase="complete",
        business_command_wall_seconds=total_seconds,
    )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--start-date", required=True)
    parser.add_argument("--end-date", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--histogram-bins", type=int, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    config = _load_config(args.config)
    validate_run_contract(
        start_date=args.start_date,
        end_date=args.end_date,
        output_root=args.output_root,
        scratch_root=args.scratch_root,
        requested_revision=args.revision,
        actual_revision=_git_revision(),
        config=config,
    )
    if args.histogram_bins < 2 or args.histogram_bins > 65_536:
        raise ValueError("--histogram-bins must be in [2, 65536]")
    _run_real_calibration(args, config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
