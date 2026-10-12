import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import tempfile

spec = importlib.util.spec_from_file_location("cleanup", Path(__file__).parents[1] / "cleanup_calibration_storage.py")
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


class CleanupGuards(unittest.TestCase):
    def test_terminal_benchmarks_require_formal_acceptance(self):
        import sys
        sys.path.insert(0, str(Path(__file__).parents[1]))
        import cleanup_completed_calibration_hot as terminal
        root = '/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/' + cleanup.PROTECTED[0]
        with patch.object(terminal, 'terminal_proof', side_effect=ValueError('not accepted')):
            with self.assertRaises(ValueError):
                cleanup.terminal_benchmark_proof([root])

    def test_terminal_benchmarks_preserve_immutable_full_sources(self):
        root = '/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/full-601d-20261010T1330Z'
        with self.assertRaises(ValueError):
            cleanup.terminal_benchmark_proof([root])

    def test_changed_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            p = root / "result"
            p.write_bytes(b"original")
            with patch.object(cleanup.os, "getuid", return_value=p.stat().st_uid, create=True):
                row = {"path": str(p), "root": str(root), **cleanup.checked_stat(p, root), "sha256": cleanup.digest(p)}
                p.write_bytes(b"modified")
                with self.assertRaises(ValueError):
                    cleanup.verify_row(row)
                self.assertEqual(p.read_bytes(), b"modified")

    @unittest.skipUnless(os.name == "posix", "Linux deletion boundary")
    def test_pytest_navigation_link_requires_internal_target(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            p = root / "pytest" / "casecurrent"
            p.parent.mkdir()
            p.symlink_to(root / "pytest" / "case0")
            self.assertEqual(cleanup.pytest_link(p, root)["target"], str(root / "pytest" / "case0"))
            p.unlink()
            p.symlink_to(root.parent / "another-task")
            with self.assertRaises(ValueError):
                cleanup.pytest_link(p, root)

    @unittest.skipUnless(os.name == "posix", "Linux deletion boundary")
    def test_link_and_outside_root_are_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            p = root / "original"
            p.write_bytes(b"data")
            link = root / "link"
            link.symlink_to(p)
            with self.assertRaises(ValueError):
                cleanup.checked_stat(link, root)
            with self.assertRaises(ValueError):
                cleanup.checked_stat(p, root / "another")

    @unittest.skipUnless(os.name == "posix", "Linux process descriptors")
    def test_unreferenced_path_passes_process_check(self):
        cleanup.no_references(["/tmp/sirui-nonexistent-cleanup-test-identity"])

    @unittest.skipUnless(os.name == "posix", "Linux process descriptors")
    def test_open_file_in_other_process_is_rejected(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "data"
            p.write_bytes(b"data")
            child = subprocess.Popen([sys.executable, "-u", "-c", "import sys,time; f=open(sys.argv[1]); print('ready',flush=True); time.sleep(60)", str(p)], stdout=subprocess.PIPE)
            try:
                self.assertEqual(child.stdout.readline().strip(), b"ready")
                with self.assertRaises(ValueError):
                    cleanup.no_references([p])
                self.assertTrue(p.exists())
            finally:
                child.terminate()
                child.wait()
                child.stdout.close()


if __name__ == "__main__":
    unittest.main()
