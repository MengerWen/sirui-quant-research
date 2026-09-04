from __future__ import annotations

from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from algobench.formal_calibration_quantiles import reduce_stock_day
from algobench.formal_calibration_statistics import PARAMETER_GROUP_IDS, STATISTICS_SCHEMA_VERSION
from algobench.formal_structural_calibration import GROUPED_SUPPORT_IDS, SUPPORT_IDS


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/run_open5m_real_data_calibration.py"
CONFIG = REPO_ROOT / "因子/algobench/configs/formal_real_data_calibration_open5m_2024_2026q2_v2.yaml"


def _load():
    spec = importlib.util.spec_from_file_location("structural_calibration_runner", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _config(runner):
    return {
        "input_policy": {
            "labels_and_returns": "forbidden",
            "prior_calibration_results": "forbidden",
        },
        "structural_calibration": {
            "schema_version": runner.RUN_SCHEMA_VERSION,
            "parameter_groups": list(PARAMETER_GROUP_IDS),
            "quantile_mode": "exact_sorted_runs",
        },
    }


def _payload(code: str, value: float = 1.0):
    artifact = reduce_stock_day(np.array([value])).to_artifact(
        weight_level="equal_event_within_stock_day"
    )
    return {
        "date": "2026-04-22",
        "code": code,
        "supports": {name: artifact for name in SUPPORT_IDS},
        "grouped_supports": {
            name: {"XSHE|Main|global": artifact} for name in GROUPED_SUPPORT_IDS
        },
        "rows": {"order": 1, "trade": 2, "cancel": 3, "events": 6},
        "worker_seconds": 1.0,
        "normalize_replay_seconds": 0.5,
        "collect_seconds": 0.25,
    }


def test_v2_config_contains_exactly_nine_parameter_groups() -> None:
    runner = _load()
    raw = runner._load_raw_config(CONFIG)
    assert tuple(raw["structural_calibration"]["parameter_groups"]) == PARAMETER_GROUP_IDS
    resources = raw["structural_calibration"]["resource"]
    assert "heavy_stock_input_rows_threshold" not in resources
    assert "heavy_stock_concurrency" not in resources
    assert runner.CALIBRATION_HEAVY_STOCK_INPUT_ROWS_THRESHOLD == 250_000
    assert runner.CALIBRATION_HEAVY_STOCK_CONCURRENCY == 2
    assert hashlib.sha256(CONFIG.read_bytes()).hexdigest() == (
        "f796f9cac97e65219226ab2b467bef6f3a5a072e24ddcccbf48685e20eb04b17"
    )
    source = SCRIPT.read_text(encoding="utf-8")
    assert "CalibrationStageAConsumer" not in source
    assert "FormalFactorEngine" not in source
    assert "order_by_code_only=True" in source


def test_support_array_hash_matches_the_canonical_byte_contract() -> None:
    runner = _load()
    values = np.asarray([-0.0, 1.5, 9.0], dtype=np.float64)
    weights = np.asarray([0.25, 0.5, 0.25], dtype=np.float64)
    expected = hashlib.sha256()
    expected.update(len(values).to_bytes(8, "little", signed=False))
    expected.update(np.asarray(values, dtype="<f8").tobytes(order="C"))
    expected.update(np.asarray(weights, dtype="<f8").tobytes(order="C"))

    assert runner._support_array_sha256(values, weights) == expected.hexdigest()


def test_runner_prefers_the_checked_out_snapshot_runtime(tmp_path: Path) -> None:
    stale_root = tmp_path / "stale-runtime"
    stale_package = stale_root / "snapshot"
    stale_package.mkdir(parents=True)
    (stale_package / "__init__.py").write_text("", encoding="utf-8")
    (stale_package / "scheduler.py").write_text(
        "RUNTIME_MARKER = 'stale'\n",
        encoding="utf-8",
    )
    command = (
        "import importlib.util; "
        f"spec=importlib.util.spec_from_file_location('runner', {str(SCRIPT)!r}); "
        "module=importlib.util.module_from_spec(spec); "
        "spec.loader.exec_module(module); "
        "import snapshot.scheduler as scheduler; "
        "from pathlib import Path; "
        "print(Path(scheduler.__file__).resolve() == "
        "(module.SNAPSHOT_SRC / 'snapshot/scheduler.py').resolve())"
    )
    environment = {
        **os.environ,
        "PYTHONPATH": str(stale_root),
        "SIRUI_REPO_ROOT": str(REPO_ROOT),
    }

    completed = subprocess.run(
        [sys.executable, "-c", command],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )

    assert completed.stdout.strip() == "True"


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
            config=_config(runner),
        )


