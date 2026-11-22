from __future__ import annotations

import hashlib
import importlib.util
import json
import weakref
from pathlib import Path

import numpy as np
import pytest

from algobench.formal_calibration_quantiles import reduce_stock_day
from algobench.formal_calibration_statistics import PARAMETER_GROUP_IDS, STATISTICS_SCHEMA_VERSION
from algobench.formal_structural_calibration import GROUPED_SUPPORT_IDS, SUPPORT_IDS, StockMetadata
from test_formal_runtime_v2 import runtime_fixture


REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER_PATH = REPO_ROOT / "scripts/run_open5m_real_data_calibration.py"
SELECTED_RUNNER_PATH = REPO_ROOT / "scripts/run_open5m_selected_date_calibration.py"
BUILDER_PATH = REPO_ROOT / "scripts/build_open5m_selected_date_calibration_result.py"


def test_object_child_log_preserves_each_attempt_after_failure(tmp_path, monkeypatch):
    selected = _load(SELECTED_RUNNER_PATH, "selected_child_log_runner")
    import calibrate_open5m_f40_stages as stages
    target = tmp_path / "object-prefix" / "attempt.log"
    stored = {}

    class LogObject:
        def upload(self, source, path):
            stored[path] = source.read_bytes()

        def readback_sha256(self, path):
            return hashlib.sha256(stored[path]).hexdigest()

        def object_size(self, path):
            return len(stored[path])

        def stage_verified(self, path, destination, *, expected_sha256, maximum_bytes):
            assert len(stored[path]) <= maximum_bytes
            assert self.readback_sha256(path) == expected_sha256
            destination.write_bytes(stored[path])

    monkeypatch.setenv("SIRUI_F40_TEMP_ROOT", str(tmp_path))
    monkeypatch.setattr(selected.day_runner, "_object_publication_for", lambda path: LogObject())
    monkeypatch.setattr(stages, "_artifact_exists", lambda path: path in stored)
    with pytest.raises(RuntimeError, match="child exit"):
        with selected._child_log(target) as log:
            log.write("first\n")
            raise RuntimeError("child exit")
    with selected._child_log(target) as log:
        log.write("second\n")
    assert stored[target].splitlines() == [b"first", b"second"]
    assert list(tmp_path.iterdir()) == []


def test_f85_reuses_equal_group_membership_reductions(monkeypatch):
    builder = _load(BUILDER_PATH, "selected_f85_shared_groups")
    original_stock_merge, original_date_merge = builder.merge_equal_stock_days, builder.merge_equal_dates
    calls = {"stock": 0, "date": 0}

    def selected(path, support_id, *, kinds):
        metadata = {code: {"exchange": "XSHE", "board": "MainBoard", "liquidity": "global"}
                    for code in ("000001", "000002")}
        return {"stock_metadata": metadata}, [("stock", code, reduce_stock_day(np.array([1., 2., 3.])))
            for code in metadata]

    def stock_merge(runs):
        calls["stock"] += 1
        return original_stock_merge(runs)

    def date_merge(runs):
        calls["date"] += 1
        return original_date_merge(runs)

    monkeypatch.setattr(builder, "_selected_runs", selected)
    monkeypatch.setattr(builder, "merge_equal_stock_days", stock_merge)
    monkeypatch.setattr(builder, "merge_equal_dates", date_merge)
    result = builder._depth_statistics([{"pack_path": Path("first")}, {"pack_path": Path("second")}],
        builder.F85_SUPPORT, include_stock_scales=False)
    assert calls == {"stock": 2, "date": 1}
    assert result["group_scales"]["global"] == {"global": 2.}
    quality = result["group_quality"]
    assert quality["global"]["global"] == quality["exchange"]["XSHE"]


def test_publication_checks_complete_pack_hash_once(tmp_path, monkeypatch):
    selected = _load(SELECTED_RUNNER_PATH, "selected_publication_hash_runner")
    builder = _load(BUILDER_PATH, "selected_publication_hash_builder")
    day = "2026-04-22"
    row = _publish_day(tmp_path, day, .4, "e" * 64)
    selected._write_manifest(output_root=tmp_path, dates=[day], selected_dates_sha256="d" * 64,
        rows_by_date={day: row})
    reads = []
    original_builder = builder.sha256_file
    original_runner = builder.day_runner._sha256_file

    def track(function, path):
        if path.name == "day_pack.arrow":
            reads.append(str(path))
        return function(path)

    monkeypatch.setattr(builder, "sha256_file", lambda path: track(original_builder, path))
    monkeypatch.setattr(builder.day_runner, "_sha256_file", lambda path: track(original_runner, path))
    builder.validate_daily_manifest(tmp_path, expected_dates=[day], expected_revision="a" * 40,
        expected_dates_sha256="d" * 64)
    assert len(reads) == 1


