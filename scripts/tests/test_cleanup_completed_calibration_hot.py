import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
spec = importlib.util.spec_from_file_location('terminal_cleanup', Path(__file__).parents[1] / 'cleanup_completed_calibration_hot.py')
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


class ArchiveIdentity(unittest.TestCase):
    def archive_case(self, extra=False):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        root = base / 'full-601d-20261010T1330Z'
        root.mkdir()
        archive = root / 'f40_sources.tar'
        with tarfile.open(archive, 'w') as bundle:
            member = tarfile.TarInfo('000001.parquet')
            member.size = 5
            bundle.addfile(member, io.BytesIO(b'facts'))
            if extra:
                member = tarfile.TarInfo('../other-task')
                member.size = 1
                bundle.addfile(member, io.BytesIO(b'x'))
        manifest = {'archive': {'file': archive.name, 'bytes': archive.stat().st_size,
                                'sha256': cleanup.digest(archive)},
                    'sources': [{'file': '000001.parquet', 'bytes': 5,
                                 'sha256': hashlib.sha256(b'facts').hexdigest()}]}
        manifest_path = root / 'f40_sources.json'
        manifest_path.write_text(json.dumps(manifest))
        return base, manifest_path, manifest

    def verify(self, base, path, manifest):
        with patch.object(cleanup, 'BASE', base), patch.object(cleanup.os, 'getuid', return_value=path.stat().st_uid, create=True):
            return cleanup.verify_source_archive(path, manifest)

    def test_source_archive_and_member_are_both_verified(self):
        base, path, manifest = self.archive_case()
        result = self.verify(base, path, manifest)
        self.assertEqual(result['sha256'], manifest['archive']['sha256'])
        self.assertEqual(result['member_count'], 1)

    def test_member_content_mismatch_is_rejected(self):
        base, path, manifest = self.archive_case()
        manifest['sources'][0]['sha256'] = '0' * 64
        with self.assertRaises(ValueError):
            self.verify(base, path, manifest)

    def test_archive_content_mismatch_is_rejected(self):
        base, path, manifest = self.archive_case()
        manifest['archive']['sha256'] = '0' * 64
        with self.assertRaises(ValueError):
            self.verify(base, path, manifest)

    def test_undeclared_archive_member_is_rejected(self):
        base, path, manifest = self.archive_case(extra=True)
        with self.assertRaises(ValueError):
            self.verify(base, path, manifest)

    def test_footer_date_requires_one_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'compact.parquet'
            footer = b'{"date": "2024-01-02"}'
            path.write_bytes(b'PAR1' + footer + len(footer).to_bytes(4, 'little') + b'PAR1')
            self.assertEqual(cleanup.parquet_date(path), '2024-01-02')
            footer += b'{"date": "2024-01-03"}'
            path.write_bytes(b'PAR1' + footer + len(footer).to_bytes(4, 'little') + b'PAR1')
            with self.assertRaises(ValueError):
                cleanup.parquet_date(path)

    def test_cache_identity_selects_raw_or_prepared_source(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            raw = base / 'daily_supports' / 'date=2024-01-02' / 'f40_sources.json'
            prepared = base / 'f40_episode_cache' / 'date=2024-01-02' / 'episode-identity' / 'manifest.json'
            manifests = [(raw, {'archive': {'file': 'f40_sources.tar'}, 'sources': [{'sha256': 'raw'}]}),
                         (prepared, {'archive': {'file': 'episodes.tar'}, 'sources': [{'sha256': 'prepared'}]})]
            for path, manifest in manifests:
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(manifest))
            with patch.object(cleanup, 'SOURCE', base / 'daily_supports'):
                for path, manifest in manifests:
                    key = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                    selected, result = cleanup.source_manifest_for_cache(Path('/tmp') / key, '2024-01-02')
                    self.assertEqual(selected, path)
                    self.assertEqual(result, manifest)
                with self.assertRaises(ValueError):
                    cleanup.source_manifest_for_cache(Path('/tmp') / ('0' * 64), '2024-01-02')


@unittest.skipUnless(os.name == 'posix', 'Linux deletion boundaries')
class TerminalDeletion(unittest.TestCase):
    def case(self):
        hot = tempfile.TemporaryDirectory(dir='/tmp', prefix='wangly-terminal-test-')
        archive = tempfile.TemporaryDirectory()
        self.addCleanup(hot.cleanup)
        self.addCleanup(archive.cleanup)
        root, archive_root = Path(hot.name), Path(archive.name)
        (root / 'a').write_bytes(b'research evidence')
        (root / 'b').write_bytes(b'research evidence')
        plan = archive_root / 'dated-cleanup' / 'plan.json'
        patches = [patch.object(cleanup, 'HOT_NAMES', (root.name,)),
                   patch.object(cleanup, 'ARCHIVES', archive_root),
                   patch.object(cleanup, 'terminal_proof', return_value={'status': 'accepted'})]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        cleanup.plan(plan)
        return root, plan

    def test_unique_archive_is_read_back_before_deletion(self):
        root, plan = self.case()
        cleanup.apply(plan)
        self.assertFalse(root.exists())
        result = json.loads((plan.parent / 'summary.json').read_text())
        self.assertTrue(result['complete'])
        self.assertEqual(result['files'], 2)
        self.assertEqual(result['archive_members'], 1)
        with tarfile.open(plan.parent / 'hot-files.tar.gz') as bundle:
            member = bundle.getmembers()[0]
            self.assertEqual(bundle.extractfile(member).read(), b'research evidence')

    def test_changed_file_preserves_hot_tree(self):
        root, plan = self.case()
        (root / 'a').write_bytes(b'new research evidence')
        with self.assertRaises(ValueError):
            cleanup.apply(plan)
        self.assertTrue((root / 'a').exists())
        self.assertFalse((plan.parent / 'hot-files.tar.gz').exists())

    def test_unverified_recovery_disposition_preserves_hot_tree(self):
        root, plan = self.case()
        record = json.loads(plan.read_text())
        record['files'][0].pop('archive_member')
        record['files'][0]['retained_source'] = {'archive_path': '/other-task/missing'}
        plan.write_text(json.dumps(record))
        with self.assertRaises(ValueError):
            cleanup.apply(plan)
        self.assertTrue((root / 'a').exists())

    def test_external_navigation_link_is_rejected(self):
        root, plan = self.case()
        (root / 'outside').symlink_to(root.parent / 'other-task')
        with self.assertRaises(ValueError):
            cleanup.snapshot([root])

    def test_registered_source_link_preserves_target(self):
        root, plan = self.case()
        source = plan.parent / 'source' / 'f40_episode_cache'
        source.mkdir(parents=True)
        (source / 'evidence').write_bytes(b'persistent evidence')
        alias = root / 'results-r2' / 'candidate' / 'f40_episode_cache'
        alias.parent.mkdir(parents=True)
        alias.symlink_to(source)
        with patch.object(cleanup, 'BENCHMARK_HOT', root.name), patch.object(cleanup, 'SOURCE', source.parent / 'daily_supports'):
            plan.unlink()
            cleanup.plan(plan)
            cleanup.apply(plan)
        self.assertFalse(root.exists())
        self.assertEqual((source / 'evidence').read_bytes(), b'persistent evidence')

    def test_non_whitelisted_root_is_rejected(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as directory:
            with self.assertRaises(ValueError):
                cleanup.hot_root(Path(directory))


if __name__ == '__main__':
    unittest.main()
