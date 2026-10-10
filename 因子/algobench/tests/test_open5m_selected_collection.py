from __future__ import annotations

import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def runner():
    spec = importlib.util.spec_from_file_location("collection_test_runner", ROOT / "scripts/run_open5m_selected_date_calibration.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def arguments(tmp_path):
    return ["--config", str(ROOT / "因子/algobench/configs/formal_real_data_calibration_open5m_selected_200_v3.yaml"),
        "--dates-file", str(ROOT / "因子/algobench/configs/open5m_calibration_dates_l1_regime_2024_2026q2_v1.txt"),
        "--expected-dates-sha256", "1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39",
        "--expected-date-count", "200", "--output-root", str(tmp_path / "out"),
        "--scratch-root", str(tmp_path / "scratch"), "--expected-revision", "a" * 40,
        "--progress-path", str(tmp_path / "out/progress.json"), "--mode", "selected-date-calibration",
        "--collection-only-date", "2026-04-22"]


def test_low_latency_config_admits_one_date_with_the_full_account_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import os
    module = runner()
    config = module.day_runner._load_raw_config(ROOT / "因子/algobench/configs/formal_real_data_calibration_open5m_grouped_601_low_latency_v1.yaml")
    monkeypatch.setenv("SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY", "15")
    monkeypatch.setenv("SIRUI_STRUCTURAL_CPU_SLOT_ROOT", str(tmp_path / "slots"))
    monkeypatch.setattr(module, "os", SimpleNamespace(name="posix", environ=os.environ))
    module.validate_collection_resources(config, 1)
    resources = config["structural_calibration"]["resource"]
    assert resources["shared_compute_slots"] + resources["parser_threads_per_stream"] == 16
    with pytest.raises(ValueError, match="sixteen-core"):
        module.validate_collection_resources(config, 2)


@pytest.mark.parametrize("damaged", [False, True])
def test_scheduler_evidence_preserves_the_entire_trace_and_detects_corrupt_storage(tmp_path, monkeypatch, damaged):
    import gzip
    module = runner()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    content = (json.dumps({"date": "2025-04-02", "code": "000001", "details": {"phase": "complete"}}) + "\n").encode() * 1000
    (scratch / "scheduler_progress.jsonl").write_bytes(content)
    (scratch / "scheduler_manifest.jsonl").write_text("{}\n")
    copy = module.shutil.copyfile
    if damaged:
        monkeypatch.setattr(module.shutil, "copyfile", lambda source, destination:
            Path(destination).write_bytes(b"broken") if Path(destination).suffix == ".gz" else copy(source, destination))
        with pytest.raises(ValueError, match="persisted scheduler evidence"):
            module._publish_scheduler_evidence(scratch, tmp_path / "evidence")
        return
    receipt = module._publish_scheduler_evidence(scratch, tmp_path / "evidence")
    target = tmp_path / "evidence" / receipt["file"]
    assert gzip.decompress(target.read_bytes()) == content
    module._verify_scheduler_progress(target.parent, receipt)
    target.write_bytes(target.read_bytes()[:-1] + b"x")
    with pytest.raises(ValueError, match="persisted scheduler evidence"):
        module._verify_scheduler_progress(target.parent, receipt)


def test_collection_uses_authorized_full_list(tmp_path):
    module = runner()
    args = module.parse_args(arguments(tmp_path))
    dates = module.read_selected_dates(args.dates_file,
        expected_sha256=args.expected_dates_sha256, expected_count=200)
    assert len(dates) == 200
    assert module.collection_dates(dates, args.collection_only_date) == ("2026-04-22",)
    assert module.collection_dates(dates, None) == dates
    with pytest.raises(ValueError, match="complete authorized"):
        module.collection_dates(dates, "2026-04-23")
    with pytest.raises(ValueError, match="complete authorized"):
        module.collection_dates(("2026-04-22",), "2026-04-22")


def test_overlapping_dates_publish_each_result_once_with_bounded_active_workers():
    module = runner()
    barrier = threading.Barrier(2)
    lock = threading.Lock()
    active, peak = 0, 0
    def worker(day, cancel_event):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        if day in ("first", "second"):
            barrier.wait(timeout=5)
        with lock:
            active -= 1
        assert not cancel_event.is_set()
        return {"date": day, "verified": True}
    dates = ["first", "second", "third", "fourth"]
    rows = dict(module._bounded_collection(dates, worker, 2))
    assert set(rows) == set(dates)
    assert all(row["date"] == day and row["verified"] for day, row in rows.items())
    assert peak == 2


def test_overlapping_failure_cancels_active_date_before_any_more_dates_start():
    module = runner()
    started = threading.Event()
    seen = []
    def worker(day, cancelled):
        seen.append(day)
        if day == "active":
            started.set()
            assert cancelled.wait(5)
            raise RuntimeError("cancelled")
        assert started.wait(5)
        raise ValueError("source verification failed")
    with pytest.raises(ValueError, match="source verification"):
        list(module._bounded_collection(["active", "failed", "unstarted"], worker, 2))
    assert set(seen) == {"active", "failed"}


def test_overlapping_resource_budget_matches_committed_configuration():
    module = runner()
    config = module.day_runner._load_raw_config(ROOT / "因子/algobench/configs/formal_real_data_calibration_open5m_grouped_601_overlap_v1.yaml")
    module.validate_collection_resources(config, 2)
    module.validate_collection_resources(config, 1)
    config["structural_calibration"]["resource"]["compute_workers"] = 7
    with pytest.raises(ValueError, match="12 compute and 4 parser"):
        module.validate_collection_resources(config, 2)
    with pytest.raises(ValueError, match="one or two"):
        module.validate_collection_resources(config, 3)


def test_collection_cancellation_stops_its_child_process_tree(tmp_path, monkeypatch):
    import psutil
    module = runner()
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    record = tmp_path / "processes.json"
    (scripts / "run_open5m_real_data_calibration.py").write_text(
        "import json,os,subprocess,sys,time\n"
        "from pathlib import Path\n"
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
        f"Path({str(record)!r}).write_text(json.dumps([os.getpid(),child.pid]))\n"
        "time.sleep(60)\n", encoding="utf-8")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    cancelled = threading.Event()
    def cancel():
        limit = time.monotonic() + 10
        while not record.exists() and time.monotonic() < limit:
            time.sleep(.02)
        cancelled.set()
    thread = threading.Thread(target=cancel)
    thread.start()
    with pytest.raises(RuntimeError, match="cancelled"):
        module._run_child(config_path=tmp_path / "config", day="2024-12-30",
            child_root=tmp_path / "child", scratch_day=tmp_path / "scratch", revision="a" * 40,
            log_path=tmp_path / "child.log", cancel_event=cancelled)
    thread.join(timeout=2)
    assert record.exists()
    for pid in json.loads(record.read_text()):
        if psutil.pid_exists(pid):
            assert psutil.Process(pid).status() == psutil.STATUS_ZOMBIE


@pytest.mark.parametrize("flag,value", [("--expected-date-count", "1"), ("--expected-dates-sha256", "f" * 64)])
def test_collection_cli_enforces_authorization(tmp_path, flag, value):
    argv = arguments(tmp_path)
    argv[argv.index(flag) + 1] = value
    with pytest.raises(SystemExit):
        runner().parse_args(argv)


def test_collection_accepts_complete_601_inventory(tmp_path):
    module = runner()
    argv = arguments(tmp_path)
    argv[argv.index("--dates-file") + 1] = str(ROOT / "因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt")
    argv[argv.index("--expected-date-count") + 1] = "601"
    argv[argv.index("--expected-dates-sha256") + 1] = module.FULL_DATES_SHA256
    args = module.parse_args(argv)
    dates = module.read_selected_dates(args.dates_file, expected_sha256=args.expected_dates_sha256, expected_count=601)
    for day in ("2025-04-02", "2024-12-30"):
        assert module.collection_dates(dates, day) == (day,)
    assert module.collection_dates(dates, ("2025-04-02", "2024-12-30")) == ("2024-12-30", "2025-04-02")
    with pytest.raises(ValueError, match="complete authorized"):
        module.collection_dates(dates, ("2025-04-02", "2025-04-02"))
    with pytest.raises(ValueError, match="complete authorized"):
        module.collection_dates(dates, dates[:3])
    assert module.calibration_scope(len(dates)) == "full_period_601_dates"
    assert args.max_day_attempts == 1
    with pytest.raises(ValueError, match="SHA-256"):
        module.validate_date_inventory(200, module.FULL_DATES_SHA256)


@pytest.mark.parametrize("workers,components", [(4, 3), (12, 1)])
def test_collection_f40_component_budget(tmp_path, workers, components):
    args = runner().parse_args(arguments(tmp_path) + ["--f40-workers", str(workers),
        "--f40-component-workers", str(components)])
    assert args.f40_workers * args.f40_component_workers == 12


@pytest.mark.parametrize("workers,components", [(4, 4), (1, 0)])
def test_collection_rejects_invalid_f40_component_budget(tmp_path, workers, components):
    with pytest.raises(SystemExit):
        runner().parse_args(arguments(tmp_path) + ["--f40-workers", str(workers),
            "--f40-component-workers", str(components)])


def test_collection_main_returns_collection_result_with_kernel(tmp_path, monkeypatch):
    module = runner()
    called = []
    monkeypatch.setattr(module, "run", lambda args: called.append(args.collection_only_date) or 0)
    assert module.main(arguments(tmp_path) + ["--kernel-bundle", "unused-kernel.json"]) == 0
    assert called == ["2026-04-22"]
    result = json.loads((tmp_path / "out/result.json").read_text())
    assert result["schema_version"] == "open5m-selected-collection-result-v1"
    assert "runtime_parameters" not in result
    assert not (tmp_path / "out/runtime_parameters.json").exists()


@pytest.mark.parametrize("days", [1, 2])
@pytest.mark.parametrize("local_children", [False, True])
@pytest.mark.parametrize("partial_retry", [False, True])
def test_collection_stops_after_daily_publication(tmp_path, monkeypatch, days, local_children, partial_retry):
    module = runner()
    args = module.parse_args(arguments(tmp_path))
    if partial_retry:
        args.max_day_attempts = 2
    dates = module.read_selected_dates(args.dates_file, expected_sha256=args.expected_dates_sha256, expected_count=200)
    raw_config = module.day_runner._load_raw_config(args.config)
    raw_config["structural_calibration"]["resource"]["child_runs_in_scratch"] = local_children
    if days == 2:
        args.collection_only_date = None
        args.collection_only_dates = list(dates[-2:])
        args.collection_day_concurrency = 2
        raw_config["structural_calibration"]["resource"].update(compute_workers=6, parser_threads_per_stream=2,
                                                            extract_workers=1, worker_internal_threads=1)
    monkeypatch.setattr(module.day_runner, "_load_raw_config", lambda path: raw_config)
    seen = []
    identity = {"business_revision": args.expected_revision}
    metadata = {"stock_days": 1}
    monkeypatch.setattr(module.day_runner, "_git_revision", lambda: args.expected_revision)
    monkeypatch.setattr(module.day_runner, "load_calibration_kernels", lambda path: (None, None))
    monkeypatch.setattr(module.day_runner, "validate_run_contract", lambda **kw: None)
    monkeypatch.setattr(module.day_runner, "bind_calibration_dependencies", lambda *a: None)
    monkeypatch.setattr(module, "_load_context", lambda cfg, dates: (None, dates))
    monkeypatch.setattr(module, "_expected_day_identity", lambda **kw: (identity, metadata))
    monkeypatch.setattr(module, "_validate_completed_day", lambda **kw: {"bytes": 1} if kw["day"] in seen else None)
    failed = set()
    def run_child(**kwargs):
        owner = args.scratch_root if local_children else args.output_root
        assert kwargs["child_root"] == owner / ".day_runs" / f"date={kwargs['day']}"
        target = args.output_root / "daily_supports" / f"date={kwargs['day']}"
        evidence = args.output_root / "daily_evidence" / f"date={kwargs['day']}"
        if partial_retry and kwargs["day"] not in failed:
            failed.add(kwargs["day"])
            target.mkdir(parents=True)
            (target / "day_pack.arrow").write_bytes(b"partial transfer")
            evidence.mkdir(parents=True)
            (evidence / "scheduler_progress.jsonl.gz").write_bytes(b"partial evidence")
            raise RuntimeError("incomplete publication")
        assert not target.exists() and not evidence.exists()
        seen.append(kwargs["day"])
    monkeypatch.setattr(module, "_run_child", run_child)
    monkeypatch.setattr(module, "_publish_child_day", lambda **kw: {"bytes": 1, "universe_hash": "u"})
    monkeypatch.setattr(module, "_summarize_run", lambda **kw: {"scratch_orphan_files": []})
    def forbidden(**kw):
        pytest.fail("cross-date merge must not run during collection")
    monkeypatch.setattr(module.result_builder, "build_selected_date_bundle", forbidden)
    assert module.run(args) == 0
    assert set(seen) == (set(dates[-2:]) if days == 2 else {"2026-04-22"})
    progress = json.loads(args.progress_path.read_text())
    assert progress["phase"] == "collection_complete"
    assert progress["selected_date_count"] == 200
    assert progress["completed_date_count"] == days
    with pytest.raises(ValueError, match="fresh output"):
        module.run(args)


@pytest.mark.parametrize("wall,passed", [(59.99, True), (60.0, True), (60.000001, False)])
def test_complete_process_time_gate(tmp_path, monkeypatch, wall, passed):
    module = runner()
    spec = importlib.util.spec_from_file_location("collection_builder_test", ROOT / "scripts/build_open5m_selected_collection_result.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    args = module.parse_args(arguments(tmp_path))
    revision = args.expected_revision
    day = args.collection_only_date
    identity = dict(business_revision=revision, collection_only_date=day,
        execution_dates=[day], selected_dates_path=str(args.dates_file),
        selected_dates_sha256=args.expected_dates_sha256)
    receipt = dict(business_revision=revision,date=day,universe_hash="u",input_fingerprint="i",
        calculation_contract_hash="c",config_hash="c",statistics_schema_version="s")
    ns = round(wall * 1_000_000_000)
    rows = {
        "run_identity.json": identity,
        "run_summary.json": dict(business_revision=revision,calibration_scope="selected_date_collection_only",
            completed_dates=[day],reused_dates=[],excluded_stages=[],scratch_orphan_files=[]),
        "business_correctness.json": {"passed":True},
        "result.json": {"passed":True,"business_revision":revision},
        "business_timing.json": dict(business_exit_code=0,live_computation_processes_at_end=[],
            business_wall_seconds=ns/1e9,started_monotonic_ns=0,ended_monotonic_ns=ns),
        "input_receipt.json":receipt,
        "manifest.json":{"dates":[day],"selected_date_count":200},
    }
    monkeypatch.setattr(builder.selected,"_load_mapping",lambda path,label:rows[path.name])
    monkeypatch.setattr(builder.selected,"_validate_completed_day",lambda **kw: {})
    guard=dict(git_revision=revision,exit_code=0,termination_reason=None,memory_max="100G",lock_name="heavy_task",
        watchdog=dict(enabled=True,triggered=False,timeout_seconds=600,check_interval_seconds=30))
    monkeypatch.setattr(builder.selected.result_builder,"resolve_guard_report",lambda p:(p,guard))
    result=builder.build_result(tmp_path,tmp_path/'guard.json',revision)
    assert result['business_correctness_passed'] is True
    assert result['performance_passed'] is passed
    rows['run_summary.json']['reused_dates']=[day]
    assert builder.build_result(tmp_path,tmp_path/'guard.json',revision)['passed'] is False


@pytest.mark.parametrize("local_children", [False, True])
def test_daily_publication_keeps_package_at_owning_run_path(tmp_path, monkeypatch, local_children):
    module = runner()
    spec = importlib.util.spec_from_file_location("day_publish_fixture", ROOT / "因子/algobench/tests/test_open5m_selected_date_calibration.py")
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    output = tmp_path / "out"
    day = "2026-04-22"
    row = fixture._publish_day(output, day, .4, "u")
    receipt = json.loads(Path(row["receipt_path"]).read_text())
    Path(row["input_receipt_path"]).unlink()
    receipt.pop("selected_dates_sha256")
    receipt.pop("input_receipt_sha256")
    Path(row["receipt_path"]).write_text(json.dumps(receipt))
    identity = {key: receipt[key] for key in module.day_runner.RESUME_IDENTITY_FIELDS}
    identity["date"] = day
    scratch = tmp_path / "scratch" / f"date={day}"
    child = (scratch.parent if local_children else output) / ".day_runs" / f"date={day}"
    child.mkdir(parents=True)
    scratch.mkdir(parents=True)
    (scratch / "scheduler_manifest.jsonl").write_text('{}\n')
    for name, data in {
        "run_summary.json":dict(status="complete",business_exit_code=0,business_revision="a"*40,
            rows=dict(order=1,trade=2,cancel=3,events=6),evidence_stock_days=1,no_evidence_stock_days=0),
        "business_correctness.json":{"passed":True},
        "scratch_inventory.json":{"orphan_files":[]},
    }.items():
        (child / name).write_text(json.dumps(data))
    original_replace = module.os.replace
    def replace_files_only(source, destination):
        assert not Path(source).is_dir(), "published package must keep its directory"
        return original_replace(source, destination)
    monkeypatch.setattr(module.os, "replace", replace_files_only)
    actual = module._publish_child_day(output_root=output,scratch_root=scratch.parent,
        child_root=child,scratch_day=scratch,day=day,expected_identity=identity,
        expected_metadata={"stock_days":1},selected_dates_sha256="d"*64,daily_output_root=output)
    assert actual["sha256"] == row["sha256"]
    assert Path(actual["path"]).exists()
    assert (output / "daily_evidence" / f"date={day}" / "scheduler_manifest.jsonl").exists()
    assert not child.exists() and not scratch.exists()


def test_completed_day_requires_a_receipt_bound_f40_archive(tmp_path):
    from test_open5m_selected_date_calibration import _publish_day
    module = runner()
    day = "2026-04-22"
    row = _publish_day(tmp_path / "out", day, .4, "u")
    root = Path(row["path"]).parent
    receipt = json.loads(Path(row["receipt_path"]).read_text())
    identity = {key: receipt[key] for key in module.day_runner.RESUME_IDENTITY_FIELDS}
    summary = {"status": "complete", "business_revision": receipt["business_revision"],
        "correctness": {"checks": {"f40_source_capture": False}}}
    (root / "day_summary.json").write_text(json.dumps(summary))
    kwargs = dict(output_root=tmp_path / "out", day=day, expected_identity=identity, selected_dates_sha256="d" * 64)
    assert module._validate_completed_day(**kwargs) is not None
    summary["correctness"]["checks"]["f40_source_capture"] = True
    (root / "day_summary.json").write_text(json.dumps(summary))
    assert module._validate_completed_day(**kwargs) is None
