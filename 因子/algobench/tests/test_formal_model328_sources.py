import json
from pathlib import Path
from types import SimpleNamespace
import time
import threading

import numpy as np
import pandas as pd
import pytest

from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES
from algobench.formal_model328_manifest import load_feature_manifest, source_columns, content_hash
from algobench.formal_factor_resources import validate_scope_resources, SourceFailure
from algobench import formal_model328_sources as module

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-04-22"


def test_universe_reuse_preserves_frozen_identity_and_returns_independent_lists(monkeypatch):
    instance=module.ModelSources.__new__(module.ModelSources)
    instance.cfg=object()
    instance.identity={'stock_keys_sha256':{DAY:content_hash(['000001','000002'])}}
    calls=[]
    monkeypatch.setattr(module,'load_formal_universe',lambda cfg,dates:calls.append(dates) or pd.DataFrame({'code':['000002','000001']}))
    first=instance.codes(DAY);first.reverse()
    assert instance.codes(DAY)==['000001','000002'] and calls==[[DAY]]
    instance._codes_by_day={}
    instance.identity['stock_keys_sha256'][DAY]='changed'
    with pytest.raises(SourceFailure,match='universe changed'):
        instance.codes(DAY)


def resources():
    return json.loads((ROOT / "configs/szse_model328_resources_v1.json").read_text())


def scope():
    return dict(scope="/sys/fs/cgroup/user.slice/guard-model328.scope", memory_max_bytes=100*1024**3,
                memory_peak_bytes=10000, swap_current_bytes=0, cpu_cores=16, events=dict(oom=0, oom_kill=0, max=0))


def fixture(tmp_path, monkeypatch):
    manifest = load_feature_manifest(ROOT / "configs/szse_model328_feature_manifest_v1.json")
    identity = dict(canonical_dates=[DAY], priority_dates=[DAY], stock_keys_sha256={DAY:content_hash(["000001", "000002"])})
    store = ReceiptStore(tmp_path / "output", tmp_path / "hot", identity, manifest)
    monkeypatch.setattr(module, "observe_scope_resources", scope)
    instance = module.ModelSources.__new__(module.ModelSources)
    instance.identity, instance.manifest, instance.resources = identity, manifest, resources()
    instance.day_clocks = {DAY:time.perf_counter()}
    instance.codes = lambda day: ["000001", "000002"]
    return instance, store


@pytest.mark.parametrize("failed", [None, "depth"])
def test_shared_auxiliary_sources_publish_concurrently_and_keep_source_failures(tmp_path, monkeypatch, failed):
    instance, store = fixture(tmp_path, monkeypatch)
    instance.begin = lambda day: None
    payloads = {source: (object(), object(), {}, {}) for source in ("cancel_buy", "cancel_sell", "depth")}
    instance.pending_auxiliary = {(DAY, "first", source): payload for source, payload in payloads.items()}
    barrier = threading.Barrier(3)
    published = []
    def publish(store, day, source, attempt, panel, audit, acceptance, measured, resources):
        assert panel is payloads[source][0] and audit is payloads[source][1]
        barrier.wait(timeout=10)
        published.append(source)
        if source == failed:
            raise SourceFailure("depth publication failed", "date_local")
        return dict(source=source, attempt=attempt)
    monkeypatch.setattr(module, "publish_source", publish)
    assert instance.cancel("buy", DAY, "first", store)["source"] == "cancel_buy"
    assert instance.cancel("sell", DAY, "first", store)["source"] == "cancel_sell"
    if failed:
        with pytest.raises(SourceFailure, match="depth publication failed"):
            instance.depth(DAY, "first", store)
    else:
        assert instance.depth(DAY, "first", store)["source"] == "depth"
    assert sorted(published) == sorted(payloads)
    assert not instance.pending_auxiliary and not instance.auxiliary_publications


def test_shared_auxiliary_publication_preserves_accepted_sources(tmp_path, monkeypatch):
    instance, store = fixture(tmp_path, monkeypatch)
    instance.pending_auxiliary = {(DAY, "first", source): (object(), object(), {}, {})
                                  for source in ("cancel_buy", "cancel_sell", "depth")}
    monkeypatch.setattr(store, "load", lambda day, source: {} if source == "cancel_sell" else None)
    published = []
    def publish(*args):
        published.append(args[2])
        return dict(source=args[2])
    monkeypatch.setattr(module, "publish_source", publish)
    assert instance.shared_source_receipt(DAY, "first", "cancel_buy", store)["source"] == "cancel_buy"
    assert instance.shared_source_receipt(DAY, "first", "depth", store)["source"] == "depth"
    assert instance.shared_source_receipt(DAY, "first", "cancel_sell", store) is None
    assert sorted(published) == ["cancel_buy", "depth"]


