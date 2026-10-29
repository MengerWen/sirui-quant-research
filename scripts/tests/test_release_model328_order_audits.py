import copy
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import release_model328_order_audits as release
from algobench import formal_order_audit_retention as retention
from algobench.formal_model328_manifest import content_hash


@pytest.mark.parametrize('scope_name,count', [('szse_model328_feature_manifest_v1.json',256),
    ('open5m_corrected_344_scope_v1.json',272)])
def test_prepare_requires_the_exact_frozen_old_source_width(scope_name, count, monkeypatch):
    from algobench.formal_model328_manifest import load_feature_manifest
    day = '2026-03-19'
    root = Path('/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/test')
    raw = root / 'old256/runs' / day / 'attempt'
    bucket = raw / 'derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935' / ('date='+day)
    acceptance = dict(passed=True,business_correctness_passed=True,dates=[day],formal_column_count=count,
        order_audits=[dict(date=day,manifest=dict(path=str(bucket/'manifest.json')))],
        state_comparisons=[{}],purpose_comparisons=[{}],context_comparisons=[{}],panel_invariants={"sha256":"a"})
    old = dict(attempt='attempt',artifacts=[dict(path=str(raw/'acceptance.json'))])
    store = SimpleNamespace(root=root,manifest=load_feature_manifest(
        ROOT/'因子/algobench/configs'/scope_name),load=lambda day,source: old if source=='old' else {})
    monkeypatch.setattr(release,'read_path',lambda *a: (acceptance,{}))
    def checked(path):
        assert path == raw
        raise RuntimeError('reference boundary reached')
    monkeypatch.setattr(release,'references',checked)
    with pytest.raises(RuntimeError,match='reference boundary reached'):
        release.prepare_day(store,day,object())
    acceptance['formal_column_count'] = count+1
    with pytest.raises(ValueError,match='完整订单'):
        release.prepare_day(store,day,object())


def test_day_finalization_closes_its_idle_worker_runtime_before_reference_checks(monkeypatch):
    from algobench import formal_raw_bank_startup
    calls = []
    monkeypatch.setattr(formal_raw_bank_startup, "close_idle_raw_bank_workers", lambda: calls.append("worker_runtime"))
    monkeypatch.setattr(release, "release_day", lambda *args: calls.append("release") or {"status": "released"})
    assert release.finalize_accepted_day(SimpleNamespace(publisher=object()), "2025-11-18") == {"status": "released"}
    assert calls == ["worker_runtime", "release"]


def test_shared_runtime_finalization_retains_workers_but_runs_reference_checked_release(monkeypatch):
    from algobench import formal_raw_bank_startup
    monkeypatch.setattr(formal_raw_bank_startup,'close_idle_raw_bank_workers',lambda:pytest.fail('live shared pool'))
    calls=[]
    monkeypatch.setattr(release,'release_day',lambda store,day:calls.append(day))
    release.finalize_accepted_day(SimpleNamespace(publisher=object()),'2024-01-02',shared_worker_runtime=True)
    assert calls==['2024-01-02']


def test_production_summary_signing_compacts_details_before_inventory(monkeypatch, tmp_path):
    from algobench import formal_order_audit_storage, formal_accepted_detail_retention
    import compact_accepted_day_details
    calls=[]
    store=SimpleNamespace(publisher=object(), root=Path(formal_accepted_detail_retention.PRODUCTION_BANK), identity_hash='run',
        identity={'resource_configs':{'order_audit_storage':'memory_summary'}},
        load=lambda *a:{'attempt':'r01'})
    monkeypatch.setattr(release, 'retain_summary_day', lambda *a:calls.append('sign') or {'status':'verified_summary_retained'})
    monkeypatch.setattr(formal_accepted_detail_retention, 'production_bank', lambda *a:True)
    monkeypatch.setattr(formal_order_audit_storage, 'summary_completion', lambda *a,**k:{'content_sha256':'accepted'})
    monkeypatch.setattr(release, 'local_release_root', lambda *a:tmp_path)
    monkeypatch.setattr(release, 'VersioningObjects', lambda:object())
    monkeypatch.setattr(release, 'require_unversioned', lambda objects:calls.append('unversioned'))
    monkeypatch.setattr(compact_accepted_day_details, 'compact_day', lambda record,*a,**k:
        calls.append(('compact',record['content_sha256'],k['storage'])))
    assert release.finalize_accepted_day(store,'2024-01-02',shared_worker_runtime=True)['status']=='verified_summary_retained'
    assert calls==['sign','unversioned',('compact','accepted','s3')]


