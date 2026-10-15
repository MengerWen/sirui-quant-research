import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cleanup_f40_episode_cache as cache

TERMINAL = dict(run_root=cache.MOUNT + "outputs/sirui/published/structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z", sealed=True)


class Objects:
    def __init__(self):
        self.bodies, self.deleted = {}, []
        self.versioned = False

    def add(self, key, body):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.bodies[key] = raw
        return self.head(key), hashlib.sha256(raw).hexdigest()

    def head(self, key):
        raw = self.bodies[key]
        return dict(key=key, bytes=len(raw), etag=hashlib.sha256(raw).hexdigest(),
                    modified="fixed", uid="1007", mode="33204")

    def hash(self, identity):
        if self.head(identity["key"]) != identity:
            raise ValueError("changed identity")
        return hashlib.sha256(self.bodies[identity["key"]]).hexdigest()

    def request(self, method, path, *, headers):
        assert method == "GET" and path.startswith("/wangly/")
        key = path[len("/wangly/"):]
        assert headers["If-Match"] == self.head(key)["etag"]
        return io.BytesIO(self.bodies[key])

    def account(self):
        return {"details": {"versioning": self.versioned, "versioningSuspended": False}}

    def absent(self, key):
        return key not in self.bodies

    def delete(self, identity):
        assert self.head(identity["key"]) == identity
        self.deleted.append(identity["key"])
        del self.bodies[identity["key"]]


@pytest.fixture
def example(tmp_path, monkeypatch):
    obj = Objects()
    day, key = "2024-02-27", "a" * 64
    target = cache.CACHE + "date=" + day + "/" + key + "/"
    rawroot = cache.BASE + "daily_supports/date=" + day + "/"
    prepared_archive, prepared_sha = obj.add(target + "episodes.tar", b"derived episodes")
    raw_archive, raw_sha = obj.add(rawroot + "f40_sources.tar", b"immutable source")
    raw = dict(date=day, universe_hash="universe", business_revision="revision",
               sources=[dict(code="000001", sha256="b" * 64)],
               archive=dict(bytes=raw_archive["bytes"], sha256=raw_sha))
    prepared = dict(identity_sha256=key, universe_hash="universe", source_business_revision="revision",
                    sources=[dict(date=day, code="000001", source_sha256="b" * 64)],
                    archive=dict(bytes=prepared_archive["bytes"], sha256=prepared_sha))
    raw_manifest, raw_manifest_sha = obj.add(rawroot + "f40_sources.json", raw)
    prepared_manifest, prepared_manifest_sha = obj.add(target + "manifest.json", prepared)
    refkey = "outputs/sirui/published/structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z/calibration/f40_reuse/episodes-" + day + ".json"
    ref, refsha = obj.add(refkey, dict(manifest=cache.MOUNT + prepared_manifest["key"],
                                      manifest_sha256=prepared_manifest_sha, archive_sha256=prepared_sha))
    row = dict(date=day, prepared_archive=prepared_archive, prepared_archive_sha256=prepared_sha,
               raw_archive=raw_archive, raw_archive_sha256=raw_sha,
               prepared_manifest=prepared_manifest, prepared_manifest_sha256=prepared_manifest_sha,
               raw_manifest=raw_manifest, raw_manifest_sha256=raw_manifest_sha,
               reuse_reference=ref, reuse_sha256=refsha)
    rebuild = dict(prepared_manifest_identity_equal=True, all_member_metadata_and_sha256_exact=True,
                   archive_identity_exact=True, source_count=1, used_doris=False)
    plan = dict(schema="f40-episode-cache-retirement-v1", terminal_proof=TERMINAL,
                reconstruction=rebuild, protected_archive_keys=[], entries=[row],
                max_delete_bytes=prepared_archive["bytes"])
    monkeypatch.setattr(cache, "protected_archives", lambda: set())
    monkeypatch.setattr(cache.os, "getuid", lambda: 1007, raising=False)
    path, receipt = tmp_path / "plan.json", tmp_path / "receipt.json"
    cache.save(path, plan)
    return obj, row, path, receipt


def run(example):
    obj, row, path, receipt = example
    return cache.retire(obj, path, cache.digest(path), receipt,
                        references=lambda roots: None, terminal=lambda: TERMINAL)


def test_retirement_keeps_raw_sources_and_all_manifests(example):
    obj, row, path, receipt = example
    result = run(example)
    assert result["complete"] and result["retained_verified"]
    assert obj.deleted == [row["prepared_archive"]["key"]]
    for name in ("raw_archive", "raw_manifest", "prepared_manifest", "reuse_reference"):
        assert obj.head(row[name]["key"]) == row[name]


@pytest.mark.parametrize("name", ["raw_archive", "raw_manifest", "prepared_manifest", "prepared_archive"])
def test_changed_content_prevents_delete(example, name):
    obj, row, _, _ = example
    obj.bodies[row[name]["key"]] += b"changed"
    with pytest.raises((ValueError, AssertionError)):
        run(example)
    assert not obj.deleted