@pytest.mark.parametrize("failed", [None, "depth"])
def test_auxiliary_publication_overlaps_old_acceptance_with_bounded_file_workers(tmp_path, monkeypatch, failed):
    instance, store = fixture(tmp_path, monkeypatch)
    auxiliary = {source: (object(), object(), {}, {}) for source in ("cancel_buy", "cancel_sell", "depth")}
    barrier = threading.Barrier(4)
    workers = []
    def publish(store, day, source, attempt, *payload):
        workers.append(payload[-1]["scheduler"]["derived_publication_workers"])
        barrier.wait(timeout=10)
        if source == failed:
            raise SourceFailure("depth publication failed", "date_local")
        return dict(source=source)
    def accept_old(*args):
        barrier.wait(timeout=10)
        return dict(source="old")
    monkeypatch.setattr(module, "publish_source", publish)
    monkeypatch.setattr(instance, "publish_accepted_old", accept_old)
    accepted = []
    monkeypatch.setattr(store, "accept", lambda receipt: accepted.append(receipt["source"]))
    result = instance.publish_shared_day(DAY, "first", store, auxiliary, tmp_path / "old", tmp_path / "old-hot")
    assert result == dict(source="old")
    assert workers == [1, 1, 1]
    assert sorted(accepted) == sorted(source for source in auxiliary if source != failed)
    assert sum(workers) + instance.resources["order_audit_workers"] + 1 <= instance.resources["cpu_cores"]
    assert instance.shared_source_receipt(DAY, "first", "cancel_buy", store)["source"] == "cancel_buy"
    assert instance.shared_source_receipt(DAY, "first", "cancel_sell", store)["source"] == "cancel_sell"
    if failed:
        with pytest.raises(SourceFailure, match="depth publication failed"):
            instance.shared_source_receipt(DAY, "first", "depth", store)
    else:
        assert instance.shared_source_receipt(DAY, "first", "depth", store)["source"] == "depth"


@pytest.mark.parametrize("failed_auxiliary", [None, "depth"])
def test_old_fatal_acceptance_keeps_complete_independent_auxiliary_commits(tmp_path, monkeypatch, failed_auxiliary):
    instance, store = fixture(tmp_path, monkeypatch)
    payloads = {}
    for source in ("cancel_buy", "cancel_sell", "depth"):
        columns = list(source_columns(store.manifest, source))
        panel = pd.DataFrame([dict(date=DAY, code=code, **dict.fromkeys(columns, .25)) for code in instance.codes(DAY)])
        payloads[source] = (panel, panel[["date", "code"]], dict(rows=2, columns=len(columns)), {})
    barrier = threading.Barrier(4)
    original = module.publish_source
    def publish(store, day, source, *args):
        barrier.wait(timeout=10)
        if source == failed_auxiliary:
            raise SourceFailure("auxiliary publication failed", "date_local")
        return original(store, day, source, *args)
    original_error = SourceFailure("old independent scientific acceptance failed", "global_contract")
    def fail_old(*args):
        barrier.wait(timeout=10)
        raise original_error
    monkeypatch.setattr(module, "publish_source", publish)
    monkeypatch.setattr(instance, "publish_accepted_old", fail_old)
    original_accept, counts = store.accept, {}
    def accept_once(receipt):
        source = receipt["source"]
        counts[source] = counts.get(source, 0) + 1
        assert counts[source] == 1
        return original_accept(receipt)
    monkeypatch.setattr(store, "accept", accept_once)
    with pytest.raises(SourceFailure) as captured:
        instance.publish_shared_day(DAY, "first", store, payloads, tmp_path / "old", tmp_path / "old-hot")
    assert captured.value is original_error
    reopened = ReceiptStore(store.root, tmp_path / "reopened-hot", store.identity, store.manifest)
    assert reopened.load(DAY, "old") is None
    for source in payloads:
        if source == failed_auxiliary:
            assert reopened.load(DAY, source) is None
            state = reopened.read_json(reopened._base(DAY, source) / "state.json")
            assert state["status"] == "failed" and state["failure_kind"] == "date_local"
        else:
            assert reopened.load(DAY, source)["source"] == source
    assert not instance.auxiliary_publications
    assert counts == {source:1 for source in payloads if source != failed_auxiliary}


