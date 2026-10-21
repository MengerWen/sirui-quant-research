from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from continue_sse_substitution_acceptance import canonical_identity


def test_resume_identity_preserves_values_and_compares_saved_json_sequences():
    runtime=dict(columns=('a','b'),sources={'range':('000001','000080')},scale=1.,version=6)
    saved=dict(columns=['a','b'],sources={'range':['000001','000080']},scale=1.,version=6)
    assert canonical_identity(runtime)==saved
    assert runtime['columns']==('a','b')
