from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
from argparse import Namespace
from pathlib import Path

import numpy as np

from algobench.formal_calibration_quantiles import reduce_stock_day
from algobench.formal_calibration_statistics import PARAMETER_GROUP_IDS, STATISTICS_SCHEMA_VERSION
from algobench.formal_structural_calibration import GROUPED_SUPPORT_IDS, SUPPORT_IDS, StockMetadata


REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER_PATH = REPO_ROOT / "scripts/run_open5m_real_data_calibration.py"
SELECTED_RUNNER_PATH = REPO_ROOT / "scripts/run_open5m_selected_date_calibration.py"
BUILDER_PATH = REPO_ROOT / "scripts/build_open5m_selected_date_calibration_result.py"


def test_support_spool_appends_without_per_run_file_sync(tmp_path: Path) -> None:
    builder = _load(BUILDER_PATH, "selected_builder_stream_write")

    class SequentialWriter(io.BufferedWriter):
        allow_mapping = False

        def fileno(self):
            if not self.allow_mapping:
                raise AssertionError("spool append must use buffered sequential writes")
            return super().fileno()

    expected = []
    with builder._SupportSpool(tmp_path, "stream") as spool:
        spool._values_handle.close()
        spool._weights_handle.close()
        spool._values_handle = SequentialWriter(io.FileIO(spool.values_path, "wb+"))
        spool._weights_handle = SequentialWriter(io.FileIO(spool.weights_path, "wb+"))
        for index in range(8):
            run = reduce_stock_day(np.arange(10_000, dtype=float)[::2] + index)
            expected.append(run)
            spool.append("global", run)
        spool._values_handle.allow_mapping = True
        spool._weights_handle.allow_mapping = True
        actual = spool.runs("global")
        for left, right in zip(actual, expected, strict=True):
            assert left.values.tobytes() == right.values.tobytes()
            assert left.weights.tobytes() == right.weights.tobytes()
            assert left.eligible_observations == right.eligible_observations
        del actual, left
    assert not list(tmp_path.iterdir())


def test_support_spool_maps_private_handles_and_preserves_group_offsets(tmp_path: Path) -> None:
    builder = _load(BUILDER_PATH, "selected_builder_private_spool")
    first = reduce_stock_day(np.asarray([1.0, 2.0, 2.0]))
    second = reduce_stock_day(np.asarray([3.0, 5.0]))
    with builder._SupportSpool(tmp_path, "private") as spool:
        if os.name == "posix":
            assert not list(tmp_path.iterdir())
        spool.append("a", first)
        spool.append("b", second)
        spool.append("a", second)
        a = spool.runs("a")
        b = spool.runs("b")
        assert spool.keys() == ("a", "b")
        assert a[0].values.tobytes() == first.values.tobytes()
        assert a[0].weights.tobytes() == first.weights.tobytes()
        assert a[1].values.tobytes() == b[0].values.tobytes() == second.values.tobytes()
        assert a[1].weights.tobytes() == b[0].weights.tobytes() == second.weights.tobytes()
        del a, b
    assert not list(tmp_path.iterdir())


def test_merge_scratch_rejects_output_overlap_before_reading_inputs(tmp_path: Path) -> None:
    selected = _load(SELECTED_RUNNER_PATH, "selected_runner_merge_overlap")
    output = tmp_path / "run"
    output.mkdir()
    sentinel = output / "receipt.json"
    sentinel.write_text("preserved", encoding="utf-8")
    for merge_root in (output, tmp_path, output / "nested"):
        with np.testing.assert_raises_regex(ValueError, "must not overlap"):
            selected.run(Namespace(
                output_root=output,
                scratch_root=tmp_path / "scratch",
                merge_scratch_root=merge_root,
            ))
    assert sentinel.read_text(encoding="utf-8") == "preserved"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _payload(day: str, code: str, value: float) -> dict[str, object]:
    artifact = reduce_stock_day(np.asarray([value])).to_artifact(
        weight_level="equal_event_within_stock_day"
    )
    return {
        "date": day,
        "code": code,
        "metadata": {"exchange": "XSHE", "board": "MainBoard", "liquidity": "global"},
        "supports": {name: artifact for name in SUPPORT_IDS},
        "grouped_supports": {
            name: {"XSHE|MainBoard|global": artifact} for name in GROUPED_SUPPORT_IDS
        },
        "rows": {"order": 1, "trade": 2, "cancel": 3, "events": 6},
        "worker_seconds": 1.0,
        "normalize_replay_seconds": 0.5,
        "collect_seconds": 0.25,
    }


