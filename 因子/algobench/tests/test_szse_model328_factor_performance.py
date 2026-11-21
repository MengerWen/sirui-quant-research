from copy import deepcopy
import json
import importlib.util
from pathlib import Path

import pandas as pd
import pytest

from algobench.formal_factor_performance_contract import guard_business_acceptance, compare_complete_days
from algobench.formal_factor_performance_contract import complete_process_sample
from algobench.formal_factor_run_schedule import gate_execution_contract, validate_performance_gate
from test_szse_model328_factor_recompute import setup, controller, DATES


@pytest.mark.parametrize("existing_attempt", [None, "fresh", "previous"])
def test_complete_benchmark_source_accepts_only_its_current_attempt(existing_attempt):
    import run_szse_model328_factor_benchmark as runner
    calls = []
    class Store:
        def load(self, day, source):
            calls.append("full_contract_load")
            return None if existing_attempt is None else dict(attempt=existing_attempt)
        def state(self, day, source, status, **kwargs):calls.append(status)
        def accept(self, receipt):calls.append("complete_accept")
    def adapter(*args):
        calls.append("source_work")
        return {}
    store = Store()
    if existing_attempt == "previous":
        with pytest.raises(ValueError, match="fresh attempt"):
            runner.complete_current_source(store, {"depth":adapter}, "2025-11-18", "depth", "fresh")
        assert calls == ["full_contract_load"]
    elif existing_attempt == "fresh":
        assert runner.complete_current_source(store, {"depth":adapter}, "2025-11-18", "depth", "fresh") == "shared_source_committed"
        assert calls == ["full_contract_load"]
    else:
        assert runner.complete_current_source(store, {"depth":adapter}, "2025-11-18", "depth", "fresh") == "adapter_completed"
        assert calls == ["full_contract_load", "running", "source_work", "computed", "complete_accept"]


def guard(seconds=300.):
    return dict(git_revision="science", mode="systemd", exit_code=0, sentinel_exit_code=0,
        guard_error=None, killed_by_guard=False, termination_reason=None, memory_max="100G", memory_swap_max="0",
        cpu_quota="1600%", watchdog=dict(triggered=False), argv=["factor-business"],
        business_command_timing=dict(schema_version="guard-business-command-timing-v1", exit_code=0,
            command=["factor-business"], active_wall_seconds=seconds, raw_wall_seconds=seconds+60.),
        resource_usage=dict(memory_peak_bytes=10*1024**3, swap_peak_bytes=0),
        resource_evidence={key:dict(status="observed") for key in ("memory_peak_bytes", "swap_peak_bytes", "cpu_usage_seconds", "wall_seconds")},
        scope=dict(events_delta=dict(oom=0, oom_kill=0, max=0)), parent_slice=dict(events_delta=dict(oom=0, oom_kill=0, max=0)))


def test_complete_command_clock_retains_startup_exit_and_freeze_boundary():
    assert guard_business_acceptance(guard(), dict(revision="science")) == 300.
    assert guard_business_acceptance(guard(800.), dict(revision="science")) == 800.


def test_complete_comparison_verifies_panel_object_when_mount_is_unseen(tmp_path, monkeypatch):
    import hashlib
    from algobench.prescreen_runtime import ObjectPublication
    frame = pd.DataFrame(dict(date=["2025-11-18"], code=["000001"], feature=[float("nan")]))
    source = tmp_path / "baseline.parquet"
    frame.to_parquet(source, index=False)
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    remote = tmp_path / "mount/new.parquet"
    calls = []
    def stage(publisher, path, destination, *, expected_sha256, maximum_bytes):
        assert Path(path) == remote and expected_sha256 == digest and maximum_bytes == 64 * 1024**2
        calls.append(path)
        destination.write_bytes(data)
    monkeypatch.setattr(ObjectPublication, "stage_verified", stage)
    base = dict(date="2025-11-18", columns=["feature"], artifacts=[dict(role="panel", path=str(source))])
    sample = {**base, "artifacts":[dict(role="panel", path=str(remote), sha256=digest)],
              "object_publication":dict(mount_root=str(tmp_path / "mount"), prefix="company/bucket")}
    result = compare_complete_days(base, sample, old_evidence=lambda value: {"exactness":["same"]})
    assert result["values_exact"] and result["nan_positions_exact"] and result["rows"] == 1
    assert calls == [str(remote)] and not remote.exists()


