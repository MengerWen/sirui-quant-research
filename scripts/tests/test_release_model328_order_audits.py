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
    monkeypatch.setattr(release, "release_record", lambda *a, **k: record)
    monkeypatch.setattr(release, "references", lambda root: None)
    monkeypatch.setattr(release, "publish_record", lambda *a: None)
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
