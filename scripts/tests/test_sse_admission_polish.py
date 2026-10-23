import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import verify_sse_admission_polish as v


def test_phase_admission_reconstructs_same_window_and_rejects_changed_status():
    expected=pd.DataFrame(dict(code=pd.Series(['600000','600001'],dtype='string'),
        mdtime=[93000000,93001000],tradingphasecode=[3,3]))
    source=pd.DataFrame(dict(code=['600001.SH','600000.SH','600000.SH'],
        mdtime=[93001000,92500000,93000000],tradingphasecode=[3,2,3]))
    digest=v.a.frame_digest(expected)
    assert v.a.frame_digest(v.checked_phase_projection(source,digest))==digest
    source.loc[0,'tradingphasecode']=4
    with pytest.raises(ValueError,match='differs'):
        v.checked_phase_projection(source,digest)