def test_day_release_checks_day_handles_and_all_bank_command_references(monkeypatch):
    monkeypatch.setattr(release, 'MOUNT', Path('/home/wangly/hdd-store').resolve())
    raw=Path(certificate()['raw_root']);observed=[]
    monkeypatch.setattr(release.os,'getppid',lambda:1)
    monkeypatch.setattr(release,'no_references',lambda paths,**kwargs:observed.append((paths,kwargs)))
    release.references(raw)
    paths,options=observed[0]
    assert len(paths)==2 and all('old256/runs/2024-01-02/attempt' in path for path in paths)
    assert len(options['command_paths'])==2 and all('old256/runs' not in path for path in options['command_paths'])


def certificate():
    base = "/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/test/factor-bank"
    raw = base + "/old256/runs/2024-01-02/attempt"
    bucket = raw + "/derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935/date=2024-01-02"
    targets = []
    for kind in sorted(retention.AUDIT_KINDS):
        key = bucket.removeprefix("/home/wangly/hdd-store/") + "/generations/g1/" + kind + "/bucket=000.parquet"
        targets.append(dict(name=kind + "__000", rows=2, sha256="a" * 64,
            identity=dict(key=key, uid="1007", mode="33152", bytes=3, etag='"etag"')))
    record = dict(schema=retention.SCHEMA, status="verified_for_release", date="2024-01-02", factor_bank_root=base,
        raw_root=raw, bucket_root=bucket, window_token="win_0930_0935", targets=targets, max_delete_bytes=12,
        original_full_order_validation=dict(date="2024-01-02", manifest=dict(path=bucket + "/manifest.json"),
            row_counts={kind: 2 for kind in retention.AUDIT_KINDS}),
        retained=[dict(path=base + "/accepted.parquet", sha256="b" * 64)])
    record["content_sha256"] = content_hash(record)
    return record


def test_published_certificate_verification_checks_original_bytes_and_completion(tmp_path, monkeypatch):
    from contextlib import contextmanager
    record = certificate()
    progress = dict(complete=True, prepared=None, certificate_sha256=record["content_sha256"],
        removed=[r["identity"]["key"] for r in record["targets"]], removed_bytes=record["max_delete_bytes"],
        finished_utc="2026-10-16T00:00:00Z", s3_certificate=True, s3_completion=True)
    release.durable_json(tmp_path / retention.RELEASE_NAME, record)
    release.durable_json(tmp_path / "progress.json", progress)
    release.durable_json(tmp_path / "ORDER_AUDIT_RELEASE_COMPLETE.json", release.completion_record(record, progress))
    @contextmanager
    def locked(*args): yield Path(record["bucket_root"]), tmp_path
    monkeypatch.setattr(release, "release_lock", locked)
    remote = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    store = SimpleNamespace(publisher=SimpleNamespace(readback_sha256=lambda p: hashlib.sha256(remote[p.name]).hexdigest()))
    assert len(release.verify_published_certificate(store, record["date"])["artifacts"]) == 2
    remote[retention.RELEASE_NAME] += b" "
    with pytest.raises(ValueError, match="原始字节"):
        release.verify_published_certificate(store, record["date"])
    release.durable_json(tmp_path / "ORDER_AUDIT_RELEASE_COMPLETE.json", {})
    with pytest.raises(ValueError, match="完成凭证"):
        release.verify_published_certificate(store, record["date"])


