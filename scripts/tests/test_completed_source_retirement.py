import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"因子/algobench/src"))
from algobench import formal_artifact_retirement as retention
import retire_completed_structural_sources as tool


class CompletedSourceTests(unittest.TestCase):
    def test_reference_dates_and_numeric_outputs_are_protected(self):
        base=retention.COMPLETED_SOURCE_ROOT
        for day in retention.SOURCE_REFERENCE_DATES:
            for name in ('day_pack.arrow','f40_sources.tar'):
                with self.assertRaises(ValueError):retention.category(base+'daily_supports/date='+day+'/'+name)
        for name in ('receipt.json','f40_sources.json','supports.npz','runtime_parameters.json'):
            with self.assertRaises(ValueError):retention.category(base+'daily_supports/date=2024-01-03/'+name)

    def test_expired_source_is_explicit_and_kept_receipt_is_readable(self):
        base=retention.COMPLETED_SOURCE_ROOT
        key=base+'daily_supports/date=2024-01-03/day_pack.arrow'
        row=dict(key=key,category=retention.category(key),sha256='a'*64,bytes=10)
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,SIRUI_ARTIFACT_RETIREMENT_REGISTRY=folder):
            retention.publish_record(base,[row],plan_sha256='b'*64,revision='rev',reason='completed')
            with self.assertRaises(retention.HistoricalArtifactRetiredError):retention.require_historical_artifact(retention.MOUNT+key)
            retention.require_historical_artifact(retention.MOUNT+key.replace('day_pack.arrow','receipt.json'))

    def test_full_sha_and_own_regular_objects_are_required(self):
        key=tool.PREFIX+'date=2024-01-03/day_pack.arrow'
        entry=dict(target=dict(key=key,bytes=1,uid='1007',mode=str(0o100600)),sha256='c'*64,
                   classification='obsolete',reason='completed',proof={'date':'2024-01-03'})
        tool.validate_entry(entry,dict(allowed_prefixes=[tool.PREFIX]))
        for change in ({'uid':'1005'},{'mode':str(0o120777)}):
            bad=dict(entry,target={**entry['target'],**change})
            with self.assertRaises(ValueError):tool.validate_entry(bad,dict(allowed_prefixes=[tool.PREFIX]))

    def test_cached_stage_reuses_verified_numbers_without_expired_input(self):
        import numpy as np
        import calibrate_open5m_f40_stages as stage
        from algobench.formal_structural_calibration import StructuralCalibrationParameters
        source=dict(date='2024-01-03',universe_hash='u',sources=[],no_evidence_codes=[])
        identity=dict(schema_version=stage.STAGE_SCHEMA,stage='episode',
            facts_sha256=hashlib.sha256(stage._canonical(source)).hexdigest(),parameters={})
        receipt={**identity,'identity_sha256':hashlib.sha256(stage._canonical(identity)).hexdigest(),
                 'eligible':{'episode_wall_seconds':1}}
        source_path=Path(retention.MOUNT+tool.PREFIX+'date=2024-01-03/f40_sources.json')
        def guard(path):
            if Path(path).name=='f40_sources.tar':raise retention.HistoricalArtifactRetiredError('retired')
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);directory=root/'f40_stages/episode/date=2024-01-03';directory.mkdir(parents=True)
            np.savez(directory/'supports.npz',episode_wall_seconds_values=np.array([2.]),episode_wall_seconds_weights=np.array([1.]))
            (directory/'stock_audit.jsonl').write_text('{}\n')
            for name,filename in [('support_sha256','supports.npz'),('audit_sha256','stock_audit.jsonl')]:
                receipt[name]=hashlib.sha256((directory/filename).read_bytes()).hexdigest()
            (directory/'receipt.json').write_text(json.dumps(receipt))
            kwargs=dict(day='2024-01-03',source_path=source_path,source=source,stage='episode',
                        parameters=StructuralCalibrationParameters(),theta_length=1.,pool=None,progress_path=root/'progress.json')
            with patch.object(retention,'require_historical_artifact',side_effect=guard):
                values,_=stage._day_stage(root=root,**kwargs)
                np.testing.assert_array_equal(values['episode_wall_seconds'].values,[2.])
                with self.assertRaises(retention.HistoricalArtifactRetiredError):stage._day_stage(root=root/'new',**kwargs)


if __name__=='__main__':unittest.main()
