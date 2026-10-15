import copy
import hashlib
import io
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import cleanup_precheck_prediction_exports as cleanup


def prediction_table(rows=5):
    frame = pd.DataFrame({
        "date": ["2025-11-18"] * rows,
        "code": ["000001"] * rows,
        "prediction": np.resize([0., -0., np.nan, 1.2345678901234567, 1.e-200], rows),
        "kernel": ["theta_qty"] * rows,
        "model": ['含,逗号"及换行\n'] * rows,
        "alpha": np.resize([1., np.nan, .1, 10., np.inf], rows),
    })
    return frame


class MemoryObjects:
    def __init__(self, tmp_path):
        frame = prediction_table()
        path = tmp_path / "canonical.parquet"
        frame.to_parquet(path, index=False)
        raw = path.read_bytes()
        self.documents = {
            cleanup.KEYS["canonical"]: raw,
            cleanup.KEYS["parquet"]: raw,
            cleanup.KEYS["csv"]: frame.to_csv(index=False, lineterminator="\n").encode(),
            cleanup.KEYS["manifest"]: json.dumps(dict(status="complete", tables=dict(predictions=dict(
                path="predictions.parquet", rows=len(frame), columns=list(frame), bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest())))).encode(),
            cleanup.KEYS["result"]: b'{"status":"complete"}',
        }

    def head(self, key):
        raw = self.documents[key]
        return dict(key=key, bytes=len(raw), etag=hashlib.sha256(raw).hexdigest(),
                    modified="fixed", uid="1007", mode="33204")

    def hash(self, identity):
        assert self.head(identity["key"]) == identity
        return hashlib.sha256(self.documents[identity["key"]]).hexdigest()

    def request(self, method, path, *, headers):
        assert method == "GET" and path.startswith("/wangly/")
        key = path[len("/wangly/"):]
        assert headers["If-Match"] == self.head(key)["etag"]
        return io.BytesIO(self.documents[key])


def test_csv_reconstruction_preserves_all_bytes_across_batches(tmp_path):
    frame = prediction_table(65539)
    path = tmp_path / "canonical.parquet"
    frame.to_parquet(path, index=False)
    expected = frame.to_csv(index=False, lineterminator="\n").encode()
    assert cleanup.csv_fingerprint(path) == dict(bytes=len(expected),
        sha256=hashlib.sha256(expected).hexdigest(), rows=len(frame), columns=list(frame))


def test_completed_exports_prove_and_keep_checkpoint(tmp_path):
    objects = MemoryObjects(tmp_path)
    proof = cleanup.prove(objects, work_root=tmp_path)
    plan = cleanup.cleanup_plan(proof)
    assert {row["target"]["key"] for row in plan["entries"]} == {
        cleanup.KEYS["parquet"], cleanup.KEYS["csv"]}
    assert all(row["retained_source"]["key"] == cleanup.KEYS["canonical"] for row in plan["entries"])
    assert plan["max_delete_bytes"] == sum(objects.head(cleanup.KEYS[name])["bytes"] for name in ("parquet", "csv"))
    assert not list(tmp_path.glob("wangly-prediction-export-proof-*"))


@pytest.mark.parametrize("name", ["parquet", "csv", "result", "manifest", "canonical"])
def test_incomplete_or_changed_exports_cannot_prove(tmp_path, name):
    objects = MemoryObjects(tmp_path)
    objects.documents[cleanup.KEYS[name]] += b"changed"
    with pytest.raises((ValueError, json.JSONDecodeError)):
        cleanup.prove(objects, work_root=tmp_path)
    assert not list(tmp_path.glob("wangly-prediction-export-proof-*"))