def test_source_change_after_target_hash_prevents_delete(example):
    obj, row, _, _ = example
    original = obj.hash
    def hash(identity):
        result = original(identity)
        if identity["key"] == row["prepared_archive"]["key"]:
            obj.bodies[row["raw_archive"]["key"]] += b"changed"
        return result
    obj.hash = hash
    with pytest.raises(ValueError): run(example)
    assert not obj.deleted


def test_resume_after_delete_preserves_transaction_proof(example):
    obj, row, path, receipt = example
    original = obj.delete
    def delete(identity):
        original(identity)
        raise RuntimeError("interrupted after delete")
    obj.delete = delete
    with pytest.raises(RuntimeError): run(example)
    assert json.loads(receipt.read_text(encoding="utf-8"))["prepared"] is not None
    obj.delete = original
    assert run(example)["complete"]
    assert len(obj.deleted) == 1


def test_foreign_targets_and_recovery_dependencies_are_protected(example):
    obj, row, _, _ = example
    with pytest.raises(ValueError): cache.validate_entry(row, {row["prepared_archive"]["key"]})
    foreign = copy.deepcopy(row)
    foreign["prepared_archive"]["key"] = row["raw_archive"]["key"]
    with pytest.raises(ValueError): cache.validate_entry(foreign, set())


def test_wrong_plan_hash_and_versioned_bucket_cannot_delete(example):
    obj, row, path, receipt = example
    with pytest.raises(ValueError):
        cache.retire(obj, path, "0" * 64, receipt, terminal=lambda: TERMINAL)
    obj.versioned = True
    with pytest.raises(ValueError): run(example)
    assert not obj.deleted


def test_rebuild_proof_requires_all_members_and_archive_to_match():
    with pytest.raises(ValueError): cache.validate_rebuild(dict(source_count=1))


def test_final_source_change_keeps_receipt_incomplete(example):
    obj, row, path, receipt = example
    original = obj.delete
    def delete(identity):
        original(identity)
        obj.bodies[row["raw_manifest"]["key"]] += b"changed"
    obj.delete = delete
    with pytest.raises(ValueError): run(example)
    assert json.loads(receipt.read_text(encoding="utf-8"))["complete"] is False


def test_whole_source_and_final_runs_are_checked_for_references(example):
    obj, _, path, receipt = example
    calls = []
    cache.retire(obj, path, cache.digest(path), receipt,
                 references=lambda roots: calls.append(set(roots)), terminal=lambda: TERMINAL)
    source = cache.BASE.removesuffix("calibration/").rstrip("/")
    final = TERMINAL["run_root"].removeprefix(cache.MOUNT)
    expected = {prefix + run for run in (source, final)
                for prefix in (cache.MOUNT, "sirui-wangly/wangly/")}
    assert len(calls) == 2 and all(roots == expected for roots in calls)


def test_formal_normal_day_benchmark_is_protected():
    assert "2026-04-22" in cache.KEEP_DATES


def test_full_reads_overlap_with_a_bounded_queue_and_keep_plan_order(monkeypatch):
    barrier = threading.Barrier(4, timeout=5)
    lock = threading.Lock()
    in_flight, peak = 0, 0
    def verify(objects, row):
        nonlocal in_flight, peak
        with lock:
            in_flight += 1
            peak = max(peak, in_flight)
        if row['id'] < 4:
            barrier.wait()
        with lock:
            in_flight -= 1
    monkeypatch.setattr(cache, 'verify_inputs', verify)
    class Reader:
        def hash(self, identity): return 'hash'
    entries = [dict(id=i, prepared_archive=dict(key=str(i), bytes=1),
                    prepared_archive_sha256='hash', raw_archive={}, raw_archive_sha256='raw') for i in range(9)]
    rows = list(cache.verified_rows(Reader(), entries, None, 4))
    assert [row['id'] for row, _, _ in rows] == list(range(9))
    assert peak == 4


def test_prefetched_source_is_rechecked_before_deletion(example, monkeypatch):
    obj, row, _, _ = example
    original = cache.verified_rows
    def changed(*args):
        for result in original(*args):
            obj.bodies[row['raw_archive']['key']] += b'changed after prefetch'
            yield result
    monkeypatch.setattr(cache, 'verified_rows', changed)
    with pytest.raises(ValueError): run(example)
    assert not obj.deleted


def test_resumed_missing_target_is_rechecked_after_prefetch(example, monkeypatch):
    obj, row, path, receipt = example
    original_delete = obj.delete
    def interrupted(identity):
        original_delete(identity)
        raise RuntimeError('interrupted after deletion')
    obj.delete = interrupted
    with pytest.raises(RuntimeError): run(example)
    obj.delete = original_delete
    original = cache.verified_rows
    def restored(*args):
        for result in original(*args):
            assert result[2] is True
            obj.add(row['prepared_archive']['key'], b'derived episodes')
            yield result
    monkeypatch.setattr(cache, 'verified_rows', restored)
    with pytest.raises(ValueError, match='预取后重新出现'): run(example)
    assert json.loads(receipt.read_text(encoding='utf-8'))['removed'] == []
    assert len(obj.deleted) == 1