def test_depth_aggregation_releases_stock_supports_before_group_quantiles(monkeypatch):
    builder = _load(BUILDER_PATH, "selected_depth_lifetime")
    first_day_arrays = []
    calls = 0
    original_merge = builder.merge_equal_dates

    def selected(path, support_id, *, kinds):
        metadata = {code: {"exchange": "SZ", "board": "main", "liquidity": "all"}
                    for code in ("000001", "000002")}
        supports = []
        for position, code in enumerate(metadata):
            run = reduce_stock_day(np.asarray([1., 2., 3.]) + position)
            if path.name == "first":
                first_day_arrays.extend((weakref.ref(run.values), weakref.ref(run.weights)))
            supports.append(("stock", code, run))
        return {"stock_metadata": metadata}, supports

    def merge(runs):
        nonlocal calls
        calls += 1
        if calls == 3:
            assert first_day_arrays and all(ref() is None for ref in first_day_arrays)
        return original_merge(runs)

    monkeypatch.setattr(builder, "_selected_runs", selected)
    monkeypatch.setattr(builder, "merge_equal_dates", merge)
    result = builder._depth_statistics(
        [{"pack_path": Path("first")}, {"pack_path": Path("second")}],
        builder.Z12_SUPPORTS[0], include_stock_scales=True,
    )
    assert result["stock_scales"] == {"000001": 2., "000002": 3.}
    assert result["group_scales"]["global"] == {"global": 2.}


@pytest.mark.parametrize("corrupt", [False, True])
def test_resume_validates_pack_once_and_preserves_corruption_rejection(tmp_path, monkeypatch, corrupt):
    selected = _load(SELECTED_RUNNER_PATH, "selected_resume_pack_validation")
    day = "2026-04-22"
    row = _publish_day(tmp_path, day, .4, "e" * 64)
    receipt = json.loads(Path(row["receipt_path"]).read_text())
    identity = {name: receipt[name] for name in selected.day_runner.RESUME_IDENTITY_FIELDS}
    Path(row["receipt_path"]).with_name("day_summary.json").write_text(json.dumps({
        "status": "complete", "business_revision": identity["business_revision"]}), encoding="utf-8")
    if corrupt:
        with Path(row["path"]).open("ab") as handle:
            handle.write(b"corrupt")
    reads = []
    original_selected, original_runner = selected._sha256_file, selected.day_runner._sha256_file

    def track(function, path):
        if path.name == "day_pack.arrow":
            reads.append(str(path))
        return function(path)

    monkeypatch.setattr(selected, "_sha256_file", lambda path: track(original_selected, path))
    monkeypatch.setattr(selected.day_runner, "_sha256_file", lambda path: track(original_runner, path))
    actual = selected._validate_completed_day(output_root=tmp_path, day=day,
        expected_identity=identity, selected_dates_sha256="d" * 64, read_only=True)
    assert (actual is None) == corrupt
    assert len(reads) == 1


def test_f85_groups_each_stock_day_by_its_point_in_time_board(monkeypatch):
    builder = _load(BUILDER_PATH, "selected_f85_point_in_time")
    def selected(path, support_id, *, kinds):
        board, value = ("MainBoard", 20000.) if path.name == "first" else ("GEM", 5100.)
        return {"stock_metadata": {"000001": {"exchange": "XSHE", "board": board, "liquidity": "global"}}}, [
            ("stock", "000001", reduce_stock_day(np.asarray([value])))]
    monkeypatch.setattr(builder, "_selected_runs", selected)
    depth = builder._depth_statistics([
        {"date": "2024-01-02", "pack_path": Path("first")},
        {"date": "2024-01-03", "pack_path": Path("second")}], builder.F85_SUPPORT, include_stock_scales=False)
    assert depth["group_scales"]["exchange_board"] == {"XSHE|MainBoard": 20000., "XSHE|GEM": 5100.}
    assert depth["metadata_history"]["000001"][0]["board"] == "MainBoard"
    assert depth["metadata_history"]["000001"][1]["board"] == "GEM"
    assert set(depth["metadata_by_group"]) == {"XSHE|MainBoard|global", "XSHE|GEM|global"}
    for board in ("MainBoard", "GEM"):
        assert depth["group_quality"]["exchange_board"]["XSHE|" + board]["eligible_stock_days"] == 1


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