def test_run_contract_fails_closed_on_revision_paths_and_input_policy(tmp_path: Path) -> None:
    runner = _load()
    common = dict(
        start_date="2026-04-22",
        end_date="2026-04-22",
        requested_revision="a" * 40,
        actual_revision="a" * 40,
        config=_config(runner),
        mode="single-day-benchmark",
    )
    with pytest.raises(ValueError, match="revision"):
        runner.validate_run_contract(
            **{**common, "requested_revision": "b" * 40},
            output_root=tmp_path / "out",
            scratch_root=tmp_path / "scratch",
        )
    with pytest.raises(ValueError, match="distinct"):
        runner.validate_run_contract(
            **common, output_root=tmp_path / "same", scratch_root=tmp_path / "same"
        )
    bad = _config(runner)
    bad["input_policy"]["labels_and_returns"] = "allowed"
    with pytest.raises(ValueError, match="labels"):
        runner.validate_run_contract(
            **{**common, "config": bad},
            output_root=tmp_path / "out",
            scratch_root=tmp_path / "scratch",
        )


def test_partition_conserves_success_and_no_evidence() -> None:
    runner = _load()
    tasks = (
        SimpleNamespace(date="2026-04-22", code="000001", status="done", error=""),
        SimpleNamespace(date="2026-04-22", code="000002", status="no_evidence", error=""),
    )
    available, absent = runner.partition_tasks(
        tasks, expected_codes_by_date={"2026-04-22": ("000001", "000002")}
    )
    assert available["2026-04-22"] == [tasks[0]]
    assert absent["2026-04-22"] == ("000002",)
    with pytest.raises(RuntimeError, match="failed"):
        runner.partition_tasks(
            (SimpleNamespace(date="2026-04-22", code="000001", status="failed", error="boom"),),
            expected_codes_by_date={"2026-04-22": ("000001",)},
        )


def test_partition_treats_scheduler_empty_stock_day_as_no_evidence() -> None:
    runner = _load()
    task = SimpleNamespace(
        date="2026-04-22",
        code="000609",
        status="skipped_no_data",
        error="no rows for the explicit stock-day scope",
    )

    available, absent = runner.partition_tasks(
        (task,), expected_codes_by_date={"2026-04-22": ("000609",)}
    )

    assert available["2026-04-22"] == []
    assert absent["2026-04-22"] == ("000609",)


def test_worker_payload_merge_is_compact_exact_and_equal_stock_day() -> None:
    runner = _load()
    identity = {
        "business_revision": "a" * 40,
        "calculation_contract_hash": "b" * 64,
        "config_hash": "c" * 64,
        "universe_hash": "d" * 64,
        "input_fingerprint": "e" * 64,
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }
    pack = runner.merge_worker_payloads(
        [_payload("000001", 1.0), _payload("000002", 3.0)],
        day="2026-04-22",
        identity=identity,
        expected_stock_days=2,
        no_evidence_codes=(),
    )
    assert tuple(pack["parameter_groups"]) == PARAMETER_GROUP_IDS
    decoded = pack["supports"][SUPPORT_IDS[0]]
    assert isinstance(decoded, runner.WeightedSupportRun)
    assert decoded.values.tolist() == [1.0, 3.0]
    assert decoded.weights.tolist() == [0.5, 0.5]
    assert sorted(pack["stock_supports"][GROUPED_SUPPORT_IDS[0]]) == [
        "000001",
        "000002",
    ]
    assert all(row["collector_status"] == "complete" for row in pack["coverage"].values())


def test_worker_payload_merge_is_independent_of_completion_order(tmp_path: Path) -> None:
    runner = _load()
    identity = {
        "business_revision": "a" * 40,
        "calculation_contract_hash": "b" * 64,
        "config_hash": "c" * 64,
        "universe_hash": "d" * 64,
        "input_fingerprint": "e" * 64,
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }
    payloads = [_payload("000001", 1.0), _payload("000002", 3.0)]
    packs = [
        runner.merge_worker_payloads(
            ordered,
            day="2026-04-22",
            identity=identity,
            expected_stock_days=2,
            no_evidence_codes=(),
        )
        for ordered in (payloads, list(reversed(payloads)))
    ]
    encoded = []
    for index, pack in enumerate(packs):
        target = tmp_path / f"pack-{index}.arrow"
        runner._write_day_pack_arrow(pack, target)
        encoded.append(target.read_bytes())

    assert encoded[0] == encoded[1]


