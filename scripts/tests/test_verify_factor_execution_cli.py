import json
from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import verify_factor_execution_compatibility as verifier


def test_cli_compares_nested_scientific_frames_through_the_public_exactness_callback(tmp_path,monkeypatch):
    references=[]
    for name in ('source','target'):
        path=tmp_path/(name+'.json');path.write_text(json.dumps({'name':name}));references.append(path)
    monkeypatch.setattr(verifier,'read_reference',lambda reference:reference)
    def audits(sample,*,audit_frame_identity):
        return audit_frame_identity(pd.DataFrame({'nested':[{'counts':[1,2]}]}))
    monkeypatch.setattr(verifier,'scientific_audits',audits)
    def compare(left,right,*,old_evidence):
        assert old_evidence(left)==old_evidence(right)
        return {'status':'accepted'}
    monkeypatch.setattr(verifier,'compare_complete_days',compare)
    monkeypatch.setattr(verifier,'certify_comparison',lambda *a,**k:
        dict(source_revision='old',target_revision='new',comparison=a[2]))
    output=tmp_path/'accepted.json'
    assert verifier.main(['--source-reference',str(references[0]),'--target-reference',str(references[1]),
        '--output',str(output)])==0
    assert json.loads(output.read_text())['comparison']['status']=='accepted'