@pytest.mark.parametrize("fault", ["exit", "revision", "oom", "swap", "clock", "argv", "unobserved"])
def test_command_acceptance_rejects_missing_or_failed_full_process_evidence(fault):
    document = guard()
    if fault == "exit": document["exit_code"] = 1
    elif fault == "revision": document["git_revision"] = "other"
    elif fault == "oom": document["parent_slice"]["events_delta"]["oom"] = 1
    elif fault == "swap": document["resource_usage"]["swap_peak_bytes"] = 1
    elif fault == "clock": document["business_command_timing"]["active_wall_seconds"] = float("nan")
    elif fault == "argv": document["business_command_timing"]["command"] = ["partial-day"]
    else: document["resource_evidence"]["memory_peak_bytes"]["status"] = "unavailable"
    with pytest.raises(ValueError): guard_business_acceptance(document, dict(revision="science"))


@pytest.mark.parametrize("fault", ["value", "nan", "audit", "columns"])
def test_four_source_equivalence_checks_values_nan_and_scientific_audits(tmp_path, fault):
    frame = pd.DataFrame(dict(date=["2026-04-22"], code=["000001"], feature=[.5], empty=[float("nan")]))
    left, right = tmp_path / "left.parquet", tmp_path / "right.parquet"
    frame.to_parquet(left, index=False)
    if fault == "value": frame.loc[0, "feature"] = .6
    elif fault == "nan": frame.loc[0, "empty"] = 0.
    frame.to_parquet(right, index=False)
    samples = [dict(date="2026-04-22", columns=["feature", "empty"], artifacts=[dict(role="panel", path=str(p))]) for p in (left, right)]
    if fault == "columns": samples[1]["columns"].reverse()
    def evidence(sample):
        return dict(exactness=["changed" if fault == "audit" and sample is samples[1] else "same"], cancel_buy="identity", depth="identity")
    with pytest.raises((ValueError, AssertionError)):
        compare_complete_days(*samples, old_evidence=evidence)


def test_document_commit_preserves_gate_only_with_identical_business_code_and_inputs():
    identity = dict(revision="code-commit", input_preflight_content_sha256="first",
                    business_code=dict(sha256="exact-source"), scientific_identity=dict(parameters="frozen"))
    docs = {**identity, "revision":"report-commit", "input_preflight_content_sha256":"new-preflight"}
    assert gate_execution_contract(identity) == gate_execution_contract(docs)
    docs["business_code"] = dict(sha256="changed-source")
    assert gate_execution_contract(identity) != gate_execution_contract(docs)