def test_day_pack_atomic_receipt_and_resume_identity(tmp_path: Path) -> None:
    runner = _load()
    identity = {
        "business_revision": "a" * 40,
        "calculation_contract_hash": "b" * 64,
        "config_hash": "c" * 64,
        "universe_hash": "d" * 64,
        "input_fingerprint": "e" * 64,
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }
    pack = runner.merge_worker_payloads(
        [_payload("000001")], day="2026-04-22", identity=identity,
        expected_stock_days=1, no_evidence_codes=(),
    )
    paths = runner.commit_day_pack(
        pack, output_root=tmp_path / "out", scratch_root=tmp_path / "scratch"
    )
    assert paths.pack_path.suffix == ".arrow"
    assert paths.pack_path.read_bytes().startswith(b"ARROW1")
    receipt = json.loads(paths.receipt_path.read_text(encoding="utf-8"))
    expected = {key: receipt[key] for key in runner.RESUME_IDENTITY_FIELDS}
    loaded = runner.load_reusable_day_pack(
        paths.pack_path, paths.receipt_path, expected_identity=expected
    )
    assert loaded is not None
    decoded = runner.WeightedSupportRun.from_artifact(
        loaded["supports"][SUPPORT_IDS[0]]
    )
    expected_run = pack["supports"][SUPPORT_IDS[0]]
    np.testing.assert_array_equal(decoded.values, expected_run.values)
    np.testing.assert_array_equal(decoded.weights, expected_run.weights)
    assert set(loaded["stock_supports"]) == set(GROUPED_SUPPORT_IDS)
    assert receipt["business_revision"] == "a" * 40
    revision_mismatch = dict(expected)
    revision_mismatch["business_revision"] = "f" * 40
    assert runner.load_reusable_day_pack(
        paths.pack_path,
        paths.receipt_path,
        expected_identity=revision_mismatch,
    ) is None
    expected["universe_hash"] = "0" * 64
    assert runner.load_reusable_day_pack(
        paths.pack_path, paths.receipt_path, expected_identity=expected
    ) is None


def test_scratch_orphans_are_reported_not_silently_accepted(tmp_path: Path) -> None:
    runner = _load()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "scheduler_progress.jsonl").write_text("{}\n", encoding="utf-8")
    (scratch / "orphan.bin").write_bytes(b"x")
    inventory = runner.audit_scratch_files(scratch)
    assert inventory["orphan_files"] == ["orphan.bin"]


def test_completed_scheduler_checkpoint_is_removed_without_touching_other_files(
    tmp_path: Path,
) -> None:
    runner = _load()
    checkpoint = tmp_path / "scheduler_progress.checkpoint.json"
    checkpoint.write_text("{}", encoding="utf-8")
    retained = tmp_path / "scheduler_progress.jsonl"
    retained.write_text("{}\n", encoding="utf-8")

    runner.cleanup_completed_scheduler_checkpoint(tmp_path)

    assert not checkpoint.exists()
    assert retained.exists()


def test_cli_matches_guarded_launcher_contract() -> None:
    runner = _load()
    args = runner.parse_args(
        [
            "--config", str(CONFIG), "--date", "2026-04-22",
            "--output-root", "out", "--scratch-root", "scratch",
            "--expected-revision", "a" * 40, "--mode", "single-day-benchmark",
        ]
    )
    assert args.progress_path is None


def test_hot_progress_is_isolated_by_run_roots(tmp_path: Path) -> None:
    runner = _load()
    first = runner.hot_progress_root(tmp_path / "out-1", tmp_path / "scratch-1")
    second = runner.hot_progress_root(tmp_path / "out-2", tmp_path / "scratch-2")
    assert first != second
    assert first.parent == second.parent


def test_calibration_process_pool_recycles_workers_before_retained_rss_accumulates() -> None:
    runner = _load()
    factory = runner.calibration_compute_executor_factory()

    with factory(max_workers=2) as executor:
        expected_start_method = "forkserver" if runner.os.name == "posix" else "spawn"
        assert executor.start_method == expected_start_method
        assert executor.max_tasks_per_worker == 4
        futures = [executor.submit(os.getpid) for _ in range(12)]
        pids = [future.result(timeout=10) for future in futures]
        failed = executor.submit(int, "not-an-integer")
        with pytest.raises(ValueError):
            failed.result(timeout=10)

    assert len(pids) == 12
    assert len(set(pids)) >= 3
    assert max(Counter(pids).values()) <= 4