@pytest.mark.parametrize("status", ["Enabled", "Suspended", "Other"])
def test_versioned_or_unknown_bucket_refuses_cleanup(status):
    objects = object.__new__(cleanup.VersioningObjects)
    calls = []
    def request(method, path, *, params):
        calls.append((method, path, params))
        return io.BytesIO(f'<VersioningConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Status>{status}</Status></VersioningConfiguration>'.encode())
    objects.request = request
    if status == "Other":
        with pytest.raises(ValueError): objects.account()
    else:
        value = objects.account()
        assert value["details"]["versioning"] or value["details"]["versioningSuspended"]
    assert calls == [("GET", "/wangly", {"versioning": ""})]


def test_unversioned_bucket_check_uses_only_standard_api():
    objects = object.__new__(cleanup.VersioningObjects)
    objects.request = lambda *args, **kwargs: io.BytesIO(b'<VersioningConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/"/>')
    assert objects.account() == {"details": {"versioning": False, "versioningSuspended": False}}
    objects.request = lambda *args, **kwargs: io.BytesIO(b'<Error><Code>AccessDenied</Code></Error>')
    with pytest.raises(ValueError): objects.account()


def test_cleanup_plan_rejects_foreign_key_and_inconsistent_csv(tmp_path):
    proof = cleanup.prove(MemoryObjects(tmp_path), work_root=tmp_path)
    foreign = copy.deepcopy(proof)
    foreign["identities"]["csv"]["key"] = cleanup.PREFIX + "panel/precheck_panel.parquet"
    with pytest.raises(ValueError): cleanup.cleanup_plan(foreign)
    proof["regenerated_csv"]["sha256"] = "0" * 64
    with pytest.raises(ValueError): cleanup.cleanup_plan(proof)


def test_retire_binds_proof_and_rechecks_retained_files(tmp_path, monkeypatch):
    objects = MemoryObjects(tmp_path)
    proof = cleanup.prove(objects, work_root=tmp_path)
    path = tmp_path / "proof.json"
    cleanup.write_json(path, proof)
    monkeypatch.setattr(cleanup.os, "getuid", lambda: 1007, raising=False)
    calls = []
    references = []
    monkeypatch.setattr(cleanup, "no_references", references.append)
    def apply(objects_arg, plan_path, receipt_path, expected_hash, *, reference_check):
        assert objects_arg is objects
        assert cleanup.digest(plan_path) == expected_hash
        calls.append(json.loads(plan_path.read_text(encoding="utf-8")))
        reference_check(["scoped-table-path"])
        return dict(complete=True, removed_bytes=123)
    monkeypatch.setattr(cleanup, "apply", apply)
    with pytest.raises(ValueError): cleanup.retire(objects, path, "0" * 64, tmp_path / "receipt.json")
    assert not calls
    assert cleanup.retire(objects, path, cleanup.digest(path), tmp_path / "receipt.json")["complete"]
    assert len(calls) == 1
    assert references == [["/home/wangly/hdd-store/" + cleanup.PREFIX.rstrip("/"),
                           "sirui-wangly/wangly/" + cleanup.PREFIX.rstrip("/"), "scoped-table-path"]]
    objects.documents[cleanup.KEYS["canonical"]] += b"changed"
    with pytest.raises(AssertionError): cleanup.retire(objects, path, cleanup.digest(path), tmp_path / "receipt.json")
    assert len(calls) == 1


def test_retained_verification_failure_keeps_overall_receipt_incomplete(tmp_path, monkeypatch):
    objects = MemoryObjects(tmp_path)
    proof = cleanup.prove(objects, work_root=tmp_path)
    path, receipt_path = tmp_path / "proof.json", tmp_path / "receipt.json"
    cleanup.write_json(path, proof)
    monkeypatch.setattr(cleanup.os, "getuid", lambda: 1007, raising=False)
    def apply(*args, **kwargs):
        objects.documents[cleanup.KEYS["manifest"]] += b"changed"
        return dict(complete=True, removed_bytes=123)
    monkeypatch.setattr(cleanup, "apply", apply)
    with pytest.raises(AssertionError):
        cleanup.retire(objects, path, cleanup.digest(path), receipt_path)
    assert json.loads(receipt_path.read_text(encoding="utf-8"))["complete"] is False
