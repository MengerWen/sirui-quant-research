from dataclasses import asdict
import importlib
from pathlib import Path
import sys

import pytest


@pytest.mark.parametrize("thp", [None, 0, 1])
def test_native_allocation_environment_requires_observed_disabled_thp(monkeypatch, thp):
    from types import SimpleNamespace
    import algobench.formal_raw_bank_startup as startup
    monkeypatch.setattr(startup, "sys", SimpleNamespace(platform="linux"))
    original = Path.read_text
    def read_status(path, *args, **kwargs):
        if path == Path("/proc/self/status"):
            return "Name:\tpython\n" + ("" if thp is None else f"THP_enabled:\t{thp}\n")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", read_status)
    monkeypatch.setenv("MIMALLOC_ALLOW_THP", "0")
    observed = startup.native_allocation_environment()
    assert observed["process_thp_enabled"] == thp
    assert observed["environment"]["MIMALLOC_ALLOW_THP"] == "0"
    assert observed["arrow_memory_pool"] in ("mimalloc", "jemalloc", "system")
    if thp == 0:
        assert startup.native_allocation_environment(require_no_thp=True) == observed
    else:
        with pytest.raises(ValueError, match="disabled process transparent huge pages"):
            startup.native_allocation_environment(require_no_thp=True)

from algobench.config import load_config
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_raw_bank_startup import resolve_scheduler_settings