def test_certificate_limits_targets_to_exact_order_buckets():
    record = certificate()
    retention.validate_release_record(record)
    for mutation in (lambda d: d["targets"][0]["identity"].update(key="outputs/sirui/other.parquet"),
                     lambda d: d["targets"][0]["identity"].update(uid="1008"),
                     lambda d: d["targets"].append(d["targets"][0]),
                     lambda d: d.update(max_delete_bytes=13),
                     lambda d: d["original_full_order_validation"]["row_counts"].update(f40_matching_edges=4)):
        changed = copy.deepcopy(record)
        mutation(changed)
        with pytest.raises(ValueError): retention.validate_release_record(changed)


class Objects:
    def __init__(self, record):
        self.rows = {r["identity"]["key"]: r for r in record["targets"]}
        self.deleted = []
        self.crash = True

    def account(self):
        return {"details": {"versioning": False, "versioningSuspended": False}}

    def hash(self, identity):
        if identity["key"] in self.rows:
            return self.rows[identity["key"]]["sha256"]
        if identity["key"].endswith("accepted.parquet"): return "b" * 64
        raise FileNotFoundError(identity["key"])

    def head(self, key): return {"key": key}

    def absent(self, key):
        return key not in self.rows

    def delete(self, identity):
        key = identity["key"]
        del self.rows[key]
        self.deleted.append(key)
        if self.crash:
            self.crash = False
            raise RuntimeError("模拟删除成功后断电")


def setup_release(tmp_path, monkeypatch):
    record = certificate()
    objects = Objects(record)
    monkeypatch.setattr(release.os, "getuid", lambda: 1007, raising=False)
    monkeypatch.setattr(release, "local_release_root", lambda root: tmp_path)
    monkeypatch.setattr(release, "require_durable_state", lambda root: None)
    monkeypatch.setattr(release, "release_record", lambda *a, **k: record)
    monkeypatch.setattr(release, "references", lambda root: None)
    monkeypatch.setattr(release, "publish_record", lambda *a: None)
    monkeypatch.setattr(release, "publish_completion", lambda *a: None)
    monkeypatch.setattr(release, "key", lambda p: str(p).replace("\\", "/").removeprefix("/home/wangly/hdd-store/"))
    store = SimpleNamespace(root=Path(record["factor_bank_root"]), publisher=SimpleNamespace(prefix="sirui-wangly/wangly"),
        load=lambda *a: {"attempt": "attempt"})
    return record, objects, store


def test_delete_crash_resumes_only_the_durable_prepared_object(tmp_path, monkeypatch):
    record, objects, store = setup_release(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="断电"):
        release.release_day(store, "2024-01-02", objects=objects)
    progress = json.loads((tmp_path / "progress.json").read_text())
    assert progress["prepared"] == objects.deleted[0]
    assert not progress["complete"]
    assert json.loads((tmp_path / retention.RELEASE_NAME).read_text()) == record
    result = release.release_day(store, "2024-01-02", objects=objects)
    assert result["objects"] == 4 and result["bytes"] == 12
    assert len(set(objects.deleted)) == 4
    assert json.loads((tmp_path / "progress.json").read_text())["complete"]


def test_unexpected_missing_component_is_not_accepted_as_cleanup(tmp_path, monkeypatch):
    record, objects, store = setup_release(tmp_path, monkeypatch)
    del objects.rows[record["targets"][2]["identity"]["key"]]
    objects.crash = False
    with pytest.raises(FileNotFoundError):
        release.release_day(store, "2024-01-02", objects=objects, workers=1)
    assert not json.loads((tmp_path / "progress.json").read_text())["complete"]


def test_retained_change_blocks_all_deletions(tmp_path, monkeypatch):
    _, objects, store = setup_release(tmp_path, monkeypatch)
    monkeypatch.setattr(objects, "hash", lambda identity: "c" * 64)
    with pytest.raises(ValueError, match="保留结果改变"):
        release.release_day(store, "2024-01-02", objects=objects)
    assert not objects.deleted


