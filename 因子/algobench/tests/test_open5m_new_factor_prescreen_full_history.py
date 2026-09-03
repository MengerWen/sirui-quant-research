from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from algobench.new_factor_prescreen_history import (
    DAY_COMMIT_SCHEMA_VERSION,
    DayShardValidationError,
    build_day_identity,
    commit_day_shard,
    load_full_history_config,
    period_for_date,
    reduce_daily_shards,
    reusable_day_shard,
    validate_history_dates,
    verify_sha256sums,
)
from algobench.new_factor_prescreen_registry import load_prescreen_registry
from run_open5m_new_factor_prescreen import _process_io, _process_pool_context_name


REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG = (
    REPO_ROOT
    / "因子/algobench/configs/intraday_open5m_new_factor_prescreen_full_history_v1.yaml"
)
PERFORMANCE_CONFIG = (
    REPO_ROOT
    / "因子/algobench/configs/intraday_open5m_new_factor_prescreen_single_day_performance_v1.yaml"
)
REGISTRY = REPO_ROOT / "PLAN/factor_preregister_intraday_open5m_new_factor_prescreen_v1.yaml"
CANDIDATES = ("C1.1", "C1.3", "C1.4", "C3.2", "C3.3", "C7.1")


def test_full_history_day_uses_forkserver_without_changing_single_day() -> None:
    assert _process_pool_context_name("full_history_day", platform_name="posix") == "forkserver"
    assert _process_pool_context_name("single_day", platform_name="posix") == "fork"
    with pytest.raises(RuntimeError, match="requires Linux workers"):
        _process_pool_context_name("full_history_day", platform_name="nt")


def test_process_io_always_returns_integer_counters() -> None:
    read_bytes, write_bytes = _process_io()
    assert isinstance(read_bytes, int)
    assert isinstance(write_bytes, int)
    assert read_bytes >= 0
    assert write_bytes >= 0


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _config():
    return load_full_history_config(
        CONFIG,
        registry=load_prescreen_registry(REGISTRY),
        performance_config=PERFORMANCE_CONFIG,
    )


def _identity(day: str = "2024-01-02") -> dict[str, object]:
    return build_day_identity(
        revision="a" * 40,
        registry_hash="b" * 64,
        full_history_config_hash="c" * 64,
        single_day_config_hash="d" * 64,
        date=day,
        universe_codes=("000001", "300001"),
        candidates=CANDIDATES,
    )