def test_parameter_preload_uses_the_production_window_identity():
    from algobench.formal_raw_bank_startup import parameter_preload_window
    from algobench.formal_evaluation_specs import default_factor_window_spec
    root = Path(__file__).resolve().parents[3]
    expected = load_formal_evaluation_specs(root/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    assert parameter_preload_window() == expected
    assert expected.spec_hash != default_factor_window_spec().spec_hash

ROOT = Path(__file__).resolve().parents[3]
BASE = ROOT / "因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml"
WINDOWS = ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux 业务 forkserver 生命周期")
def test_completed_day_closes_owned_idle_forkserver_and_can_start_next_day():
    import multiprocessing
    from multiprocessing import forkserver
    from algobench.formal_raw_bank_startup import close_idle_raw_bank_workers
    server = forkserver._forkserver
    previous = list(server._preload_modules)
    multiprocessing.set_forkserver_preload([])
    try:
        for _ in range(2):
            server.ensure_running()
            pid = server._forkserver_pid
            assert (Path("/proc") / str(pid)).exists()
            assert close_idle_raw_bank_workers() is True
            assert server._forkserver_pid is None
            assert not (Path("/proc") / str(pid)).exists()
        assert close_idle_raw_bank_workers() is False
    finally:
        server._stop()
        multiprocessing.set_forkserver_preload(previous)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux 业务 forkserver 生命周期")
def test_worker_runtime_remains_available_while_a_child_is_active():
    import multiprocessing
    from multiprocessing import forkserver
    from algobench.formal_raw_bank_startup import close_idle_raw_bank_workers
    server = forkserver._forkserver
    previous = list(server._preload_modules)
    multiprocessing.set_forkserver_preload([])
    context = multiprocessing.get_context("forkserver")
    finished = context.Event()
    child = context.Process(target=finished.wait)
    try:
        child.start()
        pid = server._forkserver_pid
        with pytest.raises(RuntimeError, match="仍在运行"):
            close_idle_raw_bank_workers()
        assert child.is_alive() and server._forkserver_pid == pid
    finally:
        finished.set()
        child.join(timeout=10)
        assert not child.is_alive()
        close_idle_raw_bank_workers()
        multiprocessing.set_forkserver_preload(previous)


@pytest.mark.parametrize("object_mode", [False, True])
def test_final_factor_panel_reads_its_bound_object_when_mount_is_absent(tmp_path, object_mode):
    import hashlib
    import pandas as pd
    runner = importlib.import_module("run_open5m_raw_bank")
    frame = pd.DataFrame({"date": ["2025-11-18"], "code": ["000001"], "factor": [.25]})
    source = tmp_path / "source.parquet"
    frame.to_parquet(source, index=False)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    target, hot = tmp_path / "invisible/panel.parquet", tmp_path / "hot"
    calls = []
    class Publisher:
        def stage_verified(self, path, local, *, expected_sha256, maximum_bytes):
            calls.append(path)
            assert path == target and expected_sha256 == digest
            assert maximum_bytes == 64 * 1024**2
            local.write_bytes(source.read_bytes())
    actual, identity = runner.read_factor_panel(target if object_mode else source,
        {"panel_parquet_sha256": digest}, object_publication=Publisher() if object_mode else None,
        staging_root=hot)
    pd.testing.assert_frame_equal(actual, frame)
    assert identity == digest and not target.exists()
    assert calls == ([target] if object_mode else [])
    assert not hot.exists() or not list(hot.iterdir())


def test_factor_status_validation_forwards_committed_manifest_reader(tmp_path, monkeypatch):
    runner = importlib.import_module("run_open5m_raw_bank")
    record, publisher = {"manifest_reference": "committed"}, object()
    def resolve(value, **options):
        assert value is record
        assert options == dict(object_publication=publisher, staging_root=tmp_path)
        return dict(factor_status_counts={"factor": {"computed": 2, "skipped": 1}}, no_evidence_stock_count=1)
    monkeypatch.setattr(runner, "resolve_day_manifest", resolve)
    runner.validate_factor_statuses((record,), object_publication=publisher, staging_root=tmp_path)


def test_binding_regression_keeps_full_calendar_and_requires_its_explicit_day():
    from algobench.formal_raw_bank_startup import frozen_formal_calendar
    day = "2026-04-22"
    runtime = dict(binding_regression_only=True, kernel_calibration=dict(dates=[day]))
    calendar = frozen_formal_calendar(runtime, day)
    assert len(calendar) == 601 and day in calendar
    assert (calendar[0], calendar[-1]) == ("2024-01-02", "2026-06-30")
    for selected in (None, "2026-01-13"):
        with pytest.raises(ValueError, match="single explicit date"):
            frozen_formal_calendar(runtime, selected)
    with pytest.raises(ValueError, match="601 dates"):
        frozen_formal_calendar(dict(kernel_calibration=dict(dates=[day])), day)
    assert frozen_formal_calendar(dict(kernel_calibration=dict(dates=calendar)), None) == calendar


@pytest.mark.skipif(importlib.util.find_spec('numba') is None, reason='preloaded full bank requires numba')
def test_preloaded_core_preserves_business_gc_and_full_bank(tmp_path):
    import os
    import subprocess
    code = '''
import gc, sys, weakref
from pathlib import Path
import pytest
enabled = gc.isenabled()
from algobench import formal_raw_bank_worker_startup as prepared
assert gc.isenabled() == enabled
assert prepared.startup_profile['frozen_core_objects'] > 0
class Node: pass
node = Node()
node.cycle = node
reference = weakref.ref(node)
del node
gc.collect()
assert reference() is None
from test_formal_structural_binding import test_full_raw_bank_runs_with_frozen_structural_binding
with pytest.MonkeyPatch.context() as patch:
    test_full_raw_bank_runs_with_frozen_structural_binding(Path(sys.argv[1]), patch)
print('PRELOADED_CORE_FULL_BANK_PASSED')
'''
    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join([str(Path(__file__).parent), *sys.path])
    result = subprocess.run([sys.executable, '-c', code, str(tmp_path)],
        env=env, capture_output=True, text=True, timeout=90,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'PRELOADED_CORE_FULL_BANK_PASSED' in result.stdout


def arguments(tmp_path, monkeypatch, extra=()):
    sys.path.insert(0, str(ROOT / "scripts"))
    runner = importlib.import_module("run_open5m_raw_bank")
    with monkeypatch.context() as patch:
        patch.setattr(runner, "run", lambda args: args)
        args = runner.main(["--config", str(BASE), "--runtime-parameters", "runtime.json",
            "--output-root", str(tmp_path / "run"), "--scratch-root", str(tmp_path / "scratch"),
            "--local-temp-root", str(tmp_path / "hot"), "--expected-revision", "test",
            *extra])
    return runner, args


def test_base_config_separates_l1_namespace_from_cli_output(tmp_path, monkeypatch):
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(tmp_path / "accepted"))
    _, args = arguments(tmp_path, monkeypatch)
    cfg = load_config(BASE)
    assert cfg.output_root == tmp_path / "accepted" / "algobench"
    assert cfg.output_root != args.output_root
    assert cfg.lowlat_src == ROOT / "因子/lowlat/src"
    assert cfg.snapshot_src == ROOT / "lv2_snapshot_workspace/src"
    assert cfg.raw["runtime"] == {"price_scale": 10000, "time_bucket_s": 1}
    assert cfg.stocks == cfg.dates == []
    assert "structural_calibration" not in cfg.raw


def test_reclaim_threshold_requires_enabled_worker_release(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as failure:
        arguments(tmp_path, monkeypatch, ["--worker-reclaim-threshold-mib", "1024"])
    assert failure.value.code == 2
    assert "requires --release-worker-memory" in capsys.readouterr().err


def test_cli_overrides_do_not_inherit_calibration_worker_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(tmp_path / "accepted"))
    monkeypatch.setenv("SIRUI_COMPUTE_WORKERS", "16")
    monkeypatch.setenv("SIRUI_CPU_QUOTA", "16")
    monkeypatch.setenv("SIRUI_MEM_QUOTA_GIB", "120")
    _, args = arguments(tmp_path, monkeypatch)
    values = asdict(resolve_scheduler_settings(load_config(BASE), args))
    assert values["extract_workers"] == 1
    assert values["compute_workers"] == 2
    assert values["streaming_compute_workers_after_extraction"] == 2
    assert values["compute_queue_depth"] == 4
    assert values["parser_threads_per_stream"] == 4
    assert values["materialized_day_limit"] == 1
    assert values["worker_internal_threads"] == 1
    assert values["streaming_next_day_after_extraction"] is False
    assert values["quota"] == {"cpu_cores": 16, "memory_gib": 120}


def test_cli_sets_compute_capacity_for_the_completed_extraction_phase(tmp_path, monkeypatch):
    _, args = arguments(tmp_path, monkeypatch,
        ["--compute-workers", "12", "--compute-workers-after-extraction", "16",
         "--compute-queue-depth", "24"])
    settings = resolve_scheduler_settings(load_config(BASE), args)
    assert settings.compute_workers == 12
    assert settings.streaming_compute_workers_after_extraction == 16


def test_extra_pair_workers_require_reserved_cpu_in_both_settings_entrypoints(tmp_path, monkeypatch):
    from algobench.formal_raw_bank_startup import raw_bank_settings_factory, scheduler_arguments
    monkeypatch.setenv("SIRUI_CPU_QUOTA", "16")
    _, args = arguments(tmp_path, monkeypatch, ["--compute-workers", "12",
        "--compute-workers-after-extraction", "16", "--compute-queue-depth", "24", "--pair-batch-workers", "3"])
    cfg = load_config(BASE)
    with pytest.raises(ValueError, match="unified parser/compute CPU budget"):
        resolve_scheduler_settings(cfg, args)
    with pytest.raises(ValueError, match="unified parser/compute CPU budget"):
        raw_bank_settings_factory(args)(**scheduler_arguments(args))


@pytest.mark.parametrize("variant", ["optimized", "reference"])
def test_cli_reaches_real_window_scheduler_and_consumer(tmp_path, monkeypatch, variant):
    import algobench.formal_panel as panel
    import algobench.formal_raw_bank_startup as startup
    monkeypatch.setattr(startup, 'prepare_worker_parameter_preload', lambda path: None)
    from test_formal_panel_runner import _MultiWindowEngine, _universe, DAY1
    from types import SimpleNamespace
    from algobench.formal_candidate_gates import CandidateGateConfig

    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(tmp_path / "accepted"))
    runner, args = arguments(tmp_path, monkeypatch,
        ["--compute-workers", "3", "--compute-queue-depth", "6", "--execution-variant", variant,
         "--compute-memory-budget-gib", "64", "--compute-memory-bytes-per-input-row", "45000",
         "--publication-workers", "8", "--release-worker-memory", "--worker-reclaim-threshold-mib", "1024",
         "--profile-stock", "002808", "--date", DAY1, "--f40-candidate-spool",
         "--range-priority-code", "000001", "--pair-batch-workers", "3",
         "--compute-workers-after-extraction", "4",
         "--streaming-dispatch-after-extraction", "--streaming-next-day-after-extraction",
         "--feature-manifest", str(ROOT / "因子/algobench/configs/szse_model328_feature_manifest_v1.json"),
         "--local-spool-root", str(tmp_path / "bulk")])
    cfg = load_config(BASE)
    specs = load_formal_evaluation_specs(WINDOWS)
    window = specs.factor_windows["open5m_v1"]
    seen = {}

    class Captured(Exception):
        pass

    class Scheduler:
        def __init__(self, settings, **kwargs):
            seen["settings"] = asdict(settings)

        def register(self, name, consumer, **kwargs):
            seen["consumer"] = consumer.handler
            raise Captured

    class Consumer:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    actual = panel.run_formal_windows
    monkeypatch.setattr(panel, "FormalPanelConsumer", Consumer)

    def bounded(cfg_arg, **kwargs):
        from algobench.formal_f40_execution import current_f40_execution
        from algobench.formal_pair_batch_execution import current_pair_batch_execution
        seen["pair_resources"] = current_pair_batch_execution()
        seen["candidate_spool_root"] = current_f40_execution().candidate_spool_root
        seen["matching_lock"] = current_f40_execution().matching_lock
        assert kwargs["retain_full_day_manifests"] is False
        assert kwargs["object_publication"] is None
        assert kwargs["codes"] is None
        assert kwargs["range_priority_codes_by_date"] == {DAY1: ("000001",)}
        engine = _MultiWindowEngine(window)
        engine.config.candidate_gate_config = CandidateGateConfig()
        engine.config.frozen_gate_bundle_hash = "hash"
        kwargs.update(universe_loader=_universe, scheduler_factory=Scheduler,
            engines={window.window_id: engine},
            require_quote_tick_daily_validation=False)
        return actual(cfg_arg, **kwargs)

    monkeypatch.setattr(runner, "run_formal_windows", bounded)
    with pytest.raises(Captured):
        runner.compute_panel(args, specs, window, [DAY1], ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml",
            SimpleNamespace(gate=CandidateGateConfig(), bundle_sha256="hash"), cfg=cfg)
    assert seen["settings"]["compute_workers"] == 3
    assert seen["settings"]["compute_queue_depth"] == 6
    assert seen["settings"]["worker_internal_threads"] == 1
    assert seen["settings"]["streaming_memory_budget_bytes"] == 64 * 1024**3
    assert seen["settings"]["streaming_memory_bytes_per_input_row"] == 45000
    assert seen["settings"]["derived_publication_workers"] == 8
    assert seen["settings"]["streaming_dispatch_after_extraction"] is True
    assert seen["settings"]["streaming_next_day_after_extraction"] is True
    assert seen["settings"] == asdict(resolve_scheduler_settings(cfg, args))
    consumer = seen["consumer"]
    assert consumer.cfg is cfg
    assert consumer.window_spec == window
    assert consumer.output_root == args.output_root
    assert consumer.derived_scratch_root == args.scratch_root
    assert consumer.event_replay_mode == ("legacy" if variant == "reference" else "fused")
    assert consumer.pair_scoring_mode == ("store" if variant == "reference" else "stream")
    assert consumer.response_execution_mode == ("legacy" if variant == "reference" else "optimized")
    assert consumer.capture_exactness_evidence is True
    assert consumer.release_worker_memory is True
    assert consumer.worker_reclaim_threshold_bytes == 1024**3
    assert consumer.profile_code == "002808"
    assert consumer.profile_date == DAY1
    assert consumer.profile_output == args.output_root / "stock_profile.pstats"
    assert consumer.frozen_parameters_path == args.runtime_parameters
    assert consumer.feature_manifest_path == args.feature_manifest
    spool = Path(seen["candidate_spool_root"])
    assert spool.name == "f40-candidates"
    assert spool.parent.parent == args.local_spool_root
    assert Path(seen["matching_lock"]).parent.parent == args.local_temp_root
    assert seen["pair_resources"].workers == 3
    assert Path(seen["pair_resources"].parallel_lock).parent.parent == args.local_temp_root
    assert not spool.parent.exists()


