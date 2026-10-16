from copy import deepcopy
import json
import os
import subprocess
import sys
from itertools import count
from pathlib import Path

import pytest

from algobench.formal_factor_run_schedule import ReceiptStore, FactorController, SOURCES, validate_performance_gate
from algobench.formal_model328_manifest import OLD_REGISTRY, load_feature_manifest, source_columns, content_hash
from algobench.ml.artifacts import sha256_file


@pytest.mark.parametrize("entry", ["run_szse_model328_factor_recompute", "run_szse_model328_factor_benchmark"])
def test_business_entry_owns_mounted_namespace_before_first_object_upload(tmp_path, monkeypatch, entry):
    import importlib
    from types import SimpleNamespace
    from algobench import formal_model328_sources, formal_factor_performance_contract
    from algobench.prescreen_runtime import ObjectPublication
    module = importlib.import_module(entry)
    day = "2025-11-18"
    root = tmp_path / "mount" / "fresh-business"
    class FirstObjectSeen(Exception):
        pass
    class Publisher(ObjectPublication):
        def upload(self, source, target):
            assert root.is_dir(), "首次直接上传前，混合文件/对象运行须有本账户创建的目录"
            assert Path(target).is_relative_to(root)
            raise FirstObjectSeen
    publisher = Publisher(str(tmp_path / "mount"), "alias/bucket")
    paths = {}
    for name in ("feature_manifest", "input_preflight", "benchmark_dates", "resource_config"):
        paths[name] = tmp_path / (name + ".json")
        paths[name].write_text("{}")
    args = SimpleNamespace(**paths, output_root=root, hot_root=tmp_path / "hot",
        scratch_root=tmp_path / "scratch", expected_revision="revision", attempt="fresh", date=day,
        role="optimized", performance_policy="record_only", priority_dates_file=paths["benchmark_dates"], resume=False)
    monkeypatch.setattr(module.subprocess, "check_output", lambda *a, **k: "revision\n")
    monkeypatch.setattr(module, "load_feature_manifest", lambda *a: {})
    monkeypatch.setattr(module, "load_priority_dates", lambda *a: [])
    monkeypatch.setattr(module, "build_run_identity", lambda *a: dict(canonical_dates=[day], model_columns=[]))
    monkeypatch.setattr(module, "object_publication_settings", lambda *a: publisher)
    monkeypatch.setattr(module, "observe_scope_resources", lambda: {}, raising=False)
    monkeypatch.setattr(module, "cache_identity", lambda: {}, raising=False)
    monkeypatch.setattr(formal_factor_performance_contract, "business_code_identity", lambda *a: {})
    monkeypatch.setattr(module, "business_code_identity", lambda *a: {}, raising=False)
    adapters = lambda *a: dict.fromkeys(SOURCES, object())
    monkeypatch.setattr(formal_model328_sources, "source_adapters", adapters)
    monkeypatch.setattr(module, "source_adapters", adapters, raising=False)
    monkeypatch.setenv("NUMPY_MADVISE_HUGEPAGE", "0")
    with pytest.raises(FirstObjectSeen):
        module.run(args)


@pytest.mark.parametrize("entry", ["run_szse_model328_factor_recompute", "run_szse_model328_factor_benchmark"])
@pytest.mark.parametrize("override", [None, "1"])
def test_fresh_business_entry_configures_numpy_before_import(entry, override):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    environment = dict(os.environ)
    environment.pop("NUMPY_MADVISE_HUGEPAGE", None)
    if override is not None:
        environment["NUMPY_MADVISE_HUGEPAGE"] = override
    code = (f"import sys; sys.path.insert(0, {str(scripts)!r}); import {entry}; "
            "import numpy, os, json; print(json.dumps([os.environ['NUMPY_MADVISE_HUGEPAGE'], "
            "numpy._core.multiarray._get_madvise_hugepage()]))")
    completed = subprocess.run([sys.executable, "-c", code], env=environment, text=True,
                               capture_output=True, check=True, timeout=30)
    assert json.loads(completed.stdout) == [override or "0", override == "1" and sys.platform.startswith("linux")]