def _publish_day(
    root: Path,
    day: str,
    value: float,
    universe_hash: str,
    *,
    revision: str = "a" * 40,
) -> dict[str, object]:
    runner = _load(RUNNER_PATH, f"day_runner_{day}")
    identity = {
        "business_revision": revision,
        "date": day,
        "calculation_contract_hash": "b" * 64,
        "config_hash": "c" * 64,
        "universe_hash": universe_hash,
        "input_fingerprint": hashlib.sha256(day.encode()).hexdigest(),
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }
    metadata = {"000001": StockMetadata("XSHE", "MainBoard", "global")}
    pack = runner.merge_worker_payloads(
        [_payload(day, "000001", value)],
        day=day,
        identity=identity,
        expected_stock_days=1,
        no_evidence_codes=(),
        metadata_by_code=metadata,
    )
    paths = runner.commit_day_pack(
        pack, output_root=root, scratch_root=root.parent / "scratch"
    )
    input_receipt = {
        "schema_version": "open5m-structural-calibration-input-receipt-v1",
        **identity,
        "stock_days": 1,
        "evidence_stock_days": 1,
        "no_evidence_stock_days": 0,
        "rows": {"order": 1, "trade": 2, "cancel": 3, "events": 6},
    }
    input_path = paths.pack_path.parent / "input_receipt.json"
    input_path.write_text(json.dumps(input_receipt, sort_keys=True), encoding="utf-8")
    input_hash = hashlib.sha256(input_path.read_bytes()).hexdigest()
    receipt = json.loads(paths.receipt_path.read_text(encoding="utf-8"))
    receipt.update(
        {
            "selected_dates_sha256": "d" * 64,
            "input_receipt_sha256": input_hash,
        }
    )
    paths.receipt_path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
    (paths.pack_path.parent / "day_summary.json").write_text(
        json.dumps({"status": "complete", "business_revision": revision}),
        encoding="utf-8",
    )
    return {
        "date": day,
        "path": str(paths.pack_path.resolve()),
        "receipt_path": str(paths.receipt_path.resolve()),
        "input_receipt_path": str(input_path.resolve()),
        "sha256": hashlib.sha256(paths.pack_path.read_bytes()).hexdigest(),
        "bytes": paths.pack_path.stat().st_size,
        "receipt_sha256": hashlib.sha256(paths.receipt_path.read_bytes()).hexdigest(),
        "input_receipt_sha256": input_hash,
        "universe_hash": universe_hash,
    }


