import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))
spec=importlib.util.spec_from_file_location('sse_cleanup',Path(__file__).parents[1]/'cleanup_sse_original_v2_hot.py')
cleanup=importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


class SourceContract(unittest.TestCase):
    def test_archived_metadata_pruning_preserves_terminal_proof_and_formal_receipts(self):
        def row(path,root):return dict(path=str(path),root=str(root))
        self.assertFalse(cleanup.metadata_target(row(cleanup.PERFORMANCE/'final-resume-status.json',cleanup.PERFORMANCE)))
        self.assertFalse(cleanup.metadata_target(row(cleanup.PERFORMANCE/'final-evidence.pointer',cleanup.PERFORMANCE)))
        self.assertFalse(cleanup.metadata_target(row(cleanup.BASE/'evidence/aggregate.json',cleanup.BASE)))
        self.assertTrue(cleanup.metadata_target(row(cleanup.BASE/'forward/2026-06-30/shared-arrow/cache.json',cleanup.BASE)))
        self.assertTrue(cleanup.metadata_target(row(cleanup.PERFORMANCE/'benchmark/stock.json',cleanup.PERFORMANCE)))
        self.assertFalse(cleanup.metadata_target(row(Path('/tmp/other-run/result.json'),cleanup.PERFORMANCE)))

    def test_unreadable_persistent_source_is_excluded_from_deletion(self):
        source=dict(path='/home/wenjie/hdd-store/outputs/sirui/run/result',bytes=10,sha256='same')
        with patch.object(cleanup,'checked_stat',side_effect=PermissionError('unreadable')):
            available,unavailable=cleanup.available_sources([source])
        self.assertEqual(available,[])
        self.assertEqual(unavailable[0]['path'],source['path'])
        self.assertEqual(unavailable[0]['error'],'PermissionError')

    def test_input_alias_requires_the_exact_recorded_target(self):
        p=cleanup.BASE/'snapshot-publication-audit/2026-06-30/input'
        self.assertTrue(cleanup.source_link(p,cleanup.BASE/'snapshot-audit/2026-06-30/input'))
        self.assertFalse(cleanup.source_link(p,Path('/home/wenjie/hdd-store/outputs/sirui/other-run')))
        self.assertFalse(cleanup.source_link(cleanup.BASE/'models/input',cleanup.BASE/'snapshot-audit/2026-06-30/input'))

    def test_same_size_with_different_content_is_preserved(self):
        row=dict(bytes=10,sha256='new')
        self.assertIsNone(cleanup.source_for(row,[dict(path='/retained',bytes=10,sha256='old')]))

    def test_digest_and_size_both_required(self):
        source=dict(path='/retained',bytes=10,sha256='same')
        self.assertIsNone(cleanup.source_for(dict(bytes=11,sha256='same'),[source]))
        self.assertEqual(cleanup.source_for(dict(bytes=10,sha256='same'),[source]),source)

    def test_failed_stage_blocks_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'final-resume-status.json').write_text(json.dumps(dict(current_stage='complete',stages=[dict(exit_code=1)])))
            with patch.object(cleanup,'PERFORMANCE',root):
                with self.assertRaisesRegex(ValueError,'not terminal'):
                    cleanup.proof()

    def test_incomplete_contract_coverage_blocks_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'evidence').mkdir()
            (root/'final-resume-status.json').write_text(json.dumps(dict(current_stage='complete',stages=[dict(exit_code=0)])))
            (root/'evidence/aggregate.json').write_text(json.dumps(dict(contracts=[{}]*24,forward=dict(days=[{}]*3))))
            with patch.object(cleanup,'PERFORMANCE',root),patch.object(cleanup,'BASE',root):
                with self.assertRaisesRegex(ValueError,'incomplete'):
                    cleanup.proof()


if __name__=='__main__':
    unittest.main()