def _write_day_package(
    root: Path,
    day: str,
    *,
    off_grid_price_rows: int = 0,
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    period = period_for_date(day)
    rows = []
    actual = []
    persistence = []
    top = []
    candidates = []
    for candidate_position, candidate_id in enumerate(CANDIDATES, start=1):
        count = candidate_position
        rows.append(
            {
                "candidate_id": candidate_id,
                "date": day,
                "period": period,
                "stratum": "all",
                "coordinate": "x",
                "count": count,
                "total": count,
                "mass": 1.0,
            }
        )
        actual.append(
            {
                "candidate_id": candidate_id,
                "coordinate": "x",
                "actual": count,
                "actual_mass": 1.0,
                "rank": 1,
            }
        )
        persistence.append(
            {
                "candidate_id": candidate_id,
                "date": day,
                "coordinate": "x",
                "actual_mass": 1.0,
            }
        )
        top.append(
            {
                "candidate_id": candidate_id,
                "rank": 1,
                "coordinate": "x",
                "actual": count,
                "actual_mass": 1.0,
                "coverage": 1.0,
                "cross_period_direction": "single_day_only",
            }
        )
        candidates.append(
            {
                "candidate_id": candidate_id,
                "status": "not_run",
                "data_path": "test",
                "eligible_count": count,
                "coverage": 1.0,
                "analysis_mode": "actual_only",
            }
        )
    pd.DataFrame(candidates).to_parquet(root / "candidate_summary.parquet", index=False)
    pd.DataFrame(rows).to_parquet(root / "shape_bins.parquet", index=False)
    pd.DataFrame(actual).to_parquet(root / "actual_summary.parquet", index=False)
    pd.DataFrame(persistence).to_parquet(root / "daily_persistence.parquet", index=False)
    pd.DataFrame(top).to_parquet(root / "top_modes.parquet", index=False)
    (root / "performance").mkdir()
    pd.DataFrame(
        [
            {
                "stage_id": "l2_query_extract",
                "status": "success",
                "wall_seconds": 1.0,
                "cpu_seconds": 2.0,
                "peak_rss_bytes": 3,
                "read_bytes": 4,
                "write_bytes": 5,
                "input_rows": 0,
                "output_rows": 10,
                "throughput_rows_per_second": 10.0,
            }
        ]
    ).to_parquet(root / "performance/stage_metrics.parquet", index=False)
    correctness = {
        "candidate_inventory": True,
        "actual_inventory": True,
        "count_conservation": True,
        "one_observation_per_order": True,
        "machine_table_schema": True,
        "report_traceability": True,
        "artifact_hashes": True,
    }
    (root / "performance/runner_result.json").write_text(
        json.dumps(
            {
                "schema_version": "new-factor-prescreen-actual-only-runner-v1",
                "status": "complete",
                "analysis_mode": "actual_only",
                "benchmark_date": day,
                "candidates": list(CANDIDATES),
                "randomization_replicates": 0,
                "planned_stock_count": 2,
                "correctness": correctness,
                "l2_queries_per_table": {"order": 2, "trade": 2, "cancel": 1},
            }
        ),
        encoding="utf-8",
    )
    (root / "quality.json").write_text(
        json.dumps(
            {
                "date": day,
                "stock_count": 2,
                "expected_stock_count": 2,
                "expected_codes_hash": hashlib.sha256(b"000001\n300001").hexdigest(),
                "order_messages": 10,
                "prestate_rows": 10,
                "lifecycle_orders": 2,
                "duplicate_order_keys": 0,
                "off_grid_price_rows": off_grid_price_rows,
                "geometry": {"eligible_orders": 2, "decidable_orders": 2},
                "label_access": "forbidden",
            }
        ),
        encoding="utf-8",
    )
    (root / "run_manifest.json").write_text(
        json.dumps({"date": day, "analysis_mode": "actual_only", "randomization_replicates": 0}),
        encoding="utf-8",
    )
    (root / "PRESCREEN_RESULT.json").write_text(
        json.dumps(
            {
                "schema_version": "new-factor-mechanism-prescreen-actual-only-result-v1",
                "workflow_status": "single_day_gate_pending",
                "full_history_authorized": False,
                "date": day,
                "candidates": [
                    {"candidate_id": value, "status": "not_run"}
                    for value in CANDIDATES
                ],
            }
        ),
        encoding="utf-8",
    )
    (root / "mechanism_prescreen.html").write_text("<html>fixture</html>", encoding="utf-8")
    (root / "evidence").mkdir()
    evidence_targets = [
        "run_manifest.json",
        "quality.json",
        "candidate_summary.parquet",
        "shape_bins.parquet",
        "actual_summary.parquet",
        "daily_persistence.parquet",
        "top_modes.parquet",
        "PRESCREEN_RESULT.json",
        "mechanism_prescreen.html",
        "performance/stage_metrics.parquet",
    ]
    (root / "evidence/SHA256SUMS").write_text(
        "".join(f"{_sha256(root / name)}  {name}\n" for name in evidence_targets),
        encoding="utf-8",
    )


def test_full_history_contract_is_fixed_and_cannot_override_actual_only() -> None:
    config = _config()

    assert config.start == "2024-01-01"
    assert config.end == "2026-06-30"
    assert config.market == "mkt_szse"
    assert config.analysis_mode == "actual_only"
    assert config.randomization_replicates == 0
    assert config.date_parallelism == 1
    assert config.resume_allowed is True
    assert config.candidates == CANDIDATES


def test_full_history_authorization_fails_closed_and_accepts_explicit_true() -> None:
    config = _config()
    with pytest.raises(PermissionError, match="explicit human approval"):
        config.validate_runtime(authorized=False, analysis_mode="actual_only")
    with pytest.raises(ValueError, match="actual_only"):
        config.validate_runtime(authorized=True, analysis_mode="research_nulls")
    config.validate_runtime(authorized=True, analysis_mode="actual_only")


def test_calendar_requires_601_dates_and_frozen_period_counts() -> None:
    dates = tuple(
        [f"2024-01-{value:02d}" for value in range(2, 32)]
        + [f"2024-02-{value:02d}" for value in range(1, 30)]
    )
    with pytest.raises(ValueError, match="601"):
        validate_history_dates(dates, _config())

    synthetic = tuple(
        [f"2024-X{value:03d}" for value in range(242)]
        + [f"2025-X{value:03d}" for value in range(243)]
        + [f"2026-X{value:03d}" for value in range(116)]
    )
    assert validate_history_dates(synthetic, _config(), parse_dates=False) == synthetic


@pytest.mark.parametrize(
    "field,replacement",
    [
        ("revision", "e" * 40),
        ("registry_hash", "e" * 64),
        ("full_history_config_hash", "e" * 64),
        ("single_day_config_hash", "e" * 64),
        ("schema_version", "wrong-schema"),
        ("universe_hash", "e" * 64),
    ],
)
def test_resume_rejects_any_identity_drift(
    tmp_path: Path, field: str, replacement: str
) -> None:
    day = "2024-01-02"
    root = tmp_path / "run"
    identity = _identity(day)
    commit_day_shard(
        output_root=root,
        identity=identity,
        required_artifacts=_config().required_daily_artifacts,
        build=lambda staging: _write_day_package(staging, day),
    )
    changed = dict(identity)
    changed[field] = replacement

    assert reusable_day_shard(
        root / "daily" / f"date={day}",
        expected_identity=changed,
        required_artifacts=_config().required_daily_artifacts,
    ) is False


def test_day_publish_is_atomic_and_full_history_shard_preserves_single_day_bytes(
    tmp_path: Path,
) -> None:
    day = "2024-01-02"
    root = tmp_path / "run"
    direct = tmp_path / "direct"
    _write_day_package(direct, day)
    expected_hashes = {
        name: _sha256(direct / name)
        for name in (
            "quality.json",
            "candidate_summary.parquet",
            "shape_bins.parquet",
            "actual_summary.parquet",
            "daily_persistence.parquet",
            "top_modes.parquet",
            "PRESCREEN_RESULT.json",
            "mechanism_prescreen.html",
        )
    }

    receipt = commit_day_shard(
        output_root=root,
        identity=_identity(day),
        required_artifacts=_config().required_daily_artifacts,
        build=lambda staging: _write_day_package(staging, day),
    )

    shard = root / "daily" / f"date={day}"
    assert receipt["schema_version"] == DAY_COMMIT_SCHEMA_VERSION
    assert {_sha256(shard / name) for name in expected_hashes} == set(expected_hashes.values())
    assert {name: _sha256(shard / name) for name in expected_hashes} == expected_hashes

    failed_root = tmp_path / "failed"
    with pytest.raises(RuntimeError, match="synthetic failure"):
        commit_day_shard(
            output_root=failed_root,
            identity=_identity(day),
            required_artifacts=_config().required_daily_artifacts,
            build=lambda staging: (_write_day_package(staging, day), (_ for _ in ()).throw(RuntimeError("synthetic failure"))),
        )
    assert not (failed_root / "daily" / f"date={day}").exists()


def test_day_publish_preserves_nonzero_off_grid_diagnostic(tmp_path: Path) -> None:
    day = "2024-06-27"
    root = tmp_path / "run"

    commit_day_shard(
        output_root=root,
        identity=_identity(day),
        required_artifacts=_config().required_daily_artifacts,
        build=lambda staging: _write_day_package(
            staging,
            day,
            off_grid_price_rows=1,
        ),
    )

    quality = json.loads(
        (root / "daily" / f"date={day}" / "quality.json").read_text()
    )
    assert quality["off_grid_price_rows"] == 1


def test_valid_shard_resumes_and_corrupt_shard_is_recomputed(tmp_path: Path) -> None:
    day = "2024-01-02"
    root = tmp_path / "run"
    identity = _identity(day)
    calls = 0

    def build(staging: Path) -> None:
        nonlocal calls
        calls += 1
        _write_day_package(staging, day)

    first = commit_day_shard(
        output_root=root,
        identity=identity,
        required_artifacts=_config().required_daily_artifacts,
        build=build,
    )
    second = commit_day_shard(
        output_root=root,
        identity=identity,
        required_artifacts=_config().required_daily_artifacts,
        build=build,
    )
    assert calls == 1
    assert first["commit_id"] == second["commit_id"]
    assert second["resume_used"] is True

    (root / "daily" / f"date={day}" / "shape_bins.parquet").write_bytes(b"corrupt")
    third = commit_day_shard(
        output_root=root,
        identity=identity,
        required_artifacts=_config().required_daily_artifacts,
        build=build,
    )
    assert calls == 2
    assert third["resume_used"] is False
    assert any((root / "rejected").iterdir())


def test_full_period_reduction_conserves_counts_periods_and_artifacts(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run"
    dates = ("2024-01-02", "2025-01-02", "2026-01-05")
    for day in dates:
        commit_day_shard(
            output_root=root,
            identity=_identity(day),
            required_artifacts=_config().required_daily_artifacts,
            build=lambda staging, selected=day: _write_day_package(staging, selected),
        )

    outputs = reduce_daily_shards(
        output_root=root,
        dates=dates,
        candidates=CANDIDATES,
    )

    shape = pd.read_parquet(root / "shape_bins.parquet")
    actual = pd.read_parquet(root / "actual_summary.parquet")
    persistence = pd.read_parquet(root / "daily_persistence.parquet")
    assert set(shape["period"]) == {"2024", "2025", "2026H1"}
    assert len(persistence["date"].unique()) == 3
    assert int(actual["actual"].sum()) == int(shape["count"].sum())
    assert outputs["date_count"] == 3
    assert outputs["count_conservation"] is True
    for name in (
        "candidate_summary.parquet",
        "shape_bins.parquet",
        "actual_summary.parquet",
        "daily_persistence.parquet",
        "top_modes.parquet",
        "performance/stage_metrics.parquet",
    ):
        assert (root / name).is_file()


def test_sha256_verification_rejects_damage_and_no_forbidden_artifacts(tmp_path: Path) -> None:
    day = "2024-01-02"
    root = tmp_path / "run"
    commit_day_shard(
        output_root=root,
        identity=_identity(day),
        required_artifacts=_config().required_daily_artifacts,
        build=lambda staging: _write_day_package(staging, day),
    )
    sums = root / "daily" / f"date={day}" / "evidence/SHA256SUMS"
    assert verify_sha256sums(sums)
    assert not list(root.rglob("null_summary.parquet"))
    assert not [path for path in root.rglob("*") if path.is_file() and "rank_ic" in path.name.casefold()]
    (root / "daily" / f"date={day}" / "quality.json").write_text("{}", encoding="utf-8")
    assert not verify_sha256sums(sums)


def test_invalid_package_never_publishes(tmp_path: Path) -> None:
    with pytest.raises(DayShardValidationError):
        commit_day_shard(
            output_root=tmp_path / "run",
            identity=_identity(),
            required_artifacts=_config().required_daily_artifacts,
            build=lambda staging: staging.mkdir(parents=True, exist_ok=True),
        )