@pytest.mark.parametrize("policy", [True, "0", None])
def test_business_identity_rejects_numpy_allocation_policy_mismatch(monkeypatch, policy):
    import importlib.util
    path = Path(__file__).resolve().parents[3] / "scripts/run_szse_model328_factor_recompute.py"
    spec = importlib.util.spec_from_file_location("model328_memory_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("NUMPY_MADVISE_HUGEPAGE", "0")
    with pytest.raises(ValueError, match="allocation policy"):
        module.build_run_identity(dict(status="accepted", l2_sql_calls=0, scoring_calls=0, revision="same"),
                                  {}, [], {}, {"numpy_madvise_hugepage": policy}, "same")


@pytest.mark.parametrize("entry", ["run_szse_model328_factor_recompute", "run_szse_model328_factor_benchmark"])
@pytest.mark.parametrize("override", [None, "1"])
def test_fresh_business_entry_configures_mimalloc_before_native_imports(entry, override):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    environment = dict(os.environ)
    environment.pop("MIMALLOC_ALLOW_THP", None)
    if override is not None:
        environment["MIMALLOC_ALLOW_THP"] = override
    code = (f"import sys; sys.path.insert(0, {str(scripts)!r}); import {entry}; "
            "from algobench.formal_raw_bank_startup import native_allocation_environment; "
            "import json; print(json.dumps(native_allocation_environment()))")
    completed = subprocess.run([sys.executable, "-c", code], env=environment, text=True,
                               capture_output=True, check=True, timeout=30)
    observed = json.loads(completed.stdout)
    assert observed["environment"]["MIMALLOC_ALLOW_THP"] == (override or "0")
    if sys.platform == "linux" and override is None:
        assert observed["process_thp_enabled"] == 0


@pytest.mark.parametrize("policy", [True, "0", None])
def test_business_identity_rejects_mimalloc_allocation_policy_mismatch(monkeypatch, policy):
    import importlib.util
    path = Path(__file__).resolve().parents[3] / "scripts/run_szse_model328_factor_recompute.py"
    spec = importlib.util.spec_from_file_location("model328_native_memory_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("NUMPY_MADVISE_HUGEPAGE", "0")
    monkeypatch.setenv("MIMALLOC_ALLOW_THP", "0")
    with pytest.raises(ValueError, match="mimalloc allocation policy"):
        module.build_run_identity(dict(status="accepted", l2_sql_calls=0, scoring_calls=0, revision="same"),
                                  {}, [], {}, {"mimalloc_allow_thp": policy}, "same")


def test_total_startup_rejects_a_preflight_from_another_revision():
    import importlib.util
    path = Path(__file__).resolve().parents[3] / "scripts/run_szse_model328_factor_recompute.py"
    spec = importlib.util.spec_from_file_location("model328_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(ValueError, match="different deployed revision"):
        module.build_run_identity(dict(status="accepted", l2_sql_calls=0, scoring_calls=0, revision="old"),
                                  {}, [], {}, {}, "new")

DATES = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]


@pytest.fixture
def setup(tmp_path):
    manifest = load_feature_manifest(OLD_REGISTRY.parent.parent / "因子/algobench/configs/szse_model328_feature_manifest_v1.json")
    identity = dict(canonical_dates=DATES, priority_dates=[DATES[1], DATES[0]],
        scientific_identity={"frozen": "science"}, resource_configs={"workers": 12}, revision="test",
        model_columns=[x["model_column"] for x in manifest["features"]],
        stock_keys_sha256={day: day for day in DATES})
    store = ReceiptStore(tmp_path / "durable", tmp_path / "hot", identity, manifest)
    runs = {}
    def sample(day, attempt):
        return dict(date=day, source="model328", date_class="pressure" if day in identity["priority_dates"] else "ordinary",
            columns=identity["model_columns"], identity=identity, attempt=attempt, fresh_process=True,
            business_correctness_passed=True, resource_passed=True, complete_business_timing=True,
            profile_instrumented=False, performance_passed=True, business_wall_seconds=250.,
            source_receipts={name: name for name in SOURCES})
    ordinary = {}
    for day in DATES[2:]:
        ordinary[day] = []
        for i in range(3):
            key = f"{day}-{i}"
            ordinary[day].append(key)
            runs[key] = sample(day, key)
    pressure = {}
    for day in identity["priority_dates"]:
        pressure[day] = dict(baseline=day + "-base", optimized=day + "-opt", output_equivalent=True, bottleneck_evidence="measured")
        for suffix in ("base", "opt"):
            runs[day + "-" + suffix] = sample(day, day + "-" + suffix)
            runs[day + "-" + suffix]["business_wall_seconds"] = 600.
    gate = dict(status="accepted", identity=identity, ordinary_samples=ordinary, pressure_comparisons=pressure)
    return store, gate, runs


def artifact_receipt(store, day, source, attempt, *, seconds=100.):
    artifacts = []
    for role in ("panel", "audit", "manifest"):
        path = store.root / source / day / (role + ".data")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{source}/{day}/{role}", encoding="utf-8")
        artifacts.append(dict(path=str(path), sha256=sha256_file(path), role=role))
    receipt = dict(date=day, source=source, attempt=attempt, status="accepted",
        run_identity_sha256=store.identity_hash, stock_keys_sha256=store.identity["stock_keys_sha256"][day],
        columns=store.identity["model_columns"] if source == "model328" else list(source_columns(store.manifest, source)),
        artifacts=artifacts, business_correctness_passed=True, resource_passed=True)
    if source == "model328":
        pressure = day in store.identity["priority_dates"]
        receipt.update(date_class="pressure" if pressure else "ordinary", business_wall_seconds=seconds,
            performance_target_kind="best_effort" if pressure else "300s", performance_passed=seconds <= 300.,
            source_receipts={name: store.receipt_hash(day, name) for name in SOURCES})
    return receipt


def controller(setup, calls, *, failed=None, seconds=100., attempt="a"):
    store, gate, runs = setup
    def source(name):
        def execute(day, current_attempt, current_store):
            calls.append((day, name))
            if (day, name) == failed:
                raise RuntimeError("date-local failure")
            return artifact_receipt(current_store, day, name, current_attempt)
        return execute
    return FactorController(store, adapters={name: source(name) for name in SOURCES},
        merge_day=lambda day, attempt, store: artifact_receipt(store, day, "model328", attempt, seconds=seconds),
        attempt=attempt, performance_gate=gate, read_gate_receipt=runs.__getitem__, clock=count(step=seconds).__next__)


def test_heavy_barrier_and_only_failed_source_is_repaired(setup):
    calls = []
    run = controller(setup, calls, failed=(DATES[1], "depth")).run()
    assert not run["complete"]
    assert all(day in DATES[:2] for day, _ in calls)
    assert setup[0].load(DATES[0], "model328") is not None
    repaired = []
    result = controller(setup, repaired, attempt="repair").run()
    assert result["complete"] and not result["failures"]
    assert [pair for pair in repaired if pair[0] in DATES[:2]] == [(DATES[1], "depth")]
    assert [pair[0] for pair in repaired][1::4] == DATES[2:]


def test_half_commit_and_corrupted_artifact_are_never_reused(setup):
    store = setup[0]
    receipt = artifact_receipt(store, DATES[0], "old", "a")
    base = store._base(DATES[0], "old")
    store.write_json(base / "receipt.json", receipt)
    assert store.load(DATES[0], "old") is None
    store.accept(receipt)
    Path(receipt["artifacts"][0]["path"]).write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="artifact path/hash"):
        store.load(DATES[0], "old")


def test_resume_rejects_parameter_or_manifest_drift(setup):
    store = setup[0]
    store.accept(artifact_receipt(store, DATES[0], "old", "a"))
    changed = deepcopy(store.identity)
    changed["scientific_identity"]["frozen"] = "other"
    another = ReceiptStore(store.root, store.hot_root, changed, store.manifest)
    with pytest.raises(ValueError, match="commit marker"):
        another.load(DATES[0], "old")


def test_ordinary_timeout_preserves_correct_results_and_stops_dispatch(setup):
    calls = []
    result = controller(setup, calls, seconds=301.).run()
    assert result["stopped"] and result["failures"][0]["failure_kind"] == "performance"
    assert not any(day in DATES[3:] for day, _ in calls)
    receipt = setup[0].load(DATES[2], "model328")
    assert receipt["business_correctness_passed"] and not receipt["performance_passed"]
    calls.clear()
    assert controller(setup, calls, attempt="repair").run()["stopped"]
    assert calls == []


def test_pressure_above_300_seconds_is_correctly_accepted(setup):
    calls = []
    controller(setup, calls, seconds=600.).run(repair_dates=DATES[:2])
    for day in DATES[:2]:
        receipt = setup[0].load(day, "model328")
        assert receipt["date_class"] == "pressure" and receipt["performance_target_kind"] == "best_effort"


@pytest.mark.parametrize("kind", ["missing_source", "version", "timing", "slow", "repeat", "classification"])
def test_gate_rejects_incomplete_or_changed_samples(setup, kind):
    store, gate, runs = setup
    sample = runs[gate["ordinary_samples"][DATES[2]][0]]
    if kind == "missing_source": sample["source_receipts"].pop("depth")
    elif kind == "version": sample["identity"] = {**store.identity, "revision": "changed"}
    elif kind == "timing": sample["complete_business_timing"] = False
    elif kind == "slow": sample["business_wall_seconds"] = 300.001
    elif kind == "repeat": gate["ordinary_samples"][DATES[2]][1] = gate["ordinary_samples"][DATES[2]][0]
    else: sample["date_class"] = "pressure"
    with pytest.raises(ValueError):
        validate_performance_gate(gate, store.identity, read_receipt=runs.__getitem__)


def test_gate_accepts_exact_300_seconds_boundary(setup):
    store, gate, runs = setup
    for day, keys in gate["ordinary_samples"].items():
        for key in keys: runs[key]["business_wall_seconds"] = 300.
    assert validate_performance_gate(gate, store.identity, read_receipt=runs.__getitem__) is gate


def test_final_commit_time_and_readback_count_toward_day_performance(setup, monkeypatch):
    store = setup[0]
    day = DATES[2]
    for name in SOURCES: store.accept(artifact_receipt(store, day, name, "a"))
    original = store.accept
    current = [299.]
    def commit(receipt):
        digest = original(receipt)
        current[0] += 2.
        return digest
    monkeypatch.setattr(store, "accept", commit)
    receipt = store.accept_completed_day(artifact_receipt(store, day, "model328", "a", seconds=299.),
                                        started=0., fresh_sources=True, clock=lambda:current[0])
    assert receipt["business_correctness_passed"] and not receipt["performance_passed"]
    assert receipt["business_wall_seconds"] == 301.


def test_repair_clock_does_not_replace_complete_ordinary_day_performance(setup):
    store = setup[0]
    day = DATES[2]
    for name in SOURCES: store.accept(artifact_receipt(store, day, name, "original"))
    receipt = store.accept_completed_day(artifact_receipt(store, day, "model328", "repair"),
                                        started=0., fresh_sources=False, clock=lambda:1.)
    assert receipt["business_correctness_passed"] and not receipt["performance_passed"]
    assert not receipt["complete_business_timing"]


def test_automatic_release_runs_after_verified_commit_and_counts_toward_clock(setup):
    store = setup[0]
    day, current, calls = DATES[2], [299.], []
    for name in SOURCES: store.accept(artifact_receipt(store, day, name, "a"))
    def finalize(accepted_store, accepted_day):
        assert accepted_store.load(accepted_day, "model328")["business_correctness_passed"]
        calls.append(accepted_day)
        current[0] += 3.
    result = store.accept_completed_day(artifact_receipt(store, day, "model328", "a"),
        started=0., fresh_sources=True, clock=lambda: current[0], finalize=finalize)
    assert calls == [day]
    assert result["business_wall_seconds"] == 302.
    assert not result["performance_passed"]


def test_interrupted_release_cannot_publish_a_fresh_day_performance_pass(setup):
    store = setup[0]
    day = DATES[2]
    for name in SOURCES: store.accept(artifact_receipt(store, day, name, "a"))
    def interrupted(*args):
        assert not store.load(day, "model328")["complete_business_timing"]
        raise RuntimeError("release interrupted")
    with pytest.raises(RuntimeError, match="interrupted"):
        store.accept_completed_day(artifact_receipt(store, day, "model328", "a"),
            started=0., fresh_sources=True, clock=lambda:280., finalize=interrupted)
    resumed = store.load(day, "model328")
    assert resumed["business_correctness_passed"]
    assert not resumed["performance_passed"] and not resumed["complete_business_timing"]


def recorded_setup(setup):
    store, _, runs = setup
    store.identity["performance_policy"] = "record_only"
    store.identity_hash = content_hash(store.identity)
    key = f"{DATES[2]}-0"
    runs[key].update(role="optimized", performance_passed=False, business_wall_seconds=471.17)
    gate = dict(status="accepted", identity=store.identity, performance_policy="record_only", sample=key,
        equivalence=dict(status="accepted", date=DATES[2], compared_columns=328,
            values_exact=True, nan_positions_exact=True, old_scientific_evidence_sha256="science"))
    return store, gate, runs


def test_recorded_performance_completes_and_reuses_slow_correct_days(setup):
    current = recorded_setup(setup)
    calls = []
    outcome = controller(current, calls, seconds=471.17).run()
    assert outcome["complete"] and not outcome["failures"]
    receipt = current[0].load(DATES[2], "model328")
    assert receipt["business_wall_seconds"] == pytest.approx(471.17)
    assert receipt["business_correctness_passed"] and not receipt["performance_passed"]
    calls.clear()
    assert controller(current, calls, attempt="resume").run()["complete"]
    assert calls == []


def test_resume_finishes_pending_release_without_reusing_a_fresh_timing_claim(setup):
    current = recorded_setup(setup)
    assert controller(current, []).run()["complete"]
    store = current[0]
    day = DATES[2]
    relative = store._base(day, "model328") / "completion_timing.json"
    timing = store.read_json(relative)
    store.write_json(relative, {**timing, "finalization_pending": True, "complete_business_timing": False})
    recomputed, finalized = [], []
    runner = controller(current, recomputed, attempt="resume")
    runner.finalize_day = lambda accepted_store, accepted_day: finalized.append(accepted_day)
    assert runner.run()["complete"]
    assert recomputed == [] and day in finalized
    receipt = store.load(day, "model328")
    assert not receipt["performance_passed"] and not receipt["complete_business_timing"]
    assert receipt["completion_timing"]["finalization_pending"] is False


@pytest.mark.parametrize("fault", ["resource", "science", "partial", "mapping", "equivalence", "identity", "nan", "policy"])
def test_recorded_gate_requires_verified_science_resources_and_complete_sample(setup, fault):
    store, gate, runs = recorded_setup(setup)
    sample = runs[gate["sample"]]
    if fault == "resource": sample["resource_passed"] = False
    elif fault == "science": sample["business_correctness_passed"] = False
    elif fault == "partial": sample["complete_business_timing"] = False
    elif fault == "mapping": sample["columns"] = sample["columns"][:-1]
    elif fault == "equivalence": gate["equivalence"]["values_exact"] = False
    elif fault == "identity": sample["identity"] = {**store.identity, "revision": "changed"}
    elif fault == "nan": sample["business_wall_seconds"] = float("nan")
    else: gate["performance_policy"] = "unknown"
    with pytest.raises(ValueError):
        validate_performance_gate(gate, store.identity, read_receipt=runs.__getitem__)


def test_recorded_performance_repair_retains_partial_timing(setup):
    current = recorded_setup(setup)
    first = controller(current, [], failed=(DATES[2], "depth"), seconds=471.).run()
    assert first["failures"]
    repaired = []
    assert controller(current, repaired, attempt="repair").run()["complete"]
    assert repaired == [(DATES[2], "depth")]
    receipt = current[0].load(DATES[2], "model328")
    assert not receipt["complete_business_timing"] and not receipt["performance_passed"]