def test_shared_source_durable_acceptance_failure_keeps_global_classification(tmp_path, monkeypatch):
    instance, store = fixture(tmp_path, monkeypatch)
    payloads = {source: (object(), object(), {}, {}) for source in ("cancel_buy", "cancel_sell", "depth")}
    monkeypatch.setattr(module, "publish_source", lambda store, day, source, *args: dict(source=source))
    monkeypatch.setattr(instance, "publish_accepted_old", lambda *args: dict(source="old"))
    accepted = []
    def accept(receipt):
        if receipt["source"] == "depth":raise ValueError("durable artifact bytes differ")
        accepted.append(receipt["source"])
    monkeypatch.setattr(store, "accept", accept)
    with pytest.raises(SourceFailure) as captured:
        instance.publish_shared_day(DAY, "fresh", store, payloads, tmp_path / "old", tmp_path / "old-hot")
    assert captured.value.failure_kind == "global_contract"
    assert sorted(accepted) == ["cancel_buy", "cancel_sell"]


@pytest.mark.parametrize("old_failure", [None, "date_local", "global_contract"])
def test_shared_commit_followed_by_attempt_state_failure_stops_the_complete_day(tmp_path, monkeypatch, old_failure):
    instance, store = fixture(tmp_path, monkeypatch)
    payloads = {}
    for source in ("cancel_buy", "cancel_sell", "depth"):
        columns = list(source_columns(store.manifest, source))
        panel = pd.DataFrame([dict(date=DAY, code=code, **dict.fromkeys(columns, .25)) for code in instance.codes(DAY)])
        payloads[source] = (panel, panel[["date", "code"]], dict(rows=2, columns=len(columns)), {})
    original_write = store.write_json
    def write(relative, document):
        if Path(relative).name == "depth.json" and document.get("status") == "accepted":
            raise OSError("attempt state publication failed after COMMIT")
        return original_write(relative, document)
    monkeypatch.setattr(store, "write_json", write)
    old_error = SourceFailure("old source failed", old_failure) if old_failure else None
    def old(*args):
        if old_error is not None:raise old_error
        return dict(source="old")
    monkeypatch.setattr(instance, "publish_accepted_old", old)
    with pytest.raises(SourceFailure) as captured:
        instance.publish_shared_day(DAY, "fresh", store, payloads, tmp_path / "old", tmp_path / "old-hot")
    assert captured.value.failure_kind == "global_contract"
    if old_failure == "global_contract":assert captured.value is old_error
    else:assert isinstance(captured.value.__cause__, OSError)
    reopened = ReceiptStore(store.root, tmp_path / "reopened-hot", store.identity, store.manifest)
    assert all(reopened.load(DAY, source)["source"] == source for source in payloads)
    assert reopened.load(DAY, "old") is None
    state = reopened.read_json(reopened._base(DAY, "depth") / "state.json")
    assert state["status"] == "failed" and state["failure_kind"] == "global_contract"


@pytest.mark.parametrize("use_staged_panels", [False, True])
def test_all_four_source_panels_merge_in_frozen_328_order_and_keep_nan(tmp_path, monkeypatch, use_staged_panels):
    instance, store = fixture(tmp_path, monkeypatch)
    expected = []
    for index, source in enumerate(SOURCES):
        columns = list(source_columns(store.manifest, source))
        values = np.arange(len(columns))/1000. + index/10.
        values[-1] = np.nan
        expected.extend(values)
        panel = pd.DataFrame([dict(date=DAY, code=code, **dict(zip(columns, values))) for code in instance.codes(DAY)])
        receipt = module.publish_source(store, DAY, source, "first", panel, panel[["date", "code"]],
                                        dict(rows=2, columns=len(columns)), {}, resources(),
                                        keep_staged_panel=use_staged_panels)
        store.accept(receipt)
    if use_staged_panels:
        receipt = module.merge_factor_sources(store, DAY, "first", codes=instance.codes(DAY),
                                               started=module.business_clock(), use_staged_panels=True)
    else:
        receipt = instance.merge(DAY, "first", store)
    store.accept(receipt)
    artifact = next(item for item in receipt["artifacts"] if item["role"] == "panel")
    frame = pd.read_parquet(artifact["path"])
    assert frame.columns.tolist() == ["date", "code", *[item["model_column"] for item in store.manifest["features"]]]
    np.testing.assert_array_equal(frame.iloc[0, 2:].to_numpy(float), expected)
    assert store.load(DAY, "model328")["source_receipts"] == {source: store.receipt_hash(DAY, source) for source in SOURCES}


