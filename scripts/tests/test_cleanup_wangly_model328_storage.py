import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).parents[1]
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("model328_cleanup", SCRIPTS / "cleanup_wangly_model328_storage.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def row(run, leaf="bucket=000.parquet", derived=True):
    key = m.PREFIX + run + ("/derived_day_buckets/generation/" if derived else "/panel/") + leaf
    return dict(run=run, key=key, bytes=4, etag='"same"')


class CleanupBoundaries(unittest.TestCase):
    def test_bucket_and_path_traversal_rejected(self):
        for key in ("../outside", "/" + m.PREFIX + m.OPTIMIZED[0] + "/derived_day_buckets/x.parquet",
                    m.PREFIX + m.OPTIMIZED[0] + "/../derived_day_buckets/x.parquet"):
            with self.assertRaises(ValueError):
                m.object_key(key, target=True)

    def test_baselines_and_production_are_protected(self):
        for run in (*m.BASELINES, "full-601d-20261012T1420Z"):
            with self.assertRaises(ValueError):
                m.object_key(row(run)["key"], target=True)

    def test_only_registered_derived_parquet_is_selected(self):
        source = row(m.BASELINES[1])
        target = row(m.OPTIMIZED[0])
        panel = row(m.OPTIMIZED[0], "factors.parquet", False)
        manifest = row(m.OPTIMIZED[0], "manifest.json")
        groups = m.eligible_groups({"same_etag_size_groups": [[source, target, panel, manifest]]})
        self.assertEqual(groups[0]["targets"], [target])
        self.assertEqual(groups[0]["source"], source)

    def test_repeated_target_is_rejected(self):
        group = [row(m.BASELINES[1]), row(m.OPTIMIZED[0])]
        with self.assertRaises(ValueError):
            m.eligible_groups({"same_etag_size_groups": [group, group]})

    def test_size_or_etag_disagreement_is_rejected(self):
        source, target = row(m.BASELINES[1]), row(m.OPTIMIZED[0])
        target["bytes"] = 9
        with self.assertRaises(ValueError):
            m.eligible_groups({"same_etag_size_groups": [[source, target]]})

    def test_full_content_difference_does_not_publish_plan(self):
        class Fake:
            def hash(self, value):
                return dict(value, sha256=value["run"])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            metadata = root / "audit.gz"
            metadata.write_bytes(gzip.compress(json.dumps({"same_etag_size_groups": [
                [row(m.BASELINES[1]), row(m.OPTIMIZED[0])]]}).encode()))
            with patch.object(m, "METADATA", metadata), patch.object(m, "EVIDENCE", root):
                with self.assertRaises(ValueError):
                    m.dedup_plan(Fake())
            self.assertFalse((root / "dedup-plan.json").exists())

    def test_modified_plan_cannot_enter_delete_phase(self):
        with tempfile.TemporaryDirectory() as temp:
            metadata = Path(temp) / "audit.gz"
            metadata.write_bytes(gzip.compress(json.dumps({"same_etag_size_groups": [
                [row(m.BASELINES[1]), row(m.OPTIMIZED[0])]]}).encode()))
            with patch.object(m, "METADATA", metadata):
                with self.assertRaises(ValueError):
                    m.dedup_apply(object(), {"metadata_sha256": m.digest(metadata), "groups": []})

    @unittest.skipUnless(os.name == "posix", "Linux local filesystem boundary")
    def test_tree_link_is_recorded_without_reading_its_target(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").write_bytes(b"data")
            (root / "outside-link").symlink_to(root.parent / "absent")
            with patch.object(m, "HOT", (root,)):
                snapshot = m.tree_snapshot(root)
                self.assertEqual(len(snapshot["files"]), 1)
                self.assertEqual(len(snapshot["links"]), 1)

    @unittest.skipUnless(os.name == "posix" and shutil.which("zstd"), "Linux zstd archive")
    def test_failed_publication_preserves_all_hot_files(self):
        class FullBucket:
            def upload(self, local, key):
                raise RuntimeError("quota")
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root, evidence, work = base / "hot", base / "evidence", base / "work"
            (root / "factor-bank").mkdir(parents=True)
            (root / "factor-bank/hot-staging-violation.json").write_text(
                json.dumps({"reason": "hot_staging_byte_limit"}))
            (root / "unique.arrow").write_bytes(b"unique research")
            evidence.mkdir()
            with patch.object(m, "HOT", (root,)), patch.object(m, "EVIDENCE", evidence), \
                    patch.object(m, "WORK", work), patch.object(m, "no_references"), \
                    patch.object(m, "retained_hot_parquets"):
                with self.assertRaises(RuntimeError):
                    m.archive_hot(FullBucket())
            self.assertEqual((root / "unique.arrow").read_bytes(), b"unique research")
            self.assertFalse((work / "hot-files.tar.zst").exists())

    @unittest.skipUnless(os.name == "posix" and shutil.which("zstd"), "Linux zstd archive")
    def test_archive_member_hash_failure_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "a.tar.zst"
            buffer = io.BytesIO()
            with m.tarfile.open(fileobj=buffer, mode="w") as bundle:
                info = m.tarfile.TarInfo("sha256/data")
                info.size = 4
                bundle.addfile(info, io.BytesIO(b"data"))
            result = subprocess.run(["zstd", "-q", "-c"], input=buffer.getvalue(), capture_output=True, check=True)
            archive.write_bytes(result.stdout)
            with self.assertRaises(ValueError):
                m.verify_archive(archive, {"sha256/data": {"bytes": 4, "sha256": hashlib.sha256(b"wrong").hexdigest()}})



    @unittest.skipUnless(os.name == "posix" and shutil.which("zstd"), "Linux zstd archive")
    def test_validation_publication_failure_preserves_verified_hot_files(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root, evidence, work = base / "hot", base / "evidence", base / "work"
            (root / "factor-bank").mkdir(parents=True)
            (root / "factor-bank/hot-staging-violation.json").write_text(
                json.dumps({"reason": "hot_staging_byte_limit"}))
            (root / "unique.arrow").write_bytes(b"unique research")
            evidence.mkdir()
            class Publications:
                def upload(self, local, key):
                    if key.endswith("hot-validation.json"):
                        raise RuntimeError("quota for validation record")
                    return dict(key=key, bytes=Path(local).stat().st_size, sha256=m.digest(local))
                def hash(self, value, destination=None):
                    if destination:
                        shutil.copyfile(work / "hot-files.tar.zst", destination)
                    return value
            with patch.object(m, "HOT", (root,)), patch.object(m, "EVIDENCE", evidence), \
                    patch.object(m, "WORK", work), patch.object(m, "no_references"), \
                    patch.object(m, "retained_hot_parquets"):
                with self.assertRaises(RuntimeError):
                    m.archive_hot(Publications())
            self.assertEqual((root / "unique.arrow").read_bytes(), b"unique research")
            self.assertTrue((evidence / "hot-validation.json").exists())


    @unittest.skipUnless(os.name == "posix", "Linux exact local-copy deletion")
    def test_verified_hot_copy_is_removed_while_unique_data_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root, evidence = base / "hot", base / "evidence"
            (root / "factor-bank").mkdir(parents=True)
            (root / "factor-bank/hot-staging-violation.json").write_text(
                json.dumps({"reason": "hot_staging_byte_limit"}))
            copied = root / "derived/day-bucket-publication/gen/component/bucket=000.parquet"
            copied.parent.mkdir(parents=True)
            copied.write_bytes(b"copy")
            unique = root / "unique.arrow"
            unique.write_bytes(b"unique")
            evidence.mkdir()
            key = m.PREFIX + m.BASELINES[0] + "/derived_day_buckets/generations/gen/component/bucket=000.parquet"
            class VerifiedSource:
                def __init__(self):
                    self.s3 = self
                def list_objects_v2(self, **kwargs):
                    return {"IsTruncated": False, "Contents": [{"Key": key, "Size": 4, "ETag": '"same"'}]}
                def head(self, key):
                    return {"uid": "1007"}
                def hash(self, row):
                    return dict(row, sha256=hashlib.sha256(b"copy").hexdigest(), stat=self.head(key))
            with patch.object(m, "HOT", (root,)), patch.object(m, "EVIDENCE", evidence), \
                    patch.object(m, "no_references"):
                result = m.prune_hot_copies(VerifiedSource())
            self.assertTrue(result["complete"])
            self.assertEqual(len(result["removed"]), 1)
            self.assertFalse(copied.exists())
            self.assertEqual(unique.read_bytes(), b"unique")
            self.assertTrue((evidence / "RESTORE-HOT-COPIES.json").exists())

if __name__ == "__main__":
    unittest.main()
