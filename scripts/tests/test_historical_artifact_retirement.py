import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "因子/algobench/src"))
from algobench import formal_artifact_retirement as m


class RetirementTests(unittest.TestCase):
    def test_only_exact_approved_payloads_are_retired(self):
        good = m.ROOTS[0] + "daily_supports/date=2024-01-02/f40_sources.tar"
        self.assertEqual(m.category(good), "f40_facts")
        for key in (good.replace("f40_sources.tar", "day_pack.arrow"),
                    good.replace("full-601d-20261010T1330Z", "other"),
                    good.replace("daily_supports", "../daily_supports"),
                    good.replace("f40_sources.tar", "runtime_parameters_v2.json")):
            with self.assertRaises(ValueError):m.category(key)

    def test_ordinary_parameters_remain_readable_while_old_facts_fail_explicitly(self):
        key = m.ROOTS[0] + "daily_supports/date=2024-01-02/f40_sources.tar"
        row = dict(key=key, category="f40_facts", bytes=3, sha256=hashlib.sha256(b"old").hexdigest())
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, SIRUI_ARTIFACT_RETIREMENT_REGISTRY=folder):
            path = m.publish_record(m.ROOTS[0], [row], plan_sha256="a"*64, revision="commit", reason="end of calibration")
            m.require_historical_artifact(m.MOUNT + m.ROOTS[0] + "runtime_parameters_v2.json")
            with self.assertRaises(m.HistoricalArtifactRetiredError):m.require_historical_artifact(m.MOUNT + key)
            value = json.loads(path.read_text(encoding="utf-8"));value["targets"][0]["bytes"] += 1
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaises(ValueError):m.require_historical_artifact(m.MOUNT + key)

    def test_certificate_republication_must_be_identical(self):
        key = m.ROOTS[0] + "daily_supports/date=2024-01-02/f40_sources.tar"
        rows = [dict(key=key, category="f40_facts", bytes=1, sha256="b"*64)]
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, SIRUI_ARTIFACT_RETIREMENT_REGISTRY=folder):
            for _ in range(2):m.publish_record(m.ROOTS[0], rows, plan_sha256="a"*64, revision="commit", reason="retired")
            with self.assertRaises(ValueError):m.publish_record(m.ROOTS[0], rows, plan_sha256="c"*64, revision="commit", reason="retired")


if __name__ == "__main__":unittest.main()