def test_standalone_native_merge_authenticates_arrays_column_order_and_gap_rows(tmp_path):
    import hashlib
    import subprocess
    import pyarrow as pa
    import pyarrow.parquet as pq
    from algobench.formal_factor_merge_native import panel_merger
    build = panel_merger()
    if build is None:
        pytest.skip('requires the native panel merger')
    codes = ['000001','000002','000003']
    spec = dict(date=DAY,codes=codes,gap_codes=[codes[-1]],model_columns=list(reversed(SOURCES)),sources={})
    for source in SOURCES:
        frame = pd.DataFrame(dict(date=[DAY]*3,code=codes,value=[0.,0.,np.nan]))
        table = pa.Table.from_pandas(frame,preserve_index=False)
        table = table.set_column(2,table.schema.field(2),pa.array([-0.,float('nan'),None],type=pa.float64()))
        path = tmp_path/(source+'.parquet')
        pq.write_table(table,path)
        spec['sources'][source] = dict(path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            features=[dict(original_column='value',model_column=source)])
    def run():
        return subprocess.run([build[0]],input=json.dumps(spec).encode(),capture_output=True)
    accepted = run()
    assert accepted.returncode == 0,accepted.stderr
    result = pq.read_table(pa.BufferReader(accepted.stdout))
    assert result.column_names == ['date','code',*spec['model_columns']]
    for source in SOURCES:
        assert result[source].is_null().to_pylist() == [False,True,True]
        assert np.signbit(result[source][0].as_py())
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(spec,'gap_codes',[codes[0]])
        assert run().returncode == 1
        patch.setitem(spec,'gap_codes',[])
        patch.setitem(spec,'codes',list(reversed(codes)))
        assert run().returncode == 1
    spec['sources']['old']['sha256']='0'*64
    assert run().returncode == 1


@pytest.mark.parametrize("source_read_workers", [1, 4])
def test_four_source_object_merge_reads_verified_panels_when_mount_files_are_unavailable(
        tmp_path, monkeypatch, source_read_workers):
    from collections import Counter
    import hashlib
    from algobench.prescreen_runtime import ObjectPublication
    instance, local_store = fixture(tmp_path, monkeypatch)
    objects = {}
    hashes = Counter()
    verified_documents = Counter()
    publisher = ObjectPublication(str(tmp_path / "mount"), "company/bucket")
    monkeypatch.setattr(ObjectPublication, "upload", lambda self, source, target:
        objects.__setitem__(self.target(target), source.read_bytes()))
    def readback(self, target):
        key = self.target(target)
        hashes[key] += 1
        return hashlib.sha256(objects[key]).hexdigest()
    monkeypatch.setattr(ObjectPublication, "readback_sha256", readback)
    def read_json(self, target, *, optional=False, with_sha256=False):
        key = self.target(target)
        raw = objects.get(key)
        if raw is None and optional:
            return None
        document = json.loads(raw)
        if with_sha256:
            verified_documents[key] += 1
            return document, hashlib.sha256(raw).hexdigest()
        return document
    monkeypatch.setattr(ObjectPublication, "read_json", read_json)
    staged = []
    def stage(self, target, destination, *, expected_sha256, maximum_bytes):
        raw = objects[self.target(target)]
        assert hashlib.sha256(raw).hexdigest() == expected_sha256
        assert len(raw) <= maximum_bytes
        destination.write_bytes(raw)
        staged.append(destination)
        return len(raw)
    monkeypatch.setattr(ObjectPublication, "stage_verified", stage)
    store = ReceiptStore(tmp_path / "mount/result", tmp_path / "object-hot", local_store.identity,
        local_store.manifest, publisher=publisher, source_read_workers=source_read_workers)
    original = pd.read_parquet
    def read_local(path, *args, **kwargs):
        path = Path(path)
        assert store.root not in path.parents
        return original(path, *args, **kwargs)
    monkeypatch.setattr(pd, "read_parquet", read_local)
    expected = []
    for index, source in enumerate(SOURCES):
        columns = list(source_columns(store.manifest, source))
        values = np.arange(len(columns)) / 1000. + index / 10.
        values[-1] = np.nan
        expected.extend(values)
        panel = pd.DataFrame([dict(date=DAY, code=code, **dict(zip(columns, values))) for code in instance.codes(DAY)])
        store.accept(module.publish_source(store, DAY, source, "first", panel, panel[["date", "code"]],
            dict(rows=2, columns=len(columns)), {}, resources()))
    hashes.clear()
    receipt = instance.merge(DAY, "first", store)
    for source in SOURCES:
        key = publisher.target(store.root / store._base(DAY, source) / "receipt.json")
        assert hashes[key] == 0 and verified_documents[key] == 1
        assert receipt["source_receipts"][source] == hashlib.sha256(objects[key]).hexdigest()
    store.accept(receipt)
    assert len(staged) == 4 and all(not path.exists() for path in staged)
    artifact = next(item for item in receipt["artifacts"] if item["role"] == "panel")
    destination = tmp_path / "merged.parquet"
    stage(publisher, artifact["path"], destination, expected_sha256=artifact["sha256"], maximum_bytes=64*1024**2)
    frame = original(destination)
    np.testing.assert_array_equal(frame.iloc[0, 2:].to_numpy(float), expected)
    assert len(frame) == 2 and frame.columns.tolist() == ["date", "code", *receipt["columns"]]
    source_key = publisher.target(store.root / store._base(DAY, "old") / "receipt.json")
    objects[source_key] += b"\n"
    with pytest.raises(ValueError, match="source commit marker hash/identity differs"):
        store.load(DAY, "model328")


