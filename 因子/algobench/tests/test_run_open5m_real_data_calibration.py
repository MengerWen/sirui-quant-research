from __future__ import annotations

from dataclasses import replace
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from algobench.formal_calibration_statistics import (
    STATISTICS_SCHEMA_VERSION,
    build_daily_calibration_statistics,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/run_open5m_real_data_calibration.py"


def _load():
    spec = importlib.util.spec_from_file_location("real_calibration_runner", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _shard(date: str = "2026-01-02"):
    return build_daily_calibration_statistics(
        schema_version=STATISTICS_SCHEMA_VERSION,
        business_revision="a" * 40,
        calculation_contract_hash="b" * 64,
        config_hash="c" * 64,
        date=date,
        universe_hash="d" * 64,
        input_fingerprints={"panel": "e" * 64},
        scorer_member_set_hash="f" * 64,
        kernel_bundle_hash="1" * 64,
        distributions={"metric": ([0.0, 1.0], [0.5, 0.5])},
        tail_moments={},
        coverage={"stock_days": 1, "orders": 2},
        fallback_counts={},
        right_censored_counts={},
        stage_telemetry={"statistics_seconds": 0.01},
    )


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        ("2024-01-01", "2024-01-02", "outside"),
        ("2026-06-30", "2026-07-01", "outside"),
        ("2026-01-03", "2026-01-02", "reversed"),
    ],
)
def test_run_contract_rejects_invalid_period(start: str, end: str, message: str) -> None:
    runner = _load()
    with pytest.raises(ValueError, match=message):
        runner.validate_run_contract(
            start_date=start,
            end_date=end,
            output_root=Path("output"),
            scratch_root=Path("scratch"),
            requested_revision="a" * 40,
            actual_revision="a" * 40,
            config={"input_policy": {"labels_and_returns": "forbidden"}},
        )


def test_run_contract_fails_closed_on_identity_paths_or_synthetic_mode(tmp_path: Path) -> None:
    runner = _load()
    common = {
        "start_date": "2026-01-02",
        "end_date": "2026-01-02",
        "requested_revision": "a" * 40,
        "actual_revision": "a" * 40,
        "config": {"input_policy": {"labels_and_returns": "forbidden"}},
    }
    with pytest.raises(ValueError, match="revision"):
        runner.validate_run_contract(
            **{**common, "requested_revision": "2" * 40},
            output_root=tmp_path / "out",
            scratch_root=tmp_path / "scratch",
        )
    with pytest.raises(ValueError, match="distinct"):
        runner.validate_run_contract(
            **common, output_root=tmp_path / "same", scratch_root=tmp_path / "same"
        )
    with pytest.raises(ValueError, match="formal-results"):
        runner.validate_run_contract(
            **common,
            output_root=tmp_path / "formal-results" / "run",
            scratch_root=tmp_path / "scratch",
        )
    with pytest.raises(ValueError, match="synthetic"):
        runner.validate_run_contract(
            **{**common, "config": {"mode": "synthetic"}},
            output_root=tmp_path / "out",
            scratch_root=tmp_path / "scratch",
        )
    runner.validate_run_contract(
        **{
            **common,
            "config": {
                "input_policy": {"labels_and_returns": "forbidden"},
                "synthetic_data_used": False,
            },
        },
        output_root=tmp_path / "out",
        scratch_root=tmp_path / "scratch",
    )
    with pytest.raises(ValueError, match="synthetic"):
        runner.validate_run_contract(
            **{
                **common,
                "config": {
                    "input_policy": {"labels_and_returns": "forbidden"},
                    "synthetic_data_used": True,
                },
            },
            output_root=tmp_path / "out",
            scratch_root=tmp_path / "scratch",
        )


