import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import retire_wangly_historical_artifacts as m
from test_cleanup_wangly_s3 import Fake, identity

PREFIX = m.ROOTS[0]


class RetirementApplyTests(unittest.TestCase):
    def run_case(self, folder, client, *, wrong_sha=False, reference_check=lambda roots: None):
        target = identity(PREFIX + "daily_supports/date=2024-01-02/f40_sources.tar")
        retained = identity(PREFIX + "daily_supports/date=2024-01-02/day_pack.arrow")
        sha = hashlib.sha256(b"same").hexdigest()
        entry = dict(target=target, sha256="a"*64 if wrong_sha else sha, classification="obsolete",
                     reason="定参结束", proof=dict(category="f40_facts"))
        plan = dict(schema="wangly-s3-cleanup-v1", retention_schema=m.SCHEMA, bucket="wangly",
                    allowed_prefixes=[PREFIX], terminal={}, entries=[entry], max_delete_bytes=4,
                    preserved=[dict(identity=retained, sha256=sha)], retired_recovery_obligations=[])
        path = Path(folder)/"plan.json"
        if not path.exists():m.durable_json(path, plan)
        client.receipt = Path(folder)/"receipt.json"
        with patch.object(m, "ROOTS", (PREFIX,)), patch.object(m, "EXPECTED", {"f40_facts": (1, 4)}), \
             patch.object(m, "terminal_proof", return_value={}), \
             patch.dict(os.environ, SIRUI_ARTIFACT_RETIREMENT_REGISTRY=str(Path(folder)/"registry")):
            return m.retire(client, path, client.receipt, m.digest(path), revision="commit",
                            reference_check=reference_check)

    def test_verified_delete_and_frozen_numeric_preservation(self):
        client = Fake()
        with tempfile.TemporaryDirectory() as folder:
            result = self.run_case(folder, client)
            self.assertTrue(result["retention_verified"])
            self.assertEqual(result["preserved_full_hashes_verified"], 1)
            self.assertEqual(client.deleted, [PREFIX+"daily_supports/date=2024-01-02/f40_sources.tar"])
            self.assertEqual(len(result["certificates"]), 1)

    def test_wrong_content_sha_stops_before_delete(self):
        client = Fake()
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
            self.run_case(folder, client, wrong_sha=True)
        self.assertFalse(client.deleted)

    def test_crash_after_delete_resumes_from_durable_prepared_record(self):
        class Crash(Fake):
            crashed = False
            def delete(self, value):
                super().delete(value)
                if not self.crashed:
                    self.crashed = True
                    raise RuntimeError("after conditional delete")
        client = Crash()
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(RuntimeError):self.run_case(folder, client)
            self.assertIsNotNone(json.loads(client.receipt.read_text())["prepared"])
            result = self.run_case(folder, client)
            self.assertTrue(result["retention_verified"])
            self.assertEqual(len(client.deleted), 1)

    def test_versioning_and_live_references_prevent_certificates(self):
        for versioned in (True, False):
            client = Fake();client.versioning = versioned
            def busy(roots):raise ValueError("running consumer")
            with tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
                self.run_case(folder, client, reference_check=busy)
                self.assertFalse(list((Path(folder)/"registry").glob("*")))
            self.assertFalse(client.deleted)

    def test_prefetched_hashes_keep_order_and_delegate_no_mutations(self):
        client = Fake()
        entries = [dict(target=identity(PREFIX+str(i))) for i in range(9)]
        source = m.PrefetchedHashes(client, entries, workers=4)
        try:
            self.assertLessEqual(len(source.pending), 4)
            for row in entries:
                self.assertEqual(source.hash(row["target"]), hashlib.sha256(b"same").hexdigest())
                self.assertLessEqual(len(source.pending), 4)
            self.assertFalse(client.deleted)
        finally:source.close()


if __name__ == "__main__":unittest.main()