def test_unprepared_disappearance_after_prefetch_is_an_error(tmp_path, monkeypatch):
    record, objects, store = setup_release(tmp_path, monkeypatch)
    objects.crash = False
    original = release.checked_targets
    def disappear(*args):
        for row, recovered in original(*args):
            objects.rows.pop(row["identity"]["key"], None)
            yield row, recovered
    monkeypatch.setattr(release, "checked_targets", disappear)
    with pytest.raises(KeyError):
        release.release_day(store, "2024-01-02", objects=objects)
    assert not objects.deleted


def test_next_component_read_overlaps_serial_consumer_with_one_reader():
    from threading import Event, Lock
    started, finish, lock = Event(), Event(), Lock()
    rows = [dict(identity=dict(key=str(i)), sha256="hash") for i in range(10)]
    checks, active, peak = [], [0], [0]
    def full_hash(identity):
        with lock:
            checks.append(identity["key"])
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        try:
            if identity["key"] == "1":
                started.set()
                assert finish.wait(5.)
            return "hash"
        finally:
            with lock: active[0] -= 1
    objects = SimpleNamespace(hash=full_hash)
    pipeline = release.checked_targets(objects, rows, None, 1)
    try:
        assert next(pipeline) == (rows[0], False)
        assert started.wait(2.)
        assert checks == ["0", "1"] and peak[0] == 1
    finally:
        finish.set()
        pipeline.close()
    assert active[0] == 0 and checks == ["0", "1"]


def test_research_pin_stops_remaining_deletions(tmp_path, monkeypatch):
    _, objects, store = setup_release(tmp_path, monkeypatch)
    objects.crash = False
    absent = objects.absent
    def pin_after_first_delete(key):
        if key.endswith("KEEP_ORDER_AUDITS.json") and objects.deleted:
            return False
        return absent(key)
    monkeypatch.setattr(objects, "absent", pin_after_first_delete)
    with pytest.raises(ValueError, match="研究保留标记"):
        release.release_day(store, "2024-01-02", objects=objects)
    assert len(objects.deleted) == 1 and len(objects.rows) == 3


def test_fresh_automatic_release_requires_s3_certificate_readback(tmp_path, monkeypatch):
    _, objects, store = setup_release(tmp_path, monkeypatch)
    monkeypatch.setattr(release, "publish_record", lambda *a: (_ for _ in ()).throw(RuntimeError("无法发布")))
    with pytest.raises(RuntimeError, match="无法发布"):
        release.release_day(store, "2024-01-02", objects=objects)
    assert not objects.deleted


def test_order_reaudit_reports_expiration_even_during_interrupted_release(monkeypatch):
    monkeypatch.setattr(retention, "release_record", lambda *a, **k: certificate())
    with pytest.raises(retention.OrderAuditReleasedError, match="重新计算"):
        retention.require_order_audits(Path("anything"))


def test_released_resume_checks_preserved_scientific_telemetry_bytes(tmp_path, monkeypatch):
    base = tmp_path / "bank"
    raw = base / "old256/runs/2024-01-02/attempt"
    raw.mkdir(parents=True)
    telemetry = raw / "telemetry.json.gz"
    telemetry.write_bytes(b"accepted scientific evidence")
    record = dict(date="2024-01-02", window_token="win_0930_0935", factor_bank_root=str(base),
        original_full_order_validation=True,
        retained=[dict(path=str(telemetry), sha256=hashlib.sha256(telemetry.read_bytes()).hexdigest())])
    monkeypatch.setattr(retention, "release_record", lambda *a, **k: record)
    assert retention.released_day_matches(raw, date="2024-01-02", window_token="win_0930_0935")
    telemetry.write_bytes(b"changed scientific evidence")
    with pytest.raises(ValueError, match="保留验收或因子文件发生变化"):
        retention.released_day_matches(raw, date="2024-01-02", window_token="win_0930_0935")