def test_events_converter_receives_configured_scale_and_explicit_continuous_policy(tmp_path, monkeypatch):
    import algobench.data as data
    import lowlat.events as events
    import pandas as pd
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(tmp_path / "accepted"))
    seen = {}
    def convert(*args, **kwargs):
        seen.update(kwargs)
        return pd.DataFrame()
    monkeypatch.setattr(events, "events_from_tables", convert)
    data.events_from_tables(pd.DataFrame(), pd.DataFrame(), pd.DataFrame(),
        load_config(BASE), continuous_only=False)
    assert seen["price_scale"] == 10000
    assert seen["continuous_only"] is False


def test_runtime_receipt_binds_actual_interpreter_prefix_version_and_file(tmp_path):
    import json
    from algobench.formal_raw_bank_startup import python_runtime_identity, file_identity
    path = tmp_path / "runtime.json"
    receipt = dict(passed=True, target=sys.prefix, staged_runtime=dict(version=sys.version))
    path.write_text(json.dumps(receipt), encoding="utf-8")
    assert python_runtime_identity(path) == dict(executable=sys.executable, prefix=sys.prefix,
        version=sys.version, dependency_copy=file_identity(path))
    for change in (dict(passed=False), dict(target=str(tmp_path)), dict(staged_runtime=dict(version="different"))):
        path.write_text(json.dumps({**receipt, **change}), encoding="utf-8")
        with pytest.raises(ValueError, match="Python runtime"):
            python_runtime_identity(path)
def test_active_cprofile_is_excluded_from_performance_samples():
    import cProfile
    from algobench.formal_raw_bank_startup import profiling_active
    profiler = cProfile.Profile()
    assert profiler.runcall(profiling_active) is True


def test_boundary_cpu_is_excluded_from_performance_samples(monkeypatch):
    from algobench.formal_raw_bank_startup import profiling_active
    monkeypatch.setenv('SIRUI_FACTOR_BOUNDARY_CPU_ROOT', '/tmp/boundary-cpu-test')
    assert profiling_active() is True


def test_monitoring_tool_is_excluded_even_without_legacy_profile(monkeypatch):
    from types import SimpleNamespace
    from algobench import formal_raw_bank_startup as startup
    monkeypatch.setattr(startup.sys, "getprofile", lambda: None)
    monkeypatch.setattr(startup.sys, "gettrace", lambda: None)
    monkeypatch.setattr(startup.sys, "monitoring", SimpleNamespace(
        get_tool=lambda tool: "cProfile" if tool == 2 else None), raising=False)
    assert startup.profiling_active() is True
    monkeypatch.setattr(startup.sys.monitoring, "get_tool", lambda tool: None)
    assert startup.profiling_active() is False