@pytest.mark.parametrize("fault", [None, "process", "date", "source_reuse", "precomputed", "profile", "profile_command"])
def test_complete_sample_binds_fresh_four_source_commit_and_guard_exit(setup, tmp_path, fault, monkeypatch):
    store = setup[0]
    controller(setup, [], seconds=10.).run(repair_dates=[DATES[0]])
    store.write_json("resource_history.json", dict(hot_staging_peak_bytes=1000, hot_staging_limit_bytes=8*1024**3, samples=3, violation=None))
    header = dict(fresh_process=True, dates=[DATES[0]], identity=store.identity, profile_instrumented=False,
                  cache_identity={"verified":True}, attempt="a", role="optimized", process_pid=123,
                  source_reuse=False, precomputed_inputs=False)
    if fault == "process": header["fresh_process"] = False
    elif fault == "date": header["dates"].append(DATES[1])
    elif fault == "source_reuse": header["source_reuse"] = True
    elif fault == "precomputed": header["precomputed_inputs"] = True
    elif fault == "profile": header["profile_instrumented"] = True
    document = guard(600.)
    if fault == "profile_command":
        document["argv"] = ["python", "-m", "cProfile", "business.py"]
        document["business_command_timing"]["command"] = document["argv"]
    document["git_revision"] = store.identity["revision"]
    document["resource_usage"]["wall_seconds"] = 601.
    path = tmp_path / "guard.json"
    path.write_text(json.dumps(document))
    if fault:
        with pytest.raises(ValueError, match="fresh complete"):
            complete_process_sample(store, DATES[0], header, document, guard_path=path)
    else:
        sample = complete_process_sample(store, DATES[0], header, document, guard_path=path)
        assert sample["performance_passed"] and sample["date_class"] == "pressure"
        assert sample["business_wall_seconds"] == 600.
        import build_szse_model328_performance_gate as module
        from algobench.ml.artifacts import sha256_file
        output = tmp_path / "sample.json"
        output.write_text(json.dumps(sample))
        reference = dict(path=str(output), sha256=sha256_file(output))
        assert module.read_reference(reference) == sample
        import hashlib
        snapshot = {str(p.resolve()): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
        class Publisher:
            def target(self, p):
                assert Path(p).is_relative_to(tmp_path)
                return str(p)
            def readback_sha256(self, p):
                return hashlib.sha256(snapshot[str(Path(p).resolve())]).hexdigest()
            def read_json(self, p, *, optional=False, with_sha256=False):
                value = snapshot.get(str(Path(p).resolve()))
                if value is None and optional:
                    return None
                document = json.loads(value)
                return (document, hashlib.sha256(value).hexdigest()) if with_sha256 else document
        settings = dict(mount_root=str(tmp_path), prefix="test/bucket")
        def publisher_factory(**kwargs):
            assert kwargs == settings
            return Publisher()
        monkeypatch.setattr(module, "ObjectPublication", publisher_factory, raising=False)
        history = store.root / "resource_history.json"
        history.unlink()
        assert module.read_reference({**reference, "object_publication": settings}) == sample
        direct_sample = {**sample, "object_publication": settings}
        output.write_text(json.dumps(direct_sample))
        snapshot[str(output.resolve())] = output.read_bytes()
        direct_reference = dict(path=str(output), sha256=sha256_file(output))
        assert module.read_reference(direct_reference) == direct_sample
        output.write_text(json.dumps(sample))
        history.write_bytes(snapshot[str(history.resolve())])
        path.write_text(json.dumps(document) + "\n")
        with pytest.raises(ValueError, match="guard evidence changed"):
            module.read_reference(reference)


def test_finalize_reads_committed_metadata_from_object_publication(setup, tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace
    import build_szse_model328_performance_gate as module
    from algobench.prescreen_runtime import ObjectPublication
    store = setup[0]
    controller(setup, [], seconds=10.).run(repair_dates=[DATES[0]])
    store.write_json("resource_history.json", dict(hot_staging_peak_bytes=1000,
        hot_staging_limit_bytes=8*1024**3, samples=3, violation=None))
    header = dict(fresh_process=True, dates=[DATES[0]], identity=store.identity, profile_instrumented=False,
        cache_identity={"verified":True}, attempt="a", role="optimized", process_pid=123,
        source_reuse=False, precomputed_inputs=False, hot_root=str(store.hot_root))
    store.write_json("run_identity.json", store.identity)
    store.write_json("benchmark_startup.json", header)
    document = guard(600.)
    document["git_revision"] = store.identity["revision"]
    document["resource_usage"]["wall_seconds"] = 601.
    guard_path = tmp_path / "guard.json"
    guard_path.write_text(json.dumps(document))
    snapshot = {str(p.resolve()): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    def read_json(self, path, *, optional=False, with_sha256=False):
        value = snapshot.get(str(Path(path).resolve()))
        if value is None and optional:
            return None
        document = json.loads(value)
        return (document, hashlib.sha256(value).hexdigest()) if with_sha256 else document
    def upload(self, source, target):
        snapshot[str(Path(target).resolve())] = Path(source).read_bytes()
    monkeypatch.setattr(ObjectPublication, "read_json", read_json)
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, p:
        hashlib.sha256(snapshot[str(Path(p).resolve())]).hexdigest())
    monkeypatch.setattr(ObjectPublication, "upload", upload)
    monkeypatch.setattr(module, "load_feature_manifest", lambda path: store.manifest)
    monkeypatch.setattr(module, "object_publication_settings", lambda args:
        ObjectPublication(str(tmp_path), "test/bucket"))
    for path in tmp_path.rglob("*"):
        if path.is_file():
            path.unlink()
    args = SimpleNamespace(run_root=store.root, guard_manifest=guard_path,
        feature_manifest=tmp_path / "feature-manifest.json", output=store.root / "sample.json",
        object_publication_prefix="test/bucket", object_publication_mount=tmp_path)
    assert module.finalize(args) == 0
    publisher = ObjectPublication(str(tmp_path), "test/bucket")
    sample = publisher.read_json(args.output)
    assert sample["business_wall_seconds"] == 600.
    assert sample["guard"]["sha256"] == publisher.readback_sha256(guard_path)
    assert sample["resource_history_sha256"] == publisher.readback_sha256(store.root / "resource_history.json")
    assert not guard_path.exists()


def test_date_classification_is_fixed_by_historical_load_before_new_results():
    path = Path(__file__).resolve().parents[3] / "scripts/build_szse_model328_benchmark_dates.py"
    spec = importlib.util.spec_from_file_location("model328_dates", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    dates = sorted([*DATES, "2024-12-30", "2025-04-02", "2026-01-13", "2026-04-22",
                    "2025-05-06", "2025-05-07", "2025-05-08"])
    metrics = [dict(date=day, f40_match_wall_seconds=100+index, f40_candidates=1000+index)
               for index,day in enumerate(dates)]
    pressure, ordinary = module.select_dates(metrics, dates)
    assert pressure[:2] == ["2026-01-13", "2024-12-30"] and len(pressure) == 5
    assert ordinary[:2] == ["2026-04-22", "2025-04-02"] and len(ordinary) == 3
    assert not set(pressure)&set(ordinary)
    with pytest.raises(ValueError, match="exact canonical"):
        module.select_dates(metrics[:-1], dates)


def test_hot_staging_limit_observes_worker_files_and_terminates_only_owned_scope(tmp_path, monkeypatch):
    import algobench.formal_factor_resources as resources
    from test_formal_model328_sources import scope
    monkeypatch.setattr(resources, "observe_scope_resources", scope)
    stopped = []
    monitor = resources.HotStagingMonitor(tmp_path, 5, terminate=lambda:stopped.append(True))
    child = tmp_path / "worker"
    child.mkdir()
    (child / "a").write_bytes(b"1234")
    assert monitor.observe() == 4 and not stopped
    (child / "b").write_bytes(b"56")
    assert monitor.observe() == 6 and stopped == [True]
    assert monitor.violation["scope"] == str(Path(scope()["scope"]))
    assert (tmp_path / "hot-staging-violation.json").is_file()


def test_staging_bytes_counts_nested_files_and_each_hardlink_path(tmp_path):
    import os
    from algobench.formal_factor_resources import staging_bytes
    child = tmp_path / "worker" / "generation"
    child.mkdir(parents=True)
    source = child / "closed"
    source.write_bytes(b"12345")
    (tmp_path / "empty").mkdir()
    (child / "empty-file").write_bytes(b"")
    os.link(source, tmp_path / "second-path")
    assert staging_bytes(tmp_path) == 10
    assert staging_bytes(tmp_path / "absent") == 0
    assert staging_bytes(source) == 0


@pytest.mark.parametrize("kind", ["root", "file", "directory", "dangling"])
def test_staging_bytes_rejects_every_symlink_without_counting_its_target(tmp_path, kind):
    from algobench.formal_factor_resources import SourceFailure, staging_bytes
    target = tmp_path / "outside"
    target.mkdir()
    (target / "data").write_bytes(b"outside")
    root = tmp_path / "staging"
    root.mkdir()
    link = tmp_path / "root-link" if kind == "root" else root / "link"
    destination = root if kind == "root" else target / "data" if kind == "file" else target
    if kind == "dangling": destination = tmp_path / "absent"
    try:
        link.symlink_to(destination, target_is_directory=kind in ("root", "directory"))
    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {error}")
    with pytest.raises(SourceFailure, match="symlink") as error:
        staging_bytes(link if kind == "root" else root)
    assert error.value.failure_kind == "guard"
    assert (target / "data").read_bytes() == b"outside"


def test_staging_bytes_tolerates_verified_file_release_after_enumeration(tmp_path, monkeypatch):
    import algobench.formal_factor_resources as resources
    (tmp_path / "retained").write_bytes(b"123")
    released = tmp_path / "released"
    released.write_bytes(b"12345")
    original = resources.os.scandir
    def scan(directory):
        iterator = original(directory)
        entries = list(iterator)
        for entry in entries:
            if entry.name == "released": released.unlink()
        class Scan:
            def __init__(self): self.entries = iter(entries)
            def __iter__(self): return self
            def __next__(self): return next(self.entries)
            def close(self): iterator.close()
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        return Scan()
    monkeypatch.setattr(resources.os, "scandir", scan)
    assert resources.staging_bytes(tmp_path) == 3
    assert not released.exists()


def test_staging_bytes_propagates_inaccessible_capacity_observation(tmp_path, monkeypatch):
    import algobench.formal_factor_resources as resources
    def denied(directory):
        raise PermissionError("staging is inaccessible")
    monkeypatch.setattr(resources.os, "scandir", denied)
    with pytest.raises(PermissionError, match="inaccessible"):
        resources.staging_bytes(tmp_path)


@pytest.mark.parametrize("dangling", [False, True])
def test_staging_directory_replacement_is_rejected_when_opened(tmp_path, monkeypatch, dangling):
    import os
    import algobench.formal_factor_resources as resources
    if not resources._DIRECTORY_FDS_SUPPORTED:
        pytest.skip("directory descriptors are unavailable")
    root = tmp_path / "staging"
    child = root / "changed"
    child.mkdir(parents=True)
    (child / "original").write_bytes(b"123")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "protected").write_bytes(b"outside")
    original_open = os.open
    before = len(os.listdir("/proc/self/fd"))
    def replace_before_open(path, flags, *, dir_fd=None):
        if path == "changed" and dir_fd is not None:
            child.rename(tmp_path / "retained-original")
            child.symlink_to(tmp_path / "missing" if dangling else outside, target_is_directory=True)
        return original_open(path, flags, dir_fd=dir_fd)
    monkeypatch.setattr(resources.os, "open", replace_before_open)
    with pytest.raises(resources.SourceFailure, match="symlink") as error:
        resources.staging_bytes(root)
    assert error.value.failure_kind == "guard"
    assert len(os.listdir("/proc/self/fd")) == before
    assert (outside / "protected").read_bytes() == b"outside"


def test_staging_closes_directory_descriptor_when_scandir_fails(tmp_path, monkeypatch):
    import os
    import algobench.formal_factor_resources as resources
    if not resources._DIRECTORY_FDS_SUPPORTED:
        pytest.skip("directory descriptors are unavailable")
    before = len(os.listdir("/proc/self/fd"))
    def denied(directory):
        raise PermissionError("cannot open staging iterator")
    monkeypatch.setattr(resources.os, "scandir", denied)
    with pytest.raises(PermissionError):
        resources.staging_bytes(tmp_path)
    assert len(os.listdir("/proc/self/fd")) == before


def test_staging_closes_all_ancestors_after_iterator_cleanup_error(tmp_path, monkeypatch):
    import os
    import algobench.formal_factor_resources as resources
    if not resources._DIRECTORY_FDS_SUPPORTED:
        pytest.skip("directory descriptors are unavailable")
    (tmp_path / "child").mkdir()
    original = os.scandir
    closed, created = [], []
    before = len(os.listdir("/proc/self/fd"))
    def scan(fd):
        iterator = original(fd)
        child = bool(created)
        created.append(fd)
        class Scan:
            def __iter__(self): return self
            def __next__(self):
                if child: raise PermissionError("capacity observation failed")
                return next(iterator)
            def close(self):
                iterator.close()
                closed.append(child)
                if child: raise RuntimeError("iterator cleanup failed")
        return Scan()
    monkeypatch.setattr(resources.os, "scandir", scan)
    with pytest.raises(RuntimeError, match="cleanup failed"):
        resources.staging_bytes(tmp_path)
    assert closed == [True, False]
    assert len(os.listdir("/proc/self/fd")) == before


def test_historical_load_receipts_bind_canonical_content_and_preserve_file_bytes(tmp_path):
    from algobench.formal_model328_manifest import content_hash
    path = Path(__file__).resolve().parents[3] / "scripts/build_szse_model328_benchmark_dates.py"
    spec = importlib.util.spec_from_file_location("model328_load_receipts", path)
    module = importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    receipt = dict(stage="match_1", wall_seconds=75., counts=dict(candidates=123))
    source = tmp_path / "receipt.json"
    source.write_text(json.dumps(receipt,indent=2)+"\n")
    value, file_hash = module.verify_match_receipt(source,content_hash(receipt))
    assert value == receipt and file_hash != content_hash(receipt)
    receipt["counts"]["candidates"] += 1
    source.write_text(json.dumps(receipt))
    with pytest.raises(ValueError,match="content identity"):
        module.verify_match_receipt(source,content_hash(value))
