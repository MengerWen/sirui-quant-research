import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import cleanup_s3_retired_trials as m

PREFIX = "outputs/sirui/completed-trial/"
SHA = hashlib.sha256(b"body").hexdigest()


def identity(key):
    return dict(key=key, bytes=4, etag='"etag"', modified="fixed", uid="1007", mode="33152")


def plan():
    return dict(schema="wangly-s3-cleanup-v1", bucket="wangly", allowed_prefixes=[PREFIX],
                protected_prefixes=[PREFIX + "selected/"], max_delete_bytes=4,
                retained=[dict(identity=identity(PREFIX + "summary.json"), sha256=SHA)],
                entries=[dict(target=identity(PREFIX + "payload.npz"), sha256=SHA,
                              classification="obsolete", reason="已验收的后续试算替代",
                              proof={"accepted": PREFIX + "summary.json"})])


class Fake:
    def __init__(self): self.deleted = []
    def hash(self, identity): return SHA
    def account(self): return {"details": {"versioning": False, "versioningSuspended": False}}
    def absent(self, key): return key in self.deleted
    def delete(self, identity): self.deleted.append(identity["key"])


class SafetyTests(unittest.TestCase):
    def test_batch_name_cannot_escape_receipt_namespace(self):
        objects = Fake()
        objects.cleanup_batch = "../other"
        with self.assertRaisesRegex(ValueError, "凭证命名空间"):
            m.publish(objects, "wangly", "receipt.json", b"{}")

    def test_receipt_cannot_be_published_under_another_batch(self):
        p, objects = plan(), Fake()
        objects.cleanup_batch = "f40-duplicates"
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)/"plan.json"
            source.write_text(json.dumps(p))
            with patch.object(m, "publish") as publish:
                with self.assertRaisesRegex(ValueError, "批次与清单"):
                    m.apply(objects, source, Path(temp)/"receipt.json", m.digest(source))
                publish.assert_not_called()

    def test_virtual_directory_projection_requires_absent_markers_and_own_object(self):
        target = identity(PREFIX + "payload.npz")
        class Virtual:
            def head(self, key):
                if key == target["key"]: return target
                raise m.storage.StorageError(404, "NoSuchKey")
        with patch.object(Path, "is_symlink", return_value=False), patch.object(Path, "stat", side_effect=PermissionError):
            result = m.filesystem_check("wangly", target, Virtual())
            self.assertEqual(result["projection"], "virtual-directory")

    def test_real_foreign_directory_marker_is_never_treated_as_virtual(self):
        class Foreign:
            def head(self, key): return dict(identity(key), uid="0", mode=str(0o40750))
        with patch.object(Path, "is_symlink", return_value=False), patch.object(Path, "stat", side_effect=PermissionError):
            with self.assertRaisesRegex(ValueError, "实际目录标记"):
                m.filesystem_check("wangly", identity(PREFIX + "payload.npz"), Foreign())

    def test_owned_zero_byte_folder_marker_accepts_permission_only_mode(self):
        target = identity(PREFIX + "payload.npz")
        class Markers:
            def head(self, key):
                if key == target["key"]: return target
                if key == PREFIX: raise m.storage.StorageError(404, "NoSuchKey")
                return dict(identity(key), bytes=0, mode=str(0o775))
        with patch.object(Path, "is_symlink", return_value=False), patch.object(Path, "stat", side_effect=PermissionError):
            self.assertEqual(m.filesystem_check("wangly", target, Markers())["projection"], "virtual-directory")

    def test_regular_object_cannot_masquerade_as_folder_marker(self):
        class FileMarker:
            def head(self, key): return dict(identity(key), bytes=0, mode=str(0o100775))
        with patch.object(Path, "is_symlink", return_value=False), patch.object(Path, "stat", side_effect=PermissionError):
            with self.assertRaisesRegex(ValueError, "实际目录标记"):
                m.filesystem_check("wangly", identity(PREFIX + "payload.npz"), FileMarker())

    def test_rejects_other_account_protected_and_retained_objects(self):
        p = plan()
        for key, uid in ((PREFIX + "payload.npz", "1005"),
                         (PREFIX + "selected/payload.npz", "1007"),
                         (PREFIX + "summary.json", "1007"),
                         ("outputs/sirui/other/payload.npz", "1007")):
            row = dict(p["entries"][0], target=dict(identity(key), uid=uid))
            with self.assertRaises(ValueError): m.validate(row, p)

    def test_refused_s3_receipt_never_deletes_payload(self):
        p, objects = plan(), Fake()
        with tempfile.TemporaryDirectory() as temp:
            source, receipt = Path(temp)/"plan.json", Path(temp)/"receipt.json"
            source.write_text(json.dumps(p))
            def publish(client, account, name, raw):
                if name == "receipt.json": raise OSError("storage unavailable")
            with patch.object(m, "publish", side_effect=publish), patch.object(m, "no_references"):
                with self.assertRaises(OSError):
                    m.apply(objects, source, receipt, m.digest(source))
            self.assertEqual(objects.deleted, [])
            self.assertEqual(json.loads(receipt.read_text())["prepared"]["key"], PREFIX + "payload.npz")

    def test_changed_retained_evidence_stops_before_publication_and_delete(self):
        p, objects = plan(), Fake()
        p["retained"][0]["sha256"] = "0"*64
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)/"plan.json"
            source.write_text(json.dumps(p))
            with patch.object(m, "publish") as publish:
                with self.assertRaises(ValueError):
                    m.apply(objects, source, Path(temp)/"receipt.json", m.digest(source))
                publish.assert_not_called()
            self.assertEqual(objects.deleted, [])


if __name__ == "__main__": unittest.main()
