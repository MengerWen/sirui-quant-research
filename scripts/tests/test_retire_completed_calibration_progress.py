import copy
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import cleanup_wangly_s3 as generic
import retire_completed_calibration_progress as m

DAY = "2024-01-02"
KEY = m.PREFIX + "daily_evidence/date=" + DAY + "/scheduler_progress.jsonl"


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


def progress():
    return [dict(schema_version="worker-progress-event-v1", date=DAY, code="000001",
                 event_type=kind, consumer="open5m_structural_calibration_v2", elapsed_seconds=0.3,
                 timestamp="2026-10-10T12:00:00Z", status="done" if kind.endswith("complete") else "running")
            for kind in m.TASK_EVENTS]


def identity(key, body):
    return dict(key=key, bytes=len(body), etag='"' + hashlib.md5(body).hexdigest() + '"',
                modified="fixed", uid="1007", mode="33152")


class Store:
    def __init__(self):
        self.bodies = {KEY: b"".join(encoded(v) + b"\n" for v in progress())}
        base = m.PREFIX + "daily_supports/date=" + DAY + "/"
        evidence = m.PREFIX + "daily_evidence/date=" + DAY + "/"
        self.bodies.update({base + "day_pack.arrow": b"numerical-pack", base + "f40_sources.json": b"{}",
                            evidence + "scheduler_manifest.jsonl": b"task manifest\n",
                            evidence + "scheduler_manifest.failures.jsonl": b""})
        sha = lambda key: hashlib.sha256(self.bodies[key]).hexdigest()
        inputs = dict(date=DAY, business_revision="commit", rows={"events": 42}, evidence_stock_days=1,
                      selected_dates_sha256="dates", scheduler_manifest_sha256=sha(evidence + "scheduler_manifest.jsonl"))
        self.bodies[base + "input_receipt.json"] = encoded(inputs)
        input_sha = sha(base + "input_receipt.json")
        self.bodies[base + "receipt.json"] = encoded(dict(date=DAY, input_receipt_sha256=input_sha,
            business_revision="commit", selected_dates_sha256="dates", pack_sha256=sha(base + "day_pack.arrow"),
            f40_sources_sha256=sha(base + "f40_sources.json")))
        self.bodies[base + "day_summary.json"] = encoded(dict(dates=[DAY], status="complete", business_exit_code=0,
            correctness=dict(passed=True), rows={"events": 42}, evidence_stock_days=1, business_revision="commit",
            input_receipt_sha256=input_sha, scratch_before_cleanup=dict(orphan_files=[],
            files=[dict(path="scheduler_progress.jsonl", bytes=len(self.bodies[KEY]))])))
        self.deleted = []
        self.receipt_path = None
        self.crash_after_delete = False

    def head(self, key):
        return identity(key, self.bodies[key])

    def request(self, method, path, **kwargs):
        key = path.removeprefix("/wangly/")
        assert kwargs["headers"]["If-Match"] == self.head(key)["etag"]
        return BytesIO(self.bodies[key])

    def hash(self, target):
        assert self.head(target["key"]) == target
        return hashlib.sha256(self.bodies[target["key"]]).hexdigest()

    def account(self):
        return dict(details=dict(versioning=False, versioningSuspended=False))

    def absent(self, key):
        return key not in self.bodies

    def delete(self, target):
        receipt = json.loads(self.receipt_path.read_text(encoding="utf-8"))
        assert receipt["prepared"]["sha256"] == self.hash(target)
        del self.bodies[target["key"]]
        self.deleted.append(target["key"])
        if self.crash_after_delete:
            self.crash_after_delete = False
            raise OSError("simulated crash after conditional delete")


class ProgressRetirementTests(unittest.TestCase):
    def test_base_python_entrypoint(self):
        result = subprocess.run([sys.executable, "-I", "-B", str(Path(m.__file__)), "--help"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_success_summary_keeps_original_digest_and_complete_code_binding(self):
        raw = [encoded(v) + b"\n" for v in progress()]
        value = m.summarize_progress(raw, DAY, 1)
        self.assertEqual(value["sha256"], hashlib.sha256(b"".join(raw)).hexdigest())
        self.assertEqual(value["completed_stocks"], 1)
        self.assertEqual(value["event_counts"]["stock_task_complete"], 1)

    def test_unknown_error_missing_duplicate_and_mismatched_events_are_preserved(self):
        cases = [progress()[:-1], progress() + [progress()[-1]]]
        for change in ({"exception_type": "Error"}, {"status": "failed"}, {"event_type": "new_event"},
                       {"date": "2024-01-03"}, {"code": "000002"}, {"elapsed_seconds": float("nan")}):
            records = progress()
            records[-1].update(change)
            cases.append(records)
        for records in cases:
            with self.subTest(records=records), self.assertRaises(ValueError):
                m.summarize_progress((encoded(v) + b"\n" for v in records), DAY, 1)

    def test_proof_requires_original_numeric_and_query_receipt_hashes(self):
        for name in ("day_pack.arrow", "scheduler_manifest.jsonl", "f40_sources.json"):
            store = Store()
            root = "daily_evidence" if name.startswith("scheduler") else "daily_supports"
            store.bodies[m.PREFIX + root + "/date=" + DAY + "/" + name] = b"changed"
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "完整SHA"):
                m.prove_day(store, store.head(KEY))

    def test_policy_does_not_allow_audits_other_runs_or_default_cleanup(self):
        store = Store()
        row = m.prove_day(store, store.head(KEY))
        plan = dict(retention_schema=m.SCHEMA, allowed_prefixes=[m.PREFIX])
        m.validate_entry(row, plan)
        with self.assertRaises(ValueError):
            generic.allowed_target(row, plan)
        for key in (KEY.replace("scheduler_progress.jsonl", "stock_audit.jsonl"),
                    KEY.replace("full-601d-20261010T1330Z", "another-run")):
            changed = copy.deepcopy(row)
            changed["target"]["key"] = key
            with self.assertRaises(ValueError):
                m.validate_entry(changed, plan)
        changed = copy.deepcopy(row)
        changed["proof"]["retained"]["receipt.json"]["identity"]["key"] = "another/date/receipt.json"
        with self.assertRaises(ValueError):
            m.validate_entry(changed, plan)

    def test_prepared_durable_receipt_resumes_after_delete_and_preserves_every_control(self):
        store = Store()
        numerical_before = {k: v for k, v in store.bodies.items() if k != KEY}
        with tempfile.TemporaryDirectory() as folder, patch.object(m, "EXPECTED_DAYS", 1), \
                patch.object(m, "EXPECTED_BYTES", len(store.bodies[KEY])), \
                patch.object(m, "terminal_proof", return_value={"seal": "fixed"}), \
                patch.object(m, "no_references"), patch.object(generic, "no_references"):
            plan = m.make_plan(store, [store.head(KEY)])
            path = Path(folder) / "plan.json"
            store.receipt_path = Path(folder) / "receipt.json"
            m.durable_json(path, plan)
            store.crash_after_delete = True
            with self.assertRaises(OSError):
                m.retire(store, path, store.receipt_path, m.digest(path))
            result = m.retire(store, path, store.receipt_path, m.digest(path))
            self.assertTrue(result["complete"])
            self.assertEqual(result["retained_full_hashes_verified"], 7)
            self.assertEqual(store.deleted, [KEY])
            self.assertEqual(store.bodies, numerical_before)


if __name__ == "__main__":
    unittest.main()