def _publish_day(root: Path, day: str, value: float, universe_hash: str) -> dict[str, object]:
    runner = _load(RUNNER_PATH, f"day_runner_{day}")
    revision = "a" * 40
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


def test_single_day_bundle_preserves_benchmark_scope(tmp_path):
    builder = _load(BUILDER_PATH, "single_day_bundle_builder")
    root = tmp_path / "output"
    day = "2026-04-22"
    row = _publish_day(root, day, .4, "e" * 64)
    (root / "daily_supports/manifest.json").write_text(json.dumps({"dates": [day], "files": [row]}), encoding="utf-8")
    summary = json.loads(Path(row["input_receipt_path"]).read_text(encoding="utf-8"))
    summary["dates"] = [day]
    (root / "run_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (root / "business_correctness.json").write_text(json.dumps({"passed": True}), encoding="utf-8")
    bundle, acceptance = builder.build_selected_date_bundle(output_root=root, expected_dates=[day],
        expected_revision="a" * 40, expected_dates_sha256="single_day_benchmark_not_formal_200_date_calibration", benchmark_only=True)
    assert bundle["calibration_scope"] == "single_day_benchmark"
    assert bundle["selected_date_count"] == 1
    assert bundle["factor_bank_parameter_conformance"] is False
    assert acceptance["passed"] is True


def test_selected_date_file_requires_exact_hash_count_uniqueness_and_order(tmp_path: Path) -> None:
    selected = _load(SELECTED_RUNNER_PATH, "selected_runner_dates")
    path = tmp_path / "dates.txt"
    path.write_text("2026-04-21\n2026-04-22\n", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert selected.read_selected_dates(
        path, expected_sha256=digest, expected_count=2
    ) == ("2026-04-21", "2026-04-22")


def test_f85_is_estimated_and_r19_z12_and_volatility_are_preserved(
    runtime_fixture, tmp_path, monkeypatch,
):
    _, _, r19_path, r19, _ = runtime_fixture
    import build_open5m_runtime_parameters_v2 as publisher
    monkeypatch.setattr(publisher, "R19_CONTENT_SHA256", r19["bundle_content_sha256"])
    builder = _load(BUILDER_PATH, "selected_r19_group_reuse")
    root = tmp_path / "output"
    day = "2026-04-22"
    row = _publish_day(root, day, .4, "e" * 64)
    (root / "daily_supports/manifest.json").write_text(json.dumps({"dates": [day], "files": [row]}), encoding="utf-8")
    summary = json.loads(Path(row["input_receipt_path"]).read_text(encoding="utf-8"))
    summary["dates"] = [day]
    (root / "run_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (root / "business_correctness.json").write_text(json.dumps({"passed": True}), encoding="utf-8")
    kwargs = dict(output_root=root, expected_dates=[day], expected_revision="a" * 40,
                  expected_dates_sha256="single_day_benchmark_not_formal_200_date_calibration", benchmark_only=True)
    baseline, _ = builder.build_selected_date_bundle(**kwargs)
    original = builder._selected_runs
    observed = []

    def aggregate(path, support_ids, *, kinds):
        names = (support_ids,) if isinstance(support_ids, str) else tuple(support_ids)
        assert not set(names) & builder.R19_REUSED_SUPPORTS
        observed.append(names)
        return original(path, support_ids, kinds=kinds)

    original_depth = builder._depth_statistics
    def depth(rows, support_id, **kwargs):
        assert support_id == builder.F85_SUPPORT
        return original_depth(rows, support_id, **kwargs)

    monkeypatch.setattr(builder, "_selected_runs", aggregate)
    monkeypatch.setattr(builder, "_depth_statistics", depth)
    actual, acceptance = builder.build_selected_date_bundle(**kwargs, r19_runtime=r19_path)
    reused = actual["reused_parameter_groups_source"]
    assert reused["sha256"] == hashlib.sha256(r19_path.read_bytes()).hexdigest()
    assert reused["dates"] == r19["structural_calibration"]["dates"]
    assert len(reused["dates"]) == 200
    for name in PARAMETER_GROUP_IDS:
        expected = (r19["structural_calibration"]["parameter_groups"][name]
                    if name in reused["group_ids"] else baseline["parameter_groups"][name])
        assert actual["parameter_groups"][name] == expected
    assert len(observed) == 2
    assert set(observed[0]) == set(SUPPORT_IDS) - builder.R19_REUSED_SUPPORTS
    assert acceptance["checks"]["all_required_supports_nonempty"]
    assert acceptance["checks"]["r19_groups_preserved_exactly"]
    assert acceptance["bundle_logical_sha256"] == hashlib.sha256(builder.canonical_bytes(actual)).hexdigest()


def test_r19_reuse_rejects_changed_runtime_and_non_full_inventory(runtime_fixture, tmp_path, monkeypatch):
    _, _, r19_path, r19, _ = runtime_fixture
    import build_open5m_runtime_parameters_v2 as publisher
    from algobench.formal_structural_binding import structural_content_hash
    monkeypatch.setattr(publisher, "R19_CONTENT_SHA256", r19["bundle_content_sha256"])
    builder = _load(BUILDER_PATH, "selected_r19_identity")
    modified = json.loads(r19_path.read_text(encoding="utf-8"))
    modified["parameters"]["theta_wall_seconds"] *= 2
    path = tmp_path / "changed.json"
    path.write_text(json.dumps(modified), encoding="utf-8")
    with pytest.raises(ValueError, match="content hash"):
        builder._reused_r19_groups(path)
    modified = json.loads(r19_path.read_text(encoding="utf-8"))
    modified["source_identity"] = "different-runtime"
    modified["bundle_content_sha256"] = structural_content_hash({k: v for k, v in modified.items() if k != "bundle_content_sha256"})
    path.write_text(json.dumps(modified), encoding="utf-8")
    with pytest.raises(ValueError, match="authorized source"):
        builder._reused_r19_groups(path)
    with pytest.raises(ValueError, match="full 601-date"):
        builder.build_selected_date_bundle(output_root=tmp_path, expected_dates=["2026-04-22"],
            expected_revision="a" * 40, expected_dates_sha256="d" * 64, r19_runtime=r19_path)


def test_one_pass_global_supports_match_individual_exact_merge_and_bound_source_arrays(tmp_path, monkeypatch):
    builder = _load(BUILDER_PATH, "selected_one_pass_global_merge")
    root = tmp_path / "run"
    rows = [_publish_day(root, "2026-04-21", 1., "1" * 64),
            _publish_day(root, "2026-04-22", 3., "2" * 64)]
    rows = [{**row, "pack_path": Path(row["path"])} for row in rows]
    names = tuple(name for name in SUPPORT_IDS if name not in builder.R19_REUSED_SUPPORTS)
    expected = {name: builder._global_support(rows, name) for name in names}
    calls = []
    original = builder._selected_runs
    def selected(path, support_ids, *, kinds):
        calls.append(path)
        return original(path, support_ids, kinds=kinds)
    monkeypatch.setattr(builder, "_selected_runs", selected)
    actual = dict((name, (run, coverage)) for name, run, coverage in builder._global_supports(rows, names))
    assert calls == [row["pack_path"] for row in rows]
    for name in names:
        a, b = expected[name][0], actual[name][0]
        np.testing.assert_array_equal(a.values.view(np.uint64), b.values.view(np.uint64))
        np.testing.assert_array_equal(a.weights.view(np.uint64), b.weights.view(np.uint64))
        assert a.eligible_observations == b.eligible_observations
        assert expected[name][1] == actual[name][1]
    with pytest.raises(ValueError, match="admission budget"):
        list(builder._global_supports(rows, names, max_source_bytes=1))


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

    first, correctness = builder.build_selected_date_bundle(
        output_root=root,
        expected_dates=("2026-04-21", "2026-04-22"),
        expected_revision="a" * 40,
        expected_dates_sha256="d" * 64,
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