def test_merge_rejects_missing_or_changed_source(tmp_path, monkeypatch):
    instance, store = fixture(tmp_path, monkeypatch)
    with pytest.raises(SourceFailure, match="all four"):
        instance.merge(DAY, "first", store)
    columns = list(source_columns(store.manifest, "old"))
    panel = pd.DataFrame([dict(date=DAY, code="000001", **dict.fromkeys(columns, np.nan))])
    with pytest.raises(SourceFailure, match="universe"):
        module.publish_source(store, DAY, "old", "first", panel, panel[["date", "code"]], {}, {}, resources())


@pytest.mark.parametrize("fault", ["memory", "cpu", "swap", "oom", "scope"])
def test_live_source_resource_acceptance_requires_actual_guard_limits(fault):
    observation = scope()
    if fault == "memory": observation["memory_peak_bytes"] = 100*1024**3+1
    if fault == "cpu": observation["cpu_cores"] = 17
    if fault == "swap": observation["swap_current_bytes"] = 1
    if fault == "oom": observation["events"]["oom"] = 1
    if fault == "scope": observation["scope"] = "/sys/fs/cgroup/user.slice"
    with pytest.raises(SourceFailure): validate_scope_resources(observation)


def test_fixed_resource_config_sets_bounded_admission():
    settings = module.resource_settings(resources())
    assert settings.compute_workers == 12 and settings.compute_queue_depth == 24
    assert settings.streaming_compute_workers_after_extraction == 16
    assert settings.compute_workers + settings.parser_threads_per_stream + resources()["pair_batch_workers"] - 1 == 16
    assert settings.streaming_compute_workers_after_extraction + resources()["pair_batch_workers"] - 1 == 16
    assert settings.derived_publication_workers == 16
    assert settings.streaming_memory_budget_bytes == 80*1024**3
    assert settings.streaming_memory_bytes_per_input_row == 20000
    assert resources()["f40_candidate_spool"] is False
    assert resources()["persist_f40_matching_cache"] is False
    config = resources(); config["scheduler"]["compute_workers"] = 16
    config["scheduler"]["streaming_compute_workers_after_extraction"] = 16
    with pytest.raises(ValueError, match="allocation"): module.resource_settings(config)


def test_early_next_day_extraction_uses_the_shared_resource_contract():
    config = json.loads((ROOT / 'configs/szse_model328_resources_speed_v6.json').read_text(encoding='utf-8'))
    assert module.resource_settings(config).streaming_next_day_after_extraction is True
    config['shared_compute_budget'] = False
    with pytest.raises(ValueError, match='early next-day extraction requires the shared compute budget'):
        module.resource_settings(config)


@pytest.mark.parametrize("count", [0, 1, 8, 64, 65, True])
def test_derived_bucket_layout_stays_within_declared_physical_bounds(count):
    config = resources()
    config["derived_bucket_count"] = count
    if type(count) is not int or not 1 <= count <= 64:
        with pytest.raises(ValueError, match="bucket count"):
            module.resource_settings(config)
    else:
        module.resource_settings(config)


@pytest.mark.parametrize("size", [-1, True, 1.5, 512 * 1024**2 + 1, 0, 256 * 1024**2])
def test_streaming_bucket_publication_has_explicit_bounded_bytes(size):
    config = resources()
    config["streaming_day_bucket_bytes"] = size
    if type(size) is not int or not 0 <= size <= 512 * 1024**2:
        with pytest.raises(ValueError, match="streaming day bucket bytes"):
            module.resource_settings(config)
    else:
        module.resource_settings(config)