def test_stage_a_task_partition_conserves_evidence_and_no_evidence() -> None:
    runner = _load()
    tasks = (
        SimpleNamespace(
            date="2026-04-22",
            code="000001",
            status="done",
            error="",
        ),
        SimpleNamespace(
            date="2026-04-22",
            code="000002",
            status="no_evidence",
            error="",
        ),
    )

    available, no_evidence = runner.partition_stage_a_tasks(
        tasks,
        expected_codes_by_date={"2026-04-22": ("000001", "000002")},
    )

    assert available["2026-04-22"] == [tasks[0]]
    assert no_evidence["2026-04-22"] == ("000002",)

    failed = SimpleNamespace(
        date="2026-04-22",
        code="000001",
        status="failed",
        error="boom",
    )
    with pytest.raises(RuntimeError, match="Stage A failed"):
        runner.partition_stage_a_tasks(
            (failed,),
            expected_codes_by_date={"2026-04-22": ("000001",)},
        )


def test_shard_is_committed_before_receipt_and_reuse_checks_full_identity(
    tmp_path: Path,
) -> None:
    runner = _load()
    shard = _shard()
    output = tmp_path / "output"
    scratch = tmp_path / "scratch"

    stage_identity = {
        "stage_a_schema_version": "open5m-calibration-scorer-code-v1",
        "stage_a_manifest_hash": "2" * 64,
        "marginal_cdf_hash": "3" * 64,
    }
    paths = runner.commit_daily_shard(
        shard,
        output_root=output,
        scratch_root=scratch,
        stage_identity=stage_identity,
    )

    assert paths.shard_path.is_file()
    assert paths.receipt_path.is_file()
    receipt = json.loads(paths.receipt_path.read_text(encoding="utf-8"))
    expected = runner.resume_identity(shard, stage_identity=stage_identity)
    assert receipt["shard_sha256"] == shard.canonical_sha256()
    assert all(receipt[key] == value for key, value in expected.items())
    reusable = runner.load_reusable_shard(
        paths.shard_path, paths.receipt_path, expected_identity=expected
    )
    assert reusable.canonical_sha256() == shard.canonical_sha256()

    mismatched = {**expected, "universe_hash": "9" * 64}
    assert runner.load_reusable_shard(
        paths.shard_path, paths.receipt_path, expected_identity=mismatched
    ) is None
    paths.receipt_path.write_text(
        json.dumps({**receipt, "shard_sha256": "0" * 64}), encoding="utf-8"
    )
    assert runner.load_reusable_shard(
        paths.shard_path, paths.receipt_path, expected_identity=expected
    ) is None


def test_resume_allows_revision_change_only_when_calculation_identity_matches(
    tmp_path: Path,
) -> None:
    runner = _load()
    original = _shard()
    paths = runner.commit_daily_shard(
        original, output_root=tmp_path / "output", scratch_root=tmp_path / "scratch"
    )
    expected = runner.resume_identity(replace(original, business_revision="9" * 40))

    reused = runner.load_reusable_shard(
        paths.shard_path, paths.receipt_path, expected_identity=expected
    )

    assert reused is not None
    assert reused.business_revision == "a" * 40


def test_scratch_audit_accepts_only_manifested_fragments(tmp_path: Path) -> None:
    runner = _load()
    scratch = tmp_path / "scratch"
    fragment = scratch / "stage_a" / "date=2026-04-22" / "code=000001.parquet"
    fragment.parent.mkdir(parents=True)
    fragment.write_bytes(b"fragment")
    manifest_path = fragment.with_suffix(".parquet.manifest.json")
    manifest_path.write_text("{}", encoding="utf-8")
    (scratch / "scheduler_progress.jsonl").write_text("{}\n", encoding="utf-8")
    manifest = SimpleNamespace(
        path=manifest_path,
        payload={"fragment_path": str(fragment), "primitive_sample_path": ""},
    )

    inventory = runner.audit_scratch_files(scratch, manifests=(manifest,))

    assert inventory["file_count"] == 3
    assert inventory["unregistered_files"] == []
    assert inventory["total_bytes"] == sum(
        path.stat().st_size for path in (fragment, manifest_path, scratch / "scheduler_progress.jsonl")
    )

    orphan = scratch / "unregistered.bin"
    orphan.write_bytes(b"orphan")
    with pytest.raises(ValueError, match="unregistered scratch files"):
        runner.audit_scratch_files(scratch, manifests=(manifest,))