def test_selected_date_file_requires_exact_hash_count_uniqueness_and_order(tmp_path: Path) -> None:
    selected = _load(SELECTED_RUNNER_PATH, "selected_runner_dates")
    path = tmp_path / "dates.txt"
    path.write_text("2026-04-21\n2026-04-22\n", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert selected.read_selected_dates(
        path, expected_sha256=digest, expected_count=2
    ) == ("2026-04-21", "2026-04-22")


def test_selected_bundle_accepts_per_date_universe_hashes_and_is_deterministic(
    tmp_path: Path,
) -> None:
    builder = _load(BUILDER_PATH, "selected_builder")
    builder.MIN_GROUP_STOCK_DAYS = 1
    builder.MIN_Z12_STOCK_DAYS = 2
    root = tmp_path / "run"
    rows = [
        _publish_day(root, "2026-04-21", 1.0, "1" * 64),
        _publish_day(root, "2026-04-22", 3.0, "2" * 64),
    ]
    manifest = {
        "schema_version": "open5m-structural-calibration-selected-daily-manifest-v1",
        "selected_dates_sha256": "d" * 64,
        "selected_date_count": 2,
        "completed_date_count": 2,
        "dates": ["2026-04-21", "2026-04-22"],
        "files": rows,
    }
    manifest_path = root / "daily_supports" / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")

    progress_events: list[tuple[str, int, int]] = []
    first, correctness = builder.build_selected_date_bundle(
        output_root=root,
        expected_dates=("2026-04-21", "2026-04-22"),
        expected_revision="a" * 40,
        expected_dates_sha256="d" * 64,
        progress_callback=lambda stage, completed, total: progress_events.append(
            (stage, completed, total)
        ),
    )
    second, second_correctness = builder.build_selected_date_bundle(
        output_root=root,
        expected_dates=("2026-04-21", "2026-04-22"),
        expected_revision="a" * 40,
        expected_dates_sha256="d" * 64,
    )

    assert builder.canonical_bytes(first) == builder.canonical_bytes(second)
    assert correctness == second_correctness
    assert correctness["passed"] is True
    assert tuple(first["parameter_groups"]) == PARAMETER_GROUP_IDS
    assert first["daily_universe_hashes"] == {
        "2026-04-21": "1" * 64,
        "2026-04-22": "2" * 64,
    }
    assert first["parameter_groups"]["f31_bottleneck_threshold"]["values"]["tau_hc"] == 3.0
    z12 = first["parameter_groups"]["z12_depth_scales"]["values"]["depth_scale_by_stock"]
    assert z12["000001"]["bid"]["source_level"] == "stock"
    assert z12["000001"]["ask"]["source_level"] == "stock"
    assert progress_events
    assert ("global_support_spool:f16.queue_improvement_ratio", 2, 2) in progress_events
    assert ("depth_group_spool:f85.two_sided_best_depth:global", 2, 2) in progress_events
    assert ("depth_stock_spool:z12.bid_top5_depth", 2, 2) in progress_events


def test_merge_progress_is_written_as_verified_work_units(tmp_path: Path) -> None:
    selected = _load(SELECTED_RUNNER_PATH, "selected_runner_merge_progress")
    progress_path = tmp_path / "progress.json"
    selected._write_progress(
        path=progress_path,
        dates=("2026-04-21",),
        rows_by_date={"2026-04-21": {"bytes": 123}},
        phase="merging",
        reused_dates=("2026-04-21",),
        merge_progress={
            "repetition": "first",
            "stage": "global_support_spool:f16.queue_improvement_ratio",
            "completed_units": 1,
            "total_units": 1,
        },
    )

    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    assert progress["completed_date_count"] == 1
    assert progress["merge_progress"] == {
        "repetition": "first",
        "stage": "global_support_spool:f16.queue_improvement_ratio",
        "completed_units": 1,
        "total_units": 1,
    }


def test_selected_bundle_reuses_only_explicitly_compatible_day_pack_revisions(
    tmp_path: Path,
) -> None:
    builder = _load(BUILDER_PATH, "selected_builder_compatible_revision")
    builder.MIN_GROUP_STOCK_DAYS = 1
    builder.MIN_Z12_STOCK_DAYS = 2
    root = tmp_path / "run"
    current_revision = "a" * 40
    compatible_revision = "b" * 40
    rows = [
        _publish_day(
            root,
            "2026-04-21",
            1.0,
            "1" * 64,
            revision=compatible_revision,
        ),
        _publish_day(
            root,
            "2026-04-22",
            3.0,
            "2" * 64,
            revision=current_revision,
        ),
    ]
    manifest = {
        "schema_version": "open5m-structural-calibration-selected-daily-manifest-v1",
        "selected_dates_sha256": "d" * 64,
        "selected_date_count": 2,
        "completed_date_count": 2,
        "dates": ["2026-04-21", "2026-04-22"],
        "files": rows,
    }
    manifest_path = root / "daily_supports" / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")

    with np.testing.assert_raises_regex(ValueError, "revision mismatch"):
        builder.build_selected_date_bundle(
            output_root=root,
            expected_dates=("2026-04-21", "2026-04-22"),
            expected_revision=current_revision,
            expected_dates_sha256="d" * 64,
        )

    bundle, correctness = builder.build_selected_date_bundle(
        output_root=root,
        expected_dates=("2026-04-21", "2026-04-22"),
        expected_revision=current_revision,
        expected_dates_sha256="d" * 64,
        compatible_day_pack_revisions=(compatible_revision,),
    )

    assert bundle["business_revision"] == current_revision
    assert bundle["source_day_pack_revision_counts"] == {
        current_revision: 1,
        compatible_revision: 1,
    }
    assert bundle["source_day_pack_revision_by_date"] == {
        "2026-04-21": compatible_revision,
        "2026-04-22": current_revision,
    }
    assert correctness["checks"]["all_day_pack_revisions_authorized"] is True


def test_selected_runner_reuses_a_complete_day_only_for_an_explicit_revision(
    tmp_path: Path,
) -> None:
    selected = _load(SELECTED_RUNNER_PATH, "selected_runner_compatible_revision")
    root = tmp_path / "run"
    compatible_revision = "b" * 40
    _publish_day(
        root,
        "2026-04-21",
        1.0,
        "1" * 64,
        revision=compatible_revision,
    )
    expected_identity = {
        "business_revision": "a" * 40,
        "date": "2026-04-21",
        "calculation_contract_hash": "b" * 64,
        "config_hash": "c" * 64,
        "universe_hash": "1" * 64,
        "input_fingerprint": hashlib.sha256(b"2026-04-21").hexdigest(),
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }

    assert selected.validate_completed_day(
        output_root=root,
        day="2026-04-21",
        expected_identity=expected_identity,
        selected_dates_sha256="d" * 64,
    ) is None

    reused = selected.validate_completed_day(
        output_root=root,
        day="2026-04-21",
        expected_identity=expected_identity,
        selected_dates_sha256="d" * 64,
        compatible_day_pack_revisions=(compatible_revision,),
    )
    assert reused is not None
    assert reused["source_business_revision"] == compatible_revision

    mismatched = dict(expected_identity, config_hash="e" * 64)
    assert selected.validate_completed_day(
        output_root=root,
        day="2026-04-21",
        expected_identity=mismatched,
        selected_dates_sha256="d" * 64,
        compatible_day_pack_revisions=(compatible_revision,),
    ) is None


def test_resume_inventory_requires_both_legacy_revisions_before_any_move(
    tmp_path: Path,
) -> None:
    selected = _load(SELECTED_RUNNER_PATH, "selected_runner_reuse_guard")
    root = tmp_path / "run"
    current_revision = "c" * 40
    first_revision = "a" * 40
    second_revision = "b" * 40
    days = ("2026-04-21", "2026-04-22", "2026-04-23")
    revisions = (first_revision, second_revision, current_revision)
    expected_by_date = {}
    for position, (day, revision) in enumerate(zip(days, revisions, strict=True), start=1):
        universe_hash = str(position) * 64
        _publish_day(
            root,
            day,
            float(position),
            universe_hash,
            revision=revision,
        )
        expected_by_date[day] = (
            {
                "business_revision": current_revision,
                "date": day,
                "calculation_contract_hash": "b" * 64,
                "config_hash": "c" * 64,
                "universe_hash": universe_hash,
                "input_fingerprint": hashlib.sha256(day.encode()).hexdigest(),
                "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
            },
            {},
        )

    with np.testing.assert_raises_regex(RuntimeError, "below the required minimum"):
        selected.validate_resume_inventory(
            output_root=root,
            dates=days,
            expected_by_date=expected_by_date,
            selected_dates_sha256="d" * 64,
            compatible_day_pack_revisions=(first_revision,),
            required_reuse_count=3,
        )

    assert all((root / "daily_supports" / f"date={day}").is_dir() for day in days)
    assert not (root / "quarantine").exists()

    rows, reused, invalid = selected.validate_resume_inventory(
        output_root=root,
        dates=days,
        expected_by_date=expected_by_date,
        selected_dates_sha256="d" * 64,
        compatible_day_pack_revisions=(first_revision, second_revision),
        required_reuse_count=3,
    )
    assert tuple(rows) == days
    assert reused == list(days)
    assert invalid == []


def test_invalid_published_day_is_atomically_quarantined_inside_temp_run(
    tmp_path: Path,
) -> None:
    selected = _load(SELECTED_RUNNER_PATH, "selected_runner_quarantine")
    root = tmp_path / "run"
    day = "2026-04-21"
    revision = "a" * 40
    _publish_day(root, day, 1.0, "1" * 64, revision=revision)
    source = root / "daily_supports" / f"date={day}"
    receipt_path = source / "receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["pack_sha256"] = "0" * 64
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    expected_by_date = {
        day: (
            {
                "business_revision": revision,
                "date": day,
                "calculation_contract_hash": "b" * 64,
                "config_hash": "c" * 64,
                "universe_hash": "1" * 64,
                "input_fingerprint": hashlib.sha256(day.encode()).hexdigest(),
                "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
            },
            {},
        )
    }
    _, reused, invalid = selected.validate_resume_inventory(
        output_root=root,
        dates=(day,),
        expected_by_date=expected_by_date,
        selected_dates_sha256="d" * 64,
        compatible_day_pack_revisions=(),
        required_reuse_count=0,
    )
    assert reused == []
    assert invalid == [(day, source)]

    target = selected._quarantine_published_day(
        output_root=root,
        day=day,
        date_root=source,
        reason="test corruption",
    )

    assert not source.exists()
    assert target == (root / "quarantine" / "daily_supports" / f"date={day}").resolve()
    assert (target / "day_pack.arrow").is_file()
    record = root / "retries" / f"date={day}-invalid-published.json"
    assert json.loads(record.read_text(encoding="utf-8"))["quarantine_root"] == str(target)


def test_selected_cli_accepts_repeated_revisions_and_required_reuse_count() -> None:
    selected = _load(SELECTED_RUNNER_PATH, "selected_runner_cli_guard")
    args = selected.parse_args(
        [
            "--config", "config.yaml",
            "--dates-file", "dates.txt",
            "--expected-dates-sha256", "d" * 64,
            "--expected-date-count", "200",
            "--output-root", "output",
            "--scratch-root", "scratch",
            "--merge-scratch-root", "merge-scratch",
            "--expected-revision", "c" * 40,
            "--compatible-day-pack-revision", "a" * 40,
            "--compatible-day-pack-revision", "b" * 40,
            "--required-reuse-count", "164",
            "--progress-path", "progress.json",
            "--mode", selected.MODE,
        ]
    )

    assert args.compatible_day_pack_revision == ["a" * 40, "b" * 40]
    assert args.required_reuse_count == 164
    assert args.merge_scratch_root == Path("merge-scratch")


def test_post_guard_acceptance_requires_the_frozen_guard_contract(tmp_path: Path) -> None:
    builder = _load(BUILDER_PATH, "selected_builder_guard")
    root = tmp_path / "run"
    root.mkdir()
    for name, payload in (
        ("business_correctness.json", {"passed": True}),
        ("determinism_check.json", {"passed": True}),
        (
            "run_summary.json",
            {"business_revision": "a" * 40, "completed_date_count": 200},
        ),
        (
            "calibration_bundle.json",
            {"calibration_scope": "L1_market_regime_selected_200_dates"},
        ),
    ):
        (root / name).write_text(json.dumps(payload), encoding="utf-8")
    guard_path = root / "guard.json"
    guard = {
        "exit_code": 0,
        "git_revision": "a" * 40,
        "lock_name": "heavy_task",
        "memory_max": "100G",
        "termination_reason": None,
        "watchdog": {
            "enabled": True,
            "timeout_seconds": 600.0,
            "check_interval_seconds": 30.0,
            "triggered": False,
            "termination_reason": None,
        },
        "scope": {"events_delta": {"oom": 0, "oom_kill": 0, "oom_group_kill": 0}},
        "parent_slice": {
            "events_delta": {"oom": 0, "oom_kill": 0, "oom_group_kill": 0}
        },
        "scope_memory_peak_bytes": 123,
    }
    guard_path.write_text(json.dumps(guard), encoding="utf-8")

    assert builder.build_post_guard_acceptance(
        output_root=root,
        guard_manifest_path=guard_path,
        expected_revision="a" * 40,
    )["passed"] is True

    guard["watchdog"]["timeout_seconds"] = 601.0
    guard_path.write_text(json.dumps(guard), encoding="utf-8")
    failed = builder.build_post_guard_acceptance(
        output_root=root,
        guard_manifest_path=guard_path,
        expected_revision="a" * 40,
    )
    assert failed["passed"] is False
    assert "watchdog contract failed" in failed["failures"]