def test_legacy_resume_stops_instead_of_recomputing_if_released_files_are_missing(tmp_path, monkeypatch):
    from algobench.formal_panel import _completed_day_matches
    monkeypatch.setattr(retention, "release_record", lambda *a, **k: certificate())
    shard = tmp_path / "panel/shards/date=2024-01-02.parquet"
    with pytest.raises(retention.OrderAuditReleasedError):
        _completed_day_matches(shard, tmp_path / "telemetry", tmp_path / "availability", tmp_path / "manifest",
            fingerprint={"date": "2024-01-02", "factor_window_token": "win_0930_0935"}, expected_codes=[], formal_columns=[])


def test_date_pipeline_bounds_io_and_joins_started_work_on_close(monkeypatch):
    from threading import Lock
    from time import sleep
    lock, started, active, peak = Lock(), [], [0], [0]
    def fake_release(store, day, *, allow_local_certificate, workers):
        assert workers == 1
        with lock:
            started.append(day)
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        sleep(.03)
        with lock: active[0] -= 1
        return day
    monkeypatch.setattr(release, "release_day", fake_release)
    pipeline = release.release_dates(None, list(range(20)), day_workers=4)
    assert next(pipeline) == 0
    pipeline.close()
    assert set(started) == {0, 1, 2, 3} and len(started) == 4
    assert active[0] == 0 and 1 < peak[0] <= 4


@pytest.mark.parametrize("case", ["transient", "persistent", "matching", "other"])
def test_reference_check_rescans_transient_unreadable_processes_and_preserves_stops(monkeypatch, case):
    checks, pauses = [], []
    monkeypatch.setattr(release.os, "getppid", lambda: 1)
    monkeypatch.setattr(release, "sleep", pauses.append)
    monkeypatch.setattr(release, "key", str)
    def check(paths, **kwargs):
        checks.append(tuple(paths))
        if case == "transient" and len(checks) > 1:
            return
        if case == "other":
            raise ValueError("unrelated failure")
        raise release.UnverifiedProcessReferences(matches=["200"] if case == "matching" else [], unreadable=["100"])
    monkeypatch.setattr(release, "no_references", check)
    if case == "transient":
        release.references(Path(certificate()["raw_root"]))
        assert len(checks) == 2 and pauses == [.1]
    else:
        with pytest.raises(ValueError):
            release.references(Path(certificate()["raw_root"]))
        assert len(checks) == (3 if case == "persistent" else 1)
        assert pauses == ([.1, .1] if case == "persistent" else [])
    assert len(set(checks)) == 1


