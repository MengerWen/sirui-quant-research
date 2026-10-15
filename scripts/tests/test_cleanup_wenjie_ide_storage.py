"""IDE 清理的内容身份、恢复包和删除边界检查。"""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cleanup_wenjie_ide_storage as m


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.uid = patch.object(m.os, "getuid", return_value=0 if os.name == "nt" else os.getuid(), create=True)
        self.uid.start()
        self.addCleanup(self.uid.stop)

    def test_content_change_detected_with_size_and_mtime_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            p = root / "payload"
            p.write_bytes(b"abcd")
            before = m.snapshot(root, hashes=True)
            s = p.stat()
            p.write_bytes(b"wxyz")
            os.utime(p, ns=(s.st_atime_ns, s.st_mtime_ns))
            self.assertNotEqual(before, m.snapshot(root, hashes=True))

    def test_vsix_allows_only_installer_package_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            installed = root / "installed"
            installed.mkdir()
            (installed / "payload").write_bytes(b"code")
            (installed / "package.json").write_text(json.dumps({"version": "1", "__metadata": {"installed": True}}))
            archive = root / "a.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("extension/package.json", '{"version":"1"}')
                z.writestr("extension/payload", b"code")
            self.assertEqual(m.verify_vsix(archive, installed)["installer_metadata_only"], 1)
            (installed / "payload").write_bytes(b"edit")
            with self.assertRaises(ValueError):
                m.verify_vsix(archive, installed)

    def test_vsix_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "a.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("extension/../escape", b"code")
            with self.assertRaises(ValueError):
                m.verify_vsix(archive, Path(temp))

    def test_archive_checks_actual_member_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "a.tar.gz"
            with tarfile.open(archive, "w:gz") as t:
                info = tarfile.TarInfo("record")
                info.size = 4
                t.addfile(info, io.BytesIO(b"data"))
            row = dict(path=str(archive), sha256=m.digest(archive),
                       members=[dict(member="record", bytes=4, sha256=hashlib.sha256(b"data").hexdigest())])
            m.verify_archive(row)
            row["members"][0]["sha256"] = "wrong"
            with self.assertRaises(ValueError):
                m.verify_archive(row)

    def test_changed_target_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            target = home / "target"
            target.mkdir()
            p = target / "payload"
            p.write_bytes(b"before")
            expected = m.snapshot(target, hashes=True)
            p.write_bytes(b"changed")
            with patch.object(m, "HOME", home), patch.object(m, "no_references") as refs, patch.object(m.subprocess, "run") as run:
                with self.assertRaises(ValueError):
                    m.remove_target(target, expected)
                run.assert_not_called()
                refs.assert_not_called()
            self.assertTrue(p.exists())

    def test_unapproved_plan_stops_before_deletion(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            m.write_json(out / "plan.json", {"targets": {"/not-approved": []}})
            with patch.object(m, "guard"), patch.object(m, "remove_target") as remove:
                with self.assertRaises(ValueError):
                    m.apply(out, m.digest(out / "plan.json"))
                remove.assert_not_called()

    @unittest.skipUnless(os.name == "posix" and m.KEEP_EXT[0].exists(), "Installed Linux CLI")
    def test_cli_version_preserves_existing_user_state(self):
        root = m.HOME / ".codex"
        before = m.snapshot(root, strict=False)
        self.assertTrue(m.cli_version(m.KEEP_EXT[0] / "bin/linux-x86_64/codex").startswith("codex-cli "))
        self.assertEqual(before, m.snapshot(root, strict=False))

    @unittest.skipUnless(os.name == "posix", "Linux unlink and one-filesystem boundary")
    def test_symlink_target_and_neighbor_survive_native_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            target = home / "target"
            target.mkdir()
            keep = home / "keep"
            keep.write_bytes(b"preserved")
            (target / "link").symlink_to(keep)
            (target / "payload").write_bytes(b"remove")
            expected = m.snapshot(target, hashes=True)
            with patch.object(m, "HOME", home), patch.object(m, "no_references") as refs:
                m.remove_target(target, expected)
            self.assertEqual(keep.read_bytes(), b"preserved")
            self.assertFalse(target.exists())
            refs.assert_called_once_with([target], login_user="wenjie")


if __name__ == "__main__":
    unittest.main()
