from pathlib import Path
import json
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_factor_candidates_batch3a_round15 as runner


def test_verified_regression_days_are_read_from_their_signed_daily_payloads(tmp_path,monkeypatch):
    day=runner.engine.REGRESSION_DAYS[0]
    frame=pd.DataFrame(dict(date=[day],code=['000001'],U=[1.]))
    row=runner.base.write_frame(frame,tmp_path/'regression'/(day+'-benchmark-r15-r01.parquet'))
    counts={side:dict(eligible=1,valid=[1]*20,blocked=[0]*20) for side in ['lower','upper']}
    benchmark=dict(daily_publication=dict(files=[row]),regression_active_bounds={day:counts})
    (tmp_path/'benchmark.json').write_text(json.dumps(benchmark),encoding='utf-8')
    monkeypatch.setattr(runner.batch2,'native_readback',lambda *a:None)
    monkeypatch.setattr(runner.engine,'pipeline',lambda *a,**k:pytest.fail('a signed regression day must not query again'))
    args=SimpleNamespace(root=tmp_path)
    frames,bounds,records=runner.regression_openings(args,[day,'2026-10-22'])
    pd.testing.assert_frame_equal(frames[day],frame)
    assert list(frames)==[day] and bounds[day]==counts
    assert records[0]['file']['sha256']==row['sha256']
    Path(row['path']).write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='content differs'):
        runner.regression_openings(args,[day])