def test_released_legacy_resume_preserves_real_range_page_query_accounting(tmp_path, monkeypatch):
    import pandas as pd
    from algobench import formal_panel as panel
    day, codes = "2024-01-02", ["000001"]
    root = tmp_path / "raw"
    shard = root / "panel_win0930_0935/shards/date=2024-01-02.parquet"
    shard.parent.mkdir(parents=True)
    pd.DataFrame(dict(date=[day], code=codes, f1=[.1])).to_parquet(shard, index=False)
    availability = root / "availability.parquet"
    pd.DataFrame(dict(code=codes, date=[day], provider=[panel.L2_PROVIDER],
        schema_version=[panel.FORMAL_L2_AVAILABILITY_SCHEMA_VERSION])).to_parquet(availability, index=False)
    digest = panel._sha256_file(availability)
    queries = {"cancel": 14, "order": 16, "trade": 14}
    table_rows = {name: 10 for name in queries}
    shared = dict(status="success", provider=panel.L2_PROVIDER, database="l2", source_gateway=panel.L2_SOURCE_GATEWAY,
        l2_queries_per_table=queries, l2_query_count=44, l2_replay_count=0, table_rows=table_rows)
    telemetry = dict(shared, schema_version=panel.FORMAL_PANEL_RUNNER_SCHEMA_VERSION,
        fingerprint="accepted-science", formal_columns=["f1"], expected_codes=codes, output_rows=1,
        available_codes=codes, available_codes_hash=panel._codes_hash(codes), no_evidence_codes=[],
        no_evidence_codes_hash=panel._codes_hash([]), l2_query_status="success", raw_bank_audit_required=True,
        factor_window_token="win_0930_0935", derived_bucket_count=64,
        availability_schema_version=panel.FORMAL_L2_AVAILABILITY_SCHEMA_VERSION, availability_parquet_sha256=digest)
    accounting = dict(shared, schema_version=panel.FORMAL_L2_AVAILABILITY_SCHEMA_VERSION, date=day,
        code_scope="explicit formal L1 eligible universe", candidate_code_count=1, candidate_codes_hash=panel._codes_hash(codes),
        available_code_count=1, available_codes_hash=panel._codes_hash(codes), no_evidence_code_count=0,
        no_evidence_codes_hash=panel._codes_hash([]), parquet_sha256=digest)
    telemetry_path, accounting_path = root / "telemetry.json", root / "availability.json"
    telemetry_path.write_text(json.dumps(telemetry))
    accounting_path.write_text(json.dumps(accounting))
    monkeypatch.setattr(retention, "release_record", lambda *a, **k: {"accepted": True})
    monkeypatch.setattr(retention, "released_day_matches", lambda *a, **k: True)
    args = dict(fingerprint=dict(date=day, fingerprint="accepted-science", factor_window_token="win_0930_0935"),
        expected_codes=codes, formal_columns=["f1"])
    assert panel._completed_day_matches(shard, telemetry_path, availability, accounting_path, **args)
    accounting["l2_query_count"] = 3
    accounting_path.write_text(json.dumps(accounting))
    with pytest.raises(retention.OrderAuditReleasedError):
        panel._completed_day_matches(shard, telemetry_path, availability, accounting_path, **args)


def test_cleanup_control_readback_preserves_snapshot_hash_and_strict_optional_errors(monkeypatch):
    from io import BytesIO
    raw = b'{"status":"accepted"}'
    class Reader:
        changed = False
        def head(self, name):
            if name == "absent": raise release.StorageError(404, "NoSuchKey")
            if name == "denied": raise release.StorageError(403, "AccessDenied")
            return dict(key=name, bytes=len(raw), etag="changed" if self.changed else "accepted")
        def request(self, *args, **kwargs): return BytesIO(raw)
        def hash(self, identity): return hashlib.sha256(raw).hexdigest()
    reader = Reader()
    publisher = object.__new__(release.CleanupPublication)
    object.__setattr__(publisher, "reader", reader)
    monkeypatch.setattr(release, "key", str)
    document, digest = publisher.read_json("receipt", with_sha256=True)
    assert document == {"status": "accepted"} and digest == hashlib.sha256(raw).hexdigest()
    assert publisher.readback_sha256("receipt") == digest
    assert publisher.read_json("absent", optional=True) is None
    with pytest.raises(release.StorageError): publisher.read_json("denied", optional=True)
    def mutate(*args, **kwargs):
        reader.changed = True
        return BytesIO(raw)
    monkeypatch.setattr(reader, "request", mutate)
    with pytest.raises(ValueError, match="身份改变"):
        publisher.read_json("receipt")


def test_resume_envelope_read_preserves_header_and_public_scientific_restore(tmp_path):
    from algobench.formal_day_manifest_codec import pack_day_manifest
    from algobench.formal_panel import _read_json
    science = dict(expected_codes=["000001"], fingerprint="accepted",
        stock_proxy_bank_telemetry=[dict(summary=dict(count=1, total=2., quantiles={}))])
    path = tmp_path / "telemetry.json"
    path.write_text(json.dumps(pack_day_manifest(science)))
    envelope = _read_json(path, restore_content=False)
    assert envelope["expected_codes"] == science["expected_codes"]
    assert envelope["fingerprint"] == "accepted"
    assert "summary_values" in envelope["stock_proxy_bank_telemetry"][0]["summary"]
    assert _read_json(path) == science


