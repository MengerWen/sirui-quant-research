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

    def test_benchmark_retirement_only_covers_selected_date_and_obsolete_runs(self):
        self.assertEqual(len(m.ROOTS), 4)
        self.assertEqual(len(m.BENCHMARK_ROOTS), 20)
        base = "outputs/sirui/corrected-replay-344-recalibration-20261020/"
        for root in m.BENCHMARK_ROOTS:
            for name, expected in (("day_pack.arrow", "benchmark_day_pack"), ("f40_sources.tar", "benchmark_f40_facts")):
                self.assertEqual(m.category(root + "daily_supports/date=2026-04-22/" + name), expected)
        for run in ("structural-p75-opt-r13", "structural-p75-opt-r14", "structural-p75-opt-r23",
                    "structural-p75-opt-r24", "structural-p75-opt-baseline-r01", "structural-601-v7-r01",
                    "structural-final-admission-r01"):
            with self.assertRaises(ValueError):m.category(base + run + "/daily_supports/date=2026-04-22/f40_sources.tar")
        for suffix in ("daily_supports/date=2025-04-02/f40_sources.tar", "daily_supports/date=2026-04-22/receipt.json",
                       "daily_evidence/date=2026-04-22/scheduler_progress.jsonl"):
            with self.assertRaises(ValueError):m.category(m.BENCHMARK_ROOTS[0] + suffix)

    def test_retired_benchmark_stops_reuse_before_native_object_staging(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import run_open5m_real_data_calibration as runner
        root = m.BENCHMARK_ROOTS[0]
        key = root + "daily_supports/date=2026-04-22/day_pack.arrow"
        row = dict(key=key, category=m.category(key), bytes=12, sha256="b"*64)
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, SIRUI_ARTIFACT_RETIREMENT_REGISTRY=folder):
            m.publish_record(root, [row], plan_sha256="a"*64, revision="commit", reason="benchmark complete")
            with patch.object(runner, "_object_publication_for", side_effect=AssertionError("must stop before object access")):
                with self.assertRaisesRegex(m.HistoricalArtifactRetiredError, "benchmark_day_pack"):
                    runner.load_reusable_day_pack(Path(m.MOUNT + key), Path("unused-receipt.json"), expected_identity={})

    def test_retired_benchmark_comparison_and_archive_read_fail_explicitly(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import compare_open5m_structural_observations as comparison
        from algobench.formal_f40_stages import file_sha256
        root = m.BENCHMARK_ROOTS[-1]
        keys = [root + "daily_supports/date=2026-04-22/" + name for name in ("day_pack.arrow", "f40_sources.tar")]
        rows = [dict(key=key, category=m.category(key), bytes=12, sha256="b"*64) for key in keys]
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, SIRUI_ARTIFACT_RETIREMENT_REGISTRY=folder):
            m.publish_record(root, rows, plan_sha256="a"*64, revision="commit", reason="benchmark complete")
            with self.assertRaises(m.HistoricalArtifactRetiredError):
                comparison.observation_identity(Path(m.MOUNT + keys[0]).parent)
            with self.assertRaises(m.HistoricalArtifactRetiredError):file_sha256(Path(m.MOUNT + keys[1]))
            m.require_historical_artifact(m.MOUNT + root + "daily_supports/date=2026-04-22/receipt.json")
            m.require_historical_artifact(m.MOUNT + root.replace("r22/", "r24/") + "daily_supports/date=2026-04-22/f40_sources.tar")


if __name__ == "__main__":unittest.main()