@pytest.mark.parametrize("stage", ["runner", "audit"])
@pytest.mark.parametrize("spool", [False, True])
@pytest.mark.parametrize("persist_cache", [False, True])
def test_old_source_passes_resource_budgets_to_existing_execution_and_audit(tmp_path, monkeypatch, stage, spool, persist_cache):
    instance, store = fixture(tmp_path, monkeypatch)
    instance.args = SimpleNamespace(feature_manifest=tmp_path / "features.json", scratch_root=tmp_path / "scratch")
    instance.preflight = dict(config=dict(path=str(tmp_path / "config.yaml")), python_runtime={})
    instance.runtime, instance.quote_root = tmp_path / "runtime.json", tmp_path / "quotes"
    instance.identity["revision"] = "a" * 40
    instance.resources["worker_reclaim_threshold_mib"] = 1536
    instance.resources["f40_candidate_spool"] = spool
    instance.resources["persist_f40_matching_cache"] = persist_cache
    instance.resources["streaming_day_bucket_bytes"] = 256 * 1024**2
    instance.resources["share_depth_replay"] = True
    instance.resources["scheduler"]["streaming_next_day_after_extraction"] = True
    instance.begin = lambda day: None
    import run_open5m_raw_bank
    class CapturedRunner(Exception):
        pass
    def capture(args):
        assert args.compute_workers == 12
        assert args.compute_workers_after_extraction == 16
        assert args.pair_batch_workers == 1
        assert args.release_worker_memory is True
        assert args.worker_reclaim_threshold_mib == 1536
        assert args.publication_workers == 16
        assert args.derived_bucket_count == instance.resources["derived_bucket_count"]
        assert args.streaming_day_bucket_bytes == instance.resources["streaming_day_bucket_bytes"]
        assert args.share_depth_replay is True
        assert args.streaming_next_day_after_extraction is True
        assert args.f40_candidate_spool is spool
        assert args.f40_candidate_memory_mib == instance.resources["f40_candidate_memory_mib"]
        assert args.persist_f40_matching_cache is persist_cache
        if stage == "runner":
            raise CapturedRunner
    import build_open5m_raw_bank_acceptance
    def capture_audit(root, **kwargs):
        assert kwargs["audit_workers"] == 12
        raise CapturedRunner
    monkeypatch.setattr(run_open5m_raw_bank, "run", capture)
    monkeypatch.setattr(build_open5m_raw_bank_acceptance, "build", capture_audit)
    with pytest.raises(CapturedRunner):
        instance.old(DAY, "first", store)


@pytest.mark.parametrize("value", [0, 1, None, "false"])
def test_resource_config_requires_boolean_f40_candidate_spool(value):
    config = resources(); config["f40_candidate_spool"] = value
    with pytest.raises(ValueError, match="candidate spool"):
        module.resource_settings(config)


@pytest.mark.parametrize("value", [0, 1, None, "false"])
def test_resource_config_requires_boolean_persistent_matching_cache(value):
    config = resources(); config["persist_f40_matching_cache"] = value
    with pytest.raises(ValueError, match="persistent F40 matching cache"):
        module.resource_settings(config)


@pytest.mark.parametrize("value", [-1, 1025, True, None, 1.5, "1024"])
def test_resource_config_bounds_f40_candidate_memory(value):
    config = resources(); config["f40_candidate_memory_mib"] = value
    with pytest.raises(ValueError, match="candidate memory"):
        module.resource_settings(config)


@pytest.mark.parametrize("workers", [-1, 0, 13, True, 1.5, "12"])
def test_resource_config_bounds_order_audit_workers(workers):
    config = resources(); config["order_audit_workers"] = workers
    with pytest.raises(ValueError, match="order audit workers"):
        module.resource_settings(config)


@pytest.mark.parametrize("threshold", [-1, 1.5, True, "1536", 102401])
def test_resource_config_rejects_invalid_reclaim_threshold(threshold):
    config = resources(); config["worker_reclaim_threshold_mib"] = threshold
    with pytest.raises(ValueError, match="reclaim threshold"):
        module.resource_settings(config)


def test_resource_config_requires_release_for_threshold_reclaim():
    config = resources(); config["release_worker_memory"] = False
    with pytest.raises(ValueError, match="reclaim threshold"):
        module.resource_settings(config)


def test_receipt_readback_uses_object_records_without_a_mount_cache(tmp_path, monkeypatch):
    _, store = fixture(tmp_path, monkeypatch)
    class Publisher:
        def read_json(self, path, optional=False):
            assert optional is True and path.name == "COMMIT.json"
            return None
    store.publisher = Publisher()
    assert store.load(DAY, "old") is None