def test_certificate_backfill_requires_complete_matching_journal(tmp_path, monkeypatch):
    record, objects, store = setup_release(tmp_path, monkeypatch)
    published = []
    monkeypatch.setattr(release, "publish_record", lambda *args: published.append(args[0]["content_sha256"]))
    with pytest.raises(ValueError, match="完整的本地释放断点"):
        release.publish_completed_certificate(store, "2024-01-02")
    release.durable_json(tmp_path / "progress.json", dict(complete=False, certificate_sha256=record["content_sha256"]))
    with pytest.raises(ValueError, match="尚未完整完成"):
        release.publish_completed_certificate(store, "2024-01-02")
    assert not published
    objects.crash = False
    (tmp_path / "progress.json").unlink()
    release.release_day(store, "2024-01-02", objects=objects)
    deleted = list(objects.deleted)
    assert release.publish_completed_certificate(store, "2024-01-02")["status"] == "certificate_published"
    assert objects.deleted == deleted


def test_completion_publication_is_immutable_and_binds_the_exact_deleted_set(tmp_path, monkeypatch):
    record = certificate()
    progress = dict(complete=True, prepared=None, certificate_sha256=record["content_sha256"],
        removed=[r["identity"]["key"] for r in record["targets"]], removed_bytes=record["max_delete_bytes"],
        finished_utc="2026-10-15T06:00:00+00:00")
    remote, uploads = {}, []
    publisher = SimpleNamespace(read_json=lambda target, optional=False: remote.get(str(target)))
    def upload(local, target, **kwargs):
        uploads.append(str(target))
        remote[str(target)] = json.loads(local.read_text())
    monkeypatch.setattr(release, "publish_file", upload)
    release.publish_completion(record, progress, publisher, tmp_path)
    release.publish_completion(record, progress, publisher, tmp_path)
    assert len(uploads) == 1
    result = next(iter(remote.values()))
    assert result["certificate_sha256"] == record["content_sha256"] and result["objects"] == 4
    assert result["removed_keys_sha256"] == content_hash(progress["removed"])
    with pytest.raises(ValueError, match="尚未完整完成"):
        release.publish_completion(record, {**progress, "removed": progress["removed"][:-1]}, publisher, tmp_path)
    with pytest.raises(ValueError, match="不同的订单释放凭证"):
        release.publish_completion(record, {**progress, "finished_utc": "different"}, publisher, tmp_path)
    assert len(uploads) == 1


@pytest.mark.parametrize("reject", [False, True])
def test_persistent_write_probe_cleans_its_owned_object_and_local_payload(tmp_path, monkeypatch, reject):
    class ProbeObjects:
        payloads = {}
        deleted = []
        def account(self): return {"details": {"versioning": False, "versioningSuspended": False}}
        def absent(self, name): return name not in self.payloads
        def head(self, name): return dict(key=name, uid="1007", bytes=len(self.payloads[name]))
        def hash(self, identity): return hashlib.sha256(self.payloads[identity["key"]]).hexdigest()
        def delete(self, identity):
            self.deleted.append(identity["key"])
            del self.payloads[identity["key"]]
    objects = ProbeObjects()
    class Publisher:
        prefix = "sirui-wangly/wangly"
        def upload(self, local, target):
            if reject: raise RuntimeError("write rejected")
            objects.payloads[str(target)] = local.read_bytes()
        def readback_sha256(self, target): return objects.hash(objects.head(str(target)))
    monkeypatch.setattr(release, "VersioningObjects", lambda: objects)
    monkeypatch.setattr(release, "key", str)
    monkeypatch.setattr(release.os, "getuid", lambda: 1007, raising=False)
    store = SimpleNamespace(root=tmp_path / "durable", hot_root=tmp_path / "control", publisher=Publisher())
    result = release.probe_write(store)
    assert result["write"] is (not reject) and result["readback"] is (not reject)
    assert result["absent"] and not objects.payloads
    assert list(store.hot_root.iterdir()) == []
    assert len(objects.deleted) == int(not reject)


def test_new_order_distribution_research_stops_before_creating_outputs_after_release(tmp_path, monkeypatch):
    from algobench.formal_mechanism_distributions import METRICS
    proof = dict(date="2024-01-02", manifest=dict(path="unused/manifest.json"), row_counts={kind: 0 for kind in METRICS})
    monkeypatch.setattr(retention, "release_record", lambda *a, **k: dict(original_full_order_validation=proof))
    accepted = dict(dates=["2024-01-02"], order_audits=[proof])
    with pytest.raises(retention.OrderAuditReleasedError, match="重新计算"):
        retention.evaluate_retained_order_distributions(accepted, tmp_path, tmp_path, publish_outputs=None)
    assert not (tmp_path / "mechanism_distributions").exists()


@pytest.mark.parametrize("state", ["versioning", "versioningSuspended"])
def test_write_probe_rejects_versioned_buckets_before_creating_files(tmp_path, monkeypatch, state):
    objects = SimpleNamespace(account=lambda: {"details": {"versioning": state == "versioning",
        "versioningSuspended": state == "versioningSuspended"}})
    monkeypatch.setattr(release, "VersioningObjects", lambda: objects)
    monkeypatch.setattr(release.os, "getuid", lambda: 1007, raising=False)
    store = SimpleNamespace(root=tmp_path / "remote", hot_root=tmp_path / "hot",
        publisher=SimpleNamespace(prefix="sirui-wangly/wangly"))
    with pytest.raises(ValueError, match="版本桶"):
        release.probe_write(store)
    assert not store.hot_root.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Linux 持久状态目录权限契约")
def test_persistent_release_state_is_owned_private_and_below_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    state = home / ".local/state/sirui/order-audit-releases/day"
    state.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    release.require_durable_state(state)
    assert state.stat().st_mode & 0o777 == 0o700
    with pytest.raises(ValueError, match="持久 home"):
        release.require_durable_state(tmp_path / "outside")
    linked = state.parent / "linked"
    linked.symlink_to(state, target_is_directory=True)
    with pytest.raises(ValueError, match="符号链接"):
        release.require_durable_state(linked)


@pytest.mark.parametrize('fault', [None, 'parent', 'scope', 'command'])
@pytest.mark.parametrize('with_worker', [False, True])
def test_shared_pool_command_exemption_requires_its_exact_owned_forkserver(tmp_path, monkeypatch, fault, with_worker):
    import multiprocessing
    monkeypatch.setattr(release.sys,'platform','linux')
    monkeypatch.setattr(multiprocessing,'forkserver',SimpleNamespace(_forkserver=SimpleNamespace(_forkserver_pid=123)),raising=False)
    monkeypatch.setattr(multiprocessing,'active_children',lambda:[SimpleNamespace(pid=124)] if with_worker else [])
    if with_worker:
        child=tmp_path/'124';child.mkdir()
        (child/'status').write_text('Pid: 124\nPPid: 123\n')
        (child/'cmdline').write_bytes(b'python -c from multiprocessing.forkserver import main')
        (child/'cgroup').write_text('own-scope')
    proc=tmp_path/'123';proc.mkdir();(tmp_path/'self').mkdir()
    parent=release.os.getpid()+1 if fault=='parent' else release.os.getpid()
    (proc/'status').write_text(f'Pid: 123\nPPid: {parent}\n')
    (proc/'cmdline').write_bytes(b'other-reader' if fault=='command' else b'python -c from multiprocessing.forkserver import main')
    (proc/'cgroup').write_text('other-scope' if fault=='scope' else 'own-scope')
    (tmp_path/'self/cgroup').write_text('own-scope')
    real_path=Path
    monkeypatch.setattr(release,'Path',lambda path:tmp_path if path=='/proc' else real_path(path))
    if fault:
        with pytest.raises(ValueError,match='same-scope forkserver'):release.owned_forkserver_command_pids()
    else:
        assert release.owned_forkserver_command_pids()==((123,124) if with_worker else (123,))