def test_object_control_publication_verifies_bytes_without_resolving_or_creating_mount_paths(tmp_path, monkeypatch):
    import hashlib
    _, store = fixture(tmp_path, monkeypatch)
    objects = {}
    class Publisher:
        def upload(self, source, target): objects[Path(target)] = Path(source).read_bytes()
        def readback_sha256(self, target): return hashlib.sha256(objects[Path(target)]).hexdigest()
        def read_json(self, target, optional=False): return json.loads(objects[Path(target)])
    store.publisher = Publisher()
    original_resolve, original_mkdir = Path.resolve, Path.mkdir
    def check(path):
        if path == store.root or store.root in path.parents:
            raise AssertionError("control publication accessed the mounted namespace")
    def resolve(path, *args, **kwargs): check(path); return original_resolve(path, *args, **kwargs)
    def mkdir(path, *args, **kwargs): check(path); return original_mkdir(path, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(Path, "mkdir", mkdir)
    document = dict(status="accepted", run_identity_sha256=store.identity_hash, rows=2875)
    relative = Path("day_receipts") / DAY / "old" / "receipt.json"
    digest = store.write_json(relative, document)
    assert store.read_json(relative) == document
    assert digest == store._hash(store.root / relative)
    with pytest.raises(ValueError, match="escapes"):
        store.write_json("../outside.json", document)


@pytest.mark.parametrize("accepted", [(), ("cancel_buy", "depth")])
@pytest.mark.parametrize("audit_error", [False, True])
@pytest.mark.parametrize("runner_failure", [None, "date_local", "global_contract"])
def test_old_source_shares_one_stream_with_missing_auxiliary_sources(tmp_path, monkeypatch, accepted, audit_error, runner_failure):
    from snapshot.scheduler import SchedulerRun, TaskRecord, DateRecord
    from algobench import formal_raw_bank_startup
    from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
    import run_open5m_raw_bank as runner
    import build_open5m_raw_bank_acceptance as acceptance
    instance, store = fixture(tmp_path, monkeypatch)
    instance.codes = lambda day: ["000001", "000002"]
    instance.args = SimpleNamespace(feature_manifest=tmp_path / "features.json", scratch_root=tmp_path / "scratch")
    instance.preflight = dict(config=dict(path=str(tmp_path / "config.yaml")), python_runtime={})
    instance.runtime, instance.quote_root = tmp_path / "runtime.json", tmp_path / "quotes"
    instance.identity["revision"] = "a" * 40
    instance.begin = lambda day: None
    root = store.root / "old256/runs" / DAY / "first"
    root.mkdir(parents=True)
    columns = list(source_columns(store.manifest, "old"))
    pd.DataFrame([dict(date=DAY, code=code, **dict.fromkeys(columns, np.nan))
                  for code in instance.codes(DAY)]).to_parquet(root / "panel.parquet", index=False)
    (root / "result.json").write_text("{}")
    (root / "FACTOR_BANK_RESULT.json").write_text("{}")
    monkeypatch.setattr(store, "load", lambda day, source: {} if source in accepted else None)
    registrations = {}
    class Scheduler:
        def __init__(self, settings, **kwargs): self.settings = settings
        def register(self, name, handler): registrations[name] = handler
    monkeypatch.setattr(formal_raw_bank_startup, "raw_bank_scheduler_factory", lambda: Scheduler)
    instance.resources["measured_range_priority_codes_by_date"] = {DAY: ["000001"]}
    audit_started, encoding_started, auxiliary_started = threading.Event(), threading.Event(), threading.Event()
    acceptance_started = threading.Event()
    audit_result = {"date": DAY, "verified": True}
    runner_error = SourceFailure("raw bank runner failed", runner_failure) if runner_failure else None
    def verify_audit(output_root, manifest, **options):
        assert output_root == root and manifest == {"date": DAY}
        assert options["workers"] + 1 <= instance.resources["cpu_cores"]
        audit_started.set()
        assert encoding_started.wait(timeout=10)
        if runner_error is None:
            assert auxiliary_started.wait(timeout=10)
            assert acceptance_started.wait(timeout=10)
        if audit_error:
            raise ValueError("independent order evidence failed")
        return audit_result
    monkeypatch.setattr("algobench.formal_raw_bank_diagnostics.verify_published_order_audits", verify_audit)
    def old_main(argv, *, scheduler_factory, day_finalizer, day_manifest_ready, day_manifest_validated):
        assert argv[argv.index("--range-priority-code") + 1] == "000001"
        settings = module.resource_settings(resources())
        scheduler_factory(settings, telemetry_sink=lambda row: None)
        from test_formal_cancel_source import raw_input
        from snapshot.scheduler import CodeDayInput
        from algobench.formal_depth_source import empty_depth
        _, original = raw_input()
        frames = {name: getattr(original, name).copy() for name in ("order", "trade", "cancel")}
        for frame in frames.values():
            frame["data_time"] = pd.to_datetime(frame["data_time"]) + (pd.Timestamp(DAY) - pd.Timestamp(original.date))
        raw = CodeDayInput(DAY, "000001", **frames)
        tasks = []
        for name, handler in registrations.items():
            payload = handler(raw).payload if name == "cancel_directions" else empty_depth(DAY, raw.code)
            tasks.append(TaskRecord(name, DAY, raw.code, "done", raw.input_rows, .1, 0, (), payload=payload))
            tasks.append(TaskRecord(name, DAY, "000002", "skipped_no_data", 0, 0., 0, ()))
        day_manifest_ready({"date": DAY})
        assert audit_started.wait(timeout=10)
        encoding_started.set()
        day_finalizer(DateRecord(DAY, "done", 2, .1), tuple(tasks), settings)
        released = tuple(__import__("dataclasses").replace(item, payload=None) for item in tasks)
        assert all(item.payload is None for item in released)
        if runner_error is not None:
            raise runner_error
        day_manifest_validated({"date": DAY, "manifest_reference": {"sha256": "bound"}}, {"date": DAY})
        return 0
    monkeypatch.setattr(runner, "main", old_main)
    def accept(*a, **k):
        acceptance_started.set()
        assert k["completed_order_audits"](DAY) == audit_result
        assert k["completed_day_manifests"] == {DAY: (
            {"date": DAY, "manifest_reference": {"sha256": "bound"}}, {"date": DAY})}
        return dict(passed=True, factor_files=[dict(path=str(root / "panel.parquet"))])
    monkeypatch.setattr(acceptance, "build", accept)
    def publish(*args):
        if args[2] != "old":
            auxiliary_started.set()
        return {"source": args[2], "panel": args[4], "measured": args[7]}
    monkeypatch.setattr(module, "publish_source", publish)
    sealed = []
    monkeypatch.setattr(store, "accept", lambda receipt: sealed.append(receipt["source"]))
    if runner_error is not None:
        expected_message = ("independent order evidence failed" if audit_error and runner_failure == "date_local"
            else "raw bank runner failed")
        with pytest.raises(SourceFailure, match=expected_message) as captured:
            instance.old(DAY, "first", store)
        assert captured.value.failure_kind == ("global_contract" if audit_error else runner_failure)
        if runner_failure == "global_contract" or not audit_error:
            assert captured.value is runner_error
        assert not sealed and not instance.order_audit_futures
        return
    if audit_error:
        with pytest.raises(SourceFailure, match="independent order evidence failed") as captured:
            instance.old(DAY, "first", store)
        assert captured.value.failure_kind == "global_contract"
        assert sorted(sealed) == sorted(set(("cancel_buy", "cancel_sell", "depth")) - set(accepted))
        assert not instance.order_audit_futures
        return
    instance.old(DAY, "first", store)
    assert not instance.order_audit_futures
    assert not instance.validated_day_manifests
    assert sorted(sealed) == sorted(set(("cancel_buy", "cancel_sell", "depth")) - set(accepted))
    directions = tuple(side for side in ("buy", "sell") if "cancel_" + side not in accepted)
    assert registrations["cancel_directions"].directions == directions
    assert ("depth24" in registrations) == ("depth" not in accepted)
    from algobench.formal_cancel_source import QUERY_COLUMNS as cancel_columns
    from algobench.formal_depth_source import QUERY_COLUMNS as depth_columns
    assert all(set(names) <= set(FORMAL_L2_COLUMNS_BY_TABLE[table])
               for columns in (cancel_columns, depth_columns) for table, names in columns.items())
    for source in ("cancel_buy", "cancel_sell", "depth"):
        if source in accepted:
            assert (DAY, "first", source) not in instance.pending_auxiliary
            continue
        result = instance.depth(DAY, "first", store) if source == "depth" else instance.cancel(source[7:], DAY, "first", store)
        assert result["source"] == source and result["measured"]["shared_raw_extraction"]
        assert result["panel"].code.tolist() == ["000001", "000002"]
        assert result["panel"].iloc[1, 2:].isna().all()
    assert not instance.pending_auxiliary
